"""Slice 3.3 TDD benchmark suite: CQ2Onto -> CQ2SQL, Metamorphic DuckDB Testing (MR-1..3), and Zone-3 BusinessRuleSatSpec / 10-op PredicateLeaf.

100% mock-free (zero unittest.mock / monkeypatch on opendv.*), exercising Stage-2 ONT-AP-006
Steiner ontology coverage, 10-op PredicateLeaf + zero-SQL BusinessExprNode / BusinessRuleSatSpec
across all 11 targets and real :memory: DuckDB execution, executable CQ2SQL (CURRENT, AS_OF_PIT,
BITEMPORAL_AS_AT, INTERVAL_HISTORY) with Cartesian fan-out guards, and Metamorphic Relations
MR-1, MR-2, and MR-3.
"""

from __future__ import annotations

import json
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any, get_args

import duckdb
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from opendv.models.errors import ErrorCode
from opendv.models.ir_kernel import evaluate_predicate, execute_hash_recipe
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import (
    AGENT_ADDITIVE_OPS,
    HUMAN_ONLY_OPS,
    SERVER_ONLY_OPS,
    OntologyDelta,
)
from opendv.models.policy import VALID_V6B_RULE_IDS
from opendv.models.project import OntologyWaiverSpec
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
    PredicateBranch,
    PredicateLeaf,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR, HashRecipeSpec
from opendv.storage import (
    SQL_TARGET_IDS,
    DbtEmitter,
    DuckDbProverAdapter,
    IcebergEmitter,
    ParquetEmitter,
    SqlAstVerifier,
    SqlGlotVaultCompiler,
    TargetEvalGate,
    validate_readonly_query_sql,
)
from opendv.storage.dialects import get_dialect_profile
from opendv.storage.prover._row_insert import insert_rows_duckdb
from opendv.storage.prover.duckdb_prover import open_duckdb_conn
from opendv.storage.sql_compiler._scalar_exprs import predicate_to_sqlglot
from opendv.storage.sql_compiler.ddl_builders import qualify_name
from opendv.verifier._l1_promote import promote_draft_to_certified
from opendv.verifier._v6b_ontology_ap_local import waiver_id
from opendv.verifier.v6b_antipatterns import evaluate_v6b_accounting, lint_ontology_antipatterns

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_BUNDLE_PATH = REPO_ROOT / "tests" / "golden_v2" / "am_core_bundle.core.opendv.zip"


def _slice33_competency() -> tuple[Any, ...]:
    """Import Slice 3.3 competency models and CQ2Onto verifier without collection-time lock."""
    from opendv.models.competency import (  # type: ignore[import-not-found]
        CompetencyQuestionSpec,
        CqExecutionProofResult,
        CqRequiredAttributeRef,
        CqSqlQueryPlan,
        MetamorphicRelationResult,
        MetamorphicSuiteReport,
        remove_competency_question,
        upsert_competency_question,
    )
    from opendv.verifier._cq_ontology_coverage import (  # type: ignore[import-not-found]
        verify_cq_ontology_coverage,
    )

    return (
        CompetencyQuestionSpec,
        CqRequiredAttributeRef,
        CqSqlQueryPlan,
        CqExecutionProofResult,
        MetamorphicRelationResult,
        MetamorphicSuiteReport,
        upsert_competency_question,
        remove_competency_question,
        verify_cq_ontology_coverage,
    )


def _slice33_business_vault() -> tuple[Any, ...]:
    """Import Slice 3.3 zero-SQL Business Vault AST and BusinessRuleSatSpec models."""
    from opendv.models.business_vault import (  # type: ignore[import-not-found]
        BinaryArithExpr,
        BusinessComputedFieldSpec,
        BusinessRuleSatSpec,
        BusinessSatInputSpec,
        CaseWhenBranch,
        CaseWhenExpr,
        CastExpr,
        CoalesceExpr,
        ColRefExpr,
        DraftBusinessRuleSatSpec,
        LiteralExpr,
    )
    from opendv.storage.sql_compiler._business_sat_compiler import (  # type: ignore[import-not-found]
        build_business_sat_ddl,
        build_business_sat_dml,
        compile_business_expr_sql,
    )

    return (
        ColRefExpr,
        LiteralExpr,
        BinaryArithExpr,
        CoalesceExpr,
        CaseWhenBranch,
        CaseWhenExpr,
        CastExpr,
        BusinessSatInputSpec,
        BusinessComputedFieldSpec,
        DraftBusinessRuleSatSpec,
        BusinessRuleSatSpec,
        compile_business_expr_sql,
        build_business_sat_ddl,
        build_business_sat_dml,
    )


def _slice33_provers() -> tuple[Any, ...]:
    """Import Slice 3.3 CQ2SQL compiler/prover and MR-1..MR-3 metamorphic probes."""
    from opendv.storage.prover._cq_sql_prover import (  # type: ignore[import-not-found]
        compile_cq_to_sql,
        execute_and_prove_cq_sql,
        verify_raw_cq_sql_against_grain,
    )
    from opendv.storage.prover._metamorphic_probes import (  # type: ignore[import-not-found]
        probe_mr1_permutation_and_microbatch_invariance,
        probe_mr2_k_step_idempotency_and_monotonic_append,
        probe_mr3_attribute_order_hash_diff_invariance,
        run_metamorphic_suite,
    )

    return (
        compile_cq_to_sql,
        execute_and_prove_cq_sql,
        verify_raw_cq_sql_against_grain,
        probe_mr1_permutation_and_microbatch_invariance,
        probe_mr2_k_step_idempotency_and_monotonic_append,
        probe_mr3_attribute_order_hash_diff_invariance,
        run_metamorphic_suite,
    )


def _attr(
    name: str,
    ltype: Any = "UTF8_STRING",
    sql_hint: str = "VARCHAR",
    *,
    is_bk: bool = False,
    nullable: bool = True,
    temporal_role: Any = None,
) -> ConceptAttribute:
    return ConceptAttribute(
        name=name,
        logical_type=ltype,
        sql_type_hint=sql_hint,
        nullable=nullable,
        is_business_key=is_bk,
        is_pii=False,
        temporal_role=temporal_role,
    )


def _col_prof(
    name: str,
    sql_type: str = "VARCHAR",
    *,
    is_pk: bool = False,
    nullable: bool = True,
    samples: list[str | None] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=nullable,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0 if not nullable else 0.1,
        distinct_count_est=10,
        sample_values=samples or [],
    )


