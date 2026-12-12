"""Consolidated grounding kernel, calibration, PII, shape validator, and SPI tests."""

from __future__ import annotations

import json
import random
import sys
from collections import Counter
from pathlib import Path
import pytest
from pydantic import ValidationError
from opendv.grounding.kernel.calibration import (
    CandidateChannelInputs,
    ColumnCalibrationContext,
    compute_active_channels,
    compute_observed_channels,
    compute_phi_agent,
    compute_phi_anchor,
    compute_phi_lex,
    compute_sigma_disagree,
    compute_sigma_eff,
    determine_suggested_predicate,
    normalize_column_tokens,
    normalize_property_label,
    select_and_calibrate,
    softmax_with_null,
)
from opendv.grounding.providers.fibo import FiboKnowledgeSource
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.grounding.structured.validators import is_valid_cusip
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    SemanticContext,
    TableEvidence,
)
from opendv.models.grounding_spi import CalibrationParams, TableRerankAssignment
from scripts.calibrate_fibo_grounding import (
    SPLIT_SEED,
    _eval_view,
    _extract_view,
    load_benchmark,
    split_dev_heldout_and_folds,
)
from scripts.calibrate_fibo_grounding import (
    main as calibrate_main,
)
import sqlite3
from unittest.mock import MagicMock
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import Workbook
from opendv.grounding.kernel.pii_core import MASKED_PII_TOKEN
from opendv.grounding.structured import (
    PATTERN_VALIDATORS,
    STRUCTURAL_PATTERN_KEYS,
    compute_column_shape_stats,
    compute_structural_patterns,
    is_valid_aba_routing,
    is_valid_figi,
    is_valid_iban,
    is_valid_isin,
    is_valid_iso_3166_country,
    is_valid_iso_4217_ccy,
    is_valid_iso_date,
    is_valid_iso_timestamp,
    is_valid_lei,
    is_valid_sedol,
    is_valid_swift_bic,
    is_valid_uuid_v4,
)
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.sources.adapters import extract_structured_source
from opendv.sources.grounding_adapter import (
    column_profile_to_evidence,
    source_profile_to_grounding_request,
    source_profiles_to_grounding_request,
    table_profile_to_evidence,
)
from opendv.sources.profiler import SHAPE_SAMPLE_LIMIT, preview_table, profile_source
from opendv.grounding.kernel._project_source import ProjectGraphASource
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.models.grounding import (
    CandidateMapping,
    ColumnGroundingResult,
    ConfidenceInterval,
    InferredValueProfile,
)
from opendv.models.grounding_packets import BootstrapDraftOutput, BootstrapTermItem
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
)
from opendv.models.sources import ColumnShapeStats, SourceProfile
from opendv.service.workflows._glossary_bootstrap import _validate_shard_terms
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._grounding_reranker_helpers import (
    build_projected_attribute,
    is_pii_column_result,
)
from opendv.grounding.kernel import pii_core
from opendv.grounding.kernel.pii_core import (
    detect_pii_in_value,
    ensure_no_redacted_placeholder,
    has_redacted_placeholder,
    strip_pii_spans,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_spi import (
    RerankCandidateSummary,
    RerankColumnPacket,
)
from opendv.sources import pii as sources_pii
from decimal import Decimal
from opendv.grounding.kernel.calibration import (
    check_fast_path_eligible,
)
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.glossary import (
    MAX_GLOSSARY_BYTES,
    load_glossary,
    validate_glossary_references,
)
from opendv.grounding.providers.glossary import loader as glossary_loader
from opendv.grounding.structured._desc_cleaner import (
    clean_request_descriptions,
    compute_boilerplate_stoplist_from_bundles,
)
from opendv.grounding.structured._desc_recall import (
    build_description_query,
    scale_description_score,
    should_run_description_recall,
)
from opendv.models import grounding_ext as models_ext
from opendv.models.grounding import (
    TableAnchorCandidate,
)
from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.grounding_spi import (
    KnowledgeItem,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.modeling_preferences import PkContainmentOverlap
import hashlib
import inspect
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
import opendv.models as models_pkg
from opendv.grounding import KnowledgeSource
from opendv.grounding.kernel.lexical import load_lexical_matcher_config
from opendv.grounding.providers.fibo import (
    FINANCIAL_ACRONYMS,
    FiboPackQueryAdapter,
    FiboReferenceOntologyLoader,
    SubclassClosureResolver,
    get_bundled_fibo_pack_sha256,
    minimal_taxonomic_leaves,
)
from opendv.models.errors import ReferenceOntologyCorruptError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import (
    ColumnPair,
    FiboDriftItem,
    FiboProjectDriftReport,
    FiboSyncReq,
    FiboSyncResp,
    GroundingResponse,
    OntologyGroundReq,
    TableGroundingResult,
)
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    KnowledgeSourceMetadata,
    TableRerankResult,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    ExternalMapping,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import (
    AGENT_ADDITIVE_OPS,
    HUMAN_ONLY_OPS,
    SERVER_ONLY_OPS,
)
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.vault_ir import DecimalType, map_sql_to_portable_type
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.verifier import map_sql_to_portable_type as verifier_map_sql
from opendv.verifier._l1_drift_and_bucket_a import map_sql_to_portable_type as l1_map_sql

# ---------------------------------------------------------------------------
# Migrated from test_calibration_and_selection.py
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

BENCHMARK_PATH = REPO_ROOT / "tests" / "grounding" / "benchmarks" / "fibo_stratified_benchmark_v1.json"

CALIBRATION_PATH = (
    REPO_ROOT / "src" / "opendv" / "grounding" / "providers" / "fibo" / "fibo_calibration.json"
)

EXPECTED_STRATA = frozenset(
    {
        "GLEIF",
        "SEC EDGAR 13F/XBRL",
        "OpenFIGI",
        "FRED/ECB",
        "FDIC",
        "ISDA/OTC",
        "NO_MATCH",
    }
)

EXPECTED_ACTIVE_MODULES = frozenset({"BE", "CAE", "CMNS", "DER", "FBC", "FND", "IND", "LOAN", "SEC"})

EXPECTED_NO_MATCH_CATEGORIES = frozenset(
    {
        "technical_surrogate",
        "system_audit_metadata",
        "insufficient_evidence",
        "out_of_vocabulary_domain",
        "below_threshold",
    }
)

@pytest.fixture(scope="module")
def fibo_source() -> FiboKnowledgeSource:
    return FiboKnowledgeSource()

def _det_policy(*, enable_table_context: bool = True) -> GroundingPolicy:
    return GroundingPolicy(
        mode="deterministic_only",
        skip_reason="m3 calibration and selection test",
        enable_table_context=enable_table_context,
    )

def test_benchmark_integrity_strata_modules_and_5fold_group_split(
    fibo_source: FiboKnowledgeSource,
) -> None:
    """Benchmark has 180-200 cols, 7 strata, 9 active modules, valid URIs, & zero group leakage."""
    records = load_benchmark(BENCHMARK_PATH)
    assert 180 <= len(records) <= 200

    strata_counts: Counter[str] = Counter()
    module_counts: Counter[str] = Counter()
    entry_kind_counts: Counter[str] = Counter()
    no_match_counts: Counter[str] = Counter()
    sample_ids: set[str] = set()

    for rec in records:
        assert set(rec.keys()) == {
            "sample_id",
            "table_group",
            "stratum",
            "table",
            "gold_uri",
            "gold_no_match_category",
        }
        sid = rec["sample_id"]
        assert sid not in sample_ids
        sample_ids.add(sid)

        tbl = TableEvidence.model_validate(rec["table"])
        assert len(tbl.columns) >= 2
        strata_counts[rec["stratum"]] += 1

        g_uri = rec["gold_uri"]
        if g_uri is not None:
            item = fibo_source.get_item(g_uri)
            assert item is not None, f"Missing or deprecated gold_uri: {g_uri}"
            module_counts[str(item.metadata.get("module", ""))] += 1
            entry_kind_counts[item.entry_kind] += 1
            assert rec["gold_no_match_category"] is None
        else:
            assert rec["gold_no_match_category"] in EXPECTED_NO_MATCH_CATEGORIES
            no_match_counts[str(rec["gold_no_match_category"])] += 1

    assert set(strata_counts.keys()) == EXPECTED_STRATA
    assert all(25 <= cnt <= 32 for cnt in strata_counts.values())
    assert set(module_counts.keys()) == EXPECTED_ACTIVE_MODULES
    assert {"class", "datatype_property", "object_property"} <= set(entry_kind_counts.keys())
    assert set(no_match_counts.keys()) == EXPECTED_NO_MATCH_CATEGORIES

    # Deterministic table_group split & 5-fold GroupKFold with zero leakage
    dev_recs, heldout_recs, group_to_fold = split_dev_heldout_and_folds(
        records, seed=SPLIT_SEED, n_folds=5
    )
    assert 120 <= len(dev_recs) <= 140
    assert len(heldout_recs) == 60
    dev_groups = {r["table_group"] for r in dev_recs}
    held_groups = {r["table_group"] for r in heldout_recs}
    assert dev_groups.isdisjoint(held_groups)
    assert set(group_to_fold.keys()) == dev_groups
    assert set(group_to_fold.values()) == {0, 1, 2, 3, 4}

    held_strata = Counter(r["stratum"] for r in heldout_recs)
    assert set(held_strata.keys()) == EXPECTED_STRATA
    assert all(7 <= cnt <= 10 for cnt in held_strata.values())

def test_calibration_artifact_loading_validation_and_verify_heldout(tmp_path: Path) -> None:
    """Validate fibo_calibration.json, missing-path None fallback, StrictModel, & --verify-heldout."""
    assert CALIBRATION_PATH.is_file()
    raw = json.loads(CALIBRATION_PATH.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["split_seed"] == SPLIT_SEED
    assert 0.5 <= raw["T"] <= 2.5
    assert -2.0 <= raw["s_null_base"] <= 2.0
    assert 0.0 <= raw["gamma_null"] <= 0.5
    assert 0.5 <= raw["c_cal"] <= 3.0
    assert set(raw["channel_weights"].keys()) == {"lex", "surface", "shape_range", "anchor", "agent"}

    metrics = raw["heldout_metrics"]
    assert metrics["top1_acc"] >= 0.80
    assert metrics["overall_acc"] >= 0.80
    assert metrics["top3_recall"] >= 0.92
    assert metrics["no_match_f1"] >= 0.80
    assert metrics["path_b1_f1"] >= 0.80
    assert metrics["abstain_ECE"] <= 0.08
    assert 0.82 <= metrics["ci90_coverage"] <= 0.96
    assert metrics["cusip_fast_path_ok"] is True
    assert metrics["starter_packs_ok"] is True

    default_src = FiboKnowledgeSource()
    cal = default_src.calibration_params
    assert isinstance(cal, CalibrationParams)
    assert cal.calibration_mode == "empirical_calibrated"
    assert pytest.approx(raw["T"]) == cal.T
    assert pytest.approx(raw["s_null_base"]) == cal.s_null_base
    assert pytest.approx(raw["gamma_null"]) == cal.gamma_null
    assert pytest.approx(raw["c_cal"]) == cal.c_cal

    assert FiboKnowledgeSource(calibration_path=tmp_path / "missing.json").calibration_params is None

    bad_cal = tmp_path / "bad_cal.json"
    bad_cal.write_text(json.dumps({"T": "not_a_float"}), encoding="utf-8")
    with pytest.raises(ValidationError):
        _ = FiboKnowledgeSource(calibration_path=bad_cal).calibration_params

    out_tmp = tmp_path / "fibo_calibration_test.json"
    exit_code = calibrate_main(
        ["--benchmark", str(BENCHMARK_PATH), "--out", str(out_tmp), "--verify-heldout"]
    )
    assert exit_code == 0
    assert out_tmp.is_file()
    regen = json.loads(out_tmp.read_text(encoding="utf-8"))
    assert regen["T"] == raw["T"]
    assert regen["c_cal"] == raw["c_cal"]

def test_modality_dropout_robustness_shape_and_anchors(fibo_source: FiboKnowledgeSource) -> None:
    """Engine remains accurate under deterministic 25% shape-drop and 25% anchor-drop views."""
    records = load_benchmark(BENCHMARK_PATH)
    dev_recs, _, _ = split_dev_heldout_and_folds(records, seed=SPLIT_SEED, n_folds=5)
    pos_dev = [r for r in dev_recs if r["gold_uri"] is not None]
    rng = random.Random(SPLIT_SEED + 99)
    sample_recs = rng.sample(pos_dev, 24)
    shape_drops = set(range(0, 6))
    anchor_drops = set(range(6, 12))

    engine = ColumnGroundingEngine(fibo_source)
    top3_hits = 0
    for idx, rec in enumerate(sample_recs):
        tbl = TableEvidence.model_validate(rec["table"])
        if idx in shape_drops:
            tbl = tbl.model_copy(
                update={"columns": [c.model_copy(update={"precomputed_shape": None}) for c in tbl.columns]}
            )
        pol = _det_policy(enable_table_context=(idx not in anchor_drops))
        draft = engine.ground_symbolic(GroundingRequest(tables=[tbl], policy=pol))
        cd = next(iter(draft.table_drafts.values())).column_drafts[0]
        top3 = [c.entry_id for c in cd.symbolic_outcome.scored_candidates[:3]]
        if rec["gold_uri"] in top3:
            top3_hits += 1
    assert top3_hits / len(sample_recs) >= 0.90

def test_calibration_channels_fast_path_pruning_and_predicates(
    fibo_source: FiboKnowledgeSource,
) -> None:
    """Verify normalized channels, M_obs/M_active, fast-path, k_90 + 0.03 pruning, & predicates."""
    params = fibo_source.calibration_params or CalibrationParams.analytic_defaults()
    assert compute_phi_lex(1.0) == 1.0
    assert compute_phi_lex(0.0) == -1.0
    assert compute_phi_anchor(0.8, 0.3) == 1.0
    assert compute_phi_anchor(-0.7, -0.4) == -1.0

    # Monotonic phi_agent across [0, 1] including < 1/3
    for conf in (0.1, 0.25, 0.9):
        asgn = TableRerankAssignment(column_name="x", selected_index=0, abstain=False, confidence=conf)
        p_sel, pen_sel = compute_phi_agent(0, asgn, w_agent=2.0)
        p_other, pen_other = compute_phi_agent(1, asgn, w_agent=2.0)
        assert p_sel == pytest.approx(conf)
        assert p_other == pytest.approx(-conf)
        assert p_sel >= p_other
        assert pen_sel == 0.0 and pen_other == 0.0

    # M_obs / M_active including symbolic_only mode (rerank_results=None)
    cand = CandidateChannelInputs(
        entry_id="lei",
        label="legal entity identifier",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        has_surface_rule=True,
    )
    ctx_sym = ColumnCalibrationContext(
        column_name="custodian_lei", n_eff=100, has_column_surface_pattern=True, anchor_enabled=True
    )
    assert "agent" not in compute_observed_channels(ctx_sym, [cand])
    assert "agent" not in compute_active_channels(ctx_sym, cand)

    # Neutral phi_anchor == 0.0 excluded from list-based sigma_disagree
    sigma_d = compute_sigma_disagree(
        {"lex": 0.9, "surface": 0.9, "shape_range": 0.3, "anchor": 0.0},
        frozenset({"lex", "surface", "shape_range", "anchor"}),
        frozenset({"lex", "surface", "shape_range", "anchor"}),
    )
    assert sigma_d == pytest.approx(0.2828427, rel=1e-4)
    assert compute_sigma_eff(params, 200, 1.0, 0.0) == pytest.approx(
        compute_sigma_eff(params, 5000, 1.0, 0.0)
    )

    # Fast-path verified for both cusip (engine) and custodian_lei (gate with sigma_eff <= 0.65)
    eng = ColumnGroundingEngine(fibo_source)
    cusip_tbl = TableEvidence(
        table_name="securities",
        columns=[
            ColumnEvidence(
                column_name="cusip", data_type="VARCHAR", is_pk=True, sample_values=["037833100"] * 100
            )
        ],
    )
    cusip_req = GroundingRequest(tables=[cusip_tbl], policy=GroundingPolicy(mode="agentic"))
    cusip_draft = eng.ground_symbolic(cusip_req)
    assert "cusip" in cusip_draft.fast_path_mask["securities"]
    cusip_sym_only = eng.finalize(cusip_req, cusip_draft, rerank_results=None)
    assert cusip_sym_only.tables[0].columns[0].execution_mode_used == "symbolic_fast_path"

    lei_cand = CandidateChannelInputs(
        entry_id="https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntities/LEIEntities/LegalEntityIdentifier",
        label="legal entity identifier",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=0.95,
        surface_score=1.0,
        has_surface_rule=True,
        shape_range_score=1.0,
        base_anchor_score=1.0,
        corroborated=True,
    )
    lei_ctx = ColumnCalibrationContext(
        column_name="custodian_lei",
        n_eff=200,
        has_column_surface_pattern=True,
        has_checksum_pattern=True,
        anchor_enabled=True,
        has_top_table_anchor=True,
    )
    lei_out = select_and_calibrate(lei_ctx, [lei_cand], params, _det_policy())
    assert lei_out.fast_path_eligible is True
    assert lei_out.scored_candidates[0].sigma_eff <= params.fast_path_max_eff_sigma
    assert lei_out.choices[0].suggested_predicate == "skos:closeMatch"

    # K=1 abstention preservation & k_90 + 0.03 pruning
    weak_single = CandidateChannelInputs(
        entry_id="weak_one",
        label="weak one",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(),
        lex_score=0.2,
        shape_range_score=-0.5,
    )
    scored_1, p_null_1, _ = softmax_with_null(
        ColumnCalibrationContext(column_name="unknown_col", n_eff=20), [weak_single], params
    )
    assert scored_1[0].probability + p_null_1 == pytest.approx(1.0)
    assert p_null_1 > 0.5

    # min(3, k_90) + 0.03 pruning: rank 2 with p < 0.03 gets pruned
    c_main = CandidateChannelInputs(
        entry_id="c_main",
        label="trade date",
        entry_kind="object_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="temporal"),
        lex_score=0.95,
        shape_range_score=1.0,
    )
    c_tiny = CandidateChannelInputs(
        entry_id="c_tiny",
        label="other date",
        entry_kind="object_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="temporal"),
        lex_score=0.10,
        shape_range_score=0.2,
    )
    pruned_out = select_and_calibrate(
        ColumnCalibrationContext(column_name="trade_dt", n_eff=50),
        [c_main, c_tiny],
        params,
        _det_policy(),
    )
    assert len(pruned_out.choices) == 1
    assert pruned_out.choices[0].entry_id == "c_main"

    # Predicate normalization & suggested_predicate_hint=="related" short-circuit
    assert normalize_property_label("hasTradeDate") == ["trade", "date"]
    assert normalize_property_label("isCallable") == ["callable"]
    assert normalize_column_tokens("trade_dt", archetype="temporal") == ["trade"]
    assert normalize_column_tokens("country_cd", archetype="code_classifier") == ["country"]
    assert normalize_column_tokens("issuer_id", archetype="identifier") == ["issuer"]
    assert normalize_column_tokens("callable_ind", archetype=None, is_boolean_datatype=True) == [
        "callable"
    ]
    assert (
        determine_suggested_predicate(
            "trade_dt",
            CandidateChannelInputs(
                entry_id="x",
                label="hasTradeDate",
                entry_kind="object_property",
                origin_kind="reference_standard",
                semantic_context=SemanticContext(archetype="temporal"),
                suggested_predicate_hint="related",
            ),
            0.99,
            "MATCHED",
        )
        == "skos:relatedMatch"
    )

def test_review_reason_no_match_priority_surrogate_batch_id_and_scd2(
    fibo_source: FiboKnowledgeSource,
) -> None:
    """Verify opaque headers, review_reason/no_match_category priorities, surrogate AND-gate, batch_id & SCD2."""
    params = CalibrationParams.analytic_defaults()
    pol = _det_policy()

    # (?i) opaque header regex -> insufficient_evidence
    for hdr in ("COL_01", "c_2", "Field_99", "v_3", "A"):
        res = select_and_calibrate(
            ColumnCalibrationContext(column_name=hdr, n_eff=25), [], params, pol
        )
        assert res.status == "NO_MATCH"
        assert res.no_match_category == "insufficient_evidence"

    # Ordered review_reason: unverified_masked_values > elevated_null_probability > competing_candidates
    cand_a = CandidateChannelInputs(
        entry_id="a",
        label="a",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(),
        lex_score=0.9,
        shape_range_score=0.8,
    )
    cand_b = CandidateChannelInputs(
        entry_id="b",
        label="b",
        entry_kind="class",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(),
        lex_score=0.88,
        shape_range_score=0.8,
    )
    masked_out = select_and_calibrate(
        ColumnCalibrationContext(column_name="masked_col", n_eff=0, masked_count=10),
        [cand_a, cand_b],
        params,
        pol,
    )
    assert masked_out.status == "AMBIGUOUS"
    assert masked_out.review_reason == "unverified_masked_values"

    competing_out = select_and_calibrate(
        ColumnCalibrationContext(column_name="competing_col", n_eff=50),
        [cand_a, cand_b],
        params,
        pol,
    )
    assert competing_out.status == "AMBIGUOUS"
    assert competing_out.review_reason == "competing_candidates"

    # Engine: AND-gated technical_surrogate, batch_id PK exemption, and SCD2 filtering
    eng = ColumnGroundingEngine(fibo_source)
    batches_tbl = TableEvidence(
        table_name="batches",
        columns=[
            ColumnEvidence(
                column_name="id",
                data_type="BIGINT",
                is_pk=True,
                sample_values=[str(i) for i in range(1, 20)],
            ),
            ColumnEvidence(
                column_name="batch_id",
                data_type="BIGINT",
                is_pk=False,
                sample_values=[str(i) for i in range(1, 20)],
            ),
        ],
    )
    b_resp = eng.ground(GroundingRequest(tables=[batches_tbl], policy=pol))
    b_cols = {c.column_name: c for c in b_resp.tables[0].columns}
    assert b_cols["id"].no_match_category != "technical_surrogate"
    assert b_cols["batch_id"].no_match_category != "system_audit_metadata"

    distinct_cusips = [
        next(f"037833{i:02d}{d}" for d in range(10) if is_valid_cusip(f"037833{i:02d}{d}"))
        for i in range(10, 30)
    ]
    scd_tbl = TableEvidence(
        table_name="positions",
        columns=[
            ColumnEvidence(
                column_name="surrogate_id",
                data_type="BIGINT",
                is_pk=True,
                sample_values=[str(i) for i in range(1, 21)],
            ),
            ColumnEvidence(
                column_name="cusip",
                data_type="VARCHAR",
                is_pk=False,
                sample_values=distinct_cusips,
            ),
            ColumnEvidence(
                column_name="batch_id",
                data_type="BIGINT",
                is_pk=False,
                sample_values=["100"] * 20,
            ),
            ColumnEvidence(
                column_name="load_end_dts",
                data_type="TIMESTAMP",
                sample_values=["2026-10-01T00:00:00Z"] * 20,
            ),
            ColumnEvidence(
                column_name="applied_dts",
                data_type="TIMESTAMP",
                sample_values=["2026-10-01T00:00:00Z"] * 20,
            ),
            ColumnEvidence(
                column_name="effective_from",
                data_type="DATE",
                sample_values=["2026-01-01"] * 20,
            ),
        ],
    )
    s_resp = eng.ground(GroundingRequest(tables=[scd_tbl], policy=pol))
    s_cols = {c.column_name: c for c in s_resp.tables[0].columns}
    assert s_cols["surrogate_id"].no_match_category == "technical_surrogate"
    assert s_cols["batch_id"].no_match_category == "system_audit_metadata"
    assert s_cols["load_end_dts"].no_match_category == "system_audit_metadata"
    assert s_cols["applied_dts"].no_match_category != "system_audit_metadata"
    assert s_cols["effective_from"].no_match_category != "system_audit_metadata"

def test_calibration_view_parity_with_engine_across_benchmark(
    fibo_source: FiboKnowledgeSource,
) -> None:
    """_eval_view(_extract_view(...)) matches ColumnGroundingEngine.ground() across all 190 records."""
    cal = fibo_source.calibration_params
    assert cal is not None
    eng = ColumnGroundingEngine(fibo_source, calibration=cal)
    pol = _det_policy()
    records = load_benchmark(BENCHMARK_PATH)
    assert len(records) == 190

    seen: dict[str, tuple[str, str | None]] = {}
    for rec in records:
        view = _extract_view(rec, 0, eng, fibo_source)
        cached_out, _ = _eval_view(view, cal, pol, fibo_source)
        tbl = TableEvidence.model_validate(rec["table"])
        full_out = eng.ground(GroundingRequest(tables=[tbl], policy=pol)).tables[0].columns[0]

        cached_ids = [c.entry_id for c in cached_out.choices]
        full_ids = [c.entry_id for c in full_out.choices]
        assert cached_out.status == full_out.status, rec["sample_id"]
        assert cached_out.no_match_category == full_out.no_match_category, rec["sample_id"]
        assert cached_ids == full_ids, rec["sample_id"]
        seen[str(rec["sample_id"])] = (cached_out.status, cached_out.no_match_category)

    assert seen["nomatch_surrogate_keys__record_seq_pk"] == ("NO_MATCH", "technical_surrogate")
    assert seen["nomatch_surrogate_keys__trade_guid"] == ("NO_MATCH", "technical_surrogate")

    # _SEQ_RE parity: line_no monotonic_int PK alongside a checksummed ISIN is NOT technical_surrogate
    seq_rec = {
        "sample_id": "seq_parity_probe",
        "table_group": "seq_parity_grp",
        "stratum": "OpenFIGI",
        "gold_uri": None,
        "gold_no_match_category": None,
        "table": {
            "table_name": "trade_legs",
            "columns": [
                {
                    "column_name": "line_no",
                    "data_type": "BIGINT",
                    "is_pk": True,
                    "sample_values": [str(i) for i in range(1, 21)],
                },
                {
                    "column_name": "isin",
                    "data_type": "VARCHAR",
                    "sample_values": ["US0378331005"] * 20,
                },
            ],
        },
    }
    seq_view = _extract_view(seq_rec, 0, eng, fibo_source)
    assert seq_view.siblings_for_owner == ()
    seq_cached, _ = _eval_view(seq_view, cal, pol, fibo_source)
    seq_full = (
        eng.ground(GroundingRequest(tables=[TableEvidence.model_validate(seq_rec["table"])], policy=pol))
        .tables[0]
        .columns[0]
    )
    assert seq_cached.status == seq_full.status
    assert seq_cached.no_match_category == seq_full.no_match_category
    assert seq_cached.no_match_category != "technical_surrogate"

def test_calibration_params_bounds_and_unknown_key_rejection(tmp_path: Path) -> None:
    """CalibrationParams enforces finite/positive bounds and FiboKnowledgeSource rejects unknown keys."""
    for bad_kwargs in (
        {"T": 0.0},
        {"T": -1.0},
        {"T": float("nan")},
        {"T": float("inf")},
        {"c_cal": 0.0},
        {"c_cal": -2.0},
        {"c_cal": float("nan")},
        {"gamma_null": -0.1},
        {"gamma_null": float("nan")},
        {"s_null_base": float("nan")},
        {"s_null_base": float("-inf")},
    ):
        with pytest.raises(ValidationError):
            CalibrationParams(**bad_kwargs)

    for bad_payload in (
        {"T": 0.5, "t": 0.5},
        {"T": 0.7, "extra_rogue_key": 123},
        {"T": 0.0},
        {"c_cal": -1.0},
        {"gamma_null": -0.5},
        [1, 2, 3],
    ):
        cal_file = tmp_path / "invalid_cal.json"
        cal_file.write_text(json.dumps(bad_payload), encoding="utf-8")
        with pytest.raises(ValidationError):
            _ = FiboKnowledgeSource(calibration_path=cal_file).calibration_params

    valid_file = tmp_path / "valid_cal.json"
    valid_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "split_seed": SPLIT_SEED,
                "heldout_metrics": {"top1_acc": 0.95},
                "T": 0.75,
                "c_cal": 1.5,
                "s_null_base": -0.5,
                "gamma_null": 0.1,
            }
        ),
        encoding="utf-8",
    )
    loaded = FiboKnowledgeSource(calibration_path=valid_file).calibration_params
    assert loaded is not None
    assert loaded.calibration_mode == "empirical_calibrated"
    assert pytest.approx(0.75) == loaded.T
    assert pytest.approx(1.5) == loaded.c_cal

