"""Slice 3.2 TDD Benchmark & Security Suite: Split Conformal, Active Learning & Hybrid Recall.

Covers:
1. Pure-stdlib distribution-free split conformal prediction (`_conformal.py` & `calibration.py`):
   - Nonconformity score s(x, y) = 1 - p_hat(y | x) over the (K+1)-simplex {c_1..c_K, null}.
   - Exact finite-sample order-statistic quantile q_hat = S_{(ceil((n+1)(1-alpha)))} (1.0 if k > n).
   - Empirical marginal coverage >= 1 - alpha for alpha in {0.10, 0.05} under model miscalibration.
   - Hard Path-A 0.6500 receipt floor invariant: singleton conformal sets with p_hat < 0.6500 never
     emit MATCHED and never mint a GroundingReceipt.
   - Backward-compatible defaults preserving 100% deterministic parity when conformal mode is off.
2. Active learning acquisition & online domain calibration buffer (`_active_learning.py`):
   - Acquisition utility U(x) = w_struct(x) * (log2 |C_{1-alpha}(x)| + H(p_hat)) ranking PK and
     FastRFD determinants (3.0x) > FK/AIND columns (2.0x) > descriptive attributes (1.0x).
   - Cross-table sibling column (normalized_stem, conformal_set) deduplication + jargon/PII-free
     top-B ClarificationQuestion and GuidedDecisionCard generation.
   - Online domain calibration buffer persisted on ConceptMemorySpec recomputing domain-local
     q_hat once m >= 10 steward decisions accumulate and shrinking prediction set sizes at m = 15.
3. Zero-dependency character n-gram subword RRF + optional DenseEmbedderPort (`char_ngram.py`):
   - Character 3/4-gram + consonant-skeleton + joined-span TF-IDF cosine fused with LexicalIndex
     BM25 via RRF(d) = sum_r 1 / (60 + rank_r(d)), rescuing cust_acct_nbr / custacctnbr /
     subscr_msisdn while keeping LexicalIndex.score() untouched and subword raw_score <= 0.6400.
   - Optional pure-protocol DenseEmbedderPort entering calibration with sigma_disagree tracking.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from opendv.grounding.kernel._conformal import (
    PATH_A_RECEIPT_FLOOR,
    build_conformal_prediction_set,
    compute_nonconformity_score,
    compute_split_conformal_quantile,
    is_conformal_mode_active,
    resolve_effective_conformal_quantile,
)
from opendv.grounding.kernel.calibration import (
    CandidateChannelInputs,
    ColumnCalibrationContext,
    select_and_calibrate,
    softmax_with_null,
)
from opendv.grounding.kernel.char_ngram import (
    RRF_RANK_CONSTANT,
    SUBWORD_SCORE_CAP,
    CharNgramIndex,
    HybridRecallIndex,
    fuse_recall_rankings_rrf,
)
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.spi import DenseEmbedderPort
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    SemanticContext,
    TableEvidence,
)
from opendv.models.grounding_spi import CalibrationParams, KnowledgeItem, RecallHit
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.project import ConceptMemorySpec
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service import OpenDVService
from opendv.service._guided_cards import contains_forbidden_jargon
from opendv.service._mcp_grounding_helpers import load_active_concept_memories
from opendv.service._mcp_receipt_helpers import mint_receipts_for_response
from opendv.service.workflows._active_learning import (
    MIN_ONLINE_CALIBRATION_LABELS,
    STRUCTURAL_ROLE_WEIGHTS,
    compute_acquisition_utility,
    compute_predictive_entropy_bits,
    derive_domain_calibration_params,
    extract_domain_calibration_scores,
    rank_active_learning_holds,
    record_steward_calibration_observation,
)


def _cand(
    entry_id: str,
    label: str,
    *,
    lex_score: float,
    shape_range_score: float = 0.4,
    surface_score: float = 0.0,
    has_surface_rule: bool = False,
    base_anchor_score: float = 0.0,
    dense_score: float | None = None,
) -> CandidateChannelInputs:
    return CandidateChannelInputs(
        entry_id=entry_id,
        label=label,
        entry_kind="glossary_term",
        origin_kind="reference_standard",
        semantic_context=SemanticContext(archetype="identifier"),
        lex_score=lex_score,
        surface_score=surface_score,
        has_surface_rule=has_surface_rule,
        shape_range_score=shape_range_score,
        base_anchor_score=base_anchor_score,
        dense_score=dense_score,
    )


class DeterministicSemanticEmbedder:
    """Mock-free deterministic 6-D concept-cluster embedder implementing DenseEmbedderPort."""

    def __call__(self, texts: Sequence[str]) -> Sequence[tuple[float, ...]]:
        vectors: list[tuple[float, ...]] = []
        for raw in texts:
            low = raw.lower()
            v_acct = (
                1.0
                if any(k in low for k in ("customer account", "client_ledger_handle", "ledger"))
                else 0.0
            )
            v_sub = (
                1.0
                if any(k in low for k in ("subscriber", "msisdn", "handset_dial_line"))
                else 0.0
            )
            v_mfg = 1.0 if any(k in low for k in ("serial", "manufacturing", "lot")) else 0.0
            v_inv = 1.0 if any(k in low for k in ("invoice", "due date", "maturity")) else 0.0
            v_lei = 1.0 if any(k in low for k in ("legal entity", "lei")) else 0.0
            v_wh = 1.0 if any(k in low for k in ("warehouse", "location")) else 0.0
            norm = math.sqrt(v_acct**2 + v_sub**2 + v_mfg**2 + v_inv**2 + v_lei**2 + v_wh**2)
            if norm > 0.0:
                vectors.append(
                    (
                        v_acct / norm,
                        v_sub / norm,
                        v_mfg / norm,
                        v_inv / norm,
                        v_lei / norm,
                        v_wh / norm,
                    )
                )
            else:
                vectors.append((0.1, 0.1, 0.1, 0.1, 0.1, 0.1))
        return vectors


# =============================================================================
# 1. Split Conformal Prediction, Quantiles, Coverage & Path-A 0.6500 Security
# =============================================================================


def test_nonconformity_score_simplex_and_missing_or_null_gold() -> None:
    """Verify s(x, y) = 1 - p_hat(y | x) across positive, null, missing, and prescreened cases."""
    ctx = ColumnCalibrationContext(column_name="acct_id", n_eff=50)
    cands = [
        _cand("urn:test:c1", "Customer Account ID", lex_score=0.88, shape_range_score=0.85),
        _cand("urn:test:c2", "Partner Account ID", lex_score=0.52, shape_range_score=0.40),
    ]
    params = CalibrationParams.analytic_defaults()
    scored, p_null, _ = softmax_with_null(ctx, cands, params)
    by_id = {s.entry_id: s.probability for s in scored}

    assert math.isclose(
        compute_nonconformity_score(scored, p_null, "urn:test:c1"),
        1.0 - by_id["urn:test:c1"],
        rel_tol=1e-9,
    )
    assert math.isclose(
        compute_nonconformity_score(scored, p_null, "urn:test:c2"),
        1.0 - by_id["urn:test:c2"],
        rel_tol=1e-9,
    )
    assert math.isclose(
        compute_nonconformity_score(scored, p_null, None),
        1.0 - p_null,
        rel_tol=1e-9,
    )
    # Unrecalled or hard-vetoed gold URI receives p_hat = 0.0 -> s(x, y) = 1.0
    assert compute_nonconformity_score(scored, p_null, "urn:test:missing_gold") == 1.0
    # Prescreened columns deterministically assign probability 1.0 to null
    assert compute_nonconformity_score(scored, p_null, None, is_prescreened=True) == 0.0
    assert compute_nonconformity_score(scored, p_null, "urn:test:c1", is_prescreened=True) == 1.0


def test_finite_sample_quantile_order_statistic_and_small_n_fallback() -> None:
    """Verify exact ceil((n+1)(1-alpha)) order statistic without IEEE-754 off-by-one drift."""
    # n = 9, alpha = 0.10 -> (9 + 1) * 0.90 = 9 -> 9th smallest score (0-based index 8)
    scores_9 = [0.05 * i for i in range(1, 10)]  # [0.05, 0.10, ..., 0.45]
    assert math.isclose(compute_split_conformal_quantile(scores_9, alpha=0.10), 0.45, rel_tol=1e-9)

    # n = 10, alpha = 0.10 -> ceil(11 * 0.90) = ceil(9.9) = 10 -> 10th smallest score
    scores_10 = [0.05 * i for i in range(1, 11)]  # [0.05, ..., 0.50]
    assert math.isclose(
        compute_split_conformal_quantile(scores_10, alpha=0.10), 0.50, rel_tol=1e-9
    )

    # Small sample sizes where k = ceil((n+1)(1-alpha)) > n must conservatively return 1.0
    assert compute_split_conformal_quantile([], alpha=0.10) == 1.0
    assert compute_split_conformal_quantile([0.12] * 8, alpha=0.10) == 1.0
    assert compute_split_conformal_quantile([0.12] * 18, alpha=0.05) == 1.0
    # n = 19, alpha = 0.05 -> (19 + 1) * 0.95 = 19 <= 19 -> returns max element
    scores_19 = [0.02 * i for i in range(1, 20)]
    assert math.isclose(
        compute_split_conformal_quantile(scores_19, alpha=0.05), 0.38, rel_tol=1e-9
    )

    with pytest.raises(ValueError):
        compute_split_conformal_quantile([0.2], alpha=0.0)
    with pytest.raises(ValueError):
        compute_split_conformal_quantile([0.2], alpha=1.0)
    with pytest.raises(ValueError):
        compute_split_conformal_quantile([1.2], alpha=0.10)
    with pytest.raises(ValidationError):
        CalibrationParams(conformal_calibration_scores=(0.2, -0.1))


@pytest.mark.parametrize("alpha", [0.10, 0.05])
def test_split_conformal_empirical_coverage_under_miscalibration(alpha: float) -> None:
    """Verify distribution-free empirical coverage >= 1 - alpha across exchangeable splits."""
    rng = random.Random(20261212)
    params = CalibrationParams.analytic_defaults()
    dataset: list[tuple[list[CandidateChannelInputs], ColumnCalibrationContext, str | None]] = []

    # Generate 360 exchangeable multi-candidate + OOV grounding problems where true label
    # distribution is over-dispersed relative to the model's analytic softmax temperature.
    for idx in range(360):
        ctx = ColumnCalibrationContext(column_name=f"col_{idx}", n_eff=35)
        n_cands = rng.randint(2, 5)
        cands = [
            _cand(
                f"urn:bench:c_{j}",
                f"Concept {j}",
                lex_score=rng.uniform(0.25, 0.96),
                shape_range_score=rng.uniform(-0.1, 0.9),
            )
            for j in range(n_cands)
        ]
        scored, p_null, _ = softmax_with_null(ctx, cands, params)
        # Miscalibrated true generative law: flatten logits via p^(0.65) + boost null weight
        weights = [max(1e-6, sc.probability) ** 0.65 for sc in scored]
        w_null = (max(1e-6, p_null) ** 0.65) * 1.35
        total_w = sum(weights) + w_null
        draw = rng.random() * total_w
        acc = 0.0
        gold_uri: str | None = None
        for sc, w_val in zip(scored, weights, strict=True):
            acc += w_val
            if draw <= acc:
                gold_uri = sc.entry_id
                break
        dataset.append((cands, ctx, gold_uri))

    total_covered = 0
    total_eval = 0
    n_trials = 30
    for trial in range(n_trials):
        trial_rng = random.Random(9000 + trial)
        perm = list(dataset)
        trial_rng.shuffle(perm)
        cal_split = perm[:180]
        test_split = perm[180:]

        cal_scores: list[float] = []
        for cands, ctx, gold_uri in cal_split:
            scored, p_null, _ = softmax_with_null(ctx, cands, params)
            cal_scores.append(compute_nonconformity_score(scored, p_null, gold_uri))

        q_hat = compute_split_conformal_quantile(cal_scores, alpha=alpha)
        for cands, ctx, gold_uri in test_split:
            scored, p_null, _ = softmax_with_null(ctx, cands, params)
            cset = build_conformal_prediction_set(scored, p_null, quantile=q_hat, alpha=alpha)
            covered = cset.include_null if gold_uri is None else (gold_uri in cset.candidate_ids)
            total_covered += int(covered)
            total_eval += 1

    empirical_coverage = total_covered / total_eval
    assert empirical_coverage >= (1.0 - alpha), (
        f"Expected split-conformal coverage >= {1.0 - alpha:.2f} for alpha={alpha}, "
        f"got {empirical_coverage:.4f}"
    )


def test_conformal_set_nesting_across_alpha_levels() -> None:
    """Verify C_{0.90}(x) is always a subset of C_{0.95}(x) on identical calibration scores."""
    cal_scores = tuple(0.03 * i for i in range(1, 25))
    ctx = ColumnCalibrationContext(column_name="trade_ref", n_eff=40)
    cands = [
        _cand("urn:test:a", "Trade Reference", lex_score=0.80, shape_range_score=0.70),
        _cand("urn:test:b", "Order Reference", lex_score=0.64, shape_range_score=0.65),
        _cand("urn:test:c", "Settlement Reference", lex_score=0.45, shape_range_score=0.40),
    ]
    params_90 = CalibrationParams(conformal_alpha=0.10, conformal_calibration_scores=cal_scores)
    params_95 = CalibrationParams(conformal_alpha=0.05, conformal_calibration_scores=cal_scores)
    pol = GroundingPolicy(use_conformal_sets=True)

    q_90, _ = resolve_effective_conformal_quantile(params_90, pol)
    q_95, _ = resolve_effective_conformal_quantile(params_95, pol)
    assert q_95 >= q_90

    out_90 = select_and_calibrate(ctx, cands, params_90, pol)
    out_95 = select_and_calibrate(ctx, cands, params_95, pol)
    assert set(out_90.conformal_set_ids).issubset(set(out_95.conformal_set_ids))
    if out_90.null_in_conformal_set:
        assert out_95.null_in_conformal_set


def test_path_a_06500_floor_never_bypassed_even_when_conformal_singleton_admits_p_058(
    tmp_path: Path,
) -> None:
    """Verify singleton conformal set {c_hat} with p_hat ~ 0.58 NEVER emits MATCHED or receipt."""
    assert PATH_A_RECEIPT_FLOOR >= 0.65
    ctx = ColumnCalibrationContext(column_name="party_code", n_eff=80)
    # Tune lex_score so top candidate probability lands near ~0.58 (< 0.6500) while runner-up < 0.25
    cands = [
        _cand(
            "urn:opendv:glossary:party_code",
            "Party Code",
            lex_score=0.78,
            shape_range_score=0.50,
        ),
        _cand(
            "urn:opendv:glossary:region_code",
            "Region Code",
            lex_score=0.42,
            shape_range_score=0.10,
        ),
    ]
    # Attempt to weaken matched_min_top1_probability=0.50 and set q_hat=0.48 so {party_code} is
    # a singleton conformal set (1 - 0.58 = 0.42 <= 0.48, while runner-up & null have 1 - p > 0.75)
    permissive_params = CalibrationParams(
        matched_min_top1_probability=0.50,
        matched_min_lower_bound=0.25,
        conformal_quantile=0.48,
        conformal_alpha=0.10,
    )
    pol = GroundingPolicy(
        mode="deterministic_only",
        skip_reason="conformal_security_check",
        use_conformal_sets=True,
        matched_min_top1_probability=0.50,
    )
    scored, p_null, _ = softmax_with_null(ctx, cands, permissive_params)
    assert 0.52 <= scored[0].probability < 0.65
    assert (1.0 - scored[0].probability) <= 0.48
    assert (1.0 - scored[1].probability) > 0.48
    assert (1.0 - p_null) > 0.48

    out = select_and_calibrate(ctx, cands, permissive_params, pol)
    assert out.conformal_set_ids == ("urn:opendv:glossary:party_code",)
    assert out.null_in_conformal_set is False
    assert out.status == "AMBIGUOUS", "Sub-0.6500 singleton conformal set must never emit MATCHED!"
    assert out.fast_path_eligible is False

    # End-to-end receipt minting check via real OpenDVService (zero mocks)
    svc = OpenDVService(workspace_root=tmp_path / "ws", state_dir=tmp_path / "state")
    svc.init_project(
        ProjectInitReq(
            project_id="proj-conformal-sec",
            domain_namespace="sec_ns",
            domain_mode="glossary",
        )
    )
    glossary_yaml = """