def _build_am_ontology_and_vault(
    *,
    include_bv_sat: bool = True,
) -> tuple[GraphAOntology, list[SourceProfile], DraftVaultIR, CertifiedVaultIR]:
    """Construct a connected Asset Management Ontology + Vault (Fund, Manager, Security)."""
    (
        ColRefExpr,
        LiteralExpr,
        BinaryArithExpr,
        CoalesceExpr,
        CaseWhenBranch,
        CaseWhenExpr,
        CastExpr,
        BusinessSatInputSpec,
        BusinessComputedFieldSpec,
        DraftBusinessRuleSatSpec,
        *_,
    ) = _slice33_business_vault()

    dec_18_4 = DecimalType(precision=18, scale=4)
    dec_18_6 = DecimalType(precision=18, scale=6)

    ontology = GraphAOntology(
        ontology_version="3.3.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am:FinancialVehicle",
                concept_name="FinancialVehicle",
                description="Abstract financial vehicle super-concept.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    _attr("jurisdiction_code", "UTF8_STRING", "VARCHAR", nullable=False),
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am:Fund",
                concept_name="Fund",
                description="Investment fund portfolio.",
                parent_concept_uri="urn:opendv:am:FinancialVehicle",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    _attr("fund_code", "UTF8_STRING", "VARCHAR", is_bk=True, nullable=False),
                    _attr("fund_name", "UTF8_STRING", "VARCHAR", nullable=False),
                    _attr("strategy_tier", "UTF8_STRING", "VARCHAR", nullable=True),
                    _attr("gross_exposure", dec_18_4, "DECIMAL(18,4)", nullable=False),
                    _attr("benchmark_nav", dec_18_4, "DECIMAL(18,4)", nullable=False),
                    _attr("override_fee_bps", dec_18_4, "DECIMAL(18,4)", nullable=True),
                    _attr("base_fee_bps", dec_18_4, "DECIMAL(18,4)", nullable=False),
                    _attr(
                        "nav_effective_dts",
                        "TIMESTAMP_UTC_US",
                        "TIMESTAMPTZ",
                        nullable=False,
                        temporal_role="bitemporal_effective",
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="ibor",
                        table_id="ibor.funds",
                        col_name="fund_code",
                        attribute_name="fund_code",
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am:PortfolioManager",
                concept_name="PortfolioManager",
                description="Portfolio manager assigned to a fund.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    _attr("manager_code", "UTF8_STRING", "VARCHAR", is_bk=True, nullable=False),
                    _attr("manager_desk", "UTF8_STRING", "VARCHAR", nullable=False),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="ibor",
                        table_id="ibor.managers",
                        col_name="manager_code",
                        attribute_name="manager_code",
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:am:Security",
                concept_name="Security",
                description="Tradable market security held by funds.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    _attr("isin", "UTF8_STRING", "VARCHAR", is_bk=True, nullable=False),
                    _attr("asset_class", "UTF8_STRING", "VARCHAR", nullable=False),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id="ibor",
                        table_id="ibor.securities",
                        col_name="isin",
                        attribute_name="isin",
                    )
                ],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:opendv:am:rel:fund_managed_by",
                relationship_name="managed_by",
                source_concept_uri="urn:opendv:am:Fund",
                target_concept_uri="urn:opendv:am:PortfolioManager",
                cardinality="MANY_TO_ONE",
                target_link="lnk_fund_manager",
                grain_semantics="One active portfolio manager assignment per fund over time.",
                description="Mutable fund-to-manager assignment tracked via ESAT.",
            ),
            OntologyRelationship(
                relationship_uri="urn:opendv:am:rel:fund_holds_security",
                relationship_name="holds_security",
                source_concept_uri="urn:opendv:am:Fund",
                target_concept_uri="urn:opendv:am:Security",
                cardinality="MANY_TO_MANY",
                target_link="lnk_fund_security",
                grain_semantics="Fund security holding relationship.",
                description="Fund holds tradable security.",
            ),
        ],
    )

    profiles = [
        SourceProfile(
            source_id="ibor",
            schema_fingerprint="fp-slice33-ibor",
            table_count=5,
            tables=[
                TableProfile(
                    table_id="ibor.funds",
                    table_name="funds",
                    row_count_est=3,
                    columns=[
                        _col_prof("fund_code", "VARCHAR", is_pk=True, nullable=False),
                        _col_prof("fund_name", "VARCHAR", nullable=False),
                        _col_prof("strategy_tier", "VARCHAR", nullable=True),
                        _col_prof("jurisdiction_code", "VARCHAR", nullable=False),
                        _col_prof("base_fee_bps", "DECIMAL(18,4)", nullable=False),
                        _col_prof("override_fee_bps", "DECIMAL(18,4)", nullable=True),
                        _col_prof("load_dts", "TIMESTAMPTZ", nullable=False),
                    ],
                ),
                TableProfile(
                    table_id="ibor.fund_navs",
                    table_name="fund_navs",
                    row_count_est=4,
                    columns=[
                        _col_prof("fund_code", "VARCHAR", is_pk=True, nullable=False),
                        _col_prof("gross_exposure", "DECIMAL(18,4)", nullable=False),
                        _col_prof("benchmark_nav", "DECIMAL(18,4)", nullable=False),
                        _col_prof("nav_effective_dts", "TIMESTAMPTZ", nullable=False),
                        _col_prof("load_dts", "TIMESTAMPTZ", nullable=False),
                    ],
                ),
                TableProfile(
                    table_id="ibor.managers",
                    table_name="managers",
                    row_count_est=2,
                    columns=[
                        _col_prof("manager_code", "VARCHAR", is_pk=True, nullable=False),
                        _col_prof("manager_desk", "VARCHAR", nullable=False),
                        _col_prof("load_dts", "TIMESTAMPTZ", nullable=False),
                    ],
                ),
                TableProfile(
                    table_id="ibor.fund_manager_assignments",
                    table_name="fund_manager_assignments",
                    row_count_est=3,
                    columns=[
                        _col_prof("fund_code", "VARCHAR", nullable=False),
                        _col_prof("manager_code", "VARCHAR", nullable=False),
                        _col_prof("load_dts", "TIMESTAMPTZ", nullable=False),
                    ],
                ),
                TableProfile(
                    table_id="ibor.securities",
                    table_name="securities",
                    row_count_est=4,
                    columns=[
                        _col_prof("isin", "VARCHAR", is_pk=True, nullable=False),
                        _col_prof("fund_code", "VARCHAR", nullable=False),
                        _col_prof("asset_class", "VARCHAR", nullable=False),
                        _col_prof("load_dts", "TIMESTAMPTZ", nullable=False),
                    ],
                ),
            ],
        )
    ]

    bv_sats: list[Any] = []
    if include_bv_sat:
        leverage_expr = CastExpr(
            expr=BinaryArithExpr(
                op="DIV_SAFE",
                left=ColRefExpr(source_alias="s_nav", column_name="gross_exposure"),
                right=ColRefExpr(source_alias="s_nav", column_name="benchmark_nav"),
            ),
            target_type=dec_18_6,
        )
        effective_fee_expr = CoalesceExpr(
            args=[
                ColRefExpr(source_alias="s_core", column_name="override_fee_bps"),
                ColRefExpr(source_alias="s_core", column_name="base_fee_bps"),
                LiteralExpr(value=0, logical_type=dec_18_4),
            ]
        )
        net_spread_expr = BinaryArithExpr(
            op="SUB",
            left=BinaryArithExpr(
                op="ADD",
                left=effective_fee_expr,
                right=LiteralExpr(value=5, logical_type=dec_18_4),
            ),
            right=BinaryArithExpr(
                op="MUL",
                left=LiteralExpr(value=2, logical_type=dec_18_4),
                right=LiteralExpr(value=2, logical_type=dec_18_4),
            ),
        )
        risk_band_expr = CaseWhenExpr(
            branches=[
                CaseWhenBranch(
                    when_predicate=PredicateLeaf(op="IS_NULL", column="s_core.strategy_tier"),
                    then_expr=LiteralExpr(value="UNCLASSIFIED", logical_type="UTF8_STRING"),
                ),
                CaseWhenBranch(
                    when_predicate=PredicateBranch(
                        op="AND",
                        children=[
                            PredicateLeaf(
                                op="IN",
                                column="s_core.strategy_tier",
                                literals=["HIGH_CONVICTION", "MACRO_ALT"],
                            ),
                            PredicateLeaf(
                                op="GT",
                                column="s_nav.gross_exposure",
                                literal=150,
                            ),
                        ],
                    ),
                    then_expr=LiteralExpr(value="ELEVATED", logical_type="UTF8_STRING"),
                ),
                CaseWhenBranch(
                    when_predicate=PredicateLeaf(
                        op="NEQ",
                        column="s_core.jurisdiction_code",
                        literal="US",
                    ),
                    then_expr=LiteralExpr(value="NON_US_STANDARD", logical_type="UTF8_STRING"),
                ),
            ],
            else_expr=LiteralExpr(value="CORE_US", logical_type="UTF8_STRING"),
        )
        bv_sats.append(
            DraftBusinessRuleSatSpec(
                sat_name="bv_sat_fund_ratios",
                parent_name="hub_fund",
                rule_id="BR-FUND-RISK-001",
                inputs=[
                    BusinessSatInputSpec(
                        alias="h_fund",
                        entity_name="hub_fund",
                        join_kind="ANCHOR",
                    ),
                    BusinessSatInputSpec(
                        alias="s_core",
                        entity_name="sat_fund_core",
                        join_kind="LEFT",
                        join_on_hk_col="hk_fund",
                        latest_only=True,
                    ),
                    BusinessSatInputSpec(
                        alias="s_nav",
                        entity_name="sat_fund_nav",
                        join_kind="LEFT",
                        join_on_hk_col="hk_fund",
                        latest_only=True,
                    ),
                ],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="leverage_ratio",
                        logical_type=dec_18_6,
                        nullable=True,
                        expr=leverage_expr,
                        description="Gross exposure divided safely by benchmark NAV.",
                    ),
                    BusinessComputedFieldSpec(
                        name="effective_fee_bps",
                        logical_type=dec_18_4,
                        nullable=False,
                        expr=effective_fee_expr,
                        description="Override fee falling back to base fee.",
                    ),
                    BusinessComputedFieldSpec(
                        name="adjusted_fee_bps",
                        logical_type=dec_18_4,
                        nullable=False,
                        expr=net_spread_expr,
                        description="Adjusted fee exercising ADD, SUB, and MUL.",
                    ),
                    BusinessComputedFieldSpec(
                        name="risk_band",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        expr=risk_band_expr,
                        description="Risk classification exercising IS_NULL, IN, GT, and NEQ.",
                    ),
                ],
                rationale="Materialize soft leverage and fee business rules in Zone-3 Business Vault.",
            )
        )

    triage = [
        ColumnTriageEntry(
            table_id=tbl.table_id,
            col_name=col.col_name,
            disposition="SYSTEM_METADATA" if col.col_name == "load_dts" else "MODELED",
            target_ref="vault",
        )
        for tbl in profiles[0].tables
        for col in tbl.columns
    ]

    draft = DraftVaultIR(
        project_id="slice33-am-bench",
        ontology_version="3.3.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_fund",
                concept_uri="urn:opendv:am:Fund",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="ibor.funds",
                        col_name="fund_code",
                        source_id="ibor",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                    BusinessKeyPart(
                        table_id="ibor.fund_navs",
                        col_name="fund_code",
                        source_id="ibor",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.funds",
                        col_mappings={"fund_code": "fund_code"},
                    ),
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.fund_navs",
                        col_mappings={"fund_code": "fund_code"},
                    ),
                ],
            ),
            DraftHubSpec(
                hub_name="hub_manager",
                concept_uri="urn:opendv:am:PortfolioManager",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="ibor.managers",
                        col_name="manager_code",
                        source_id="ibor",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.managers",
                        col_mappings={"manager_code": "manager_code"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_security",
                concept_uri="urn:opendv:am:Security",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="ibor.securities",
                        col_name="isin",
                        source_id="ibor",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.securities",
                        col_mappings={"isin": "isin"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_fund_manager",
                relationship_uri="urn:opendv:am:rel:fund_managed_by",
                link_kind="STANDARD",
                driving_hub="hub_fund",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_fund",
                        role_name="fund",
                        fk_col_name="hk_fund",
                        source_col_names=["fund_code"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_manager",
                        role_name="manager",
                        fk_col_name="hk_manager",
                        source_col_names=["manager_code"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.fund_manager_assignments",
                        col_mappings={"fund_code": "fund_code", "manager_code": "manager_code"},
                    )
                ],
            ),
            DraftLinkSpec(
                link_name="lnk_fund_security",
                relationship_uri="urn:opendv:am:rel:fund_holds_security",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_fund",
                        role_name="fund",
                        fk_col_name="hk_fund",
                        source_col_names=["fund_code"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_security",
                        role_name="security",
                        fk_col_name="hk_security",
                        source_col_names=["isin"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.securities",
                        col_mappings={"fund_code": "fund_code", "isin": "isin"},
                    )
                ],
            ),
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_fund_core",
                sat_kind="STANDARD",
                parent_name="hub_fund",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.funds",
                        col_mappings={
                            "fund_name": "fund_name",
                            "strategy_tier": "strategy_tier",
                            "jurisdiction_code": "jurisdiction_code",
                            "base_fee_bps": "base_fee_bps",
                            "override_fee_bps": "override_fee_bps",
                        },
                    )
                ],
                attributes=[
                    DraftField(
                        name="fund_name",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    ),
                    DraftField(
                        name="strategy_tier",
                        logical_type="UTF8_STRING",
                        nullable=True,
                        is_pii=False,
                    ),
                    DraftField(
                        name="jurisdiction_code",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    ),
                    DraftField(
                        name="base_fee_bps",
                        logical_type=dec_18_4,
                        nullable=False,
                        is_pii=False,
                    ),
                    DraftField(
                        name="override_fee_bps",
                        logical_type=dec_18_4,
                        nullable=True,
                        is_pii=False,
                    ),
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_fund_nav",
                sat_kind="STANDARD",
                parent_name="hub_fund",
                is_bitemporal=True,
                applied_dts_col="nav_effective_dts",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.fund_navs",
                        col_mappings={
                            "gross_exposure": "gross_exposure",
                            "benchmark_nav": "benchmark_nav",
                            "nav_effective_dts": "nav_effective_dts",
                        },
                    )
                ],
                attributes=[
                    DraftField(
                        name="gross_exposure",
                        logical_type=dec_18_4,
                        nullable=False,
                        is_pii=False,
                    ),
                    DraftField(
                        name="benchmark_nav",
                        logical_type=dec_18_4,
                        nullable=False,
                        is_pii=False,
                    ),
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_manager_core",
                sat_kind="STANDARD",
                parent_name="hub_manager",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.managers",
                        col_mappings={"manager_desk": "manager_desk"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="manager_desk",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_security_core",
                sat_kind="STANDARD",
                parent_name="hub_security",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.securities",
                        col_mappings={"asset_class": "asset_class"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="asset_class",
                        logical_type="UTF8_STRING",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="esat_fund_manager",
                sat_kind="ESAT",
                parent_name="lnk_fund_manager",
                load_mode="APPEND_WITH_EFFECTIVITY",
                driving_keys=["hk_fund"],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="ibor",
                        table_id="ibor.fund_manager_assignments",
                        col_mappings={},
                    )
                ],
                attributes=[],
            ),
        ],
        business_rule_sats=bv_sats,
        column_triage=triage,
    )
    certified = promote_draft_to_certified(draft, profiles=profiles)
    return ontology, profiles, draft, certified


