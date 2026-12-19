"""Behavioral tests for WP-1B.5 micro-batched DuckDB prover, lazy store, and CQ statuses."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from opendv.models.competency import CompetencyQuestionSpec, CqRequiredAttributeRef
from opendv.models.diagnostics import IRProverReport, RealDataRuleResult
from opendv.models.modeling_preferences import CachedTableSample
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.pii_tokenizer import compute_salt_digest
from opendv.models.json_hasher import sha256_jcs
from opendv.models.policy import CegarPolicy
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DraftField,
    LinkParticipantSpec,
    PredicateLeaf,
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
    MartViewSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import build_input_provenance
from opendv.project.stores import SqliteProjectStore, SqliteRuntimeStore
from opendv.service.workflows._vault_provenance import compute_wave_input_provenance
from opendv.sources.proving_cache import LocalProvingRowStore, compute_proving_table_fingerprint
from opendv.storage.prover._micro_batch import (
    MICRO_BATCH_TABLE_LIMIT,
    _cap_counterexamples,
    execute_micro_batched_proof,
    plan_micro_batches,
)
from opendv.storage.prover._micro_batch_plan import build_index, z3_closure
from opendv.storage.prover.duckdb_prover import (
    DuckDbProverAdapter,
    _cq_exec,
    cq_resolve_graph,
    open_duckdb_conn,
    scrub_prover_exception,
)
from opendv.storage.sql_ast_verifier import SqlAstVerifier
from opendv.storage.sql_compiler.compiler import CompiledSqlBundle, SqlGlotVaultCompiler
from opendv.verifier.ports import VerifierContext
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates


def _f(field_id: int, name: str, logical_type: str, nullable: bool) -> IRField:
    return IRField(
        field_id=field_id, name=name, logical_type=logical_type, nullable=nullable, is_pii=False
    )


def _make_hub_spec(name: str, concept_uri: str, tids: Sequence[str], bk_col: str = "id") -> CertifiedHubSpec:
    hk = f"hk_{name.removeprefix('hub_')}"
    return CertifiedHubSpec(
        hub_name=name,
        concept_uri=concept_uri,
        key_tier="TIER_2_ENTERPRISE_SOR",
        business_keys=[
            BusinessKeyPart(
                source_id="src", table_id=tids[0], col_name=bk_col,
                key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="CORP",
            )
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="src",
                table_id=tid,
                col_mappings={bk_col: bk_col},
                key_tier="TIER_2_ENTERPRISE_SOR",
            )
            for tid in tids
        ],
        columns=[
            _f(1, hk, "FIXED_BINARY_32", False),
            _f(2, "bkcc", "UTF8_STRING", False),
            _f(3, "load_dts", "TIMESTAMP_UTC_US", False),
            _f(4, "rec_src", "UTF8_STRING", False),
            _f(5, bk_col, "UTF8_STRING", False),
        ],
        hash_recipe=HashRecipeSpec(
            recipe_kind="HUB_HK",
            target_col=hk,
            bkcc_literal="CORP",
            source_columns=[bk_col],
            sort_alphabetically=False,
        ),
        physical_hints=PhysicalLayoutHints(),
    )


def _make_sat_spec(sat_name: str, parent_hub: str, tid: str, attr_name: str = "val") -> CertifiedSatelliteSpec:
    phk = f"hk_{parent_hub.removeprefix('hub_')}"
    return CertifiedSatelliteSpec(
        sat_name=sat_name,
        sat_kind="STANDARD",
        parent_name=parent_hub,
        source_id="src",
        source_table_id=tid,
        source_bindings=[
            SourceBindingSpec(source_id="src", table_id=tid, col_mappings={attr_name: attr_name})
        ],
        attributes=[DraftField(name=attr_name, logical_type="UTF8_STRING", nullable=True, is_pii=False)],
        columns=[
            _f(1, phk, "FIXED_BINARY_32", False),
            _f(2, "load_dts", "TIMESTAMP_UTC_US", False),
            _f(3, "rec_src", "UTF8_STRING", False),
            _f(4, "hash_diff", "FIXED_BINARY_32", False),
            _f(5, attr_name, "UTF8_STRING", True),
        ],
        hash_recipe=HashRecipeSpec(
            recipe_kind="SAT_HASH_DIFF",
            target_col="hash_diff",
            source_columns=[attr_name],
            sort_alphabetically=True,
        ),
        physical_hints=PhysicalLayoutHints(),
    )


def _ca(name: str) -> ConceptAttribute:
    return ConceptAttribute(
        name=name, logical_type="UTF8_STRING", sql_type_hint="VARCHAR",
        nullable=True, is_business_key=False, is_pii=False,
    )


def _make_bronze_and_stg(
    tid: str, tname: str, hub_name: str, attr_name: str = "val", *, bk_col: str = "id"
) -> tuple[BronzeTableSpec, StagingViewSpec, TableProfile]:
    hk = f"hk_{hub_name.removeprefix('hub_')}"
    b_cols = [
        _f(1, bk_col, "UTF8_STRING", False),
        _f(2, attr_name, "UTF8_STRING", True),
    ]
    bronze = BronzeTableSpec(
        table_name=tname, source_id="src", source_table_id=tid, columns=b_cols
    )
    stg = StagingViewSpec(
        view_name=f"stg_{tname}",
        source_id="src",
        source_table_id=tid,
        col_lineage_mappings={bk_col: bk_col, attr_name: attr_name},
        hash_recipes=[
            HashRecipeSpec(
                recipe_kind="HUB_HK", target_col=hk,
                bkcc_literal="CORP", source_columns=[bk_col], sort_alphabetically=False,
            ),
            HashRecipeSpec(
                recipe_kind="SAT_HASH_DIFF", target_col="hash_diff",
                source_columns=[attr_name], sort_alphabetically=True,
            ),
        ],
        projected_fields=[
            _f(1, hk, "FIXED_BINARY_32", False),
            _f(2, "hash_diff", "FIXED_BINARY_32", False),
            _f(3, bk_col, "UTF8_STRING", False),
            _f(4, attr_name, "UTF8_STRING", True),
        ],
    )
    prof = TableProfile(
        table_id=tid,
        table_name=tname,
        row_count_est=1,
        columns=[
            ColumnProfile(
                col_name=bk_col, sql_type="VARCHAR", nullable=False,
                is_pk=True, null_ratio=0.0, distinct_count_est=1,
            ),
            ColumnProfile(
                col_name=attr_name, sql_type="VARCHAR", nullable=True,
                is_pk=False, null_ratio=0.0, distinct_count_est=1,
            ),
        ],
    )
    return bronze, stg, prof


def _build_standard_estate(n_tables: int = 210) -> tuple[CertifiedVaultIR, list[SourceProfile]]:
    bronzes: list[BronzeTableSpec] = []
    stgs: list[StagingViewSpec] = []
    hubs: list[CertifiedHubSpec] = []
    sats: list[CertifiedSatelliteSpec] = []
    tprofs: list[TableProfile] = []
    for i in range(n_tables):
        tname = f"ent_{i:03d}"
        tid = f"src:{tname}"
        hname = f"hub_{tname}"
        b, s, tp = _make_bronze_and_stg(tid, tname, hname, f"val_{i:03d}")
        bronzes.append(b)
        stgs.append(s)
        hubs.append(_make_hub_spec(hname, f"urn:ent:{i:03d}", [tid]))
        sats.append(_make_sat_spec(f"sat_{tname}", hname, tid, f"val_{i:03d}"))
        tprofs.append(tp)
    pits = [
        PitBridgeSpec(
            object_name="pit_ent_000", object_kind="PIT", root_hub="hub_ent_000",
            target_satellites_or_links=["sat_ent_000"], grain_cols=["hk_ent_000", "snapshot_dts"],
        )
    ]
    marts = [
        MartViewSpec(
            view_name="mart_ent_000_cur", view_kind="CURRENT",
            root_entity="hub_ent_000", joined_entities=["sat_ent_000"],
            columns=[
                _f(1, "hk_ent_000", "FIXED_BINARY_32", False),
                _f(2, "val_000", "UTF8_STRING", True),
            ],
            select_exprs={
                "hk_ent_000": "hub_ent_000.hk_ent_000",
                "val_000": "sat_ent_000.val_000",
            },
        )
    ]
    ir = CertifiedVaultIR(
        project_id="proj-std", ontology_version="1.0", wave_number=1,
        bronze_tables=bronzes, staging_views=stgs, hubs=hubs, satellites=sats,
        pit_bridges=pits, information_marts=marts,
    )
    prof = SourceProfile(
        source_id="src", schema_fingerprint="fp-std", table_count=len(tprofs), tables=tprofs
    )
    return ir, [prof]


def _build_high_fan_in_estate(
    n_feeders: int = 215, *, cross_source_sats: bool = False
) -> tuple[CertifiedVaultIR, list[SourceProfile], GraphAOntology]:
    bronzes: list[BronzeTableSpec] = []
    stgs: list[StagingViewSpec] = []
    sats: list[CertifiedSatelliteSpec] = []
    tprofs: list[TableProfile] = []
    tids: list[str] = []
    for i in range(n_feeders):
        tname = f"cust_{i:03d}"
        tid = f"src:{tname}"
        tids.append(tid)
        b, s, tp = _make_bronze_and_stg(tid, tname, "hub_customer", f"attr_{i:03d}")
        bronzes.append(b)
        stgs.append(s)
        sats.append(_make_sat_spec(f"sat_customer_{i:03d}", "hub_customer", tid, f"attr_{i:03d}"))
        tprofs.append(tp)

    # Extra secondary hub in a separate star to exercise cross-slice CQ deferral.
    b_ord, s_ord, tp_ord = _make_bronze_and_stg("src:orders", "orders", "hub_order", "order_code")
    bronzes.append(b_ord)
    stgs.append(s_ord)
    tprofs.append(tp_ord)

    hub_tids = [tids[0]] if cross_source_sats else tids
    hub_cust = _make_hub_spec("hub_customer", "urn:Customer", hub_tids)
    hub_ord = _make_hub_spec("hub_order", "urn:Order", ["src:orders"])
    sat_ord = _make_sat_spec("sat_order", "hub_order", "src:orders", "order_code")
    pits = [
        PitBridgeSpec(
            object_name="pit_customer", object_kind="PIT", root_hub="hub_customer",
            target_satellites_or_links=["sat_customer_000", "sat_customer_001"],
            grain_cols=["hk_customer", "snapshot_dts"],
        )
    ]
    marts = [
        MartViewSpec(
            view_name="mart_customer_cur", view_kind="CURRENT",
            root_entity="hub_customer", joined_entities=["sat_customer_000"],
            columns=[
                _f(1, "hk_customer", "FIXED_BINARY_32", False),
                _f(2, "attr_000", "UTF8_STRING", True),
            ],
            select_exprs={
                "hk_customer": "hub_customer.hk_customer",
                "attr_000": "sat_customer_000.attr_000",
            },
        )
    ]
    ir = CertifiedVaultIR(
        project_id="proj-hfi", ontology_version="1.0", wave_number=1,
        bronze_tables=bronzes, staging_views=stgs, hubs=[hub_cust, hub_ord],
        satellites=[*sats, sat_ord], pit_bridges=pits, information_marts=marts,
    )
    prof = SourceProfile(
        source_id="src", schema_fingerprint="fp-hfi", table_count=len(tprofs), tables=tprofs
    )
    ont = GraphAOntology(
        ontology_version="1.0",
        domain_namespace="retail",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:Customer",
                concept_name="Customer",
                description="Enterprise customer entity.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[ConceptTableBinding(source_id="src", table_id=tids[0], col_name="id")],
                attributes=[_ca("attr_000"), _ca("attr_001"), _ca("attr_210")],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:Order",
                concept_name="Order",
                description="Customer order.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[ConceptTableBinding(source_id="src", table_id="src:orders", col_name="id")],
                attributes=[_ca("order_code")],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:rel:placed",
                relationship_name="placed",
                source_concept_uri="urn:Customer",
                target_concept_uri="urn:Order",
                cardinality="ONE_TO_MANY",
                target_link="lnk_customer_order",
                grain_semantics="One row per customer order placement.",
                description="Customer places order.",
            )
        ],
        competency_questions=[
            CompetencyQuestionSpec(
                cq_id="CQ-LOCAL",
                question_text="What is attr_000 for each customer?",
                anchor_concept_uri="urn:Customer",
                required_attributes=[
                    CqRequiredAttributeRef(concept_uri="urn:Customer", attribute_name="attr_000")
                ],
            ),
            CompetencyQuestionSpec(
                cq_id="CQ-CF",
                question_text="What is attr_001 for carried-forward wave check?",
                anchor_concept_uri="urn:Customer",
                required_attributes=[
                    CqRequiredAttributeRef(concept_uri="urn:Customer", attribute_name="attr_001")
                ],
            ),
            CompetencyQuestionSpec(
                cq_id="CQ-CROSS-SLICE",
                question_text="What are attr_000 and attr_210 across split feeders?",
                anchor_concept_uri="urn:Customer",
                required_attributes=[
                    CqRequiredAttributeRef(concept_uri="urn:Customer", attribute_name="attr_000"),
                    CqRequiredAttributeRef(concept_uri="urn:Customer", attribute_name="attr_210"),
                ],
            ),
        ],
    )
    return ir, [prof], ont


class _SpyCompiler(SqlGlotVaultCompiler):
    def __init__(self) -> None:
        super().__init__("duckdb_local")
        self.table_counts: list[int] = []

    def compile(self, ir: CertifiedVaultIR, **kwargs: Any) -> CompiledSqlBundle:
        self.table_counts.append(len(ir.bronze_tables))
        return super().compile(ir, **kwargs)


class _SpyAstVerifier(SqlAstVerifier):
    def __init__(self) -> None:
        super().__init__()
        self.table_counts: list[int] = []

    def verify_sql(self, sql: str, target_or_dialect: str, **kwargs: Any) -> list[Any]:
        ir = kwargs.get("ir")
        if ir is not None:
            self.table_counts.append(len(ir.bronze_tables))
        return super().verify_sql(sql, target_or_dialect, **kwargs)


class _CountingProvingRowStore(LocalProvingRowStore):
    def __init__(self, root_dir: Path, *, salt_hex: str, expected_limit: int = 10) -> None:
        super().__init__(root_dir, salt_hex=salt_hex, expected_limit=expected_limit)
        self.batch_sizes: list[int] = []

    def load_tables_for_batch(
        self, table_ids: Sequence[str]
    ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool], str | None]:
        if table_ids:
            self.batch_sizes.append(len(table_ids))
        return super().load_tables_for_batch(table_ids)

    def load_sample_details_for_batch(
        self, table_ids: Sequence[str]
    ) -> tuple[
        dict[str, list[dict[str, Any]]],
        dict[str, bool],
        dict[str, dict[str, list[int]]],
        dict[str, list[str]],
    ]:
        if table_ids:
            self.batch_sizes.append(len(table_ids))
        return super().load_sample_details_for_batch(table_ids)


def test_open_duckdb_conn_enforces_1gb_memory_limit() -> None:
    """Default prover connections lock memory_limit to ~1GB (953.6 MiB in DuckDB)."""
    adapter = DuckDbProverAdapter(timeout_seconds=60.0)
    assert adapter.memory_limit == "1GB"
    with open_duckdb_conn() as conn:
        row = conn.execute(
            "SELECT value FROM duckdb_settings() WHERE name = 'memory_limit'"
        ).fetchone()
        assert row is not None
        m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?I?B)\s*", str(row[0]).upper())
        assert m is not None, f"Unexpected memory_limit format: {row[0]!r}"
        num, unit = float(m.group(1)), m.group(2)
        factors_mib = {
            "B": 1 / (1024 * 1024),
            "KB": 1000 / (1024 * 1024),
            "KIB": 1 / 1024,
            "MB": 1000 * 1000 / (1024 * 1024),
            "MIB": 1.0,
            "GB": 1000**3 / (1024 * 1024),
            "GIB": 1024.0,
        }
        assert unit in factors_mib, f"Unexpected unit: {unit!r}"
        mib = num * factors_mib[unit]
        assert 950.0 <= mib <= 1025.0, f"Expected ~1GB (~953.6-1024 MiB), got {row[0]!r} ({mib:.1f} MiB)"


def test_standard_over_200_estate_slices_before_compile_and_ast() -> None:
    """A 210-table standard estate is sliced <=200 BEFORE compile() and verify_sql()."""
    ir, profiles = _build_standard_estate(210)
    plan = plan_micro_batches(ir, max_tables=MICRO_BATCH_TABLE_LIMIT)
    assert plan.is_sliced is True
    assert plan.high_fan_in_hubs == ()
    assert len(plan.batches) == 2
    assert all(len(b.ir.bronze_tables) <= 200 for b in plan.batches)
    assert sum(len(b.ir.bronze_tables) for b in plan.batches) == 210
    # Full Z2 -> Z3 -> Z4 closure stays with hub_ent_000.
    b0 = next(b for b in plan.batches if "hub_ent_000" in b.anchor_hubs)
    assert [p.object_name for p in b0.ir.pit_bridges] == ["pit_ent_000"]
    assert [m.view_name for m in b0.ir.information_marts] == ["mart_ent_000_cur"]

    spy_comp = _SpyCompiler()
    spy_ast = _SpyAstVerifier()
    adapter = DuckDbProverAdapter(timeout_seconds=60.0)
    report = execute_micro_batched_proof(
        ir, profiles, compiler=spy_comp, ast_verifier=spy_ast,
        timed_conn=adapter._timed_conn, timeout_seconds=adapter.timeout_seconds,
        scrub_fn=scrub_prover_exception, cq_resolver=cq_resolve_graph, cq_executor=_cq_exec,
        real_row_proving=False,
    )
    assert max(spy_comp.table_counts) <= 200
    assert max(spy_ast.table_counts) <= 200
    assert report.ast_violations == []
    assert all(report.dyn_results.values()), report.dyn_results
    assert report.dyn_results["DV-DYN-009"] is True


@pytest.mark.parametrize("cross_source_sats", [False, True])
def test_high_fan_in_hub_splits_feeders_and_z3_z4_closures(cross_source_sats: bool) -> None:
    """High-fan-in Hub (>200 tables) splits into <=200 Hub+Sat feeders plus Z2->Z3->Z4 closure."""
    ir, profiles, ont = _build_high_fan_in_estate(215, cross_source_sats=cross_source_sats)
    plan = plan_micro_batches(
        ir, max_tables=MICRO_BATCH_TABLE_LIMIT, ontology=ont,
        carried_forward_cq_ids=("CQ-CF",), cq_resolver=cq_resolve_graph,
    )
    assert plan.is_sliced is True
    assert plan.high_fan_in_hubs == ("hub_customer",)
    feeders = [b for b in plan.batches if b.kind == "hub_sat_feeder"]
    z3s = [b for b in plan.batches if b.kind == "z3_z4_closure"]
    assert len(feeders) >= 2
    assert z3s
    for b in plan.batches:
        assert len(b.ir.bronze_tables) <= 200
    for f in feeders:
        assert f.anchor_hubs == ("hub_customer",)
        assert f.ir.pit_bridges == []
        assert f.ir.information_marts == []
        if cross_source_sats:
            assert "src:cust_000" in f.table_ids
    assert any("pit_customer" in [p.object_name for p in b.ir.pit_bridges] for b in z3s)
    assert plan.carried_forward_cq_ids == ("CQ-CF",)
    assert plan.deferred_cq_ids == ("CQ-CROSS-SLICE",)

    if not cross_source_sats:
        report = DuckDbProverAdapter(timeout_seconds=60.0).prove(
            ir, profiles, ontology=ont, carried_forward_cq_ids=("CQ-CF",),
            real_row_proving=False,
        )
        assert report.ast_violations == []
        assert all(report.dyn_results.values()), report.dyn_results
        assert report.cq_proof_statuses["CQ-LOCAL"] == "PASSED"
        assert report.cq_proof_results["CQ-LOCAL"] is True
        assert report.cq_proof_statuses["CQ-CF"] == "CARRIED_FORWARD_CLEAN"
        assert "CQ-CF" not in report.cq_proof_results
        assert report.cq_proof_statuses["CQ-CROSS-SLICE"] == "DEFERRED_TO_ESTATE_SQL_PACK"
        assert "CQ-CROSS-SLICE" not in report.cq_proof_results


def test_lazy_proving_row_store_and_fail_aggregation(tmp_path: Path) -> None:
    """Lazy ProvingRowStorePort loads <=200 tables/batch and merges FAIL conservatively."""
    ir, profiles = _build_standard_estate(205)
    salt = "00" * 32
    salt_dig = compute_salt_digest(salt)
    store = _CountingProvingRowStore(tmp_path / "proving_samples", salt_hex=salt)
    for idx, tp in enumerate(profiles[0].tables):
        rows = [{"id": f"K_{idx}", f"val_{idx:03d}": "ok"}]
        if idx == 204:
            # Duplicate BK variant in batch 2 must force DV-DYN-004 FAIL conservatively.
            rows = [
                {"id": f"K_{idx}", f"val_{idx:03d}": "v1"},
                {"id": f"K_{idx}", f"val_{idx:03d}": "v2"},
            ]
        store.write_table_rows(
            tp.table_id,
            CachedTableSample(
                table_id=tp.table_id,
                schema_fingerprint=compute_proving_table_fingerprint(tp),
                salt_digest=salt_dig,
                rows=rows,
                row_count_est=len(rows),
                is_complete_table=True,
                cached_sample_rows_limit=10,
            ),
        )

    report = DuckDbProverAdapter().prove(
        ir, profiles, proving_row_store=store, real_row_proving=True
    )
    assert store.batch_sizes
    assert max(store.batch_sizes) <= 200
    assert report.real_data_proof_results["DV-DYN-004"].status == "FAIL"
    assert report.dyn_results["DV-DYN-004"] is False


def test_delta_carry_forward_requires_local_prior_clean_and_unchanged_cq() -> None:
    """Auto carry-forward rejects >200-table, unverified, and predicate-changed CQs."""
    ir_w1, _profiles, ont_w1 = _build_high_fan_in_estate(215)
    ir_w2 = ir_w1.model_copy(update={"wave_number": 2})

    # Add a >200-table CQ referencing 205 distinct feeder attributes.
    mega_attrs = [
        CqRequiredAttributeRef(concept_uri="urn:Customer", attribute_name=f"attr_{i:03d}")
        for i in range(205)
    ]
    cust_extra = [_ca(f"attr_{i:03d}") for i in range(205)]
    cqs_base = [
        *ont_w1.competency_questions,
        CompetencyQuestionSpec(
            cq_id="CQ-MEGA",
            question_text="Summarize 205 feeder attributes across the full estate.",
            anchor_concept_uri="urn:Customer",
            required_attributes=mega_attrs,
        ),
    ]
    cust_c = ont_w1.concepts[0].model_copy(update={"attributes": cust_extra})
    ont_base = ont_w1.model_copy(
        update={
            "concepts": [cust_c, ont_w1.concepts[1]],
            "competency_questions": cqs_base,
        }
    )

    # 1. Without prior_cq_statuses / prior_ontology, nothing auto-carries forward.
    p_no_status = plan_micro_batches(
        ir_w2, max_tables=MICRO_BATCH_TABLE_LIMIT, ontology=ont_base,
        prior_ir=ir_w1, cq_resolver=cq_resolve_graph,
    )
    assert "CQ-CROSS-SLICE" in p_no_status.deferred_cq_ids
    assert "CQ-MEGA" in p_no_status.deferred_cq_ids
    assert p_no_status.carried_forward_cq_ids == ()

    # 2. With prior_cq_statuses marking both PASSED and unchanged ontology:
    #    CQ-MEGA (>200 tables) MUST remain DEFERRED_TO_ESTATE_SQL_PACK,
    #    while unchanged <=200-table CQ-CROSS-SLICE carries forward clean.
    p_clean = plan_micro_batches(
        ir_w2, max_tables=MICRO_BATCH_TABLE_LIMIT, ontology=ont_base,
        prior_ir=ir_w1, prior_ontology=ont_base,
        prior_cq_statuses={"CQ-CROSS-SLICE": "PASSED", "CQ-MEGA": "PASSED"},
        cq_resolver=cq_resolve_graph,
    )
    assert "CQ-MEGA" in p_clean.deferred_cq_ids
    assert "CQ-MEGA" not in p_clean.carried_forward_cq_ids
    assert "CQ-CROSS-SLICE" in p_clean.carried_forward_cq_ids

    # 3. Previously DEFERRED CQ stays deferred even with matching IR & ontology.
    p_prev_def = plan_micro_batches(
        ir_w2, max_tables=MICRO_BATCH_TABLE_LIMIT, ontology=ont_base,
        prior_ir=ir_w1, prior_ontology=ont_base,
        prior_cq_statuses={"CQ-CROSS-SLICE": "DEFERRED_TO_ESTATE_SQL_PACK"},
        cq_resolver=cq_resolve_graph,
    )
    assert "CQ-CROSS-SLICE" in p_prev_def.deferred_cq_ids
    assert "CQ-CROSS-SLICE" not in p_prev_def.carried_forward_cq_ids

    # 4. Changed filter_predicates on CQ-CROSS-SLICE rejects carry-forward.
    ont_changed = ont_base.model_copy(
        update={
            "competency_questions": [
                q.model_copy(
                    update={
                        "filter_predicates": PredicateLeaf(
                            column="attr_000", op="EQ", literal="VIP"
                        )
                    }
                )
                if q.cq_id == "CQ-CROSS-SLICE"
                else q
                for q in ont_base.competency_questions
            ]
        }
    )
    p_pred_chg = plan_micro_batches(
        ir_w2, max_tables=MICRO_BATCH_TABLE_LIMIT, ontology=ont_changed,
        prior_ir=ir_w1, prior_ontology=ont_base,
        prior_cq_statuses={"CQ-CROSS-SLICE": "PASSED"},
        cq_resolver=cq_resolve_graph,
    )
    assert "CQ-CROSS-SLICE" in p_pred_chg.deferred_cq_ids
    assert "CQ-CROSS-SLICE" not in p_pred_chg.carried_forward_cq_ids


@pytest.mark.parametrize("cross_source_sats", [False, True])
def test_high_fan_in_real_row_proving_no_false_ri_failures(
    tmp_path: Path, cross_source_sats: bool
) -> None:
    """Real-row proving on >200-table Hub+Link yields zero false DV-DYN-006/007 FAILs."""
    ir, profiles, _ont = _build_high_fan_in_estate(215, cross_source_sats=cross_source_sats)
    # Add a Link on src:orders referencing customer BK 'K_210' (in sibling slice 2 when split).
    lnk_cols = [
        _f(1, "hk_customer_order", "FIXED_BINARY_32", False),
        _f(2, "hk_customer", "FIXED_BINARY_32", False),
        _f(3, "hk_order", "FIXED_BINARY_32", False),
        _f(4, "load_dts", "TIMESTAMP_UTC_US", False),
        _f(5, "rec_src", "UTF8_STRING", False),
    ]
    lnk = CertifiedLinkSpec(
        link_name="lnk_customer_order",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_customer", role_name="customer",
                fk_col_name="hk_customer", source_col_names=["cust_id"],
            ),
            LinkParticipantSpec(
                hub_name="hub_order", role_name="order",
                fk_col_name="hk_order", source_col_names=["id"],
            ),
        ],
        source_bindings=[
            SourceBindingSpec(
                source_id="src", table_id="src:orders",
                col_mappings={"cust_id": "cust_id", "id": "id"},
            )
        ],
        columns=lnk_cols,
        hash_recipe=HashRecipeSpec(
            recipe_kind="LINK_HK",
            target_col="hk_customer_order",
            source_columns=["cust_id", "id"],
            sort_alphabetically=False,
            participant_specs=[
                LinkParticipantHashSpec(
                    role_name="customer", hub_name="hub_customer",
                    key_tier="TIER_2_ENTERPRISE_SOR", bkcc_literal="CORP",
                    source_columns=["cust_id"],
                ),
                LinkParticipantHashSpec(
                    role_name="order", hub_name="hub_order",
                    key_tier="TIER_2_ENTERPRISE_SOR", bkcc_literal="CORP",
                    source_columns=["id"],
                ),
            ],
        ),
        physical_hints=PhysicalLayoutHints(),
    )
    ord_b = next(b for b in ir.bronze_tables if b.source_table_id == "src:orders")
    ord_b2 = ord_b.model_copy(
        update={"columns": [*ord_b.columns, _f(3, "cust_id", "UTF8_STRING", False)]}
    )
    ord_s = next(s for s in ir.staging_views if s.source_table_id == "src:orders")
    ord_s2 = ord_s.model_copy(
        update={
            "col_lineage_mappings": {**ord_s.col_lineage_mappings, "cust_id": "cust_id"},
            "hash_recipes": [
                *ord_s.hash_recipes,
                HashRecipeSpec(
                    recipe_kind="HUB_HK", target_col="hk_customer",
                    bkcc_literal="CORP", source_columns=["cust_id"],
                    sort_alphabetically=False,
                ),
                lnk.hash_recipe,
            ],
            "projected_fields": [
                *ord_s.projected_fields,
                _f(5, "hk_customer", "FIXED_BINARY_32", False),
                _f(6, "hk_customer_order", "FIXED_BINARY_32", False),
                _f(7, "cust_id", "UTF8_STRING", False),
            ],
        }
    )
    ord_tp = next(tp for tp in profiles[0].tables if tp.table_id == "src:orders")
    ord_tp2 = ord_tp.model_copy(
        update={
            "columns": [
                *ord_tp.columns,
                ColumnProfile(
                    col_name="cust_id", sql_type="VARCHAR", nullable=False,
                    is_pk=False, null_ratio=0.0, distinct_count_est=1,
                ),
            ]
        }
    )
    ir = ir.model_copy(
        update={
            "bronze_tables": [
                ord_b2 if b.source_table_id == "src:orders" else b for b in ir.bronze_tables
            ],
            "staging_views": [
                ord_s2 if s.source_table_id == "src:orders" else s for s in ir.staging_views
            ],
            "links": [lnk],
        }
    )
    profiles = [
        profiles[0].model_copy(
            update={
                "tables": [
                    ord_tp2 if t.table_id == "src:orders" else t for t in profiles[0].tables
                ]
            }
        )
    ]

    plan = plan_micro_batches(ir, max_tables=MICRO_BATCH_TABLE_LIMIT)
    if not cross_source_sats:
        assert any("hub_customer" in b.truncated_entities for b in plan.batches)

    salt = "22" * 32
    salt_dig = compute_salt_digest(salt)
    store_limit = 300 if cross_source_sats else 10
    store = _CountingProvingRowStore(
        tmp_path / f"ps_{int(cross_source_sats)}", salt_hex=salt, expected_limit=store_limit
    )
    for tp in profiles[0].tables:
        if tp.table_id == "src:orders":
            rows: list[dict[str, Any]] = [{"id": "O_1", "order_code": "ORD1", "cust_id": "K_210"}]
        elif cross_source_sats and tp.table_id == "src:cust_000":
            rows = [{"id": f"K_{i}", "attr_000": f"v_{i}"} for i in range(215)]
        else:
            idx = int(tp.table_id.removeprefix("src:cust_"))
            rows = [{"id": f"K_{idx}", f"attr_{idx:03d}": f"v_{idx}"}]
        store.write_table_rows(
            tp.table_id,
            CachedTableSample(
                table_id=tp.table_id,
                schema_fingerprint=compute_proving_table_fingerprint(tp),
                salt_digest=salt_dig,
                rows=rows,
                row_count_est=len(rows),
                is_complete_table=True,
                cached_sample_rows_limit=store_limit,
            ),
        )

    report = DuckDbProverAdapter(timeout_seconds=60.0).prove(
        ir, profiles, proving_row_store=store, real_row_proving=True
    )
    assert report.ast_violations == []
    assert report.dyn_results["DV-DYN-006"] is True, report.counterexamples
    assert report.dyn_results["DV-DYN-007"] is True, report.counterexamples
    assert report.real_data_proof_results["DV-DYN-006"].status != "FAIL"
    assert report.real_data_proof_results["DV-DYN-007"].status != "FAIL"
    if not cross_source_sats:
        assert report.real_data_proof_results["DV-DYN-007"].status == "SKIPPED_PARTIAL_SAMPLE"
    else:
        assert report.real_data_proof_results["DV-DYN-006"].status == "PASS_FULL"
        assert report.real_data_proof_results["DV-DYN-007"].status == "PASS_FULL"


def test_oversized_pit_prunes_and_oversized_mart_records_deferred_advisory() -> None:
    """Oversized >200-table PITs prune cleanly; oversized Marts record ADVISORY, never drop."""
    ir, profiles, _ont = _build_high_fan_in_estate(210)
    all_cust_sats = [s.sat_name for s in ir.satellites if s.parent_name == "hub_customer"]
    assert len(all_cust_sats) == 210
    pit_mega = PitBridgeSpec(
        object_name="pit_mega", object_kind="PIT", root_hub="hub_customer",
        target_satellites_or_links=all_cust_sats,
        grain_cols=["hk_customer", "snapshot_dts"],
    )
    mart_mega = MartViewSpec(
        view_name="mart_mega", view_kind="CURRENT", root_entity="hub_customer",
        joined_entities=all_cust_sats,
        columns=[_f(1, "hk_customer", "FIXED_BINARY_32", False)],
        select_exprs={"hk_customer": "hub_customer.hk_customer"},
    )
    ir = ir.model_copy(update={"pit_bridges": [pit_mega], "information_marts": [mart_mega]})

    plan = plan_micro_batches(ir, max_tables=MICRO_BATCH_TABLE_LIMIT)
    assert "pit_mega" in plan.deferred_z3_objects
    assert "mart_mega" in plan.deferred_z3_objects
    pit_batches = [
        b for b in plan.batches
        if b.kind == "z3_z4_closure" and any(p.object_name == "pit_mega" for p in b.ir.pit_bridges)
    ]
    assert len(pit_batches) == 1
    assert len(pit_batches[0].ir.bronze_tables) <= MICRO_BATCH_TABLE_LIMIT
    assert "hub_customer" in pit_batches[0].truncated_entities

    report = DuckDbProverAdapter(timeout_seconds=60.0).prove(ir, profiles, real_row_proving=False)
    adv_ents = {d.entity_name for d in report.ast_violations if d.severity == "ADVISORY"}
    assert {"pit_mega", "mart_mega"} <= adv_ents
    assert [d for d in report.ast_violations if d.severity != "ADVISORY"] == []
    assert all(report.dyn_results.values()), report.dyn_results


def test_z3_closure_includes_recursive_hal_link() -> None:
    """z3_closure() traverses pb.recursive_hal_link even when omitted from hops/targets."""
    b, s, _ = _make_bronze_and_stg("src:hier", "hier", "hub_customer", "rel_kind")
    b_c, s_c, _ = _make_bronze_and_stg("src:cust", "cust", "hub_customer", "name")
    hub = _make_hub_spec("hub_customer", "urn:Customer", ["src:cust"])
    hal = CertifiedLinkSpec(
        link_name="lnk_cust_hier",
        link_kind="HIERARCHICAL",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_customer", role_name="parent",
                fk_col_name="hk_parent", source_col_names=["parent_id"],
            ),
            LinkParticipantSpec(
                hub_name="hub_customer", role_name="child",
                fk_col_name="hk_child", source_col_names=["child_id"],
            ),
        ],
        source_bindings=[SourceBindingSpec(source_id="src", table_id="src:hier", col_mappings={})],
        columns=[
            _f(1, "hk_cust_hier", "FIXED_BINARY_32", False),
            _f(2, "hk_parent", "FIXED_BINARY_32", False),
            _f(3, "hk_child", "FIXED_BINARY_32", False),
            _f(4, "load_dts", "TIMESTAMP_UTC_US", False),
            _f(5, "rec_src", "UTF8_STRING", False),
        ],
        physical_hints=PhysicalLayoutHints(),
    )
    brg = PitBridgeSpec(
        object_name="brg_cust_hier", object_kind="BRIDGE", root_hub="hub_customer",
        recursive_hal_link="lnk_cust_hier", max_recursion_depth=5,
        target_satellites_or_links=[], hops=[],
        grain_cols=["hk_customer"],
    )
    ir = CertifiedVaultIR(
        project_id="proj-hal", ontology_version="1.0", wave_number=1,
        bronze_tables=[b_c, b], staging_views=[s_c, s], hubs=[hub], links=[hal], pit_bridges=[brg],
    )
    ix = build_index(ir, {"src:cust", "src:hier"}, MICRO_BATCH_TABLE_LIMIT)
    sub = z3_closure("brg_cust_hier", ix, MICRO_BATCH_TABLE_LIMIT)
    assert "lnk_cust_hier" in sub.links
    assert "hub_customer" in sub.hubs
    assert "src:hier" in sub.tables


def test_real_row_proving_false_skips_store_and_guards_max_tables(tmp_path: Path) -> None:
    """real_row_proving=False never reads proving_row_store; max_tables < 2 raises ValueError."""
    ir, profiles = _build_standard_estate(2)
    with pytest.raises(ValueError, match=">= 2"):
        plan_micro_batches(ir, max_tables=1)

    store = _CountingProvingRowStore(tmp_path / "ps_unused", salt_hex="33" * 32)
    report = DuckDbProverAdapter().prove(
        ir, profiles, proving_row_store=store, real_row_proving=False
    )
    assert store.batch_sizes == []
    assert report.real_data_proof_results["DV-DYN-ALL"].status == "DISABLED_BY_USER"


def test_cap_counterexamples_preserves_batch2_fail_past_25_rows() -> None:
    """Batch-2+ FAIL counterexamples on distinct (rule_id, entity) survive the 25-row cap."""
    batch1 = [
        {"rule_id": "DV-DYN-004", "entity_name": f"sat_{i:03d}", "cnt": 2} for i in range(30)
    ]
    batch2_fail = [{"rule_id": "DV-DYN-006", "entity_name": "sat_204", "cnt": 1}]
    capped = _cap_counterexamples(batch2_fail, batch1, limit=25)
    assert len(capped) == 25
    assert capped[0]["rule_id"] == "DV-DYN-006"
    assert capped[0]["entity_name"] == "sat_204"


def test_v2_5_gates_keeps_verifier_context_pure_and_supports_legacy_prover(tmp_path: Path) -> None:
    """VerifierContext has no ProvingRowStorePort field; legacy provers stay compatible."""
    assert "proving_row_store" not in VerifierContext.model_fields

    ir, profiles = _build_standard_estate(1)
    salt = "11" * 32
    store = _CountingProvingRowStore(tmp_path / "ps", salt_hex=salt)
    tp = profiles[0].tables[0]
    store.write_table_rows(
        tp.table_id,
        CachedTableSample(
            table_id=tp.table_id,
            schema_fingerprint=compute_proving_table_fingerprint(tp),
            salt_digest=compute_salt_digest(salt),
            rows=[{"id": "K_0", "val_000": "hello"}],
            row_count_est=1,
            is_complete_table=True,
            cached_sample_rows_limit=10,
        ),
    )

    class _LegacyProver:
        def prove(
            self,
            certified_ir: CertifiedVaultIR,
            profs: Sequence[SourceProfile],
            *,
            policy: CegarPolicy = "balanced",
            source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
            table_sample_flags: Mapping[str, bool] | None = None,
            real_row_proving: bool = True,
        ) -> IRProverReport:
            _ = (certified_ir, profs, policy, source_rows_by_table, table_sample_flags, real_row_proving)
            return IRProverReport(
                dyn_results={"DV-DYN-001": True},
                ast_violations=[],
                empirical_smells=[],
                counterexamples=[],
                real_data_proof_results={
                    "DV-DYN-001": RealDataRuleResult(status="PASS_FULL", detail="ok")
                },
            )

    legacy_rep = run_v1_to_v6_gates(
        ir, VerifierContext(profiles=profiles), prover=_LegacyProver(), proving_row_store=store
    )
    assert legacy_rep.prover_report is not None
    assert legacy_rep.prover_report.dyn_results == {"DV-DYN-001": True}
    assert store.batch_sizes == []

    real_rep = run_v1_to_v6_gates(
        ir, VerifierContext(profiles=profiles), prover=DuckDbProverAdapter(), proving_row_store=store
    )
    assert real_rep.prover_report is not None
    assert store.batch_sizes
    assert real_rep.prover_report.real_data_proof_results["DV-DYN-004"].status == "PASS_FULL"


def test_compute_wave_input_provenance_skips_historical_payload_hydration(tmp_path: Path) -> None:
    """compute_wave_input_provenance() matches full digest without loading historical VAULT_IR."""
    store = SqliteProjectStore(tmp_path / "proj")
    rt = SqliteRuntimeStore(tmp_path / "rt")
    svc = ProjectService(store, rt)
    pid = "proj-prov"
    svc.init_project(pid, "finance", ProjectSettingsSnapshot())
    view = svc.get_project_view(pid)
    wave_id = view.open_wave_id
    assert wave_id is not None
    p1, p2, p3 = {"big": "hist"}, {"status": "ACTIVE"}, {"big": "cur"}
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-w1", kind=ArtifactKind.VAULT_IR, key="default",
                    wave_id=wave_id, content_sha256=sha256_jcs(p1), payload=p1,
                    metadata=RevisionMetadata(actor="human", reason="w1"),
                    deactivate_prior_active=True,
                ),
                ArtifactWriteOp(
                    revision_id="md-1", kind=ArtifactKind.MODELING_DECISION, key="dec-1",
                    wave_id=wave_id, content_sha256=sha256_jcs(p2), payload=p2,
                    metadata=RevisionMetadata(actor="human", reason="dec"),
                    deactivate_prior_active=True,
                ),
            ],
        )
    )
    view = svc.get_project_view(pid)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-w2", kind=ArtifactKind.VAULT_IR, key="default",
                    wave_id=wave_id, content_sha256=sha256_jcs(p3), payload=p3,
                    metadata=RevisionMetadata(actor="human", reason="w2"),
                    deactivate_prior_active=True,
                ),
            ],
        )
    )
    view = svc.get_project_view(pid)
    full_arts = svc.list_artifacts(pid, is_active_only=False, include_payload=True).items
    expected = build_input_provenance(
        view,
        active_artifacts=[a for a in full_arts if a.is_active],
        wave_artifacts=[a for a in full_arts if a.wave_id == wave_id],
        ocr_receipts=[],
        target_wave_id=wave_id,
    )

    class _SpyProjectService(ProjectService):
        def __init__(self, inner_store: SqliteProjectStore, inner_rt: SqliteRuntimeStore) -> None:
            super().__init__(inner_store, inner_rt)
            self.hydrated_revs: list[str] = []

        def get_artifact(self, project_id: str, **kwargs: Any) -> Any:
            if kwargs.get("include_payload") and kwargs.get("revision_id"):
                self.hydrated_revs.append(str(kwargs["revision_id"]))
            return super().get_artifact(project_id, **kwargs)

    spy = _SpyProjectService(store, rt)
    actual = compute_wave_input_provenance(spy, view, wave_id)
    assert actual == expected
    assert "ir-w1" not in spy.hydrated_revs
    assert "ir-w2" not in spy.hydrated_revs
    assert "md-1" in spy.hydrated_revs


def test_compute_wave_input_provenance_glossary_inactive_and_ocr_document_map(
    tmp_path: Path,
) -> None:
    """Inactive PROJECT_GLOSSARY stays unhydrated; OCR_RECEIPT triggers DOCUMENT_MAP hydration."""
    store = SqliteProjectStore(tmp_path / "proj_ocr")
    rt = SqliteRuntimeStore(tmp_path / "rt_ocr")
    svc = ProjectService(store, rt)
    pid = "proj-prov-ocr"
    svc.init_project(pid, "finance", ProjectSettingsSnapshot())
    view = svc.get_project_view(pid)
    wave_id = view.open_wave_id
    assert wave_id is not None

    g_old, g_new = {"terms": ["old"]}, {"terms": ["new"]}
    doc_map = {"doc_id": "doc-1", "content_sha256": sha256_jcs({"doc": 1})}
    ocr = {"receipt_id": "ocr-1", "doc_id": "doc-1", "engine": "local"}
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="gl-old", kind=ArtifactKind.PROJECT_GLOSSARY, key="default",
                    wave_id=wave_id, content_sha256=sha256_jcs(g_old), payload=g_old,
                    metadata=RevisionMetadata(actor="human", reason="old"),
                    deactivate_prior_active=True,
                ),
                ArtifactWriteOp(
                    revision_id="dm-1", kind=ArtifactKind.DOCUMENT_MAP, key="doc-1",
                    wave_id=wave_id, content_sha256=sha256_jcs(doc_map), payload=doc_map,
                    metadata=RevisionMetadata(actor="human", reason="dm"),
                    deactivate_prior_active=True,
                ),
                ArtifactWriteOp(
                    revision_id="ocr-1", kind=ArtifactKind.OCR_RECEIPT, key="ocr-1",
                    wave_id=wave_id, content_sha256=sha256_jcs(ocr), payload=ocr,
                    metadata=RevisionMetadata(actor="human", reason="ocr"),
                    deactivate_prior_active=False,
                ),
            ],
        )
    )
    view = svc.get_project_view(pid)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="gl-new", kind=ArtifactKind.PROJECT_GLOSSARY, key="default",
                    wave_id=wave_id, content_sha256=sha256_jcs(g_new), payload=g_new,
                    metadata=RevisionMetadata(actor="human", reason="new"),
                    deactivate_prior_active=True,
                ),
            ],
        )
    )
    view = svc.get_project_view(pid)
    full_arts = svc.list_artifacts(pid, is_active_only=False, include_payload=True).items
    expected = build_input_provenance(
        view,
        active_artifacts=[a for a in full_arts if a.is_active],
        wave_artifacts=[a for a in full_arts if a.wave_id == wave_id],
        ocr_receipts=[a for a in full_arts if a.kind == ArtifactKind.OCR_RECEIPT],
        target_wave_id=wave_id,
    )

    class _SpyProjectService(ProjectService):
        def __init__(self, inner_store: SqliteProjectStore, inner_rt: SqliteRuntimeStore) -> None:
            super().__init__(inner_store, inner_rt)
            self.hydrated_revs: list[str] = []

        def get_artifact(self, project_id: str, **kwargs: Any) -> Any:
            if kwargs.get("include_payload") and kwargs.get("revision_id"):
                self.hydrated_revs.append(str(kwargs["revision_id"]))
            return super().get_artifact(project_id, **kwargs)

    spy = _SpyProjectService(store, rt)
    actual = compute_wave_input_provenance(spy, view, wave_id)
    assert actual == expected
    assert "gl-old" not in spy.hydrated_revs
    assert "gl-new" in spy.hydrated_revs
    assert "dm-1" in spy.hydrated_revs
    assert "ocr-1" in spy.hydrated_revs