version: 1
terms:
  party_code:
    label: Party Code
    kind: code
    definition: Internal counterparty code.
  region_code:
    label: Region Code
    kind: code
    definition: Geographic sales region code.
"""
    g_src = GlossaryKnowledgeSource(glossary_text=glossary_yaml, approval_state="approved")
    engine = ColumnGroundingEngine(g_src, calibration=permissive_params)
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:parties",
                table_name="parties",
                columns=[
                    ColumnEvidence(
                        column_name="party_ref_tag",
                        data_type="VARCHAR",
                        sample_values=["P01", "P02", "P03", "P04", "P05"] * 10,
                    )
                ],
            )
        ],
        policy=pol,
    )
    resp = engine.ground(req)
    col_res = resp.tables[0].columns[0]
    if col_res.choices and col_res.choices[0].confidence.point < 0.65:
        assert col_res.status != "MATCHED"
    minted_resp, receipts = mint_receipts_for_response(
        svc.project_service,
        "proj-conformal-sec",
        "run-sec-01",
        resp,
        source=g_src,
        table_id_map={"src:parties": "src:parties"},
        table_fp_map={"src:parties": "fp_parties_v1"},
        knowledge_source_kind="pinned_glossary",
    )
    for tbl_out in minted_resp.tables:
        for c_out in tbl_out.columns:
            if c_out.choices and c_out.choices[0].confidence.point < 0.65:
                assert c_out.grounding_receipt_id is None
                assert c_out.column_name not in {r.source_column for r in receipts.values()}


def test_conformal_singleton_null_and_backward_compat_defaults() -> None:
    """Verify {null} -> NO_MATCH, empty set safety, and 100% parity when conformal is disabled."""
    ctx = ColumnCalibrationContext(column_name="mystery_blob_xyz", n_eff=30)
    weak_cands = [
        _cand("urn:test:w1", "Unrelated Concept", lex_score=0.05, shape_range_score=-0.6),
    ]
    default_params = CalibrationParams.analytic_defaults()
    default_policy = GroundingPolicy()
    assert is_conformal_mode_active(default_params, default_policy) is False

    legacy_out = select_and_calibrate(ctx, weak_cands, default_params, default_policy)
    assert legacy_out.conformal_set_ids == ()
    assert legacy_out.conformal_quantile_used is None

    # Singleton {null} in conformal mode -> NO_MATCH
    conf_params = CalibrationParams(conformal_quantile=0.35, conformal_alpha=0.10)
    assert is_conformal_mode_active(conf_params, default_policy) is True
    null_out = select_and_calibrate(ctx, weak_cands, conf_params, default_policy)
    assert null_out.status == "NO_MATCH"
    assert null_out.conformal_set_ids == ()
    assert null_out.null_in_conformal_set is True
    assert null_out.conformal_quantile_used == 0.35

    # High-entropy flat distribution with tight q_hat=0.10 -> empty C_{1-alpha}(x) handled safely
    flat_cands = [
        _cand(f"urn:test:flat_{i}", f"Flat {i}", lex_score=0.60, shape_range_score=0.35)
        for i in range(6)
    ]
    tight_params = CalibrationParams(conformal_quantile=0.10, conformal_alpha=0.10)
    empty_set_out = select_and_calibrate(ctx, flat_cands, tight_params, default_policy)
    assert empty_set_out.conformal_set_ids == ()
    assert empty_set_out.null_in_conformal_set is False
    assert empty_set_out.status in ("AMBIGUOUS", "NO_MATCH")


# =============================================================================
# 2. Active Learning Acquisition, Sibling Deduplication & Online Domain Buffer
# =============================================================================


def test_active_learning_ranks_pk_and_fastrfd_determinants_ahead_of_fk_and_descriptive() -> None:
    """Verify U(x) = w_struct(x) * (log2 |C| + H(p)) enforces 3.0x PK/RFD > 2.0x FK/AIND > 1.0x."""
    assert STRUCTURAL_ROLE_WEIGHTS["pk_or_determinant"] == 3.0
    assert STRUCTURAL_ROLE_WEIGHTS["fk_or_aind"] == 2.0
    assert STRUCTURAL_ROLE_WEIGHTS["descriptive"] == 1.0

    glossary_yaml = """