def _sample_ibor_rows() -> dict[str, list[dict[str, Any]]]:
    """Deterministic multi-table IBOR rows covering zero-denominators, NULLs, and bitemporal history."""
    return {
        "ibor.funds": [
            {
                "fund_code": "FND-ALPHA",
                "fund_name": "Alpha Global Macro",
                "strategy_tier": "HIGH_CONVICTION",
                "jurisdiction_code": "US",
                "base_fee_bps": Decimal("75.0000"),
                "override_fee_bps": Decimal("60.0000"),
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "fund_code": "FND-ZERO",
                "fund_name": "Zero Denominator Seed Fund",
                "strategy_tier": None,
                "jurisdiction_code": "LU",
                "base_fee_bps": Decimal("50.0000"),
                "override_fee_bps": None,
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "fund_code": "FND-EURO",
                "fund_name": "Euro Sovereign Bond",
                "strategy_tier": "CORE_FIXED_INCOME",
                "jurisdiction_code": "IE",
                "base_fee_bps": Decimal("35.0000"),
                "override_fee_bps": None,
                "load_dts": "2026-01-10T08:00:00Z",
            },
        ],
        "ibor.fund_navs": [
            {
                "fund_code": "FND-ALPHA",
                "gross_exposure": Decimal("120.0000"),
                "benchmark_nav": Decimal("100.0000"),
                "nav_effective_dts": "2026-01-01T00:00:00Z",
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "fund_code": "FND-ALPHA",
                "gross_exposure": Decimal("210.0000"),
                "benchmark_nav": Decimal("100.0000"),
                "nav_effective_dts": "2026-02-01T00:00:00Z",
                "load_dts": "2026-02-05T08:00:00Z",
            },
            {
                "fund_code": "FND-ZERO",
                "gross_exposure": Decimal("90.0000"),
                "benchmark_nav": Decimal("0.0000"),
                "nav_effective_dts": "2026-01-01T00:00:00Z",
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "fund_code": "FND-EURO",
                "gross_exposure": Decimal("80.0000"),
                "benchmark_nav": Decimal("100.0000"),
                "nav_effective_dts": "2026-01-01T00:00:00Z",
                "load_dts": "2026-01-10T08:00:00Z",
            },
        ],
        "ibor.managers": [
            {
                "manager_code": "MGR-01",
                "manager_desk": "LONDON_MACRO",
                "load_dts": "2026-01-05T08:00:00Z",
            },
            {
                "manager_code": "MGR-02",
                "manager_desk": "DUBLIN_RATES",
                "load_dts": "2026-01-05T08:00:00Z",
            },
        ],
        "ibor.fund_manager_assignments": [
            {
                "fund_code": "FND-ALPHA",
                "manager_code": "MGR-01",
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "fund_code": "FND-ALPHA",
                "manager_code": "MGR-02",
                "load_dts": "2026-02-15T08:00:00Z",
            },
            {
                "fund_code": "FND-EURO",
                "manager_code": "MGR-02",
                "load_dts": "2026-01-10T08:00:00Z",
            },
        ],
        "ibor.securities": [
            {
                "isin": "US0378331005",
                "fund_code": "FND-ALPHA",
                "asset_class": "EQUITY",
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "isin": "US5949181045",
                "fund_code": "FND-ALPHA",
                "asset_class": "EQUITY",
                "load_dts": "2026-01-10T08:00:00Z",
            },
            {
                "isin": "DE0001102580",
                "fund_code": "FND-EURO",
                "asset_class": "SOVEREIGN_BOND",
                "load_dts": "2026-01-10T08:00:00Z",
            },
        ],
    }


