"""Dry-run explain_run_scope impact calculation split from _conformance_mount_svc (D16)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from opendv.modeling._stage3b_z3 import should_run_stage3b
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import STEP4_DEFAULT_BUDGET, scale_budget_by_dirty_columns
from opendv.models.project_spi import WaveRecord
from opendv.models.sources import TableProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import ExplainScopeResp, MountedEpochDiff
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import load_source_profiles_for_wave
from opendv.service._wave_doc_resolve import resolve_sealed_wave_pin
from opendv.service.workflows._vault_conformance import (
    load_conformance_and_mounts,
    resolve_registry_hub_table_ids,
)
from opendv.service.workflows._vault_requests import resolve_target_and_prior_wave
from opendv.sources import cluster_tables
from opendv.verifier._l1_overlay_helpers import invalidate_transitive_z3_z4


def _table_schema_sig(tbl: TableProfile) -> tuple[Any, ...]:
    cols = tuple(
        sorted(
            (c.col_name, str(c.sql_type), bool(c.is_pk), str(c.fk_ref or ""))
            for c in tbl.columns
        )
    )
    return (tbl.table_name, cols)


def _load_wave_ir(
    project_service: ProjectService, project_id: str, wave: WaveRecord | None
) -> CertifiedVaultIR | None:
    if wave is None:
        return None
    rev_id = wave.active_vault_ir_rev_id
    if rev_id is None and wave.status == "SEALED":
        pin = resolve_sealed_wave_pin(project_service, project_id, wave.wave_id, role="vault_ir")
        rev_id = pin.revision_id if pin is not None else None
    if rev_id is None:
        return None
    env = project_service.get_artifact(project_id, revision_id=rev_id, include_payload=True)
    return CertifiedVaultIR.model_validate(env.payload) if env.payload is not None else None


def compute_explain_run_scope(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    workspace_root: Path,
    project_id: str,
    *,
    wave_id: str | None = None,
    full_rebuild: bool = False,
    registry_path: Path | str | None = None,
    max_tables_per_shard: int = 40,
    max_cols_per_shard: int = 150,
    is_remote_request: bool = False,
) -> ExplainScopeResp:
    """Compute dry-run dirty/clean scope, impacted clusters, Z3 invalidations, and budget est."""
    from opendv.service.workflows._conformance_mount_svc import diff_mounted_contracts

    _ = runtime_store
    view = project_service.get_project_view(project_id)
    target_wave, prior_wave = resolve_target_and_prior_wave(view, wave_id)
    eff_wave_id = target_wave.wave_id if target_wave is not None else None
    _, profiles = load_source_profiles_for_wave(project_service, project_id, wave_id=eff_wave_id)
    all_tables = [t for p in profiles if p.tables for t in p.tables]
    all_by_id = {t.table_id: t for t in all_tables}
    prior_ir = _load_wave_ir(project_service, project_id, prior_wave)
    prior_sigs: dict[str, tuple[Any, ...]] = {}
    if prior_wave is not None:
        _, p_profs = load_source_profiles_for_wave(
            project_service, project_id, wave_id=prior_wave.wave_id
        )
        prior_sigs = {t.table_id: _table_schema_sig(t) for p in p_profs for t in p.tables}

    ont: GraphAOntology | None = None
    ont_rev = (
        target_wave.ontology_rev_id
        if target_wave is not None and target_wave.ontology_rev_id
        else view.active_ontology_rev_id
    )
    if ont_rev is not None:
        oenv = project_service.get_artifact(project_id, revision_id=ont_rev, include_payload=True)
        if oenv.payload is not None:
            ont = GraphAOntology.model_validate(oenv.payload)

    conf_pack, mounts, _ = load_conformance_and_mounts(project_service, project_id, target_wave)
    epoch_diffs = diff_mounted_contracts(
        project_service,
        project_id,
        registry_path=registry_path,
        wave_id=eff_wave_id,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
    )

    if full_rebuild or prior_ir is None:
        dirty_tables = sorted(all_by_id)
        clean_tables: list[str] = []
    else:
        prior_ir_tables = (
            {sb.table_id for h in prior_ir.hubs for sb in h.source_bindings}
            | {sb.table_id for lk in prior_ir.links for sb in lk.source_bindings}
            | {
                tid
                for sat in prior_ir.satellites
                for tid in (sat.source_table_id, *(sb.table_id for sb in sat.source_bindings))
                if tid
            }
        )
        dropped_tables = prior_ir_tables - set(all_by_id)
        changed_tables = {
            tid for tid, tbl in all_by_id.items() if prior_sigs.get(tid) != _table_schema_sig(tbl)
        }
        dirty_tables = sorted(changed_tables | dropped_tables)
        dirty_set_pre = set(dirty_tables)
        clean_tables = sorted(tid for tid in all_by_id if tid not in dirty_set_pre)

    dirty_set = set(dirty_tables)
    impacted_clusters: list[str] = []
    if all_tables:
        reg_hub_ids = resolve_registry_hub_table_ids(conf_pack, mounts, ont, all_tables)
        all_ovs = [o for p in profiles for o in p.pk_containment_overlaps]
        clustered = cluster_tables(
            all_tables, containment_overlaps=all_ovs, registry_hub_table_ids=reg_hub_ids
        )
        impacted_clusters = sorted(
            {
                clustered.table_to_cluster[tid]
                for tid in dirty_set
                if tid in clustered.table_to_cluster
            }
        )

    dirty_entities: list[str] = []
    carried_entities: list[str] = []
    invalidated_z3: list[str] = []
    if prior_ir is not None and not full_rebuild:
        inv_z2: set[str] = set()
        all_z2: set[str] = set()
        for h in prior_ir.hubs:
            all_z2.add(h.hub_name)
            if {sb.table_id for sb in h.source_bindings} & dirty_set:
                inv_z2.add(h.hub_name)
        for lk in prior_ir.links:
            all_z2.add(lk.link_name)
            if {sb.table_id for sb in lk.source_bindings} & dirty_set:
                inv_z2.add(lk.link_name)
        for sat in prior_ir.satellites:
            all_z2.add(sat.sat_name)
            if sat.source_table_id in dirty_set or (
                {sb.table_id for sb in sat.source_bindings} & dirty_set
            ):
                inv_z2.add(sat.sat_name)
        inv_pits, inv_bvs, inv_marts = invalidate_transitive_z3_z4(
            prior_ir, inv_z2, set(), set(), set()
        )
        all_z3_z4 = (
            {pb.object_name for pb in prior_ir.pit_bridges}
            | {bv.sat_name for bv in prior_ir.business_rule_sats}
            | {mv.view_name for mv in prior_ir.information_marts}
        )
        invalidated_z3 = sorted(inv_pits | inv_bvs | inv_marts)
        dirty_entities = sorted(inv_z2 | inv_pits | inv_bvs | inv_marts)
        carried_entities = sorted((all_z2 | all_z3_z4) - set(dirty_entities))
    elif prior_ir is not None and full_rebuild:
        z3_z4 = (
            {pb.object_name for pb in prior_ir.pit_bridges}
            | {bv.sat_name for bv in prior_ir.business_rule_sats}
            | {mv.view_name for mv in prior_ir.information_marts}
        )
        invalidated_z3 = sorted(z3_z4)
        dirty_entities = sorted(
            {h.hub_name for h in prior_ir.hubs}
            | {lk.link_name for lk in prior_ir.links}
            | {sat.sat_name for sat in prior_ir.satellites}
            | z3_z4
        )

    has_zone3_consumer = bool(mounts and not all_tables)
    skip_stage3a = has_zone3_consumer or (
        not full_rebuild and prior_ir is not None and not dirty_tables
    )
    dirty_cols = sum(len(all_by_id[tid].columns) for tid in dirty_tables if tid in all_by_id)
    est_shards = (
        0
        if skip_stage3a
        else max(
            1 if dirty_tables else 0,
            math.ceil(len(dirty_tables) / max(1, max_tables_per_shard)),
            math.ceil(dirty_cols / max(1, max_cols_per_shard)),
        )
    )
    cqs = ont.competency_questions if ont is not None else ()
    has_z3 = should_run_stage3b(
        stage3a_sharded=est_shards > 1,
        table_count=len(dirty_tables),
        column_count=dirty_cols,
        mounted_contracts=mounts,
        competency_questions=cqs,
        has_zone3_consumer=has_zone3_consumer,
        has_zone3_rules=bool(prior_ir and (prior_ir.pit_bridges or prior_ir.business_rule_sats)),
    )
    if est_shards == 0 and not has_z3:
        est_tokens = 0
    else:
        scaled = scale_budget_by_dirty_columns(STEP4_DEFAULT_BUDGET, max(1, dirty_cols))
        est_tokens = scaled.max_tokens + (30_000 if has_z3 else 0)
    return ExplainScopeResp(
        dirty_tables=dirty_tables,
        clean_tables=clean_tables,
        invalidated_z3=invalidated_z3,
        estimated_shards=est_shards,
        estimated_tokens=est_tokens,
        impacted_clusters=impacted_clusters,
        dirty_entities=dirty_entities,
        carried_forward_entities=carried_entities,
        skip_stage3a=skip_stage3a,
        has_zone3_consumer=has_zone3_consumer,
        full_rebuild=full_rebuild,
        mounted_epoch_diffs=[MountedEpochDiff.model_validate(d) for d in epoch_diffs],
    )


__all__ = ["compute_explain_run_scope"]