# ---------------------------------------------------------------------------
# Migrated from test_validators_and_shapes.py
# ---------------------------------------------------------------------------

PUBLIC_AM = REPO_ROOT / "data" / "public_am"

EXPECTED_PUBLIC_AM_FINGERPRINTS: dict[str, tuple[str, str]] = {
    "am_sec_treasury_ibor.sqlite": (
        "sqlite",
        "82aef954e84f64559b0707bc7dbcbb241482d91871a4fab829f0dfa6fba01af0",
    ),
    "ds_cegar_12trap.duckdb": (
        "duckdb",
        "3c61dffce70acb35ba48f830eee46aaee93c426e03312de4510fb96125e6bd98",
    ),
    "am_esg_stewardship_proxy.parquet": (
        "parquet",
        "489621dc00713777545976104bc7c8c8884c23296c8e752f9e63cf7343722887",
    ),
    "wave2_eu_custody_lei_and_drift.parquet": (
        "parquet",
        "174289b489469d13896fbe3e9ae21f6df536c2beea1f22ddc0a98da2e50a08f7",
    ),
    "wave2_ambiguous_otc_collateral.csv": (
        "csv",
        "360491559024092d85aa371372c2c67cdb32754d6eeec37ba08edd1d02d4d0c7",
    ),
    "wave2_bitemporal_nav_restatements.csv": (
        "csv",
        "272850da02c4080f36725e4760d15397b1812a7174a6afe24019758eddbb1e9b",
    ),
    "prime_allocations_w2.csv": (
        "csv",
        "93235b2412701d142f382473046dde1f049e56fcec84314c7be1cad39451698e",
    ),
    "sec_13f_holdings.csv": (
        "csv",
        "aa74007211b5dc126f568de373f492b2c3ce2d732f9d1302b850a3a3c987055c",
    ),
    "sec_security_master.csv": (
        "csv",
        "5cdfbe7c865cdfab01e7c471046a80dfad37ed64cccebf18fab7675b5b6c7eff",
    ),
    "fred_treasury_rates.csv": (
        "csv",
        "283d1db9306b60bf790d8f209c5863bf41a8bd16a194769672832a04ba75fc27",
    ),
}