def _populate_duckdb_vault(
    conn: duckdb.DuckDBPyConnection,
    certified_ir: CertifiedVaultIR,
    rows_by_table: dict[str, list[dict[str, Any]]],
) -> dict[str, str]:
    """Compile CertifiedVaultIR to DuckDB DDL + DML, load Z0 Bronze rows, and execute DML."""
    bundle = SqlGlotVaultCompiler("duckdb_local").compile(certified_ir)
    for stmt in bundle.ddl_statements:
        conn.execute(stmt)
    for b in certified_ir.bronze_tables:
        b_full = qualify_name("Z0", b.table_name, bundle.physical_aliases)
        insert_rows_duckdb(
            conn,
            b_full,
            [c.name for c in b.columns],
            rows_by_table.get(b.source_table_id, []),
        )
    for stmt in bundle.dml_statements:
        conn.execute(stmt)
    return bundle.physical_aliases


# ============================================================================
# 1. CompetencyQuestionSpec DTOs, Closed Catalog Invariants & CQ2Onto (ONT-AP-006)
# ============================================================================


def test_cq_dto_contracts_closed_catalogs_and_golden_bundle_invariance() -> None:
    """CompetencyQuestionSpec preserves closed catalogs, models/__init__.py cap, and golden JCS."""
    import opendv.models as public_models

    (
        CompetencyQuestionSpec,
        CqRequiredAttributeRef,
        _,
        _,
        _,
        _,
        upsert_competency_question,
        remove_competency_question,
        _,
    ) = _slice33_competency()

    # Closed catalogs & models/__init__.py export discipline
    assert len(ErrorCode) == 36
    assert len(AGENT_ADDITIVE_OPS) == 16
    assert len(HUMAN_ONLY_OPS) == 19
    assert len(SERVER_ONLY_OPS) == 1
    assert len(get_args(get_args(OntologyDelta)[0])) == 36
    assert "CompetencyQuestionSpec" not in public_models.__all__
    assert "BusinessRuleSatSpec" not in public_models.__all__
    assert "ONT-AP-006" in VALID_V6B_RULE_IDS

    # Field descriptions required on GraphAOntology & DraftVaultIR
    for model_cls in (GraphAOntology, DraftVaultIR):
        for fname, finfo in model_cls.model_fields.items():
            assert finfo.description, f"{model_cls.__name__}.{fname} missing Field description"

    # Anchor concept URI auto-included in required_concept_uris
    cq = CompetencyQuestionSpec(
        cq_id="CQ-FUND-001",
        question_text="Which active funds have gross exposure exceeding 150?",
        anchor_concept_uri="urn:opendv:am:Fund",
        required_attributes=[
            CqRequiredAttributeRef(
                concept_uri="urn:opendv:am:Fund",
                attribute_name="gross_exposure",
            )
        ],
        temporal_mode="AS_OF_PIT",
        as_of_timestamp="2026-01-15T00:00:00Z",
        rationale="Daily risk committee exposure check.",
    )
    assert cq.required_concept_uris == ["urn:opendv:am:Fund"]

    # Reject malformed CQ ID or unparseable ISO-8601 timestamp
    with pytest.raises(ValidationError):
        CompetencyQuestionSpec(
            cq_id="bad_id_without_prefix",
            question_text="Which active funds exist?",
            anchor_concept_uri="urn:opendv:am:Fund",
        )
    with pytest.raises(ValidationError):
        CompetencyQuestionSpec(
            cq_id="CQ-BAD-TS",
            question_text="What was fund NAV as of an invalid timestamp?",
            anchor_concept_uri="urn:opendv:am:Fund",
            temporal_mode="AS_OF_PIT",
            as_of_timestamp="not-a-timestamp",
        )

    # Pure functional upsert & remove helpers on GraphAOntology
    base_ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="am")
    assert base_ont.competency_questions == []
    ont_v1 = upsert_competency_question(base_ont, cq)
    assert len(ont_v1.competency_questions) == 1
    cq_updated = cq.model_copy(update={"rationale": "Updated risk rationale."})
    ont_v2 = upsert_competency_question(ont_v1, cq_updated)
    assert len(ont_v2.competency_questions) == 1
    assert ont_v2.competency_questions[0].rationale == "Updated risk rationale."
    ont_v3 = remove_competency_question(ont_v2, "CQ-FUND-001")
    assert ont_v3.competency_questions == []

    # Golden bundle JCS digest & hydration backward-compatibility
    from tests.helpers.archive_builder import hydrate_bundle_artifact_payloads

    assert GOLDEN_BUNDLE_PATH.is_file()
    with zipfile.ZipFile(GOLDEN_BUNDLE_PATH) as zf:
        for entry_name, model_cls in (
            ("artifacts/ontology.json", GraphAOntology),
            ("artifacts/vault_ir.json", CertifiedVaultIR),
        ):
            for env in hydrate_bundle_artifact_payloads(zf, entry_name):
                raw_payload = env["payload"]
                assert sha256_jcs(raw_payload) == env["content_sha256"]
                hydrated = model_cls.model_validate(raw_payload)
                if isinstance(hydrated, GraphAOntology):
                    assert hydrated.competency_questions == []
                elif isinstance(hydrated, CertifiedVaultIR):
                    assert hydrated.business_rule_sats == []


