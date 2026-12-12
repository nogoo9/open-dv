"""Pure-stdlib distribution-free split conformal prediction and Path-A floor enforcement."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from opendv.models.grounding import (
    CandidateMapping,
    GroundingPolicy,
    NoMatchCategory,
    ReviewReason,
    SelectionStatus,
)
from opendv.models.grounding_spi import CalibrationParams

if TYPE_CHECKING:
    from opendv.grounding.kernel.calibration import (
        CalibrationOutcome,
        ColumnCalibrationContext,
        ScoredCandidate,
    )

PATH_A_RECEIPT_FLOOR: Final[float] = 0.65
_QUANTILE_FLOAT_SLACK: Final[float] = 1e-12
_DEFAULT_CONFORMAL_CHOICES_CAP: Final[int] = 15
CalibrationPolicy = GroundingPolicy


@dataclass(frozen=True, slots=True)
class ConformalPredictionSet:
    """Split-conformal prediction set C_{1-alpha}(x) over candidates and null hypothesis."""

    candidate_ids: tuple[str, ...]
    candidates: tuple[ScoredCandidate, ...]
    include_null: bool
    quantile: float
    alpha: float


def _clamp_unit_prob(value: float) -> float:
    return 0.0 if not math.isfinite(value) else min(1.0, max(0.0, float(value)))


def _infer_ambiguous_reason(
    ctx: ColumnCalibrationContext,
    p_null: float,
    params: CalibrationParams,
    num_candidates: int,
) -> ReviewReason:
    if ctx.n_eff == 0 and ctx.masked_count > 0:
        return "unverified_masked_values"
    if p_null >= params.ambiguous_null_threshold:
        return "elevated_null_probability"
    if num_candidates > 1:
        return "competing_candidates"
    return "wide_confidence_interval"


def compute_nonconformity_score(
    scored: Sequence[ScoredCandidate],
    p_null: float,
    gold_uri: str | None,
    *,
    is_prescreened: bool = False,
) -> float:
    """Compute s(x, y) = 1 - p_hat(y | x) over the (K+1)-simplex {c_1..c_K, null}."""
    if gold_uri is None:
        p_gold = 1.0 if is_prescreened else _clamp_unit_prob(p_null)
        return _clamp_unit_prob(1.0 - p_gold)
    if is_prescreened:
        return 1.0
    matched = next((sc for sc in scored if sc.entry_id == gold_uri), None)
    p_gold = _clamp_unit_prob(matched.probability) if matched is not None else 0.0
    return _clamp_unit_prob(1.0 - p_gold)


def compute_split_conformal_quantile(
    scores: Sequence[float],
    alpha: float = 0.10,
) -> float:
    """Compute exact finite-sample quantile S_{(ceil((n+1)(1-alpha)))}, returning 1.0 if k > n."""
    if isinstance(alpha, bool) or not math.isfinite(alpha) or alpha <= 0.0 or alpha >= 1.0:
        raise ValueError(f"alpha must be finite in (0.0, 1.0), got {alpha!r}")
    ordered_vals: list[float] = []
    for idx, raw_score in enumerate(scores):
        if isinstance(raw_score, bool) or not math.isfinite(raw_score):
            raise ValueError(f"scores[{idx}] must be finite in [0.0, 1.0], got {raw_score!r}")
        score = float(raw_score)
        if score < 0.0 or score > 1.0:
            raise ValueError(f"scores[{idx}] must be in [0.0, 1.0], got {score!r}")
        ordered_vals.append(score)

    n = len(ordered_vals)
    k = math.ceil((n + 1) * (1.0 - float(alpha)) - _QUANTILE_FLOAT_SLACK)
    if n == 0 or k > n:
        return 1.0
    ordered_vals.sort()
    return _clamp_unit_prob(ordered_vals[max(0, k - 1)])


def is_conformal_mode_active(
    params: CalibrationParams,
    policy: GroundingPolicy,
) -> bool:
    """Return True when conformal set selection is enabled via policy or calibration params."""
    return bool(
        policy.use_conformal_sets
        or params.conformal_quantile is not None
        or params.conformal_calibration_scores
    )


def resolve_effective_conformal_quantile(
    params: CalibrationParams,
    policy: GroundingPolicy,
) -> tuple[float, float]:
    """Resolve effective (q_hat, alpha) from CalibrationParams and GroundingPolicy."""
    eff_alpha = (
        float(policy.conformal_alpha)
        if policy.conformal_alpha is not None
        else float(params.conformal_alpha)
    )
    if params.conformal_calibration_scores:
        q_hat = compute_split_conformal_quantile(params.conformal_calibration_scores, eff_alpha)
    elif params.conformal_quantile is not None and (
        policy.conformal_alpha is None
        or abs(float(policy.conformal_alpha) - float(params.conformal_alpha)) <= 1e-9
    ):
        q_hat = _clamp_unit_prob(float(params.conformal_quantile))
    else:
        q_hat = compute_split_conformal_quantile((), eff_alpha)
    return (q_hat, eff_alpha)


def build_conformal_prediction_set(
    scored: Sequence[ScoredCandidate],
    p_null: float,
    *,
    quantile: float,
    alpha: float = 0.10,
) -> ConformalPredictionSet:
    """Admit every candidate and/or null satisfying (1 - p_hat) <= quantile + slack."""
    if isinstance(alpha, bool) or not math.isfinite(alpha) or alpha <= 0.0 or alpha >= 1.0:
        raise ValueError(f"alpha must be finite in (0.0, 1.0), got {alpha!r}")
    if (
        isinstance(quantile, bool)
        or not math.isfinite(quantile)
        or quantile < 0.0
        or quantile > 1.0
    ):
        raise ValueError(f"quantile must be finite in [0.0, 1.0], got {quantile!r}")
    q_val = float(quantile)
    cutoff = q_val + _QUANTILE_FLOAT_SLACK
    admitted = tuple(sc for sc in scored if (1.0 - _clamp_unit_prob(sc.probability)) <= cutoff)
    include_null = (1.0 - _clamp_unit_prob(p_null)) <= cutoff
    return ConformalPredictionSet(
        candidate_ids=tuple(sc.entry_id for sc in admitted),
        candidates=admitted,
        include_null=include_null,
        quantile=q_val,
        alpha=float(alpha),
    )


def select_conformal_outcome(
    ctx: ColumnCalibrationContext,
    scored: Sequence[ScoredCandidate],
    p_null: float,
    any_veto: bool,
    params: CalibrationParams,
    policy: GroundingPolicy,
    *,
    fast_ok: bool,
    infer_no_match_fn: Callable[
        [ColumnCalibrationContext, Sequence[ScoredCandidate], CalibrationParams],
        tuple[NoMatchCategory, str],
    ],
    to_mapping_fn: Callable[[int, ScoredCandidate, SelectionStatus], CandidateMapping],
    build_summary_fn: Callable[
        [
            str,
            SelectionStatus,
            Sequence[CandidateMapping],
            ReviewReason | None,
            NoMatchCategory | None,
        ],
        str,
    ],
    outcome_cls: type[CalibrationOutcome],
) -> CalibrationOutcome:
    """Select MATCHED/AMBIGUOUS/NO_MATCH from C_{1-alpha}(x) preserving the 0.65 Path-A floor."""
    q_hat, eff_alpha = resolve_effective_conformal_quantile(params, policy)
    eff_fast_ok = fast_ok
    reason: ReviewReason | None = None
    choices: list[CandidateMapping] = []
    cat: NoMatchCategory | None = None
    detail: str | None = None
    rejected: CandidateMapping | None = None

    def _finish_no_match(
        rule_name: str,
        *,
        set_ids: tuple[str, ...],
        include_null: bool,
    ) -> CalibrationOutcome:
        nm_cat, nm_detail = infer_no_match_fn(ctx, scored, params)
        nm_rejected = to_mapping_fn(1, scored[0], "NO_MATCH") if scored else None
        nm_summary = build_summary_fn(ctx.column_name, "NO_MATCH", [], None, nm_cat)
        return outcome_cls(
            "NO_MATCH",
            None,
            [],
            p_null,
            nm_cat,
            nm_detail,
            nm_rejected,
            False,
            rule_name,
            nm_summary,
            list(scored),
            any_veto,
            conformal_set_ids=set_ids,
            null_in_conformal_set=include_null,
            conformal_quantile_used=q_hat,
        )

    if ctx.prescreen_category is not None or not scored:
        if ctx.prescreen_category is not None:
            pre_cat, _ = infer_no_match_fn(ctx, scored, params)
            pre_rule = f"prescreen_{pre_cat}"
        else:
            pre_rule = "conformal_no_match"
        return _finish_no_match(pre_rule, set_ids=(), include_null=True)

    cset = build_conformal_prediction_set(scored, p_null, quantile=q_hat, alpha=eff_alpha)
    cset_card = len(cset.candidates) + (1 if cset.include_null else 0)

    if cset_card == 1 and cset.include_null:
        return _finish_no_match("conformal_singleton_null", set_ids=(), include_null=True)

    if cset_card == 1 and not cset.include_null:
        top = cset.candidates[0]
        raw_min_top1 = (
            policy.matched_min_top1_probability
            if policy.matched_min_top1_probability is not None
            else params.matched_min_top1_probability
        )
        eff_min_top1 = max(raw_min_top1, PATH_A_RECEIPT_FLOOR)
        eff_min_lower = (
            policy.matched_min_lower_bound
            if policy.matched_min_lower_bound is not None
            else params.matched_min_lower_bound
        )
        matched = (
            top.probability >= eff_min_top1
            and top.lower >= eff_min_lower
            and ctx.n_eff > 0
            and p_null < params.ambiguous_null_threshold
            and p_null < policy.no_match_threshold
        )
        if matched:
            status: SelectionStatus = "MATCHED"
            choices = [to_mapping_fn(1, top, "MATCHED")]
            if choices[0].suggested_predicate == "skos:closeMatch":
                reason = "close_match_nuance"
            rule = "conformal_singleton_matched"
        else:
            eff_fast_ok = False
            if top.probability < params.min_top1_probability or p_null >= policy.no_match_threshold:
                return _finish_no_match(
                    "conformal_below_floor_no_match",
                    set_ids=cset.candidate_ids,
                    include_null=False,
                )
            status = "AMBIGUOUS"
            choices = [to_mapping_fn(1, top, "AMBIGUOUS")]
            reason = _infer_ambiguous_reason(ctx, p_null, params, 1)
            rule = "conformal_singleton_below_path_a_floor"
    elif cset_card >= 2:
        eff_fast_ok = False
        if (
            cset.include_null
            and p_null >= policy.no_match_threshold
            and cset.candidates
            and cset.candidates[0].probability < params.min_top1_probability
        ):
            return _finish_no_match(
                "conformal_null_dominated_no_match",
                set_ids=cset.candidate_ids,
                include_null=True,
            )
        status = "AMBIGUOUS"
        max_out = (
            policy.max_choices
            if "max_choices" in policy.model_fields_set
            else _DEFAULT_CONFORMAL_CHOICES_CAP
        )
        chosen = cset.candidates[: max(0, max_out)]
        choices = [to_mapping_fn(rank, sc, "AMBIGUOUS") for rank, sc in enumerate(chosen, 1)]
        reason = _infer_ambiguous_reason(ctx, p_null, params, len(chosen))
        rule = "conformal_ambiguous_set"
    else:
        eff_fast_ok = False
        if (
            p_null < policy.no_match_threshold
            and scored[0].probability >= params.min_top1_probability
        ):
            status = "AMBIGUOUS"
            chosen_empty = scored[: max(0, policy.max_choices)]
            choices = [
                to_mapping_fn(rank, sc, "AMBIGUOUS") for rank, sc in enumerate(chosen_empty, 1)
            ]
            reason = _infer_ambiguous_reason(ctx, p_null, params, len(chosen_empty))
            rule = "conformal_empty_set_ambiguous"
        else:
            return _finish_no_match(
                "conformal_empty_set_no_match",
                set_ids=(),
                include_null=False,
            )

    summary = build_summary_fn(ctx.column_name, status, choices, reason, cat)
    return outcome_cls(
        status,
        reason,
        choices,
        p_null,
        cat,
        detail,
        rejected,
        eff_fast_ok,
        rule,
        summary,
        list(scored),
        any_veto,
        conformal_set_ids=cset.candidate_ids,
        null_in_conformal_set=cset.include_null,
        conformal_quantile_used=q_hat,
    )


__all__ = [
    "PATH_A_RECEIPT_FLOOR",
    "CalibrationPolicy",
    "ConformalPredictionSet",
    "build_conformal_prediction_set",
    "compute_nonconformity_score",
    "compute_split_conformal_quantile",
    "is_conformal_mode_active",
    "resolve_effective_conformal_quantile",
    "select_conformal_outcome",
]