def test_all_13_structural_validators_valid_and_invalid() -> None:
    """All core 13 and expanded 29 check-digit/format validators enforce strict validity."""
    assert len(STRUCTURAL_PATTERN_KEYS) == 29
    assert set(PATTERN_VALIDATORS) == set(STRUCTURAL_PATTERN_KEYS)
    assert {
        "iso_17442_lei",
        "iso_6166_isin",
        "cusip",
        "sedol",
        "iban",
        "aba_routing",
        "swift_bic",
        "figi",
        "iso_4217_ccy",
        "iso_3166_country",
        "uuid_v4",
        "iso_date",
        "iso_timestamp",
    } <= set(STRUCTURAL_PATTERN_KEYS)

    # 1. LEI (ISO 17442)
    assert is_valid_lei("5493001KJTIIGC8Y1R12") is True
    assert is_valid_lei("54930010000000000010") is False
    # 2. ISIN (ISO 6166)
    assert is_valid_isin("US0378331005") is True
    assert is_valid_isin("US0378331006") is False
    # 3. CUSIP
    assert is_valid_cusip("037833100") is True
    assert is_valid_cusip("037833101") is False
    # 4. SEDOL
    assert is_valid_sedol("0263494") is True
    assert is_valid_sedol("0263495") is False
    assert is_valid_sedol("A263494") is False  # vowel forbidden
    # 5. IBAN
    assert is_valid_iban("DE89 3704 0044 0532 0130 00") is True
    assert is_valid_iban("DE89370400440532013001") is False
    # 6. ABA routing
    assert is_valid_aba_routing("021000021") is True
    assert is_valid_aba_routing("202601015") is False
    # 7. SWIFT BIC
    assert is_valid_swift_bic("DEUTDEFF") is True
    assert is_valid_swift_bic("DEUTDEFFXXX") is True
    assert is_valid_swift_bic("DEUTZZFF") is False
    # 8. FIGI
    assert is_valid_figi("BBG000B9XRY4") is True
    assert is_valid_figi("BBG000B9XRY5") is False
    # 9. ISO 4217 Currency
    assert is_valid_iso_4217_ccy("USD") is True
    assert is_valid_iso_4217_ccy("usd") is False
    assert is_valid_iso_4217_ccy("ZZZ") is False
    # 10. ISO 3166-1 Country
    assert is_valid_iso_3166_country("US") is True
    assert is_valid_iso_3166_country("USA") is True
    assert is_valid_iso_3166_country("ZZ") is False
    # 11. UUID v4
    assert is_valid_uuid_v4("550e8400-e29b-41d4-a716-446655440000") is True
    assert is_valid_uuid_v4("550e8400-e29b-11d4-a716-446655440000") is False
    # 12. ISO Date
    assert is_valid_iso_date("2026-11-26") is True
    assert is_valid_iso_date("2026-02-30") is False
    # 13. ISO Timestamp (rejects bare dates)
    assert is_valid_iso_timestamp("2026-11-26T14:30:00Z") is True
    assert is_valid_iso_timestamp("2026-11-26 14:30:00+00:00") is True
    assert is_valid_iso_timestamp("2026-11-26") is False

    ratios = compute_structural_patterns(["USD", "EUR", "NOT_CCY", "GBP"])
    assert ratios["iso_4217_ccy"] == 0.75

def test_strict_enum_filter_sentinels_surrogates_and_rows_1_200_pii() -> None:
    """Verify strict enum filtering, gated -1/-2 sentinels, surrogates, and PII clearing."""
    # Strict code-token filter: rejects whitespace, names, and >=6-digit numbers
    human_names = ["Alice Smith", "Bob Jones"] * 25
    s_names = compute_column_shape_stats(human_names, row_count_est=50, distinct_count_est=2)
    assert s_names.looks_like_enum is True
    assert s_names.observed_enum_values == []

    long_digits = ["123456", "654321"] * 25
    s_digits = compute_column_shape_stats(long_digits, row_count_est=50, distinct_count_est=2)
    assert s_digits.looks_like_enum is True
    assert s_digits.observed_enum_values == []

    valid_codes = ["USD", "EUR", "GBP"] * 20
    s_codes = compute_column_shape_stats(valid_codes, row_count_est=60, distinct_count_est=3)
    assert s_codes.looks_like_enum is True
    assert s_codes.observed_enum_values == ["EUR", "GBP", "USD"]
    assert s_codes.structural_patterns["iso_4217_ccy"] == 1.0

    # Gated -1 / -2 sentinels: stripped on positive int/code domain with ratio <= 0.10
    int_samples = [str(i) for i in range(1, 20)] + ["-1", "-2"]
    s_int = compute_column_shape_stats(int_samples, sql_type="INTEGER")
    assert "-1" in s_int.detected_sentinels and "-2" in s_int.detected_sentinels
    assert s_int.numeric_min == 1.0 and s_int.numeric_max == 19.0

    # Continuous floats retain -1 / -2 as domain values
    float_samples = [1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 9.5, 10.5, -1.0]
    s_flt = compute_column_shape_stats(float_samples, sql_type="DOUBLE")
    assert "-1" not in s_flt.detected_sentinels
    assert s_flt.numeric_min == -1.0

    # High ratio (> 0.10) retains -1
    s_high_neg = compute_column_shape_stats(["10", "20", "-1", "-1"], sql_type="INTEGER")
    assert "-1" not in s_high_neg.detected_sentinels
    assert s_high_neg.numeric_min == -1.0

    # Surrogate kinds (requires n >= 10 and ratio >= 0.90)
    uuids = [f"550e8400-e29b-41d4-a716-44665544{i:04d}" for i in range(12)]
    assert compute_column_shape_stats(uuids).surrogate_kind == "random_uuid_v4"

    seq = [str(i) for i in range(100, 115)]
    assert compute_column_shape_stats(seq, sql_type="BIGINT").surrogate_kind == "monotonic_int"

    zpad = [f"0000320{i:03d}" for i in range(15)]
    s_zpad = compute_column_shape_stats(zpad, sql_type="VARCHAR")
    assert s_zpad.surrogate_kind == "none"
    assert s_zpad.numeric_min is None

    # BUG-4: Non-numeric SQL types containing "INT" (INTERVAL, POINT) preserve leading-zero guard
    for non_num_type in ("INTERVAL", "INTERVAL DAY TO SECOND", "POINT"):
        s_non_num = compute_column_shape_stats(["01", "02", "03"], sql_type=non_num_type)
        assert s_non_num.numeric_min is None
        assert s_non_num.numeric_max is None
    s_real_int = compute_column_shape_stats(["01", "02", "03"], sql_type="INTEGER")
    assert s_real_int.numeric_min == 1.0 and s_real_int.numeric_max == 3.0

    op_ids = [f"ORD-2026-{i:04d}" for i in range(12)]
    assert compute_column_shape_stats(op_ids).surrogate_kind == "prefixed_operational_id"

    # Below n=10 -> "none"
    assert compute_column_shape_stats(uuids[:9]).surrogate_kind == "none"

    # Rows 1-200 PII hit clears min/max and observed_enum_values
    mixed = ["SAFE_CODE"] * 150 + ["steward@am-example.com"]
    s_pii = compute_column_shape_stats(mixed, col_name="notes", row_count_est=151, distinct_count_est=2)
    assert s_pii.pii_suppressed is True
    assert s_pii.length_min is None and s_pii.length_max is None
    assert s_pii.numeric_min is None and s_pii.numeric_max is None
    assert s_pii.observed_enum_values == []

def test_single_pass_shape_samples_and_preview_across_all_6_connectors(tmp_path: Path) -> None:
    """All 6 connectors support shape_sample_limit=200 (raw_samples<=5) and preview_table limit=0."""
    n_rows = 210
    rows = [
        (i + 1, "USD" if i < 150 else "alice@example.com")
        for i in range(n_rows)
    ]

    # 1. SQLite
    sqlite_path = tmp_path / "test.sqlite"
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT)")
        conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        conn.commit()

    # 2. DuckDB
    duck_path = tmp_path / "test.duckdb"
    dconn = duckdb.connect(str(duck_path))
    dconn.execute("CREATE TABLE t (id BIGINT PRIMARY KEY, val VARCHAR)")
    dconn.executemany("INSERT INTO t VALUES (?, ?)", rows)
    dconn.close()

    # 3. Parquet
    pq_path = tmp_path / "test.parquet"
    pq.write_table(
        pa.table({"id": [r[0] for r in rows], "val": [r[1] for r in rows]}),
        pq_path,
    )

    # 4. CSV
    csv_path = tmp_path / "test.csv"
    csv_path.write_text(
        "id,val\n" + "\n".join(f"{r[0]},{r[1]}" for r in rows) + "\n",
        encoding="utf-8",
    )

    # 5. XLSX
    xlsx_path = tmp_path / "test.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "t"
    ws.append(["id", "val"])
    for r in rows:
        ws.append(list(r))
    wb.save(xlsx_path)

    for kind, fpath in (
        ("sqlite", sqlite_path),
        ("duckdb", duck_path),
        ("parquet", pq_path),
        ("csv", csv_path),
        ("xlsx", xlsx_path),
    ):
        extracted = extract_structured_source(kind, str(fpath), sample_limit=5, shape_sample_limit=200)
        cols = {c.col_name: c for c in extracted[0].columns}
        assert len(cols["id"].raw_samples) == 5
        assert len(cols["id"].shape_samples) == SHAPE_SAMPLE_LIMIT
        assert len(cols["val"].shape_samples) == SHAPE_SAMPLE_LIMIT

        # profile_source sees row 151 email in shape_samples -> pii_suppressed=True, bounds cleared,
        # while col.pii_tags (based on rows 1-5) remains []
        prof = profile_source(f"src_{kind}", kind, str(fpath))
        p_cols = {c.col_name: c for c in prof.tables[0].columns}
        assert p_cols["val"].pii_tags == []
        assert p_cols["val"].shape_stats is not None
        assert p_cols["val"].shape_stats.pii_suppressed is True
        assert p_cols["val"].shape_stats.length_min is None
        assert p_cols["val"].shape_stats.observed_enum_values == []
        assert p_cols["id"].shape_stats is not None
        assert p_cols["id"].shape_stats.surrogate_kind == "monotonic_int"

        # preview_table passes shape_sample_limit=0 & include_shape_stats=False
        prev_raw = extract_structured_source(
            kind, str(fpath), sample_limit=5, preview_offset=0, preview_limit=2, shape_sample_limit=0
        )
        assert prev_raw[0].columns[0].shape_samples == []
        page = preview_table(
            f"src_{kind}", kind, str(fpath), prof.tables[0].table_name, offset=0, limit=2
        )
        assert len(page.rows) == 2

    # 6. Databricks UC (mocked) preserves LIMIT 2 on preview_table(offset=1, limit=1) & bulk fetchalls
    mock_cur = MagicMock()
    mock_cur.fetchall.side_effect = [
        [("t",)],
        [("id", "BIGINT", "NO"), ("val", "STRING", "YES")],
        [],
        [],
        [(1, "USD"), (2, "EUR")],
    ]
    mock_cur.fetchone.side_effect = [(2,), (0, 2), (0, 2)]
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    page = preview_table(
        "src_uc",
        "databricks_uc",
        "databricks://prod/core",
        "t",
        options={"catalog": "prod", "schema": "core", "_connection": mock_conn},
        offset=1,
        limit=1,
    )
    assert page.rows == [["2", "EUR"]]
    executed_sqls = [str(call.args[0]) for call in mock_cur.execute.call_args_list]
    assert any("LIMIT 2" in sql for sql in executed_sqls)

    # Profile with shape_sample_limit=200 on Databricks UC
    mock_cur_p = MagicMock()
    mock_cur_p.fetchall.side_effect = [
        [("t",)],
        [("id", "BIGINT", "NO"), ("val", "STRING", "YES")],
        [],
        [],
        [(i + 1, "USD") for i in range(10)],
    ]
    mock_cur_p.fetchone.side_effect = [(10,), (0, 10), (0, 1)]
    mock_conn_p = MagicMock()
    mock_conn_p.cursor.return_value = mock_cur_p
    uc_prof = profile_source(
        "src_uc",
        "databricks_uc",
        "databricks://prod/core",
        options={"catalog": "prod", "schema": "core", "_connection": mock_conn_p},
    )
    uc_cols = {c.col_name: c for c in uc_prof.tables[0].columns}
    assert uc_cols["val"].shape_stats is not None
    assert uc_cols["val"].shape_stats.structural_patterns.get("iso_4217_ccy") == 1.0

def test_public_am_schema_fingerprints_and_pii_tags_invariant() -> None:
    """All 10 data/public_am/* tabular files preserve exact schema_fingerprint and pii_tags."""
    for filename, (kind, expected_fp) in EXPECTED_PUBLIC_AM_FINGERPRINTS.items():
        fpath = PUBLIC_AM / filename
        prof = profile_source(f"chk_{filename}", kind, str(fpath))  # type: ignore[arg-type]
        assert prof.schema_fingerprint == expected_fp, f"Fingerprint drift on {filename}"
        for tbl in prof.tables:
            for col in tbl.columns:
                assert col.shape_stats is not None
                if col.pii_tags:
                    assert col.shape_stats.pii_suppressed is True
                    assert all(v == MASKED_PII_TOKEN for v in col.sample_values if v is not None)

def test_grounding_adapter_converts_profiles_and_precomputed_shapes() -> None:
    """grounding_adapter maps ColumnProfile/TableProfile/SourceProfile into GroundingRequest."""
    fpath = PUBLIC_AM / "sec_13f_holdings.csv"
    prof = profile_source("src_13f", "csv", str(fpath))
    tbl = prof.tables[0]

    col_ev = column_profile_to_evidence(tbl.columns[0], steward_note="Primary identifier")
    assert col_ev.precomputed_shape == tbl.columns[0].shape_stats
    assert col_ev.steward_note == "Primary identifier"

    tbl_ev = table_profile_to_evidence(
        tbl,
        steward_notes=["13F holdings"],
        column_notes={tbl.columns[0].col_name: "Key note"},
    )
    assert tbl_ev.table_id == tbl.table_id
    assert tbl_ev.steward_notes == ["13F holdings"]
    assert tbl_ev.columns[0].steward_note == "Key note"

    req = source_profile_to_grounding_request(
        prof,
        table_ids={tbl.table_id},
        table_steward_notes={tbl.table_id: ["Table note"]},
        column_steward_notes={(tbl.table_id, tbl.columns[0].col_name): "Col note"},
        global_steward_notes=["Global note"],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="adapter test"),
    )
    assert len(req.tables) == 1
    assert req.global_steward_notes == ["Global note"]
    assert req.tables[0].columns[0].steward_note == "Col note"

    # Empty table_ids filter produces empty request cleanly
    empty_req = source_profiles_to_grounding_request(
        [prof],
        table_ids={"nonexistent"},
    )
    assert empty_req.tables == []

    # Synthetic column check
    fake_col = ColumnProfile(
        col_name="c",
        sql_type="VARCHAR",
        nullable=True,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=1,
    )
    fake_tbl = TableProfile(table_id="s:t", table_name="t", row_count_est=1, columns=[fake_col])
    assert table_profile_to_evidence(fake_tbl).columns[0].precomputed_shape is None

# ---------------------------------------------------------------------------
# Migrated from test_pii_anchor_isolation.py
# ---------------------------------------------------------------------------

_GLOSSARY_WITH_ANCHOR_PII = """
version: 1
terms:
  patient:
    label: Patient
    definition: Person receiving care.
    kind: entity
    pii_category_hint: demographic
    aliases: [patients, patient_id]
  patient_ssn:
    label: Patient SSN
    definition: Government social security identifier.
    kind: identifier
    domain_entity: patient
    pii_category_hint: government_id
    aliases: [ssn]
  patient_email:
    label: Patient Email
    definition: Contact email address.
    kind: attribute
    domain_entity: patient
    pii_category_hint: contact
    aliases: [email]
  condition:
    label: Condition
    definition: Clinical condition diagnosis.
    kind: entity
    aliases: [conditions, condition_id]
"""

def _col_res(
    col_name: str, *, archetype: str | None, pii_hint: str | None
) -> ColumnGroundingResult:
    return ColumnGroundingResult(
        table_name="patients",
        column_name=col_name,
        status="MATCHED",
        choices=[
            CandidateMapping(
                rank=1,
                entry_id=f"urn:opendv:glossary:{col_name}",
                label=col_name,
                entry_kind="glossary_term",
                origin_kind="draft_glossary",
                confidence=ConfidenceInterval(
                    lower=0.95,
                    point=0.99,
                    upper=1.0,
                    level=0.95,
                    calibration_mode="empirical_calibrated",
                ),
                suggested_predicate="skos:exactMatch",
                semantic_context=SemanticContext(
                    archetype=archetype,  # type: ignore[arg-type]
                    pii_category_hint=pii_hint,
                ),
            )
        ],
        no_match_probability=0.01,
        steward_summary="matched",
        inferred_value_profile=InferredValueProfile(
            observed_sample_count=10,
            non_null_count=10,
            masked_count=0,
            declared_logical_type="UTF8_STRING",
            inferred_logical_type="UTF8_STRING",
            type_confidence=1.0,
            shape=ColumnShapeStats(profiled_non_null_count=10, distinct_ratio=1.0),
            pii_tags=[],
        ),
        execution_mode_used="deterministic_only",
        selection_rule_applied="test",
    )