def test_cq2onto_steiner_coverage_catches_orphan_islands_and_passes_connected_subgraphs() -> None:
    """CQ2Onto (ONT-AP-006) verifies Steiner connectivity, attributes, and temporal roles."""
    (
        CompetencyQuestionSpec,
        CqRequiredAttributeRef,
        *_,
        verify_cq_ontology_coverage,
    ) = _slice33_competency()

    ontology, profiles, _, _ = _build_am_ontology_and_vault(include_bv_sat=False)

    # 1. Positive connected CQs (including parent_concept_uri inherited jurisdiction_code,
    #    multi-hop Security -> Fund -> PortfolioManager Steiner tree, BITEMPORAL_AS_AT, INTERVAL_HISTORY)
    valid_cqs = [
        CompetencyQuestionSpec(
            cq_id="CQ-CONN-MULTI",
            question_text="Count held securities per portfolio manager desk for non-US funds.",
            anchor_concept_uri="urn:opendv:am:PortfolioManager",
            required_concept_uris=[
                "urn:opendv:am:PortfolioManager",
                "urn:opendv:am:Fund",
                "urn:opendv:am:Security",
            ],
            required_attributes=[
                CqRequiredAttributeRef(
                    concept_uri="urn:opendv:am:PortfolioManager",
                    attribute_name="manager_desk",
                ),
                CqRequiredAttributeRef(
                    concept_uri="urn:opendv:am:Fund",
                    attribute_name="jurisdiction_code",  # inherited from FinancialVehicle!
                ),
                CqRequiredAttributeRef(
                    concept_uri="urn:opendv:am:Security",
                    attribute_name="isin",
                    agg_fn="COUNT_DISTINCT",
                ),
            ],
            filter_predicates=PredicateLeaf(
                op="NEQ",
                column="Fund.jurisdiction_code",
                literal="US",
            ),
            aggregation_grain_uris=["urn:opendv:am:PortfolioManager"],
            temporal_mode="CURRENT",
        ),
        CompetencyQuestionSpec(
            cq_id="CQ-BITEMP-OK",
            question_text="What was each fund's gross exposure bitemporally effective at T?",
            anchor_concept_uri="urn:opendv:am:Fund",
            required_attributes=[
                CqRequiredAttributeRef(
                    concept_uri="urn:opendv:am:Fund",
                    attribute_name="gross_exposure",
                )
            ],
            temporal_mode="BITEMPORAL_AS_AT",
            as_of_timestamp="2026-01-20T00:00:00Z",
        ),
        CompetencyQuestionSpec(
            cq_id="CQ-INTERVAL-OK",
            question_text="Show historical portfolio manager assignment intervals per fund.",
            anchor_concept_uri="urn:opendv:am:Fund",
            required_concept_uris=["urn:opendv:am:Fund", "urn:opendv:am:PortfolioManager"],
            required_relationship_uris=["urn:opendv:am:rel:fund_managed_by"],
            temporal_mode="INTERVAL_HISTORY",
        ),
    ]
    ont_connected = ontology.model_copy(update={"competency_questions": valid_cqs})
    assert verify_cq_ontology_coverage(ont_connected) == []
    v6b_ok = lint_ontology_antipatterns(ont_connected, profiles, policy="strict")
    assert not [d for d in v6b_ok if d.rule_id == "ONT-AP-006"]

    # 2. Adversarial CQs: disconnected orphan island, deferred concept, missing attribute,
    #    and ungrounded BITEMPORAL_AS_AT / INTERVAL_HISTORY
    orphan_concept = CanonicalBusinessConcept(
        concept_uri="urn:opendv:am:ComplianceAuditIsland",
        concept_name="ComplianceAuditIsland",
        description="Disconnected compliance island with zero relationships to Fund.",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
        attributes=[_attr("audit_id", "UTF8_STRING", "VARCHAR", is_bk=True, nullable=False)],
    )
    deferred_concept = CanonicalBusinessConcept(
        concept_uri="urn:opendv:am:DeferredDerivative",
        concept_name="DeferredDerivative",
        description="Wave-2 deferred concept.",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
        is_planned_deferral=True,
        attributes=[_attr("swap_id", "UTF8_STRING", "VARCHAR", is_bk=True, nullable=False)],
    )
    bad_cqs = [
        CompetencyQuestionSpec(
            cq_id="CQ-ERR-ISLAND",
            question_text="Join funds to disconnected compliance audit island records.",
            anchor_concept_uri="urn:opendv:am:Fund",
            required_concept_uris=[
                "urn:opendv:am:Fund",
                "urn:opendv:am:ComplianceAuditIsland",
            ],
        ),
        CompetencyQuestionSpec(
            cq_id="CQ-ERR-DEFERRED",
            question_text="List deferred derivative exposures for active funds.",
            anchor_concept_uri="urn:opendv:am:Fund",
            required_concept_uris=[
                "urn:opendv:am:Fund",
                "urn:opendv:am:DeferredDerivative",
            ],
        ),
        CompetencyQuestionSpec(
            cq_id="CQ-ERR-MISSING-ATTR",
            question_text="Project non-existent sharpe_ratio_5y attribute on Fund.",
            anchor_concept_uri="urn:opendv:am:Fund",
            required_attributes=[
                CqRequiredAttributeRef(
                    concept_uri="urn:opendv:am:Fund",
                    attribute_name="sharpe_ratio_5y",
                )
            ],
        ),
        CompetencyQuestionSpec(
            cq_id="CQ-ERR-BITEMP-NO-ROLE",
            question_text="Bitemporal desk lookup on PortfolioManager lacking temporal_role.",
            anchor_concept_uri="urn:opendv:am:PortfolioManager",
            required_attributes=[
                CqRequiredAttributeRef(
                    concept_uri="urn:opendv:am:PortfolioManager",
                    attribute_name="manager_desk",
                )
            ],
            temporal_mode="BITEMPORAL_AS_AT",
        ),
        CompetencyQuestionSpec(
            cq_id="CQ-ERR-INTERVAL-ISOLATED",
            question_text="Interval history on isolated compliance island without temporal_role.",
            anchor_concept_uri="urn:opendv:am:ComplianceAuditIsland",
            temporal_mode="INTERVAL_HISTORY",
        ),
    ]
    ont_broken = ontology.model_copy(
        update={
            "concepts": [*ontology.concepts, orphan_concept, deferred_concept],
            "competency_questions": bad_cqs,
        }
    )
    diags = verify_cq_ontology_coverage(ont_broken)
    flagged_cq_ids = {d.entity_name for d in diags if d.rule_id == "ONT-AP-006"}
    assert {
        "CQ-ERR-ISLAND",
        "CQ-ERR-DEFERRED",
        "CQ-ERR-MISSING-ATTR",
        "CQ-ERR-BITEMP-NO-ROLE",
        "CQ-ERR-INTERVAL-ISOLATED",
    }.issubset(flagged_cq_ids)

    # Under policy='strict', ONT-AP-006 escalates to ERROR; OntologyWaiverSpec waives under balanced
    strict_diags = [
        d
        for d in lint_ontology_antipatterns(ont_broken, profiles, policy="strict")
        if d.rule_id == "ONT-AP-006"
    ]
    assert strict_diags and all(d.severity == "ERROR" for d in strict_diags)

    island_diag = next(d for d in diags if d.entity_name == "CQ-ERR-ISLAND")
    ow = OntologyWaiverSpec(
        waiver_id=island_diag.suggested_waiver_id
        or waiver_id("ONTW", "ONT-AP-006", island_diag.concept_uri or "CQ-ERR-ISLAND"),
        rule_id="ONT-AP-006",
        concept_uri=island_diag.concept_uri or "urn:opendv:am:Fund",
        rationale="Compliance source scheduled for Wave 2 attachment.",
    )
    fail_cnt, waived_cnt, _ = evaluate_v6b_accounting([island_diag], ontology_waivers=[ow])
    assert fail_cnt == 0 and waived_cnt == 1


# ============================================================================
# 2. Expanded 10-Op PredicateLeaf & Zone-3 BusinessRuleSatSpec Across 11 Targets
# ============================================================================


def test_expanded_predicate_leaf_validation_python_oracle_and_8_dialect_sqlglot() -> None:
    """All 10 PredicateLeaf operators match between ir_kernel and DuckDB SQL + 8 dialects."""
    # Invalid operator/literal combinations fail strict Pydantic validation
    for bad_kwargs in (
        {"op": "IS_NULL", "column": "tier", "literal": "X"},
        {"op": "IS_NOT_NULL", "column": "tier", "literals": ["X"]},
        {"op": "IN", "column": "tier"},
        {"op": "IN", "column": "tier", "literal": "A", "literals": ["A"]},
        {"op": "NOT_IN", "column": "tier", "literals": []},
        {"op": "GT", "column": "amt"},
        {"op": "GT", "column": "flag", "literal": True},
        {"op": "LTE", "column": "amt", "literal": float("nan")},
        {"op": "EQ", "column": "amt", "literal": 10, "literals": [10]},
    ):
        with pytest.raises(ValidationError):
            PredicateLeaf(**bad_kwargs)  # type: ignore[arg-type]

    pred_tree = PredicateBranch(
        op="AND",
        children=[
            PredicateLeaf(op="GT", column="exposure", literal=100),
            PredicateLeaf(op="LTE", column="exposure", literal=500),
            PredicateLeaf(op="GTE", column="score", literal=3),
            PredicateLeaf(op="LT", column="score", literal=10),
            PredicateLeaf(op="IN", column="tier", literals=["GOLD", "PLATINUM"]),
            PredicateLeaf(op="NOT_IN", column="region", literals=["SANCTIONED", "BLOCKED"]),
            PredicateLeaf(op="NEQ", column="status", literal="CANCELLED"),
            PredicateLeaf(op="IS_NOT_NULL", column="desk"),
            PredicateBranch(
                op="OR",
                children=[
                    PredicateLeaf(op="IS_NULL", column="override_note"),
                    PredicateLeaf(op="EQ", column="is_verified", literal=True),
                ],
            ),
        ],
    )

    # Transpile across all 8 SQL dialects cleanly
    for tid in SQL_TARGET_IDS:
        dialect = get_dialect_profile(tid).sqlglot_dialect or "duckdb"
        sql_expr = predicate_to_sqlglot(pred_tree, table_alias="src", dialect=dialect).sql(
            dialect=dialect
        )
        assert sql_expr

    # Verify exact row-by-row parity between ir_kernel.evaluate_predicate and DuckDB execution
    test_rows = [
        {
            "id": 1,
            "exposure": 250,
            "score": 5,
            "tier": "GOLD",
            "region": "EU",
            "status": "ACTIVE",
            "desk": "MACRO",
            "override_note": None,
            "is_verified": False,
        },
        {
            "id": 2,
            "exposure": 100,  # fails GT 100
            "score": 5,
            "tier": "GOLD",
            "region": "EU",
            "status": "ACTIVE",
            "desk": "MACRO",
            "override_note": None,
            "is_verified": True,
        },
        {
            "id": 3,
            "exposure": 300,
            "score": 7,
            "tier": "SILVER",  # fails IN
            "region": "EU",
            "status": "ACTIVE",
            "desk": "MACRO",
            "override_note": "ok",
            "is_verified": True,
        },
        {
            "id": 4,
            "exposure": 300,
            "score": 7,
            "tier": "PLATINUM",
            "region": None,  # SQL NULL in NOT_IN -> False!
            "status": "ACTIVE",
            "desk": "MACRO",
            "override_note": None,
            "is_verified": True,
        },
        {
            "id": 5,
            "exposure": 500,
            "score": 3,
            "tier": "PLATINUM",
            "region": "US",
            "status": "ACTIVE",
            "desk": "RATES",
            "override_note": "reviewed",
            "is_verified": True,
        },
    ]

    conn = open_duckdb_conn()
    try:
        conn.execute(
            "CREATE TABLE pred_probe ("
            "id INT, exposure INT, score INT, tier VARCHAR, region VARCHAR, "
            "status VARCHAR, desk VARCHAR, override_note VARCHAR, is_verified BOOLEAN)"
        )
        insert_rows_duckdb(conn, "pred_probe", list(test_rows[0].keys()), test_rows)
        where_sql = predicate_to_sqlglot(pred_tree, dialect="duckdb").sql(dialect="duckdb")
        sql_matched_ids = {
            int(r[0])
            for r in conn.execute(
                f"SELECT id FROM pred_probe WHERE {where_sql} ORDER BY id"
            ).fetchall()
        }
    finally:
        conn.close()

    py_matched_ids = {int(r["id"]) for r in test_rows if evaluate_predicate(pred_tree, r)}
    assert sql_matched_ids == py_matched_ids == {1, 5}


