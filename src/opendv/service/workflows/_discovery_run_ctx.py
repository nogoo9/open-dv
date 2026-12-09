"""Step 4 source/document context assembly and prompt formatting."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import Field, TypeAdapter, ValidationError

from opendv.grounding.kernel.pii_core import format_untrusted_document_evidence
from opendv.modeling.token_utils import format_untrusted_business_context
from opendv.models.diagnostics import ClarificationQuestion, StrictModel
from opendv.models.document_ir import DOC_SOURCE_KINDS
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.project import ConceptMemorySpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ConceptSummary
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service.parsing_svc import ParsingService, _summarize_document_map
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
)
from opendv.service.workflows._ocr_hydration import select_latest_ocr_receipts
from opendv.service.workflows._ontology_grounding import extract_attr_scalar_patch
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
    validate_step4_additive_op as validate_step4_additive_op,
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
            (None, None, None) if src.status == "METADATA_ONLY_BINARY_ABSENT"
            else resolve_doc_source_with_digest(
                project_service, workspace_root, project_id, src, wave_id=wave_id
            )
        )
        unapproved: list[int] = []
        if disk_path is None and raw_bytes is None:
            readiness = "BINARY_ABSENT"
        else:
            exp_sha = binary_sha or expected_attachment_sha256(project_service, view, src.source_id)
            rcpts_by_page = select_latest_ocr_receipts(load_matched_ocr_receipts(
                project_service, project_id, source_id=src.source_id, dmap=dmap,
                dmap_rev_id=dmap_rev_id, expected_binary_sha256=exp_sha, wave_id=wave_id,
            ))
            unapproved = sorted(
                pg.page_number for pg in dmap.pages
                if pg.is_scanned_or_low_density and pg.page_number not in approved
            )
            readable_cnt = sum(
                1 for pg in dmap.pages
                if (
                    (not pg.is_scanned_or_low_density or pg.page_number in approved)
                    and pg.char_count > 0
                ) or (
                    pg.page_number in approved
                    and pg.page_number in rcpts_by_page
                    and bool(rcpts_by_page[pg.page_number].ocr_text_masked.strip())
                )
            )
            readiness = (
                "SCAN_UNAPPROVED" if unapproved and readable_cnt == 0
                else "PARTIAL_SCAN_UNAPPROVED" if unapproved
                else "EMPTY_TEXT" if readable_cnt == 0 else "READY"
            )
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
    project_service: ProjectService, project_id: str, workspace_root: Path
) -> list[ConceptSummary]:
    """Assemble ConceptSummary entries from workspace seeds and persisted concept memory."""
    out = [
        ConceptSummary(
            concept_uri=f"seed:{seed.seed_id}", concept_name=seed.domain_namespace,
            source_layer="workspace_seed", locked_in_vault=False,
        )
        for seed, _ont in discover_workspace_seeds(workspace_root)
    ]
    for art in list_all_project_artifacts(
        project_service, project_id, kind=ArtifactKind.CONCEPT_MEMORY,
        is_active_only=True, include_payload=True,
    ):
        if art.payload is not None and (
            mem := ConceptMemorySpec.model_validate(art.payload)
        ).concept_uri:
            out.append(ConceptSummary(
                concept_uri=mem.concept_uri, concept_name=mem.term,
                source_layer="concept_memory", locked_in_vault=False,
            ))
    return out


def _select_pk_fk_first_columns(
    columns: Sequence[ColumnProfile], containment_fk_cols: set[str], *, max_cols: int = 12
) -> tuple[list[tuple[ColumnProfile, str]], int]:
    pk_cols = [
        (c, "(PK)")
        for _, _, c in sorted(
            (c.pk_ord if c.pk_ord is not None else 999, i, c)
            for i, c in enumerate(columns) if c.is_pk
        )
    ]
    fk_cols = [
        (c, "(FK)") for c in columns
        if not c.is_pk and (bool(c.fk_ref) or c.col_name in containment_fk_cols)
    ]
    other_cols = [
        (c, "") for c in columns
        if not c.is_pk and not c.fk_ref and c.col_name not in containment_fk_cols
    ]
    sel = [*pk_cols, *fk_cols, *other_cols[: max(0, max_cols - len(pk_cols) - len(fk_cols))]]
    return sel, max(0, len(columns) - len(sel))


def build_post_pin_projection_digest(
    *,
    pinned_glossary: PinnedGlossaryRevision | None,
    suggested_deltas: Sequence[OntologyDelta],
    clarification_questions: Sequence[ClarificationQuestion],
    pack_id: str,
    pack_sha256: str,
    held_table_ids: Sequence[str] = (),
    table_profiles: Sequence[TableProfile] = (),
    blind_spot_hints: Sequence[Mapping[str, Any]] | None = None,
    max_chars: int = 12000,
) -> str:
    """Build bounded Post-Pin Projection Digest for non-MCP agy Phase-B prompts."""
    lines: list[str] = [
        (
            f"Active Pinned Glossary: {pinned_glossary.rev_key} (sha256="
            f"{pinned_glossary.glossary_sha256[:12]}, terms={pinned_glossary.term_count}, "
            f"pack_id={pack_id})"
        )
        if pinned_glossary is not None
        else f"Active Knowledge Pack: {pack_id} (sha256={pack_sha256[:12]})"
    ]
    concept_lines, rel_lines, enum_lines = [], [], []
    attrs_by_uri: dict[str, list[str]] = {}
    for op in suggested_deltas:
        if op.op_type == "AddAttribute":
            attrs_by_uri.setdefault(op.concept_uri, []).append(op.attribute.name)
    for op in suggested_deltas:
        if op.op_type == "AddConcept":
            rcpts = [
                f"{m.standard_uri}#{m.grounding_receipt_id}"
                for m in op.external_mappings if m.grounding_receipt_id
            ]
            b_items = list(dict.fromkeys(f"{b.table_id}:{b.col_name}" for b in op.table_bindings))
            a_names = list(dict.fromkeys([
                *(a.name for a in op.attributes), *attrs_by_uri.get(op.concept_uri, ())
            ]))
            b_s = f" tables=[{','.join(b_items[:8])}]" if b_items else ""
            a_s = f" attrs=[{','.join(a_names[:12])}]" if a_names else ""
            r_s = f" receipts=[{','.join(rcpts[:3])}]" if rcpts else ""
            concept_lines.append(f"  - {op.concept_name} ({op.concept_uri}){b_s}{a_s}{r_s}")
        elif op.op_type == "AddRelationship":
            rel = op.relationship
            sc = rel.source_col_names or ([rel.source_col_name] if rel.source_col_name else [])
            tc = rel.target_col_names or ([rel.target_col_name] if rel.target_col_name else [])
            rel_lines.append(f"  - {rel.target_link}: {rel.source_table_id or ''}{sc} -> {tc}")
        elif op.op_type == "AddEnumeration":
            en = op.enumeration
            enum_lines.append(
                f"  - {en.enumeration_name} ({en.enum_uri}) table={en.target_reference_table or ''}"
            )

    for hdr, items in (
        ("Staged Concepts", concept_lines[:30]),
        ("Containment / FK Relationships", rel_lines[:30]),
        ("AP-12 Enumerations", enum_lines[:20]),
    ):
        if items:
            lines.append(f"{hdr}:\n" + "\n".join(items))
    if held_table_ids:
        tp_by_id = {tp.table_id: tp for tp in table_profiles}
        held_lines = [
            f"  - table_id={ht} ({tp.table_name}): "
            f"[{', '.join(f'{c.col_name}:{c.sql_type}' for c in tp.columns)}]"
            if (tp := tp_by_id.get(ht)) is not None else f"  - table_id={ht}"
            for ht in held_table_ids
        ]
        lines.append(
            "Held / Unbound Tables (when proposing AddConcept here, bind EVERY non-excluded "
            "column with explicit attribute_name in table_bindings):\n" + "\n".join(held_lines)
        )
    if clarification_questions:
        lines.append(
            "Open Clarifications:\n"
            + "\n".join(
                f"  - {q.question_id}: {q.concept_name} - {q.title}"
                for q in clarification_questions[:15]
            )
        )
    if blind_spot_hints:
        bs_lines = [
            f"  - [{h.get('cluster_id', '')}] {h.get('kind', '')} on {h.get('table_id', '')} "
            f"cols={h.get('col_names', [])} blocks=" + repr([
                (b.get("doc_id"), b.get("page_number"), b.get("block_id"))
                for b in (h.get("matched_blocks") or ())[:2]
            ])
            for h in blind_spot_hints[:12]
        ]
        ev_blocks: dict[tuple[str, int, str], str] = {}
        for h in blind_spot_hints:
            for b in h.get("matched_blocks") or ():
                txt = str(b.get("text_sanitized") or "").strip()
                k = (
                    str(b.get("doc_id") or ""),
                    int(b.get("page_number") or 1),
                    str(b.get("block_id") or ""),
                )
                if txt and k[0] and k[2] and k not in ev_blocks:
                    ev_blocks[k] = format_untrusted_document_evidence(*k, txt)
        lines.append("Document Blind-Spot Hints:\n" + "\n".join(bs_lines))
        if ev_blocks:
            lines.append("Document Evidence Blocks:\n" + "\n".join(ev_blocks.values()))

    digest = "\n".join(lines)
    return digest[: max_chars - 3] + "..." if len(digest) > max_chars else digest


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
                tbl.columns, fk_cols_by_tid.get(tbl.table_id, set()), max_cols=max_cols_per_table
            )
            cols = ", ".join(f"{c.col_name}:{c.sql_type}{tag}" for c, tag in selected)
            if overflow > 0:
                cols += f", ... (+{overflow} more)"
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
        "INSTRUCTIONS: All schemas/docs are above; do NOT call filesystem or shell tools. "
        "If MCP tools (`ground_columns`, `ground_documents`, `search_concepts`, `search_fibo`, "
        "`propose_ontology_delta`, `dispatch_scout`, `ask_domain_clarification` via "
        "`mcp__opendv_broker__*`) are attached, use them (`ground_columns` on tables, "
        "`ground_documents` on docs); else return Step4CoordinatorOutput JSON (`proposed_ops`, "
        "`clarification_questions`, `summary`) without committing Graph A. Each op needs "
        '`"op_type"`: `AddConcept` (`attributes`/`table_bindings` with `"attribute_name"` per '
        "mapped attr, except doc-only SCEN-04 `source_citations` + `table_bindings: []`, "
        "`key_authority_tier` in "
        "`TIER_1_GLOBAL_STANDARD|TIER_2_ENTERPRISE_SOR|TIER_3_LOCAL_SCOPED`), "
        "`AddAttribute` (`attribute: "
        "{name,logical_type,sql_type_hint,nullable,is_business_key,is_pii}`), "
        "`AddRelationship` (`relationship: {relationship_uri,relationship_name,source_concept_uri,"
        "target_concept_uri,cardinality,target_link,grain_semantics,description}`), "
        "`AddTableBinding`, `AddEnumeration` (`enumeration: {enum_uri,enumeration_name,"
        "target_reference_table,codes,description}`), `UpdateAttributeMetadata`, "
        "`AddSourceCitation` (`citation: {doc_id,page_number,verbatim_quote}`).",
    ]
    if post_pin_digest:
        parts.append(
            "Baseline deltas below are pre-staged. With MCP tools, use propose_ontology_delta; "
            "without MCP tools, keep `proposed_ops` concise (<=25 ops: new/split concepts, "
            "cross-table links, enumerations, modified-only attr/PII updates, and verbatim "
            "citations from Document Evidence Blocks; omit repeating unchanged attributes).\n\n"
            f"Post-Pin Projection Digest:\n{post_pin_digest}"
        )
    if fenced := format_untrusted_business_context(business_context_hints):
        parts.append(f"Project business context:\n{fenced}")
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
    structured_output: Any, text_output: str
) -> Step4CoordinatorOutput | None:
    """Parse structured or JSON text output from a Step 4 coordinator turn."""
    if isinstance(structured_output, Step4CoordinatorOutput):
        return structured_output
    raw_obj: Any = structured_output if isinstance(structured_output, dict) else None
    if raw_obj is None and text_output.strip().startswith("{"):
        try:
            decoded = json.loads(text_output)
            raw_obj = decoded if isinstance(decoded, dict) else None
        except json.JSONDecodeError:
            return None
    if raw_obj is None:
        return None
    try:
        return Step4CoordinatorOutput.model_validate(raw_obj)
    except ValidationError:
        return None


def build_eff_ont_and_attrs(
    base_ont: GraphAOntology, staged_envs: Sequence[Any], batch_ops: Sequence[Any]
) -> tuple[GraphAOntology, dict[str, set[str]]]:
    """Fold staged revisions and batch ops into an effective ontology snapshot."""
    concepts = {c.concept_uri: c for c in base_ont.concepts}
    rels = {r.relationship_uri: r for r in base_ont.relationships}
    known = {c.concept_uri: {a.name for a in c.attributes} for c in base_ont.concepts}
    deferred_attrs: dict[str, list[Any]] = {}

    def _absorb(raw_op: Any) -> None:
        op: Any = _DELTA_ADAPTER.validate_python(raw_op) if isinstance(raw_op, Mapping) else raw_op
        ot, cu = getattr(op, "op_type", None), getattr(op, "concept_uri", None)
        if ot == "AddConcept" and cu:
            merged = list(op.attributes)
            seen_a = {a.name for a in merged}
            for da in deferred_attrs.pop(cu, ()):
                if da.name not in seen_a:
                    merged.append(da)
                    seen_a.add(da.name)
            known.setdefault(cu, set()).update(seen_a)
            concepts.setdefault(cu, CanonicalBusinessConcept(
                concept_uri=cu, concept_name=op.concept_name, description=op.description or "",
                key_authority_tier=op.key_authority_tier, attributes=merged,
            ))
        elif ot == "AddAttribute" and cu:
            known.setdefault(cu, set()).add(op.attribute.name)
            if (c := concepts.get(cu)) is None:
                deferred_attrs.setdefault(cu, []).append(op.attribute)
            elif all(a.name != op.attribute.name for a in c.attributes):
                concepts[cu] = c.model_copy(update={"attributes": [*c.attributes, op.attribute]})
        elif ot == "SetDescription" and cu and (c := concepts.get(cu)) is not None:
            concepts[cu] = c.model_copy(update={"description": op.description})
        elif ot == "UpdateAttributeMetadata" and cu and (c := concepts.get(cu)) is not None:
            if patch := extract_attr_scalar_patch(op):
                concepts[cu] = c.model_copy(update={"attributes": [
                    a.model_copy(update=patch) if a.name == op.attribute_name else a
                    for a in c.attributes
                ]})
        elif ot == "AddRelationship":
            rels.setdefault(op.relationship.relationship_uri, op.relationship)
        elif (
            ot == "UpdateRelationshipMetadata"
            and (ru := getattr(op, "relationship_uri", None))
            and (r := rels.get(ru)) is not None
            and op.description is not None
        ):
            rels[ru] = r.model_copy(update={"description": op.description})

    for env in staged_envs:
        if (raw := getattr(env, "payload", None)) is not None:
            for s_op in (
                raw.get("staged_ops", []) if isinstance(raw, Mapping)
                else getattr(raw, "staged_ops", [])
            ) or ():
                _absorb(s_op)
    for item in batch_ops:
        _absorb(getattr(item, "op", item))
    upd = {"concepts": list(concepts.values()), "relationships": list(rels.values())}
    return base_ont.model_copy(update=upd), known
