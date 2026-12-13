"""Steward glossary validation gate, zero-LLM symbolic preview, and pin/reject/confirm ops."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

import yaml

from opendv.grounding.kernel.pii_core import (
    detect_pii_in_value,
    ensure_no_redacted_placeholder,
)
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.providers.glossary.loader import (
    MAX_GLOSSARY_BYTES,
    GlossaryDocument,
    LoadedGlossary,
    load_glossary,
    validate_glossary_references,
)
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryCoverageStats,
    GlossaryDraftBundle,
    GlossaryPatchOp,
    GlossaryPatchProposal,
    GlossaryTermSpec,
    PinnedGlossaryRevision,
)
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.project import RevisionMetadata
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import (
    GlossaryApproveReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
)
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._glossary_store import (
    confirm_imported_glossary_rev,
    get_active_glossary,
    get_staged_glossary_draft,
    get_staged_glossary_patch,
    list_pinned_glossary_envelopes,
    next_pinned_glossary_key,
    save_pinned_glossary,
    save_staged_glossary_draft,
    save_staged_glossary_patch,
)
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE
from opendv.service.workflows._run_adapters import append_audit_log, list_project_runs
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request


def _check_term_pii_free(term_id: str, spec: GlossaryTermSpec) -> None:
    fields_to_scan = [
        term_id,
        spec.label,
        spec.definition,
        spec.role or "",
        spec.inverse_of or "",
        spec.validator_id or "",
        *spec.aliases,
        *spec.allowed_values,
        *spec.parents,
        *spec.disjoint_with,
    ]
    for val in fields_to_scan:
        if not val:
            continue
        ensure_no_redacted_placeholder(val, context=f"Glossary term '{term_id}'")
        pii_tags = detect_pii_in_value(val, exempt_high_entropy=True)
        if pii_tags:
            raise OpenDVError(
                f"Glossary term '{term_id}' contains raw PII ({','.join(pii_tags)}).",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )


def validate_glossary_text_for_pin(
    yaml_text: str,
    *,
    max_bytes: int = MAX_GLOSSARY_BYTES,
) -> LoadedGlossary:
    """Validate glossary YAML against size, anchor-free YAML, regex, ref, and PII gates."""
    if not yaml_text or not yaml_text.strip():
        raise OpenDVError(
            "Glossary YAML payload must not be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    raw_bytes = yaml_text.encode("utf-8")
    if len(raw_bytes) > max_bytes:
        raise OpenDVError(
            f"Glossary payload ({len(raw_bytes)} bytes) exceeds limit {max_bytes}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    loaded = load_glossary(glossary_bytes=raw_bytes)
    validate_glossary_references(loaded.document)
    for tid, spec in loaded.document.terms.items():
        _check_term_pii_free(tid, spec)
    return loaded


def apply_glossary_patch_ops(
    base_doc: GlossaryDocument,
    ops: Sequence[GlossaryPatchOp],
) -> GlossaryDocument:
    """Apply additive GlossaryPatchOp list onto base GlossaryDocument."""
    terms: dict[str, GlossaryTermSpec] = dict(base_doc.terms)
    for op in ops:
        if op.op == "add_term":
            if op.term_spec is None:
                raise OpenDVError(
                    f"Glossary patch add_term for '{op.term_id}' requires term_spec.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
            terms[op.term_id] = op.term_spec
        elif op.op == "add_alias":
            if op.term_id not in terms:
                raise OpenDVError(
                    f"Glossary patch add_alias targets unknown term '{op.term_id}'.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
            prev = terms[op.term_id]
            merged_aliases = list(dict.fromkeys([*prev.aliases, *op.aliases]))
            terms[op.term_id] = prev.model_copy(update={"aliases": merged_aliases})
        elif op.op == "add_allowed_values":
            if op.term_id not in terms:
                raise OpenDVError(
                    f"Glossary patch add_allowed_values targets unknown term '{op.term_id}'.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
            prev = terms[op.term_id]
            merged_vals = list(dict.fromkeys([*prev.allowed_values, *op.allowed_values]))
            terms[op.term_id] = prev.model_copy(update={"allowed_values": merged_vals})
    sorted_terms = {k: terms[k] for k in sorted(terms)}
    return GlossaryDocument(version=1, terms=sorted_terms)


def dump_glossary_yaml(doc: GlossaryDocument) -> str:
    """Serialize GlossaryDocument deterministically with sorted term keys."""
    sorted_doc = GlossaryDocument(
        version=1,
        terms={k: doc.terms[k] for k in sorted(doc.terms)},
    )
    return yaml.safe_dump(sorted_doc.model_dump(mode="json", exclude_none=True), sort_keys=False)


def preview_glossary_coverage(
    yaml_text: str,
    table_profiles: Sequence[TableProfile],
    *,
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    source_profiles: Sequence[SourceProfile] | None = None,
) -> GlossaryCoverageStats:
    """Run zero-LLM symbolic preview with origin_kind='draft_glossary' (0 receipts)."""
    source = GlossaryKnowledgeSource(
        glossary_text=yaml_text,
        source_id="glossary",
        version="draft",
        approval_state="draft",
        origin_kind="draft_glossary",
    )
    profiles = (
        list(source_profiles)
        if source_profiles is not None
        else (
            [
                SourceProfile(
                    source_id="preview",
                    schema_fingerprint="fp-preview",
                    table_count=len(table_profiles),
                    tables=list(table_profiles),
                )
            ]
            if table_profiles
            else []
        )
    )
    if not profiles or not any(p.tables for p in profiles):
        return GlossaryCoverageStats(
            total_tables=0,
            total_columns=0,
            anchored_tables_pct=0.0,
            covered_columns_pct=0.0,
            high_conf_fks_wired=0,
            composite_fks_wired=0,
            self_hierarchies_wired=0,
            ap12_tables_detected=0,
        )

    req = source_profiles_to_grounding_request(
        profiles,
        catalog_metadata=catalog_metadata,
        containment_overlaps=containment_overlaps,
        max_tables=1000,
        max_columns=20000,
    )
    engine = ColumnGroundingEngine(source)
    draft = engine.ground_symbolic(req, active_glossary_labels=source.glossary_labels)
    resp = engine.finalize(req, draft, rerank_results=None)

    all_tables = [t for p in profiles for t in p.tables]
    table_id_map: dict[str, str] = {}
    for t in all_tables:
        table_id_map[t.table_id] = t.table_id
        table_id_map.setdefault(t.table_name, t.table_id)

    proj_res = project_grounding_to_deltas(
        resp,
        table_profiles=all_tables,
        existing_ontology=GraphAOntology(ontology_version="0.0.0", domain_namespace="preview"),
        table_id_map=table_id_map,
        receipts_by_id={},
        containment_overlaps=containment_overlaps,
    )

    total_tables = len(resp.tables)
    total_columns = sum(len(t.columns) for t in resp.tables)
    anchored = sum(
        1
        for t in resp.tables
        if any(
            a.to_quantized_confidence() >= GROUNDING_MIN_CONFIDENCE
            for a in t.inferred_table_anchors
        )
    )
    covered_cols = sum(
        1
        for t in resp.tables
        for c in t.columns
        if c.status == "MATCHED"
        or (c.choices and c.choices[0].to_quantized_confidence() >= GROUNDING_MIN_CONFIDENCE)
    )
    rel_ops = [d for d in proj_res.suggested_deltas if d.op_type == "AddRelationship"]
    composite_fks = sum(1 for d in rel_ops if len(d.relationship.source_col_names) >= 2)
    self_hals = sum(1 for d in rel_ops if d.relationship.target_link.startswith("hal_"))
    ap12_count = sum(1 for d in proj_res.suggested_deltas if d.op_type == "AddEnumeration")

    anc_pct = round((anchored / total_tables) * 100.0, 2) if total_tables else 0.0
    cov_pct = round((covered_cols / total_columns) * 100.0, 2) if total_columns else 0.0
    return GlossaryCoverageStats(
        total_tables=total_tables,
        total_columns=total_columns,
        anchored_tables_pct=max(0.0, min(100.0, anc_pct)),
        covered_columns_pct=max(0.0, min(100.0, cov_pct)),
        high_conf_fks_wired=len(rel_ops),
        composite_fks_wired=composite_fks,
        self_hierarchies_wired=self_hals,
        ap12_tables_detected=ap12_count,
    )


def approve_glossary(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    req: GlossaryApproveReq,
    *,
    max_bytes: int = MAX_GLOSSARY_BYTES,
) -> tuple[PinnedGlossaryRevision, str | None]:
    """Validate draft/edited YAML or Wave-2 patch and atomically pin PinnedGlossaryRevision."""
    actor = req.approved_by.strip()
    if not actor:
        raise OpenDVError(
            "approved_by must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    project_service.get_project_view(project_id)

    if req.approve_patch:
        proposal = get_staged_glossary_patch(project_service, project_id)
        if proposal is None:
            raise OpenDVError(
                f"No active staged glossary patch found in project '{project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if req.expected_draft_sha256.strip().lower() != proposal.patch_sha256.lower():
            raise OpenDVError(
                "expected_draft_sha256 does not match active staged glossary patch.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        if proposal.approval_status == "APPROVED":
            raise OpenDVError(
                "Staged glossary patch has already been approved.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        if req.draft_yaml is not None:
            final_yaml = req.draft_yaml
            loaded = validate_glossary_text_for_pin(final_yaml, max_bytes=max_bytes)
        else:
            latest_pin = get_active_glossary(project_service, project_id)
            if latest_pin is None:
                raise OpenDVError(
                    f"No base pinned glossary found for patch in project '{project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            base_loaded = load_glossary(glossary_text=latest_pin.yaml_text)
            patched_doc = apply_glossary_patch_ops(base_loaded.document, proposal.operations)
            final_yaml = dump_glossary_yaml(patched_doc)
            loaded = validate_glossary_text_for_pin(final_yaml, max_bytes=max_bytes)

        save_staged_glossary_patch(
            project_service,
            project_id,
            proposal.model_copy(update={"approval_status": "APPROVED"}),
            metadata=RevisionMetadata(actor="human", reason="approve_glossary_patch"),
            expected_draft_sha256=req.expected_draft_sha256,
            require_no_active_lease=True,
        )
    else:
        draft_bundle = get_staged_glossary_draft(project_service, project_id)
        if draft_bundle is None:
            raise OpenDVError(
                f"No active staged glossary draft found in project '{project_id}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if req.expected_draft_sha256.strip().lower() != draft_bundle.draft_sha256.lower():
            raise OpenDVError(
                "expected_draft_sha256 does not match active staged glossary draft.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        if draft_bundle.approval_status == "APPROVED":
            raise OpenDVError(
                "Staged glossary draft has already been approved.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        final_yaml = (
            req.draft_yaml if req.draft_yaml is not None else draft_bundle.draft_glossary_yaml
        )
        loaded = validate_glossary_text_for_pin(final_yaml, max_bytes=max_bytes)

        save_staged_glossary_draft(
            project_service,
            project_id,
            draft_bundle.model_copy(update={"approval_status": "APPROVED"}),
            metadata=RevisionMetadata(actor="human", reason="approve_glossary_draft"),
            expected_draft_sha256=req.expected_draft_sha256,
            require_no_active_lease=True,
        )

    existing_pins = list_pinned_glossary_envelopes(project_service, project_id)
    next_key, parent_rev_id, parent_sha = next_pinned_glossary_key(existing_pins)
    pinned = PinnedGlossaryRevision(
        rev_key=next_key,
        glossary_sha256=loaded.sha256,
        parent_sha256=parent_sha,
        approved_by=actor,
        approved_at_utc=datetime.now(tz=UTC).isoformat(),
        provenance="local_steward_pinned",
        yaml_text=final_yaml,
        term_count=len(loaded.document.terms),
    )
    save_pinned_glossary(
        project_service,
        project_id,
        pinned,
        parent_rev_id=parent_rev_id,
        metadata=RevisionMetadata(
            actor="human",
            reason="approve_glossary",
            base_revision_id=parent_rev_id,
        ),
        require_no_active_lease=True,
    )
    append_audit_log(
        project_service,
        project_id,
        event_type="GLOSSARY_PINNED",
        actor="human",
        step="step4",
        summary=f"Pinned glossary revision {next_key} ({pinned.term_count} terms).",
        details={"rev_key": next_key, "glossary_sha256": pinned.glossary_sha256},
    )
    runs = list_project_runs(
        runtime_store, project_id, step="step4", project_service=project_service
    )
    paused_run_id = next(
        (
            r.run_id
            for r in runs
            if r.status == "HOLD_CHECKPOINTED" and r.phase == "glossary_approval"
        ),
        None,
    )
    return pinned, paused_run_id


def reject_glossary(
    project_service: ProjectService,
    project_id: str,
    req: GlossaryRejectReq,
) -> GlossaryDraftBundle | GlossaryPatchProposal:
    """Reject active staged glossary draft or patch with steward feedback."""
    fb = req.feedback.strip()
    if len(fb) < 5:
        raise OpenDVError(
            "Rejection feedback must contain at least 5 non-whitespace characters.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    project_service.get_project_view(project_id)

    proposal = get_staged_glossary_patch(project_service, project_id)
    draft_bundle = get_staged_glossary_draft(project_service, project_id)
    expected = req.expected_draft_sha256.strip().lower()

    if proposal is not None and (
        proposal.patch_sha256.lower() == expected
        or (draft_bundle is None and proposal.approval_status == "PENDING_STEWARD_APPROVAL")
    ):
        if proposal.patch_sha256.lower() != expected:
            raise OpenDVError(
                "expected_draft_sha256 does not match active staged glossary patch.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        if proposal.approval_status == "APPROVED":
            raise OpenDVError(
                "Staged glossary patch has already been approved.",
                error_code=ErrorCode.REVISION_CONFLICT,
            )
        updated_p = proposal.model_copy(
            update={"approval_status": "REJECTED", "rejection_feedback": req.feedback}
        )
        save_staged_glossary_patch(
            project_service,
            project_id,
            updated_p,
            metadata=RevisionMetadata(actor="human", reason="reject_glossary_patch"),
            expected_draft_sha256=req.expected_draft_sha256,
            require_no_active_lease=True,
        )
        append_audit_log(
            project_service,
            project_id,
            event_type="GLOSSARY_DRAFT_REJECTED",
            actor="human",
            step="step4",
            summary=f"Rejected staged glossary patch ({proposal.patch_sha256[:12]}).",
            details={"expected_sha256": proposal.patch_sha256},
        )
        return updated_p

    if draft_bundle is None:
        raise OpenDVError(
            f"No active staged glossary draft or patch found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if draft_bundle.draft_sha256.lower() != expected:
        raise OpenDVError(
            "expected_draft_sha256 does not match active staged glossary draft.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )
    if draft_bundle.approval_status == "APPROVED":
        raise OpenDVError(
            "Staged glossary draft has already been approved.",
            error_code=ErrorCode.REVISION_CONFLICT,
        )
    updated_d = draft_bundle.model_copy(
        update={"approval_status": "REJECTED", "rejection_feedback": req.feedback}
    )
    save_staged_glossary_draft(
        project_service,
        project_id,
        updated_d,
        metadata=RevisionMetadata(actor="human", reason="reject_glossary_draft"),
        expected_draft_sha256=req.expected_draft_sha256,
        require_no_active_lease=True,
    )
    append_audit_log(
        project_service,
        project_id,
        event_type="GLOSSARY_DRAFT_REJECTED",
        actor="human",
        step="step4",
        summary=f"Rejected staged glossary draft ({draft_bundle.draft_sha256[:12]}).",
        details={"expected_sha256": draft_bundle.draft_sha256},
    )
    return updated_d


def confirm_imported_glossary(
    project_service: ProjectService,
    project_id: str,
    req: GlossaryConfirmReq,
) -> PinnedGlossaryRevision:
    """Confirm imported_unverified glossary revision by appending immutable v{N+1:04d} pin."""
    actor = req.confirmed_by.strip()
    if not actor:
        raise OpenDVError(
            "confirmed_by must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    latest_pin = get_active_glossary(project_service, project_id)
    if latest_pin is None:
        raise OpenDVError(
            f"No pinned_glossary revision found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    validate_glossary_text_for_pin(latest_pin.yaml_text)
    confirmed = confirm_imported_glossary_rev(
        project_service,
        project_id,
        expected_glossary_sha256=req.expected_glossary_sha256,
        confirmed_by=actor,
        require_no_active_lease=True,
    )
    append_audit_log(
        project_service,
        project_id,
        event_type="GLOSSARY_IMPORT_CONFIRMED",
        actor="human",
        step="step4",
        summary=f"Confirmed imported glossary revision as {confirmed.rev_key}.",
        details={"rev_key": confirmed.rev_key, "glossary_sha256": confirmed.glossary_sha256},
    )
    return confirmed


__all__ = [
    "apply_glossary_patch_ops",
    "approve_glossary",
    "confirm_imported_glossary",
    "dump_glossary_yaml",
    "preview_glossary_coverage",
    "reject_glossary",
    "validate_glossary_text_for_pin",
]
