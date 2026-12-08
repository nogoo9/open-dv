"""Step 4 source/document context assembly and prompt formatting."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import Field, TypeAdapter, ValidationError

from opendv.grounding.spi import KnowledgeSource
from opendv.modeling.token_utils import format_untrusted_business_context
from opendv.models.diagnostics import ClarificationQuestion, StrictModel
from opendv.models.document_ir import DOC_SOURCE_KINDS
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.project import ConceptMemorySpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ClientAdditiveOp, ConceptSummary
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service.parsing_svc import ParsingService, _summarize_document_map
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
)
from opendv.service.workflows._ocr_hydration import select_latest_ocr_receipts
from opendv.service.workflows._project_seeds import discover_workspace_seeds
from opendv.service.workflows._source_docs import resolve_doc_source_with_digest
from opendv.service.workflows._step4_op_normalizer import (
    normalize_logical_type as normalize_logical_type,
)
from opendv.service.workflows._step4_op_normalizer import (
    normalize_step4_raw_op as normalize_step4_raw_op,
)
from opendv.service.workflows._step4_op_normalizer import (
    normalize_step4_raw_ops as normalize_step4_raw_ops,
)
from opendv.service.workflows._step4_op_normalizer import (
    validate_step4_additive_op,
)


def build_source_and_doc_context(
    project_service: ProjectService,
    project_id: str,
    workspace_root: Path,
    *,
    parsing_service: ParsingService | None = None,
    wave_id: str | None = None,
) -> tuple[list[SourceProfile], dict[str, dict[int, str]], list[str]]:
    """Collect structured SourceProfiles and scan-gated DocumentMap page texts."""
    view, all_profiles = load_source_profiles_for_wave(
        project_service, project_id, wave_id=wave_id
    )
    profiles = [prof for prof in all_profiles if prof.tables]
    parsed_pages: dict[str, dict[int, str]] = {}
    doc_summaries: list[str] = []
    _ = parsing_service

    for src in view.sources:
        if src.kind not in DOC_SOURCE_KINDS:
            continue
        try:
            dmap, dmap_rev_id = load_doc_map_for_source(
                project_service, view, src, wave_id=wave_id
            )
        except OpenDVError as exc:
            if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                continue
            raise
        approved = set(dmap.approved_scan_pages)
        disk_path, raw_bytes, binary_sha = (
            (None, None, None)
            if src.status == "METADATA_ONLY_BINARY_ABSENT"
            else resolve_doc_source_with_digest(
                project_service,
                workspace_root,
                project_id,
                src,
                wave_id=wave_id,
            )
        )
        unapproved: list[int] = []
        if disk_path is None and raw_bytes is None:
            readiness = "BINARY_ABSENT"
        else:
            matched = load_matched_ocr_receipts(
                project_service,
                project_id,
                source_id=src.source_id,
                dmap=dmap,
                dmap_rev_id=dmap_rev_id,
                expected_binary_sha256=binary_sha
                or expected_attachment_sha256(project_service, view, src.source_id),
                wave_id=wave_id,
            )
            rcpts_by_page = select_latest_ocr_receipts(matched)
            unapproved = sorted(
                pg.page_number
                for pg in dmap.pages
                if pg.is_scanned_or_low_density and pg.page_number not in approved
            )
            readable_cnt = sum(
                1
                for pg in dmap.pages
                if (
                    (not pg.is_scanned_or_low_density or pg.page_number in approved)
                    and pg.char_count > 0
                )
                or (
                    pg.page_number in approved
                    and pg.page_number in rcpts_by_page
                    and bool(rcpts_by_page[pg.page_number].ocr_text_masked.strip())
                )
            )
            if unapproved and readable_cnt == 0:
                readiness = "SCAN_UNAPPROVED"
            elif unapproved:
                readiness = "PARTIAL_SCAN_UNAPPROVED"
            elif readable_cnt == 0:
                readiness = "EMPTY_TEXT"
            else:
                readiness = "READY"
        dmap_summary = _summarize_document_map(
            dmap, status=readiness, unapproved_pages=unapproved, max_chars=1500
        )
        doc_summaries.append(
            f"- doc_id={dmap.doc_id} (source={src.source_id}, file={dmap.filename}, "
            f"pages={dmap.page_count})\n  {dmap_summary}"
        )
    return profiles, parsed_pages, doc_summaries


def compute_profiles_fp(profiles: list[SourceProfile]) -> str:
    """Compute a deterministic short fingerprint across attached SourceProfiles."""
    if not profiles:
        return "fp-empty"
    raw = "|".join(f"{p.source_id}:{p.schema_fingerprint}" for p in profiles)
    return f"fp-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def build_workspace_seed_concepts(
    project_service: ProjectService,
    project_id: str,
    workspace_root: Path,
) -> list[ConceptSummary]:
    """Assemble ConceptSummary entries from workspace seeds and persisted concept memory."""
    out: list[ConceptSummary] = []
    for seed, _ont in discover_workspace_seeds(workspace_root):
        out.append(
            ConceptSummary(
                concept_uri=f"seed:{seed.seed_id}",
                concept_name=seed.domain_namespace,
                source_layer="workspace_seed",
                locked_in_vault=False,
            )
        )
    mem_arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.CONCEPT_MEMORY,
        is_active_only=True,
        include_payload=True,
    )
    for art in mem_arts:
        if art.payload is None:
            continue
        mem = ConceptMemorySpec.model_validate(art.payload)
        if mem.concept_uri:
            out.append(
                ConceptSummary(
                    concept_uri=mem.concept_uri,
                    concept_name=mem.term,
                    source_layer="concept_memory",
                    locked_in_vault=False,
                )
            )
    return out


def _select_pk_fk_first_columns(
    columns: Sequence[ColumnProfile],
    containment_fk_cols: set[str],
    *,
    max_cols: int = 12,
) -> tuple[list[tuple[ColumnProfile, str]], int]:
    indexed_pks = [
        (c.pk_ord if c.pk_ord is not None else 999, idx, c)
        for idx, c in enumerate(columns)
        if c.is_pk
    ]
    indexed_pks.sort(key=lambda item: (item[0], item[1]))
    pk_cols = [(c, "(PK)") for _, _, c in indexed_pks]
    fk_cols = [
        (c, "(FK)")
        for c in columns
        if not c.is_pk and (bool(c.fk_ref) or c.col_name in containment_fk_cols)
    ]
    other_cols = [
        (c, "")
        for c in columns
        if not c.is_pk and not c.fk_ref and c.col_name not in containment_fk_cols
    ]
    rem = max(0, max_cols - len(pk_cols) - len(fk_cols))
    selected = [*pk_cols, *fk_cols, *other_cols[:rem]]
    overflow = max(0, len(columns) - len(selected))
    return selected, overflow


def build_post_pin_projection_digest(
    *,
    pinned_glossary: PinnedGlossaryRevision | None,
    suggested_deltas: Sequence[OntologyDelta],
    clarification_questions: Sequence[ClarificationQuestion],
    pack_id: str,
    pack_sha256: str,
    held_table_ids: Sequence[str] = (),
    table_profiles: Sequence[TableProfile] = (),
    max_chars: int = 6000,
) -> str:
    """Build bounded Post-Pin Projection Digest for non-MCP agy Phase-B prompts."""
    lines: list[str] = []
    if pinned_glossary is not None:
        lines.append(
            f"Active Pinned Glossary: {pinned_glossary.rev_key} "
            f"(sha256={pinned_glossary.glossary_sha256[:12]}, "
            f"terms={pinned_glossary.term_count}, pack_id={pack_id})"
        )
    else:
        lines.append(f"Active Knowledge Pack: {pack_id} (sha256={pack_sha256[:12]})")

    concept_lines: list[str] = []
    rel_lines: list[str] = []
    enum_lines: list[str] = []
    for op in suggested_deltas:
        if op.op_type == "AddConcept":
            rcpts = [
                f"{m.standard_uri}#{m.grounding_receipt_id}"
                for m in op.external_mappings
                if m.grounding_receipt_id
            ]
            rcpt_str = f" receipts=[{','.join(rcpts[:3])}]" if rcpts else ""
            concept_lines.append(f"  - {op.concept_name} ({op.concept_uri}){rcpt_str}")
        elif op.op_type == "AddRelationship":
            rel = op.relationship
            scols = rel.source_col_names or ([rel.source_col_name] if rel.source_col_name else [])
            tcols = rel.target_col_names or ([rel.target_col_name] if rel.target_col_name else [])
            rel_lines.append(
                f"  - {rel.target_link}: {rel.source_table_id or ''}{scols} -> {tcols}"
            )
        elif op.op_type == "AddEnumeration":
            en = op.enumeration
            enum_lines.append(
                f"  - {en.enumeration_name} ({en.enum_uri}) table={en.target_reference_table or ''}"
            )

    if concept_lines:
        lines.append("Staged Concepts:\n" + "\n".join(concept_lines[:30]))
    if rel_lines:
        lines.append("Containment / FK Relationships:\n" + "\n".join(rel_lines[:30]))
    if enum_lines:
        lines.append("AP-12 Enumerations:\n" + "\n".join(enum_lines[:20]))
    if held_table_ids:
        tp_by_id = {tp.table_id: tp for tp in table_profiles}
        held_lines: list[str] = []
        for htid in held_table_ids:
            tp = tp_by_id.get(htid)
            if tp is not None:
                cols = ", ".join(f"{c.col_name}:{c.sql_type}" for c in tp.columns)
                held_lines.append(f"  - table_id={htid} ({tp.table_name}): [{cols}]")
            else:
                held_lines.append(f"  - table_id={htid}")
        lines.append(
            "Held / Unbound Tables (when proposing AddConcept here, bind EVERY non-excluded "
            "column with explicit attribute_name in table_bindings):\n"
            + "\n".join(held_lines)
        )
    if clarification_questions:
        q_lines = [
            f"  - {q.question_id}: {q.concept_name} - {q.title}"
            for q in clarification_questions[:15]
        ]
        lines.append("Open Clarifications:\n" + "\n".join(q_lines))

    digest = "\n".join(lines)
    if len(digest) > max_chars:
        return digest[: max_chars - 3] + "..."
    return digest


def format_step4_prompt(
    *,
    project_id: str,
    ontology: GraphAOntology,
    profiles: list[SourceProfile],
    doc_summaries: list[str],
    discovery_mode: str,
    hint: str | None,
    answers: dict[str, str] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    post_pin_digest: str | None = None,
    max_cols_per_table: int = 12,
    business_context_hints: str | None = None,
) -> str:
    """Build compact stateless Step 4 coordinator prompt with PK/FK-first column selection."""
    fk_cols_by_tid: dict[str, set[str]] = {}
    for ov in containment_overlaps:
        if ov.confidence_tier == "LOW_SUPPRESSED":
            continue
        lcols = ov.left_cols or [ov.left_col]
        fk_cols_by_tid.setdefault(ov.left_table_id, set()).update(lcols)

    table_lines: list[str] = []
    for prof in profiles:
        for tbl in prof.tables:
            selected, overflow = _select_pk_fk_first_columns(
                tbl.columns,
                fk_cols_by_tid.get(tbl.table_id, set()),
                max_cols=max_cols_per_table,
            )
            cols = ", ".join(f"{c.col_name}:{c.sql_type}{tag}" for c, tag in selected)
            if overflow > 0:
                cols = f"{cols}, ... (+{overflow} more)"
            table_lines.append(
                f"- source_id={prof.source_id} table_id={tbl.table_id} "
                f"({tbl.row_count_est} rows): [{cols}]"
            )
    existing = ", ".join(c.concept_name for c in ontology.concepts[:25]) or "none"
    parts = [
        f"Project: {project_id} | Domain namespace: {ontology.domain_namespace} | "
        f"Ontology v{ontology.ontology_version} | Mode: {discovery_mode}",
        f"Existing concepts: {existing}",
        "Structured tables:\n" + ("\n".join(table_lines) if table_lines else "- none"),
        "Documents:\n" + ("\n".join(doc_summaries) if doc_summaries else "- none"),
        "INSTRUCTIONS: All available source schemas and documents are supplied above. "
        "Do NOT call local filesystem or shell tools (`read_file`, `run_command`, etc.). "
        "If MCP Coordinator tools (`ground_columns`, `ground_documents`, `search_concepts`, "
        "`search_fibo`, `propose_ontology_delta`, `dispatch_scout`, `ask_domain_clarification` "
        "via `mcp__opendv_broker__*`) are attached, use them (call `ground_columns` on tables "
        "and `ground_documents` on documents); otherwise propose additive Graph A deltas directly "
        "inside JSON matching "
        "Step4CoordinatorOutput (`proposed_ops`, `clarification_questions`, `summary`) "
        "and finish immediately without committing Graph A. Every item in `proposed_ops` MUST "
        'include `"op_type"` (`AddConcept` with inline `attributes`/`table_bindings` and valid '
        '`key_authority_tier` in `TIER_1_GLOBAL_STANDARD | TIER_2_ENTERPRISE_SOR | '
        'TIER_3_LOCAL_SCOPED` and multi-column `table_bindings` with explicit `"attribute_name"` '
        'for EVERY mapped attribute — except doc-only SCEN-04 concepts with `source_citations` '
        'and `table_bindings: []`, `AddAttribute` with nested `"attribute": '
        '{"name", "logical_type", "sql_type_hint", "nullable", "is_business_key", "is_pii"}`, '
        '`AddRelationship` with nested '
        '`"relationship": {"relationship_uri": "urn:...", "relationship_name": "...", '
        '"source_concept_uri": "urn:...", "target_concept_uri": "urn:...", "cardinality": '
        '"ONE_TO_ONE|ONE_TO_MANY|MANY_TO_ONE|MANY_TO_MANY", "target_link": "lnk_...", '
        '"grain_semantics": "...", "description": "..."}`, `AddTableBinding`) — '
        'example: `{"op_type": "AddConcept", "concept_uri": "urn:ns:Name", "concept_name": "Name", '
        '"description": "...", "key_authority_tier": "TIER_1_GLOBAL_STANDARD", '
        '"attributes": [{"name": "col_a", ...}, {"name": "col_b", ...}], '
        '"table_bindings": [{"source_id": "...", "table_id": "...", "col_name": "col_a", '
        '"attribute_name": "col_a"}, {"source_id": "...", "table_id": "...", '
        '"col_name": "col_b", "attribute_name": "col_b"}]}`.',
    ]
    if post_pin_digest:
        parts.append(
            "Note: Grounded projection deltas summarized below are ALREADY pre-staged; "
            "leave `proposed_ops` empty (`[]`) unless adding new cross-table concepts or "
            f"relationships.\n\nPost-Pin Projection Digest:\n{post_pin_digest}"
        )
    fenced_hints = format_untrusted_business_context(business_context_hints)
    if fenced_hints:
        parts.append(f"Project business context:\n{fenced_hints}")
    if hint:
        parts.append(f"Steward hint: {hint}")
    if answers:
        parts.append(f"Steward Hold answers: {answers}")
    return "\n\n".join(parts)


_DELTA_ADAPTER: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)


class Step4CoordinatorOutput(StrictModel):
    """Compact structured output returned by Step 4 ontology coordinator turns."""

    proposed_ops: list[dict[str, Any]] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    staged_candidate_ids: list[str] = Field(default_factory=list)
    summary: str = ""


def parse_step4_coordinator_output(
    structured_output: Any,
    text_output: str,
) -> Step4CoordinatorOutput | None:
    """Parse structured or JSON text output from a Step 4 coordinator turn."""
    if isinstance(structured_output, Step4CoordinatorOutput):
        return structured_output
    if isinstance(structured_output, dict):
        try:
            return Step4CoordinatorOutput.model_validate(structured_output)
        except ValidationError:
            return None
    if text_output.strip().startswith("{"):
        try:
            raw_txt = json.loads(text_output)
            if isinstance(raw_txt, dict):
                return Step4CoordinatorOutput.model_validate(raw_txt)
        except (json.JSONDecodeError, ValidationError):
            return None
    return None


def build_step4_wrapped_ops(
    proposed_ops: list[dict[str, Any]],
    *,
    run_id: str,
    knowledge_source: KnowledgeSource | None = None,
    reference_pack_id: str | None = None,
    reference_pack_sha256: str | None = None,
) -> list[ClientAdditiveOp]:
    """Normalize and validate additive Step 4 coordinator delta operations."""
    wrapped_ops: list[ClientAdditiveOp] = []
    for raw_op in proposed_ops:
        for norm_op in normalize_step4_raw_ops(
            raw_op,
            knowledge_source=knowledge_source,
            reference_pack_id=reference_pack_id,
            reference_pack_sha256=reference_pack_sha256,
        ):
            wrapped_ops.append(validate_step4_additive_op(norm_op, run_id=run_id))
    return wrapped_ops