version: 1
terms:
  party_alpha_id:
    label: Counterparty Alpha Identifier
    kind: identifier
    definition: Primary alpha counterparty identifier.
    aliases: [alpha key, entity ref]
  party_beta_id:
    label: Counterparty Beta Identifier
    kind: identifier
    definition: Secondary beta counterparty identifier.
    aliases: [beta key, entity ref]
"""
    g_src = GlossaryKnowledgeSource(glossary_text=glossary_yaml, approval_state="approved")
    cal = CalibrationParams(conformal_quantile=0.88, conformal_alpha=0.10)
    engine = ColumnGroundingEngine(g_src, calibration=cal)
    pol = GroundingPolicy(
        mode="deterministic_only",
        skip_reason="active_learning_rank_test",
        use_conformal_sets=True,
    )

    samples = ["REF-1001", "REF-1002", "REF-1003", "REF-1004", "REF-1005"] * 6
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:contracts",
                table_name="contracts",
                columns=[
                    ColumnEvidence(
                        column_name="desc_entity_ref",
                        data_type="VARCHAR",
                        is_pk=False,
                        sample_values=samples,
                    ),
                    ColumnEvidence(
                        column_name="aind_entity_ref",
                        data_type="VARCHAR",
                        is_pk=False,
                        sample_values=samples,
                    ),
                    ColumnEvidence(
                        column_name="rfd_entity_ref",
                        data_type="VARCHAR",
                        is_pk=False,
                        sample_values=samples,
                    ),
                    ColumnEvidence(
                        column_name="pk_entity_ref",
                        data_type="VARCHAR",
                        is_pk=True,
                        sample_values=samples,
                    ),
                ],
            )
        ],
        policy=pol,
    )
    resp = engine.ground(req)

    table_profiles = [
        TableProfile(
            table_id="src:contracts",
            table_name="contracts",
            row_count_est=30,
            columns=[
                ColumnProfile(
                    col_name="desc_entity_ref",
                    sql_type="VARCHAR",
                    nullable=True,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=5,
                ),
                ColumnProfile(
                    col_name="aind_entity_ref",
                    sql_type="VARCHAR",
                    nullable=True,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=5,
                ),
                ColumnProfile(
                    col_name="rfd_entity_ref",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=30,
                ),
                ColumnProfile(
                    col_name="pk_entity_ref",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=True,
                    pk_ord=1,
                    null_ratio=0.0,
                    distinct_count_est=30,
                ),
            ],
        )
    ]
    overlaps = [
        PkContainmentOverlap(
            left_source_id="src",
            left_table_id="src:contracts",
            left_col="aind_entity_ref",
            right_source_id="src",
            right_table_id="src:parties",
            right_col="party_id",
            overlap_ratio=0.95,
            compared_hashes=25,
            confidence_tier="HIGH",
            edge_kind="foreign_key",
        )
    ]

    ranked = rank_active_learning_holds(
        resp,
        table_profiles=table_profiles,
        request=req,
        containment_overlaps=overlaps,
        rfd_determinant_columns={("src:contracts", "rfd_entity_ref")},
        budget_b=10,
        steward_control="all",
    )
    by_col = {item.representative_column_name: item for item in ranked}
    assert set(by_col) == {"pk_entity_ref", "rfd_entity_ref", "aind_entity_ref", "desc_entity_ref"}

    assert by_col["pk_entity_ref"].structural_weight == 3.0
    assert by_col["rfd_entity_ref"].structural_weight == 3.0
    assert by_col["aind_entity_ref"].structural_weight == 2.0
    assert by_col["desc_entity_ref"].structural_weight == 1.0

    # PK and FastRFD determinant columns MUST outrank FK/AIND, which MUST outrank descriptive
    top_two = {ranked[0].representative_column_name, ranked[1].representative_column_name}
    assert top_two == {"pk_entity_ref", "rfd_entity_ref"}
    assert ranked[2].representative_column_name == "aind_entity_ref"
    assert ranked[3].representative_column_name == "desc_entity_ref"

    # Verify exact mathematical identity U(x) = w_struct * (log2 |C| + H(p))
    h_bits = compute_predictive_entropy_bits([0.45, 0.35], no_match_probability=0.20)
    expected_u = 3.0 * (math.log2(3) + h_bits)
    assert math.isclose(compute_acquisition_utility(3, h_bits, 3.0), expected_u, rel_tol=1e-9)


def test_active_learning_deduplicates_sibling_columns_and_emits_jargon_free_cards() -> None:
    """Verify sibling columns across 6 shard tables collapse to 1 hold card within budget B."""
    glossary_yaml = """
