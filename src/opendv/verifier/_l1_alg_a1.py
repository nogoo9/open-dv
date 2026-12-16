"""Pure L1 deterministic codemods: Alg A.1 (3-axis Sat split + YAGNI) & shared options.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from opendv.models.pii_tokenizer import MASKED_PII_TOKEN, PII_TOKEN_RE, RE_PII_COLUMN
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.verifier._sat_volatility import (
    _BYTES_PER_MB,
    _infer_lambda,
    estimate_sat_write_amplification,
)


@dataclass(frozen=True)
class L1CodemodOptions:
    """Configurable parameters for L1 deterministic codemods."""

    max_enum_cardinality: int = 50
    mandatory_fk_non_null_ratio: float = 0.95
    yagni_min_general_cols: int = 10
    yagni_min_log_span: float = 2.0
    yagni_min_write_amp_bytes: int = 50 * _BYTES_PER_MB
    high_freq_lambda: float = 0.05
    static_lambda: float = 0.001
    lambda_epsilon: float = 1e-6
    allow_transactional_links: bool = True
    esat_mode: Literal["auto_when_turnover_known", "always_on_driving_hub", "off"] = (
        "auto_when_turnover_known"
    )
    esat_turnover_threshold: float = 0.05
    multi_source_hub_strategy: Literal[
        "unified_canonical_when_same_arity", "companion_hub_with_sal"
    ] = "unified_canonical_when_same_arity"
    auto_sal_esat: bool = True
    widen_narrow_numerics: bool = False
    waived_ap007_entities: frozenset[str] = frozenset()
    waived_ap008_entities: frozenset[str] = frozenset()


def build_profile_indexes(
    profiles: Sequence[SourceProfile],
) -> tuple[dict[tuple[str, str], ColumnProfile], dict[str, TableProfile]]:
    """Index ColumnProfile by (table_id, col_name) and TableProfile by table_id."""
    col_idx: dict[tuple[str, str], ColumnProfile] = {}
    tbl_idx: dict[str, TableProfile] = {}
    for prof in profiles:
        for tbl in prof.tables:
            tbl_idx[tbl.table_id] = tbl
            for col in tbl.columns:
                col_idx[(tbl.table_id, col.col_name)] = col
    return col_idx, tbl_idx


def _is_pii_field(field: DraftField, col_prof: ColumnProfile | None) -> bool:
    if field.is_pii:
        return True
    if col_prof is not None:
        if col_prof.pii_tags:
            return True
        if any(
            val == MASKED_PII_TOKEN
            or (isinstance(val, str) and bool(PII_TOKEN_RE.fullmatch(val)))
            for val in col_prof.sample_values
        ):
            return True
    return bool(RE_PII_COLUMN.search(field.name))


def _remap_triage(
    triage: list[ColumnTriageEntry],
    remap: Mapping[tuple[str, str], str],
) -> list[ColumnTriageEntry]:
    if not remap:
        return triage
    out: list[ColumnTriageEntry] = []
    for entry in triage:
        key = (entry.table_id, entry.col_name)
        if key in remap and entry.disposition == "MODELED":
            out.append(entry.model_copy(update={"target_ref": remap[key]}))
        else:
            out.append(entry)
    return out


def _split_single_sat_3axis(
    sat: DraftSatelliteSpec,
    col_idx: Mapping[tuple[str, str], ColumnProfile],
    tbl_idx: Mapping[str, TableProfile],
    opts: L1CodemodOptions,
    cdc_volatility: Mapping[str, Mapping[str, float]] | None,
    entity_counts: Mapping[str, int] | None,
) -> tuple[list[DraftSatelliteSpec], dict[tuple[str, str], str]]:
    binding = sat.source_bindings[0] if sat.source_bindings else None
    tbl_id = binding.table_id if binding else ""
    remap: dict[tuple[str, str], str] = {}

    pii_fields: list[DraftField] = []
    general_fields: list[DraftField] = []
    for fld in sorted(sat.attributes, key=lambda f: f.name):
        cprof = col_idx.get((tbl_id, fld.name))
        if _is_pii_field(fld, cprof):
            pii_fields.append(fld.model_copy(update={"is_pii": True}))
        else:
            general_fields.append(fld)

    results: list[DraftSatelliteSpec] = []
    if pii_fields:
        pii_name = sat.sat_name if sat.sat_name.endswith("_pii") else f"{sat.sat_name}_pii"
        results.append(
            sat.model_copy(
                update={
                    "sat_name": pii_name,
                    "sat_kind": "PII",
                    "attributes": pii_fields,
                }
            )
        )
        for fld in pii_fields:
            remap[(tbl_id, fld.name)] = pii_name

    if not general_fields:
        return results, remap

    lambdas = {f.name: _infer_lambda(f, tbl_id, cdc_volatility) for f in general_fields}
    write_amp, _, log_span = estimate_sat_write_amplification(
        general_fields,
        tbl_id,
        tbl_idx,
        col_idx,
        cdc_volatility,
        entity_counts=entity_counts,
        lambda_epsilon=opts.lambda_epsilon,
        high_freq_lambda=opts.high_freq_lambda,
        include_high_freq=False,
    )

    should_split = (
        len(general_fields) >= opts.yagni_min_general_cols
        and log_span >= opts.yagni_min_log_span
        and write_amp >= opts.yagni_min_write_amp_bytes
    )
    if not should_split:
        results.append(
            sat.model_copy(update={"sat_kind": "STANDARD", "attributes": general_fields})
        )
        for fld in general_fields:
            remap[(tbl_id, fld.name)] = sat.sat_name
        return results, remap

    buckets: dict[str, list[DraftField]] = {"static": [], "core": [], "high_freq": []}
    for fld in general_fields:
        lam = lambdas[fld.name]
        if lam <= opts.static_lambda:
            buckets["static"].append(fld)
        elif lam <= opts.high_freq_lambda:
            buckets["core"].append(fld)
        else:
            buckets["high_freq"].append(fld)

    for suffix, fields in buckets.items():
        if not fields:
            continue
        sub_name = f"{sat.sat_name}_{suffix}"
        results.append(
            sat.model_copy(
                update={"sat_name": sub_name, "sat_kind": "STANDARD", "attributes": fields}
            )
        )
        for fld in fields:
            remap[(tbl_id, fld.name)] = sub_name
    return results, remap


def _unique_sat_name(base: str, used_names: set[str]) -> str:
    if base not in used_names:
        used_names.add(base)
        return base
    idx = 2
    while f"{base}_{idx}" in used_names:
        idx += 1
    cand = f"{base}_{idx}"
    used_names.add(cand)
    return cand


def apply_alg_a1_satellite_split(
    draft: DraftVaultIR,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None = None,
    *,
    options: L1CodemodOptions | None = None,
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    entity_count_overrides: Mapping[str, int] | None = None,
    protected_sat_names: Collection[str] = (),
) -> DraftVaultIR:
    """Alg A.1: 3-axis source/PII/velocity Satellite split with 50 MB/day YAGNI guard."""
    opts = options or L1CodemodOptions()
    col_idx, tbl_idx = build_profile_indexes(profiles)
    locked_sats = locks.locked_sat_hash_diffs if locks else {}
    protected_set = set(protected_sat_names)

    out_sats: list[DraftSatelliteSpec] = []
    remap: dict[tuple[str, str], str] = {}
    used_names: set[str] = {s.sat_name for s in draft.satellites}

    for sat in draft.satellites:
        if sat.sat_kind != "STANDARD" or sat.sat_name in locked_sats:
            out_sats.append(sat)
            continue

        if len(sat.source_bindings) > 1:
            used_names.discard(sat.sat_name)
            src_counts: dict[str, int] = {}
            for sb in sat.source_bindings:
                src_counts[sb.source_id] = src_counts.get(sb.source_id, 0) + 1
            for idx, sb in enumerate(sat.source_bindings):
                mapped = set(sb.col_mappings.values()) | set(sb.col_mappings.keys())
                sub_attrs = [f for f in sat.attributes if f.name in mapped] or list(
                    sat.attributes
                )
                tbl_slug = sb.table_id.split(":", 1)[-1].split(".")[-1]
                if src_counts.get(sb.source_id, 0) > 1:
                    suffix = f"{sb.source_id}_{tbl_slug}" if sb.source_id else tbl_slug
                else:
                    suffix = sb.source_id or tbl_slug or f"s{idx}"
                cand_name = _unique_sat_name(f"{sat.sat_name}_{suffix}", used_names)
                cand = sat.model_copy(
                    update={
                        "sat_name": cand_name,
                        "source_bindings": [sb],
                        "attributes": sub_attrs,
                    }
                )
                split_items, item_remap = _split_single_sat_3axis(
                    cand, col_idx, tbl_idx, opts, cdc_volatility_by_table, entity_count_overrides
                )
                for item in split_items:
                    if item.sat_name != cand_name:
                        uniq = _unique_sat_name(item.sat_name, used_names)
                        if uniq != item.sat_name:
                            for k, v in list(item_remap.items()):
                                if v == item.sat_name:
                                    item_remap[k] = uniq
                            item = item.model_copy(update={"sat_name": uniq})
                    out_sats.append(item)
                remap.update(item_remap)
        else:
            split_items, item_remap = _split_single_sat_3axis(
                sat, col_idx, tbl_idx, opts, cdc_volatility_by_table, entity_count_overrides
            )
            for item in split_items:
                if item.sat_name != sat.sat_name:
                    uniq = _unique_sat_name(item.sat_name, used_names)
                    if uniq != item.sat_name:
                        for k, v in list(item_remap.items()):
                            if v == item.sat_name:
                                item_remap[k] = uniq
                        item = item.model_copy(update={"sat_name": uniq})
                else:
                    used_names.add(item.sat_name)
                out_sats.append(item)
            remap.update(item_remap)

    # Wave-1 micro-satellite merge on unlocked STANDARD satellites on same (parent, src, tbl, temp)
    if draft.wave_number == 1:
        grouped: dict[tuple[str, str, str, bool, str], list[DraftSatelliteSpec]] = {}
        passthrough: list[DraftSatelliteSpec] = []
        for sat in out_sats:
            is_velocity_split = sat.sat_name in protected_set or sat.sat_name.endswith(
                ("_high_freq", "_static", "_core")
            )
            if (
                sat.sat_kind == "STANDARD"
                and sat.sat_name not in locked_sats
                and not is_velocity_split
                and len(sat.source_bindings) == 1
                and len(sat.attributes) <= 2
            ):
                sb = sat.source_bindings[0]
                gkey = (
                    sat.parent_name,
                    sb.source_id,
                    sb.table_id,
                    sat.is_bitemporal,
                    sat.applied_dts_col or "",
                )
                grouped.setdefault(gkey, []).append(sat)
            else:
                passthrough.append(sat)

        merged_sats: list[DraftSatelliteSpec] = list(passthrough)
        for (_, _, tbl_id, _, _), micro_group in grouped.items():
            if len(micro_group) < 3:
                merged_sats.extend(micro_group)
                continue
            all_fields = [f for s in micro_group for f in s.attributes]
            write_amp, _, _ = estimate_sat_write_amplification(
                all_fields,
                tbl_id,
                tbl_idx,
                col_idx,
                cdc_volatility_by_table,
                entity_counts=entity_count_overrides,
                lambda_epsilon=opts.lambda_epsilon,
                high_freq_lambda=opts.high_freq_lambda,
                include_high_freq=True,
            )
            if write_amp >= opts.yagni_min_write_amp_bytes:
                merged_sats.extend(micro_group)
                continue
            base = micro_group[0]
            seen_names: set[str] = set()
            dedup_attrs: list[DraftField] = []
            merged_maps: dict[str, str] = {}
            for s in micro_group:
                merged_maps.update(s.source_bindings[0].col_mappings)
                for f in s.attributes:
                    if f.name not in seen_names:
                        seen_names.add(f.name)
                        dedup_attrs.append(f)
                    remap[(tbl_id, f.name)] = base.sat_name
            merged_binding = base.source_bindings[0].model_copy(
                update={"col_mappings": merged_maps}
            )
            merged_sats.append(
                base.model_copy(
                    update={"source_bindings": [merged_binding], "attributes": dedup_attrs}
                )
            )
        out_sats = merged_sats

    def _order_extensions_ahead(sats: list[DraftSatelliteSpec]) -> list[DraftSatelliteSpec]:
        groups: dict[tuple[str, str, str], list[tuple[int, DraftSatelliteSpec]]] = {}
        for idx, sat in enumerate(sats):
            sb0 = sat.source_bindings[0] if sat.source_bindings else None
            gkey = (sat.parent_name, sb0.source_id if sb0 else "", sb0.table_id if sb0 else "")
            groups.setdefault(gkey, []).append((idx, sat))
        ordered = list(sats)
        for items in groups.values():
            if len(items) > 1 and any(s.extends_sat_name is not None for _, s in items):
                slots = [idx for idx, _ in items]
                sorted_sats = [
                    s
                    for _, s in sorted(
                        items,
                        key=lambda pair: (
                            -(pair[1].companion_epoch or 1),
                            0 if pair[1].extends_sat_name is not None else 1,
                            pair[0],
                        ),
                    )
                ]
                for slot, s in zip(slots, sorted_sats, strict=True):
                    ordered[slot] = s
        return ordered

    out_sats = _order_extensions_ahead(out_sats)
    updated_triage = _remap_triage(draft.column_triage, remap)
    return draft.model_copy(update={"satellites": out_sats, "column_triage": updated_triage})


def widen_unlocked_narrow_numerics(
    draft: DraftVaultIR,
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    *,
    options: L1CodemodOptions | None = None,
) -> DraftVaultIR:
    """Widen INT32 and Decimal(<18) on unlocked, non-CDK Satellite attributes."""
    opts = options or L1CodemodOptions()
    if not opts.widen_narrow_numerics:
        return draft
    locked_sats: set[str] = set()
    if locks is not None:
        locked_sats.update(locks.locked_sat_specs.keys())
        locked_sats.update(locks.locked_sat_hash_diffs.keys())
    if prior_ir is not None:
        locked_sats.update(s.sat_name for s in prior_ir.satellites)

    changed_any = False
    out_sats: list[DraftSatelliteSpec] = []
    for sat in draft.satellites:
        if sat.sat_name in locked_sats or sat.sat_kind == "AI_PROVENANCE_SATELLITE":
            out_sats.append(sat)
            continue
        cdk_set = set(sat.child_dependent_keys)
        new_attrs: list[DraftField] = []
        sat_changed = False
        for attr in sat.attributes:
            if attr.name in cdk_set:
                new_attrs.append(attr)
                continue
            if attr.logical_type == "INT32":
                new_attrs.append(attr.model_copy(update={"logical_type": "INT64"}))
                sat_changed = True
            elif isinstance(attr.logical_type, DecimalType) and attr.logical_type.precision < 18:
                new_attrs.append(
                    attr.model_copy(
                        update={
                            "logical_type": DecimalType(
                                precision=18, scale=attr.logical_type.scale
                            )
                        }
                    )
                )
                sat_changed = True
            else:
                new_attrs.append(attr)
        if sat_changed:
            changed_any = True
            out_sats.append(sat.model_copy(update={"attributes": new_attrs}))
        else:
            out_sats.append(sat)
    return draft.model_copy(update={"satellites": out_sats}) if changed_any else draft


def build_sal_esat_specs(
    lnk: DraftLinkSpec,
    tbl_idx: Mapping[str, TableProfile],
    used_names: set[str],
    detect_applied_dts: Callable[[TableProfile | None, set[str]], str | None],
) -> list[DraftSatelliteSpec]:
    """Build Z3 provenance/effectivity ESAT specs for each source binding of a SAL link."""
    src_cnts: dict[str, int] = {}
    for sb in lnk.source_bindings:
        src_cnts[sb.source_id] = src_cnts.get(sb.source_id, 0) + 1
    driving_fk = lnk.participants[0].fk_col_name
    p_cols_all = {c for p in lnk.participants for c in (p.source_col_names or [p.fk_col_name])}
    out: list[DraftSatelliteSpec] = []
    for sb in lnk.source_bindings:
        t_slug = sb.table_id.split(":", 1)[-1].split(".")[-1]
        if len(lnk.source_bindings) == 1:
            base = f"esat_{lnk.link_name}"
        elif sb.source_id:
            base = (
                f"esat_{lnk.link_name}_{sb.source_id}_{t_slug}"
                if src_cnts.get(sb.source_id, 0) > 1
                else f"esat_{lnk.link_name}_{sb.source_id}"
            )
        else:
            base = f"esat_{lnk.link_name}_{t_slug}"
        sat_name, idx = base, 2
        while sat_name in used_names:
            sat_name, idx = f"{base}_{idx}", idx + 1
        used_names.add(sat_name)
        p_cols = {sb.col_mappings.get(c, c) for c in p_cols_all} | p_cols_all
        app_col = detect_applied_dts(tbl_idx.get(sb.table_id), p_cols)
        out.append(
            DraftSatelliteSpec(
                sat_name=sat_name,
                sat_kind="ESAT",
                parent_name=lnk.link_name,
                source_bindings=[
                    DraftSourceBinding(
                        source_id=sb.source_id,
                        table_id=sb.table_id,
                        col_mappings={app_col: app_col} if app_col else {},
                    )
                ],
                is_bitemporal=app_col is not None,
                applied_dts_col=app_col,
                load_mode="APPEND_WITH_EFFECTIVITY",
                driving_keys=[driving_fk],
                attributes=[],
            )
        )
    return out


__all__ = [
    "L1CodemodOptions",
    "apply_alg_a1_satellite_split",
    "build_profile_indexes",
    "build_sal_esat_specs",
    "widen_unlocked_narrow_numerics",
]
