"""Orchestrator for Task 3.4-B 5-domain Vault promotion & AM Wave-2 evolution checks."""

from __future__ import annotations

import csv
import time
from typing import Any, cast

from opendv.models.eval_matrix import EvalTargetDomainId
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.sources import SourceKind, SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.sources._sap_ddic_parser import (
    SapDdicParseResult,
    enrich_tables_with_sap_ddic,
    parse_sap_ddic_sidecars,
)
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics
from opendv.sources.profiler import profile_source_with_metadata
from opendv.storage.prover._metamorphic_probes import (
    open_duckdb_conn,
    prepare_bronze_rows,
    run_vault_batch,
)
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.verifier import build_evolution_lock_from_certified, promote_draft_to_certified
from opendv.verifier._v5_evolution import verify_v5_evolution
from tests.benchmarks._five_domain_build_am import build_asset_management
from tests.benchmarks._five_domain_build_erp import build_legacy_erp
from tests.benchmarks._five_domain_build_hc import build_healthcare
from tests.benchmarks._five_domain_build_mfg import build_manufacturing
from tests.benchmarks._five_domain_build_tel import build_telecom
from tests.benchmarks._five_domain_fixtures import FiveDomainBenchmarkFixture
from tests.benchmarks._five_domain_vault_common import (
    DEDUP_ORDER_COLS_BY_SAT,
    DomainVaultBundle,
    auto_triage,
    df_field,
    hub_spec,
    lnk_spec,
    lp_part,
    resolve_pack_sha,
    restore_bronze_types,
    sat_spec,
)


def build_domain_vault_bundle(fix: FiveDomainBenchmarkFixture) -> DomainVaultBundle:
    """Profile all domain sources and promote Graph A + DraftVaultIR to CertifiedVaultIR."""
    domain_id: EvalTargetDomainId = fix.domain_id  # type: ignore[assignment]
    profiles: list[SourceProfile] = []
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    sample_flags: dict[str, bool] = {}
    all_entries = []
    sidecar_strs = [str(p) for p in fix.sidecar_paths] + [
        str(p) for p in fix.ddic_sidecars.values()
    ]
    for sid, kind, path in fix.structured_sources:
        res = profile_source_with_metadata(
            sid,
            cast(SourceKind, kind),
            str(path),
            sidecar_paths=sidecar_strs,
            real_row_proving=True,
        )
        profiles.append(res.profile)
        rows_by_table.update(res.rows_by_table)
        sample_flags.update(res.sample_flags)
        if res.catalog_description_bundle is not None:
            all_entries.extend(res.catalog_description_bundle.entries)

    ddic_res: SapDdicParseResult | None = None
    if fix.ddic_sidecars:
        ddic_inputs = [
            (k, p.read_bytes()) for k, p in fix.ddic_sidecars.items() if k != "ALL_COL_COMMENTS"
        ]
        if ddic_inputs:
            ddic_res = parse_sap_ddic_sidecars(ddic_inputs)
            profiles = [
                p.model_copy(update={"tables": enrich_tables_with_sap_ddic(p.tables, ddic_res)})
                for p in profiles
            ]

    overlaps, _ = compute_pk_containment_overlaps_with_diagnostics(profiles, rows_by_table)
    cat_bundle = CatalogDescriptionBundle(entries=all_entries, bundle_sha256="0" * 64)
    pack_sha = resolve_pack_sha(fix.reference_pack_id)

    builders = {
        "asset_management_fibo": build_asset_management,
        "healthcare_fhir_omop": build_healthcare,
        "manufacturing_isa95_gs1": build_manufacturing,
        "telecom_saas_tmf": build_telecom,
        "legacy_erp_sap_ddic": build_legacy_erp,
    }
    ont, draft = builders[domain_id](fix, profiles, pack_sha)
    cert_ir = promote_draft_to_certified(
        draft,
        profiles=profiles,
        ontology=ont,
        low_cardinality_strategy="auto_ref_table",
        dedup_order_cols_by_sat=DEDUP_ORDER_COLS_BY_SAT,
    )
    restore_bronze_types(cert_ir, rows_by_table)
    return DomainVaultBundle(
        domain_id=domain_id,
        ontology=ont,
        draft_ir=draft,
        certified_ir=cert_ir,
        profiles=profiles,
        rows_by_table=rows_by_table,
        sample_flags=sample_flags,
        catalog_bundle=cat_bundle,
        overlaps=overlaps,
        ddic_result=ddic_res,
        pack_sha256=pack_sha,
    )