version: 1
terms:
  wholesale_segment:
    label: Wholesale Segment Tier
    kind: code
    definition: Institutional wholesale client segment tier.
    aliases: [cust segment]
  retail_segment:
    label: Retail Segment Tier
    kind: code
    definition: Consumer retail client segment tier.
    aliases: [cust segment]
  settlement_channel:
    label: Settlement Channel Code
    kind: code
    definition: Settlement routing channel code.
    aliases: [channel code]
  clearing_channel:
    label: Clearing Channel Code
    kind: code
    definition: Clearing house routing channel code.
    aliases: [channel code]
"""
    g_src = GlossaryKnowledgeSource(glossary_text=glossary_yaml, approval_state="approved")
    engine = ColumnGroundingEngine(
        g_src,
        calibration=CalibrationParams(conformal_quantile=0.88, conformal_alpha=0.10),
    )
    pol = GroundingPolicy(
        mode="deterministic_only",
        skip_reason="sibling_dedup_test",
        use_conformal_sets=True,
    )

    shard_names = ["emea", "apac", "amer", "latam", "uk", "nordics"]
    tables = [
        TableEvidence(
            table_id=f"src:orders_{region}",
            table_name=f"orders_{region}",
            columns=[
                ColumnEvidence(
                    column_name="cust_segment",
                    data_type="VARCHAR",
                    sample_values=["TIER_A", "TIER_B", "TIER_C"] * 8,
                )
            ],
        )
        for region in shard_names
    ]
    tables.append(
        TableEvidence(
            table_id="src:settlements",
            table_name="settlements",
            columns=[
                ColumnEvidence(
                    column_name="channel_code",
                    data_type="VARCHAR",
                    is_pk=True,
                    sample_values=["CH_1", "CH_2", "CH_3"] * 8,
                )
            ],
        )
    )
    req = GroundingRequest(tables=tables, policy=pol)
    resp = engine.ground(req)

    all_ranked = rank_active_learning_holds(resp, request=req, budget_b=10, steward_control="all")
    # 6 shard occurrences of cust_segment + 1 settlements.channel_code -> exactly 2 unique holds!
    assert len(all_ranked) == 2
    assert all_ranked[0].representative_column_name == "channel_code"  # 3.0x PK beats 1.0x desc
    sib_item = all_ranked[1]
    assert sib_item.representative_column_name == "cust_segment"
    assert len(sib_item.grouped_columns) == 6
    assert sorted(sib_item.question.scope_tables) == sorted(
        f"src:orders_{r}" for r in shard_names
    )

    # Top-B budget slicing (B = 1) keeps only the highest-utility hold
    top_1 = rank_active_learning_holds(resp, request=req, budget_b=1, steward_control="all")
    assert len(top_1) == 1
    assert top_1[0].representative_column_name == "channel_code"

    for item in all_ranked:
        card = item.decision_card
        assert not contains_forbidden_jargon(card.title)
        assert not contains_forbidden_jargon(card.plain_summary)
        assert not contains_forbidden_jargon(card.why_it_matters)
        assert len(card.options) >= 2


def test_online_domain_calibration_buffer_persists_and_shrinks_sets_after_15_decisions(
    tmp_path: Path,
) -> None:
    """Verify ConceptMemorySpec online buffer activates at m >= 10 and shrinks sets after m = 15."""
    assert MIN_ONLINE_CALIBRATION_LABELS == 10
    svc = OpenDVService(workspace_root=tmp_path / "ws", state_dir=tmp_path / "state")
    svc.init_project(
        ProjectInitReq(
            project_id="proj-online-cal",
            domain_namespace="telecom_ns",
            domain_mode="glossary",
        )
    )

    glossary_yaml = """