def test_business_rule_sat_11_target_compilation_duckdb_div_safe_and_z0_bypass_guard(
    tmp_path: Path,
) -> None:
    """BusinessRuleSatSpec compiles across all 11 targets, executes safely in DuckDB, and blocks Z0->Z3 bypass."""
    (
        ColRefExpr,
        LiteralExpr,
        *_,
        BusinessSatInputSpec,
        BusinessComputedFieldSpec,
        DraftBusinessRuleSatSpec,
        _,
        _,
        _,
        _,
    ) = _slice33_business_vault()

    # 1. Schema-level guard: Z0/Z1 Bronze/Staging entity names & undeclared aliases rejected
    with pytest.raises(ValidationError):
        BusinessSatInputSpec(
            alias="b0",
            entity_name="stg_ibor_funds",
            join_kind="LEFT",
            join_on_hk_col="hk_fund",
        )
    with pytest.raises(ValidationError):
        DraftBusinessRuleSatSpec(
            sat_name="bv_sat_bad_alias",
            parent_name="hub_fund",
            rule_id="BR-BAD-01",
            inputs=[BusinessSatInputSpec(alias="h_fund", entity_name="hub_fund", join_kind="ANCHOR")],
            computed_fields=[
                BusinessComputedFieldSpec(
                    name="bad_col",
                    logical_type="UTF8_STRING",
                    expr=ColRefExpr(source_alias="undeclared_alias", column_name="fund_name"),
                )
            ],
        )

    _, _, _, certified = _build_am_ontology_and_vault(include_bv_sat=True)
    assert len(certified.business_rule_sats) == 1
    bv_spec = certified.business_rule_sats[0]
    assert bv_spec.sat_name == "bv_sat_fund_ratios"
    assert bv_spec.zone_id == "Z3"

    gate = TargetEvalGate()

    # 2. All 8 SQL dialects pass SqlGlotVaultCompiler + EVAL-AST-01 & Alg A.6 AST verification
    for tid in SQL_TARGET_IDS:
        bundle = SqlGlotVaultCompiler(tid).compile(certified)
        assert "bv_sat_fund_ratios" in bundle.ddl_sql
        assert "bv_sat_fund_ratios" in bundle.dml_sql
        assert "nullif(" in bundle.dml_sql.lower()
        ast_errs = gate.verify_sql_ast(tid, bundle.full_sql, ir=certified, raise_on_error=False)
        assert ast_errs == [], f"{tid} AST errors: {ast_errs}"

    # 3. Format emitters: dbt (Target 9), Iceberg v2 (Target 10), Parquet ZSTD (Target 11)
    dbt_dir = tmp_path / "dbt_out"
    dbt_bundle = DbtEmitter().emit(certified, dbt_sql_dialect="duckdb", output_dir=dbt_dir)
    assert "models/Z3_business_vault/bv_sat_fund_ratios.sql" in dbt_bundle.files
    dbt_bv_sql = dbt_bundle.files["models/Z3_business_vault/bv_sat_fund_ratios.sql"]
    assert "ref('hub_fund')" in dbt_bv_sql
    assert "ref('sat_fund_core')" in dbt_bv_sql
    assert "ref('sat_fund_nav')" in dbt_bv_sql
    assert gate.verify_format_bundle("dbt", dbt_dir, certified, raise_on_error=False) == []

    ice_dir = tmp_path / "iceberg_out"
    ice_bundle = IcebergEmitter().emit(certified, output_dir=ice_dir)
    assert "business_vault/bv_sat_fund_ratios/metadata/v1.metadata.json" in ice_bundle.files
    assert gate.verify_format_bundle("iceberg", ice_dir, certified, raise_on_error=False) == []

    pq_dir = tmp_path / "parquet_out"
    ParquetEmitter().emit(certified, pq_dir)
    bv_pq = pq_dir / "business_vault" / "bv_sat_fund_ratios" / "wave=W001" / "part-00000.zstd.parquet"
    assert bv_pq.is_file()
    assert pq.read_table(bv_pq).num_rows == 1  # Ghost seed row
    assert gate.verify_format_bundle("parquet", pq_dir, certified, raise_on_error=False) == []

    # 4. Real :memory: DuckDB execution verifying DIV_SAFE (0 denominator -> NULL), COALESCE, CASE WHEN, & hash_diff
    conn = open_duckdb_conn()
    try:
        _populate_duckdb_vault(conn, certified, _sample_ibor_rows())
        rows = conn.execute(
            "SELECT h.fund_code, b.leverage_ratio, b.effective_fee_bps, "
            "b.adjusted_fee_bps, b.risk_band, LOWER(HEX(b.hash_diff)) "
            "FROM business_vault.bv_sat_fund_ratios AS b "
            "INNER JOIN raw_vault.hub_fund AS h ON h.hk_fund = b.hk_fund "
            "WHERE b.hk_fund <> FROM_HEX(REPEAT('00', 32)) "
            "AND b.hk_fund <> FROM_HEX(REPEAT('ff', 32)) "
            "ORDER BY h.fund_code"
        ).fetchall()
    finally:
        conn.close()

    assert len(rows) == 3
    by_fund = {r[0]: r for r in rows}

    # FND-ALPHA: latest bitemporal NAV is 210 / 100 = 2.1, override_fee=60, adjusted=(60+5)-(2*2)=61, ELEVATED
    assert Decimal(str(by_fund["FND-ALPHA"][1])) == Decimal("2.100000")
    assert Decimal(str(by_fund["FND-ALPHA"][2])) == Decimal("60.0000")
    assert Decimal(str(by_fund["FND-ALPHA"][3])) == Decimal("61.0000")
    assert by_fund["FND-ALPHA"][4] == "ELEVATED"

    # FND-EURO: 80 / 100 = 0.8, fallback base_fee=35, adjusted=(35+5)-4=36, NON_US_STANDARD (IE != US)
    assert Decimal(str(by_fund["FND-EURO"][1])) == Decimal("0.800000")
    assert Decimal(str(by_fund["FND-EURO"][2])) == Decimal("35.0000")
    assert Decimal(str(by_fund["FND-EURO"][3])) == Decimal("36.0000")
    assert by_fund["FND-EURO"][4] == "NON_US_STANDARD"

    # FND-ZERO: benchmark_nav == 0 -> DIV_SAFE yields None without crash! strategy_tier IS NULL -> UNCLASSIFIED
    assert by_fund["FND-ZERO"][1] is None
    assert Decimal(str(by_fund["FND-ZERO"][2])) == Decimal("50.0000")
    assert Decimal(str(by_fund["FND-ZERO"][3])) == Decimal("51.0000")
    assert by_fund["FND-ZERO"][4] == "UNCLASSIFIED"

    # Verify bv_sat_fund_ratios hash_diff matches ir_kernel Alg A.5 SAT_HASH_DIFF bit-for-bit
    bv_hd_recipe = HashRecipeSpec(
        target_col="hash_diff",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["adjusted_fee_bps", "effective_fee_bps", "leverage_ratio", "risk_band"],
        sort_alphabetically=True,
        key_columns=["hk_fund"],
    )
    bv_col_types = {f.name: f.logical_type for f in bv_spec.computed_fields}
    expected_zero_hd = execute_hash_recipe(
        bv_hd_recipe,
        {
            "leverage_ratio": None,
            "effective_fee_bps": Decimal("50.0000"),
            "adjusted_fee_bps": Decimal("51.0000"),
            "risk_band": "UNCLASSIFIED",
        },
        column_types=bv_col_types,
    )
    assert by_fund["FND-ZERO"][5] == expected_zero_hd

    # 5. Adversarial SqlAstVerifier guard: direct Z0 -> Z3 Bronze bypass & Z1 -> bv_sat_* bypass fail EVAL-AST-01
    ast_verifier = SqlAstVerifier()
    z0_bypass_diags = ast_verifier.verify_sql(
        "INSERT INTO business_vault.bv_sat_fund_ratios (hk_fund, risk_band) "
        "SELECT FROM_HEX(REPEAT('11', 32)), fund_name FROM bronze.ibor_funds;",
        "duckdb_local",
        ir=certified,
    )
    assert any(d.rule_id == "EVAL-AST-01" for d in z0_bypass_diags)

    z1_bypass_diags = ast_verifier.verify_sql(
        "CREATE OR REPLACE VIEW business_vault.vw_illegal_stg_bypass AS "
        "SELECT fund_code FROM staging.stg_ibor_funds;",
        "duckdb_local",
        ir=certified,
    )
    assert any(d.rule_id == "EVAL-AST-01" for d in z1_bypass_diags)


