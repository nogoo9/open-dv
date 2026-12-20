"""Plain-English conformance Guided UX templates, error copy, and decision-card builders."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from opendv.models.diagnostics import (
    ClarificationQuestion,
    HorizonOptionSpec,
    VerifierDiagnostic,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ProblemDetails,
)
from opendv.models.pii_tokenizer import strip_pii_spans
from opendv.models.wire_dtos_vault import GuidedDecisionCard

CONFORMANCE_HOLD_OPTIONS: tuple[HorizonOptionSpec, ...] = (
    HorizonOptionSpec(
        option_id="conform_staging_key",
        label="Conform Staging Key",
        description="Align source key columns to match the shared enterprise identifier format.",
        implications="Unifies this table with the shared enterprise entity across future waves.",
    ),
    HorizonOptionSpec(
        option_id="bridge_id_crosswalk",
        label="Bridge via ID Crosswalk",
        description="Keep identifiers locally scoped and connect records through an ID crosswalk.",
        implications="Lets your project seal independently while linking records additively later.",
    ),
    HorizonOptionSpec(
        option_id="distinct_domain_concept",
        label="Distinct Domain Concept",
        description="Treat this table as a separate domain concept that does not merge.",
        implications="Keeps this concept isolated with no shared enterprise key mapping.",
    ),
)

CONFORMANCE_FALLBACK_TEMPLATES: dict[str, dict[str, str]] = {
    "conformance_hold": {
        "title": "Confirm shared business key alignment for {entity_label}",
        "summary": (
            "Source tables for {entity_label} match an enterprise standard below full certainty "
            "or share key shapes with another business concept. Choose how to align them."
        ),
        "why_it_matters": (
            "Aligning shared business identifiers prevents cross-domain joins from breaking "
            "or merging unrelated records."
        ),
    },
    "DV-CONF-001": {
        "title": "Shared business key rules mismatch for {entity_label}",
        "summary": (
            "Key columns or key formatting rules for {entity_label} do not match the shared "
            "enterprise contract."
        ),
        "why_it_matters": (
            "Shared enterprise entities must use identical key definitions and formatting rules "
            "so records join reliably across teams."
        ),
    },
    "DV-CONF-002": {
        "title": "Unmerged concept {entity_label} must remain locally scoped",
        "summary": (
            "An unmerged entity for {entity_label} overlaps an enterprise standard and cannot "
            "claim global scope directly."
        ),
        "why_it_matters": (
            "Keeping unmerged entities locally scoped prevents conflicting global identifiers "
            "and allows safe linking later."
        ),
    },
    "DV-CONF-003": {
        "title": "Direct cross-project table reference blocked for {entity_label}",
        "summary": (
            "{entity_label} references an upstream raw attribute table directly instead of "
            "using a published port view."
        ),
        "why_it_matters": (
            "Published port views shield downstream models when upstream teams add extension "
            "columns in future waves."
        ),
    },
    "DV-CONF-004": {
        "title": "Mounted upstream contract superseded for {entity_label}",
        "summary": (
            "An upstream domain published a breaking update or removed an exposed field used by "
            "{entity_label}."
        ),
        "why_it_matters": (
            "Building against an outdated upstream contract risks missing fields or broken "
            "cross-team joins."
        ),
    },
    CONFORMANCE_CONTRACT_VIOLATION: {
        "title": "Enterprise conformance check failed for {entity_label}",
        "summary": (
            "A business key definition, scope setting, or cross-project reference for "
            "{entity_label} conflicts with the enterprise contract."
        ),
        "why_it_matters": (
            "Resolving contract mismatches keeps shared cross-team joins consistent across waves."
        ),
    },
    MOUNTED_EPOCH_SUPERSEDED: {
        "title": "Mounted upstream contract out of date for {entity_label}",
        "summary": (
            "The pinned upstream snapshot for {entity_label} has been superseded by a breaking "
            "contract change."
        ),
        "why_it_matters": (
            "Upgrading the mounted contract ensures downstream queries match the current upstream "
            "port fields."
        ),
    },
}

CONFORMANCE_PROBLEM_COPY: dict[str, tuple[str, str, str, bool]] = {
    MOUNTED_EPOCH_SUPERSEDED: (
        "Mounted Upstream Contract Superseded",
        "An upstream domain published a breaking change or removed an exposed field used by "
        "this project.",
        "Run project mount diff to review upstream changes and upgrade your mounted contract "
        "before rebuilding.",
        True,
    ),
    CONFORMANCE_CONTRACT_VIOLATION: (
        "Shared Enterprise Contract Check Failed",
        "A business key definition, scope setting, or cross-project reference does not align "
        "with the enterprise contract.",
        "Conform your staging keys to the shared contract, or keep this entity locally scoped "
        "and link via an ID crosswalk.",
        True,
    ),
    "DV-CONF-001": (
        "Shared Business Key Rules Mismatch",
        "Key columns or key formatting rules do not match the shared enterprise contract.",
        "Align the staging key columns and types with the enterprise contract, or keep local "
        "scope via an ID crosswalk.",
        True,
    ),
    "DV-CONF-002": (
        "Unmerged Concept Requires Local Scope",
        "An unmerged entity overlaps an enterprise standard and must remain locally scoped.",
        "Switch this concept to local scope and bridge it via an ID crosswalk, or conform its "
        "keys to the shared contract.",
        True,
    ),
    "DV-CONF-003": (
        "Direct Cross-Project Table Reference Blocked",
        "A cross-project model referenced a raw upstream table directly instead of using a "
        "published port view.",
        "Bind the cross-project model to the published upstream port view.",
        True,
    ),
    "DV-CONF-004": (
        "Mounted Upstream Contract Out of Date",
        "A mounted upstream contract was superseded by a breaking update or field removal.",
        "Inspect upstream differences with project mount diff and upgrade the mounted contract.",
        True,
    ),
}

_RULE_OPTIONS: dict[str, tuple[str, tuple[HorizonOptionSpec, ...]]] = {
    "DV-CONF-001": ("conform_staging_key", CONFORMANCE_HOLD_OPTIONS),
    "DV-CONF-002": (
        "bridge_id_crosswalk",
        (CONFORMANCE_HOLD_OPTIONS[1], CONFORMANCE_HOLD_OPTIONS[0], CONFORMANCE_HOLD_OPTIONS[2]),
    ),
    "DV-CONF-003": (
        "use_published_port_view",
        (
            HorizonOptionSpec(
                option_id="use_published_port_view",
                label="Use Published Port View",
                description="Point the cross-project model to the upstream published port view.",
                implications="Preserves stability when upstream teams add extension columns.",
            ),
            CONFORMANCE_HOLD_OPTIONS[1],
        ),
    ),
    "DV-CONF-004": (
        "upgrade_mounted_contract",
        (
            HorizonOptionSpec(
                option_id="upgrade_mounted_contract",
                label="Upgrade Mounted Contract",
                description="Review upstream changes with mount diff and pin the newer contract.",
                implications="Aligns downstream queries with the updated upstream schema.",
            ),
            CONFORMANCE_HOLD_OPTIONS[1],
        ),
    ),
}


def resolve_conformance_problem_copy(
    problem: ProblemDetails,
    safe_label_fn: Callable[[str, str], str],
    has_jargon_fn: Callable[[str], bool],
) -> tuple[str, str, str, bool] | None:
    """Return (plain_title, plain_summary, next_step, can_retry) for conformance ProblemDetails."""
    ctx = problem.context or {}
    rule_id = str(ctx.get("rule_id") or "")
    if not rule_id and problem.diagnostics:
        for d in problem.diagnostics:
            if d.rule_id in CONFORMANCE_PROBLEM_COPY:
                rule_id = d.rule_id
                break
    reason = str(ctx.get("reason") or "")
    key = (
        rule_id
        if rule_id in CONFORMANCE_PROBLEM_COPY
        else (reason if reason in CONFORMANCE_PROBLEM_COPY else "")
    )
    if not key:
        return None
    title, summary, next_step, can_retry = CONFORMANCE_PROBLEM_COPY[key]
    raw_ent = str(
        ctx.get("entity_name")
        or (problem.diagnostics[0].entity_name if problem.diagnostics else "")
    )
    if raw_ent:
        lbl = safe_label_fn(raw_ent, "")
        if lbl and not has_jargon_fn(lbl):
            summary = f"{summary} (Affected concept: {lbl}.)"
    return (title, summary, next_step, can_retry)


def build_conformance_hold_card(
    q: ClarificationQuestion,
    *,
    source_step: Literal["step4", "step6_hold"],
    safe_label_fn: Callable[[str, str], str],
    sanitize_fn: Callable[[str, str], str],
    filter_rows_fn: Callable[[list[str], int], list[str]],
    has_jargon_fn: Callable[[str], bool],
) -> GuidedDecisionCard:
    """Project a Pattern-Family conformance ClarificationQuestion into a GuidedDecisionCard."""
    label = safe_label_fn(q.concept_name, "this shared concept")
    tpl = CONFORMANCE_FALLBACK_TEMPLATES["conformance_hold"]
    title = sanitize_fn(q.title, tpl["title"].format(entity_label=label))
    summary = sanitize_fn(q.prompt, tpl["summary"].format(entity_label=label))
    why = sanitize_fn(q.impact_if_locked, tpl["why_it_matters"].format(entity_label=label))
    opts = (
        [
            HorizonOptionSpec(
                option_id=o.option_id,
                label=sanitize_fn(o.label, o.label),
                description=sanitize_fn(o.description, o.label),
                implications=sanitize_fn(o.implications, "Applies this alignment choice."),
                operator_hint=(
                    o.operator_hint
                    if o.operator_hint and not has_jargon_fn(o.operator_hint)
                    else None
                ),
            )
            for o in q.options
        ]
        if q.options
        else list(CONFORMANCE_HOLD_OPTIONS)
    )
    opt_ids = {o.option_id for o in opts}
    rec_id = (
        q.recommended_answer
        if q.recommended_answer and q.recommended_answer in opt_ids
        else opts[0].option_id
    )
    tech: dict[str, str | int | list[str]] = {
        "question_id": q.question_id,
        "source_agent": q.source_agent,
        "risk_category": q.risk_category or "conformance_pattern_family",
        "raw_title": strip_pii_spans(q.title, strip_placeholders=True),
        "raw_prompt": strip_pii_spans(q.prompt, strip_placeholders=True),
    }
    if q.scope_entities:
        tech["scope_entities"] = [
            strip_pii_spans(x, strip_placeholders=True) for x in q.scope_entities
        ]
    if q.scope_tables:
        tech["scope_tables"] = [
            strip_pii_spans(x, strip_placeholders=True) for x in q.scope_tables
        ]
    return GuidedDecisionCard(
        card_id=f"step4-{q.question_id}" if source_step == "step4" else q.question_id,
        source_step=source_step,
        source_agent=q.source_agent,
        title=title,
        plain_summary=summary,
        why_it_matters=why,
        lock_in_option_label=opts[0].label,
        flexible_option_label=opts[1].label if len(opts) > 1 else "",
        recommended_option_id=rec_id,
        options=opts,
        sample_evidence=filter_rows_fn(q.sample_rows, 5),
        technical_details=tech,
    )


def build_conformance_diagnostic_card(
    diag: VerifierDiagnostic,
    *,
    safe_label_fn: Callable[[str, str], str],
) -> GuidedDecisionCard:
    """Project DV-CONF-001..004 diagnostics into a plain-English GuidedDecisionCard."""
    label = safe_label_fn(diag.entity_name, "this shared concept")
    tpl = CONFORMANCE_FALLBACK_TEMPLATES.get(
        diag.rule_id, CONFORMANCE_FALLBACK_TEMPLATES[CONFORMANCE_CONTRACT_VIOLATION]
    )
    rec_id, opts = _RULE_OPTIONS.get(
        diag.rule_id, ("conform_staging_key", CONFORMANCE_HOLD_OPTIONS)
    )
    conflict_ids = list(dict.fromkeys(diag.conflicting_decision_ids))
    tech: dict[str, str | int | list[str]] = {
        "gate": diag.gate,
        "rule_id": diag.rule_id,
        "entity_name": strip_pii_spans(diag.entity_name, strip_placeholders=True),
        "severity": diag.severity,
        "raw_message": strip_pii_spans(diag.message, strip_placeholders=True),
    }
    if conflict_ids:
        tech["conflicting_decision_ids"] = conflict_ids
    if diag.concept_uri:
        tech["concept_uri"] = strip_pii_spans(diag.concept_uri, strip_placeholders=True)
    return GuidedDecisionCard(
        card_id=f"conf-{diag.rule_id}-{diag.entity_name}",
        source_step="step6_v6b",
        source_agent="verifier",
        is_non_waivable_conflict=bool(conflict_ids),
        conflicting_decision_ids=conflict_ids,
        title=tpl["title"].format(entity_label=label),
        plain_summary=tpl["summary"].format(entity_label=label),
        why_it_matters=tpl["why_it_matters"].format(entity_label=label),
        lock_in_option_label=opts[0].label,
        flexible_option_label=opts[1].label if len(opts) > 1 else "",
        recommended_option_id=rec_id,
        options=list(opts),
        sample_evidence=[],
        technical_details=tech,
    )


__all__ = [
    "CONFORMANCE_FALLBACK_TEMPLATES",
    "CONFORMANCE_HOLD_OPTIONS",
    "CONFORMANCE_PROBLEM_COPY",
    "build_conformance_diagnostic_card",
    "build_conformance_hold_card",
    "resolve_conformance_problem_copy",
]