version: 1
terms:
  subscriber_account_id:
    label: Subscriber Account Identifier
    kind: identifier
    definition: Unique telecom subscriber billing account identifier.
    aliases: [subscriber id]
  billing_cycle_id:
    label: Billing Cycle Identifier
    kind: identifier
    definition: Monthly subscriber billing cycle identifier.
    aliases: [cycle id]
  network_switch_id:
    label: Network Switch Identifier
    kind: identifier
    definition: Core network switching node identifier.
    aliases: [switch id]
"""
    g_src = GlossaryKnowledgeSource(glossary_text=glossary_yaml, approval_state="approved")
    # Cold-start conservative conformal params (q_hat = None -> 1.0 when use_conformal_sets=True)
    cold_params = CalibrationParams(conformal_alpha=0.10, conformal_quantile=None)
    pol = GroundingPolicy(
        mode="deterministic_only",
        skip_reason="online_buffer_test",
        use_conformal_sets=True,
    )

    eval_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:sub_accounts",
                table_name="sub_accounts",
                columns=[
                    ColumnEvidence(
                        column_name="subscriber_id",
                        data_type="VARCHAR",
                        is_pk=True,
                        sample_values=[f"SUB-{1000 + i}" for i in range(40)],
                    ),
                    ColumnEvidence(
                        column_name="cycle_id",
                        data_type="VARCHAR",
                        sample_values=[f"CYC-{100 + i}" for i in range(40)],
                    ),
                ],
            )
        ],
        policy=pol,
    )

    cold_resp = ColumnGroundingEngine(g_src, calibration=cold_params).ground(eval_req)
    cold_sizes = [
        len(c.conformal_set_ids) + int(c.null_in_conformal_set)
        for c in cold_resp.tables[0].columns
    ]
    assert all(sz >= 2 for sz in cold_sizes), "Cold-start q_hat=1.0 must produce conservative sets"

    # Feed 9 steward decisions first (m = 9 < 10 -> must NOT yet override base quantile)
    steward_probs = [
        0.88,
        0.84,
        0.91,
        0.79,
        0.86,
        0.90,
        0.82,
        0.85,
        0.77,
        0.89,
        0.83,
        0.92,
        0.80,
        0.87,
        0.76,
    ]
    for idx in range(9):
        record_steward_calibration_observation(
            term=f"steward_col_{idx}",
            chosen_concept_uri="urn:opendv:glossary:subscriber_account_id",
            candidate_probabilities={
                "urn:opendv:glossary:subscriber_account_id": steward_probs[idx]
            },
            domain_key="telecom_ns",
            project_service=svc.project_service,
            project_id="proj-online-cal",
        )

    mems_9 = load_active_concept_memories(svc.project_service, "proj-online-cal")
    assert len(extract_domain_calibration_scores(mems_9, domain_key="telecom_ns")) == 9
    params_after_9 = derive_domain_calibration_params(
        cold_params, mems_9, domain_key="telecom_ns"
    )
    assert params_after_9.conformal_quantile is None

    # Feed remaining 6 steward decisions (total m = 15 >= 10)
    for idx in range(9, 15):
        record_steward_calibration_observation(
            term=f"steward_col_{idx}",
            chosen_concept_uri="urn:opendv:glossary:subscriber_account_id",
            candidate_probabilities={
                "urn:opendv:glossary:subscriber_account_id": steward_probs[idx]
            },
            domain_key="telecom_ns",
            project_service=svc.project_service,
            project_id="proj-online-cal",
        )

    mems_15 = load_active_concept_memories(svc.project_service, "proj-online-cal")
    assert len(mems_15) == 15
    assert all(isinstance(m, ConceptMemorySpec) for m in mems_15)
    scores_15 = extract_domain_calibration_scores(mems_15, domain_key="telecom_ns")
    assert len(scores_15) == 15

    adapted_params = derive_domain_calibration_params(
        cold_params, mems_15, domain_key="telecom_ns"
    )
    assert adapted_params.conformal_quantile is not None
    assert adapted_params.conformal_quantile <= 0.25

    warm_resp = ColumnGroundingEngine(g_src, calibration=adapted_params).ground(eval_req)
    warm_sizes = [
        len(c.conformal_set_ids) + int(c.null_in_conformal_set)
        for c in warm_resp.tables[0].columns
    ]
    assert sum(warm_sizes) < sum(cold_sizes), (
        f"Expected domain-adapted sets {warm_sizes} to shrink below cold-start {cold_sizes}"
    )


# =============================================================================
# 3. Hybrid Character n-Gram Subword RRF + Optional DenseEmbedderPort
# =============================================================================


def test_char_ngram_rrf_rescues_abbreviated_and_concatenated_columns_preserving_bm25_score() -> (
    None
):
    """Verify RRF(k=60) subword recall rescues cust_acct_nbr/custacctnbr/subscr_msisdn safely."""
    assert RRF_RANK_CONSTANT == 60
    assert Decimal("0.6400") == SUBWORD_SCORE_CAP

    glossary_yaml = """