def test_anchor_pii_hint_stripped_in_glossary_source_and_bootstrap() -> None:
    """Entity/role/event/agreement terms drop pii_category_hint; identifier/attribute keep it."""
    src = GlossaryKnowledgeSource(glossary_bytes=_GLOSSARY_WITH_ANCHOR_PII.encode("utf-8"))
    patient = src.get_item("urn:opendv:glossary:patient")
    ssn = src.get_item("urn:opendv:glossary:patient_ssn")
    email = src.get_item("urn:opendv:glossary:patient_email")
    assert patient is not None and patient.semantic_context.pii_category_hint is None
    assert ssn is not None and ssn.semantic_context.pii_category_hint == "government_id"
    assert email is not None and email.semantic_context.pii_category_hint == "contact"

    boot = _validate_shard_terms(
        BootstrapDraftOutput(
            terms=[
                BootstrapTermItem(
                    term_id="patient",
                    label="Patient",
                    definition="Patient.",
                    kind="entity",
                    pii_category_hint="demographic",
                ),
                BootstrapTermItem(
                    term_id="ssn",
                    label="SSN",
                    definition="SSN.",
                    kind="identifier",
                    pii_category_hint="government_id",
                ),
            ]
        ),
        accumulated_terms={},
        base_terms={},
    )
    assert boot["patient"].pii_category_hint is None
    assert boot["ssn"].pii_category_hint == "government_id"

def test_is_pii_and_projected_attribute_ignore_anchor_hint_even_for_fibo_class() -> None:
    """Anchor archetype suppresses pii_category_hint; non-PII attrs never set pii_category."""
    cp_pk = ColumnProfile(
        col_name="patient_id",
        sql_type="TEXT",
        nullable=False,
        is_pk=True,
        pk_ord=1,
        null_ratio=0.0,
        distinct_count_est=10,
        sample_values=["SYN-PAT-0001", "SYN-PAT-0002"],
    )
    pk_res = _col_res("patient_id", archetype="entity", pii_hint="demographic")
    assert is_pii_column_result(pk_res, cp_pk) is False

    attr = build_projected_attribute(pk_res, cp_pk, is_bk=True, is_pii=False)
    assert attr.is_pii is False
    assert attr.pii_category is None

    cp_ssn = ColumnProfile(
        col_name="ssn",
        sql_type="TEXT",
        nullable=True,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=10,
        pii_tags=["SSN"],
        sample_values=["<MASKED_PII>"],
    )
    ssn_res = _col_res("ssn", archetype="identifier", pii_hint="government_id")
    assert is_pii_column_result(ssn_res, cp_ssn) is True
    ssn_attr = build_projected_attribute(ssn_res, cp_ssn, is_bk=False, is_pii=True)
    assert ssn_attr.is_pii is True
    assert ssn_attr.pii_category == "government_id"

def test_projection_emits_patient_attributes_bindings_and_fk_relationship() -> None:
    """UAT-ARB-02 regression: patients PK/attrs are projected and conditions.patient_id becomes FK."""
    sp = SourceProfile(
        source_id="src-ehr",
        schema_fingerprint="fp-ehr",
        table_count=2,
        tables=[
            TableProfile(
                table_id="src-ehr:patients",
                table_name="patients",
                row_count_est=5,
                columns=[
                    ColumnProfile(
                        col_name="patient_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        sample_values=["SYN-PAT-0001", "SYN-PAT-0002"],
                    ),
                    ColumnProfile(
                        col_name="ssn",
                        sql_type="TEXT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        pii_tags=["SSN"],
                        sample_values=["<MASKED_PII>"],
                    ),
                    ColumnProfile(
                        col_name="email",
                        sql_type="TEXT",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        pii_tags=["EMAIL"],
                        sample_values=["<MASKED_PII>"],
                    ),
                ],
                best_non_surrogate_bk_candidate_col="patient_id",
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            ),
            TableProfile(
                table_id="src-ehr:conditions",
                table_name="conditions",
                row_count_est=5,
                columns=[
                    ColumnProfile(
                        col_name="condition_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=5,
                        sample_values=["COND-1", "COND-2"],
                    ),
                    ColumnProfile(
                        col_name="patient_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=False,
                        fk_ref="src-ehr:patients.patient_id",
                        null_ratio=0.0,
                        distinct_count_est=5,
                        sample_values=["SYN-PAT-0001", "SYN-PAT-0002"],
                    ),
                ],
                best_non_surrogate_bk_candidate_col="condition_id",
                best_non_surrogate_bk_uniqueness_ratio=1.0,
            ),
        ],
    )
    src = GlossaryKnowledgeSource(glossary_bytes=_GLOSSARY_WITH_ANCHOR_PII.encode("utf-8"))
    req = source_profiles_to_grounding_request([sp], max_tables=100, max_columns=1000)
    eng = ColumnGroundingEngine(src)
    resp = eng.finalize(req, eng.ground_symbolic(req, active_glossary_labels=src.glossary_labels))
    tmap = {t.table_id: t.table_id for t in sp.tables} | {
        t.table_name: t.table_id for t in sp.tables
    }
    proj0 = project_grounding_to_deltas(
        resp,
        table_profiles=sp.tables,
        existing_ontology=GraphAOntology(ontology_version="0.0.0", domain_namespace="ehr"),
        table_id_map=tmap,
        receipts_by_id={},
    )
    proj = project_grounding_to_deltas(
        resp,
        table_profiles=sp.tables,
        existing_ontology=GraphAOntology(ontology_version="0.0.0", domain_namespace="ehr"),
        table_id_map=tmap,
        receipts_by_id={},
        answered_question_ids=frozenset(q.question_id for q in proj0.clarification_questions),
    )
    add_concepts = {
        op.concept_uri: op for op in proj.suggested_deltas if op.op_type == "AddConcept"
    }
    assert "urn:opendv:ehr:Patient" in add_concepts
    assert any(
        b.col_name == "patient_id" for b in add_concepts["urn:opendv:ehr:Patient"].table_bindings
    )
    add_attrs = {
        (op.concept_uri, op.attribute.name): op.attribute
        for op in proj.suggested_deltas
        if op.op_type == "AddAttribute"
    }
    tent_attrs = {
        (op.concept_uri, op.attribute.name): op.attribute
        for grp in proj.tentative_deltas
        for op in grp.ops
        if op.op_type == "AddAttribute"
    }
    all_attrs = {**add_attrs, **tent_attrs}
    assert ("urn:opendv:ehr:Patient", "patient_id") in add_attrs
    assert add_attrs[("urn:opendv:ehr:Patient", "patient_id")].is_pii is False
    assert ("urn:opendv:ehr:Patient", "ssn") in all_attrs
    assert all_attrs[("urn:opendv:ehr:Patient", "ssn")].is_pii is True
    assert ("urn:opendv:ehr:Patient", "email") in all_attrs
    assert all_attrs[("urn:opendv:ehr:Patient", "email")].is_pii is True
    for grp in proj.tentative_deltas:
        if grp.tentative_match.col_name in ("ssn", "email"):
            assert grp.tentative_match.sample_values == []
    assert any(
        op.op_type == "AddRelationship"
        and op.relationship.target_concept_uri == "urn:opendv:ehr:Patient"
        for op in proj.suggested_deltas
    )

def test_projected_attr_and_project_source_ignore_anchor_and_bk_pii_hints() -> None:
    """build_projected_attribute ignores anchor pii_category_hint; ProjectKnowledgeSource gates it."""
    cp_ssn = ColumnProfile(
        col_name="ssn",
        sql_type="VARCHAR(11)",
        nullable=False,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=100,
        pii_tags=["SSN"],
    )
    anchor_res = _col_res("ssn", archetype="entity", pii_hint="demographic")
    attr = build_projected_attribute(anchor_res, cp_ssn, is_bk=False, is_pii=True)
    assert attr.is_pii is True
    assert attr.pii_category == "SSN"

    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="ehr",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:ehr:Patient",
                concept_name="Patient",
                description="Patient entity.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="patient_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                        pii_category="demographic",
                    ),
                    ConceptAttribute(
                        name="ssn",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=True,
                        pii_category="government_id",
                    ),
                ],
            )
        ],
    )
    pks = ProjectGraphASource(ont)
    bk_item = pks.get_item("urn:opendv:ehr:Patient#patient_id")
    ssn_item = pks.get_item("urn:opendv:ehr:Patient#ssn")
    assert bk_item is not None and bk_item.semantic_context.pii_category_hint is None
    assert ssn_item is not None and ssn_item.semantic_context.pii_category_hint == "government_id"

# ---------------------------------------------------------------------------
# Migrated from test_pii_and_privacy.py
# ---------------------------------------------------------------------------

def test_sources_pii_reexport_identity() -> None:
    """Backwards-compatible opendv.sources.pii re-exports match pii_core symbols."""
    for name in sources_pii.__all__:
        assert getattr(sources_pii, name) is getattr(pii_core, name)

def test_strip_pii_spans_zero_redacted_placeholders() -> None:
    """strip_pii_spans removes raw PII and placeholders without emitting [REDACTED_PII]."""
    samples = [
        "SSN 123-45-6789 belongs to alice@example.com",
        "Call 212-555-0199 or use EIN 12-3456789",
        "Routing ABA 021000021 IBAN DE89370400440532013000",
        "Card 4111-1111-1111-1111 secret sK9$mP2xQ7rT4vW8zY1bN5cM3!",
        "Hex a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0",
        f"Pre-masked {MASKED_PII_TOKEN} and [REDACTED_PII] or [REDACTED_EMAIL]",
    ]
    for raw in samples:
        cleaned = strip_pii_spans(raw)
        assert "[REDACTED_PII]" not in cleaned
        assert MASKED_PII_TOKEN not in cleaned
        assert not has_redacted_placeholder(cleaned)
        ensure_no_redacted_placeholder(cleaned, context="Unit test")
        assert detect_pii_in_value(cleaned) == []

    # Digest columns remain exempt from HEX_64 / high-entropy stripping
    digest = "a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0"
    assert strip_pii_spans(digest, col_name="hk_legal_entity") == digest

    # BUG-2: Nested and case-insensitive placeholders converge to clean text without leaks
    nested_samples = [
        "<MASKED_<MASKED_PII>PII>",
        "[REDACTED<MASKED_PII>_PII]",
        "[REDACTED[REDACTED_PII]_PII]",
        "[REDACTED_alice@example.com]",
        "[redacted_pii]",
        "<masked_pii>",
    ]
    for nested in nested_samples:
        cleaned = strip_pii_spans(nested)
        assert cleaned == ""
        assert not has_redacted_placeholder(cleaned)
        ensure_no_redacted_placeholder(cleaned, context="Nested placeholder test")
        assert detect_pii_in_value(cleaned) == []

    mixed_nested = strip_pii_spans("<MASKED_alice@example.comPII>")
    assert not has_redacted_placeholder(mixed_nested)
    ensure_no_redacted_placeholder(mixed_nested, context="Mixed nested placeholder test")
    assert detect_pii_in_value(mixed_nested) == []

    # Linear-time guarantee on pathological repeated unclosed [REDACTED_ prefixes
    assert strip_pii_spans("[REDACTED_" * 5000 + " ok") == "ok"

def test_ensure_no_redacted_placeholder_raises() -> None:
    """ensure_no_redacted_placeholder fails closed with REDACTED_PLACEHOLDER_LEAK."""
    for bad in (f"Note {MASKED_PII_TOKEN}", "Note [REDACTED_PII]", "Note [REDACTED_SECRET]"):
        assert has_redacted_placeholder(bad) is True
        with pytest.raises(OpenDVError) as exc_info:
            ensure_no_redacted_placeholder(bad, context="Rerank prompt")
        assert exc_info.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

def test_detect_pii_in_value_exempt_high_entropy_for_reference_packs() -> None:
    """exempt_high_entropy=True avoids false positives on dense reference prose."""
    dense_ref = "InterestRateBenchmark(SOFR/ESTR/SONIA_overnight_rate_v2.0+USD/EUR)"
    # High-entropy dense symbol string triggers when exempt_high_entropy=False
    assert "HIGH_ENTROPY_SECRET" in detect_pii_in_value(dense_ref, exempt_high_entropy=False)
    # Exempted for verified reference-pack definitions, while real PII still triggers
    assert detect_pii_in_value(dense_ref, exempt_high_entropy=True) == []
    assert "SSN" in detect_pii_in_value(
        f"{dense_ref} 123-45-6789", exempt_high_entropy=True
    )
    assert "EMAIL" in detect_pii_in_value(
        f"{dense_ref} user@example.com", exempt_high_entropy=True
    )

def test_rerank_column_packet_enforces_empty_enums_and_pii_suppression() -> None:
    """RerankColumnPacket rejects non-empty observed_enum_values and accepts suppressed shapes."""
    suppressed_shape = ColumnShapeStats(
        profiled_non_null_count=20,
        distinct_ratio=0.10,
        length_min=None,
        length_max=None,
        numeric_min=None,
        numeric_max=None,
        looks_like_enum=True,
        observed_enum_values=[],
        pii_suppressed=True,
    )
    profile = InferredValueProfile(
        observed_sample_count=5,
        non_null_count=5,
        masked_count=5,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        pii_tags=["PII_COLUMN:ABA"],
        shape=suppressed_shape,
    )
    pkt = RerankColumnPacket(
        column_name="counterparty_aba_raw",
        data_type="VARCHAR",
        steward_note=None,
        inferred_value_profile=profile,
        pii_tags=["PII_COLUMN:ABA"],
        candidates=[
            RerankCandidateSummary(
                index=0,
                label="Routing Number",
                entry_kind="datatype_property",
                definition="US ABA routing code",
                semantic_hint="identifier",
                prior_score=0.80,
            )
        ],
    )
    assert pkt.inferred_value_profile.shape.observed_enum_values == []

    # Safe non-PII observed_enum_values are permitted when pii_suppressed=False and pii_tags=[]
    enum_shape = ColumnShapeStats(
        profiled_non_null_count=20,
        distinct_ratio=0.10,
        looks_like_enum=True,
        observed_enum_values=["USD", "EUR"],
        pii_suppressed=False,
    )
    enum_profile = InferredValueProfile(
        observed_sample_count=20,
        non_null_count=20,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        pii_tags=[],
        shape=enum_shape,
    )
    safe_pkt = RerankColumnPacket(
        column_name="ccy",
        data_type="VARCHAR",
        inferred_value_profile=enum_profile,
        pii_tags=[],
        candidates=[],
    )
    assert safe_pkt.inferred_value_profile.shape.observed_enum_values == ["USD", "EUR"]

    # Non-empty observed_enum_values is STILL rejected if packet is PII-tagged or value has PII
    with pytest.raises(ValidationError):
        RerankColumnPacket(
            column_name="ccy",
            data_type="VARCHAR",
            inferred_value_profile=enum_profile,
            pii_tags=["PII_COLUMN:ABA"],
            candidates=[],
        )

