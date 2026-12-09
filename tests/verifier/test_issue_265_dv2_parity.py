"""Phase 1B DV 2.0 parity & Issue #265 Gaps 1-9 unit + E2E tests (`test_issue265_*`).

Tests all 9 gaps at the lowest faithful layer (real :memory: DuckDB, SQLite WAL,
SqlGlotVaultCompiler, SqlAstVerifier, TargetEvalGate, OpenDVService, and zero
internal `opendv.*` mocks).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import duckdb
import pytest

import opendv.verifier._v5_evolution as v5_evolution_mod
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import IRProverReport
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import EvolutionLockSpec, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    WaveMutation,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LinkParticipantHashSpec,
    PhysicalLayoutHints,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.models.wire_dtos_vault import StorageCompileReq, TargetBundleResp
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._visibility_scorecard import _V1_V5_RULE_CATALOG
from opendv.service.workflows.modeling_stateless import profile_sources_stateless
from opendv.storage.dialects import get_dialect_profile
from opendv.storage.eval_gate import TargetEvalGate
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter
from opendv.storage.sql_ast_verifier import SqlAstVerifier
from opendv.storage.sql_compiler._z3_z4_ddl import build_esat_intervals_view_ddl
from opendv.storage.sql_compiler.compiler import SqlGlotVaultCompiler
from opendv.verifier import (
    VerifierContext,
    build_evolution_lock_from_certified,
    lint_vault_antipatterns,
    run_l1_codemods,
    run_v1_to_v6_gates,
    survey_modeling_hints,
    verify_v2_hash_and_bkcc,
    verify_v5_evolution,
)
from opendv.verifier._hint_survey_helpers import _hid
from opendv.verifier._l1_promote import promote_draft_to_certified
from opendv.verifier._l1_rules_alg import apply_alg_a4_bkcc_and_sparse_fks
from opendv.verifier._l1_zone_builders import _build_esat_interval_mart
from opendv.verifier._sat_volatility import estimate_sat_write_amplification

_HINTS = PhysicalLayoutHints(cluster_by_cols=[])


def _col(
    name: str,
    sql_type: str = "VARCHAR",
    *,
    nullable: bool = False,
    is_pk: bool = False,
    fk_ref: str | None = None,
    null_ratio: float = 0.0,
    distinct_count_est: int = 100,
    pii_tags: list[str] | None = None,
    format_shape: str = "MIXED",
    sample_values: Sequence[str | None] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=nullable,
        is_pk=is_pk,
        fk_ref=fk_ref,
        null_ratio=null_ratio,
        distinct_count_est=distinct_count_est,
        pii_tags=pii_tags or [],
        format_shape=format_shape,  # type: ignore[arg-type]
        sample_values=list(sample_values or []),
    )


def _tbl(
    table_id: str,
    table_name: str,
    columns: list[ColumnProfile],
    *,
    rows: int = 100,
    best_bk: str | None = None,
) -> TableProfile:
    return TableProfile(
        table_id=table_id,
        table_name=table_name,
        row_count_est=rows,
        best_non_surrogate_bk_candidate_col=best_bk,
        columns=columns,
    )


def _src(source_id: str, tables: list[TableProfile], fp: str | None = None) -> SourceProfile:
    return SourceProfile(
        source_id=source_id,
        schema_fingerprint=fp or f"fp_{source_id}",
        table_count=len(tables),
        tables=tables,
    )


def _ir_field(fid: int, name: str, ltype: str = "UTF8_STRING", *, nullable: bool = False, pii: bool = False) -> IRField:
    return IRField(field_id=fid, name=name, logical_type=ltype, nullable=nullable, is_pii=pii)  # type: ignore[arg-type]


def _draft_field(name: str, ltype: Any = "UTF8_STRING", *, nullable: bool = True, is_pii: bool = False) -> DraftField:
    return DraftField(name=name, logical_type=ltype, nullable=nullable, is_pii=is_pii)


def _draft_sat(
    sat_name: str,
    tid: str,
    attrs: list[DraftField],
    *,
    source_id: str = "src",
    parent: str = "hub_acct",
    sat_kind: str = "STANDARD",
    cdk: list[str] | None = None,
    extends: str | None = None,
    epoch: int | None = None,
) -> DraftSatelliteSpec:
    return DraftSatelliteSpec(
        sat_name=sat_name,
        sat_kind=sat_kind,  # type: ignore[arg-type]
        parent_name=parent,
        child_dependent_keys=cdk or [],
        extends_sat_name=extends,
        companion_epoch=epoch,
        source_bindings=[DraftSourceBinding(source_id=source_id, table_id=tid, col_mappings={a.name: a.name for a in attrs})],
        attributes=attrs,
    )


def _triage_all(profiles: list[SourceProfile]) -> list[ColumnTriageEntry]:
    return [
        ColumnTriageEntry(table_id=t.table_id, col_name=c.col_name, disposition="MODELED", target_ref="modeled", rationale="")
        for p in profiles
        for t in p.tables
        for c in t.columns
    ]


def _hub(hub_name: str, tid: str, bk_col: str, source_id: str = "src") -> DraftHubSpec:
    return DraftHubSpec(
        hub_name=hub_name,
        key_tier="TIER_2_ENTERPRISE_SOR",
        business_keys=[BusinessKeyPart(table_id=tid, col_name=bk_col, source_id=source_id, key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="SOR")],
        source_bindings=[DraftSourceBinding(source_id=source_id, table_id=tid, col_mappings={bk_col: bk_col})],
    )


def _hk_recipe(
    target_col: str,
    source_cols: list[str],
    *,
    kind: str = "HUB_HK",
    bkcc: str | None = "SOR",
    sort_alpha: bool = False,
    key_cols: list[str] | None = None,
    participants: list[LinkParticipantHashSpec] | None = None,
) -> HashRecipeSpec:
    return HashRecipeSpec(
        target_col=target_col,
        recipe_kind=kind,  # type: ignore[arg-type]
        bkcc_literal=bkcc,
        source_columns=source_cols,
        sort_alphabetically=sort_alpha,
        key_columns=key_cols or source_cols,
        participant_specs=participants or [],
    )


def _cert_hub(hub_name: str, hk: str, tid: str, bk: str, source_id: str, bkcc: str, recipe: HashRecipeSpec) -> CertifiedHubSpec:
    tier: Literal["TIER_1_GLOBAL_STANDARD", "TIER_2_ENTERPRISE_SOR"] = (
        "TIER_1_GLOBAL_STANDARD" if bkcc == "GLOBAL" else "TIER_2_ENTERPRISE_SOR"
    )
    return CertifiedHubSpec(
        hub_name=hub_name,
        key_tier=tier,
        business_keys=[BusinessKeyPart(table_id=tid, col_name=bk, source_id=source_id, key_tier=tier, bkcc_value=bkcc)],
        source_bindings=[SourceBindingSpec(source_id=source_id, table_id=tid, col_mappings={bk: bk}, hash_recipe=recipe)],
        columns=[_ir_field(1, hk, "FIXED_BINARY_32"), _ir_field(2, "bkcc"), _ir_field(3, bk), _ir_field(4, "load_dts", "TIMESTAMP_UTC_US"), _ir_field(5, "rec_src")],
        hash_recipe=recipe,
        physical_hints=_HINTS,
    )


def _stg_view(view_name: str, source_id: str, tid: str, cols: list[IRField], recipes: list[HashRecipeSpec]) -> StagingViewSpec:
    return StagingViewSpec(
        view_name=view_name,
        source_id=source_id,
        source_table_id=tid,
        col_lineage_mappings={c.name: c.name for c in cols},
        hash_recipes=recipes,
        projected_fields=cols,
    )


def _std_sat_ir_with_cdc(
    *,
    attrs: list[DraftField],
    bronze_cols: list[IRField],
    col_mappings: dict[str, str],
    sample_vals_by_col: dict[str, list[str | None]],
) -> tuple[CertifiedVaultIR, list[SourceProfile]]:
    tid = "src_cdc:acct_events"
    hk_r = _hk_recipe("hk_acct", ["acct_id"])
    hd_r = _hk_recipe("hash_diff", sorted(a.name for a in attrs), kind="SAT_HASH_DIFF", bkcc=None, sort_alpha=True, key_cols=["hk_acct"])
    sat_cols = [
        _ir_field(1, "hk_acct", "FIXED_BINARY_32"),
        _ir_field(2, "load_dts", "TIMESTAMP_UTC_US"),
        _ir_field(3, "rec_src"),
        _ir_field(4, "hash_diff", "FIXED_BINARY_32"),
        *(_ir_field(i, a.name, str(a.logical_type), nullable=a.nullable, pii=a.is_pii) for i, a in enumerate(attrs, start=5)),
    ]
    ir = CertifiedVaultIR(
        project_id="proj_cdc",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[BronzeTableSpec(table_name="bronze_acct_events", source_id="src_cdc", source_table_id=tid, columns=bronze_cols)],
        staging_views=[_stg_view("stg_acct_events", "src_cdc", tid, bronze_cols, [hk_r, hd_r])],
        hubs=[_cert_hub("hub_acct", "hk_acct", tid, "acct_id", "src_cdc", "SOR", hk_r)],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name="sat_acct_events",
                zone_id="Z2",
                sat_kind="STANDARD",
                parent_name="hub_acct",
                source_id="src_cdc",
                source_table_id=tid,
                is_bitemporal=False,
                source_bindings=[SourceBindingSpec(source_id="src_cdc", table_id=tid, col_mappings=col_mappings, hash_recipe=hd_r)],
                attributes=attrs,
                columns=sat_cols,
                hash_recipe=hd_r,
                physical_hints=_HINTS,
            )
        ],
    )
    prof = _src(
        "src_cdc",
        [
            _tbl(
                tid,
                "acct_events",
                [
                    _col(
                        c.name,
                        sql_type="TIMESTAMP" if c.logical_type == "TIMESTAMP_UTC_US" else ("INTEGER" if c.logical_type == "INT32" else "VARCHAR"),
                        nullable=c.nullable,
                        is_pk=(c.name == "acct_id"),
                        sample_values=sample_vals_by_col.get(c.name, []),
                    )
                    for c in bronze_cols
                ],
                rows=2,
            )
        ],
        fp="fp_cdc",
    )
    return ir, [prof]


def test_issue265_gap1_hint_survey_priority_dedup_and_stateless_prefs(tmp_path: Path) -> None:
    """Gap 1: Q-P4-SURR before Q-P4-ENUM, _p2/_p4 dedup, and stateless low_cardinality_strategy."""
    p_rank = _src(
        "ops",
        [
            _tbl(
                "ops:widgets",
                "widgets",
                [
                    _col("id", sql_type="INTEGER", is_pk=True, distinct_count_est=200),
                    _col("widget_code", distinct_count_est=200),
                    _col("a_status", distinct_count_est=4, format_shape="CODE_UPPER"),
                    _col("b_type", distinct_count_est=3, format_shape="CODE_UPPER"),
                    _col("c_tier", distinct_count_est=5, format_shape="CODE_UPPER"),
                ],
                rows=200,
                best_bk="widget_code",
            )
        ],
        fp="fp_rank",
    )
    qs_trunc, meta_trunc = survey_modeling_hints([p_rank], max_questions=2)
    assert meta_trunc["P4"] == 4 and len(qs_trunc) == 2
    assert qs_trunc[0].question_id.startswith("Q-P4-SURR-") and qs_trunc[1].question_id.startswith("Q-P4-ENUM-")

    # _p2 bridges dedup by canonical stem chain (_hid(ch))
    p_brg = _src(
        "erp",
        [
            _tbl("erp:root_orders", "root_orders", [_col("order_id", is_pk=True), _col("crm_cust_fk", fk_ref="crm_customers.cust_id"), _col("erp_cust_fk", fk_ref="erp_customers.cust_id")]),
            _tbl("crm:crm_customers", "crm_customers", [_col("cust_id", is_pk=True), _col("seg_id", fk_ref="crm_segments.seg_id")], rows=50),
            _tbl("erp:erp_customers", "erp_customers", [_col("cust_id", is_pk=True), _col("seg_id", fk_ref="erp_segments.seg_id")], rows=50),
            _tbl("crm:crm_segments", "crm_segments", [_col("seg_id", is_pk=True)], rows=10),
            _tbl("erp:erp_segments", "erp_segments", [_col("seg_id", is_pk=True)], rows=10),
        ],
        fp="fp_brg_dedup",
    )
    qs_p2, meta_p2 = survey_modeling_hints([p_brg], max_questions=None)
    p2_qs = [q for q in qs_p2 if q.question_id.startswith("Q-P2-")]
    expected_ch = "root_order -> customer -> segment"
    assert meta_p2["P2"] == 1 and p2_qs[0].question_id == f"Q-P2-root_order-segment-{_hid(expected_ch)}"
    assert p2_qs[0].sample_rows == [expected_ch]

    # _p4 enum dedup by concept slug + column name merges distinct_count_est range
    p_cli = _src("crm", [_tbl("crm:clients", "clients", [_col("client_id", is_pk=True), _col("tier_code", distinct_count_est=3, format_shape="CODE_UPPER")])], fp="fp_cli")
    p_buy = _src("erp", [_tbl("erp:buyers", "buyers", [_col("buyer_id", is_pk=True), _col("tier_code", distinct_count_est=7, format_shape="CODE_UPPER")])], fp="fp_buy")
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="retail",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:retail:Customer",
                concept_name="Customer",
                description="Customer party",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(source_id="crm", table_id="crm:clients", col_name="client_id"),
                    ConceptTableBinding(source_id="erp", table_id="erp:buyers", col_name="buyer_id"),
                ],
            )
        ],
    )
    qs_enum_ont, meta_enum_ont = survey_modeling_hints([p_cli, p_buy], ontology=ont, max_questions=None)
    enum_qs = [q for q in qs_enum_ont if q.question_id.startswith("Q-P4-ENUM-")]
    assert meta_enum_ont["P4"] == 1 and len(enum_qs) == 1
    assert enum_qs[0].question_id == f"Q-P4-ENUM-customer-tier_code-{_hid('crm:clients,erp:buyers')}"
    assert "3..7" in enum_qs[0].title and "3..7" in enum_qs[0].prompt
    assert "buyers" in enum_qs[0].title and "clients" in enum_qs[0].title
    assert len(enum_qs[0].sample_rows) == 2 and enum_qs[0].recommended_answer == "auto_ref_table"

    # Stem fallback dedup with colliding table_name prefixes source_id
    p_sa = _src("crm", [_tbl("crm:orders", "orders", [_col("order_id", is_pk=True), _col("order_status", distinct_count_est=4, format_shape="CODE_UPPER")], rows=50)], fp="fp_sa")
    p_sb = _src("erp", [_tbl("erp:orders", "orders", [_col("order_id", is_pk=True), _col("order_status", distinct_count_est=4, format_shape="CODE_UPPER")], rows=50)], fp="fp_sb")
    qs_stem, _ = survey_modeling_hints([p_sa, p_sb], max_questions=None)
    stem_enums = [q for q in qs_stem if q.question_id.startswith("Q-P4-ENUM-")]
    assert len(stem_enums) == 1 and "crm:orders, erp:orders" in stem_enums[0].title

    # low_cardinality_strategy propagates via survey_modeling_hints & profile_sources_stateless
    qs_keep, _ = survey_modeling_hints(
        [p_cli, p_buy], ontology=ont, modeling_preferences=ModelingPreferences(low_cardinality_strategy="keep_in_satellite"), max_questions=None
    )
    assert [q for q in qs_keep if q.question_id.startswith("Q-P4-ENUM-")][0].recommended_answer == "keep_in_satellite"

    csv_file = tmp_path / "orders.csv"
    csv_file.write_text(
        "order_id,order_status\n" + "\n".join(f"ORD-{i},{'OPEN' if i % 2 == 0 else 'CLOSED'}" for i in range(1, 25)) + "\n",
        encoding="utf-8",
    )
    pb_def = profile_sources_stateless([f"csv:{csv_file}"], max_questions=None)
    pb_keep = profile_sources_stateless([f"csv:{csv_file}"], modeling_preferences=ModelingPreferences(low_cardinality_strategy="keep_in_satellite"), max_questions=None)
    assert [q for q in pb_def.questions if q.question_id.startswith("Q-P4-ENUM-")][0].recommended_answer == "auto_ref_table"
    assert [q for q in pb_keep.questions if q.question_id.startswith("Q-P4-ENUM-")][0].recommended_answer == "keep_in_satellite"


@pytest.mark.parametrize("mode", ["cdc_bitemporal", "concurrent_mas"])
def test_issue265_gaps2_3_dv_dyn_004_bitemporal_hint_vs_mas_fallback(mode: str) -> None:
    """Gaps 2 & 3: DV-DYN-004 probes temporal cols, excludes _EXCLUDED_TEMP/nulls, falls back to MAS."""
    attrs = [
        _draft_field("status", nullable=False),
        _draft_field("updated_at", "TIMESTAMP_UTC_US"),
        _draft_field("created_at", "TIMESTAMP_UTC_US"),
        _draft_field("effective_to", "TIMESTAMP_UTC_US"),
        _draft_field("deleted_at", "TIMESTAMP_UTC_US"),
        _draft_field("seq_no", "INT32", nullable=False),
    ]
    bronze_cols = [
        _ir_field(1, "acct_id"),
        _ir_field(2, "status"),
        _ir_field(3, "updated_at", "TIMESTAMP_UTC_US", nullable=True),
        _ir_field(4, "created_at", "TIMESTAMP_UTC_US", nullable=True),
        _ir_field(5, "effective_to", "TIMESTAMP_UTC_US", nullable=True),
        _ir_field(6, "deleted_at", "TIMESTAMP_UTC_US", nullable=True),
        _ir_field(7, "seq_no", "INT32"),
        _ir_field(8, "load_dts", "TIMESTAMP_UTC_US"),
    ]
    ir, profs = _std_sat_ir_with_cdc(
        attrs=attrs, bronze_cols=bronze_cols, col_mappings={a.name: a.name for a in attrs}, sample_vals_by_col={"acct_id": ["A1"], "status": ["OPEN"], "seq_no": ["1"]}
    )
    tid = "src_cdc:acct_events"
    ts_load = datetime(2026, 2, 1, 0, 0, tzinfo=UTC)
    if mode == "cdc_bitemporal":
        rows = [
            {"acct_id": "A1", "status": "OPEN", "updated_at": datetime(2026, 2, 1, 9, 0, tzinfo=UTC), "created_at": datetime(2026, 1, 1, 0, 0, tzinfo=UTC), "effective_to": datetime(2099, 12, 31, 0, 0, tzinfo=UTC), "deleted_at": None, "seq_no": 1, "load_dts": ts_load},
            {"acct_id": "A1", "status": "CLOSED", "updated_at": datetime(2026, 2, 1, 10, 0, tzinfo=UTC), "created_at": datetime(2026, 1, 1, 0, 0, tzinfo=UTC), "effective_to": datetime(2099, 12, 31, 0, 0, tzinfo=UTC), "deleted_at": None, "seq_no": 2, "load_dts": ts_load},
        ]
    else:
        rows = [
            {"acct_id": "A1", "status": "OPEN", "updated_at": datetime(2026, 2, 1, 9, 0, tzinfo=UTC), "created_at": datetime(2026, 1, 1, 0, 0, tzinfo=UTC), "effective_to": datetime(2026, 3, 1, 0, 0, tzinfo=UTC), "deleted_at": None, "seq_no": 1, "load_dts": ts_load},
            {"acct_id": "A1", "status": "OPEN", "updated_at": datetime(2026, 2, 1, 9, 0, tzinfo=UTC), "created_at": datetime(2026, 1, 2, 0, 0, tzinfo=UTC), "effective_to": datetime(2026, 3, 2, 0, 0, tzinfo=UTC), "deleted_at": None, "seq_no": 2, "load_dts": ts_load},
        ]

    rep = DuckDbProverAdapter().prove(ir, profs, source_rows_by_table={tid: rows}, table_sample_flags={tid: True})
    assert rep.dyn_results["DV-DYN-004"] is False and rep.real_data_proof_results["DV-DYN-004"].status == "FAIL"
    hints = [c for c in rep.counterexamples if c.get("rule_id") == "DV-DYN-004" and "remediation_hint" in c]
    assert hints
    hint_txt = str(hints[0]["remediation_hint"])
    if mode == "cdc_bitemporal":
        assert hints[0].get("candidate_applied_dts_col") == "updated_at"
        assert "is_bitemporal=True, applied_dts_col='updated_at'" in hint_txt and "sat_kind='MAS'" not in hint_txt
    else:
        assert hints[0].get("candidate_cdk") == "seq_no" and "candidate_applied_dts_col" not in hints[0]
        assert "sat_kind='MAS'" in hint_txt and "child_dependent_keys=['seq_no']" in hint_txt


def _build_multi_edge_prover_ir(num_pairs: int = 7) -> tuple[CertifiedVaultIR, list[SourceProfile], dict[str, list[dict[str, Any]]]]:
    """Build multi-edge cross-source Sat->Hub & Link->Hub IR where Pass 1 has >25 RI counterexamples."""
    hub_profs, sat_profs, bronze_tables, staging_views, hubs, sats = [], [], [], [], [], []
    rows: dict[str, list[dict[str, Any]]] = {}
    ts = datetime(2026, 1, 10, 0, 0, tzinfo=UTC)

    for i in range(num_pairs):
        htid, stid, bk_col, val_col, hk_col = f"src_h:h_{i}", f"src_s:s_{i}", f"k_{i}", f"v_{i}", f"hk_p{i}"
        h_samples = ["MATCH-1"] if i == num_pairs - 1 else [f"H-{i}-{r}" for r in range(5)]
        s_samples = ["MATCH-1"] if i == num_pairs - 1 else [f"S-{i}-{r}" for r in range(5)]
        h_bcols = [_ir_field(1, bk_col), _ir_field(2, "load_dts", "TIMESTAMP_UTC_US")]
        s_bcols = [_ir_field(1, bk_col), _ir_field(2, val_col), _ir_field(3, "load_dts", "TIMESTAMP_UTC_US")]
        hk_r = _hk_recipe(hk_col, [bk_col])
        hd_r = _hk_recipe("hash_diff", [val_col], kind="SAT_HASH_DIFF", bkcc=None, sort_alpha=True, key_cols=[hk_col])
        bronze_tables.extend([
            BronzeTableSpec(table_name=f"bronze_h_{i}", source_id="src_h", source_table_id=htid, columns=h_bcols),
            BronzeTableSpec(table_name=f"bronze_s_{i}", source_id="src_s", source_table_id=stid, columns=s_bcols),
        ])
        staging_views.extend([_stg_view(f"stg_h_{i}", "src_h", htid, h_bcols, [hk_r]), _stg_view(f"stg_s_{i}", "src_s", stid, s_bcols, [hk_r, hd_r])])
        hubs.append(_cert_hub(f"hub_p{i}", hk_col, htid, bk_col, "src_h", "SOR", hk_r))
        sats.append(
            CertifiedSatelliteSpec(
                sat_name=f"sat_s{i}",
                zone_id="Z2",
                sat_kind="STANDARD",
                parent_name=f"hub_p{i}",
                source_id="src_s",
                source_table_id=stid,
                source_bindings=[SourceBindingSpec(source_id="src_s", table_id=stid, col_mappings={val_col: val_col}, hash_recipe=hd_r)],
                attributes=[_draft_field(val_col, nullable=False)],
                columns=[_ir_field(1, hk_col, "FIXED_BINARY_32"), _ir_field(2, "load_dts", "TIMESTAMP_UTC_US"), _ir_field(3, "rec_src"), _ir_field(4, "hash_diff", "FIXED_BINARY_32"), _ir_field(5, val_col)],
                hash_recipe=hd_r,
                physical_hints=_HINTS,
            )
        )
        hub_profs.append(_tbl(htid, f"h_{i}", [_col(bk_col, is_pk=True, sample_values=h_samples)], rows=5))
        sat_profs.append(_tbl(stid, f"s_{i}", [_col(bk_col, is_pk=True, sample_values=s_samples), _col(val_col, sample_values=["X"] * len(s_samples))], rows=5))
        rows[htid], rows[stid] = [{bk_col: f"REAL-{i}", "load_dts": ts}], [{bk_col: f"REAL-{i}", val_col: "OK", "load_dts": ts}]

    lnk_tid = "src_l:l_0_6"
    lnk_bcols = [_ir_field(1, "k_0"), _ir_field(2, "k_6"), _ir_field(3, "load_dts", "TIMESTAMP_UTC_US")]
    hk_lnk = _hk_recipe(
        "hk_lnk_0_6",
        ["k_0", "k_6"],
        kind="LINK_HK",
        bkcc=None,
        participants=[
            LinkParticipantHashSpec(hub_name="hub_p0", role_name="P0", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_literal="SOR", source_columns=["k_0"], is_nullable=False),
            LinkParticipantHashSpec(hub_name="hub_p6", role_name="P6", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_literal="SOR", source_columns=["k_6"], is_nullable=False),
        ],
    )
    bronze_tables.append(BronzeTableSpec(table_name="bronze_l_0_6", source_id="src_l", source_table_id=lnk_tid, columns=lnk_bcols))
    staging_views.append(_stg_view("stg_l_0_6", "src_l", lnk_tid, lnk_bcols, [_hk_recipe("hk_p0", ["k_0"]), _hk_recipe("hk_p6", ["k_6"]), hk_lnk]))
    lnk = CertifiedLinkSpec(
        link_name="lnk_0_6",
        zone_id="Z2",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(hub_name="hub_p0", role_name="P0", fk_col_name="hk_p0", source_col_names=["k_0"]),
            LinkParticipantSpec(hub_name="hub_p6", role_name="P6", fk_col_name="hk_p6", source_col_names=["k_6"]),
        ],
        driving_hub="hub_p0",
        source_bindings=[SourceBindingSpec(source_id="src_l", table_id=lnk_tid, col_mappings={"hk_p0": "hk_p0", "hk_p6": "hk_p6"}, hash_recipe=hk_lnk)],
        columns=[_ir_field(1, "hk_lnk_0_6", "FIXED_BINARY_32"), _ir_field(2, "hk_p0", "FIXED_BINARY_32"), _ir_field(3, "hk_p6", "FIXED_BINARY_32"), _ir_field(4, "load_dts", "TIMESTAMP_UTC_US"), _ir_field(5, "rec_src")],
        hash_recipe=hk_lnk,
        physical_hints=_HINTS,
    )
    esat = CertifiedSatelliteSpec(
        sat_name="esat_0_6", zone_id="Z2", sat_kind="ESAT", parent_name="lnk_0_6", source_id="src_l", source_table_id=lnk_tid, driving_keys=["hk_p0"],
        columns=[_ir_field(1, "hk_lnk_0_6", "FIXED_BINARY_32"), _ir_field(2, "load_dts", "TIMESTAMP_UTC_US"), _ir_field(3, "rec_src")], physical_hints=_HINTS,
    )
    profs = [
        _src("src_h", hub_profs, fp="fp_h"),
        _src("src_s", sat_profs, fp="fp_s"),
        _src("src_l", [_tbl(lnk_tid, "l_0_6", [_col("k_0", is_pk=True, sample_values=["REAL-0"]), _col("k_6", sample_values=["MATCH-1"])], rows=1)], fp="fp_l"),
    ]
    rows[lnk_tid] = [{"k_0": "REAL-0", "k_6": "REAL-6", "load_dts": ts}]
    return CertifiedVaultIR(project_id="proj_ri_edges", ontology_version="1.0.0", wave_number=1, bronze_tables=bronze_tables, staging_views=staging_views, hubs=hubs, links=[lnk], satellites=[*sats, esat]), profs, rows


def test_issue265_gaps2_3_per_edge_ri_superseding_beyond_25_cap_and_rule_pass_status() -> None:
    """Gaps 2 & 3: verified/skipped edges, Pass-2 superseding past 25-row cap, per-rule PASS_FULL."""
    ir, profs, rows = _build_multi_edge_prover_ir(7)
    prover = DuckDbProverAdapter()
    all_true = {**{f"src_h:h_{i}": True for i in range(7)}, **{f"src_s:s_{i}": True for i in range(7)}, "src_l:l_0_6": True}

    # Case 1: Edges 0..5 failed Pass 1 (>25 CEs capped at 25), all 0..5 verified complete in Pass 2; edge 6 partial
    rep1 = prover.prove(ir, profs, source_rows_by_table=rows, table_sample_flags={**all_true, "src_h:h_6": False})
    assert rep1.schema_proof_results["DV-DYN-006"] is False and rep1.dyn_results["DV-DYN-006"] is True
    d6_1, d7_1 = rep1.real_data_proof_results["DV-DYN-006"], rep1.real_data_proof_results["DV-DYN-007"]
    assert d6_1.status == "SKIPPED_PARTIAL_SAMPLE"
    assert d6_1.verified_edges == [*(f"sat_s{i}->hub_p{i}" for i in range(6)), "esat_0_6->lnk_0_6"] and d6_1.skipped_edges == ["sat_s6->hub_p6"]
    assert not [c for c in rep1.counterexamples if c.get("rule_id") == "DV-DYN-006"]
    assert d7_1.status == "SKIPPED_PARTIAL_SAMPLE" and d7_1.verified_edges == ["lnk_0_6->hub_p0"] and d7_1.skipped_edges == ["lnk_0_6->hub_p6"]
    for rid in ("DV-DYN-003", "DV-DYN-004", "DV-DYN-005", "DV-DYN-013"):
        assert rep1.real_data_proof_results[rid].status == "PASS_FULL"
    for rid in ("DV-DYN-001", "DV-DYN-012"):
        assert rep1.real_data_proof_results[rid].status == "PASS_SAMPLE_BOUNDED"

    # Case 2a: Edge 5 (beyond 25-row Pass-1 CE cap) skipped in Pass 2 keeps dyn_results["DV-DYN-006"] False
    rep2a = prover.prove(ir, profs, source_rows_by_table=rows, table_sample_flags={**all_true, "src_h:h_5": False})
    assert rep2a.dyn_results["DV-DYN-006"] is False
    assert "sat_s5->hub_p5" in rep2a.real_data_proof_results["DV-DYN-006"].skipped_edges
    assert not [c for c in rep2a.counterexamples if c.get("rule_id") == "DV-DYN-006"]

    # Case 2b: Executed partial-child on sat_s1 & lnk_0_6 preserves sat_s1 CEs while clearing sat_s0
    rep2b = prover.prove(ir, profs, source_rows_by_table=rows, table_sample_flags={**all_true, "src_s:s_1": False, "src_l:l_0_6": False})
    assert rep2b.dyn_results["DV-DYN-006"] is False
    d6_ents = {c.get("entity_name") for c in rep2b.counterexamples if c.get("rule_id") == "DV-DYN-006"}
    assert "sat_s0" not in d6_ents and "sat_s1" in d6_ents
    assert "sat_s1->hub_p1" in rep2b.real_data_proof_results["DV-DYN-006"].skipped_edges
    d7_2b = rep2b.real_data_proof_results["DV-DYN-007"]
    assert d7_2b.status == "PASS_SAMPLE_BOUNDED" and d7_2b.verified_edges == [] and set(d7_2b.skipped_edges) == {"lnk_0_6->hub_p0", "lnk_0_6->hub_p6"}
    assert rep2b.real_data_proof_results["DV-DYN-013"].status == "PASS_SAMPLE_BOUNDED"


def test_issue265_gap5_alg_a4_mega_links_binary_chasm_and_dv_ap_002() -> None:
    """Gap 5: Alg A.4 2-4 vs >=5 Hub Links, explicit is_nullable, no binary chasm, & DV-AP-002."""
    tid = "src:trade"
    prof = _src("src", [_tbl(tid, "trade", [_col(f"h{i}_id", is_pk=(i == 0), null_ratio=0.0 if i < 3 else 0.45) for i in range(6)])], fp="fp_a4")
    hubs = [_hub(f"hub_h{i}", tid, f"h{i}_id") for i in range(6)]

    def _lnk(name: str, idxs: tuple[int, ...], nullable: list[bool | None] | None = None) -> DraftLinkSpec:
        return DraftLinkSpec(
            link_name=name,
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(hub_name=f"hub_h{i}", role_name=f"H{i}", fk_col_name=f"hk_h{i}", source_col_names=[f"h{i}_id"], is_nullable=nullable[pos] if nullable else None)
                for pos, i in enumerate(idxs)
            ],
            source_bindings=[DraftSourceBinding(source_id="src", table_id=tid, col_mappings={f"h{i}_id": f"h{i}_id" for i in idxs})],
        )

    def _draft(pid: str, idxs: tuple[int, ...], name: str, nullable: list[bool | None] | None = None) -> DraftVaultIR:
        return DraftVaultIR(project_id=pid, ontology_version="1.0", wave_number=1, hubs=[hubs[i] for i in idxs], links=[_lnk(name, idxs, nullable)], column_triage=_triage_all([prof]))

    # 1. 4-Hub sparse Link preserved intact (BRK-02b)
    _, cert4, _ = run_l1_codemods(_draft("p4", (0, 1, 2, 3), "lnk_four"), profiles=[prof])
    assert len(cert4.links) == 1 and len(cert4.links[0].participants) == 4
    assert cert4.links[0].load_semantics is not None and cert4.links[0].load_semantics.filter_ast is None
    assert not any(d.rule_id == "DV-AP-002" for d in lint_vault_antipatterns(cert4, [prof]))

    # 2. >=5-Hub Link (3 mandatory + 2 sparse) splits sparse participants, keeps 3-Hub core
    _, cert5, _ = run_l1_codemods(_draft("p5", (0, 1, 2, 3, 4), "lnk_five_split"), profiles=[prof])
    core5 = next(lk for lk in cert5.links if lk.link_name == "lnk_five_split")
    splits = [lk for lk in cert5.links if lk.link_name != "lnk_five_split"]
    assert len(core5.participants) == 3 and len(splits) == 2
    assert all(lk.load_semantics is not None and lk.load_semantics.filter_ast is not None for lk in splits)
    assert not any(d.rule_id == "DV-AP-002" for d in lint_vault_antipatterns(cert5, [prof]))

    # 3. >=5-Hub Link with explicit is_nullable stays unsplit, no DV-AP-002
    _, cert5_exp, _ = run_l1_codemods(_draft("p5e", (0, 1, 2, 3, 4), "lnk_five_exp", [False, False, False, True, True]), profiles=[prof])
    assert len(cert5_exp.links) == 1 and len(cert5_exp.links[0].participants) == 5
    assert not any(d.rule_id == "DV-AP-002" for d in lint_vault_antipatterns(cert5_exp, [prof]))

    # 4. >=5-Hub Link with len(mandatory) < 3 keeps core unsplit + IS NOT NULL filter_ast (no binary chasm)
    draft_guard = _draft("p5g", (0, 1, 3, 4, 5), "lnk_five_guarded")
    _, filters_guard = apply_alg_a4_bkcc_and_sparse_fks(draft_guard, [prof])
    assert "lnk_five_guarded" in filters_guard
    _, cert_guard, _ = run_l1_codemods(draft_guard, profiles=[prof])
    assert len(cert_guard.links) == 1 and len(cert_guard.links[0].participants) == 5
    assert cert_guard.links[0].load_semantics is not None and cert_guard.links[0].load_semantics.filter_ast is not None
    assert not any(d.rule_id == "DV-AP-002" for d in lint_vault_antipatterns(cert_guard, [prof]))
    assert any(d.rule_id == "DV-AP-002" for d in lint_vault_antipatterns(promote_draft_to_certified(draft_guard, profiles=[prof]), [prof]))


def test_issue265_gaps6_8_dv_ap_012_mas_exclusion_and_sat_write_amp_parity() -> None:
    """Gaps 6 & 8: DV-AP-012 MAS exclusion under strict & Alg A.1 <-> V6b write-amp parity."""
    tid = "src:acct"
    cols = [
        _col("acct_id", is_pk=True),
        _col("daily_balance"),
        *(_col(f"tier_{i}_code", distinct_count_est=5) for i in range(11)),
        _col("phone_seq", sql_type="INTEGER"),
        _col("phone_num"),
        _col("addr_seq", sql_type="INTEGER"),
        _col("addr_line"),
    ]
    prof_low = _src("src", [_tbl(tid, "acct", cols, rows=100)], fp="fp_lo")
    prof_high = _src("src", [_tbl(tid, "acct", cols, rows=1_000_000)], fp="fp_hi")
    prof_mega = _src("src", [_tbl(tid, "acct", cols, rows=5_000_000)], fp="fp_mg")

    # Gap 6: 1 STANDARD + 2 MAS Satellites passes DV-AP-012 under strict
    draft_mas = DraftVaultIR(
        project_id="p_mas12",
        ontology_version="1.0",
        wave_number=1,
        hubs=[_hub("hub_acct", tid, "acct_id")],
        satellites=[
            _draft_sat("sat_acct_core", tid, [_draft_field("tier_0_code")]),
            _draft_sat("mas_acct_phones", tid, [_draft_field("phone_seq", "INT32", nullable=False), _draft_field("phone_num")], sat_kind="MAS", cdk=["phone_seq"]),
            _draft_sat("mas_acct_addrs", tid, [_draft_field("addr_seq", "INT32", nullable=False), _draft_field("addr_line")], sat_kind="MAS", cdk=["addr_seq"]),
        ],
        column_triage=_triage_all([prof_low]),
    )
    _, cert_mas, _ = run_l1_codemods(draft_mas, profiles=[prof_low])
    assert cert_mas.pit_bridges == []
    assert not any(d.rule_id == "DV-AP-012" for d in lint_vault_antipatterns(cert_mas, [prof_low], policy="strict"))

    # Gap 8 (DV-AP-005 <-> Alg A.1): 12 attrs (1 daily_balance + 11 *_code)
    split_attrs = [_draft_field("daily_balance"), *(_draft_field(f"tier_{i}_code") for i in range(11))]
    draft_sat12 = DraftVaultIR(project_id="p_ap5", ontology_version="1.0", wave_number=1, hubs=[_hub("hub_acct", tid, "acct_id")], satellites=[_draft_sat("sat_acct_mixed", tid, split_attrs)], column_triage=_triage_all([prof_low]))
    amp_lo, _, span_lo = estimate_sat_write_amplification(split_attrs, tid, {tid: prof_low.tables[0]}, {}, None)
    amp_hi, _, span_hi = estimate_sat_write_amplification(split_attrs, tid, {tid: prof_high.tables[0]}, {}, None)
    assert span_lo >= 2.0 and amp_lo < 50 * 1024 * 1024 and span_hi >= 2.0 and amp_hi >= 50 * 1024 * 1024

    _, cert_lo, _ = run_l1_codemods(draft_sat12, profiles=[prof_low])
    assert len(cert_lo.satellites) == 1 and not any(d.rule_id == "DV-AP-005" for d in lint_vault_antipatterns(cert_lo, [prof_low]))
    assert any(d.rule_id == "DV-AP-005" for d in lint_vault_antipatterns(promote_draft_to_certified(draft_sat12, profiles=[prof_high]), [prof_high]))
    _, cert_hi, _ = run_l1_codemods(draft_sat12, profiles=[prof_high])
    assert len(cert_hi.satellites) >= 2 and not any(d.rule_id == "DV-AP-005" for d in lint_vault_antipatterns(cert_hi, [prof_high]))

    # Gap 8 (DV-AP-006 <-> Alg A.1 micro-merge with include_high_freq=True)
    draft_micro = DraftVaultIR(
        project_id="p_ap6",
        ontology_version="1.0",
        wave_number=1,
        hubs=[_hub("hub_acct", tid, "acct_id")],
        satellites=[_draft_sat(f"sat_m_{k}", tid, [_draft_field(cn)]) for k, cn in enumerate(("daily_balance", "tier_0_code", "tier_1_code"))],
    )
    _, cert_micro_hi, _ = run_l1_codemods(draft_micro, profiles=[prof_mega])
    assert len(cert_micro_hi.satellites) == 3 and not any(d.rule_id == "DV-AP-006" for d in lint_vault_antipatterns(cert_micro_hi, [prof_mega]))
    assert any(d.rule_id == "DV-AP-006" for d in lint_vault_antipatterns(promote_draft_to_certified(draft_micro, profiles=[prof_low]), [prof_low]))
    _, cert_micro_lo, _ = run_l1_codemods(draft_micro, profiles=[prof_low])
    assert len(cert_micro_lo.satellites) == 1 and not any(d.rule_id == "DV-AP-006" for d in lint_vault_antipatterns(cert_micro_lo, [prof_low]))


def _build_composite_esat_ir() -> CertifiedVaultIR:
    tid = "src:assign"
    b_cols = [_ir_field(1, "acct_id"), _ir_field(2, "book_id"), _ir_field(3, "broker_id"), _ir_field(4, "load_dts", "TIMESTAMP_UTC_US")]
    hk_a, hk_b, hk_br = _hk_recipe("hk_acct", ["acct_id"], bkcc="GLOBAL"), _hk_recipe("hk_book", ["book_id"], bkcc="GLOBAL"), _hk_recipe("hk_broker", ["broker_id"], bkcc="GLOBAL")
    hk_l = _hk_recipe("hk_lnk_trade", ["acct_id", "book_id", "broker_id"], kind="LINK_HK", bkcc="GLOBAL")
    lnk = CertifiedLinkSpec(
        link_name="lnk_trade",
        zone_id="Z2",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(hub_name="hub_acct", role_name="ACCT", fk_col_name="hk_acct", source_col_names=["acct_id"]),
            LinkParticipantSpec(hub_name="hub_book", role_name="BOOK", fk_col_name="hk_book", source_col_names=["book_id"]),
            LinkParticipantSpec(hub_name="hub_broker", role_name="BROKER", fk_col_name="hk_broker", source_col_names=["broker_id"]),
        ],
        driving_hub="hub_acct",
        source_bindings=[SourceBindingSpec(source_id="src", table_id=tid, col_mappings={"hk_acct": "hk_acct", "hk_book": "hk_book", "hk_broker": "hk_broker"}, hash_recipe=hk_l)],
        columns=[_ir_field(1, "hk_lnk_trade", "FIXED_BINARY_32"), _ir_field(2, "hk_acct", "FIXED_BINARY_32"), _ir_field(3, "hk_book", "FIXED_BINARY_32"), _ir_field(4, "hk_broker", "FIXED_BINARY_32"), _ir_field(5, "load_dts", "TIMESTAMP_UTC_US"), _ir_field(6, "rec_src")],
        hash_recipe=hk_l,
        physical_hints=_HINTS,
    )
    esat = CertifiedSatelliteSpec(
        sat_name="esat_trade", zone_id="Z2", sat_kind="ESAT", parent_name="lnk_trade", source_id="src", source_table_id=tid, driving_keys=["hk_acct", "hk_book"],
        columns=[_ir_field(1, "hk_lnk_trade", "FIXED_BINARY_32"), _ir_field(2, "load_dts", "TIMESTAMP_UTC_US"), _ir_field(3, "rec_src")], physical_hints=_HINTS,
    )
    return CertifiedVaultIR(
        project_id="proj_comp_esat",
        ontology_version="1.0.0",
        wave_number=1,
        bronze_tables=[BronzeTableSpec(table_name="bronze_assign", source_id="src", source_table_id=tid, columns=b_cols)],
        staging_views=[_stg_view("stg_assign", "src", tid, b_cols, [hk_a, hk_b, hk_br, hk_l])],
        hubs=[_cert_hub("hub_acct", "hk_acct", tid, "acct_id", "src", "GLOBAL", hk_a), _cert_hub("hub_book", "hk_book", tid, "book_id", "src", "GLOBAL", hk_b), _cert_hub("hub_broker", "hk_broker", tid, "broker_id", "src", "GLOBAL", hk_br)],
        links=[lnk],
        satellites=[esat],
        information_marts=[_build_esat_interval_mart(esat, lnk, prior_fids={}, hwm_map={})],
    )


def test_issue265_gap7_composite_driving_keys_esat_intervals_ir_and_duckdb() -> None:
    """Gap 7: Composite driving_keys project all DKs in MartViewSpec, SQL LEAD PARTITION BY, & DuckDB."""
    ir = _build_composite_esat_ir()
    mart = ir.information_marts[0]
    assert [c.name for c in mart.columns] == ["hk_lnk_trade", "hk_acct", "hk_book", "effective_from", "effective_to", "is_current"]
    assert [c.classification_tag for c in mart.columns[1:3]] == ["HASH_FK", "HASH_FK"]
    assert "hk_acct" in mart.select_exprs and "hk_book" in mart.select_exprs
    assert "PARTITION BY lnk_trade.hk_acct, lnk_trade.hk_book" in mart.select_exprs["effective_to"]

    bundle = SqlGlotVaultCompiler("duckdb_local").compile(ir)
    assert SqlAstVerifier().verify_sql(bundle.full_sql, "duckdb_local", ir=ir) == []

    legacy_5col_mart = mart.model_copy(update={"columns": [mart.columns[0], mart.columns[1], *mart.columns[-3:]]})
    fallback_sql = "\n".join(build_esat_intervals_view_ddl(legacy_5col_mart, ir, get_dialect_profile("duckdb_local"), bundle.physical_aliases))
    assert "lnk.hk_acct AS hk_acct" in fallback_sql and "lnk.hk_book AS hk_book" in fallback_sql
    assert "PARTITION BY lnk.hk_acct, lnk.hk_book" in fallback_sql

    conn = duckdb.connect(":memory:")
    try:
        for stmt in bundle.ddl_statements:
            conn.execute(stmt)
        conn.execute("INSERT INTO bronze.bronze_assign VALUES ('A1', 'B1', 'BR1', TIMESTAMPTZ '2026-01-01T00:00:00Z'), ('A1', 'B2', 'BR1', TIMESTAMPTZ '2026-01-01T00:00:00Z')")
        for stmt in bundle.dml_statements:
            conn.execute(stmt)
        conn.execute("DELETE FROM bronze.bronze_assign")
        conn.execute("INSERT INTO bronze.bronze_assign VALUES ('A1', 'B1', 'BR2', TIMESTAMPTZ '2026-01-02T00:00:00Z')")
        for stmt in bundle.dml_statements:
            conn.execute(stmt)
        rows = conn.execute(
            "SELECT hk_acct, hk_book, CAST(effective_from AS TIMESTAMP), CAST(effective_to AS TIMESTAMP), is_current FROM business_vault.vw_esat_trade_intervals ORDER BY hk_acct, hk_book, 3"
        ).fetchall()
        assert len(rows) == 3 and sum(1 for r in rows if r[4] and r[3] is None) == 2 and sum(1 for r in rows if (not r[4]) and r[3] is not None) == 1
    finally:
        conn.close()


def test_issue265_gaps4_9_evo05_docstring_dv_col_007_and_dv_ast_005(tmp_path: Path) -> None:
    """Gaps 4 & 9: DV-EVO-005 docstring parity, DV-COL-007 (V2 + V6 AST), DV-AST-005 + locked aliases."""
    assert "DV-EVO-001..004, 006..008" in (v5_evolution_mod.__doc__ or "")
    assert ("V2", "DV-COL-007", "Satellite hash_diff case-preserving normalization") in _V1_V5_RULE_CATALOG
    assert not any(rid == "DV-AST-005" for _, rid, _ in _V1_V5_RULE_CATALOG)

    attrs = [_draft_field("email")]
    bronze_cols = [_ir_field(1, "acct_id"), _ir_field(2, "email", nullable=True), _ir_field(3, "bin_tok", "FIXED_BINARY_32", nullable=True)]
    base_ir, _ = _std_sat_ir_with_cdc(attrs=attrs, bronze_cols=bronze_cols, col_mappings={"email": "email"}, sample_vals_by_col={})
    assert not any(d.rule_id == "DV-COL-007" for d in verify_v2_hash_and_bkcc(base_ir))

    ir_bkcc = base_ir.model_copy(update={"satellites": [base_ir.satellites[0].model_copy(update={"hash_recipe": base_ir.satellites[0].hash_recipe.model_copy(update={"bkcc_literal": "CORP"})})]})  # type: ignore[union-attr]
    ir_fold = base_ir.model_copy(update={"staging_views": [base_ir.staging_views[0].model_copy(update={"col_lineage_mappings": {"acct_id": "acct_id", "email": "UPPER(email)"}})]})
    for bad_ir in (ir_bkcc, ir_fold):
        d_c7 = [d for d in verify_v2_hash_and_bkcc(bad_ir) if d.rule_id == "DV-COL-007"]
        assert d_c7 and d_c7[0].gate == "V2" and d_c7[0].severity == "ERROR"

    ast_ver = SqlAstVerifier()
    bad_hd_sql = "CREATE VIEW staging.stg_acct_events AS SELECT acct_id, SHA256(UPPER(email)) AS hash_diff FROM bronze.bronze_acct_events;"
    c7_ast = [d for d in ast_ver.verify_sql(bad_hd_sql, "duckdb_local", ir=base_ir) if d.rule_id == "DV-COL-007"]
    assert c7_ast and c7_ast[0].gate == "V6" and c7_ast[0].severity == "ERROR"

    ok_hex_sql = "CREATE VIEW staging.stg_acct_events AS SELECT acct_id, LOWER(HEX(SHA256(CAST(OCTET_LENGTH(COALESCE(email, '-1:^^')) AS VARCHAR)))) AS hash_diff, UPPER(TO_HEX(bin_tok)) AS hash_diff__sat_acct_events FROM bronze.bronze_acct_events;"
    assert not any(d.rule_id == "DV-COL-007" for d in ast_ver.verify_sql(ok_hex_sql, "duckdb_local", ir=base_ir))

    esat_ir = _build_composite_esat_ir()
    bad_esat_sql = "CREATE VIEW business_vault.vw_esat_trade_intervals AS SELECT hk_lnk_trade, hk_acct, LEAD(load_dts) OVER (PARTITION BY hk_acct ORDER BY load_dts) AS effective_to FROM raw_vault.esat_trade;"
    d_ast5 = [d for d in ast_ver.verify_sql(bad_esat_sql, "duckdb_local", ir=esat_ir) if d.rule_id == "DV-AST-005"]
    assert d_ast5 and d_ast5[0].gate == "V6" and d_ast5[0].severity == "BLOCKER" and d_ast5[0].entity_name == "esat_trade"
    assert IRProverReport(dyn_results={}, empirical_smells=[], counterexamples=[], ast_violations=d_ast5).ast_violations[0].rule_id == "DV-AST-005"

    locks_pg = EvolutionLockSpec(wave_number=1, physical_aliases={"business_vault.vw_esat_trade_intervals": "business_vault.vw_esat_locked_v1"})
    aliased_bad_sql = "CREATE VIEW business_vault.vw_esat_locked_v1 AS SELECT hk_lnk_trade, hk_acct, LEAD(load_dts) OVER (PARTITION BY hk_acct ORDER BY load_dts) AS effective_to FROM raw_vault.esat_trade;"
    gate = TargetEvalGate()
    assert any("DV-AST-005" in m for m in gate.verify_sql_ast("postgres", aliased_bad_sql, ir=esat_ir, locks=locks_pg, raise_on_error=False))
    assert any("DV-AST-005" in m for m in gate.verify_sql_ast("postgres", aliased_bad_sql, ir=esat_ir, physical_aliases=locks_pg.physical_aliases, raise_on_error=False))
    with pytest.raises(OpenDVError) as exc_info:
        gate.verify_sql_ast("postgres", aliased_bad_sql, ir=esat_ir, locks=locks_pg, raise_on_error=True)
    assert exc_info.value.error_code == ErrorCode.EMITTER_VERIFICATION_FAILED

    ws = tmp_path / "ws_ast5"
    ws.mkdir()
    src_db = ws / "assign.db"
    sconn = sqlite3.connect(src_db)
    sconn.execute("CREATE TABLE assign (acct_id TEXT, book_id TEXT, broker_id TEXT, load_dts TEXT)")
    sconn.execute("INSERT INTO assign VALUES ('A1', 'B1', 'BR1', '2026-01-01T00:00:00Z')")
    sconn.commit()
    sconn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "st_ast5")
    try:
        svc.init_project(ProjectInitReq(project_id="proj-ast5", domain_namespace="opendv_test"))
        svc.attach_source("proj-ast5", req=SourceAttachReq(kind="sqlite", uri_or_filename=str(src_db)))
        view = svc.project_service.get_project_view("proj-ast5")
        wid = view.open_wave_id or "wave-001"
        ir_payload, lock_payload = esat_ir.model_dump(mode="json"), locks_pg.model_dump(mode="json")
        meta = RevisionMetadata(actor="human", reason="seed locked esat ir")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-ast5",
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(revision_id="ir-ast5-1", kind=ArtifactKind.VAULT_IR, key="default", wave_id=wid, content_sha256=sha256_jcs(ir_payload), payload=ir_payload, metadata=meta),
                    ArtifactWriteOp(revision_id="lock-ast5-1", kind=ArtifactKind.EVOLUTION_LOCK, key="postgres", wave_id=wid, content_sha256=sha256_jcs(lock_payload), payload=lock_payload, metadata=meta),
                ],
                project_updates=ProjectHeadUpdate(active_vault_ir_rev_id="ir-ast5-1"),
                wave_mutations=[WaveMutation(action="update", wave_id=wid, active_vault_ir_rev_id="ir-ast5-1", evolution_lock_rev_id="lock-ast5-1", certification_status="CERTIFIED")],
            )
        )
        compiled = svc.compile_target("proj-ast5", StorageCompileReq(target_id="postgres"), wave_id=wid)
        assert isinstance(compiled, TargetBundleResp) and compiled.manifest is not None
        assert compiled.manifest.physical_aliases["business_vault.vw_esat_trade_intervals"] == "business_vault.vw_esat_locked_v1"
        ddl_rel = next(a.relpath for a in compiled.artifacts if a.kind == "ddl")
        ddl_bytes, _ = svc.read_target_file("proj-ast5", "postgres", ddl_rel)
        assert "vw_esat_locked_v1" in ddl_bytes.decode("utf-8")
    finally:
        svc.close()


def test_issue265_online_retail_5table_e2e_regression() -> None:
    """5-table online-retail E2E: survey_modeling_hints -> run_l1_codemods -> DuckDbProver -> Wave-2 V5."""
    crm_cust, erp_cust, erp_ord, wms_ship, wms_car = (
        "crm:crm_customers", "erp:erp_customers", "erp:erp_orders", "wms:wms_shipments", "wms:wms_carriers"
    )
    profs = [
        _src(
            "crm",
            [
                _tbl(
                    crm_cust,
                    "crm_customers",
                    [
                        _col("cust_id", is_pk=True, sample_values=["C-1", "C-2"]),
                        _col("email", pii_tags=["EMAIL"], sample_values=["<PII:0123456789abcdef>", "<PII:fedcba9876543210>"]),
                        _col("segment", distinct_count_est=30, sample_values=["ENT", "SMB"]),
                        _col("loyalty_tier", distinct_count_est=4, format_shape="CODE_UPPER", sample_values=["GOLD", "SILVER"]),
                    ],
                )
            ],
            fp="fp_r_crm",
        ),
        _src(
            "erp",
            [
                _tbl(
                    erp_cust,
                    "erp_customers",
                    [
                        _col("cust_id", is_pk=True, sample_values=["C-1", "C-2"]),
                        _col("company_name", sample_values=["Acme", "Beta"]),
                        _col("segment", distinct_count_est=30, sample_values=["ENTERPRISE", "MID"]),
                        _col("loyalty_tier", distinct_count_est=3, format_shape="CODE_UPPER", sample_values=["GOLD", "STD"]),
                    ],
                ),
                _tbl(
                    erp_ord,
                    "erp_orders",
                    [
                        _col("order_id", is_pk=True, distinct_count_est=200, sample_values=["O-1", "O-2"]),
                        _col("cust_id", fk_ref="erp_customers.cust_id", sample_values=["C-1", "C-2"]),
                        _col("carrier_id", nullable=True, fk_ref="wms_carriers.carrier_id", null_ratio=0.35, distinct_count_est=10, sample_values=["CAR-1", None]),
                        _col("order_status", distinct_count_est=5, format_shape="CODE_UPPER", sample_values=["PAID", "SHIPPED"]),
                    ],
                    rows=200,
                ),
            ],
            fp="fp_r_erp",
        ),
        _src(
            "wms",
            [
                _tbl(
                    wms_ship,
                    "wms_shipments",
                    [
                        _col("id", sql_type="INTEGER", is_pk=True, distinct_count_est=200, sample_values=["1", "2"]),
                        _col("shipment_id", distinct_count_est=200, sample_values=["SHP-1", "SHP-2"]),
                        _col("order_id", fk_ref="erp_orders.order_id", distinct_count_est=200, sample_values=["O-1", "O-2"]),
                        _col("carrier_id", fk_ref="wms_carriers.carrier_id", distinct_count_est=10, sample_values=["CAR-1", "CAR-1"]),
                        _col("tracking_no", distinct_count_est=200, sample_values=["TRK-1", "TRK-2"]),
                        _col("updated_at", sql_type="TIMESTAMP", distinct_count_est=50, sample_values=["2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"]),
                    ],
                    rows=200,
                    best_bk="shipment_id",
                ),
                _tbl(wms_car, "wms_carriers", [_col("carrier_id", is_pk=True, distinct_count_est=10, sample_values=["CAR-1"]), _col("carrier_name", distinct_count_est=10, sample_values=["FastShip"])], rows=10),
            ],
            fp="fp_r_wms",
        ),
    ]
    rows_w1: dict[str, list[dict[str, Any]]] = {
        crm_cust: [{"cust_id": "C-1", "email": "<PII:0123456789abcdef>", "segment": "ENT", "loyalty_tier": "GOLD"}, {"cust_id": "C-2", "email": "<PII:fedcba9876543210>", "segment": "SMB", "loyalty_tier": "SILVER"}],
        erp_cust: [{"cust_id": "C-1", "company_name": "Acme", "segment": "ENTERPRISE", "loyalty_tier": "GOLD"}, {"cust_id": "C-2", "company_name": "Beta", "segment": "MID", "loyalty_tier": "STD"}],
        erp_ord: [{"order_id": "O-1", "cust_id": "C-1", "carrier_id": "CAR-1", "order_status": "PAID"}, {"order_id": "O-2", "cust_id": "C-2", "carrier_id": None, "order_status": "SHIPPED"}],
        wms_ship: [{"id": 1, "shipment_id": "SHP-1", "order_id": "O-1", "carrier_id": "CAR-1", "tracking_no": "TRK-1", "updated_at": "2026-01-01T00:00:00Z"}, {"id": 2, "shipment_id": "SHP-2", "order_id": "O-2", "carrier_id": "CAR-1", "tracking_no": "TRK-2", "updated_at": "2026-01-02T00:00:00Z"}],
        wms_car: [{"carrier_id": "CAR-1", "carrier_name": "FastShip"}],
    }

    qs, meta = survey_modeling_hints(profs, source_rows_by_table=rows_w1, modeling_preferences=ModelingPreferences(low_cardinality_strategy="auto_ref_table"), max_questions=None)
    assert meta["P1"] >= 1 and meta["P2"] >= 1 and meta["P4"] >= 2
    assert [q.question_id for q in qs if q.question_id.startswith("Q-P4-")][0].startswith("Q-P4-SURR-")
    loyalty_q = next(q for q in qs if q.question_id.startswith("Q-P4-ENUM-") and "loyalty_tier" in q.question_id)
    assert "3..4" in loyalty_q.title and loyalty_q.recommended_answer == "auto_ref_table"

    draft_w1 = DraftVaultIR(
        project_id="retail_e2e",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_customer",
                key_tier="TIER_2_ENTERPRISE_SOR",
                survivorship_priority=["erp", "crm"],
                business_keys=[
                    BusinessKeyPart(table_id=erp_cust, col_name="cust_id", source_id="erp", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="ERP"),
                    BusinessKeyPart(table_id=crm_cust, col_name="cust_id", source_id="crm", key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="CRM"),
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="erp", table_id=erp_cust, col_mappings={"cust_id": "cust_id"}),
                    DraftSourceBinding(source_id="crm", table_id=crm_cust, col_mappings={"cust_id": "cust_id"}),
                ],
            ),
            _hub("hub_order", erp_ord, "order_id", "erp"),
            _hub("hub_shipment", wms_ship, "shipment_id", "wms"),
            _hub("hub_carrier", wms_car, "carrier_id", "wms"),
            _hub("hub_loyalty_tier", crm_cust, "loyalty_tier", "crm"),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_order_customer_carrier",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(hub_name="hub_order", role_name="ORDER", fk_col_name="hk_order", source_col_names=["order_id"]),
                    LinkParticipantSpec(hub_name="hub_customer", role_name="CUST", fk_col_name="hk_customer", source_col_names=["cust_id"]),
                    LinkParticipantSpec(hub_name="hub_carrier", role_name="CARRIER", fk_col_name="hk_carrier", source_col_names=["carrier_id"]),
                ],
                source_bindings=[DraftSourceBinding(source_id="erp", table_id=erp_ord, col_mappings={"order_id": "order_id", "cust_id": "cust_id", "carrier_id": "carrier_id"})],
            ),
            DraftLinkSpec(
                link_name="lnk_shipment_order_carrier",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(hub_name="hub_shipment", role_name="SHIP", fk_col_name="hk_shipment", source_col_names=["shipment_id"]),
                    LinkParticipantSpec(hub_name="hub_order", role_name="ORDER", fk_col_name="hk_order", source_col_names=["order_id"]),
                    LinkParticipantSpec(hub_name="hub_carrier", role_name="CARRIER", fk_col_name="hk_carrier", source_col_names=["carrier_id"]),
                ],
                source_bindings=[DraftSourceBinding(source_id="wms", table_id=wms_ship, col_mappings={"shipment_id": "shipment_id", "order_id": "order_id", "carrier_id": "carrier_id"})],
            ),
        ],
        satellites=[
            _draft_sat("sat_customer_crm", crm_cust, [_draft_field("email", is_pii=True), _draft_field("segment"), _draft_field("loyalty_tier")], source_id="crm", parent="hub_customer"),
            _draft_sat("sat_customer_erp", erp_cust, [_draft_field("company_name"), _draft_field("segment"), _draft_field("loyalty_tier")], source_id="erp", parent="hub_customer"),
            _draft_sat("sat_order_erp", erp_ord, [_draft_field("order_status")], source_id="erp", parent="hub_order"),
            _draft_sat("sat_shipment_wms", wms_ship, [_draft_field("tracking_no", nullable=False), _draft_field("updated_at", "TIMESTAMP_UTC_US", nullable=False)], source_id="wms", parent="hub_shipment"),
            _draft_sat("sat_carrier_wms", wms_car, [_draft_field("carrier_name", nullable=False)], source_id="wms", parent="hub_carrier"),
        ],
        column_triage=_triage_all(profs),
    )
    draft_w1_out, cert_w1, _ = run_l1_codemods(draft_w1, profiles=profs, modeling_preferences=ModelingPreferences(low_cardinality_strategy="auto_ref_table"))
    assert any(r.ref_name == "ref_loyalty_tier" for r in cert_w1.reference_tables)
    assert any(s.sat_name == "sat_customer_crm_pii" and s.sat_kind == "PII" for s in cert_w1.satellites)
    ord_lnk = next(lk for lk in cert_w1.links if lk.link_name == "lnk_order_customer_carrier")
    assert len(ord_lnk.participants) == 3
    assert any(ps.hub_name == "hub_carrier" and ps.is_nullable is True for ps in (ord_lnk.hash_recipe.participant_specs if ord_lnk.hash_recipe else []))

    rep_w1 = run_v1_to_v6_gates(cert_w1, VerifierContext(profiles=profs))
    assert rep_w1.v1_v6_fail_count == 0, rep_w1.v1_v6_diagnostics

    prov_w1 = DuckDbProverAdapter().prove(cert_w1, profs, source_rows_by_table=rows_w1, table_sample_flags={t.table_id: True for p in profs for t in p.tables})
    assert prov_w1.ast_violations == [] and len(prov_w1.dyn_results) == 15 and all(prov_w1.dyn_results.values()), prov_w1.counterexamples
    assert prov_w1.real_data_proof_results["DV-DYN-006"].status == "PASS_FULL"
    assert prov_w1.real_data_proof_results["DV-DYN-007"].status == "PASS_FULL" and prov_w1.real_data_proof_results["DV-DYN-007"].skipped_edges == []

    locks_w1 = build_evolution_lock_from_certified(cert_w1)
    profs_w2 = [*profs[:-1], profs[-1].model_copy(update={"tables": [profs[-1].tables[0].model_copy(update={"columns": [*profs[-1].tables[0].columns, _col("shipping_weight_kg", sql_type="DECIMAL(18,4)")]}), profs[-1].tables[1]]})]
    sat_ext_v2 = _draft_sat("sat_shipment_wms_ext_v2", wms_ship, [_draft_field("shipping_weight_kg", DecimalType(precision=18, scale=4))], source_id="wms", parent="hub_shipment", sat_kind="EXT", extends="sat_shipment_wms", epoch=2)
    draft_w2 = draft_w1_out.model_copy(update={"wave_number": 2, "satellites": [*draft_w1_out.satellites, sat_ext_v2], "column_triage": _triage_all(profs_w2)})
    _, cert_w2, _ = run_l1_codemods(draft_w2, profiles=profs_w2, locks=locks_w1, prior_ir=cert_w1)
    assert verify_v5_evolution(cert_w2, locks=locks_w1, prior_ir=cert_w1) == []

    bad_w2_ir = cert_w2.model_copy(
        update={
            "satellites": [
                s.model_copy(update={"attributes": [*s.attributes, _ir_field(len(s.attributes) + 1, "extra_col", nullable=True)]})
                if s.sat_name == "sat_shipment_wms"
                else s
                for s in cert_w2.satellites
            ]
        }
    )
    bad_v5 = verify_v5_evolution(bad_w2_ir, locks=locks_w1, prior_ir=cert_w1)
    assert any(d.rule_id == "DV-EVO-006" and d.entity_name == "sat_shipment_wms" for d in bad_v5)
    assert "DV-EVO-005" not in {d.rule_id for d in bad_v5}