# ============================================================================
# 3. Executable CQ2SQL (CURRENT, AS_OF_PIT, INTERVAL_HISTORY) & Fan-Out Guard
# ============================================================================


def test_cq2sql_current_asof_pit_interval_history_and_fanout_detection() -> None:
    """CQ2SQL compiles & executes read-only Z3/Z4 DuckDB queries and detects Cartesian fan-out."""
    (CompetencyQuestionSpec, CqRequiredAttributeRef, *_) = _slice33_competency()
    (
        compile_cq_to_sql,
        execute_and_prove_cq_sql,
        verify_raw_cq_sql_against_grain,
        *_,
    ) = _slice33_provers()

    ontology, profiles, _, certified = _build_am_ontology_and_vault(include_bv_sat=True)

    cq_current = CompetencyQuestionSpec(
        cq_id="CQ-SQL-CURRENT",
        question_text="List current fund name and gross exposure for non-US or high-conviction funds.",
        anchor_concept_uri="urn:opendv:am:Fund",
        required_attributes=[
            CqRequiredAttributeRef(concept_uri="urn:opendv:am:Fund", attribute_name="fund_code"),
            CqRequiredAttributeRef(concept_uri="urn:opendv:am:Fund", attribute_name="fund_name"),
            CqRequiredAttributeRef(
                concept_uri="urn:opendv:am:Fund", attribute_name="gross_exposure"
            ),
        ],
        filter_predicates=PredicateLeaf(op="GT", column="gross_exposure", literal=85),
        temporal_mode="CURRENT",
    )

    cq_pit_jan = CompetencyQuestionSpec(
        cq_id="CQ-SQL-PIT-JAN",
        question_text="What was each fund's gross exposure as of 2026-01-15 (before Feb restatement)?",
        anchor_concept_uri="urn:opendv:am:Fund",
        required_attributes=[
            CqRequiredAttributeRef(concept_uri="urn:opendv:am:Fund", attribute_name="fund_code"),
            CqRequiredAttributeRef(
                concept_uri="urn:opendv:am:Fund", attribute_name="gross_exposure"
            ),
        ],
        temporal_mode="AS_OF_PIT",
        as_of_timestamp="2026-01-15T00:00:00Z",
    )

    cq_pit_feb = CompetencyQuestionSpec(
        cq_id="CQ-SQL-PIT-FEB",
        question_text="What was FND-ALPHA's gross exposure bitemporally as of 2026-02-10?",
        anchor_concept_uri="urn:opendv:am:Fund",
        required_attributes=[
            CqRequiredAttributeRef(concept_uri="urn:opendv:am:Fund", attribute_name="fund_code"),
            CqRequiredAttributeRef(
                concept_uri="urn:opendv:am:Fund", attribute_name="gross_exposure"
            ),
        ],
        filter_predicates=PredicateLeaf(op="EQ", column="fund_code", literal="FND-ALPHA"),
        temporal_mode="BITEMPORAL_AS_AT",
        as_of_timestamp="2026-02-10T00:00:00Z",
    )

    cq_intervals = CompetencyQuestionSpec(
        cq_id="CQ-SQL-INTERVALS",
        question_text="Show the full effective interval history of fund-to-manager assignments.",
        anchor_concept_uri="urn:opendv:am:Fund",
        required_concept_uris=["urn:opendv:am:Fund", "urn:opendv:am:PortfolioManager"],
        required_relationship_uris=["urn:opendv:am:rel:fund_managed_by"],
        temporal_mode="INTERVAL_HISTORY",
    )

    ont_with_cqs = ontology.model_copy(
        update={
            "competency_questions": [cq_current, cq_pit_jan, cq_pit_feb, cq_intervals]
        }
    )

    conn = open_duckdb_conn()
    try:
        aliases = _populate_duckdb_vault(conn, certified, _sample_ibor_rows())

        for cq in ont_with_cqs.competency_questions:
            plan = compile_cq_to_sql(cq, ont_with_cqs, certified, aliases=aliases)
            validate_readonly_query_sql(plan.sql)
            assert "bronze." not in plan.sql.lower()
            assert "staging." not in plan.sql.lower()

        res_cur = execute_and_prove_cq_sql(conn, cq_current, ont_with_cqs, certified, aliases=aliases)
        assert res_cur.passed is True, res_cur.error_message
        assert res_cur.fanout_detected is False
        assert res_cur.zero_or_ghost_leaked is False
        # FND-ALPHA (210 > 85) and FND-ZERO (90 > 85); FND-EURO is 80
        assert res_cur.row_count == 2

        res_jan = execute_and_prove_cq_sql(conn, cq_pit_jan, ont_with_cqs, certified, aliases=aliases)
        assert res_jan.passed is True and res_jan.fanout_detected is False
        assert res_jan.row_count == 3
        jan_rows = dict(conn.execute(res_jan.sql).fetchall())
        assert Decimal(str(jan_rows["FND-ALPHA"])) == Decimal("120.0000")

        res_feb = execute_and_prove_cq_sql(conn, cq_pit_feb, ont_with_cqs, certified, aliases=aliases)
        assert res_feb.passed is True and res_feb.fanout_detected is False
        assert res_feb.row_count == 1
        feb_rows = dict(conn.execute(res_feb.sql).fetchall())
        assert Decimal(str(feb_rows["FND-ALPHA"])) == Decimal("210.0000")

        res_int = execute_and_prove_cq_sql(
            conn, cq_intervals, ont_with_cqs, certified, aliases=aliases
        )
        assert res_int.passed is True and res_int.fanout_detected is False
        # FND-ALPHA has 2 historical manager intervals (MGR-01 then MGR-02) + FND-EURO has 1 = 3
        assert res_int.row_count == 3

        # Adversarial fan-out check 1: raw un-deduplicated Satellite join multiplies FND-ALPHA rows (2 versions > 1 fund)
        bad_fanout_sql = (
            "SELECT h.hk_fund, s.gross_exposure "
            "FROM raw_vault.hub_fund AS h "
            "INNER JOIN raw_vault.sat_fund_nav AS s ON s.hk_fund = h.hk_fund "
            "WHERE h.hk_fund <> FROM_HEX(REPEAT('00', 32)) "
            "AND h.hk_fund <> FROM_HEX(REPEAT('ff', 32))"
        )
        fanout_raw = verify_raw_cq_sql_against_grain(conn, bad_fanout_sql, ["hk_fund"])
        assert fanout_raw.fanout_detected is True
        assert fanout_raw.passed is False

        # Adversarial fan-out check 2: ungrouped multi-branch 1:M chasm trap across
        # Fund -> (2 manager assignment rows in link/history OR parallel 1:M branches)
        # Add a second 1:M concept Breach linked MANY_TO_ONE to Fund so Fund branches 1:M to Security AND 1:M to Breach
        breach_concept = CanonicalBusinessConcept(
            concept_uri="urn:opendv:am:MandateBreach",
            concept_name="MandateBreach",
            description="Compliance breach event on a fund.",
            key_authority_tier="TIER_2_ENTERPRISE_SOR",
            attributes=[_attr("breach_id", "UTF8_STRING", "VARCHAR", is_bk=True, nullable=False)],
        )
        breach_rel = OntologyRelationship(
            relationship_uri="urn:opendv:am:rel:breach_on_fund",
            relationship_name="breach_on_fund",
            source_concept_uri="urn:opendv:am:MandateBreach",
            target_concept_uri="urn:opendv:am:Fund",
            cardinality="MANY_TO_ONE",
            target_link="lnk_fund_manager",
            grain_semantics="Many breaches per fund.",
            description="Breach on fund.",
        )
        ont_chasm = ont_with_cqs.model_copy(
            update={
                "concepts": [*ont_with_cqs.concepts, breach_concept],
                "relationships": [
                    ont_with_cqs.relationships[0],
                    OntologyRelationship(
                        relationship_uri="urn:opendv:am:rel:security_held_by_fund",
                        relationship_name="held_by_fund",
                        source_concept_uri="urn:opendv:am:Security",
                        target_concept_uri="urn:opendv:am:Fund",
                        cardinality="MANY_TO_ONE",
                        target_link="lnk_fund_security",
                        grain_semantics="Many securities per fund.",
                        description="Security held by fund.",
                    ),
                    breach_rel,
                ],
            }
        )
        cq_chasm = CompetencyQuestionSpec(
            cq_id="CQ-CHASM-TRAP",
            question_text="Ungrouped join of Fund to both multiple Securities and multiple Breaches.",
            anchor_concept_uri="urn:opendv:am:Fund",
            required_concept_uris=[
                "urn:opendv:am:Fund",
                "urn:opendv:am:Security",
                "urn:opendv:am:MandateBreach",
            ],
            temporal_mode="CURRENT",
        )
        res_chasm = execute_and_prove_cq_sql(conn, cq_chasm, ont_chasm, certified, aliases=aliases)
        assert res_chasm.fanout_detected is True
        assert res_chasm.passed is False
    finally:
        conn.close()

    # DuckDbProverAdapter end-to-end integration preserves len(dyn_results) == 15
    prover = DuckDbProverAdapter()
    cq_results = prover.prove_competency_questions(
        certified,
        ont_with_cqs,
        profiles,
        source_rows_by_table=_sample_ibor_rows(),
    )
    assert len(cq_results) == 4 and all(r.passed for r in cq_results)