def test_masked_zero_n_eff_blocks_matched_promotion() -> None:
    """Externally pre-masked n_eff=0 with masked_count>0 forces AMBIGUOUS(unverified_masked_values)."""
    ctx = ColumnCalibrationContext(
        column_name="counterparty_aba_raw",
        n_eff=0,
        masked_count=12,
        has_shape_or_declared_type=True,
    )
    # Realistic pre-masked column: generic string shape + missing surface rule widens CI (L1 < 0.45)
    cand_realistic = CandidateChannelInputs(
        entry_id="https://spec.edmcouncil.org/fibo/RoutingNumber",
        label="counterparty_aba_raw",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=0.95,
        shape_range_score=0.20,
        has_surface_rule=True,
    )
    outcome_low = select_and_calibrate(
        ctx,
        [cand_realistic],
        CalibrationParams.analytic_defaults(),
        GroundingPolicy(mode="deterministic_only", skip_reason="unit test"),
    )
    assert outcome_low.status == "AMBIGUOUS"
    assert outcome_low.review_reason == "unverified_masked_values"
    assert outcome_low.fast_path_eligible is False
    assert outcome_low.choices
    assert outcome_low.choices[0].confidence.lower < 0.45

    # Even if strong shape pushes L1 >= 0.45, the explicit n_eff > 0 gate still blocks MATCHED
    cand_strong = CandidateChannelInputs(
        entry_id="https://spec.edmcouncil.org/fibo/RoutingNumber",
        label="counterparty_aba_raw",
        entry_kind="datatype_property",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=0.95,
        shape_range_score=0.90,
    )
    outcome_strong = select_and_calibrate(
        ctx,
        [cand_strong],
        CalibrationParams.analytic_defaults(),
        GroundingPolicy(mode="deterministic_only", skip_reason="unit test"),
    )
    assert outcome_strong.status == "AMBIGUOUS"
    assert outcome_strong.review_reason == "unverified_masked_values"
    assert outcome_strong.fast_path_eligible is False

# ---------------------------------------------------------------------------
# Migrated from test_desc_cleaner_and_secondary_bm25.py
# ---------------------------------------------------------------------------

def _desc_det_policy(*, enable_description_recall: bool=True) -> GroundingPolicy:
    return GroundingPolicy(mode='deterministic_only', skip_reason='m2b_unit_test', enable_description_recall=enable_description_recall)

def _iot_glossary_yaml() -> str:
    return '\nversion: 1\nterms:\n  spindle_vibration:\n    label: Spindle Vibration Telemetry\n    definition: High-frequency spindle vibration sensor telemetry reading from CNC machine.\n    aliases:\n      - vibration_metric\n    kind: quantity_measure\n    expected_type: string\n  material_sku:\n    label: Material SKU\n    definition: Material SKU product part identifier used in manufacturing plants.\n    aliases:\n      - material_sku\n      - part_number\n    kind: identifier\n    expected_type: string\n  customer_party:\n    label: Customer Party\n    definition: Enterprise customer legal party.\n    kind: entity\n  account_owner:\n    label: Account Owner\n    definition: Internal sales owner responsible for customer account.\n    kind: party_role\n    played_by: customer_party\n    role: OwnerRole\n  service_contract:\n    label: Service Contract\n    definition: Master subscription agreement.\n    kind: agreement\n  created_timestamp:\n    label: Created Timestamp\n    definition: Record creation UTC timestamp.\n    kind: temporal\n'

def test_df_boilerplate_stoplist_and_protected_labels() -> None:
    """2-3 word >35% DF n-grams across >=2 tables & >=15 cols are stripped; single words & protected labels survive."""
    boiler = 'Internal legacy ERP staging field synchronized nightly.'
    tables = [TableEvidence(table_id=f't{ti}', table_name='spindle_vibration_metrics' if ti == 0 else 'equipment_records', columns=[ColumnEvidence(column_name=f'c_{ti}_{ci}', data_type='VARCHAR', catalog_description=f'{boiler} Spindle vibration telemetry reading {ci}.' if ci == 0 else f'{boiler} Unique signal metric {ti}_{ci}.') for ci in range(8)]) for ti in range(2)]
    req = GroundingRequest(tables=tables, policy=_desc_det_policy())
    cleaned = clean_request_descriptions(req, active_glossary_labels=frozenset({'Spindle Vibration Telemetry'}))
    assert cleaned.described_column_count == 16
    assert cleaned.described_table_count == 2
    assert 'internal legacy' in cleaned.boilerplate_ngrams
    assert 'legacy erp' in cleaned.boilerplate_ngrams
    assert 'spindle vibration' not in cleaned.boilerplate_ngrams
    c0_desc = cleaned.column_descriptions['t0', 'c_0_0']
    assert c0_desc is not None
    assert 'Internal legacy ERP staging field' not in c0_desc
    assert 'Spindle vibration telemetry' in c0_desc
    small_req = GroundingRequest(tables=[TableEvidence(table_id='only_one', table_name='only_one', columns=[ColumnEvidence(column_name=f'col_{i}', data_type='VARCHAR', catalog_description=f'{boiler} Field {i}.') for i in range(16)])], policy=_desc_det_policy())
    small_clean = clean_request_descriptions(small_req)
    assert small_clean.boilerplate_ngrams == frozenset()
    assert 'Internal legacy' in (small_clean.column_descriptions['only_one', 'col_0'] or '')

def test_http_slice_denominator_consistency_with_bundles() -> None:
    """Stoplist computed on 60-table CatalogDescriptionBundle matches slice cleaning identically."""
    boiler = 'Internal legacy ERP staging field.'
    entries: list[RawDescriptionEntry] = []
    tables: list[TableEvidence] = []
    for ti in range(60):
        tid = f't_{ti:02d}'
        cols: list[ColumnEvidence] = []
        desc = f'{boiler} Measurement alpha {ti}.' if ti < 45 else f'Distinct domain sensor {ti}.'
        entries.append(RawDescriptionEntry(source_id='s1', table_id=tid, column_name='f_001', raw_text=desc, origin='catalog_comment', origin_locator=f'{tid}.f_001'))
        cols.append(ColumnEvidence(column_name='f_001', data_type='VARCHAR', catalog_description=desc))
        tables.append(TableEvidence(table_id=tid, table_name=tid, columns=cols))
    bundle = CatalogDescriptionBundle(bundle_sha256='a' * 64, entries=entries)
    stoplist = compute_boilerplate_stoplist_from_bundles([bundle], table_names={t.table_name for t in tables})
    full_clean = clean_request_descriptions(GroundingRequest(tables=tables, policy=_desc_det_policy()))
    assert stoplist == full_clean.boilerplate_ngrams
    slice_req = GroundingRequest(tables=tables[40:], policy=_desc_det_policy())
    slice_clean = clean_request_descriptions(slice_req, precomputed_stoplist=stoplist)
    assert slice_clean.column_descriptions['t_40', 'f_001'] == full_clean.column_descriptions['t_40', 'f_001']

def test_secondary_bm25_opacity_gate_positive_phi_lex_and_vetoes() -> None:
    """Verify opacity gate, [0.52, 0.62] scaling, positive phi_lex, provenance, and vetoes."""
    assert should_run_description_recall('f_042', 0.65, enable_description_recall=True, cleaned_description='spindle vibration')
    assert not should_run_description_recall('f_042', 0.85, enable_description_recall=True, cleaned_description='spindle vibration')
    assert not should_run_description_recall('material_sku', 0.7, enable_description_recall=True, cleaned_description='unrelated')
    assert not should_run_description_recall('f_042', 0.0, enable_description_recall=False, cleaned_description='spindle vibration')
    q12 = build_description_query('the of a one two three four five six seven eight nine ten eleven twelve thirteen')
    assert len(q12.split()) == 12
    assert scale_description_score(0.34) is None
    assert scale_description_score(0.35) == pytest.approx(0.52)
    assert scale_description_score(0.64) == pytest.approx(0.62)
    assert scale_description_score(0.95) == pytest.approx(0.62)
    src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml())
    engine = ColumnGroundingEngine(src)
    req_rescue = GroundingRequest(tables=[TableEvidence(table_id='t1', table_name='equipment_telemetry', columns=[ColumnEvidence(column_name='f_042', data_type='VARCHAR', sidecar_description='High-frequency spindle vibration sensor telemetry reading.', sample_values=[f'VIB-{i}' for i in range(15)]), ColumnEvidence(column_name='f_043', data_type='VARCHAR', steward_note='High-frequency spindle vibration sensor telemetry reading.', sample_values=[f'STW-{i}' for i in range(15)])])], policy=_desc_det_policy(enable_description_recall=True))
    resp = engine.ground(req_rescue)
    by_col = {c.column_name: c for c in resp.tables[0].columns}
    c42 = by_col['f_042']
    assert c42.choices
    assert c42.choices[0].entry_id == 'urn:opendv:glossary:spindle_vibration'
    assert c42.choices[0].suggested_predicate != 'skos:exactMatch'
    lex_contrib = next((ec for ec in c42.choices[0].evidence_contributions if ec.channel == 'lex'))
    assert 0.04 <= lex_contrib.score <= 0.24
    assert lex_contrib.detail.startswith('desc_lexical_score=')
    assert 'origin=sidecar' in lex_contrib.detail
    assert by_col['f_043'].status == 'NO_MATCH'
    cand = CandidateChannelInputs(entry_id='urn:opendv:glossary:spindle_vibration', label='Spindle Vibration Telemetry', entry_kind='glossary_term', origin_kind='reference_standard', semantic_context=SemanticContext(archetype='quantity_measure'), lex_score=0.0, desc_lex_score=0.62, desc_only_rescue=True, desc_lex_detail='desc_lexical_score=0.620(raw=0.800,origin=sidecar)', surface_score=1.0, has_surface_rule=True, shape_range_score=0.9, base_anchor_score=1.0)
    ctx = ColumnCalibrationContext(column_name='spindle_vibration_telemetry', n_eff=100, has_column_surface_pattern=True, anchor_enabled=True, has_top_table_anchor=True)
    params = src.calibration_params or CalibrationParams.analytic_defaults()
    scored, _, any_veto = softmax_with_null(ctx, [cand], params)
    assert scored[0].probability >= 0.95
    assert check_fast_path_eligible(ctx, scored, params, any_hard_veto=any_veto) is False
    assert determine_suggested_predicate('spindle_vibration_telemetry', cand, scored[0].probability, 'MATCHED') == 'skos:closeMatch'

def test_posting_list_lexical_index_bit_exact_parity() -> None:
    """Posting-list LexicalIndex produces exact Decimal(28) scores & tie-break ordering."""
    items = [KnowledgeItem(entry_id='urn:test:a', label='Spindle Vibration Telemetry', entry_kind='glossary_term', definition='High-frequency spindle vibration sensor telemetry reading.', aliases=['vibration_metric']), KnowledgeItem(entry_id='urn:test:b', label='Spindle Temperature', entry_kind='glossary_term', definition='Spindle housing thermal temperature celsius reading.'), KnowledgeItem(entry_id='urn:test:c', label='Material SKU', entry_kind='glossary_term', definition='Plant material identifier.')]
    idx = LexicalIndex()
    idx.index_items(items, origin_source_id='test', origin_kind='draft_glossary')
    detailed = idx.match_detailed('spindle vibration telemetry', top_k=5)
    assert [h.entry_id for h, _, _ in detailed] == ['urn:test:a', 'urn:test:b']
    for hit, raw_bm25, _ in detailed:
        assert hit.origin_kind == 'draft_glossary'
        s_val, r_val, _ = idx.score_detail('spindle vibration telemetry', hit.entry_id)
        assert hit.raw_score == s_val
        assert raw_bm25 == r_val
        assert isinstance(raw_bm25, Decimal)

def test_containment_is_fk_precedence_and_rerank_untrusted_description() -> None:
    """Explicit FK precedence (fk_ref > containment_hints > role prefix) and untrusted_description separation."""
    fk_col = ColumnEvidence(column_name='cust_key', data_type='VARCHAR', fk_ref='customers(id)')
    containment_col = ColumnEvidence(column_name='matnr', data_type='VARCHAR')
    suppressed_col = ColumnEvidence(column_name='status_cd', data_type='VARCHAR')
    role_col = ColumnEvidence(column_name='custodian_party_id', data_type='VARCHAR')
    hints = [PkContainmentOverlap(left_source_id='src1', left_table_id='t1', left_col='matnr', right_source_id='src1', right_table_id='t2', right_col='matnr', compared_hashes=10, edge_kind='foreign_key', confidence_tier='HIGH', overlap_ratio=1.0), PkContainmentOverlap(left_source_id='src1', left_table_id='t1', left_col='status_cd', right_source_id='src1', right_table_id='t2', right_col='status_cd', compared_hashes=10, edge_kind='foreign_key', confidence_tier='LOW_SUPPRESSED', overlap_ratio=0.55)]
    assert ColumnGroundingEngine._is_fk(fk_col) is True
    assert ColumnGroundingEngine._is_fk(containment_col) is False
    assert ColumnGroundingEngine._is_fk(containment_col, containment_hints=hints) is True
    assert ColumnGroundingEngine._is_fk(suppressed_col, containment_hints=hints) is False
    assert ColumnGroundingEngine._is_fk(role_col) is True
    src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml())
    engine = ColumnGroundingEngine(src)
    req = GroundingRequest(tables=[TableEvidence(table_id='t_order', table_name='Order Details', columns=[ColumnEvidence(column_name='f_042', data_type='VARCHAR', steward_note='Trusted steward remark', sidecar_description='High-frequency spindle vibration sensor telemetry reading.')])], policy=GroundingPolicy(mode='agentic'))
    draft = engine.ground_symbolic(req)
    pkts = draft.rerank_packets['t_order']
    assert len(pkts) == 1
    assert pkts[0].table_id == 't_order'
    assert pkts[0].table_name == 'Order Details'
    assert pkts[0].steward_note == 'Trusted steward remark'
    assert pkts[0].untrusted_description == 'High-frequency spindle vibration sensor telemetry reading.'

def test_draft_glossary_quarantine_and_overlay_guard() -> None:
    """Draft glossaries keep origin_kind='draft_glossary' across lexical, surface, and OverlayKnowledgeSource."""
    draft_src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml(), approval_state='draft')
    assert draft_src.metadata.origin_kind == 'draft_glossary'
    assert draft_src.approval_state == 'draft'
    hits = draft_src.recall_by_text('spindle vibration')
    assert hits and all((h.origin_kind == 'draft_glossary' for h in hits))
    pinned_uri = 'urn:opendv:glossary:spindle_vibration'
    from opendv.grounding.structured.steward_context import profile_column_evidence
    from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, ExternalMapping, GraphAOntology
    from opendv.models.project import ConceptMemorySpec
    ont = GraphAOntology(ontology_version='1.0.0', domain_namespace='iot', concepts=[CanonicalBusinessConcept(concept_uri='urn:proj:vib', concept_name='Vibration', description='Spindle vibration concept', key_authority_tier='TIER_3_LOCAL_SCOPED', table_bindings=[ConceptTableBinding(source_id='src1', table_id='t1', col_name='vib_val')], external_mappings=[ExternalMapping(standard_uri=pinned_uri, reference_pack_id='glossary', reference_pack_sha256=draft_src.pack_sha256, mapping_type='skos:closeMatch', confidence=Decimal('0.9'))])])
    proj_src = ProjectGraphASource(ontology=ont, concept_memory=[ConceptMemorySpec(term='Spindle Vibration Telemetry', state='PINNED', concept_uri=pinned_uri)])
    overlay = OverlayKnowledgeSource(draft_src, proj_src)
    merged_hits = overlay.recall_by_text('spindle vibration')
    assert merged_hits
    assert all((h.origin_kind != 'reference_standard' for h in merged_hits))
    tctx = TableReasoningContext(table_name='eqp', anchor_hypotheses=[TableAnchorCandidate(entry_id='urn:proj:vib', label='Vibration', archetype='entity', origin_kind='project_graph_a', confidence=0.9, suggested_predicate='skos:closeMatch')])
    translated = overlay._translate_table_context(tctx)
    assert translated is not None
    assert all((a.origin_kind != 'reference_standard' for a in translated.anchor_hypotheses))
    seen_eval_origins: list[str] = []
    orig_eval = draft_src.evaluate_structured_candidates

    def _spy_eval(col, prof, candidates, *, table_context=None):
        seen_eval_origins.extend((c.origin_kind for c in candidates))
        return orig_eval(col, prof, candidates, table_context=table_context)
    draft_src.evaluate_structured_candidates = _spy_eval
    col_ev = ColumnEvidence(column_name='vib_val', data_type='VARCHAR')
    prof_ev, _ = profile_column_evidence(col_ev, TableEvidence(table_name='eqp', columns=[col_ev]))
    overlay.evaluate_structured_candidates(col_ev, prof_ev, [RecallHit(entry_id='urn:proj:vib', label='Vibration', entry_kind='glossary_term', raw_score=Decimal('0.9000'), origin_source_id='proj', origin_kind='project_graph_a')])
    assert seen_eval_origins == ['draft_glossary']