version: 1
terms:
  customer_account_number:
    label: Customer Account Number
    kind: identifier
    definition: Unique customer deposit or ledger account number.
  subscriber_msisdn:
    label: Subscriber Mobile Station Number
    kind: identifier
    aliases: [Subscriber MSISDN]
    definition: E.164 cellular subscriber directory number.
  manufacturing_serial_number:
    label: Manufacturing Serial Number
    kind: identifier
    definition: Factory-stamped unit serial number.
  legal_entity_identifier:
    label: Legal Entity Identifier
    kind: identifier
    definition: ISO 17442 global legal entity code.
  warehouse_bin_code:
    label: Warehouse Bin Code
    kind: code
    definition: Physical storage aisle and bin location code.
"""
    g_src = GlossaryKnowledgeSource(glossary_text=glossary_yaml, approval_state="approved")

    acct_uri = "urn:opendv:glossary:customer_account_number"
    msisdn_uri = "urn:opendv:glossary:subscriber_msisdn"
    mfg_uri = "urn:opendv:glossary:manufacturing_serial_number"

    # LexicalIndex.score() MUST stay 100% untouched (0.0000 when zero exact word tokens match)
    assert g_src.score("cust_acct_nbr", acct_uri) == Decimal("0.0000")
    assert g_src.score("custacctnbr", acct_uri) == Decimal("0.0000")

    # Hybrid RRF recall_by_text MUST rescue abbreviated & unseparated concatenated queries at rank 1
    hits_abbr = g_src.recall_by_text("cust_acct_nbr", top_k=5)
    assert hits_abbr, "Expected subword RRF recall hits for 'cust_acct_nbr'"
    assert hits_abbr[0].entry_id == acct_uri
    assert hits_abbr[0].raw_score <= SUBWORD_SCORE_CAP

    hits_concat = g_src.recall_by_text("custacctnbr", top_k=5)
    assert hits_concat, "Expected subword RRF recall hits for 'custacctnbr'"
    assert hits_concat[0].entry_id == acct_uri
    assert hits_concat[0].raw_score <= SUBWORD_SCORE_CAP

    hits_telecom = g_src.recall_by_text("subscr_msisdn", top_k=5)
    assert hits_telecom and hits_telecom[0].entry_id == msisdn_uri

    hits_mfg = g_src.recall_by_text("mfg_serial_nbr", top_k=5)
    assert hits_mfg and hits_mfg[0].entry_id == mfg_uri

    # Direct verification of exact RRF formula sum_r 1 / (60 + rank_r(d))
    h_a = RecallHit(
        entry_id="urn:x:a",
        label="A",
        entry_kind="glossary_term",
        raw_score=Decimal("0.6000"),
        origin_source_id="g",
        origin_kind="reference_standard",
    )
    h_b = RecallHit(
        entry_id="urn:x:b",
        label="B",
        entry_kind="glossary_term",
        raw_score=Decimal("0.5500"),
        origin_source_id="g",
        origin_kind="reference_standard",
    )
    fused = fuse_recall_rankings_rrf([[h_a, h_b], [h_b, h_a]], top_k=5, rrf_k=60)
    expected_rrf = (1.0 / 61.0) + (1.0 / 62.0)
    assert math.isclose(fused[0][1], expected_rrf, rel_tol=1e-9)
    assert math.isclose(fused[1][1], expected_rrf, rel_tol=1e-9)


def test_optional_dense_embedder_port_rescues_jargon_and_elevates_sigma_disagree() -> None:
    """Verify DenseEmbedderPort rescues lexical-zero paraphrase while raising sigma_disagree."""
    embedder = DeterministicSemanticEmbedder()
    assert isinstance(embedder, DenseEmbedderPort)

    glossary_yaml = """