# ============================================================================
# 4. Metamorphic DuckDB Testing (MR-1, MR-2, MR-3) — Invariance & Bug Detection
# ============================================================================


def test_metamorphic_mr1_mr2_mr3_valid_vault_invariance_and_adversarial_detection() -> None:
    """MR-1..MR-3 pass on valid Vaults and deterministically catch injected bugs."""
    (
        _,
        _,
        _,
        probe_mr1_permutation_and_microbatch_invariance,
        probe_mr2_k_step_idempotency_and_monotonic_append,
        probe_mr3_attribute_order_hash_diff_invariance,
        run_metamorphic_suite,
    ) = _slice33_provers()

    ontology, profiles, _, certified = _build_am_ontology_and_vault(include_bv_sat=True)
    rows = _sample_ibor_rows()

    # 1. Valid Vault passes full MR-1..MR-3 suite & DuckDbProverAdapter.prove(run_metamorphic=True)
    suite = run_metamorphic_suite(certified, profiles, source_rows_by_table=rows, k_replays=3)
    assert suite.all_passed is True, suite.results
    assert set(suite.results.keys()) == {"MR-1", "MR-2", "MR-3"}
    assert all(res.passed for res in suite.results.values())

    prover = DuckDbProverAdapter()
    prover_rep = prover.prove(
        certified,
        profiles,
        source_rows_by_table=rows,
        ontology=ontology,
        run_metamorphic=True,
    )
    # CRITICAL: len(dyn_results) MUST remain strictly 15
    assert len(prover_rep.dyn_results) == 15
    assert prover_rep.metamorphic_results == {"MR-1": True, "MR-2": True, "MR-3": True}

    # 2. MR-1 Adversarial Test: inject arrival-order-dependent non-deterministic tie-breaking
    #    Duplicate FND-ALPHA in Bronze with conflicting fund_name at identical timestamp + FIRST() DML
    mr1_rows = {
        **rows,
        "ibor.funds": [
            *rows["ibor.funds"],
            {
                "fund_code": "FND-ALPHA",
                "fund_name": "Alpha Shadow Conflicting Arrival",
                "strategy_tier": "MACRO_ALT",
                "jurisdiction_code": "US",
                "base_fee_bps": Decimal("99.0000"),
                "override_fee_bps": Decimal("88.0000"),
                "load_dts": "2026-01-10T08:00:00Z",
            },
        ],
    }
    good_bundle = SqlGlotVaultCompiler("duckdb_local").compile(certified)
    nondet_sat_dml = [
        (
            "INSERT INTO raw_vault.sat_fund_core "
            "(hk_fund, load_dts, rec_src, hash_diff, fund_name, strategy_tier, "
            "jurisdiction_code, base_fee_bps, override_fee_bps) "
            "SELECT hk_fund, FIRST(load_dts), FIRST(rec_src), FIRST(hash_diff), "
            "FIRST(fund_name), FIRST(strategy_tier), FIRST(jurisdiction_code), "
            "FIRST(base_fee_bps), FIRST(override_fee_bps) "
            "FROM staging.stg_ibor_funds "
            "WHERE hk_fund <> FROM_HEX(REPEAT('00', 32)) "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM raw_vault.sat_fund_core AS t WHERE t.hk_fund = staging.stg_ibor_funds.hk_fund"
            ") "
            "GROUP BY hk_fund"
            if "INSERT INTO raw_vault.sat_fund_core" in stmt and "SYSTEM_SEED" not in stmt
            else stmt
        )
        for stmt in good_bundle.dml_statements
    ]
    mr1_bad = probe_mr1_permutation_and_microbatch_invariance(
        certified,
        profiles,
        source_rows_by_table=mr1_rows,
        dml_override=nondet_sat_dml,
    )
    assert mr1_bad.passed is False
    assert mr1_bad.mismatched_entities

    # 3. MR-2 Disjoint-Append Monotonicity + Adversarial Non-Idempotent Replay Detection
    disjoint_append = {
        "ibor.funds": [
            {
                "fund_code": "FND-NORDIC-NEW",
                "fund_name": "Nordic Climate Transition",
                "strategy_tier": "HIGH_CONVICTION",
                "jurisdiction_code": "SE",
                "base_fee_bps": Decimal("65.0000"),
                "override_fee_bps": None,
                "load_dts": "2026-03-01T08:00:00Z",
            }
        ],
        "ibor.fund_navs": [
            {
                "fund_code": "FND-NORDIC-NEW",
                "gross_exposure": Decimal("175.0000"),
                "benchmark_nav": Decimal("100.0000"),
                "nav_effective_dts": "2026-03-01T00:00:00Z",
                "load_dts": "2026-03-01T08:00:00Z",
            }
        ],
    }
    mr2_ok = probe_mr2_k_step_idempotency_and_monotonic_append(
        certified,
        profiles,
        source_rows_by_table=rows,
        disjoint_append_rows_by_table=disjoint_append,
        k_replays=3,
    )
    assert mr2_ok.passed is True, mr2_ok.detail

    # Inject faulty non-idempotent DML that bumps load_dts on every replay without hash_diff anti-join
    non_idempotent_dml = [
        *good_bundle.dml_statements,
        (
            "INSERT INTO raw_vault.sat_manager_core (hk_manager, load_dts, rec_src, hash_diff, manager_desk) "
            "SELECT hk_manager, load_dts + INTERVAL ((SELECT COUNT(*) FROM raw_vault.sat_manager_core)) SECOND, "
            "rec_src, hash_diff, manager_desk "
            "FROM staging.stg_ibor_managers "
            "WHERE hk_manager <> FROM_HEX(REPEAT('00', 32))"
        ),
    ]
    mr2_bad = probe_mr2_k_step_idempotency_and_monotonic_append(
        certified,
        profiles,
        source_rows_by_table=rows,
        k_replays=2,
        dml_override=non_idempotent_dml,
    )
    assert mr2_bad.passed is False
    assert any("sat_manager_core" in ent for ent in mr2_bad.mismatched_entities)

    # 4. MR-3 Attribute Declaration-Order Permutation Bit-Identical FIXED_BINARY_32 hash_diff
    mr3_ok = probe_mr3_attribute_order_hash_diff_invariance(
        certified,
        profiles,
        source_rows_by_table=rows,
    )
    assert mr3_ok.passed is True, mr3_ok.detail

    # Corrupt sort_alphabetically=False on multi-attribute sat_fund_core (& its staging recipe) -> MR-3 catches drift!
    corrupted_sats = [
        (
            s.model_copy(
                update={
                    "hash_recipe": s.hash_recipe.model_copy(update={"sort_alphabetically": False}),
                    "source_bindings": [
                        sb.model_copy(
                            update={
                                "hash_recipe": sb.hash_recipe.model_copy(
                                    update={"sort_alphabetically": False}
                                )
                                if sb.hash_recipe
                                else None
                            }
                        )
                        for sb in s.source_bindings
                    ],
                }
            )
            if s.sat_name == "sat_fund_core" and s.hash_recipe is not None
            else s
        )
        for s in certified.satellites
    ]
    corrupted_stgs = [
        (
            stg.model_copy(
                update={
                    "hash_recipes": [
                        r.model_copy(update={"sort_alphabetically": False})
                        if r.recipe_kind == "SAT_HASH_DIFF"
                        else r
                        for r in stg.hash_recipes
                    ]
                }
            )
            if stg.source_table_id == "ibor.funds"
            else stg
        )
        for stg in certified.staging_views
    ]
    unsorted_ir = certified.model_copy(
        update={"satellites": corrupted_sats, "staging_views": corrupted_stgs}
    )
    mr3_bad = probe_mr3_attribute_order_hash_diff_invariance(
        unsorted_ir,
        profiles,
        source_rows_by_table=rows,
    )
    assert mr3_bad.passed is False
    assert "sat_fund_core" in mr3_bad.mismatched_entities
