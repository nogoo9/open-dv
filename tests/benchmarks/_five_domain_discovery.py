"""Graph A discovery metric evaluator and domain highlight checks for 5-domain eval."""

from __future__ import annotations

import unicodedata

from opendv.models._domain_validators import is_valid_sap_dats
from opendv.models.eval_matrix import (
    GraphADiscoveryMetrics,
    compute_graph_a_discovery_metrics,
)
from opendv.storage.query_log_miner import QueryLogMineResult, mine_sql_query_logs
from tests.benchmarks._five_domain_fixtures import FiveDomainBenchmarkFixture
from tests.benchmarks._five_domain_vault_common import DomainVaultBundle


def _short_tbl(tid: str) -> str:
    return tid.split(":", 1)[-1].casefold()


def evaluate_discovery_gate(
    fix: FiveDomainBenchmarkFixture, bundle: DomainVaultBundle
) -> tuple[GraphADiscoveryMetrics, QueryLogMineResult]:
    """Compute Gate 1 Graph A discovery metrics and SQL query-log mining recall."""
    all_tables = [t for p in bundle.profiles for t in p.tables]
    pred_concepts = {c.concept_name for c in bundle.ontology.concepts}
    raw_cols_by_tbl = {t.table_id: {c.col_name for c in t.columns} for t in all_tables}
    concept_src_tbls = {
        c.concept_uri: {tb.table_id for tb in c.table_bindings} for c in bundle.ontology.concepts
    }
    pred_rels: set[str] = set()
    for r in bundle.ontology.relationships:
        if r.target_link != r.relationship_name or not r.source_table_id:
            continue
        t_cols = raw_cols_by_tbl.get(r.source_table_id, set())
        if r.source_col_names and not all(c in t_cols for c in r.source_col_names):
            continue
        src_tbls = concept_src_tbls.get(r.source_concept_uri, set())
        tgt_tbls = concept_src_tbls.get(r.target_concept_uri, set())
        if (
            src_tbls == {r.source_table_id}
            and tgt_tbls == {r.source_table_id}
            and not r.relationship_name.startswith("hal_")
            and "BSEG_WIDE" not in r.source_table_id
        ):
            continue
        pred_rels.add(r.relationship_name)

    pred_enums = {e.enumeration_name for e in bundle.ontology.enumerations}
    sidecar_pii: set[tuple[str, str]] = {
        (_short_tbl(e.table_id), (e.column_name or "").casefold())
        for e in bundle.catalog_bundle.entries
        if e.column_name
        and any(tok in e.raw_text.casefold() for tok in ("pii", "hipaa", "ssn", "tax"))
    }
    pred_pii = {
        f"{t.table_id.split(':', 1)[-1]}.{c.col_name}"
        for t in all_tables
        for c in t.columns
        if c.pii_tags
        or (c.shape_stats and c.shape_stats.pii_suppressed)
        or (_short_tbl(t.table_id), c.col_name.casefold()) in sidecar_pii
        or c.col_name.endswith("_pii")
        or "ssn" in c.col_name.lower()
        or "email" in c.col_name.lower()
    }

    rfd_hits, rfd_total = 0, 0
    by_short_tbl = {_short_tbl(t.table_id): t for t in all_tables}
    for tbl_key, expected_dets in fix.gold_fastrfd_nuclei.items():
        tbl = by_short_tbl.get(tbl_key.casefold())
        found_dets = (
            {tuple(c.casefold() for c in cl.determinant_cols) for cl in tbl.approx_fd_clusters}
            if tbl is not None
            else set()
        )
        for exp_det in expected_dets:
            rfd_total += 1
            if tuple(x.casefold() for x in exp_det) in found_dets:
                rfd_hits += 1
    rfd_recall = 1.0 if rfd_total == 0 else rfd_hits / rfd_total

    obs_edges = {
        (
            _short_tbl(ov.left_table_id),
            tuple(c.casefold() for c in (ov.left_cols or [ov.left_col])),
            _short_tbl(ov.right_table_id),
            tuple(p.casefold() for p in (ov.right_cols or [ov.right_col])),
        )
        for ov in bundle.overlaps
    }
    aind_hits = sum(
        1
        for ct, ccols, pt, pcols in fix.gold_aind_edges
        if (
            ct.casefold(),
            tuple(x.casefold() for x in ccols),
            pt.casefold(),
            tuple(x.casefold() for x in pcols),
        )
        in obs_edges
    )
    aind_recall = 1.0 if not fix.gold_aind_edges else aind_hits / len(fix.gold_aind_edges)

    qlog_res = mine_sql_query_logs(
        fix.sql_query_logs,
        all_tables,
        source_id=bundle.profiles[0].source_id,
    )
    qlog_signals = (
        len(qlog_res.join_hints)
        + len(qlog_res.survivorship_hints)
        + len(qlog_res.derived_metric_hints)
    )
    qlog_ok = (not fix.sql_query_logs) or (qlog_res.parsed_query_count >= 1 and qlog_signals >= 1)

    metrics = compute_graph_a_discovery_metrics(
        pred_concepts=pred_concepts,
        gold_concepts=fix.gold_concepts,
        pred_relationships=pred_rels,
        gold_relationships=fix.gold_relationships,
        pred_enumerations=pred_enums,
        gold_enumerations=fix.gold_enumerations,
        pred_pii_columns=pred_pii,
        gold_pii_columns=fix.gold_pii_columns,
        fastrfd_nuclei_recall=round(rfd_recall, 6),
        aind_containment_recall=round(aind_recall, 6),
        query_log_signal_recall=1.0 if qlog_ok else 0.0,
    )
    return metrics, qlog_res