def test_glossary_hoisted_dtos_reference_validation_and_played_by_role() -> None:
    """Hoisted DTO identity, 8 MiB cap, validate_glossary_references, played_by/role, and 10 kinds."""
    assert glossary_loader.GlossaryDocument is models_ext.GlossaryDocument
    assert glossary_loader.GlossaryTermSpec is models_ext.GlossaryTermSpec
    assert MAX_GLOSSARY_BYTES == 8 * 1024 * 1024
    filler = 'x' * (2 * 1024 * 1024 + 1024)
    large_yaml = f'version: 1\nterms:\n  big_term:\n    label: Big Term\n    definition: {filler}\n'
    loaded_large = load_glossary(glossary_text=large_yaml)
    assert 'big_term' in loaded_large.document.terms
    loaded = load_glossary(glossary_text=_iot_glossary_yaml())
    warnings = validate_glossary_references(loaded.document)
    assert warnings == []
    src = GlossaryKnowledgeSource(glossary_text=_iot_glossary_yaml())
    owner = src.get_item('urn:opendv:glossary:account_owner')
    assert owner is not None
    assert owner.semantic_context.archetype == 'party_role'
    assert owner.semantic_context.played_by_uri == 'urn:opendv:glossary:customer_party'
    assert owner.semantic_context.role_uri == 'OwnerRole'
    assert owner.neighborhood_links['is_played_by'] == ['urn:opendv:glossary:customer_party']
    assert src.get_item('urn:opendv:glossary:service_contract').semantic_context.archetype == 'agreement'
    assert src.get_item('urn:opendv:glossary:created_timestamp').semantic_context.archetype == 'temporal'
    dangling = load_glossary(glossary_text='version: 1\nterms:\n  r:\n    label: R\n    definition: D\n    domain_entity: missing\n')
    with pytest.raises(OpenDVError) as exc_d:
        validate_glossary_references(dangling.document)
    assert exc_d.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
    cycle = load_glossary(glossary_text='version: 1\nterms:\n  a:\n    label: A\n    definition: A\n    parent: b\n  b:\n    label: B\n    definition: B\n    parent: a\n')
    with pytest.raises(OpenDVError) as exc_c:
        validate_glossary_references(cycle.document)
    assert exc_c.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

def test_clean_fibo_heldout_calibration_invariance() -> None:
    """M2B preserves exact held-out FIBO calibration baseline."""
    from pathlib import Path
    from scripts.calibrate_fibo_grounding import SPLIT_SEED, evaluate_full_uncached_heldout, load_benchmark, split_dev_heldout_and_folds
    benchmark_path = Path(__file__).resolve().parents[1] / 'grounding' / 'benchmarks' / 'fibo_stratified_benchmark_v1.json'
    records = load_benchmark(benchmark_path)
    _, heldout_recs, _ = split_dev_heldout_and_folds(records, seed=SPLIT_SEED, n_folds=5)
    src = FiboKnowledgeSource()
    params = src.calibration_params
    assert params is not None
    metrics = evaluate_full_uncached_heldout(heldout_recs, src, params)
    assert metrics['top1_acc'] == pytest.approx(0.9615)
    assert metrics['no_match_f1'] == pytest.approx(0.875)
    assert metrics['abstain_ECE'] == pytest.approx(0.0332)
    assert metrics['cusip_fast_path_ok'] is True
    assert metrics['starter_packs_ok'] is True

# ---------------------------------------------------------------------------
# Migrated from test_grounding_dtos_and_spi.py
# ---------------------------------------------------------------------------

def _make_shape(*, pii_suppressed: bool = False, enum_vals: list[str] | None = None) -> ColumnShapeStats:
    return ColumnShapeStats(
        profiled_non_null_count=20,
        distinct_ratio=0.1,
        observed_enum_values=enum_vals or [],
        pii_suppressed=pii_suppressed,
    )

def _make_profile(
    *,
    pii_tags: list[str] | None = None,
    pii_suppressed: bool = False,
    enum_vals: list[str] | None = None,
) -> InferredValueProfile:
    return InferredValueProfile(
        observed_sample_count=20,
        non_null_count=20,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        pii_tags=pii_tags or [],
        shape=_make_shape(pii_suppressed=pii_suppressed, enum_vals=enum_vals),
    )

def _synthetic_pack_v2_payload() -> dict[str, object]:
    base = "https://spec.edmcouncil.org/fibo/ontology"
    return {
        "metadata": {
            "pack_id": "fibo-core-v2-test",
            "pack_schema_version": "2.0.0",
            "version": "2.0.0-test",
            "modules": ["BE", "FBC", "FND", "SEC"],
        },
        "classes": {
            f"{base}/FND/AgentsAndPeople/Agents/AutonomousAgent": {
                "uri": f"{base}/FND/AgentsAndPeople/Agents/AutonomousAgent",
                "label": "Autonomous Agent",
                "definition": "An autonomous agent.",
                "module": "FND",
                "synonyms": [],
                "sub_class_of": [],
                "disjoint_with": [f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate"],
                "archetype": "entity",
            },
            f"{base}/BE/LegalEntities/LegalPersons/LegalEntity": {
                "uri": f"{base}/BE/LegalEntities/LegalPersons/LegalEntity",
                "label": "Legal Entity",
                "definition": "An entity that has legal identity and rights under law.",
                "module": "BE",
                "synonyms": ["Artificial Person", "Juridical Entity"],
                "sub_class_of": [f"{base}/FND/AgentsAndPeople/Agents/AutonomousAgent"],
                "archetype": "entity",
            },
            f"{base}/BE/LegalEntities/CorporateBodies/Corporation": {
                "uri": f"{base}/BE/LegalEntities/CorporateBodies/Corporation",
                "label": "Corporation",
                "definition": "A legal entity created under state law.",
                "module": "BE",
                "synonyms": ["Body Corporate"],
                "sub_class_of": [f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"],
                "archetype": "entity",
            },
            f"{base}/FND/Parties/Roles/ThingInRole": {
                "uri": f"{base}/FND/Parties/Roles/ThingInRole",
                "label": "Thing In Role",
                "definition": "Generic role.",
                "module": "FND",
                "synonyms": [],
                "sub_class_of": [],
                "is_played_by": [f"{base}/FND/AgentsAndPeople/Agents/AutonomousAgent"],
                "archetype": "party_role",
            },
            f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/Custodian": {
                "uri": f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/Custodian",
                "label": "Custodian",
                "definition": "A party role holding assets in custody.",
                "module": "FBC",
                "synonyms": [],
                "sub_class_of": [f"{base}/FND/Parties/Roles/ThingInRole"],
                "is_played_by": [f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"],
                "associated_properties": [
                    {
                        "property_uri": f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/holdsAccount",
                        "target_uris": [
                            f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate"
                        ],
                        "restriction_kind": "some",
                    }
                ],
                "archetype": "party_role",
            },
            f"{base}/BE/LegalEntities/LEIEntities/LegalEntityIdentifier": {
                "uri": f"{base}/BE/LegalEntities/LEIEntities/LegalEntityIdentifier",
                "label": "Legal Entity Identifier",
                "definition": "ISO 17442 global identifier for a legal entity.",
                "module": "BE",
                "synonyms": ["LEI"],
                "sub_class_of": [],
                "identified_entity_uris": [
                    f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"
                ],
                "archetype": "identifier",
            },
            f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate": {
                "uri": f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate",
                "label": "Explicit Date",
                "definition": "A specific calendar date.",
                "module": "FND",
                "synonyms": [],
                "sub_class_of": [],
                "archetype": "temporal",
            },
            f"{base}/SEC/Debt/Bonds/OldBond": {
                "uri": f"{base}/SEC/Debt/Bonds/OldBond",
                "label": "Old Bond",
                "definition": "Deprecated bond concept.",
                "module": "SEC",
                "synonyms": [],
                "sub_class_of": [],
                "deprecated": True,
                "replaced_by": f"{base}/SEC/Debt/Bonds/LegacyBond",
            },
            f"{base}/SEC/Debt/Bonds/LegacyBond": {
                "uri": f"{base}/SEC/Debt/Bonds/LegacyBond",
                "label": "Legacy Bond",
                "definition": "Intermediate deprecated bond.",
                "module": "SEC",
                "synonyms": [],
                "sub_class_of": [],
                "deprecated": True,
                "replaced_by": f"{base}/SEC/Debt/Bonds/Bond",
            },
            f"{base}/SEC/Debt/Bonds/Bond": {
                "uri": f"{base}/SEC/Debt/Bonds/Bond",
                "label": "Bond",
                "definition": "A debt security.",
                "module": "SEC",
                "synonyms": ["Debt Bond"],
                "sub_class_of": [],
                "deprecated": False,
            },
        },
        "properties": {
            f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/holdsAccount": {
                "uri": f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/holdsAccount",
                "label": "holds account",
                "definition": "Links a custodian to an account or date.",
                "module": "FBC",
                "property_type": "ObjectProperty",
                "sub_property_of": [f"{base}/FND/Relations/Relations/has"],
                "inverse_of": [f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/isHeldBy"],
            },
            f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/isHeldBy": {
                "uri": f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/isHeldBy",
                "label": "is held by",
                "definition": "Inverse of holds account.",
                "module": "FBC",
                "property_type": "ObjectProperty",
                "sub_property_of": [],
                "inverse_of": [],
            },
            f"{base}/FND/Relations/Relations/has": {
                "uri": f"{base}/FND/Relations/Relations/has",
                "label": "has",
                "definition": "Top-level relation property.",
                "module": "FND",
                "property_type": "ObjectProperty",
                "sub_property_of": [],
            },
        },
        "individuals": {
            f"{base}/IND/InterestRates/SOFR": {
                "uri": f"{base}/IND/InterestRates/SOFR",
                "label": "Secured Overnight Financing Rate",
                "module": "IND",
                "aliases": ["SOFR"],
                "types": [f"{base}/SEC/Debt/Bonds/Bond"],
                "deprecated": False,
            }
        },
    }

def test_map_sql_to_portable_type_relocation_and_canonical_passthrough() -> None:
    assert map_sql_to_portable_type is verifier_map_sql
    assert map_sql_to_portable_type is l1_map_sql

    canonical_cases = [
        ("FIXED_BINARY_32", "FIXED_BINARY_32"),
        ("UTF8_STRING", "UTF8_STRING"),
        ("INT32", "INT32"),
        ("int32 ", "INT32"),
        ("INT64", "INT64"),
        ("DATE32", "DATE32"),
        (" date32", "DATE32"),
        ("TIMESTAMP_UTC_US", "TIMESTAMP_UTC_US"),
        ("BOOLEAN", "BOOLEAN"),
        ("JSON_DOCUMENT", "JSON_DOCUMENT"),
    ]
    for raw, expected in canonical_cases:
        assert map_sql_to_portable_type(raw) == expected

    assert map_sql_to_portable_type("DECIMAL") == DecimalType(precision=38, scale=10)
    assert map_sql_to_portable_type("NUMERIC") == DecimalType(precision=38, scale=10)
    assert map_sql_to_portable_type("DECIMAL(12, 4)") == DecimalType(precision=12, scale=4)
    assert map_sql_to_portable_type("DOUBLE") == DecimalType(precision=38, scale=10)
    assert map_sql_to_portable_type("FLOAT4") == DecimalType(precision=38, scale=10)
    assert map_sql_to_portable_type("VARCHAR(255)") == "UTF8_STRING"

def test_column_shape_stats_and_profile_validation() -> None:
    stats = ColumnShapeStats(
        profiled_non_null_count=100,
        distinct_ratio=0.05,
        length_min=3,
        length_max=3,
        looks_like_enum=True,
        observed_enum_values=["USD", "EUR"],
        surrogate_kind="none",
        structural_patterns={"iso_4217_ccy": 1.0},
        detected_sentinels=["N/A"],
        pii_suppressed=False,
    )
    prof = ColumnProfile(
        col_name="currency_code",
        sql_type="VARCHAR(3)",
        nullable=False,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=2,
        shape_stats=stats,
    )
    round_trip = ColumnProfile.model_validate_json(prof.model_dump_json())
    assert round_trip == prof

    with pytest.raises(ValidationError):
        ColumnShapeStats(
            profiled_non_null_count=10,
            distinct_ratio=0.5,
            extra_field="forbidden",  # type: ignore[call-arg]
        )

    for bad_kwargs in (
        {"length_min": 4},
        {"length_max": 10},
        {"numeric_min": 1.0},
        {"numeric_max": 99.0},
        {"observed_enum_values": ["USD"]},
    ):
        with pytest.raises(ValidationError):
            ColumnShapeStats(
                profiled_non_null_count=10,
                distinct_ratio=0.5,
                pii_suppressed=True,
                **bad_kwargs,  # type: ignore[arg-type]
            )

    for bad_bounds in (
        {"distinct_ratio": float("nan")},
        {"distinct_ratio": float("inf")},
        {"length_min": -1},
        {"length_max": -1},
        {"length_min": 5, "length_max": 2},
        {"numeric_min": float("nan")},
        {"numeric_max": float("inf")},
        {"numeric_min": 10.0, "numeric_max": 2.0},
        {"structural_patterns": {"cusip": float("nan")}},
        {"structural_patterns": {"cusip": -0.1}},
        {"structural_patterns": {"cusip": 1.1}},
    ):
        kwargs: dict[str, object] = {"profiled_non_null_count": 10, "distinct_ratio": 0.5}
        kwargs.update(bad_bounds)
        with pytest.raises(ValidationError):
            ColumnShapeStats(**kwargs)  # type: ignore[arg-type]

