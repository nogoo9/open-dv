"""Z0..Z4 promotion from post-L1 DraftVaultIR into CertifiedVaultIR.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from opendv.models.ontology import GraphAOntology
from opendv.models.project import EvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    DraftField,
    DraftVaultIR,
    PredicateNode,
    map_sql_to_portable_type,
)
from opendv.models.vault_ir_certified import (
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    LoadSemanticsSpec,
    PhysicalLayoutHints,
    RefTableSpec,
    SchemaWaveDelta,
    SeedRecordsSpec,
    SourceBindingSpec,
    ZoneId,
)
from opendv.verifier._l1_alg_a2 import materialize_bound_ontology_enums
from opendv.verifier._l1_hub_promote_helpers import promote_draft_hubs
from opendv.verifier._l1_link_promote_helpers import (
    build_link_binding_hash_recipe,
    lower_draft_bridges,
    sanitize_link_col_mappings,
    should_emit_sal,
    synthesize_link_fk_recipe,
)
from opendv.verifier._l1_z3_builders import promote_business_rule_sats
from opendv.verifier._l1_zone_builders import (
    FieldSpec,
    assign_ir_fields,
    build_z0_z1_specs,
    build_z3_z4_specs,
    collect_prior_field_ids,
    dedup_field_specs,
    register_virtual_z1_columns,
)


def _collect_locked_entity_names(locks: EvolutionLockSpec | None) -> list[str]:
    """Return sorted locked Hub, Link, and Satellite names across legacy and v2.1 lock specs."""
    if locks is None:
        return []
    return sorted(
        set(locks.locked_hub_bks.keys())
        | set(locks.locked_links.keys())
        | set(locks.locked_sat_hash_diffs.keys())
        | set(locks.locked_hub_specs.keys())
        | set(locks.locked_link_specs.keys())
        | set(locks.locked_sat_specs.keys())
    )


def promote_draft_to_certified(
    draft: DraftVaultIR,
    *,
    profiles: Sequence[SourceProfile] = (),
    ontology: GraphAOntology | None = None,
    low_cardinality_strategy: Literal["auto_ref_table", "keep_in_satellite"] = "auto_ref_table",
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    ref_tables: Sequence[RefTableSpec] = (),
    link_filters: Mapping[str, PredicateNode] | None = None,
    z1_lineage_overrides: Mapping[str, Mapping[str, str]] | None = None,
    dedup_order_cols_by_sat: Mapping[str, Sequence[str]] | None = None,
) -> CertifiedVaultIR:
    """Promote post-L1 DraftVaultIR into CertifiedVaultIR across Zones Z0..Z4."""
    hwm_map = locks.iceberg_high_water_marks if locks else {}
    prior_fids = collect_prior_field_ids(prior_ir)
    filters = link_filters or {}
    z1_ovr = z1_lineage_overrides or {}
    dedup_map = dedup_order_cols_by_sat or {}
    hub_recipes_by_table: dict[str, list[HashRecipeSpec]] = {}
    col_idx: dict[tuple[str, str], ColumnProfile] = {}
    tbl_idx: dict[str, TableProfile] = {}
    profile_cols_by_table: dict[str, set[str]] = {}
    for prof in profiles:
        for tbl in prof.tables:
            tbl_idx[tbl.table_id] = tbl
            profile_cols_by_table[tbl.table_id] = {c.col_name for c in tbl.columns}
            for col in tbl.columns:
                col_idx[(tbl.table_id, col.col_name)] = col
    register_virtual_z1_columns(draft.staging_specs, profile_cols_by_table, col_idx)

    hubs_cert = promote_draft_hubs(
        draft.hubs,
        prior_field_ids=prior_fids,
        hwm_map=hwm_map,
        hub_recipes_by_table=hub_recipes_by_table,
    )

    hub_cert_by_name = {h.hub_name: h for h in hubs_cert}
    links_cert: list[CertifiedLinkSpec] = []
    skipped_sal_links: set[str] = set()

    for lnk in draft.links:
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

    hub_names = {h.hub_name for h in draft.hubs}
    link_cert_by_name = {lnk.link_name: lnk for lnk in links_cert}
    link_kind_by_name = {lnk.link_name: lnk.link_kind for lnk in links_cert}
    sats_cert: list[CertifiedSatelliteSpec] = []
    for sat in draft.satellites:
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

    bronze_tables, staging_views = build_z0_z1_specs(
        profiles,
        hub_recipes_by_table,
        z1_ovr,
        prior_fids=prior_fids,
        hwm_map=hwm_map,
        hubs=draft.hubs,
        staging_specs=draft.staging_specs,
    )
    pit_bridges, marts = build_z3_z4_specs(
        hubs_cert,
        sats_cert,
        links_cert,
        prior_fids=prior_fids,
        hwm_map=hwm_map,
        draft_pits=draft.pits,
    )
    bridge_specs = lower_draft_bridges(draft.bridges, hubs_cert, links_cert)
    pit_bridges = [*pit_bridges, *bridge_specs]

    wave_delta: SchemaWaveDelta | None = None
    if draft.wave_number >= 2:
        from_w = (
            locks.wave_number
            if locks and locks.wave_number < draft.wave_number
            else draft.wave_number - 1
        )
        locked_ents = _collect_locked_entity_names(locks)
        ext_names = [cs.sat_name for cs in sats_cert if cs.extends_sat_name is not None]
        added_ents = [
            *(ch.hub_name for ch in hubs_cert if ch.hub_name not in locked_ents),
            *(lnk.link_name for lnk in links_cert if lnk.link_name not in locked_ents),
            *(
                cs.sat_name
                for cs in sats_cert
                if cs.sat_name not in locked_ents and cs.extends_sat_name is None
            ),
        ]
        wave_delta = SchemaWaveDelta(
            from_wave=from_w,
            to_wave=draft.wave_number,
            added_entities=sorted(added_ents),
            added_sat_extensions=sorted(ext_names),
            locked_entities=locked_ents,
        )

    final_ref_tables = (
        materialize_bound_ontology_enums(
            ontology,
            ref_tables,
            draft.hubs,
            col_idx,
            tbl_idx,
            max_enum_cardinality=0 if low_cardinality_strategy == "keep_in_satellite" else 50,
        )
        if ontology is not None
        else list(ref_tables)
    )

    return CertifiedVaultIR(
        project_id=draft.project_id,
        ontology_version=draft.ontology_version,
        wave_number=draft.wave_number,
        bronze_tables=bronze_tables,
        staging_views=staging_views,
        hubs=hubs_cert,
        links=links_cert,
        satellites=sats_cert,
        reference_tables=final_ref_tables,
        pit_bridges=pit_bridges,
        business_rule_sats=promote_business_rule_sats(
            draft.business_rule_sats,
            hubs_cert,
            links_cert,
            prior_fids=prior_fids,
            hwm_map=hwm_map,
            prior_bv_sats=prior_ir.business_rule_sats if prior_ir else (),
        ),
        information_marts=marts,
        seed_records=SeedRecordsSpec(),
        column_triage=list(draft.column_triage),
        justifications=list(draft.justifications),
        wave_delta=wave_delta,
    )


__all__ = ["promote_draft_to_certified"]
