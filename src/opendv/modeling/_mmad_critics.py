"""Anti-sycophancy M-MAD rubric gating, cross-provider pairing, and critic anonymization."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal

from pydantic import ValidationError

from opendv.modeling.ports import ModelingHarnessPort
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy
from opendv.models.project import HarnessProvider
from opendv.models.wire_dtos_vault import (
    HorizonCriticVerdict,
    SemanticCriticSubscores,
    SemanticCriticVerdict,
)

MMAD_MIN_AXIS_FLOOR: Final[int] = 70
MMAD_PRIVACY_AXIS_FLOOR: Final[int] = 85
MMAD_AXIS_HEADLINE_SLACK: Final[int] = 15
MMAD_BREACH_SCORE_CAP: Final[int] = 84

_MODEL_ANON_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"claude-(?:opus|sonnet|haiku)-[a-z0-9]+(?:[.-][a-z0-9]+)*"
    r"|claude-cli"
    r"|claude-[a-z0-9]+(?:[.-][a-z0-9]+)*"
    r"|gemini-2\.5-[a-z0-9]+(?:[.-][a-z0-9]+)*"
    r"|gemini-3\.[a-z0-9]+(?:[.-][a-z0-9]+)*"
    r"|gemini-4-[a-z0-9]+(?:[.-][a-z0-9]+)*"
    r"|gemini-[0-9][a-z0-9]*(?:[.-][a-z0-9]+)*"
    r"|Gemini\s+[0-9]+(?:\.[0-9]+)?"
    r"(?:\s+(?:Neon|Argon|Carbon|Hydrogen|Helium|Lithium|Beryllium|Boron|Nitrogen|Oxygen|Fluorine|Silicon|Flash|Pro|Ultra|Nano|Lite))?"
    r"(?:\s*\((?:High|Medium|Low)\))?"
    r"|gpt-4[a-z0-9]*(?:[.-][a-z0-9]+)*"
    r"|o[13]-[a-z0-9]+(?:[.-][a-z0-9]+)*"
    r"|Google\s+DeepMind"
    r"|Google\s+AI"
    r"|Antigravity"
    r"|Anthropic"
    r"|ChatGPT"
    r"|OpenAI"
    r"|Claude"
    r"|Gemini"
    r"|agy"
    r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

_ABSORBED_NATIVE_PREFIXES: tuple[str, ...] = (
    "ABSORBED_NATIVELY",
    "sat_*_ext",
    "sal_*",
    "sat_*_pii",
    "EVO-02",
    "EVO-03",
)
_ABSORBED_NATIVE_RE = re.compile(
    r"(?i)(?:\bABSORBED_NATIVELY\b|\bEVO-0[23]\b|\bsat_[a-z0-9_]+_ext(?:_v\d+)?\b"
    r"|\bsal_[a-z0-9_]+\b|\bsat_[a-z0-9_]+_pii(?:_v\d+)?\b)"
)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def provider_family(provider: HarnessProvider | str) -> str:
    """Map concrete HarnessProvider or provider string to canonical family."""
    norm = str(provider).strip().lower()
    if norm in ("agy", "gemini"):
        return "gemini"
    if norm in ("claude", "claude-cli"):
        return "claude"
    return norm


def are_orthogonal_providers(
    primary: HarnessProvider | str,
    secondary: HarnessProvider | str,
) -> bool:
    """Return True when primary and secondary belong to distinct provider families."""
    return provider_family(primary) != provider_family(secondary)


def resolve_effective_critic_harness(
    primary_harness: ModelingHarnessPort,
    secondary_critic_harness: ModelingHarnessPort | None,
    *,
    mode: Literal["auto", "required", "disabled"] = "auto",
    run_id: str | None = None,
) -> tuple[ModelingHarnessPort, bool]:
    """Select active critic harness and paired flag according to cross_provider_critics mode."""
    if mode == "disabled":
        return (primary_harness, False)
    if secondary_critic_harness is not None:
        paired = are_orthogonal_providers(
            primary_harness.provider_name,
            secondary_critic_harness.provider_name,
        )
        if mode == "required" and not paired:
            raise OpenDVError(
                "cross_provider_critics='required' requires an orthogonal critic provider family.",
                error_code=ErrorCode.AGENT_NOT_CONFIGURED,
                run_id=run_id,
            )
        return (secondary_critic_harness, paired)
    if mode == "required":
        raise OpenDVError(
            "cross_provider_critics='required' but no secondary critic harness is configured.",
            error_code=ErrorCode.AGENT_NOT_CONFIGURED,
            run_id=run_id,
        )
    return (primary_harness, False)


def anonymize_critic_payload(text: str) -> str:
    """Scrub model IDs and provider/vendor/harness names into '[REDACTED_MODEL]' safely."""
    if not text:
        return text
    return _MODEL_ANON_RE.sub("[REDACTED_MODEL]", text)


def scrub_serialized_value(value: Any) -> Any:
    """Recursively anonymize model/provider tokens inside serialized JSON-compatible structures."""
    if isinstance(value, str):
        return anonymize_critic_payload(value)
    if isinstance(value, list):
        return [scrub_serialized_value(item) for item in value]
    if isinstance(value, dict):
        return {k: scrub_serialized_value(v) for k, v in value.items()}
    return value


def anonymize_horizon_verdict(verdict: HorizonCriticVerdict) -> HorizonCriticVerdict:
    """Scrub self-identifying provider/model tokens across HorizonCriticVerdict text fields."""
    scrubbed_questions = [
        q.model_copy(
            update={
                "title": anonymize_critic_payload(q.title),
                "prompt": anonymize_critic_payload(q.prompt),
                "impact_summary": anonymize_critic_payload(q.impact_summary),
                "options": [
                    opt.model_copy(
                        update={
                            "label": anonymize_critic_payload(opt.label),
                            "description": anonymize_critic_payload(opt.description),
                            "implications": anonymize_critic_payload(opt.implications),
                            "operator_hint": (
                                anonymize_critic_payload(opt.operator_hint)
                                if opt.operator_hint is not None
                                else None
                            ),
                        }
                    )
                    for opt in q.options
                ],
            }
        )
        for q in verdict.bucket_b_questions
    ]
    scrubbed_promoted = [
        pc.model_copy(
            update={
                "title": anonymize_critic_payload(pc.title),
                "rationale": anonymize_critic_payload(pc.rationale),
                "citation_quote": (
                    anonymize_critic_payload(pc.citation_quote)
                    if pc.citation_quote is not None
                    else None
                ),
                "brk_code": anonymize_critic_payload(pc.brk_code),
            }
        )
        for pc in verdict.promoted_constraints
    ]
    return verdict.model_copy(
        update={
            "absorbed_natively": [anonymize_critic_payload(x) for x in verdict.absorbed_natively],
            "bucket_c_watchlist": [anonymize_critic_payload(x) for x in verdict.bucket_c_watchlist],
            "bucket_b_questions": scrubbed_questions,
            "promoted_constraints": scrubbed_promoted,
        }
    )


def apply_mmad_rubric_gate(
    verdict: SemanticCriticVerdict,
    *,
    policy: CegarPolicy = "balanced",
) -> SemanticCriticVerdict:
    """Enforce deterministic M-MAD subscore floor bounds and anonymize findings/rejected_waivers."""
    findings = [anonymize_critic_payload(item) for item in verdict.findings]
    rejected = {k: anonymize_critic_payload(v) for k, v in verdict.rejected_waivers.items()}
    if verdict.subscores is None:
        return verdict.model_copy(update={"findings": findings, "rejected_waivers": rejected})

    sub = verdict.subscores
    axes = (
        sub.entity_grain_fidelity,
        sub.relationship_role_semantics,
        sub.temporal_bitemporal_rigor,
        sub.privacy_governance_isolation,
        sub.analytical_survivorship_readiness,
    )
    effective = min(verdict.score, round(sum(axes) / 5), min(axes) + MMAD_AXIS_HEADLINE_SLACK)

    axis_checks = (
        ("entity_grain_fidelity", sub.entity_grain_fidelity, MMAD_MIN_AXIS_FLOOR),
        ("relationship_role_semantics", sub.relationship_role_semantics, MMAD_MIN_AXIS_FLOOR),
        ("temporal_bitemporal_rigor", sub.temporal_bitemporal_rigor, MMAD_MIN_AXIS_FLOOR),
        ("privacy_governance_isolation", sub.privacy_governance_isolation, MMAD_PRIVACY_AXIS_FLOOR),
        (
            "analytical_survivorship_readiness",
            sub.analytical_survivorship_readiness,
            MMAD_MIN_AXIS_FLOOR,
        ),
    )
    breaches = [f"{name}={val} (< {floor})" for name, val, floor in axis_checks if val < floor]
    if breaches:
        v7_floor = CEGAR_POLICY_SPECS[policy].v7_floor
        cap = (
            min(MMAD_BREACH_SCORE_CAP, v7_floor - 1)
            if v7_floor is not None
            else MMAD_BREACH_SCORE_CAP
        )
        effective = min(effective, cap)
        gate_msg = f"[M-MAD Gate] Subscore floor breach: {', '.join(breaches)}."
        if gate_msg not in findings:
            findings.append(gate_msg)

    return verdict.model_copy(
        update={
            "score": max(0, min(100, effective)),
            "findings": findings,
            "rejected_waivers": rejected,
        }
    )


def _matches_absorbed_native(item: str, absorbed_natively: Sequence[str]) -> bool:
    if _ABSORBED_NATIVE_RE.search(item):
        return True
    for pat in (*_ABSORBED_NATIVE_PREFIXES, *absorbed_natively):
        clean = pat.strip()
        if not clean:
            continue
        if "*" in clean or "?" in clean:
            body = re.escape(clean).replace(r"\*", r"[A-Za-z0-9_]*").replace(r"\?", r"[A-Za-z0-9_]")
            if re.search(rf"(?i)(?<![A-Za-z0-9_]){body}(?![A-Za-z0-9_])", item) or clean in item:
                return True
        elif re.search(rf"(?i)(?<![A-Za-z0-9_]){re.escape(clean)}(?![A-Za-z0-9_])", item):
            return True
    return False


def _extract_json_payload(raw_text: str) -> Any:
    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("empty text output")
    fence_match = _JSON_FENCE_RE.search(stripped)
    candidate = fence_match.group(1) if fence_match else stripped
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            return json.loads(candidate[start : end + 1])
        raise


def parse_critic_verdict[TVerdict: (SemanticCriticVerdict, HorizonCriticVerdict)](
    turn_result: Any,
    schema_cls: type[TVerdict],
    *,
    agent_id: str,
    run_id: str,
) -> TVerdict:
    """Safely parse SemanticCriticVerdict or HorizonCriticVerdict from turn output."""
    raw = getattr(turn_result, "structured_output", None)
    if isinstance(raw, schema_cls):
        return raw
    try:
        if isinstance(raw, Mapping):
            return schema_cls.model_validate(raw)
        if isinstance(raw, str) and raw.strip():
            return schema_cls.model_validate(_extract_json_payload(raw))
        if raw is not None:
            return schema_cls.model_validate(raw)
        text_output = getattr(turn_result, "text_output", "")
        if isinstance(text_output, str) and text_output.strip():
            return schema_cls.model_validate(_extract_json_payload(text_output))
    except (ValidationError, ValueError, TypeError) as exc:
        raise OpenDVError(
            f"Critic '{agent_id}' returned malformed {schema_cls.__name__}: {exc}",
            error_code=ErrorCode.AGENT_EXECUTION_FAILED,
            run_id=run_id,
        ) from exc
    raise OpenDVError(
        f"Critic '{agent_id}' returned empty structured output for {schema_cls.__name__}.",
        error_code=ErrorCode.AGENT_EXECUTION_FAILED,
        run_id=run_id,
    )


def normalize_horizon_verdict(verdict: HorizonCriticVerdict) -> HorizonCriticVerdict:
    """Filter native-absorbed items from watchlist and enforce fast-path classification."""
    clean_watchlist = [
        item
        for item in verdict.bucket_c_watchlist
        if not _matches_absorbed_native(item, verdict.absorbed_natively)
    ]
    if verdict.score >= 85 and not verdict.bucket_a_ops and not verdict.bucket_b_questions:
        return verdict.model_copy(
            update={"classification": "REASONABLY_STABLE", "bucket_c_watchlist": clean_watchlist}
        )
    if verdict.bucket_b_questions or (verdict.score < 85 and not verdict.bucket_a_ops):
        return verdict.model_copy(
            update={
                "classification": "HUMAN_REVIEW_REQUIRED",
                "bucket_c_watchlist": clean_watchlist,
            }
        )
    if verdict.bucket_a_ops:
        return verdict.model_copy(
            update={"classification": "NEEDS_STEER", "bucket_c_watchlist": clean_watchlist}
        )
    return verdict.model_copy(update={"bucket_c_watchlist": clean_watchlist})


def merge_cluster_verdicts_core(
    *,
    all_core: set[str],
    audited_owned: set[str],
    total_partitions: int,
    items: Sequence[tuple[Sequence[str], SemanticCriticVerdict]],
    known_ir_wids: set[str],
    policy: CegarPolicy = "balanced",
    cross_provider_paired: bool = False,
) -> SemanticCriticVerdict:
    """Merge per-cluster SemanticCriticVerdicts and apply M-MAD + coverage gating."""
    cov = max(0.0, min(1.0, len(audited_owned) / len(all_core) if all_core else 1.0))
    subs = [v.subscores for _, v in items if v.subscores is not None]
    merged_subs = (
        SemanticCriticSubscores(
            entity_grain_fidelity=min(s.entity_grain_fidelity for s in subs),
            relationship_role_semantics=min(s.relationship_role_semantics for s in subs),
            temporal_bitemporal_rigor=min(s.temporal_bitemporal_rigor for s in subs),
            privacy_governance_isolation=min(s.privacy_governance_isolation for s in subs),
            analytical_survivorship_readiness=min(
                s.analytical_survivorship_readiness for s in subs
            ),
        )
        if subs
        else None
    )

    findings: list[str] = []
    seen_f: set[str] = set()
    rej: dict[str, str] = {}
    qs: list[ClarificationQuestion] = []
    seen_q: set[str] = set()
    owners_by_wid: dict[str, list[SemanticCriticVerdict]] = defaultdict(list)

    for owned_wids, v in items:
        for f in v.findings:
            if (cf := anonymize_critic_payload(f)) and cf not in seen_f:
                seen_f.add(cf)
                findings.append(cf)
        for wid, reason in v.rejected_waivers.items():
            rej.setdefault(wid, anonymize_critic_payload(reason))
        for q in v.interrupt_questions:
            if q.question_id not in seen_q and len(qs) < 3:
                seen_q.add(q.question_id)
                qs.append(q)
        for wid in owned_wids:
            owners_by_wid[wid].append(v)

    acc_wids: list[str] = []
    seen_w: set[str] = set()
    for _, v in items:
        for wid in v.accepted_waiver_ids:
            if wid in seen_w or wid in rej:
                continue
            seen_w.add(wid)
            owners = owners_by_wid.get(wid)
            if (owners and all(wid in ov.accepted_waiver_ids for ov in owners)) or (
                not owners
                and wid not in known_ir_wids
                and all(wid in av.accepted_waiver_ids for _, av in items)
            ):
                acc_wids.append(wid)

    gated = apply_mmad_rubric_gate(
        SemanticCriticVerdict(
            score=min((v.score for _, v in items), default=0),
            findings=findings,
            accepted_waiver_ids=acc_wids,
            interrupt_questions=qs,
            subscores=merged_subs,
            rejected_waivers=rej,
            audited_cluster_count=max(1, len(items)),
            entity_coverage_ratio=cov,
            cross_provider_paired=cross_provider_paired,
        ),
        policy=policy,
    )
    v7_floor = CEGAR_POLICY_SPECS[policy].v7_floor
    if cov < 1.0 and v7_floor is not None:
        msg = (
            f"[Cluster Coverage] Audited {len(items)}/{total_partitions} clusters "
            f"({len(audited_owned)}/{len(all_core)} entities = {cov:.1%}); "
            f"capping below {v7_floor}."
        )
        upd_f = list(gated.findings)
        if msg not in upd_f:
            upd_f.append(msg)
        gated = gated.model_copy(
            update={"score": min(gated.score, max(0, v7_floor - 1)), "findings": upd_f}
        )
    return gated


__all__ = [
    "MMAD_AXIS_HEADLINE_SLACK",
    "MMAD_BREACH_SCORE_CAP",
    "MMAD_MIN_AXIS_FLOOR",
    "MMAD_PRIVACY_AXIS_FLOOR",
    "anonymize_critic_payload",
    "anonymize_horizon_verdict",
    "apply_mmad_rubric_gate",
    "are_orthogonal_providers",
    "merge_cluster_verdicts_core",
    "normalize_horizon_verdict",
    "parse_critic_verdict",
    "provider_family",
    "resolve_effective_critic_harness",
    "scrub_serialized_value",
]