def test_grounding_receipt_and_sqlite_persistence(tmp_path: Path) -> None:
    assert ArtifactKind.GROUNDING_RECEIPT == "core.grounding_receipt"
    assert ArtifactKind.GROUNDING_RECEIPT in set(ArtifactKind)

    col_receipt = GroundingReceipt(
        target_kind="column",
        table_id="src1::holdings",
        source_column="cusip",
        schema_fingerprint="a" * 64,
        standard_uri="https://spec.edmcouncil.org/fibo/ontology/SEC/Cusip",
        reference_pack_id="fibo-core",
        reference_pack_sha256="b" * 64,
        confidence=Decimal("0.9850"),
        mapping_type="skos:exactMatch",
    )
    assert col_receipt.receipt_id.startswith("grnd_")
    assert col_receipt.provenance == "server_verified"

    anchor_receipt = GroundingReceipt(
        target_kind="table_anchor",
        table_id="src1::holdings",
        source_column=None,
        schema_fingerprint="a" * 64,
        standard_uri="https://spec.edmcouncil.org/fibo/ontology/SEC/Holding",
        reference_pack_id="fibo-core",
        reference_pack_sha256="b" * 64,
        confidence=Decimal("0.8800"),
        mapping_type="skos:closeMatch",
        table_anchor_uri="https://spec.edmcouncil.org/fibo/ontology/SEC/Holding",
    )
    assert anchor_receipt.source_column is None

    with pytest.raises(ValidationError):
        GroundingReceipt(
            target_kind="column",
            table_id="src1::holdings",
            source_column="   ",
            schema_fingerprint="a" * 64,
            standard_uri="urn:x",
            reference_pack_id="fibo-core",
            reference_pack_sha256="b" * 64,
            confidence=Decimal("0.9000"),
            mapping_type="skos:exactMatch",
        )

    with pytest.raises(ValidationError):
        GroundingReceipt(
            target_kind="table_anchor",
            table_id="src1::holdings",
            source_column="cusip",
            schema_fingerprint="a" * 64,
            standard_uri="urn:x",
            reference_pack_id="fibo-core",
            reference_pack_sha256="b" * 64,
            confidence=Decimal("0.9000"),
            mapping_type="skos:exactMatch",
        )

    opendv_home = tmp_path / "ws" / ".opendv"
    psvc = ProjectService(SqliteProjectStore(opendv_home), SqliteRuntimeStore(opendv_home))
    psvc.init_project("proj-gnd-01", "asset_management", ProjectSettingsSnapshot())
    rcpt_payload = col_receipt.model_dump(mode="json")
    psvc.commit_changeset(
        ProjectChangeSet(
            project_id="proj-gnd-01",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id=col_receipt.receipt_id,
                    kind=ArtifactKind.GROUNDING_RECEIPT,
                    key=col_receipt.receipt_id,
                    run_id="run-1",
                    content_sha256=sha256_jcs(rcpt_payload),
                    payload=rcpt_payload,
                    metadata=RevisionMetadata(actor="system", reason="test grounding receipt"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )
    rows = psvc.list_artifacts(
        "proj-gnd-01", kind=ArtifactKind.GROUNDING_RECEIPT, include_payload=True
    ).items
    assert len(rows) == 1
    restored = GroundingReceipt.model_validate(rows[0].payload)
    assert restored == col_receipt

def test_ontology_optional_fields_and_m1_delta_count() -> None:
    attr = ConceptAttribute(
        name="maturity_date",
        logical_type="DATE32",
        sql_type_hint="DATE",
        nullable=True,
        is_business_key=False,
        is_pii=False,
    )
    assert attr.standard_property_uri is None

    mapping = ExternalMapping(
        standard_uri="urn:fibo:Bond",
        reference_pack_id="fibo-core",
        reference_pack_sha256="a" * 64,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.9500"),
    )
    assert mapping.grounding_receipt_id is None

    rel = OntologyRelationship(
        relationship_uri="urn:rel:custodian",
        relationship_name="custodian",
        source_concept_uri="urn:c:Fund",
        target_concept_uri="urn:c:LegalEntity",
        cardinality="MANY_TO_ONE",
        target_link="lnk_fund_custodian",
        grain_semantics="fund-custodian",
        description="Custodian link",
    )
    assert rel.standard_property_uri is None
    assert rel.link_attributes == []

    enum = OntologyEnumeration(
        enum_uri="urn:enum:ccy",
        enumeration_name="Currency",
        target_reference_table="ref_currency",
        codes={"USD": "US Dollar"},
        description="Currencies",
    )
    assert enum.standard_uri is None

    assert len(AGENT_ADDITIVE_OPS) == 16
    assert len(HUMAN_ONLY_OPS) == 19
    assert len(SERVER_ONLY_OPS) == 1
    assert len(AGENT_ADDITIVE_OPS) + len(HUMAN_ONLY_OPS) + len(SERVER_ONLY_OPS) == 36
    assert "UpdateRelationshipMetadata" in HUMAN_ONLY_OPS
    assert "UpdateEnumerationMetadata" in HUMAN_ONLY_OPS

def test_public_and_spi_grounding_dtos_and_exports() -> None:
    for pub_name in (
        "OntologyGroundReq",
        "GroundingRequest",
        "GroundingResponse",
        "FiboSyncReq",
        "FiboSyncResp",
    ):
        assert hasattr(models_pkg, pub_name)

    for spi_name in (
        "CalibrationParams",
        "KnowledgeSourceMetadata",
        "KnowledgeItem",
        "RecallHit",
        "TableReasoningContext",
        "BackendReasoningResult",
        "RerankCandidateSummary",
        "RerankColumnPacket",
        "TableRerankAssignment",
        "TableRerankResult",
    ):
        assert not hasattr(models_pkg, spi_name)

    cal = CalibrationParams.analytic_defaults()
    assert cal.calibration_mode == "analytic_logit_normal"
    assert cal.T == 1.0
    assert cal.matched_min_lower_bound == 0.45
    assert cal.max_effective_sample_count == 200

    with pytest.raises(ValidationError):
        GroundingPolicy(mode="deterministic_only", skip_reason="   ")
    with pytest.raises(ValidationError):
        GroundingPolicy(mode="agentic", skip_reason="not allowed")

    t1 = TableEvidence(table_name="trades", columns=[ColumnEvidence(column_name="id", data_type="INT")])
    t2 = TableEvidence(table_name="trades", columns=[ColumnEvidence(column_name="id", data_type="INT")])
    with pytest.raises(ValidationError):
        GroundingRequest(tables=[t1, t2])
    with pytest.raises(ValidationError):
        GroundingRequest(tables=[t1], max_tables=1) if False else GroundingRequest(
            tables=[
                TableEvidence(table_name="a", columns=[]),
                TableEvidence(table_name="b", columns=[]),
            ],
            max_tables=1,
        )
    with pytest.raises(ValidationError):
        GroundingRequest(
            tables=[
                TableEvidence(
                    table_name="a",
                    columns=[
                        ColumnEvidence(column_name="c1", data_type="INT"),
                        ColumnEvidence(column_name="c2", data_type="INT"),
                    ],
                )
            ],
            max_columns=1,
        )

    # OntologyGroundReq XOR, glossary_path iff glossary, policy override/conflict
    req_with_default_policy = GroundingRequest(tables=[t1])
    det_policy = GroundingPolicy(mode="deterministic_only", skip_reason="offline test")
    og_override = OntologyGroundReq(request=req_with_default_policy, policy=det_policy)
    assert og_override.request is not None
    assert og_override.request.policy == det_policy

    req_with_explicit_policy = GroundingRequest(
        tables=[t1],
        policy=GroundingPolicy(mode="agentic"),
    )
    with pytest.raises(ValidationError):
        OntologyGroundReq(request=req_with_explicit_policy, policy=det_policy)

    with pytest.raises(ValidationError):
        OntologyGroundReq(request=req_with_default_policy, project_id="proj-1")
    with pytest.raises(ValidationError):
        OntologyGroundReq(project_id="proj-1", knowledge_source="glossary", glossary_path="  ")
    with pytest.raises(ValidationError):
        OntologyGroundReq(project_id="proj-1", knowledge_source="fibo", glossary_path="g.yaml")

    # PII consistency & CI bounds & ROUND_HALF_UP quantization
    with pytest.raises(ValidationError):
        _make_profile(pii_tags=["EMAIL"], pii_suppressed=False)
    with pytest.raises(ValidationError):
        ConfidenceInterval(
            point=0.7, lower=0.8, upper=0.9, level=0.9, calibration_mode="analytic_logit_normal"
        )
    with pytest.raises(ValidationError):
        ConfidenceInterval(
            point=0.7, lower=0.5, upper=0.9, level=1.0, calibration_mode="analytic_logit_normal"
        )

    ci = ConfidenceInterval(
        point=0.65005,
        lower=0.5,
        upper=0.8,
        level=0.9,
        calibration_mode="analytic_logit_normal",
    )
    cand = CandidateMapping(
        rank=1,
        entry_id="urn:x",
        label="X",
        entry_kind="class",
        origin_kind="reference_standard",
        confidence=ci,
        suggested_predicate="skos:exactMatch",
        semantic_context=SemanticContext(),
    )
    assert cand.to_quantized_confidence() == Decimal("0.6501")  # ROUND_HALF_UP

    anchor = TableAnchorCandidate(
        entry_id="urn:x",
        label="X",
        archetype="entity",
        origin_kind="reference_standard",
        confidence=0.65005,
        suggested_predicate="skos:exactMatch",
    )
    assert anchor.to_quantized_confidence() == Decimal("0.6501")

    # RerankColumnPacket <= 15 & empty observed_enum_values
    summaries = [
        RerankCandidateSummary(
            index=i,
            label=f"C{i}",
            entry_kind="class",
            definition="def",
            prior_score=0.5,
        )
        for i in range(16)
    ]
    with pytest.raises(ValidationError):
        RerankColumnPacket(
            column_name="c",
            data_type="VARCHAR",
            inferred_value_profile=_make_profile(),
            candidates=summaries,
        )
    safe_enum_pkt = RerankColumnPacket(
        column_name="c",
        data_type="VARCHAR",
        inferred_value_profile=_make_profile(enum_vals=["USD"]),
        candidates=summaries[:1],
    )
    assert safe_enum_pkt.inferred_value_profile.shape.observed_enum_values == ["USD"]
    with pytest.raises(ValidationError):
        RerankColumnPacket(
            column_name="c",
            data_type="VARCHAR",
            inferred_value_profile=_make_profile(enum_vals=["USD"]),
            pii_tags=["EMAIL"],
            candidates=summaries[:1],
        )
    with pytest.raises(ValidationError):
        RerankColumnPacket(
            column_name="c",
            data_type="VARCHAR",
            inferred_value_profile=_make_profile(enum_vals=["alice@example.com"]),
            candidates=summaries[:1],
        )

    # TableRerankAssignment abstain/index XOR, bounds & rescue term <= 64 chars
    with pytest.raises(ValidationError):
        TableRerankAssignment(column_name="c", abstain=True, selected_index=0, confidence=0.5)
    with pytest.raises(ValidationError):
        TableRerankAssignment(column_name="c", abstain=False, selected_index=None, confidence=0.5)
    with pytest.raises(ValidationError):
        TableRerankAssignment(column_name="c", abstain=False, selected_index=-1, confidence=0.5)
    with pytest.raises(ValidationError):
        TableRerankAssignment(
            column_name="c", abstain=False, selected_index=0, confidence=float("nan")
        )
    with pytest.raises(ValidationError):
        TableRerankAssignment(
            column_name="c", abstain=False, selected_index=0, confidence=float("inf")
        )
    with pytest.raises(ValidationError):
        TableRerankAssignment(
            column_name="c",
            abstain=True,
            confidence=0.5,
            suggested_search_terms=["x" * 65],
        )

    # Smoke instantiate remaining DTOs to confirm StrictModel extra="forbid"
    _ = ColumnPair(kind="amount_currency", columns=["amt", "ccy"])
    _ = GroundingResponse(
        knowledge_source_id="fibo",
        knowledge_source_version="2.0.0",
        knowledge_source_sha256="a" * 64,
        engine_version="2.0.0",
        mode_used="deterministic_only",
        skip_reason="test",
        tables=[
            TableGroundingResult(
                table_name="t",
                columns=[
                    ColumnGroundingResult(
                        table_name="t",
                        column_name="c",
                        status="NO_MATCH",
                        no_match_probability=0.9,
                        no_match_category="out_of_vocabulary_domain",
                        steward_summary="No match",
                        inferred_value_profile=_make_profile(),
                        execution_mode_used="deterministic_only",
                        selection_rule_applied="no_match",
                    )
                ],
            )
        ],
    )
    _ = FiboSyncReq(pack_file="pack.json", tag="2026Q1")
    _ = FiboSyncResp(
        drift_report=FiboProjectDriftReport(
            project_id="p1",
            pack_sha256_orig=None,
            pack_sha256_new="c" * 64,
            items=[
                FiboDriftItem(
                    tier="deprecated_with_replacement",
                    target_kind="concept",
                    target_id="urn:c1",
                    old_standard_uri="urn:old",
                    replacement_uri="urn:new",
                    detail="replaced",
                )
            ],
        )
    )
    _ = TableRerankResult(
        assignments=[TableRerankAssignment(column_name="c", selected_index=0, confidence=0.8)]
    )

def test_knowledge_source_protocol_conformance_and_sync_signatures() -> None:
    class _StubKnowledgeSource:
        @property
        def metadata(self) -> KnowledgeSourceMetadata:
            return KnowledgeSourceMetadata(
                source_id="stub",
                version="1.0",
                sha256="0" * 64,
                anchor_entry_kinds=frozenset({"class"}),
                origin_kind="reference_standard",
            )

        @property
        def calibration_params(self) -> CalibrationParams | None:
            return None

        def expand_query_terms(
            self,
            tokens: Sequence[str],
            *,
            context_text: str | None = None,
        ) -> list[str]:
            _ = context_text
            return list(tokens)

        def recall_by_text(
            self,
            query: str,
            *,
            entry_kinds: AbstractSet[str] | None = None,
            top_k: int = 25,
        ) -> list[RecallHit]:
            _ = (query, entry_kinds, top_k)
            return []

        def match_values_or_mentions(
            self,
            surface_forms: Sequence[str],
            *,
            pii_tags: Sequence[str] = (),
            context_hint: str | None = None,
            structural_patterns: Mapping[str, float] | None = None,
        ) -> list[RecallHit]:
            _ = (surface_forms, pii_tags, context_hint, structural_patterns)
            return []

        def get_item(self, entry_id: str) -> KnowledgeItem | None:
            _ = entry_id
            return None

        def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
            _ = (entry_id, max_depth)
            return []

        def evaluate_structured_candidates(
            self,
            column: ColumnEvidence,
            profile: InferredValueProfile,
            candidates: Sequence[RecallHit],
            *,
            table_context: TableReasoningContext | None = None,
        ) -> list[BackendReasoningResult]:
            _ = (column, profile, candidates, table_context)
            return []

        def score(self, query: str, entry_id: str) -> Decimal:
            _ = (query, entry_id)
            return Decimal("0.0000")

        def vocabulary_terms(self) -> tuple[str, ...]:
            return ()

    stub = _StubKnowledgeSource()
    assert isinstance(stub, KnowledgeSource)

    for method_name in (
        "expand_query_terms",
        "recall_by_text",
        "match_values_or_mentions",
        "get_item",
        "get_ancestors",
        "evaluate_structured_candidates",
        "score",
        "vocabulary_terms",
    ):
        fn = getattr(KnowledgeSource, method_name)
        assert not inspect.iscoroutinefunction(fn), f"{method_name} must be synchronous"

def test_lexical_index_bm25_parity_class_scoped_idf_and_sec_guard() -> None:
    cfg = load_lexical_matcher_config(REPO_ROOT / "schemas" / "v2" / "matchers" / "bm25_fibo_v1.json")
    assert cfg.matcher_id == "bm25_fibo_v1"

    vectors = json.loads((REPO_ROOT / "vectors" / "bm25.json").read_text(encoding="utf-8"))
    idx = LexicalIndex(acronyms=FINANCIAL_ACRONYMS)

    for vec in vectors["tokenization_vectors"]:
        assert idx.tokenize(vec["input"]) == vec["expected_tokens"], vec["description"]

    for vec in vectors["quantization_boundary_vectors"]:
        q = idx.quantize_score(Decimal(vec["raw_normalized_decimal"]))
        assert float(q) == pytest.approx(vec["expected_quantized"]), vec["description"]
        assert idx.is_grounded_score(q) is vec["is_grounded"]

    for vec in vectors["hit_gate_vectors"]:
        capped = idx.apply_hit_gate(
            Decimal(vec["definition_match_raw"]),
            has_name_or_syn_hit=bool(vec["has_name_hit"] or vec["has_synonym_hit"]),
        )
        assert float(capped) == pytest.approx(vec["expected_capped"]), vec["description"]
        assert idx.is_grounded_score(capped) is vec["is_grounded"]

    for vec in vectors["scoring_vectors"]:
        items = [
            KnowledgeItem(
                entry_id=c["concept_uri"],
                label=c["concept_name"],
                entry_kind="class",
                definition=c["definition"],
                aliases=c["synonyms"],
            )
            for c in vec["corpus"]
        ]
        vec_idx = LexicalIndex(acronyms=FINANCIAL_ACRONYMS)
        vec_idx.index_items(items)
        hits = vec_idx.match(vec["query"], top_k=5)
        target_hit = next(h for h in hits if h.entry_id == vec["target_uri"])
        assert float(target_hit.raw_score) == pytest.approx(vec["expected_normalized_score"])
        assert vec_idx.is_grounded_score(target_hit.raw_score) is vec["is_grounded"]

    # Class-scoped IDF invariance when properties/individuals are added
    class_items = [
        KnowledgeItem(
            entry_id="urn:c:1",
            label="Rate Benchmark",
            entry_kind="class",
            definition="Benchmark rate for financial instruments.",
        ),
        KnowledgeItem(
            entry_id="urn:c:2",
            label="Legal Entity",
            entry_kind="class",
            definition="Entity recognized by law.",
        ),
    ]
    extra_items = [
        KnowledgeItem(
            entry_id=f"urn:p:{i}",
            label="has rate",
            entry_kind="datatype_property",
            definition="rate property",
        )
        for i in range(10)
    ]
    idx_classes_only = LexicalIndex(acronyms=FINANCIAL_ACRONYMS)
    idx_classes_only.index_items(class_items)
    idx_mixed = LexicalIndex(acronyms=FINANCIAL_ACRONYMS)
    idx_mixed.index_items([*class_items, *extra_items])
    assert idx_classes_only.score("rate", "urn:c:1") == idx_mixed.score("rate", "urn:c:1")

    # Conditional "sec" acronym guard (explicitly opted into via FIBO_CONDITIONAL_ACRONYMS)
    from opendv.grounding.providers.fibo.acronyms import FIBO_CONDITIONAL_ACRONYMS

    assert LexicalIndex().tokenize("SEC filing") == ["sec", "filing"]
    cond_idx = LexicalIndex(
        acronyms=FINANCIAL_ACRONYMS,
        conditional_acronyms=FIBO_CONDITIONAL_ACRONYMS,
    )
    assert cond_idx.tokenize("SEC filing") == [
        "securities",
        "and",
        "exchange",
        "commission",
        "filing",
    ]
    assert cond_idx.tokenize("sec", context_tokens={"13f"}) == [
        "securities",
        "and",
        "exchange",
        "commission",
    ]
    assert cond_idx.tokenize("sec") == ["sec"]
    assert cond_idx.tokenize("sec", context_tokens={"13f", "sector"}) == ["sec"]
    assert cond_idx.tokenize("sec 13f seconds") == ["sec", "13f", "seconds"]
    assert cond_idx.tokenize("sec filing security_id") == ["sec", "filing", "security", "id"]

def test_fibo_pack_v2_loader_closure_and_query_adapter(tmp_path: Path) -> None:
    payload = _synthetic_pack_v2_payload()
    raw_bytes = json.dumps(payload).encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()

    # Path and bytes loading + mutual exclusion + filename digest check
    pack_file = tmp_path / f"fibo-test-{digest[:8]}.json"
    pack_file.write_bytes(raw_bytes)

    loader_path = FiboReferenceOntologyLoader(pack_path=pack_file, expected_sha256=digest)
    loader_bytes = FiboReferenceOntologyLoader.from_bytes(raw_bytes, expected_sha256=digest)
    assert loader_path.pack_sha256 == digest
    assert loader_bytes.pack_sha256 == digest
    assert loader_bytes.pack_path is None
    assert loader_bytes.individual_count == 1
    assert loader_bytes.integrity_verified is True

    with pytest.raises(OpenDVError) as both_exc:
        FiboReferenceOntologyLoader(pack_path=pack_file, pack_bytes=raw_bytes)
    assert both_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    bad_name_file = tmp_path / "fibo-test-00000000.json"
    bad_name_file.write_bytes(raw_bytes)
    with pytest.raises(ReferenceOntologyCorruptError):
        FiboReferenceOntologyLoader(pack_path=bad_name_file, verify_integrity=True)

    # M1.1 baseline-digests fallback for get_bundled_fibo_pack_sha256
    bundled_sha = get_bundled_fibo_pack_sha256()
    assert len(bundled_sha) == 64

    # Derived indexes: restrictions, symmetric inverse_of, ancestor-closed disjointness, replaces_uris
    base = "https://spec.edmcouncil.org/fibo/ontology"
    holds_uri = f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/holdsAccount"
    held_by_uri = f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/isHeldBy"
    custodian_uri = f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/Custodian"
    date_uri = f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate"
    corp_uri = f"{base}/BE/LegalEntities/CorporateBodies/Corporation"
    agent_uri = f"{base}/FND/AgentsAndPeople/Agents/AutonomousAgent"
    le_uri = f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"
    bond_uri = f"{base}/SEC/Debt/Bonds/Bond"
    old_bond_uri = f"{base}/SEC/Debt/Bonds/OldBond"
    legacy_bond_uri = f"{base}/SEC/Debt/Bonds/LegacyBond"

    assert custodian_uri in loader_bytes.get_restriction_domains(holds_uri)
    assert date_uri in loader_bytes.get_restriction_ranges(holds_uri)
    assert held_by_uri in loader_bytes.get_inverse_properties(holds_uri)
    assert holds_uri in loader_bytes.get_inverse_properties(held_by_uri)
    assert loader_bytes.are_disjoint(corp_uri, date_uri) is True
    assert loader_bytes.are_disjoint(corp_uri, le_uri) is False
    assert loader_bytes.get_replaces_uris(bond_uri) == sorted([old_bond_uri, legacy_bond_uri])

    bond_lookup = loader_bytes.lookup_by_uri(bond_uri)
    assert bond_lookup is not None
    assert bond_lookup["replaces_uris"] == sorted([old_bond_uri, legacy_bond_uri])

    # Taxonomic vs role-player separation and minimal taxonomic leaf reduction
    resolver = SubclassClosureResolver(loader_bytes)
    tax_matches = resolver.resolve(custodian_uri, Decimal("0.8500"))
    assert [m.uri for m in tax_matches] == [f"{base}/FND/Parties/Roles/ThingInRole"]
    assert resolver.resolve_role_players(custodian_uri) == [le_uri]
    assert resolver.resolve_role_players(custodian_uri, reduce_leaves=False) == [
        le_uri,
        agent_uri,
    ]
    assert resolver.resolve_identified_entities(
        f"{base}/BE/LegalEntities/LEIEntities/LegalEntityIdentifier"
    ) == [le_uri]
    assert resolver.resolve_property_closure(holds_uri) == [
        f"{base}/FND/Relations/Relations/has"
    ]
    assert minimal_taxonomic_leaves(
        [agent_uri, corp_uri],
        lambda u: loader_bytes.derived_indexes.ancestors_with_self.get(u, {u}),
    ) == [corp_uri]

    # FiboPackQueryAdapter hides deprecated=True and rejects unverified loader when required
    adapter = FiboPackQueryAdapter(loader=loader_bytes)
    assert adapter.pack_sha256 == digest
    assert adapter.lookup_concept(bond_uri) is not None
    assert adapter.score("Legal Entity", le_uri) == Decimal("1.0000")

    from opendv.models.wire_dtos_discovery import FiboQueryReq

    resp = adapter.query(FiboQueryReq(query="Bond", top_k=5))
    assert [m.concept_uri for m in resp.matches] == [bond_uri]
    assert resp.matches[0].suggested_path == "PATH_A1"

    unverified = FiboReferenceOntologyLoader.from_bytes(raw_bytes, verify_integrity=False)
    with pytest.raises(ReferenceOntologyCorruptError):
        FiboPackQueryAdapter(loader=unverified, verify_integrity=True)

def test_table_rerank_result_json_schema_conditional_invariant() -> None:
    import jsonschema

    schema = TableRerankResult.model_json_schema()
    compact = json.dumps(schema, separators=(",", ":"))
    assert len(compact) <= 4096
    assert "discriminator" not in compact
    assert "oneOf" not in compact
    assert "TableRerankAssignment" not in schema["$defs"]
    assert schema["properties"]["assignments"]["items"] == {
        "anyOf": [
            {"$ref": "#/$defs/SelectedTableRerankAssignment"},
            {"$ref": "#/$defs/AbstainedTableRerankAssignment"},
        ]
    }
    for def_name, expected_const in (
        ("SelectedTableRerankAssignment", False),
        ("AbstainedTableRerankAssignment", True),
    ):
        defn = schema["$defs"][def_name]
        assert defn["additionalProperties"] is False
        assert defn["required"] == ["column_name", "selected_index", "abstain", "confidence"]
        assert defn["properties"]["abstain"]["const"] is expected_const

    # Valid selected, abstained, and empty list payloads pass jsonschema validation
    jsonschema.validate(
        {
            "assignments": [
                {
                    "column_name": "cusip",
                    "selected_index": 0,
                    "abstain": False,
                    "confidence": 0.91,
                    "suggested_predicate_hint": "exact",
                    "suggested_search_terms": [],
                    "rationale": "Exact match.",
                },
                {
                    "column_name": "unknown_col",
                    "selected_index": None,
                    "abstain": True,
                    "confidence": 0.2,
                    "suggested_search_terms": ["bond term"],
                    "rationale": "Abstained.",
                },
            ]
        },
        schema,
    )
    jsonschema.validate({"assignments": []}, schema)

    # Invalid combinations & missing/extra properties fail jsonschema validation
    invalid_items: list[dict[str, object]] = [
        {"column_name": "c", "selected_index": None, "abstain": False, "confidence": 0.8},
        {"column_name": "c", "selected_index": 0, "abstain": True, "confidence": 0.8},
        {"column_name": "c", "selected_index": 0, "confidence": 0.8},
        {"column_name": "c", "abstain": False, "confidence": 0.8},
        {"column_name": "c", "selected_index": -1, "abstain": False, "confidence": 0.8},
        {
            "column_name": "c",
            "selected_index": 0,
            "abstain": False,
            "confidence": 0.8,
            "extra_key": 1,
        },
    ]
    for bad_item in invalid_items:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"assignments": [bad_item]}, schema)

    # Python constructor defaults and empty TableRerankResult remain intact
    sel_default = TableRerankAssignment(column_name="c", selected_index=0, confidence=0.8)
    assert sel_default.abstain is False
    abs_default = TableRerankAssignment(column_name="c", abstain=True, confidence=0.5)
    assert abs_default.selected_index is None
    assert TableRerankResult(assignments=[]).assignments == []

