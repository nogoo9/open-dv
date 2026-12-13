"""Pure math, token-normalization, and steward-summary helpers for calibration (Layer-2a)."""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING

from opendv.models._ident_split import split_unicode_identifier
from opendv.models.grounding import (
    ArchetypeKind,
    CandidateMapping,
    ConfidenceInterval,
    NoMatchCategory,
    ReviewReason,
    SelectionStatus,
)
from opendv.models.grounding_spi import CalibrationParams, TableRerankAssignment

if TYPE_CHECKING:
    pass

_EPS = 1e-6
_CLOSE_PROB = 0.45
_CHANNELS = ("lex", "surface", "shape_range", "anchor", "dense", "agent")
_JARGON_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(DV-(?:STR|DYN|COL|AST|EVO|AP|G)-\d*|ONT-(?:AP|EVO)-\d+"
    r"|ALG\.?\s*A\.[1-9][ab]?|EVAL-(?:AST|RUN|FMT)-\d+|(?:TRAP|BRK|KEY|TMP|INV|EVO)-\d+"
    r"|BKCC|CDK|CEGAR|SQLGlot|Hash[\s_]*Diff|TIER_U3)(?![A-Za-z0-9])"
)
_SUFFIX_BY_ARCH: dict[str, frozenset[str]] = {
    "temporal": frozenset({"dt", "dts", "ts", "utc"}),
    "code_classifier": frozenset({"cd", "code"}),
    "identifier": frozenset({"id", "num", "code"}),
}
_BOOL_SUFFIXES = frozenset({"flg", "flag", "ind"})


def _clamp(val: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return 0.0 if not math.isfinite(val) else max(lo, min(hi, val))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0.0 else (z := math.exp(x)) / (1.0 + z)


def _split_tokens(text: str) -> list[str]:
    return split_unicode_identifier(text, split_digits=False)


def normalize_property_label(label: str) -> list[str]:
    toks = _split_tokens(label)
    return toks[1:] if len(toks) > 1 and toks[0] in ("has", "is") else toks


def normalize_column_tokens(
    column_name: str, *, archetype: ArchetypeKind | None, is_boolean_datatype: bool = False
) -> list[str]:
    toks = _split_tokens(column_name)
    if len(toks) <= 1:
        return toks
    suf = _SUFFIX_BY_ARCH.get(archetype or "", _BOOL_SUFFIXES if is_boolean_datatype else None)
    return toks[:-1] if suf and toks[-1] in suf else toks


def build_steward_summary(
    col_name: str,
    status: SelectionStatus,
    choices: Sequence[CandidateMapping],
    review_reason: ReviewReason | None,
    no_match_category: NoMatchCategory | None,
) -> str:
    """Build a plain-English steward summary free of internal verifier/rule jargon."""
    col = _JARGON_RE.sub("business field", col_name)
    if status in ("MATCHED", "AMBIGUOUS") and choices:
        top = choices[0]
        lbl = _JARGON_RE.sub("business term", top.label)
        pct = f"{top.confidence.point:.0%} confidence"
        if status == "MATCHED":
            if review_reason == "close_match_nuance":
                return f"Column '{col}' closely matches '{lbl}' ({pct}); confirm exact scope."
            return f"Column '{col}' matched '{lbl}' ({pct})."
        why = (review_reason or "wide_confidence_interval").replace("_", " ")
        return f"Column '{col}' needs review ({why}); leading option is '{lbl}' ({pct})."
    cat = (no_match_category or "out_of_vocabulary_domain").replace("_", " ")
    return f"Column '{col}' did not match a standard term ({cat})."


def compute_phi_lex(lex_score: float) -> float:
    return _clamp(2.0 * lex_score - 1.0)


def compute_phi_anchor(base_anchor: float, inverse_direction_score: float) -> float:
    return _clamp(base_anchor + inverse_direction_score)


def compute_phi_dense(dense_score: float) -> float:
    """Map dense cosine score in [0.0, 1.0] into [-1.0, 1.0]."""
    return _clamp(2.0 * max(0.0, dense_score) - 1.0)


def compute_phi_agent(
    candidate_idx: int, assignment: TableRerankAssignment, *, w_agent: float = 1.0
) -> tuple[float, float]:
    conf = _clamp(assignment.confidence, 0.0, 1.0)
    if assignment.abstain:
        return (-0.5 * conf, w_agent * (0.5 + conf))
    return (conf if candidate_idx == assignment.selected_index else -conf, 0.0)


def compute_sigma_disagree(
    phi: Mapping[str, float], m_obs: AbstractSet[str], m_active: AbstractSet[str]
) -> float:
    vals = [
        phi[m]
        for m in _CHANNELS
        if m in m_obs and m in m_active and not (m == "anchor" and phi[m] == 0.0)
    ]
    return 0.0 if len(vals) < 2 else statistics.pstdev(vals)


def compute_sigma_eff(
    params: CalibrationParams, n_eff: int, rho_mod: float, sigma_disagree: float
) -> float:
    n_cap = min(params.max_effective_sample_count, max(0, n_eff))
    return (
        params.sigma_base
        + params.alpha_n / math.sqrt(n_cap + 1.0)
        + params.alpha_mod * (1.0 - rho_mod)
        + params.alpha_disagree * sigma_disagree
    )


def compute_logit_normal_ci(
    prob: float, sigma_eff: float, params: CalibrationParams, *, ci_level: float = 0.90
) -> ConfidenceInterval:
    p_safe = min(1.0, max(0.0, prob))
    p_c = min(1.0 - _EPS, max(_EPS, p_safe))
    lp = math.log(p_c / (1.0 - p_c))
    z = statistics.NormalDist().inv_cdf((1.0 + ci_level) / 2.0)
    hw = params.c_cal * z * max(0.0, sigma_eff)
    return ConfidenceInterval(
        point=p_safe,
        lower=min(p_safe, _sigmoid(lp - hw)),
        upper=max(p_safe, _sigmoid(lp + hw)),
        level=ci_level,
        calibration_mode=params.calibration_mode,
    )


__all__ = [
    "_CHANNELS",
    "_CLOSE_PROB",
    "_EPS",
    "_clamp",
    "build_steward_summary",
    "compute_logit_normal_ci",
    "compute_phi_agent",
    "compute_phi_anchor",
    "compute_phi_dense",
    "compute_phi_lex",
    "compute_sigma_disagree",
    "compute_sigma_eff",
    "normalize_column_tokens",
    "normalize_property_label",
]
