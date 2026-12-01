"""Pure L1 deterministic codemod: Alg A.2 reference enumeration demotion (ref_* <= 50).

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from opendv.models.ontology import GraphAOntology
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import RefTableSpec
from opendv.verifier._l1_alg_a1 import build_profile_indexes
from opendv.verifier._l1_link_promote_helpers import resolve_participant_src_cols

_ENUM_SUFFIX_RE = re.compile(r"(?i)(?:_code|_status|_type|_tier|_grade|_category)$")
_TIER1_REF_EXEMPT: frozenset[str] = frozenset(
    {"lei", "lei_code", "isin", "cusip", "figi", "iban", "swift_bic", "bic"}
)


def _is_enum_hub_candidate(
    hub: DraftHubSpec,
    ontology: GraphAOntology | None,
    col_idx: Mapping[tuple[str, str], ColumnProfile],
    tbl_idx: Mapping[str, TableProfile],
    max_enum_cardinality: int,
) -> tuple[bool, str, dict[str, str]]:
    if not hub.business_keys:
        return False, "", {}
    slug = hub.hub_name.removeprefix("hub_")
    expected_ref = f"ref_{slug}"
    if ontology is not None:
        exceeds_enum_cap = any(
            (c := col_idx.get((bk.table_id, bk.col_name))) is not None
            and c.distinct_count_est > max_enum_cardinality
            for bk in hub.business_keys
        )
        if not exceeds_enum_cap:
            for enum_spec in ontology.enumerations:
                if (
                    enum_spec.target_reference_table == expected_ref
                    or enum_spec.enumeration_name.lower() == slug.lower()
                ):
                    return True, enum_spec.enum_uri, dict(enum_spec.codes)

    all_enum_shaped = True
    codes: dict[str, str] = {}
    for bk in hub.business_keys:
        col = col_idx.get((bk.table_id, bk.col_name))
        _ = tbl_idx.get(bk.table_id)
        if col is None or col.is_pk or bk.col_name.lower() in _TIER1_REF_EXEMPT:
            all_enum_shaped = False
            break
        if col.distinct_count_est <= 0 or col.distinct_count_est > max_enum_cardinality:
            all_enum_shaped = False
            break
        if not _ENUM_SUFFIX_RE.search(col.col_name):
            all_enum_shaped = False
            break
        for val in col.sample_values:
            if val is not None and val != "<MASKED_PII>":
                codes[val] = val
    if all_enum_shaped and len(hub.attributes) <= 2:
        return True, f"urn:opendv:enum:{slug}", codes
    return False, "", {}


def _resolve_demoted_fk_pairs(
    dem_parts: Sequence[LinkParticipantSpec],
    sb: DraftSourceBinding,
    tbl_cols: set[str],
) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    seen_src: set[str] = set()
    for p in dem_parts:
        resolved_cols = resolve_participant_src_cols(p, sb, tbl_cols)
        canon_cols = list(p.source_col_names) or resolved_cols
        for idx_c, src_col in enumerate(resolved_cols):
            if tbl_cols and src_col not in tbl_cols:
                rev = next(
                    (k for k, v in sb.col_mappings.items() if v == src_col and k in tbl_cols),
                    None,
                )
                if rev is not None:
                    src_col = rev
            if src_col in seen_src:
                continue
            seen_src.add(src_col)
            attr_col = canon_cols[idx_c] if idx_c < len(canon_cols) else src_col
            pairs.append((attr_col, src_col))
    return pairs


def apply_alg_a2_ref_demotion(
    draft: DraftVaultIR,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None = None,
    locks: EvolutionLockSpec | None = None,
    *,
    max_enum_cardinality: int = 50,
) -> tuple[DraftVaultIR, list[RefTableSpec]]:
    """Alg A.2: demote static <= 50-value enumeration Hubs to Zone Z0 ref_* tables."""
    col_idx, tbl_idx = build_profile_indexes(profiles)
    locked_hubs = locks.locked_hub_bks if locks else {}

    demoted: dict[str, str] = {}
    ref_tables: list[RefTableSpec] = []
    retained_hubs: list[DraftHubSpec] = []

    for hub in draft.hubs:
        if hub.is_planned_concept or hub.hub_name in locked_hubs or not hub.business_keys:
            retained_hubs.append(hub)
            continue
        is_enum, enum_uri, codes = _is_enum_hub_candidate(
            hub, ontology, col_idx, tbl_idx, max_enum_cardinality
        )
        if not is_enum:
            retained_hubs.append(hub)
            continue
        ref_name = f"ref_{hub.hub_name.removeprefix('hub_')}"
        demoted[hub.hub_name] = ref_name
        bk0 = hub.business_keys[0]
        label_col = hub.attributes[0].name if hub.attributes else f"{bk0.col_name}_label"
        ref_tables.append(
            RefTableSpec(
                ref_name=ref_name,
                enum_uri=enum_uri or f"urn:opendv:enum:{ref_name}",
                zone_id="Z0",
                code_col=bk0.col_name,
                label_col=label_col,
                codes=codes,
            )
        )

    if not demoted:
        return draft, []

    deleted_sat_remap = {
        s.sat_name: demoted[s.parent_name] for s in draft.satellites if s.parent_name in demoted
    }
    retained_sats = [s for s in draft.satellites if s.parent_name not in demoted]
    retained_links: list[DraftLinkSpec] = []
    dissolved_entries: list[tuple[str, str, str, str, list[tuple[str, str]]]] = []
    dissolved_link_hub: dict[str, str] = {}
    deleted_link_ref: dict[str, str] = {}
    link_remap: dict[str, str] = {}

    for lnk in draft.links:
        real_parts = [p for p in lnk.participants if p.hub_name not in demoted]
        dem_parts = [p for p in lnk.participants if p.hub_name in demoted]
        if not dem_parts:
            retained_links.append(lnk)
            continue
        if len(real_parts) >= 2:
            degen = sorted(
                set(lnk.degenerate_keys).union(*(p.source_col_names for p in dem_parts))
            )
            new_driving = None if lnk.driving_hub in demoted else lnk.driving_hub
            retained_links.append(
                lnk.model_copy(
                    update={
                        "participants": real_parts,
                        "degenerate_keys": degen,
                        "driving_hub": new_driving,
                    }
                )
            )
        elif len(real_parts) == 1 and lnk.source_bindings:
            real_hub = real_parts[0].hub_name
            dissolved_link_hub[lnk.link_name] = real_hub
            link_remap[lnk.link_name] = real_hub
            for sb in lnk.source_bindings:
                tbl_prof = tbl_idx.get(sb.table_id)
                tbl_cols = {c.col_name for c in tbl_prof.columns} if tbl_prof else set()
                fk_pairs = _resolve_demoted_fk_pairs(dem_parts, sb, tbl_cols)
                dissolved_entries.append(
                    (lnk.link_name, real_hub, sb.table_id, sb.source_id, fk_pairs)
                )
        else:
            target_ref = (
                real_parts[0].hub_name if real_parts else demoted[dem_parts[0].hub_name]
            )
            if real_parts:
                dissolved_link_hub[lnk.link_name] = target_ref
            else:
                deleted_link_ref[lnk.link_name] = target_ref
            link_remap[lnk.link_name] = target_ref

    reparented_sats: list[DraftSatelliteSpec] = []
    for sat in retained_sats:
        if sat.parent_name in dissolved_link_hub:
            if sat.sat_kind == "ESAT":
                deleted_sat_remap[sat.sat_name] = dissolved_link_hub[sat.parent_name]
            else:
                reparented_sats.append(
                    sat.model_copy(update={"parent_name": dissolved_link_hub[sat.parent_name]})
                )
        elif sat.parent_name in deleted_link_ref:
            deleted_sat_remap[sat.sat_name] = deleted_link_ref[sat.parent_name]
        else:
            reparented_sats.append(sat)
    retained_sats = reparented_sats

    col_remap: dict[tuple[str, str], str] = {}
    if dissolved_entries:
        used_sat_names = {s.sat_name for s in retained_sats}
        updated_sats = list(retained_sats)
        lnk_target_sats: dict[str, set[str]] = {}
        for lnk_name, r_hub, t_id, src_id, fk_pairs in dissolved_entries:
            if not fk_pairs:
                continue
            target_idx = next(
                (
                    i
                    for i, s in enumerate(updated_sats)
                    if s.parent_name == r_hub
                    and s.sat_kind == "STANDARD"
                    and any(b.table_id == t_id for b in s.source_bindings)
                ),
                None,
            )
            if target_idx is not None:
                sat = updated_sats[target_idx]
                existing_names = {f.name for f in sat.attributes}
                multi_bind = len(sat.source_bindings) > 1
                added_names: set[str] = set()
                extra_fields: list[DraftField] = []
                bind_updates: dict[str, str] = {}
                for attr_col, src_col in fk_pairs:
                    if attr_col in existing_names:
                        bind_updates[attr_col] = src_col
                    else:
                        fld_name = attr_col if multi_bind else src_col
                        bind_updates[fld_name] = src_col
                        if fld_name not in existing_names and fld_name not in added_names:
                            added_names.add(fld_name)
                            extra_fields.append(
                                DraftField(
                                    name=fld_name,
                                    logical_type="UTF8_STRING",
                                    nullable=True,
                                    is_pii=False,
                                )
                            )
                new_bindings = [
                    b.model_copy(
                        update={"col_mappings": {**b.col_mappings, **bind_updates}}
                    )
                    if b.table_id == t_id
                    else b
                    for b in sat.source_bindings
                ]
                updated_sats[target_idx] = sat.model_copy(
                    update={
                        "attributes": [*sat.attributes, *extra_fields],
                        "source_bindings": new_bindings,
                    }
                )
                target_sat_name = sat.sat_name
            else:
                tbl_slug = t_id.split(":", 1)[-1].split(".")[-1]
                base_syn = f"sat_{r_hub.removeprefix('hub_')}_{tbl_slug}"
                syn_name = base_syn
                idx = 2
                while syn_name in used_sat_names:
                    syn_name = f"{base_syn}_{idx}"
                    idx += 1
                used_sat_names.add(syn_name)
                src_cols = [src_col for _, src_col in fk_pairs]
                updated_sats.append(
                    DraftSatelliteSpec(
                        sat_name=syn_name,
                        sat_kind="STANDARD",
                        parent_name=r_hub,
                        source_bindings=[
                            DraftSourceBinding(
                                source_id=src_id,
                                table_id=t_id,
                                col_mappings={sc: sc for sc in src_cols},
                            )
                        ],
                        attributes=[
                            DraftField(
                                name=sc,
                                logical_type="UTF8_STRING",
                                nullable=True,
                                is_pii=False,
                            )
                            for sc in src_cols
                        ],
                    )
                )
                target_sat_name = syn_name
            lnk_target_sats.setdefault(lnk_name, set()).add(target_sat_name)
            for _, src_col in fk_pairs:
                col_remap[(t_id, src_col)] = target_sat_name
        for lnk_name, sat_names in lnk_target_sats.items():
            if len(sat_names) == 1:
                link_remap[lnk_name] = next(iter(sat_names))
        retained_sats = updated_sats

    updated_triage = []
    for entry in draft.column_triage:
        ckey = (entry.table_id, entry.col_name)
        if ckey in col_remap and entry.disposition == "MODELED":
            updated_triage.append(entry.model_copy(update={"target_ref": col_remap[ckey]}))
        elif entry.target_ref in demoted:
            updated_triage.append(
                entry.model_copy(update={"target_ref": demoted[entry.target_ref]})
            )
        elif entry.target_ref in link_remap:
            updated_triage.append(
                entry.model_copy(update={"target_ref": link_remap[entry.target_ref]})
            )
        elif entry.target_ref in deleted_sat_remap:
            updated_triage.append(
                entry.model_copy(update={"target_ref": deleted_sat_remap[entry.target_ref]})
            )
        else:
            updated_triage.append(entry)

    return (
        draft.model_copy(
            update={
                "hubs": retained_hubs,
                "links": retained_links,
                "satellites": retained_sats,
                "column_triage": updated_triage,
            }
        ),
        ref_tables,
    )


__all__ = ["apply_alg_a2_ref_demotion"]