version: 1
terms:
  customer_account_number:
    label: Customer Account Number
    kind: identifier
    definition: Unique customer deposit account identifier.
  warehouse_location:
    label: Warehouse Location
    kind: code
    definition: Physical warehouse bin code.
"""
    g_src = GlossaryKnowledgeSource(
        glossary_text=glossary_yaml,
        approval_state="approved",
        dense_embedder=embedder,
    )
    acct_uri = "urn:opendv:glossary:customer_account_number"

    # Lexical BM25 and character n-gram have minimal overlap for 'client_ledger_handle',
    # yet DenseEmbedderPort aligns it strongly with 'Customer Account Number'
    assert g_src.score("client_ledger_handle", acct_uri) == Decimal("0.0000")
    recalled = g_src.recall_by_text("client_ledger_handle", top_k=5)
    assert any(h.entry_id == acct_uri for h in recalled)

    engine = ColumnGroundingEngine(g_src)
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:accounts",
                table_name="accounts",
                columns=[
                    ColumnEvidence(
                        column_name="client_ledger_handle",
                        data_type="VARCHAR",
                        is_pk=True,
                        sample_values=[f"ACC-{9000 + i}" for i in range(50)],
                    ),
                    ColumnEvidence(
                        column_name="customer_account_number",
                        data_type="VARCHAR",
                        sample_values=[f"ACC-{8000 + i}" for i in range(50)],
                    ),
                ],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="dense_disagree_test"),
    )
    draft = engine.ground_symbolic(req)
    col_drafts = {
        cd.column.column_name: cd for cd in draft.table_drafts["src:accounts"].column_drafts
    }

    disagree_scored = next(
        sc
        for sc in col_drafts["client_ledger_handle"].symbolic_outcome.scored_candidates
        if sc.entry_id == acct_uri
    )
    aligned_scored = next(
        sc
        for sc in col_drafts["customer_account_number"].symbolic_outcome.scored_candidates
        if sc.entry_id == acct_uri
    )

    assert "dense" in disagree_scored.m_obs
    assert "dense" in disagree_scored.m_active
    assert disagree_scored.phi_channels["dense"] > 0.70
    assert disagree_scored.phi_channels["lex"] < 0.0
    assert disagree_scored.sigma_disagree > aligned_scored.sigma_disagree
    assert disagree_scored.sigma_disagree > 0.25
    assert col_drafts["client_ledger_handle"].fast_path_eligible is False

    # Standalone HybridRecallIndex sanity check with KnowledgeItem directly
    items = [
        KnowledgeItem(
            entry_id=acct_uri,
            label="Customer Account Number",
            entry_kind="glossary_term",
            definition="Customer account identifier.",
        )
    ]
    ngram_idx = CharNgramIndex()
    ngram_idx.index_items(items, origin_source_id="g", origin_kind="reference_standard")
    hybrid_hits = HybridRecallIndex.from_items(
        items,
        origin_source_id="g",
        origin_kind="reference_standard",
        dense_embedder=embedder,
    ).recall_by_text("client_ledger_handle", top_k=3)
    assert hybrid_hits and hybrid_hits[0].entry_id == acct_uri