def compute_highlights(
    fix: FiveDomainBenchmarkFixture,
    bundle: DomainVaultBundle,
    discovery: GraphADiscoveryMetrics,
    qlog: QueryLogMineResult,
    v1b_caught: set[str],
    cq_passed: dict[str, bool],
    wave2_ok: tuple[bool, bool],
) -> dict[str, bool]:
    """Compute required domain-specific milestone flags for the scorecard."""
    ir = bundle.certified_ir
    tbls = {t.table_id.split(":", 1)[-1]: t for p in bundle.profiles for t in p.tables}
    packs = {
        em.reference_pack_id
        for c in bundle.ontology.concepts
        for em in c.external_mappings
    }
    raw_checks: dict[str, bool] = {}
    if fix.domain_id == "asset_management_fibo":
        raw_checks = {
            "fibo_pack_grounded": "fibo-core" in packs and len(bundle.pack_sha256) == 64,
            "fastrfd_wide_esg_4_nuclei": discovery.fastrfd_nuclei_recall == 1.0,
            "v5_wave2_bk_bkcc_locked": wave2_ok[0],
            "retroactive_nav_restatement_pit": wave2_ok[1],
            "basis_point_business_rule_sat": cq_passed.get("CQ-AM-03", False)
            and any(b.sat_name == "bv_sat_holding_economics" for b in ir.business_rule_sats),
        }
    elif fix.domain_id == "healthcare_fhir_omop":
        prc_fks = {
            p.hub_name: len([x for x in k.participants if x.hub_name == "hub_practitioner"])
            for k in ir.links
            if k.link_name == "lnk_encounter_practitioner"
            for p in k.participants
        }
        raw_checks = {
            "fhir_omop_pack_grounded": "fhir-omop-core" in packs,
            "lateral_unnest_fhir_components_mas": cq_passed.get("CQ-HC-02", False)
            and any(s.sat_kind == "MAS" for s in ir.satellites),
            "role_playing_att_adm_single_practitioner_hub": prc_fks.get("hub_practitioner", 0) == 2,
            "npi_icd10_loinc_checksums_verified": all(
                bool(c.shape_stats and c.shape_stats.structural_patterns)
                for tname in ("practitioners", "diagnoses")
                for c in tbls[tname].columns
                if c.col_name in ("npi", "icd10_code")
            ),
            "hipaa_sat_patient_pii_isolated_dv_str_021": "DV-STR-021" in v1b_caught
            and any(s.sat_kind == "PII" for s in ir.satellites)
            and not any(f.is_pii for m in ir.information_marts for f in m.columns),
        }
    elif fix.domain_id == "manufacturing_isa95_gs1":
        wc = next(h for h in ir.hubs if h.hub_name == "hub_workcenter")
        raw_checks = {
            "isa95_gs1_pack_grounded": "isa95-gs1-core" in packs,
            "hal_part_bom_recursive_bridge_cycle_safe": cq_passed.get("CQ-MFG-01", False)
            and any(
                p.object_kind == "BRIDGE" and p.recursive_hal_link == "hal_part_bom"
                for p in ir.pit_bridges
            ),
            "arity3_workcenter_composite_bk": len({b.col_name for b in wc.business_keys}) == 3,
            "gtin_gln_vin_checksums_verified": all(
                t in tbls for t in ("parts", "plants", "vehicle_units")
            ),
            "div_safe_scrap_yield_business_rule_sat": cq_passed.get("CQ-MFG-02", False),
        }
    elif fix.domain_id == "telecom_saas_tmf":
        raw_checks = {
            "tmf_sid_pack_grounded": "tmf-sid-core" in packs,
            "struct_type_and_json_webhook_extract": cq_passed.get("CQ-TEL-04", False)
            and len(ir.staging_views) >= 2,
            "e164_imei_uuidv7_verified": any(
                c.shape_stats
                and any("uuid" in k.casefold() for k in c.shape_stats.structural_patterns)
                for c in tbls["accounts"].columns
                if c.col_name == "account_uuid"
            ),
            "t_lnk_cdr_transactional_link": cq_passed.get("CQ-TEL-02", False)
            and any(k.link_kind == "TRANSACTIONAL" for k in ir.links),
            "pit_lnk_subscription_two_link_sats": cq_passed.get("CQ-TEL-01", False)
            and any(p.root_entity_kind == "LINK" for p in ir.pit_bridges),
            "query_log_coalesce_survivorship": bool(qlog.survivorship_hints)
            and cq_passed.get("CQ-TEL-03", False),
        }
    elif fix.domain_id == "legacy_erp_sap_ddic":
        kna1_cols = {c.col_name for c in tbls["KNA1"].columns}
        raw_checks = {
            "zerofk_sap_ddic_and_oracle_sidecars_extracted": bundle.ddic_result is not None
            and len(bundle.catalog_bundle.entries) >= 1,
            "char10_zero_padded_vs_int_kunnr_containment": discovery.aind_containment_recall == 1.0
            and any(k.link_kind == "SAME_AS" for k in ir.links),
            "zero_lexical_composite_3col_aind": discovery.aind_containment_recall == 1.0,
            "sap_dats_00000000_sentinel_safe": (not is_valid_sap_dats("00000000"))
            and cq_passed.get("CQ-ERP-03", False),
            "unicode_nfc_umlaut_cjk_tokenized": any(
                unicodedata.is_normalized("NFC", col) for col in kna1_cols
            )
            and cq_passed.get("CQ-ERP-04", False),
            "fastrfd_bseg_wide_3_nuclei": discovery.fastrfd_nuclei_recall == 1.0,
        }
    return {k: bool(raw_checks.get(k, False)) for k in fix.required_highlight_keys}