def test_phase1_pii_spans_and_module1b_dtos() -> None:
    """Verify Layer-1 _pii_spans relocation, Document* DTOs, GroundingReceipt & ProjectGlossarySpec."""
    from opendv.grounding.kernel.pii_core import (
        find_pii_spans as kernel_find_pii_spans,
    )
    from opendv.grounding.kernel.pii_core import (
        find_pipe_table_aba_spans as kernel_pipe_aba,
    )
    from opendv.models._pii_spans import find_pii_spans
    from opendv.models.diagnostics import DocumentCitationRef
    from opendv.models.grounding import (
        DocumentGroundingResult,
        DocumentMentionGroundingResult,
        DocumentTableGroundingResult,
    )
    from opendv.models.grounding_spi import DocumentCalibrationParams, DocumentGroundingInput
    from opendv.models.project import ProjectGlossarySpec, ProjectSettingsPatchReq, StagedCandidateSpec
    from opendv.parsing.redaction import find_pii_spans as redaction_find_pii_spans

    assert kernel_find_pii_spans is find_pii_spans
    assert redaction_find_pii_spans is find_pii_spans
    assert callable(kernel_pipe_aba)

    # include_redacted_leaks stays False by default for redaction alignment compatibility
    masked = "Customer <MASKED_PII> id [REDACTED_SSN] email a@example.com"
    default_spans = find_pii_spans(masked)
    leak_spans = find_pii_spans(masked, include_redacted_leaks=True)
    assert len(leak_spans) > len(default_spans)

    # Exports boundary: DocumentGroundingResult + ProjectGlossarySpec public; calibration/input internal
    assert hasattr(models_pkg, "DocumentGroundingResult")
    assert hasattr(models_pkg, "ProjectGlossarySpec")
    assert not hasattr(models_pkg, "DocumentCalibrationParams")
    assert not hasattr(models_pkg, "DocumentGroundingInput")

    cal = DocumentCalibrationParams()
    assert cal.w_lex == 0.65 and cal.max_mentions_per_doc == 200
    with pytest.raises(ValidationError):
        DocumentGroundingInput(doc_id="d1", filename="doc.pdf", parsed_ir=None)
    absent = DocumentGroundingInput(
        doc_id="d1", filename="doc.pdf", parsed_ir=None, metadata_only_binary_absent=True
    )
    assert absent.metadata_only_binary_absent is True

    # Symmetric GroundingReceipt validation for tabular vs document targets
    with pytest.raises(ValidationError):
        GroundingReceipt(
            target_kind="column",
            table_id="t1",
            source_column="c1",
            schema_fingerprint="a" * 64,
            standard_uri="urn:x",
            reference_pack_id="fibo-core",
            reference_pack_sha256="   ",
            confidence=Decimal("0.9000"),
            mapping_type="skos:exactMatch",
        )
    with pytest.raises(ValidationError):
        GroundingReceipt(
            target_kind="column",
            table_id="t1",
            source_column="c1",
            schema_fingerprint="a" * 64,
            doc_id="d1",
            standard_uri="urn:x",
            reference_pack_id="fibo-core",
            reference_pack_sha256="b" * 64,
            confidence=Decimal("0.9000"),
            mapping_type="skos:exactMatch",
        )
    doc_rcpt = GroundingReceipt(
        target_kind="document_concept",
        doc_id="doc-1",
        doc_sha256="c" * 64,
        page_number=1,
        standard_uri="urn:opendv:glossary:MarginCall",
        reference_pack_id="glossary",
        reference_pack_sha256="d" * 64,
        confidence=Decimal("0.8800"),
        mapping_type="skos:closeMatch",
    )
    assert doc_rcpt.table_id is None
    with pytest.raises(ValidationError):
        GroundingReceipt(
            target_kind="document_table",
            doc_id="doc-1",
            doc_sha256="c" * 64,
            page_number=1,
            table_anchor_uri="urn:bad",
            standard_uri="urn:x",
            reference_pack_id="glossary",
            reference_pack_sha256="d" * 64,
            confidence=Decimal("0.8800"),
            mapping_type="skos:closeMatch",
        )

    # OntologyGroundReq doc_paths + glossary inference + mutually exclusive project_id
    doc_req = OntologyGroundReq(doc_paths=["policy.md"], glossary_path="g.yaml")
    assert doc_req.knowledge_source == "glossary"
    with pytest.raises(ValidationError):
        OntologyGroundReq(doc_paths=["   "])
    with pytest.raises(ValidationError):
        OntologyGroundReq(project_id="p1", doc_paths=["policy.md"])
    with pytest.raises(ValidationError):
        OntologyGroundReq()
    with pytest.raises(ValidationError):
        OntologyGroundReq(doc_paths=["policy.md"], knowledge_source="fibo", glossary_path="g.yaml")

    cit = DocumentCitationRef(
        doc_id="doc-1",
        page_number=1,
        char_start=0,
        char_end=10,
        verbatim_quote="Margin call",
        occurrence=1,
        content_sha256="e" * 64,
    )
    doc_res = DocumentGroundingResult(
        doc_id="doc-1",
        filename="policy.md",
        readiness_status="READY",
        mentions=[
            DocumentMentionGroundingResult(
                status="MATCHED",
                surface_form="Margin call",
                citation=cit,
            )
        ],
        embedded_tables=[
            DocumentTableGroundingResult(
                status="NO_MATCH",
                headers=["Col1"],
                citation=cit,
            )
        ],
    )
    assert doc_res.mentions[0].surface_form == "Margin call"

    # ProjectGlossarySpec + ProjectSettingsPatchReq + StagedCandidateSpec
    yaml_body = "version: '1'\nterms: {}\n"
    sha = hashlib.sha256(yaml_body.encode("utf-8")).hexdigest()
    assert ProjectGlossarySpec(glossary_yaml=yaml_body, sha256=sha).active is True
    assert ProjectGlossarySpec(glossary_yaml="", sha256="", active=False).active is False
    with pytest.raises(ValidationError):
        ProjectGlossarySpec(glossary_yaml=yaml_body, sha256="wrong")
    with pytest.raises(ValidationError):
        ProjectSettingsPatchReq(glossary_label="custom")
    with pytest.raises(ValidationError):
        ProjectSettingsPatchReq(glossary_yaml="   ")
    assert StagedCandidateSpec(
        candidate_id="c1",
        concept_name="MarginCall",
        concept_uri="urn:opendv:dom:MarginCall",
        grounding_path="PATH_B1",
        status="QUARANTINED",
        run_id="run-1",
        op_type="AddConcept",
        synonyms=["Margin Notice"],
    ).run_id == "run-1"
