"""Extracted Link and Satellite promotion helpers for _l1_promote.py (D16 split).

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from opendv.models.business_vault import DraftMartViewSpec
from opendv.models.sources import ColumnProfile
from opendv.models.vault_ir import (
    DraftField,
    DraftLinkSpec,
    DraftSatelliteSpec,
    PredicateNode,
    map_sql_to_portable_type,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    HashRecipeSpec,
    LoadSemanticsSpec,
    MartViewSpec,
    PhysicalLayoutHints,
    SourceBindingSpec,
    ZoneId,
)
from opendv.verifier._l1_drift_and_bucket_a import q_id as _q_id
from opendv.verifier._l1_link_promote_helpers import (
    build_link_binding_hash_recipe,
    sanitize_link_col_mappings,
    should_emit_sal,
    synthesize_link_fk_recipe,
)
from opendv.verifier._l1_zone_builders import (
    FieldSpec,
    assign_ir_fields,
    dedup_field_specs,
)


def promote_draft_links(
    draft_links: Sequence[DraftLinkSpec],
    *,
    hub_cert_by_name: Mapping[str, CertifiedHubSpec],
    profile_cols_by_table: Mapping[str, set[str]],
    col_idx: Mapping[tuple[str, str], ColumnProfile],
    hub_recipes_by_table: dict[str, list[HashRecipeSpec]],
    filters: Mapping[str, PredicateNode],
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
) -> tuple[list[CertifiedLinkSpec], set[str]]:
    """Promote DraftLinkSpecs into CertifiedLinkSpecs using local + carried-forward Hub refs."""
    links_cert: list[CertifiedLinkSpec] = []
    skipped_sal_links: set[str] = set()
    for lnk in draft_links:
        if lnk.link_kind == "SAME_AS" and not should_emit_sal(lnk):
            skipped_sal_links.add(lnk.link_name)
            continue
        slug = (
            lnk.link_name.removeprefix("lnk_")
            .removeprefix("t_lnk_")
            .removeprefix("sal_")
            .removeprefix("hal_")
        )
        hk_col = (
            f"hk_{lnk.link_name}"
            if lnk.link_name.startswith(("sal_", "hal_"))
            else f"hk_{slug}"
        )
        zone: ZoneId = (
            "Z3" if lnk.link_kind == "SAME_AS" or lnk.link_name.startswith("sal_") else "Z2"
        )
        flt_ast = filters.get(lnk.link_name)
        req_review: Literal["APPROVED"] | None = (
            "APPROVED" if lnk.link_kind == "UNSTRUCTURED_EXTRACTION_LINK" else None
        )
        tbl0 = lnk.source_bindings[0].table_id if lnk.source_bindings else lnk.link_name
        load_sem = LoadSemanticsSpec(
            source_table_id=tbl0,
            filter_ast=flt_ast,
            require_review_status=req_review,
        )
        bindings_l: list[SourceBindingSpec] = []
        for bl in lnk.source_bindings:
            tbl_cols = profile_cols_by_table.get(bl.table_id, set())
            bl_recipe = build_link_binding_hash_recipe(
                lnk,
                bl,
                hk_col=hk_col,
                hub_cert_by_name=hub_cert_by_name,
                col_idx=col_idx,
                tbl_cols=tbl_cols,
            )
            table_recipes = hub_recipes_by_table.setdefault(bl.table_id, [])
            table_recipes.append(bl_recipe)
            sanitized_maps = sanitize_link_col_mappings(
                bl.col_mappings,
                hk_col=hk_col,
                participants=lnk.participants,
                table_recipes=table_recipes,
            )
            existing_targets = {r.target_col for r in table_recipes}
            p_null_by_role = {
                ps.role_name: (ps.is_nullable is True) for ps in bl_recipe.participant_specs
            }
            for p in lnk.participants:
                needed_col = sanitized_maps.get(p.fk_col_name, p.fk_col_name)
                if needed_col in existing_targets:
                    if p_null_by_role.get(p.role_name):
                        for idx_r, rec in enumerate(table_recipes):
                            if (
                                rec.target_col == needed_col
                                and rec.recipe_kind == "HUB_HK"
                                and not rec.is_optional_inapplicable
                            ):
                                table_recipes[idx_r] = rec.model_copy(
                                    update={"is_optional_inapplicable": True}
                                )
                    continue
                synth = synthesize_link_fk_recipe(
                    needed_col=needed_col,
                    participant=p,
                    link_binding=bl,
                    ref_hub=hub_cert_by_name.get(p.hub_name),
                    col_idx=col_idx,
                    tbl_cols=tbl_cols,
                )
                if synth is not None:
                    table_recipes.append(synth)
                    existing_targets.add(needed_col)
            bindings_l.append(
                SourceBindingSpec(
                    source_id=bl.source_id,
                    table_id=bl.table_id,
                    col_mappings=sanitized_maps,
                    hash_recipe=bl_recipe,
                    load_semantics=LoadSemanticsSpec(
                        source_table_id=bl.table_id,
                        filter_ast=flt_ast,
                        require_review_status=req_review,
                    ),
                    doc_citations=list(bl.doc_citations),
                    mcp_evidence=list(bl.mcp_evidence),
                )
            )
        lnk_recipe = (
            bindings_l[0].hash_recipe
            if bindings_l and bindings_l[0].hash_recipe is not None
            else build_link_binding_hash_recipe(
                lnk,
                None,
                hk_col=hk_col,
                hub_cert_by_name=hub_cert_by_name,
                col_idx=col_idx,
                tbl_cols=set(),
            )
        )
        col_specs_l: list[FieldSpec] = [
            (hk_col, "FIXED_BINARY_32", False, False, "HASH_KEY"),
            *(
                (p.fk_col_name, "FIXED_BINARY_32", False, False, "HASH_FK")
                for p in lnk.participants
            ),
            ("load_dts", "TIMESTAMP_UTC_US", False, False, "AUDIT_DTS"),
            ("rec_src", "UTF8_STRING", False, False, "AUDIT_SRC"),
            *((dk, "UTF8_STRING", False, False, "DEGENERATE_KEY") for dk in lnk.degenerate_keys),
            *(
                (a.name, a.logical_type, a.nullable, a.is_pii, a.classification_tag)
                for a in lnk.attributes
            ),
        ]
        links_cert.append(
            CertifiedLinkSpec(
                link_name=lnk.link_name,
                relationship_uri=lnk.relationship_uri,
                zone_id=zone,
                link_kind=lnk.link_kind,
                participants=list(lnk.participants),
                driving_hub=lnk.driving_hub,
                degenerate_keys=list(lnk.degenerate_keys),
                source_bindings=bindings_l,
                attributes=list(lnk.attributes),
                columns=assign_ir_fields(
                    lnk.link_name,
                    dedup_field_specs(col_specs_l),
                    prior_field_ids=prior_fids,
                    hwm_map=hwm_map,
                ),
                hash_recipe=lnk_recipe,
                load_semantics=load_sem,
                physical_hints=PhysicalLayoutHints(
                    cluster_by_cols=[hk_col], iceberg_tags={"zone": zone}
                ),
            )
        )
    return links_cert, skipped_sal_links


def promote_draft_satellites(
    draft_sats: Sequence[DraftSatelliteSpec],
    *,
    skipped_sal_links: set[str],
    hub_names: set[str],
    hub_cert_by_name: Mapping[str, CertifiedHubSpec],
    link_cert_by_name: Mapping[str, CertifiedLinkSpec],
    profile_cols_by_table: Mapping[str, set[str]],
    col_idx: Mapping[tuple[str, str], ColumnProfile],
    hub_recipes_by_table: dict[str, list[HashRecipeSpec]],
    dedup_map: Mapping[str, Sequence[str]],
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
) -> list[CertifiedSatelliteSpec]:
    """Promote DraftSatelliteSpecs into CertifiedSatelliteSpecs with CDK & hash_diff recipes."""
    link_kind_by_name = {name: lnk.link_kind for name, lnk in link_cert_by_name.items()}
    sats_cert: list[CertifiedSatelliteSpec] = []
    for sat in draft_sats:
        if sat.sat_kind == "ESAT" and sat.parent_name in skipped_sal_links:
            continue
        sb0 = sat.source_bindings[0] if sat.source_bindings else None
        src_id = sb0.source_id if sb0 else "unknown_source"
        tbl_id = sb0.table_id if sb0 else sat.sat_name
        p_ent = hub_cert_by_name.get(sat.parent_name) or link_cert_by_name.get(sat.parent_name)
        if p_ent is not None:
            parent_hk = p_ent.hk_col_name
        elif sat.parent_name in hub_names:
            parent_hk = f"hk_{sat.parent_name.removeprefix('hub_')}"
        elif sat.parent_name.startswith(("sal_", "hal_")):
            parent_hk = f"hk_{sat.parent_name}"
        else:
            parent_hk = f"hk_{sat.parent_name.removeprefix('lnk_').removeprefix('t_lnk_')}"
        sat_cmaps = sb0.col_mappings if sb0 is not None else {}
        applied_excl: set[str] = set()
        if sat.applied_dts_col:
            applied_excl = {
                sat.applied_dts_col,
                sat_cmaps.get(sat.applied_dts_col, sat.applied_dts_col),
            }
        sat_attrs = [
            a
            for a in sat.attributes
            if a.name not in applied_excl and sat_cmaps.get(a.name, a.name) not in applied_excl
        ]
        attr_names = {a.name for a in sat_attrs}
        rev_cmaps = {
            src_c: canon_c
            for sb in sat.source_bindings
            for canon_c, src_c in sb.col_mappings.items()
        }
        eff_cdks = list(
            dict.fromkeys(
                rev_cmaps[cdk] if (cdk not in attr_names and cdk in rev_cmaps) else cdk
                for cdk in sat.child_dependent_keys
            )
        )
        if sat.sat_kind == "MAS" or eff_cdks:
            cdk_set = set(eff_cdks)
            updated_attrs: list[DraftField] = [
                (
                    a.model_copy(update={"nullable": False})
                    if (a.name in cdk_set and a.nullable)
                    else a
                )
                for a in sat_attrs
            ]
            seen_attrs = {a.name for a in updated_attrs}
            for cdk in eff_cdks:
                if cdk in seen_attrs:
                    continue
                src_col: ColumnProfile | None = None
                for bs in sat.source_bindings:
                    mapped_name = bs.col_mappings.get(cdk, cdk)
                    src_col = col_idx.get((bs.table_id, mapped_name)) or col_idx.get(
                        (bs.table_id, cdk)
                    )
                    if src_col is None:
                        m_cf = mapped_name.casefold()
                        src_col = next(
                            (
                                c
                                for (tid_k, cname_k), c in col_idx.items()
                                if tid_k == bs.table_id and cname_k.casefold() == m_cf
                            ),
                            None,
                        )
                    if src_col is not None:
                        break
                updated_attrs.insert(
                    0,
                    DraftField(
                        name=cdk,
                        logical_type=(
                            map_sql_to_portable_type(src_col.sql_type)
                            if src_col is not None
                            else "UTF8_STRING"
                        ),
                        nullable=False,
                        is_pii=False,
                        classification_tag="CDK",
                    ),
                )
                seen_attrs.add(cdk)
            sat_attrs = updated_attrs
        cdk_src_by_table: dict[str, dict[str, str]] = {}
        for bs in sat.source_bindings:
            extra_cmaps = dict(bs.col_mappings)
            tbl_cols_set = profile_cols_by_table.get(bs.table_id, set())
            for cdk in eff_cdks:
                if cdk not in extra_cmaps and tbl_cols_set:
                    if cdk in tbl_cols_set:
                        extra_cmaps[cdk] = cdk
                    elif (
                        m_ci := next(
                            (cn for cn in tbl_cols_set if cn.casefold() == cdk.casefold()),
                            None,
                        )
                    ) is not None:
                        extra_cmaps[cdk] = m_ci
            cdk_src_by_table[bs.table_id] = extra_cmaps
        eff_cmaps = cdk_src_by_table.get(tbl_id, sat_cmaps)
        payload_cols = sorted(
            {eff_cmaps.get(a.name, a.name) for a in sat_attrs}
            | (
                {eff_cmaps.get(cdk, cdk) for cdk in eff_cdks}
                if (sat.sat_kind == "MAS" or bool(eff_cdks))
                else set()
            )
        )
        sat_recipe = (
            HashRecipeSpec(
                target_col="hash_diff",
                recipe_kind="SAT_HASH_DIFF",
                source_columns=payload_cols,
                sort_alphabetically=True,
                key_columns=[parent_hk],
            )
            if sat.sat_kind != "ESAT"
            else None
        )
        if sat_recipe is not None and sb0 is not None:
            hub_recipes_by_table.setdefault(tbl_id, []).append(sat_recipe)
        is_sal_esat = sat.sat_kind == "ESAT" and (
            sat.parent_name.startswith("sal_")
            or link_kind_by_name.get(sat.parent_name) == "SAME_AS"
        )
        s_zone: ZoneId = "Z3" if is_sal_esat else "Z2"
        sat_dedup = list(dedup_map.get(sat.sat_name, ()))
        ref_hub = hub_cert_by_name.get(sat.parent_name)
        for bs in sat.source_bindings:
            tbl_recs = hub_recipes_by_table.setdefault(bs.table_id, [])
            if ref_hub is not None and not any(r.target_col == parent_hk for r in tbl_recs):
                tbl_cols = profile_cols_by_table.get(bs.table_id, set())
                cand = next(
                    (
                        hb.hash_recipe
                        for hb in ref_hub.source_bindings
                        if hb.hash_recipe is not None
                        and (
                            not tbl_cols
                            or all(c in tbl_cols for c in hb.hash_recipe.source_columns)
                        )
                    ),
                    None,
                )
                if cand is None and ref_hub.hash_recipe is not None:
                    resolved = [
                        bs.col_mappings.get(c, c) for c in ref_hub.hash_recipe.source_columns
                    ]
                    if not tbl_cols or all(c in tbl_cols for c in resolved):
                        cand = ref_hub.hash_recipe.model_copy(
                            update={"source_columns": resolved, "key_columns": resolved}
                        )
                if cand is not None:
                    tbl_recs.append(cand)
        bindings_s = [
            SourceBindingSpec(
                source_id=bs.source_id,
                table_id=bs.table_id,
                col_mappings=cdk_src_by_table.get(bs.table_id, dict(bs.col_mappings)),
                hash_recipe=sat_recipe,
                load_semantics=LoadSemanticsSpec(
                    source_table_id=bs.table_id,
                    dedup_order_cols=sat_dedup,
                ),
                doc_citations=list(bs.doc_citations),
                mcp_evidence=list(bs.mcp_evidence),
            )
            for bs in sat.source_bindings
        ]
        col_specs_s: list[FieldSpec] = [
            (parent_hk, "FIXED_BINARY_32", False, False, "HASH_KEY"),
            ("load_dts", "TIMESTAMP_UTC_US", False, False, "AUDIT_DTS"),
            ("rec_src", "UTF8_STRING", False, False, "AUDIT_SRC"),
        ]
        if sat_recipe is not None:
            col_specs_s.append(("hash_diff", "FIXED_BINARY_32", False, False, "HASH_DIFF"))
        if sat.is_bitemporal and sat.applied_dts_col:
            col_specs_s.append(
                (sat.applied_dts_col, "TIMESTAMP_UTC_US", False, False, "APPLIED_DTS")
            )
        for a in sat_attrs:
            col_specs_s.append((a.name, a.logical_type, a.nullable, a.is_pii, a.classification_tag))
        sats_cert.append(
            CertifiedSatelliteSpec(
                sat_name=sat.sat_name,
                zone_id=s_zone,
                sat_kind=sat.sat_kind,
                parent_name=sat.parent_name,
                source_id=src_id,
                source_table_id=tbl_id,
                source_bindings=bindings_s,
                extends_sat_name=sat.extends_sat_name,
                companion_epoch=sat.companion_epoch,
                is_bitemporal=sat.is_bitemporal,
                applied_dts_col=sat.applied_dts_col,
                load_mode=sat.load_mode,
                child_dependent_keys=eff_cdks,
                driving_keys=list(sat.driving_keys),
                immutable_payload_fields=list(sat.immutable_payload_fields),
                attributes=sat_attrs,
                columns=assign_ir_fields(
                    sat.sat_name,
                    dedup_field_specs(col_specs_s),
                    prior_field_ids=prior_fids,
                    hwm_map=hwm_map,
                ),
                hash_recipe=sat_recipe,
                load_semantics=LoadSemanticsSpec(
                    source_table_id=tbl_id,
                    dedup_order_cols=sat_dedup,
                ),
                physical_hints=PhysicalLayoutHints(
                    cluster_by_cols=[parent_hk, "load_dts"],
                    iceberg_tags={"zone": s_zone, "sat_kind": sat.sat_kind},
                ),
            )
        )
    return sats_cert


def lower_draft_marts(
    draft_marts: Sequence[DraftMartViewSpec],
    *,
    existing_view_names: set[str],
    hubs_by_name: Mapping[str, CertifiedHubSpec],
    links_by_name: Mapping[str, CertifiedLinkSpec],
    sats_cert: Sequence[CertifiedSatelliteSpec],
    prior_fids: Mapping[str, Mapping[str, int]],
    hwm_map: Mapping[str, int],
    prior_sats: Sequence[CertifiedSatelliteSpec] = (),
) -> list[MartViewSpec]:
    """Lower Stage-3B DraftMartViewSpec entries into MartViewSpecs deduplicated by view_name."""
    ent_cols: dict[str, dict[str, FieldSpec]] = {}
    for ent_name, cols in (
        *((h.hub_name, h.columns) for h in hubs_by_name.values()),
        *((lk.link_name, lk.columns) for lk in links_by_name.values()),
        *((s.sat_name, s.columns) for s in prior_sats),
        *((s.sat_name, s.columns) for s in sats_cert),
    ):
        ent_cols[ent_name] = {
            c.name: (c.name, c.logical_type, c.nullable, c.is_pii, c.classification_tag)
            for c in cols
        }
    seen = set(existing_view_names)
    out: list[MartViewSpec] = []
    for dm in draft_marts:
        if dm.mart_name in seen:
            continue
        root_ent = hubs_by_name.get(dm.root_entity) or links_by_name.get(dm.root_entity)
        if root_ent is not None:
            root_hk = root_ent.hk_col_name
        elif dm.root_entity.startswith(("sal_", "hal_")):
            root_hk = f"hk_{dm.root_entity}"
        else:
            slug = dm.root_entity.removeprefix("hub_").removeprefix("lnk_").removeprefix("t_lnk_")
            root_hk = f"hk_{slug}"
        lookup_cols: dict[str, FieldSpec] = {}
        for en in (dm.root_entity, *dm.joined_entities):
            for cn, sp in ent_cols.get(en, {}).items():
                lookup_cols.setdefault(cn, sp)
        if dm.select_exprs:
            sel_exprs = dict(dm.select_exprs)
            col_specs_dm: list[FieldSpec] = [
                lookup_cols.get(
                    cn,
                    (cn, "FIXED_BINARY_32", False, False, "HASH_KEY")
                    if cn == root_hk
                    else (cn, "UTF8_STRING", True, False, None),
                )
                for cn in sel_exprs
            ]
        else:
            sel_exprs = {root_hk: f"{_q_id(dm.root_entity)}.{_q_id(root_hk)}"}
            col_specs_dm = [(root_hk, "FIXED_BINARY_32", False, False, "HASH_KEY")]
        out.append(
            MartViewSpec(
                view_name=dm.mart_name,
                zone_id=dm.zone_id,
                view_kind=dm.view_kind,
                root_entity=dm.root_entity,
                joined_entities=list(dm.joined_entities),
                columns=assign_ir_fields(
                    dm.mart_name,
                    dedup_field_specs(col_specs_dm),
                    prior_field_ids=prior_fids,
                    hwm_map=hwm_map,
                ),
                select_exprs=sel_exprs,
                dedup_field_specs=list(dm.dedup_field_specs),
            )
        )
        seen.add(dm.mart_name)
    return out


__all__ = ["lower_draft_marts", "promote_draft_links", "promote_draft_satellites"]
