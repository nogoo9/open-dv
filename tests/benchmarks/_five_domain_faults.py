"""Gate 4 DuckDB Prover, V5 Evolution Traps, and Metamorphic MR-1..3 checks."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

from opendv.models.diagnostics import IRProverReport
from opendv.models.eval_matrix import ProverEvolutionFaultMetrics
from opendv.models.key_digests import digest_scalar, digest_tuple, normalize_salt
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    PitBridgeSpec,
)
from opendv.storage.prover._metamorphic_probes import (
    probe_mr1_permutation_and_microbatch_invariance,
    probe_mr2_k_step_idempotency_and_monotonic_append,
    probe_mr3_attribute_order_hash_diff_invariance,
)
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.verifier import build_evolution_lock_from_certified
from opendv.verifier._v5_evolution import verify_v5_evolution


def is_ir_prover_passed(rep: IRProverReport) -> bool:
    """Return True iff every static AST, Gate V6 dynamic, and real-data invariant passed."""
    return (
        all(rep.dyn_results.values())
        and all(rep.schema_proof_results.values())
        and not any(v.severity in ("ERROR", "BLOCKER") for v in rep.ast_violations)
        and all(r.status != "FAIL" for r in rep.real_data_proof_results.values())
    )


def _subgraph_for_link(
    ir: CertifiedVaultIR, lnk: CertifiedLinkSpec
) -> tuple[CertifiedVaultIR, str]:
    hub_names = {p.hub_name for p in lnk.participants}
    hubs = [h for h in ir.hubs if h.hub_name in hub_names]
    tids = {sb.table_id for sb in lnk.source_bindings} | {
        bk.table_id for h in hubs for bk in h.business_keys
    }
    brz = [b for b in ir.bronze_tables if b.source_table_id in tids]
    stg = [s for s in ir.staging_views if s.source_table_id in tids]
    sub = CertifiedVaultIR(
        project_id=ir.project_id,
        ontology_version=ir.ontology_version,
        wave_number=ir.wave_number,
        bronze_tables=brz,
        staging_views=stg,
        hubs=hubs,
        links=[lnk],
    )
    h0 = next(h for h in hubs if h.hub_name == lnk.participants[0].hub_name)
    return sub, h0.business_keys[0].table_id


def _run_trap_pass1_keyspace_mismatch(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile]
) -> bool:
    hub_by_name = {h.hub_name: h for h in ir.hubs}
    picked: tuple[CertifiedLinkSpec, int, str] | None = None
    for k in ir.links:
        if k.link_kind == "SAME_AS" or not k.source_bindings:
            continue
        sb_tid = k.source_bindings[0].table_id
        for idx, p in enumerate(k.participants):
            h = hub_by_name.get(p.hub_name)
            if h is not None:
                htid = p.target_hub_binding_table_id or h.business_keys[0].table_id
                if htid != sb_tid:
                    picked = (k, idx, htid)
                    break
        if picked is not None:
            break
    assert picked is not None
    lnk, p_idx, hub_tid = picked
    sub_ir, _ = _subgraph_for_link(ir, lnk)
    p0 = lnk.participants[p_idx]
    sb_tid = lnk.source_bindings[0].table_id
    src_col = p0.source_col_names[0]
    hub_bk_cols = {
        bk.col_name
        for h in sub_ir.hubs
        if h.hub_name == p0.hub_name
        for bk in h.business_keys
        if bk.table_id == hub_tid
    }
    mut_profiles: list[SourceProfile] = []
    for sp in profiles:
        new_tbls: list[TableProfile] = []
        for tp in sp.tables:
            cols = list(tp.columns)
            if tp.table_id == sb_tid:
                cols = [
                    c.model_copy(
                        update={
                            "sql_type": "INTEGER",
                            "sample_values": ["10001", "10002", "10003"],
                            "shape_stats": (
                                c.shape_stats.model_copy(update={"structural_patterns": {}})
                                if c.shape_stats is not None
                                else None
                            ),
                        }
                    )
                    if c.col_name == src_col
                    else c
                    for c in cols
                ]
            elif tp.table_id == hub_tid:
                cols = [
                    c.model_copy(
                        update={
                            "sql_type": "VARCHAR",
                            "sample_values": [
                                "0193a8f0-1a00-7b00-8c00-000000000001",
                                "0193a8f0-2a00-7b00-8c00-000000000002",
                                "0193a8f0-3a00-7b00-8c00-000000000003",
                            ],
                            "shape_stats": (
                                c.shape_stats.model_copy(update={"structural_patterns": {"uuid_v7": 1.0}})
                                if c.shape_stats is not None
                                else None
                            ),
                        }
                    )
                    if c.col_name in hub_bk_cols
                    else c
                    for c in cols
                ]
            new_tbls.append(tp.model_copy(update={"columns": cols}))
        mut_profiles.append(sp.model_copy(update={"tables": new_tbls}))

    rep = DuckDbProverAdapter(threads=1, timeout_seconds=90.0).prove(
        sub_ir, mut_profiles, real_row_proving=False
    )
    return not rep.dyn_results.get("DV-DYN-007", True)


def _run_trap_over_5k_digest_orphan(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    rows_by_table: dict[str, list[dict[str, Any]]],
) -> bool:
    lnk = next(
        k
        for k in ir.links
        if k.link_kind != "SAME_AS" and len(k.participants) >= 2 and k.source_bindings
    )
    sub_ir, hub_tid = _subgraph_for_link(ir, lnk)
    p0 = lnk.participants[0]
    hub = next(h for h in sub_ir.hubs if h.hub_name == p0.hub_name)
    hsb = next(s for s in hub.source_bindings if s.table_id == hub_tid)
    bk_cols = list(dict.fromkeys(hsb.col_mappings.values()))
    kspec = ",".join(bk_cols)
    lnk_tid = lnk.source_bindings[0].table_id
    salt = b"five-domain-5k-salt"
    sb = normalize_salt(salt)

    real_rows = rows_by_table.get(hub_tid, [])
    if len(bk_cols) == 1:
        digests = [digest_scalar(str(r.get(bk_cols[0], "")).strip(), salt_bytes=sb) for r in real_rows]
    else:
        digests = [
            digest_tuple([str(r.get(c, "")).strip() for c in bk_cols], salt_bytes=sb)
            for r in real_rows
        ]
    digests.extend(digest_scalar(f"SYNTH_WH_{i}", salt_bytes=sb) for i in range(5120))

    sub_rows = {
        b.source_table_id: list(rows_by_table.get(b.source_table_id, []))
        for b in sub_ir.bronze_tables
    }
    if sub_rows.get(lnk_tid):
        bad = dict(sub_rows[lnk_tid][0])
        bad[p0.source_col_names[0]] = "ORPHAN_UNMATCHED_KEY_999999"
        sub_rows[lnk_tid] = [*sub_rows[lnk_tid], bad]

    rep = DuckDbProverAdapter(threads=1, timeout_seconds=90.0).prove(
        sub_ir,
        profiles,
        source_rows_by_table=sub_rows,
        table_sample_flags={**{t: True for t in sub_rows}, hub_tid: False},
        target_key_digests_by_table={hub_tid: {kspec: digests}},
        capped_digest_keys_by_table={},
        proving_salt=salt,
        real_row_proving=True,
    )
    return not rep.dyn_results.get("DV-DYN-007", True)


def _run_trap_v5_composite_bk_reorder(ir: CertifiedVaultIR) -> bool:
    wave_lock = build_evolution_lock_from_certified(ir)
    target = next(
        (h for h in ir.hubs if len({b.canonical_col_name or b.col_name for b in h.business_keys}) >= 2),
        ir.hubs[0],
    )
    mut_hubs: list[CertifiedHubSpec] = []
    for h in ir.hubs:
        if h.hub_name == target.hub_name:
            if len(h.business_keys) >= 2:
                mut_hubs.append(h.model_copy(update={"business_keys": list(reversed(h.business_keys))}))
            else:
                b0 = h.business_keys[0]
                b1 = b0.model_copy(
                    update={"col_name": f"{b0.col_name}_extra", "canonical_col_name": f"{b0.col_name}_extra"}
                )
                mut_hubs.append(h.model_copy(update={"business_keys": [b0, b1]}))
        else:
            mut_hubs.append(h)
    diags = verify_v5_evolution(ir.model_copy(update={"hubs": mut_hubs}), locks=wave_lock, prior_ir=ir)
    return any(d.severity in ("ERROR", "BLOCKER") for d in diags)


def _run_trap_v5_bkcc_or_temporal_drift(ir: CertifiedVaultIR) -> bool:
    wave_lock = build_evolution_lock_from_certified(ir)
    bsat = next((s for s in ir.satellites if s.is_bitemporal), ir.satellites[0])
    mut_sats = [
        s.model_copy(update={"is_bitemporal": not s.is_bitemporal}) if s.sat_name == bsat.sat_name else s
        for s in ir.satellites
    ]
    mut_hubs = [
        h.model_copy(
            update={"business_keys": [bk.model_copy(update={"bkcc_value": "DRIFTED_BKCC"}) for bk in h.business_keys]}
        )
        if i == 0
        else h
        for i, h in enumerate(ir.hubs)
    ]
    diags = verify_v5_evolution(
        ir.model_copy(update={"hubs": mut_hubs, "satellites": mut_sats}), locks=wave_lock, prior_ir=ir
    )
    return any(d.severity in ("ERROR", "BLOCKER") for d in diags)


def _run_trap_retroactive_bitemporal_pit(
    ir: CertifiedVaultIR, profiles: Sequence[SourceProfile]
) -> bool:
    sat = next(
        (s for s in ir.satellites if s.is_bitemporal and s.applied_dts_col and s.parent_name.startswith("hub_")),
        next((s for s in ir.satellites if s.parent_name.startswith("hub_")), ir.satellites[0]),
    )
    hub = next((h for h in ir.hubs if h.hub_name == sat.parent_name), ir.hubs[0])
    bad_sat = sat.model_copy(
        update={
            "applied_dts_col": sat.applied_dts_col or "load_dts",
            "is_bitemporal": True,
            "hash_recipe": (
                sat.hash_recipe.model_copy(update={"source_columns": []})
                if sat.hash_recipe is not None
                else HashRecipeSpec(
                    recipe_kind="SAT_HASH_DIFF",
                    target_col="hash_diff",
                    source_columns=[],
                    sort_alphabetically=True,
                )
            ),
        }
    )
    bad_pit = PitBridgeSpec(
        object_name=f"pit_bad_{hub.hub_name.removeprefix('hub_')}",
        object_kind="PIT",
        zone_id="Z3",
        root_hub=hub.hub_name,
        root_entity_kind="HUB",
        target_satellites_or_links=[sat.sat_name],
        grain_cols=[hub.hk_col_name, "snapshot_dts"],
    )
    tids = {sat.source_table_id, *(bk.table_id for bk in hub.business_keys)}
    sub_ir = CertifiedVaultIR(
        project_id=ir.project_id,
        ontology_version=ir.ontology_version,
        wave_number=ir.wave_number,
        bronze_tables=[b for b in ir.bronze_tables if b.source_table_id in tids],
        staging_views=[s for s in ir.staging_views if s.source_table_id in tids],
        hubs=[hub],
        satellites=[bad_sat],
        pit_bridges=[bad_pit],
    )
    rep = DuckDbProverAdapter(threads=1, timeout_seconds=90.0).prove(
        sub_ir, profiles, real_row_proving=False
    )
    return any(not ok for ok in rep.dyn_results.values())


def build_mr2_disjoint_rows(
    ir: CertifiedVaultIR, rows_by_table: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """Build 1 fresh valid non-colliding disjoint row per Bronze table for MR-2 monotonicity."""
    bk_names = {bk.col_name for h in ir.hubs for bk in h.business_keys}
    bk_names |= {c for k in ir.links for p in k.participants for c in p.source_col_names}
    fixed_ids = {
        "account_uuid": "0193a8f0-9a00-7b00-8c00-000000000999",
        "gtin": "00012345600135",
        "parent_gtin": "00012345600135",
        "component_gtin": "00012345600142",
        "finished_gtin": "00012345600135",
        "vin": "1HGCM82683A004363",
        "imei": "356938035643924",
        "gln": "0614141000050",
        "lei_code": "549300AM0BENCH001147",
        "isin": "US8800101053",
        "npi": "1890123454",
        "msisdn_e164": "+14155550999",
        "orig_msisdn_e164": "+14155550999",
        "term_msisdn_e164": "+14155550998",
        "mandt": "999",
    }
    out: dict[str, list[dict[str, Any]]] = {}
    for bt in ir.bronze_tables:
        rs = rows_by_table.get(bt.source_table_id, [])
        if not rs:
            continue
        r = copy.deepcopy(rs[-1])
        for c in bt.columns:
            if c.name not in bk_names:
                continue
            v = r.get(c.name)
            ln = c.name.lower()
            if ln in fixed_ids:
                r[c.name] = fixed_ids[ln]
            elif c.logical_type in ("INT64", "INT32") and v is not None and str(v).lstrip("-").isdigit():
                r[c.name] = int(str(v)) + 90000
            elif c.logical_type == "UTF8_STRING":
                s = str(v)
                r[c.name] = (
                    str(int(s) + 900000).zfill(len(s)) if s.isdigit() and len(s) >= 6 else f"MR2_{s}"
                )
        out[bt.source_table_id] = [r]
    return out


def run_prover_traps(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    rows_by_table: dict[str, list[dict[str, Any]]],
) -> dict[str, bool]:
    """Run all 5 Gate 4 Prover & V5 fault traps sequentially inside one process."""
    return {
        "trap_pass1_keyspace_mismatch": _run_trap_pass1_keyspace_mismatch(ir, profiles),
        "trap_over_5k_digest_orphan": _run_trap_over_5k_digest_orphan(ir, profiles, rows_by_table),
        "trap_v5_composite_bk_reorder": _run_trap_v5_composite_bk_reorder(ir),
        "trap_v5_bkcc_or_temporal_drift": _run_trap_v5_bkcc_or_temporal_drift(ir),
        "trap_retroactive_bitemporal_pit": _run_trap_retroactive_bitemporal_pit(ir, profiles),
    }


def evaluate_prover_evolution_gate(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    rows_by_table: dict[str, list[dict[str, Any]]],
    *,
    gold_prover_report: IRProverReport | None = None,
    mr_verdicts: tuple[bool, bool, bool] | None = None,
    precomputed_traps: dict[str, bool] | None = None,
) -> ProverEvolutionFaultMetrics:
    """Assemble Gate 4 metrics from Gold Prover, MR-1..3 & 5 Prover/V5 traps."""
    prover = DuckDbProverAdapter(threads=1, timeout_seconds=90.0)
    gold_rep = (
        gold_prover_report
        if gold_prover_report is not None
        else prover.prove(ir, profiles, real_row_proving=True, source_rows_by_table=rows_by_table)
    )
    if mr_verdicts is None:
        disjoint = build_mr2_disjoint_rows(ir, rows_by_table)
        mr1 = bool(
            probe_mr1_permutation_and_microbatch_invariance(
                ir, profiles, source_rows_by_table=rows_by_table
            ).passed
        )
        mr2 = bool(
            probe_mr2_k_step_idempotency_and_monotonic_append(
                ir,
                profiles,
                source_rows_by_table=rows_by_table,
                disjoint_append_rows_by_table=disjoint,
                k_replays=1,
            ).passed
        )
        mr3 = bool(
            probe_mr3_attribute_order_hash_diff_invariance(
                ir, profiles, source_rows_by_table=rows_by_table
            ).passed
        )
    else:
        mr1, mr2, mr3 = mr_verdicts

    traps = precomputed_traps if precomputed_traps is not None else run_prover_traps(ir, profiles, rows_by_table)
    n_caught = sum(1 for ok in traps.values() if ok)
    n_total = len(traps)
    return ProverEvolutionFaultMetrics(
        gold_prover_passed=is_ir_prover_passed(gold_rep),
        metamorphic_mr1_row_chunk_invariant=mr1,
        metamorphic_mr2_idempotent_replay_invariant=mr2,
        metamorphic_mr3_field_permutation_hash_invariant=mr3,
        injected_trap_count=n_total,
        caught_trap_count=n_caught,
        fault_recall=round(n_caught / n_total, 6),
        trap_verdicts=traps,
    )
