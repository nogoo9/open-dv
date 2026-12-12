"""Zone Z0, Z1, Z3, Z4 IR builders and monotonic IRField allocation helpers.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from opendv.models.diagnostics import KeyTierEnum
from opendv.models.ir_kernel import resolve_bkcc
from opendv.models.sources import ColumnProfile, SourceProfile
from opendv.models.vault_ir import (
    DraftHubSpec,
    DraftStagingSpec,
    PortableLogicalType,
    format_portable_logical_type,
    hub_canonical_bk_cols,
)
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LoadSemanticsSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.verifier._l1_drift_and_bucket_a import map_sql_to_portable_type
from opendv.verifier._l1_drift_and_bucket_a import q_id as _q_id
from opendv.verifier._l1_z3_builders import (
    _build_esat_interval_mart,
    build_z3_z4_specs,
)

FieldSpec = tuple[str, PortableLogicalType, bool, bool, str | None]


def dedup_field_specs(specs: Sequence[FieldSpec]) -> list[FieldSpec]:
    """Deduplicate field specs by column name keeping first occurrence."""
    seen: set[str] = set()
    out: list[FieldSpec] = []
    for sp in specs:
        if sp[0] not in seen:
            seen.add(sp[0])
            out.append(sp)
    return out


def _make_field(
    fid: int, name: str, ltype: PortableLogicalType, nullable: bool, is_pii: bool, tag: str | None
) -> IRField:
    return IRField(
        field_id=fid, name=name, logical_type=ltype,
        nullable=nullable, is_pii=is_pii, classification_tag=tag,
    )


def assign_ir_fields(
    table_key: str,
    specs: Sequence[FieldSpec],
    *,
    prior_field_ids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
) -> list[IRField]:
    """Build IRField list with strictly monotonically increasing field_id respecting HWMs."""
    existing_ids = prior_field_ids.get(table_key, {})
    next_id = max([hwm_map.get(table_key, 0), *existing_ids.values()], default=0) + 1
    out: list[IRField] = []
    assigned = sorted(
        [(existing_ids[n], n, lt, nu, pii, t) for n, lt, nu, pii, t in specs if n in existing_ids],
        key=lambda item: item[0],
    )
    last_id = 0
    for fid, name, ltype, nullable, is_pii, tag in assigned:
        last_id = fid if fid > last_id else last_id + 1
        out.append(_make_field(last_id, name, ltype, nullable, is_pii, tag))
    next_id = max(next_id, last_id + 1)
    for name, ltype, nullable, is_pii, tag in specs:
        if name not in existing_ids:
            out.append(_make_field(next_id, name, ltype, nullable, is_pii, tag))
            next_id += 1
    return out


def collect_prior_field_ids(prior_ir: CertifiedVaultIR | None) -> dict[str, dict[str, int]]:
    """Index existing IRField.field_id values by entity name from prior CertifiedVaultIR."""
    if prior_ir is None:
        return {}
    srcs = [
        *((b.table_name, b.columns) for b in prior_ir.bronze_tables),
        *((v.view_name, v.projected_fields) for v in prior_ir.staging_views),
        *((h.hub_name, h.columns) for h in prior_ir.hubs),
        *((lnk.link_name, lnk.columns) for lnk in prior_ir.links),
        *((s.sat_name, s.columns) for s in prior_ir.satellites),
        *((m.view_name, m.columns) for m in prior_ir.information_marts),
    ]
    return {name: {f.name: f.field_id for f in fields} for name, fields in srcs}


def _bkcc_pair(
    tier: KeyTierEnum, bk0_val: str | None, bk0_col: str | None, fallback: str
) -> tuple[str, str | None]:
    if tier == "TIER_1_GLOBAL_STANDARD":
        return "GLOBAL", None
    lit = resolve_bkcc(tier, bk0_val) if (tier != "TIER_3_LOCAL_SCOPED" or bk0_val) else fallback
    return lit, bk0_col


def build_hash_recipes_for_hub(
    hub: DraftHubSpec,
) -> tuple[HashRecipeSpec | None, list[SourceBindingSpec]]:
    """Construct HUB_HK HashRecipeSpec and SourceBindingSpec list for a DraftHubSpec."""
    if hub.is_planned_concept:
        return None, [
            SourceBindingSpec(
                source_id=b.source_id, table_id=b.table_id, col_mappings=dict(b.col_mappings),
                doc_citations=list(b.doc_citations), mcp_evidence=list(b.mcp_evidence),
            )
            for b in hub.source_bindings
        ]
    hk_col = f"hk_{hub.hub_name.removeprefix('hub_')}"
    bk0 = hub.business_keys[0] if hub.business_keys else None
    bkcc_lit, hub_bkcc_col = _bkcc_pair(
        hub.key_tier, bk0.bkcc_value if bk0 else "GLOBAL", bk0.bkcc_col if bk0 else None, "LOCAL"
    )
    key_cols = hub_canonical_bk_cols(hub)
    hub_recipe = HashRecipeSpec(
        target_col=hk_col, recipe_kind="HUB_HK", bkcc_literal=bkcc_lit, bkcc_col=hub_bkcc_col,
        source_columns=key_cols, sort_alphabetically=False, key_columns=key_cols,
    )
    bindings: list[SourceBindingSpec] = []
    for b in hub.source_bindings:
        bks = list(hub.business_keys)
        tbl_bks = [bk for bk in bks if bk.table_id == b.table_id] or bks
        b_bk0 = tbl_bks[0] if tbl_bks else bk0
        b_tier = b_bk0.key_tier if b_bk0 else hub.key_tier
        b_lit, b_bkcc_col = _bkcc_pair(
            b_tier, b_bk0.bkcc_value if b_bk0 else None, b_bk0.bkcc_col if b_bk0 else None, bkcc_lit
        )
        b_cols = list(dict.fromkeys(bk.col_name for bk in tbl_bks))
        bindings.append(
            SourceBindingSpec(
                source_id=b.source_id, table_id=b.table_id, col_mappings=dict(b.col_mappings),
                key_tier=b_tier,
                hash_recipe=HashRecipeSpec(
                    target_col=hk_col, recipe_kind="HUB_HK", bkcc_literal=b_lit,
                    bkcc_col=b_bkcc_col, source_columns=b_cols,
                    sort_alphabetically=False, key_columns=b_cols,
                ),
                load_semantics=LoadSemanticsSpec(source_table_id=b.table_id),
                doc_citations=list(b.doc_citations), mcp_evidence=list(b.mcp_evidence),
            )
        )
    return hub_recipe, bindings


def register_virtual_z1_columns(
    staging_specs: Sequence[DraftStagingSpec],
    profile_cols_by_table: dict[str, set[str]],
    col_idx: dict[tuple[str, str], ColumnProfile],
) -> None:
    """Register Z1 StructuredExtractSpec target_cols and LateralUnnestSpec ordinality_cols."""
    for spec in staging_specs:
        tbl_cols = profile_cols_by_table.setdefault(spec.table_id, set())
        for lu in spec.lateral_unnests:
            if lu.ordinality_col and lu.ordinality_col not in tbl_cols:
                tbl_cols.add(lu.ordinality_col)
                col_idx.setdefault(
                    (spec.table_id, lu.ordinality_col),
                    ColumnProfile(
                        col_name=lu.ordinality_col,
                        sql_type="INT64",
                        nullable=lu.outer,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=0,
                    ),
                )
        for se in spec.structured_extracts:
            if se.target_col not in tbl_cols:
                tbl_cols.add(se.target_col)
                col_idx.setdefault(
                    (spec.table_id, se.target_col),
                    ColumnProfile(
                        col_name=se.target_col,
                        sql_type=format_portable_logical_type(se.logical_type),
                        nullable=se.nullable,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=0,
                        pii_tags=["PII"] if se.is_pii else [],
                    ),
                )


def build_z0_z1_specs(
    profiles: Sequence[SourceProfile],
    hub_recipes_by_table: Mapping[str, list[HashRecipeSpec]],
    z1_ovr: Mapping[str, Mapping[str, str]],
    *,
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
    hubs: Sequence[DraftHubSpec] = (),
    staging_specs: Sequence[DraftStagingSpec] = (),
) -> tuple[list[BronzeTableSpec], list[StagingViewSpec]]:
    """Build Z0 BronzeTableSpec and Z1 StagingViewSpec objects for all profiled tables."""
    aliases_by_tbl: dict[str, list[tuple[str, str]]] = {}
    for h in hubs:
        if not h.is_planned_concept:
            for bk in h.business_keys:
                if bk.canonical_col_name and bk.canonical_col_name != bk.col_name:
                    aliases_by_tbl.setdefault(bk.table_id, []).append(
                        (bk.canonical_col_name, bk.col_name)
                    )
    stg_specs_by_tbl: dict[str, list[DraftStagingSpec]] = {}
    for stg_spec in staging_specs:
        stg_specs_by_tbl.setdefault(stg_spec.table_id, []).append(stg_spec)

    bronze_tables: list[BronzeTableSpec] = []
    staging_views: list[StagingViewSpec] = []
    for prof in profiles:
        for tbl in prof.tables:
            b_name = f"bronze_{tbl.table_name}"
            b_specs: list[FieldSpec] = [
                (
                    c.col_name,
                    map_sql_to_portable_type(c.sql_type),
                    c.nullable,
                    bool(c.pii_tags),
                    None,
                )
                for c in tbl.columns
            ]
            bronze_tables.append(
                BronzeTableSpec(
                    table_name=b_name,
                    source_id=prof.source_id,
                    source_table_id=tbl.table_id,
                    zone_id="Z0",
                    columns=assign_ir_fields(
                        b_name, b_specs, prior_field_ids=prior_fids, hwm_map=hwm_map
                    ),
                )
            )
            stg_name = f"stg_{tbl.table_name}"
            lineage = {c.col_name: c.col_name for c in tbl.columns}
            stg_specs = list(b_specs)
            matched_stg = stg_specs_by_tbl.get(tbl.table_id, ())
            lat_unnests = [lu for sp in matched_stg for lu in sp.lateral_unnests]
            str_extracts = [se for sp in matched_stg for se in sp.structured_extracts]
            for lu in lat_unnests:
                if lu.ordinality_col:
                    stg_specs.append((lu.ordinality_col, "INT64", lu.outer, False, None))
            for se in str_extracts:
                stg_specs.append((se.target_col, se.logical_type, se.nullable, se.is_pii, None))
            spec_map = {sp[0]: sp for sp in stg_specs}
            for canon_col, raw_col in aliases_by_tbl.get(tbl.table_id, ()):
                lineage.setdefault(canon_col, raw_col)
                if canon_col not in spec_map and raw_col in spec_map:
                    _, lt, nu, pii, _ = spec_map[raw_col]
                    stg_specs.append((canon_col, lt, nu, pii, "BUSINESS_KEY"))
                    spec_map[canon_col] = stg_specs[-1]
            lineage.update(z1_ovr.get(tbl.table_id, {}))
            staging_views.append(
                StagingViewSpec(
                    view_name=stg_name,
                    source_id=prof.source_id,
                    source_table_id=tbl.table_id,
                    zone_id="Z1",
                    col_lineage_mappings=lineage,
                    hash_recipes=list(hub_recipes_by_table.get(tbl.table_id, [])),
                    projected_fields=assign_ir_fields(
                        stg_name,
                        dedup_field_specs(stg_specs),
                        prior_field_ids=prior_fids,
                        hwm_map=hwm_map,
                    ),
                    lateral_unnests=lat_unnests,
                    structured_extracts=str_extracts,
                )
            )
    return bronze_tables, staging_views


__all__ = [
    "FieldSpec",
    "_build_esat_interval_mart",
    "_q_id",
    "assign_ir_fields",
    "build_hash_recipes_for_hub",
    "build_z0_z1_specs",
    "build_z3_z4_specs",
    "collect_prior_field_ids",
    "dedup_field_specs",
    "register_virtual_z1_columns",
]
