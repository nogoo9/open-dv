"""Step 4 discovery progress SSE emitter, turn/token metrics, and bootstrap helpers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from opendv.agents._pii_redact import redact_telemetry_text
from opendv.agents.ports import RunEventSink
from opendv.grounding.providers.glossary._ref_resolution import TERM_ID_PROMPT_RULE
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import DiscoveryProgressPayload, RunCheckpointRecord, RunStreamEvent
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapTermItem,
    GlossaryBootstrapPacket,
)
from opendv.models.policy import HarnessBudget
from opendv.service.workflows._glossary_packets import _BOOTSTRAP_EXCLUDED_AUDIT_COLS
from opendv.service.workflows._grounding_reranker_helpers import scrub_jargon_and_pii

DiscoveryProgressPhase = Literal[
    "document_scan",
    "phase_a_glossary",
    "steward_glossary_gate",
    "phase_b_grounding",
    "phase_b_reranking",
    "phase_b_doc_enrichment",
    "phase_b_discovery",
    "review_commit",
]
DiscoveryItemKind = Literal["shard", "table", "document", "batch", "concept"]

_MAX_PROGRESS_FRAMES: Final[int] = 250
_MAX_PROGRESS_PAYLOAD_BYTES: Final[int] = 8192
_MAX_RECENT_ITEMS: Final[int] = 50
_PRIOR_TERM_KIND_RANK: Final[dict[str, int]] = {
    "entity": 0,
    "code": 1,
    "party_role": 2,
    "agreement": 2,
    "event": 2,
    "relationship": 3,
    "identifier": 4,
    "attribute": 5,
    "temporal": 5,
    "quantity_measure": 5,
}


@dataclass
class Step4RunMetrics:
    """Accumulated Step 4 turn, token, and token-source telemetry across phases."""

    turns_used: int = 0
    tokens_used: int = 0
    reported_turns: int = 0
    estimated_turns: int = 0

    @property
    def token_count_source(self) -> Literal["reported", "estimated"]:
        """Return 'reported' only when every metered turn reported usage."""
        if (
            self.turns_used > 0
            and self.estimated_turns == 0
            and self.reported_turns == self.turns_used
        ):
            return "reported"
        return "estimated"

    def record_turn(
        self,
        total_tokens: int,
        source: Literal["reported", "estimated"],
        *,
        turns: int = 1,
    ) -> None:
        """Record a completed turn's token count and usage source."""
        inc = max(0, turns)
        self.turns_used += inc
        self.tokens_used += max(0, total_tokens)
        if source == "reported":
            self.reported_turns += inc
        else:
            self.estimated_turns += inc


def _sanitize_progress_text(value: str, *, max_len: int) -> str:
    cleaned = redact_telemetry_text(scrub_jargon_and_pii(value))
    return " ".join(cleaned.split())[:max_len]


