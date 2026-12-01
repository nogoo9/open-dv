"""Phase-A cluster-sharded glossary bootstrapper and Wave-2 patch drafter."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import ValidationError

from opendv.agents.ports import AgentHarnessPort, AgentTurnRequest, RunEventSink
from opendv.grounding.providers.glossary._ref_resolution import (
    TERM_ID_PROMPT_RULE,
    canonicalize_term_items,
)
from opendv.grounding.providers.glossary.loader import (
    MAX_GLOSSARY_BYTES,
    GlossaryDocument,
    load_glossary,
    validate_glossary_references,
    validate_safe_regex,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryDraftBundle,
    GlossaryPatchOp,
    GlossaryPatchProposal,
    GlossaryTermSpec,
    PinnedGlossaryRevision,
)
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapTermItem,
    GlossaryBootstrapPacket,
    GlossaryBootstrapPacketBundle,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.policy import STEP4_DEFAULT_BUDGET, HarnessBudget
from opendv.models.project import RevisionMetadata
from opendv.models.sources import SourceProfile, TableProfile
from opendv.project.core.service import ProjectService
from opendv.service._glossary_store import (
    get_staged_glossary_draft,
    get_staged_glossary_patch,
    save_staged_glossary_draft,
    save_staged_glossary_patch,
)
from opendv.service.workflows._glossary_approval import (
    _check_term_pii_free,
    apply_glossary_patch_ops,
    dump_glossary_yaml,
    preview_glossary_coverage,
)
from opendv.service.workflows._glossary_packets import (
    _BOOTSTRAP_EXCLUDED_AUDIT_COLS,
    build_bootstrap_packets,
)
from opendv.service.workflows._run_adapters import append_audit_log

_LOGGER = logging.getLogger(__name__)


def _item_to_term_spec(item: BootstrapTermItem) -> GlossaryTermSpec:
    return GlossaryTermSpec(
        label=item.label,
        definition=item.definition,
        aliases=list(item.aliases),
        kind=item.kind,
        domain_entity=item.domain_entity,
        target_entity=item.target_entity,
        parent=item.parent,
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
        played_by=item.played_by,
        role=item.role,
    )


def _normalize_ref_id(ref: str) -> str:
    val = ref.strip()
    if val.startswith("urn:opendv:glossary:"):
        return val.removeprefix("urn:opendv:glossary:")
    return val


def _prune_post_llm_terms(terms: Mapping[str, GlossaryTermSpec]) -> dict[str, GlossaryTermSpec]:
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


def _parse_bootstrap_output(raw_out: object, text_out: str) -> BootstrapDraftOutput:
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


def _validate_shard_terms(
    shard_out: BootstrapDraftOutput,
    *,
    accumulated_terms: Mapping[str, GlossaryTermSpec],
    base_terms: Mapping[str, GlossaryTermSpec],
) -> dict[str, GlossaryTermSpec]:
    shard_terms: dict[str, GlossaryTermSpec] = {}
    known = {*base_terms, *accumulated_terms}
    for item in canonicalize_term_items(shard_out.terms, known):
        spec = _item_to_term_spec(item)
        _check_term_pii_free(item.term_id, spec)
        if spec.pattern is not None:
            validate_safe_regex(spec.pattern)
        shard_terms[item.term_id] = spec
    if not shard_terms:
        raise OpenDVError(
            "Glossary bootstrapper emitted empty terms list.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    merged_preview = {**base_terms, **accumulated_terms, **shard_terms}
    validate_glossary_references(GlossaryDocument(version=1, terms=merged_preview))
    return shard_terms


def _build_shard_prompt(
    shard: GlossaryBootstrapPacket,
    *,
    prior_feedback: str | None,
    repair_error: str | None,
) -> str:
    payload = {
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
    if prior_feedback:
        parts.append(f"Steward rejection feedback to address:\n{prior_feedback}")
    if repair_error:
        parts.append(f"Fix this validation error from the previous attempt:\n{repair_error}")
    return "\n\n".join(parts)


async def bootstrap_glossary_phase_a(
    project_service: ProjectService,
    project_id: str,
    *,
    harness: AgentHarnessPort,
    packets: GlossaryBootstrapPacketBundle,
    table_profiles: Sequence[TableProfile],
    source_profiles: Sequence[SourceProfile],
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    prior_feedback: str | None = None,
    pinned_glossary: PinnedGlossaryRevision | None = None,
    mode: Literal["cold_start", "additive_patch"] = "cold_start",
    budget: HarnessBudget = STEP4_DEFAULT_BUDGET,
    phase_a_budget_fraction: float = 0.35,
    sink: RunEventSink | None = None,
    run_id: str | None = None,
    expected_lease_epoch: int | None = None,
    model_overrides: Mapping[str, str] | None = None,
    max_validation_retries: int = 2,
) -> GlossaryDraftBundle | GlossaryPatchProposal:
    """Run Phase-A cluster-sharded bootstrapper with repair loop and UNCERTIFIED_DRAFT resume."""
    project_service.get_project_view(project_id)
    eff_run_id = run_id or f"boot-{project_id}"
    if not packets.shards:
        raise OpenDVError(
            f"Project '{project_id}' has no structured tables to bootstrap a glossary.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=eff_run_id,
        )
    source_fps = {p.source_id: p.schema_fingerprint for p in source_profiles}
    cat_sha = (
        sha256_jcs(
            {k: catalog_metadata[k].model_dump(mode="json") for k in sorted(catalog_metadata)}
        )
        if catalog_metadata
        else None
    )

    base_terms: dict[str, GlossaryTermSpec] = {}
    if pinned_glossary is not None:
        base_terms = dict(load_glossary(glossary_text=pinned_glossary.yaml_text).document.terms)

    completed_shards: list[str] = []
    accumulated_terms: dict[str, GlossaryTermSpec] = {}
    term_evidence: dict[str, list[str]] = {}

    if mode == "cold_start" and pinned_glossary is None:
        prev_draft = get_staged_glossary_draft(project_service, project_id)
        if prev_draft is not None:
            if prev_draft.approval_status == "REJECTED" and prior_feedback is None:
                prior_feedback = prev_draft.rejection_feedback
            elif (
                prev_draft.approval_status == "PENDING_STEWARD_APPROVAL"
                and prior_feedback is None
                and prev_draft.source_profile_fingerprints == source_fps
            ):
                all_ids = {s.shard_id for s in packets.shards}
                if all_ids.issubset(set(prev_draft.completed_cluster_shards)) and (
                    prev_draft.draft_glossary_yaml.strip()
                ):
                    return prev_draft
                if prev_draft.completed_cluster_shards and prev_draft.draft_glossary_yaml.strip():
                    completed_shards = list(prev_draft.completed_cluster_shards)
                    accumulated_terms = dict(
                        load_glossary(glossary_text=prev_draft.draft_glossary_yaml).document.terms
                    )
                    term_evidence = {k: list(v) for k, v in prev_draft.term_evidence.items()}
                    prior_feedback = prior_feedback or prev_draft.rejection_feedback
    elif mode == "additive_patch":
        prev_patch = get_staged_glossary_patch(project_service, project_id)
        if (
            prev_patch is not None
            and prev_patch.approval_status == "REJECTED"
            and prior_feedback is None
        ):
            prior_feedback = prev_patch.rejection_feedback

    phase_a_turns = (
        max(1, round(budget.max_turns * phase_a_budget_fraction)) if budget.max_turns > 1 else 1
    )
    phase_a_tokens = max(1, round(budget.max_tokens * phase_a_budget_fraction))
    phase_a_timeout = max(1, round(budget.timeout_seconds * phase_a_budget_fraction))
    phase_a_budget = HarnessBudget(
        max_turns=phase_a_turns,
        max_tokens=phase_a_tokens,
        timeout_seconds=phase_a_timeout,
        max_broker_calls=budget.max_broker_calls,
        max_tool_payload_bytes=budget.max_tool_payload_bytes,
    )
    deadline = time.monotonic() + float(phase_a_timeout)
    turns_used = 0
    tokens_used = 0

    for shard in packets.shards:
        if shard.shard_id in completed_shards:
            continue
        if (
            turns_used >= phase_a_turns
            or tokens_used >= phase_a_tokens
            or time.monotonic() >= deadline
        ):
            if accumulated_terms and mode == "cold_start" and pinned_glossary is None:
                partial_terms = _prune_post_llm_terms(accumulated_terms)
                partial_yaml = dump_glossary_yaml(GlossaryDocument(version=1, terms=partial_terms))
                partial_cov = preview_glossary_coverage(
                    partial_yaml,
                    table_profiles,
                    catalog_metadata=catalog_metadata,
                    containment_overlaps=containment_overlaps,
                    source_profiles=source_profiles,
                )
                partial_bundle = GlossaryDraftBundle(
                    draft_sha256=hashlib.sha256(partial_yaml.encode("utf-8")).hexdigest(),
                    approval_status="PENDING_STEWARD_APPROVAL",
                    source_profile_fingerprints=source_fps,
                    catalog_bundle_sha256=cat_sha,
                    draft_glossary_yaml=partial_yaml,
                    term_evidence=term_evidence,
                    coverage_preview=partial_cov,
                    completed_cluster_shards=list(completed_shards),
                    rejection_feedback=prior_feedback,
                )
                save_staged_glossary_draft(
                    project_service,
                    project_id,
                    partial_bundle,
                    metadata=RevisionMetadata(actor="agent", reason="phase_a_partial_checkpoint"),
                    run_id=run_id,
                    expected_lease_epoch=expected_lease_epoch,
                )
            raise OpenDVError(
                "Phase A glossary bootstrap paused at budget ceiling.",
                error_code=ErrorCode.UNCERTIFIED_DRAFT,
                run_id=eff_run_id,
            )

        repair_error: str | None = None
        shard_terms: dict[str, GlossaryTermSpec] | None = None
        for attempt in range(max_validation_retries + 1):
            emitted: list[str] = []
            req = AgentTurnRequest(
                run_id=eff_run_id,
                agent_id="glossary-bootstrapper",
                step="step4",
                prompt=_build_shard_prompt(
                    shard, prior_feedback=prior_feedback, repair_error=repair_error
                ),
                system_instructions=(
                    "Synthesize concise domain glossary terms from table summaries, "
                    "column signatures, and containment edges. Return ONLY JSON matching "
                    "BootstrapDraftOutput; do NOT invoke ANY tools (no search_web, shell, "
                    "or filesystem tools)—all required input is inline in the prompt."
                ),
                output_schema=BootstrapDraftOutput,
                model_tier="STANDARD_WORKER",
                budget=phase_a_budget,
                attempt=attempt + 1,
                cluster_id=shard.shard_id,
                metadata={"model_overrides": dict(model_overrides or {})},
            )
            turn_res = await harness.run_turn(req, event_sink=sink)
            turns_used += max(1, turn_res.turns_used)
            tokens_used += max(0, turn_res.total_tokens)
            try:
                parsed_out = _parse_bootstrap_output(
                    turn_res.structured_output, turn_res.text_output
                )
                emitted = [t.term_id for t in parsed_out.terms]
                shard_terms = _validate_shard_terms(
                    parsed_out,
                    accumulated_terms=accumulated_terms,
                    base_terms=base_terms,
                )
                break
            except (ValidationError, OpenDVError, ValueError) as exc:
                repair_error = str(exc)
                _LOGGER.warning(
                    "glossary shard %s attempt %d/%d invalid: %s | emitted=%s prior=%s",
                    shard.shard_id,
                    attempt + 1,
                    max_validation_retries + 1,
                    exc,
                    emitted[:60],
                    sorted(accumulated_terms)[:60],
                )
                if attempt >= max_validation_retries:
                    if isinstance(exc, OpenDVError):
                        raise
                    raise OpenDVError(
                        f"Glossary bootstrap validation failed after retries: {exc}",
                        error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                        run_id=eff_run_id,
                    ) from exc

        assert shard_terms is not None
        accumulated_terms.update(shard_terms)
        shard_tables = [s["table_id"] for s in shard.table_summaries if "table_id" in s]
        for tid in shard_terms:
            term_evidence[tid] = list(dict.fromkeys([*term_evidence.get(tid, []), *shard_tables]))
        completed_shards.append(shard.shard_id)

    pruned_terms = _prune_post_llm_terms(accumulated_terms)
    if mode == "additive_patch" or pinned_glossary is not None:
        if pinned_glossary is None:
            raise OpenDVError(
                "Wave-2 additive_patch bootstrap requires an existing pinned glossary.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                run_id=eff_run_id,
            )
        base_doc = load_glossary(glossary_text=pinned_glossary.yaml_text).document
        ops: list[GlossaryPatchOp] = []
        for tid, spec in sorted(pruned_terms.items()):
            if tid not in base_doc.terms:
                ops.append(GlossaryPatchOp(op="add_term", term_id=tid, term_spec=spec))
                continue
            prev = base_doc.terms[tid]
            new_aliases = [a for a in spec.aliases if a not in prev.aliases]
            if new_aliases:
                ops.append(GlossaryPatchOp(op="add_alias", term_id=tid, aliases=new_aliases))
            new_vals = [v for v in spec.allowed_values if v not in prev.allowed_values]
            if new_vals:
                ops.append(
                    GlossaryPatchOp(op="add_allowed_values", term_id=tid, allowed_values=new_vals)
                )
        patched_doc = apply_glossary_patch_ops(base_doc, ops)
        patched_yaml = dump_glossary_yaml(patched_doc)
        if len(patched_yaml.encode("utf-8")) > MAX_GLOSSARY_BYTES:
            raise OpenDVError(
                f"Patched glossary YAML exceeds local limit {MAX_GLOSSARY_BYTES} bytes.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=eff_run_id,
            )
        validate_glossary_references(load_glossary(glossary_text=patched_yaml).document)
        cov = preview_glossary_coverage(
            patched_yaml,
            table_profiles,
            catalog_metadata=catalog_metadata,
            containment_overlaps=containment_overlaps,
            source_profiles=source_profiles,
        )
        proposal = GlossaryPatchProposal(
            patch_sha256=sha256_jcs([op.model_dump(mode="json") for op in ops]),
            base_glossary_sha256=pinned_glossary.glossary_sha256,
            approval_status="PENDING_STEWARD_APPROVAL",
            operations=ops,
            coverage_preview=cov,
        )
        save_staged_glossary_patch(
            project_service,
            project_id,
            proposal,
            metadata=RevisionMetadata(actor="agent", reason="bootstrap_glossary_patch"),
            run_id=run_id,
            expected_lease_epoch=expected_lease_epoch,
        )
        append_audit_log(
            project_service,
            project_id,
            event_type="GLOSSARY_PATCH_PROPOSED",
            actor="agent",
            step="step4",
            run_id=eff_run_id,
            summary=f"Proposed Wave-2 glossary patch ({len(ops)} ops).",
            details={"patch_sha256": proposal.patch_sha256, "op_count": len(ops)},
            holder_run_id=run_id if expected_lease_epoch is not None else None,
            expected_lease_epoch=expected_lease_epoch,
        )
        return proposal

    yaml_text = dump_glossary_yaml(GlossaryDocument(version=1, terms=pruned_terms))
    if len(yaml_text.encode("utf-8")) > MAX_GLOSSARY_BYTES:
        raise OpenDVError(
            f"Generated glossary YAML exceeds local limit {MAX_GLOSSARY_BYTES} bytes.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=eff_run_id,
        )
    validate_glossary_references(load_glossary(glossary_text=yaml_text).document)
    cov = preview_glossary_coverage(
        yaml_text,
        table_profiles,
        catalog_metadata=catalog_metadata,
        containment_overlaps=containment_overlaps,
        source_profiles=source_profiles,
    )
    bundle = GlossaryDraftBundle(
        draft_sha256=hashlib.sha256(yaml_text.encode("utf-8")).hexdigest(),
        approval_status="PENDING_STEWARD_APPROVAL",
        source_profile_fingerprints=source_fps,
        catalog_bundle_sha256=cat_sha,
        draft_glossary_yaml=yaml_text,
        term_evidence={k: v for k, v in term_evidence.items() if k in pruned_terms},
        coverage_preview=cov,
        completed_cluster_shards=completed_shards,
    )
    save_staged_glossary_draft(
        project_service,
        project_id,
        bundle,
        metadata=RevisionMetadata(actor="agent", reason="bootstrap_glossary_draft"),
        run_id=run_id,
        expected_lease_epoch=expected_lease_epoch,
    )
    append_audit_log(
        project_service,
        project_id,
        event_type="GLOSSARY_DRAFT_GENERATED",
        actor="agent",
        step="step4",
        run_id=eff_run_id,
        summary=f"Generated Phase-A glossary draft ({len(pruned_terms)} terms).",
        details={"draft_sha256": bundle.draft_sha256, "term_count": len(pruned_terms)},
        holder_run_id=run_id if expected_lease_epoch is not None else None,
        expected_lease_epoch=expected_lease_epoch,
    )
    return bundle


__all__ = [
    "bootstrap_glossary_phase_a",
    "build_bootstrap_packets",
]