def verify_am_wave2_evolution_and_nav(
    bundle: DomainVaultBundle, fix: FiveDomainBenchmarkFixture
) -> tuple[bool, bool]:
    """Verify AM Wave-2 V5 evolution lock preservation and retroactive bitemporal NAV PIT."""
    w2_sid, w2_kind, w2_path = fix.wave2_sources[0]
    w2_res = profile_source_with_metadata(
        w2_sid, cast(SourceKind, w2_kind), str(w2_path), real_row_proving=True
    )
    t_eu = w2_res.profile.tables[0].table_id
    w2_hub = hub_spec(
        "hub_eu_custody",
        None,
        "TIER_2_ENTERPRISE_SOR",
        [(w2_sid, t_eu, "custody_acct_id", "EU_CUSTODY")],
    )
    w2_lnk = lnk_spec(
        "lnk_eu_custody_security",
        None,
        [
            lp_part("hub_eu_custody", "custody", "hk_eu_custody", ["custody_acct_id"]),
            lp_part("hub_security", "security", "hk_security", ["isin"]),
        ],
        w2_sid,
        t_eu,
    )
    w2_sat = sat_spec(
        "sat_eu_custody",
        "hub_eu_custody",
        w2_sid,
        t_eu,
        [df_field("swift_bic"), df_field("settlement_ccy")],
    )
    w2_profiles = [*bundle.profiles, w2_res.profile]
    w2_draft_base = bundle.draft_ir.model_copy(
        update={
            "wave_number": 2,
            "hubs": [*bundle.draft_ir.hubs, w2_hub],
            "links": [*bundle.draft_ir.links, w2_lnk],
            "satellites": [*bundle.draft_ir.satellites, w2_sat],
        }
    )
    w2_draft = w2_draft_base.model_copy(
        update={"column_triage": auto_triage(w2_profiles, w2_draft_base)}
    )
    w2_cert = promote_draft_to_certified(
        w2_draft,
        profiles=w2_profiles,
        ontology=bundle.ontology,
        low_cardinality_strategy="auto_ref_table",
        dedup_order_cols_by_sat=DEDUP_ORDER_COLS_BY_SAT,
    )
    locks = build_evolution_lock_from_certified(bundle.certified_ir)
    v5_diags = verify_v5_evolution(w2_cert, locks=locks, prior_ir=bundle.certified_ir)
    v5_ok = not any(d.severity in ("ERROR", "BLOCKER") for d in v5_diags)

    _, _, w2_nav_path = fix.wave2_sources[1]
    with w2_nav_path.open("r", encoding="utf-8", newline="") as fh:
        nav_rows = [
            {
                "portfolio_code": r["portfolio_code"],
                "share_class": r["share_class"],
                "as_of_date": r["as_of_date"],
                "applied_dts": r["applied_dts"],
                "nav_per_share": float(r["nav_per_share"]),
                "aum_usd": float(r["aum_usd"]),
                "restatement_reason": r["restatement_reason"],
            }
            for r in csv.DictReader(fh)
        ]

    nav_tid = "am_ibor:portfolio_nav_history"
    nav_ir = CertifiedVaultIR(
        project_id=bundle.certified_ir.project_id,
        ontology_version=bundle.certified_ir.ontology_version,
        wave_number=bundle.certified_ir.wave_number,
        bronze_tables=[
            b for b in bundle.certified_ir.bronze_tables if b.source_table_id == nav_tid
        ],
        staging_views=[
            s for s in bundle.certified_ir.staging_views if s.source_table_id == nav_tid
        ],
        hubs=[h for h in bundle.certified_ir.hubs if h.hub_name == "hub_portfolio_nav"],
        satellites=[
            s for s in bundle.certified_ir.satellites if s.sat_name == "sat_portfolio_nav"
        ],
    )
    prover = DuckDbProverAdapter(threads=1, timeout_seconds=45.0)
    comp = prover._compiler.compile(nav_ir)
    al = comp.physical_aliases
    w1_brows = prepare_bronze_rows(nav_ir, bundle.profiles, bundle.rows_by_table)
    w2_brows = {nav_tid: nav_rows}
    nav_tbl = nav_ir.bronze_tables[0].table_name
    conn = open_duckdb_conn(threads=1)
    try:
        run_vault_batch(conn, nav_ir, comp, w1_brows, comp.dml_statements)
        time.sleep(0.015)
        conn.execute(f"DELETE FROM {al.get('Z0', 'bronze')}.{nav_tbl}")
        run_vault_batch(
            conn,
            nav_ir,
            comp,
            w2_brows,
            comp.dml_statements,
            init_ddl=False,
        )
        q_sql = """
            SELECT SUBSTRING(CAST(s.applied_dts AS VARCHAR), 1, 10) AS eff_dt,
                   CAST(s.nav_per_share AS DOUBLE) AS nav
            FROM raw_vault.hub_portfolio_nav h
            JOIN raw_vault.sat_portfolio_nav s ON h.hk_portfolio_nav = s.hk_portfolio_nav
            WHERE h.portfolio_code = 'PORT-ALPHA' AND h.share_class = 'INST-A'
              AND h.hk_portfolio_nav <> UNHEX(REPEAT('00', 32))
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY h.hk_portfolio_nav, s.applied_dts ORDER BY s.load_dts DESC
            ) = 1
        """
        got = {str(r[0]): float(r[1]) for r in conn.execute(q_sql).fetchall()}
    finally:
        conn.close()
    nav_ok = (
        abs(got.get("2026-03-16", 0.0) - 101.10) < 0.01
        and abs(got.get("2026-03-31", 0.0) - 105.00) < 0.01
    )
    return v5_ok, nav_ok


__all__ = [
    "DomainVaultBundle",
    "build_domain_vault_bundle",
    "verify_am_wave2_evolution_and_nav",
]