def _serialized_payload_bytes(dumped: dict[str, object]) -> int:
    encoded = json.dumps(dumped, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return len(encoded)


def _sanitize_enrichment_metrics(
    raw: Mapping[str, object] | None,
) -> dict[str, int | list[str]] | None:
    if not raw:
        return None
    out: dict[str, int | list[str]] = {}
    for k, v in raw.items():
        if isinstance(v, int) and not isinstance(v, bool):
            out[str(k)] = max(0, v)
        elif isinstance(v, Sequence) and not isinstance(v, (str, bytes)):
            out[str(k)] = [
                cleaned
                for item in v[:30]
                if (cleaned := _sanitize_progress_text(str(item), max_len=120))
            ]
    return out or None


def emit_discovery_progress(
    sink: RunEventSink | None,
    run_id: str | None,
    *,
    phase: DiscoveryProgressPhase,
    stage: str,
    item_kind: DiscoveryItemKind,
    item_label: str,
    completed: int,
    total: int,
    extracted_terms_count: int = 0,
    staged_concepts_count: int = 0,
    recent_items: Sequence[str] = (),
    turns_used: int = 0,
    tokens_used: int = 0,
    refresh_explorer: bool = False,
    enrichment_retrieval_metrics: Mapping[str, object] | None = None,
) -> bool:
    """Sanitize and emit a bounded DiscoveryProgressPayload STAGE_UPDATE event."""
    if sink is None or not run_id or not run_id.strip():
        return False

    can_emit = getattr(sink, "can_emit_progress", None)
    if callable(can_emit):
        if not can_emit(run_id, _MAX_PROGRESS_FRAMES):
            return False
    else:
        counts = getattr(sink, "_progress_counts", None)
        if isinstance(counts, dict) and counts.get(run_id, 0) >= _MAX_PROGRESS_FRAMES:
            return False

    clean_stage = _sanitize_progress_text(stage, max_len=240)
    clean_label = _sanitize_progress_text(item_label, max_len=160)
    sanitized_recent: list[str] = []
    for raw_item in recent_items:
        cleaned_item = _sanitize_progress_text(str(raw_item), max_len=160)
        if cleaned_item:
            sanitized_recent.append(cleaned_item)
        if len(sanitized_recent) >= _MAX_RECENT_ITEMS:
            break
    sanitized_metrics = _sanitize_enrichment_metrics(enrichment_retrieval_metrics)

    while True:
        payload = DiscoveryProgressPayload(
            phase=phase,
            stage=clean_stage,
            item_kind=item_kind,
            item_label=clean_label,
            completed=max(0, completed),
            total=max(0, total),
            extracted_terms_count=max(0, extracted_terms_count),
            staged_concepts_count=max(0, staged_concepts_count),
            recent_items=sanitized_recent,
            turns_used=max(0, turns_used),
            tokens_used=max(0, tokens_used),
            refresh_explorer=refresh_explorer,
            enrichment_retrieval_metrics=sanitized_metrics,
        )
        dumped = payload.model_dump(mode="json")
        if _serialized_payload_bytes(dumped) <= _MAX_PROGRESS_PAYLOAD_BYTES:
            break
        if sanitized_recent:
            sanitized_recent.pop()
            continue
        if sanitized_metrics is not None:
            zmc = sanitized_metrics.get("zero_match_clusters")
            if isinstance(zmc, list) and zmc:
                zmc.pop()
                continue
            sanitized_metrics = None
            continue
        if len(clean_stage) > 32:
            clean_stage = clean_stage[: len(clean_stage) // 2]
            continue
        if len(clean_label) > 16:
            clean_label = clean_label[: len(clean_label) // 2]
            continue
        return False

    current_seq_fn = getattr(sink, "current_seq", None)
    next_seq = (int(current_seq_fn(run_id)) + 1) if callable(current_seq_fn) else 1
    record_fn = getattr(sink, "record_progress_frame", None)
    if callable(record_fn):
        record_fn(run_id)
    else:
        counts = getattr(sink, "_progress_counts", None)
        if isinstance(counts, dict):
            counts[run_id] = counts.get(run_id, 0) + 1

    sink.emit(
        RunStreamEvent(
            seq=next_seq,
            run_id=run_id,
            ts=datetime.now(tz=UTC).isoformat(),
            event_type="STAGE_UPDATE",
            step="step4",
            payload=dumped,
        )
    )
    return True


def item_to_term_spec(item: BootstrapTermItem) -> GlossaryTermSpec:
    """Convert a BootstrapTermItem into a validated GlossaryTermSpec."""
    return GlossaryTermSpec(
        label=item.label,
        definition=item.definition,
        aliases=list(item.aliases),
        kind=item.kind,
        domain_entity=item.domain_entity,
        target_entity=item.target_entity,
        parent=item.parent,
        parents=list(item.parents),
        disjoint_with=list(item.disjoint_with),
        inverse_of=item.inverse_of,
        expected_type=item.expected_type,
        identifies=item.identifies,
        identifier_scope=item.identifier_scope,
        pii_category_hint=(
            None
            if item.kind in {"entity", "party_role", "event", "agreement"}
            else item.pii_category_hint
        ),
        allowed_values=list(item.allowed_values),
        pattern=item.pattern,
        validator_id=item.validator_id,
        played_by=item.played_by,
        role=item.role,
    )


def _normalize_ref_id(ref: str) -> str:
    val = ref.strip()
    if val.startswith("urn:opendv:glossary:"):
        return val.removeprefix("urn:opendv:glossary:")
    return val


def prune_post_llm_terms(terms: Mapping[str, GlossaryTermSpec]) -> dict[str, GlossaryTermSpec]:
    """Prune excluded audit terms and fold redundant *_id identifier stubs into anchors."""
    protected_refs: set[str] = set()
    for tid, spec in terms.items():
        low = tid.strip().lower()
        if low in _BOOTSTRAP_EXCLUDED_AUDIT_COLS or low.startswith(("etl_", "_etl_")):
            continue
        for ref in (
            spec.domain_entity,
            spec.target_entity,
            spec.identifies,
            spec.played_by,
            spec.parent,
            *spec.parents,
            *spec.disjoint_with,
            spec.inverse_of,
        ):
            if ref:
                protected_refs.add(_normalize_ref_id(ref).casefold())

    anchor_kinds = frozenset({"entity", "party_role", "event", "agreement", "code"})
    out: dict[str, GlossaryTermSpec] = {}
    for tid in sorted(terms):
        low = tid.strip().lower()
        is_audit = low in _BOOTSTRAP_EXCLUDED_AUDIT_COLS or low.startswith(("etl_", "_etl_"))
        if not is_audit or tid.casefold() in protected_refs:
            out[tid] = terms[tid]
    if not out:
        out = dict(sorted(terms.items()))

    by_low = {k.strip().lower(): k for k in out}
    for tid in list(out):
        spec = out[tid]
        low = tid.strip().lower()
        if (
            spec.kind != "identifier"
            or spec.identifies is not None
            or tid.casefold() in protected_refs
        ):
            continue
        if not low.endswith("_id") or len(low) <= 3:
            continue
        stem = low[:-3]
        target_tid = next(
            (
                by_low[cand]
                for cand in (stem, f"{stem}s")
                if cand in by_low and out[by_low[cand]].kind in anchor_kinds
            ),
            None,
        )
        if target_tid is not None and target_tid != tid:
            base_spec = out[target_tid]
            merged = list(dict.fromkeys([*base_spec.aliases, *spec.aliases]))
            out[target_tid] = base_spec.model_copy(update={"aliases": merged})
            del out[tid]
    return out


def parse_bootstrap_output(raw_out: object, text_out: str) -> BootstrapDraftOutput:
    """Parse structured or raw JSON BootstrapDraftOutput from an agent turn."""
    if isinstance(raw_out, BootstrapDraftOutput):
        return raw_out
    if isinstance(raw_out, dict):
        return BootstrapDraftOutput.model_validate(raw_out)
    cleaned = text_out.strip()
    if cleaned.startswith("{"):
        return BootstrapDraftOutput.model_validate_json(cleaned)
    raise OpenDVError(
        "Glossary bootstrapper returned empty or non-JSON output.",
        error_code=ErrorCode.AGENT_EXECUTION_FAILED,
    )


def build_shard_prompt(
    shard: GlossaryBootstrapPacket,
    *,
    prior_feedback: str | None,
    repair_error: str | None,
    accumulated_terms: Mapping[str, GlossaryTermSpec] | None = None,
) -> str:
    """Construct the Phase-A shard prompt for a GlossaryBootstrapPacket."""
    payload: dict[str, object] = {
        "shard_id": shard.shard_id,
        "total_shards": shard.total_shards,
        "mode": shard.mode,
        "base_glossary_term_ids": shard.base_glossary_term_ids[:100],
        "table_summaries": shard.table_summaries,
        "deduplicated_signatures": [
            s.model_dump(mode="json") for s in shard.deduplicated_signatures
        ],
        "containment_edges": [e.model_dump(mode="json") for e in shard.containment_edges],
    }
    if shard.table_role_hints:
        payload["table_role_hints"] = [h.model_dump(mode="json") for h in shard.table_role_hints]
    if shard.doc_excerpts:
        payload["doc_excerpts"] = list(shard.doc_excerpts)
    if accumulated_terms:
        prioritized = sorted(
            accumulated_terms.items(),
            key=lambda kv: (_PRIOR_TERM_KIND_RANK.get(kv[1].kind or "", 6), kv[0]),
        )[:150]
        payload["prior_minted_terms"] = [
            {"term_id": tid, "label": spec.label, "kind": spec.kind}
            for tid, spec in prioritized
        ]
    parts = [
        "Draft a domain glossary matching BootstrapDraftOutput(terms=[BootstrapTermItem...]).",
        "Focus on domain concepts (`entity`, `party_role`, `event`, `agreement`, `code`, "
        "`relationship`) rather than emitting separate per-column `identifier` terms; attach PK "
        "aliases directly to the owning concept term (or set `identifies` if separate).",
        "Populate `kind` (`entity`, `party_role`, `event`, `agreement`, `identifier`, `attribute`, "
        "`code`, `temporal`, `quantity_measure`, or `relationship`) and `aliases` (exact physical "
        "table and column names from signatures) for every term. "
        "Exclude audit/ETL timestamps (created_at, updated_at, record_source, etl_*).",
        TERM_ID_PROMPT_RULE,
        f"Shard packet JSON:\n{json.dumps(payload, separators=(',', ':'))}",
    ]
    if accumulated_terms:
        parts.append(
            "Reuse IDs from `prior_minted_terms` for `domain_entity`, `target_entity`, "
            "`identifies`, and `parent`/`parents` rather than minting duplicate entity/code terms."
        )
    if prior_feedback:
        parts.append(f"Steward rejection feedback to address:\n{prior_feedback}")
    if repair_error:
        parts.append(f"Fix this validation error from the previous attempt:\n{repair_error}")
    return "\n\n".join(parts)


def restore_step4_metrics(checkpoint: RunCheckpointRecord | None) -> Step4RunMetrics:
    """Restore cumulative Step 4 turns/tokens from checkpoint resume_payload scalars."""
    if checkpoint is None:
        return Step4RunMetrics()
    rp = checkpoint.resume_payload
    if "prior_turns_used" in rp or "prior_tokens_used" in rp:
        turns = max(0, int(rp.get("prior_turns_used") or 0))  # type: ignore[arg-type]
        tokens = max(0, int(rp.get("prior_tokens_used") or 0))  # type: ignore[arg-type]
        reported = max(0, int(rp.get("prior_reported_turns") or 0))  # type: ignore[arg-type]
        estimated = max(0, int(rp.get("prior_estimated_turns") or 0))  # type: ignore[arg-type]
        return Step4RunMetrics(
            turns_used=turns,
            tokens_used=tokens,
            reported_turns=reported,
            estimated_turns=estimated,
        )
    turns = max(0, int(checkpoint.budget_turns_used))
    tokens = max(0, int(checkpoint.budget_tokens_used))
    is_rep = checkpoint.token_count_source == "reported"
    return Step4RunMetrics(
        turns_used=turns,
        tokens_used=tokens,
        reported_turns=turns if is_rep else 0,
        estimated_turns=0 if is_rep else turns,
    )


def remaining_step4_budget(budget: HarnessBudget, metrics: Step4RunMetrics) -> HarnessBudget:
    """Compute remaining single-deduction HarnessBudget from run ceiling minus spent metrics."""
    return HarnessBudget(
        max_turns=max(1, budget.max_turns - metrics.turns_used),
        max_tokens=max(1, budget.max_tokens - metrics.tokens_used),
        timeout_seconds=budget.timeout_seconds,
        max_broker_calls=budget.max_broker_calls,
        max_tool_payload_bytes=budget.max_tool_payload_bytes,
    )


def step4_metrics_resume_scalars(
    metrics: Step4RunMetrics | None,
    *,
    doc_browse_calls_used: int = 0,
) -> dict[str, int]:
    """Build flat scalar telemetry keys persisted across Step 4 checkpoint resumes."""
    m = metrics or Step4RunMetrics()
    return {
        "prior_turns_used": max(0, m.turns_used),
        "prior_tokens_used": max(0, m.tokens_used),
        "prior_reported_turns": max(0, m.reported_turns),
        "prior_estimated_turns": max(0, m.estimated_turns),
        "doc_browse_calls_used": max(0, doc_browse_calls_used),
    }


def merge_hold_checkpoint_scalars(
    ckpt: RunCheckpointRecord,
    resume_payload: Mapping[str, object],
    *,
    turns_used: int,
    total_tokens: int,
    token_count_source: Literal["reported", "estimated"],
) -> RunCheckpointRecord:
    """Merge flat scalar Step 4 resume keys into an existing MCP hold RunCheckpointRecord."""
    merged = dict(ckpt.resume_payload)
    for key in (
        "prior_turns_used",
        "prior_tokens_used",
        "prior_reported_turns",
        "prior_estimated_turns",
        "doc_browse_calls_used",
    ):
        val = resume_payload.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            merged[key] = max(0, val)
    return ckpt.model_copy(
        update={
            "budget_turns_used": max(0, turns_used),
            "budget_tokens_used": max(0, total_tokens),
            "token_count_source": token_count_source,
            "resume_payload": merged,
        }
    )


__all__ = [
    "Step4RunMetrics",
    "emit_discovery_progress",
    "merge_hold_checkpoint_scalars",
    "remaining_step4_budget",
    "restore_step4_metrics",
    "step4_metrics_resume_scalars",
]
