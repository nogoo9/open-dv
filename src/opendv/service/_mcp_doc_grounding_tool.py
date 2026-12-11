"""Step-4 synchronous MCP ground_documents tool (<= 64 KB, server-minted receipts)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from opendv.agents._pii_redact import redact_telemetry_text
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.diagnostics import DocumentCitationRef, VerifierDiagnostic
from opendv.models.document_ir import DOC_SOURCE_KINDS
from opendv.models.enrichment import RetrievedDocumentBlock
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import (
    CandidateMapping,
    DocumentMentionGroundingResult,
    DocumentTableGroundingResult,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta, UpdateRelationshipMetadata
from opendv.models.project_spi import ArtifactWriteOp, ProjectView
from opendv.models.sources import DocumentMap, SourceSummary
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.service._mcp_grounding_helpers import (
    load_project_grounding_inputs,
    resolve_active_glossary_labels,
)
from opendv.service._mcp_grounding_helpers import (
    project_doc_deltas as _project_doc_deltas,
)
from opendv.service._mcp_grounding_tool import (
    _ELIGIBLE_PREDICATES,
    _MAX_MCP_GROUND_BYTES,
    _serialize_choice,
    apply_size_cascade_items,
)
from opendv.service._mcp_ports import (
    commit_project_artifacts,
    grounding_receipt_write_op,
)
from opendv.service._mcp_tool_helpers import load_doc_ir_for_ctx, resolve_doc_records_and_inputs
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._doc_enrichment import (
    ENRICHMENT_PACKET_MAX_BYTES,
    retrieve_trimmed_enrichment_packets,
)
from opendv.service.workflows._doc_enrichment_verify import snap_citation_ref
from opendv.service.workflows._ontology_grounding import (
    _inline_citations,
    is_auto_generated_description,
    map_op_citations,
)
from opendv.service.workflows._ontology_knowledge_ctx import (
    build_in_run_ontology,
    build_project_knowledge_source,
    resolve_mapping_pack_meta,
)
from opendv.verifier._citation_verify import verify_and_resolve_citation

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext


def _flat_steward_notes(
    ctx: BrokerToolContext,
    steward_notes: dict[str, str] | None,
    doc_records: Sequence[tuple[str, DocumentMap, SourceSummary]],
) -> list[str]:
    notes: list[str] = []
    if ctx.steward_answers:
        if isinstance(ctx.steward_answers, dict):
            notes.extend(f"{k}: {v}" for k, v in ctx.steward_answers.items() if str(v).strip())
        elif isinstance(ctx.steward_answers, Sequence) and not isinstance(ctx.steward_answers, str):
            notes.extend(str(x).strip() for x in ctx.steward_answers if str(x).strip())
    if not steward_notes:
        return notes
    allowed_keys = {"global", "*"}
    for sid, dmap, _rec in doc_records:
        allowed_keys.update((sid, dmap.doc_id, dmap.filename))
    for raw_k, raw_v in steward_notes.items():
        key = str(raw_k).strip()
        val = str(raw_v).strip()
        if val and key in allowed_keys:
            notes.append(val)
    return list(dict.fromkeys(notes))


def _mint_doc_receipt(
    ctx: BrokerToolContext,
    *,
    target_kind: Literal["document_concept", "document_table"],
    doc_id: str,
    citation: DocumentCitationRef,
    top: CandidateMapping | None,
    status: str,
    source: KnowledgeSource,
    write_ops: list[ArtifactWriteOp],
    wave_id: str | None,
) -> GroundingReceipt | None:
    if (
        status != "MATCHED"
        or top is None
        or top.origin_kind != "reference_standard"
        or top.suggested_predicate not in _ELIGIBLE_PREDICATES
        or not citation.content_sha256
    ):
        return None
    fallback_meta = source.metadata
    pack_id, pack_sha = resolve_mapping_pack_meta(
        top.entry_id,
        None,
        source,
        fallback_id=fallback_meta.source_id,
        fallback_sha256=fallback_meta.sha256,
    )
    rcpt = GroundingReceipt(
        target_kind=target_kind,
        table_id=None,
        source_column=None,
        schema_fingerprint=None,
        doc_id=doc_id,
        doc_sha256=citation.content_sha256,
        page_number=citation.page_number,
        standard_uri=top.entry_id,
        reference_pack_id=pack_id,
        reference_pack_sha256=pack_sha,
        confidence=top.to_quantized_confidence(),
        mapping_type=top.suggested_predicate,
        table_anchor_uri=None,
        provenance="server_verified",
    )
    write_ops.append(
        grounding_receipt_write_op(
            rcpt, run_id=ctx.run_id, wave_id=wave_id, reason="ground_documents"
        )
    )
    return rcpt


def _serialize_doc_item(
    kind_choices: Sequence[CandidateMapping],
    extra: dict[str, Any],
) -> dict[str, Any]:
    top = _serialize_choice(kind_choices[0]) if kind_choices else None
    runners = [_serialize_choice(ch) for ch in kind_choices[1:]]
    return {
        **extra,
        "top_choice": top,
        "runner_ups": runners,
        "runner_ups_count": len(runners),
    }


def coord_ground_documents(
    ctx: BrokerToolContext,
    *,
    doc_ids: list[str] | None = None,
    mention_offset: int = 0,
    steward_notes: dict[str, str] | None = None,
    max_choices: int = 3,
    cluster_id: str | None = None,
    table_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Synchronously ground unstructured project documents, mint receipts, and enforce <= 64 KB."""
    ctx.budget_tracker.check_and_consume(
        {
            "doc_ids": doc_ids,
            "mention_offset": mention_offset,
            "steward_notes": steward_notes,
            "max_choices": max_choices,
            "cluster_id": cluster_id,
            "table_ids": table_ids,
        },
        tool_name="ground_documents",
    )
    ctx.coord().emit(
        "TOOL_CALL",
        {
            "tool_name": "ground_documents",
            "args_redacted": redact_telemetry_text(
                f"docs={doc_ids},offset={mention_offset},cluster={cluster_id},tables={table_ids}"
            ),
        },
    )
    if mention_offset < 0 or max_choices < 1:
        raise OpenDVError(
            "mention_offset must be >= 0 and max_choices must be >= 1.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )

    view, target_docs, doc_inputs, enr_inputs = resolve_doc_records_and_inputs(ctx, doc_ids=doc_ids)
    wave_id = ctx.wave_id or view.open_wave_id
    if mention_offset > 0 and len(target_docs) != 1:
        raise OpenDVError(
            "mention_offset > 0 requires single-document scope.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )

    flat_notes = _flat_steward_notes(ctx, steward_notes, target_docs)
    overlay = build_project_knowledge_source(
        ctx.project_service,
        ctx.project_id,
        run_id=ctx.run_id,
        base_source=ctx.fibo_source,
        fibo_loader=getattr(ctx.bm25_matcher, "loader", None),
        discovery_mode=ctx.discovery_mode,
        steward_answers=flat_notes or ctx.steward_answers,
    )
    meta = overlay.metadata

    if cluster_id is not None or table_ids is not None:
        _, source_profiles, tbl_profs, _, _, cat_meta, overlaps, _, shards = (
            load_project_grounding_inputs(
                ctx.project_service,
                ctx.project_id,
                runtime_store=ctx.runtime_store,
                secret_store=getattr(ctx, "secret_store", None),
                wave_id=ctx.wave_id,
            )
        )
        if tbl_profs:
            latest_snap = (
                next(reversed(ctx.grounding_snapshot_cache.values()))
                if ctx.grounding_snapshot_cache
                else None
            )
            pkt_cap = min(
                ENRICHMENT_PACKET_MAX_BYTES,
                max(256, ctx.budget_tracker.budget.max_tool_payload_bytes - 4096),
            )
            cc_blocks: list[RetrievedDocumentBlock] = []
            trimmed, metrics, idx = retrieve_trimmed_enrichment_packets(
                enr_inputs,
                source_profiles=source_profiles,
                catalog_metadata=cat_meta,
                containment_overlaps=overlaps,
                grounding_response=latest_snap.response if latest_snap is not None else None,
                existing_ontology=build_in_run_ontology(
                    ctx.project_service, ctx.project_id, run_id=ctx.run_id
                ),
                active_glossary_labels=resolve_active_glossary_labels(
                    ctx.project_service, ctx.project_id, ctx.fibo_source
                ),
                cluster_shards=shards,
                cluster_id=cluster_id,
                table_ids=table_ids,
                seen_block_keys=None,
                cache=ctx._doc_block_index_cache,
                max_bytes=pkt_cap,
                cross_cutting_out=cc_blocks,
            )
            ctx.doc_block_index = idx
            readable_ids = {d.doc_id for d in enr_inputs}
            anchored_docs: list[dict[str, Any]] = []
            for _sid, dmap, src_row in target_docs:
                ap_src = src_row.approved_scan_pages or dmap.approved_scan_pages
                approved_set = {int(p) for p in ap_src}
                unapproved = sorted(
                    pg.page_number
                    for pg in dmap.pages
                    if pg.is_scanned_or_low_density and pg.page_number not in approved_set
                )
                readiness = (
                    "BINARY_ABSENT" if dmap.doc_id not in readable_ids
                    else "SCAN_UNAPPROVED" if unapproved and len(unapproved) >= len(dmap.pages)
                    else "PARTIAL_SCAN_UNAPPROVED" if unapproved else "READY"
                )
                anchored_docs.append({
                    "doc_id": dmap.doc_id, "filename": dmap.filename, "readiness_status": readiness,
                    "unapproved_scan_pages": unapproved, "mentions": [], "embedded_tables": [],
                    "suggested_deltas": [], "suggested_deltas_truncated": False,
                    "next_mention_offset": None,
                })
            metrics_dump = metrics.model_dump(mode="json")
            anchored_payload: dict[str, Any] = {
                "knowledge_source_version": meta.version,
                "knowledge_source_sha256": meta.sha256,
                "documents": anchored_docs,
                "truncated_doc_ids": [],
                "enrichment_packets": [p.model_dump(mode="json") for p in trimmed],
                "cross_cutting_blocks": [b.model_dump(mode="json") for b in cc_blocks],
                "enrichment_metrics": metrics_dump,
            }
            ctx.budget_tracker.check_payload_size(anchored_payload, label="ground_documents result")
            ctx.coord().emit(
                "TOOL_RESULT",
                {
                    "tool_name": "ground_documents",
                    "ok": True,
                    "summary": f"{len(anchored_docs)} documents, {len(trimmed)} packets",
                    "enrichment_retrieval_metrics": metrics_dump,
                },
            )
            return anchored_payload

    engine = UnstructuredGroundingEngine(overlay)
    raw_results = engine.ground(doc_inputs, max_choices=max_choices)

    active_ont = build_in_run_ontology(ctx.project_service, ctx.project_id, run_id=ctx.run_id)
    receipts_by_id: dict[str, GroundingReceipt] = {}
    write_ops: list[ArtifactWriteOp] = []
    out_docs: list[dict[str, Any]] = []
    for res in raw_results:
        upd_mentions: list[DocumentMentionGroundingResult] = []
        for m in res.mentions:
            top = m.choices[0] if m.choices else None
            rcpt = _mint_doc_receipt(
                ctx,
                target_kind="document_concept",
                doc_id=res.doc_id,
                citation=m.citation,
                top=top,
                status=m.status,
                source=overlay,
                write_ops=write_ops,
                wave_id=wave_id,
            )
            if rcpt is not None:
                receipts_by_id[rcpt.receipt_id] = rcpt
                m = m.model_copy(update={"grounding_receipt_id": rcpt.receipt_id})
            upd_mentions.append(m)

        upd_tables: list[DocumentTableGroundingResult] = []
        for tbl in res.embedded_tables:
            top = tbl.concept_choices[0] if tbl.concept_choices else None
            rcpt = _mint_doc_receipt(
                ctx,
                target_kind="document_table",
                doc_id=res.doc_id,
                citation=tbl.citation,
                top=top,
                status=tbl.status,
                source=overlay,
                write_ops=write_ops,
                wave_id=wave_id,
            )
            if rcpt is not None:
                receipts_by_id[rcpt.receipt_id] = rcpt
                tbl = tbl.model_copy(update={"grounding_receipt_id": rcpt.receipt_id})
            upd_tables.append(tbl)

        upd_res = res.model_copy(
            update={"mentions": upd_mentions, "embedded_tables": upd_tables}
        )
        if mention_offset > 0 and upd_res.mentions and mention_offset >= len(upd_res.mentions):
            raise OpenDVError(
                f"mention_offset ({mention_offset}) exceeds mention count for "
                f"'{upd_res.filename}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=ctx.run_id,
            )

        deltas = _project_doc_deltas(
            upd_res,
            domain_namespace=view.domain_namespace,
            active_ont=active_ont,
            receipts_by_id=receipts_by_id,
        )
        m_dicts = [
            _serialize_doc_item(
                m.choices,
                {
                    "status": m.status,
                    "surface_form": m.surface_form,
                    "section_heading_path": list(m.section_heading_path),
                    "corroborating_occurrences": m.corroborating_occurrences,
                    "existing_concept_uri": m.existing_concept_uri,
                    "is_scen04_candidate": m.is_scen04_candidate,
                    "grounding_receipt_id": m.grounding_receipt_id,
                    "citation": m.citation.model_dump(mode="json"),
                    "steward_summary": m.steward_summary,
                },
            )
            for m in upd_res.mentions
        ]
        sliced_mentions = m_dicts[mention_offset:] if mention_offset > 0 else m_dicts
        t_dicts = (
            [
                _serialize_doc_item(
                    tbl.concept_choices,
                    {
                        "status": tbl.status,
                        "existing_concept_uri": tbl.existing_concept_uri,
                        "is_scen04_candidate": tbl.is_scen04_candidate,
                        "table_caption": tbl.table_caption,
                        "headers": list(tbl.headers),
                        "suggested_concept_name": tbl.suggested_concept_name,
                        "grounding_receipt_id": tbl.grounding_receipt_id,
                        "citation": tbl.citation.model_dump(mode="json"),
                    },
                )
                for tbl in upd_res.embedded_tables
            ]
            if mention_offset == 0
            else []
        )
        out_docs.append(
            {
                "doc_id": upd_res.doc_id,
                "filename": upd_res.filename,
                "readiness_status": upd_res.readiness_status,
                "unapproved_scan_pages": list(upd_res.unapproved_scan_pages),
                "mentions": sliced_mentions,
                "embedded_tables": t_dicts,
                "suggested_deltas": [op.model_dump(mode="json") for op in deltas],
                "suggested_deltas_truncated": False,
                "next_mention_offset": None,
            }
        )

    if write_ops:
        commit_project_artifacts(
            ctx.project_service,
            ctx.project_id,
            run_id=ctx.run_id,
            writes=write_ops,
            expected_lease_epoch=ctx.expected_lease_epoch,
        )

    meta = overlay.metadata
    payload: dict[str, Any] = {
        "knowledge_source_version": meta.version,
        "knowledge_source_sha256": meta.sha256,
        "documents": out_docs,
        "cross_cutting_blocks": [],
        "truncated_doc_ids": [],
    }
    limit = min(_MAX_MCP_GROUND_BYTES, ctx.budget_tracker.budget.max_tool_payload_bytes)
    apply_size_cascade_items(
        payload,
        items_key="documents",
        subitems_keys=("mentions", "embedded_tables"),
        id_getter=lambda doc: str(doc["doc_id"]),
        truncated_ids_key="truncated_doc_ids",
        next_offset_key="next_mention_offset",
        offset=mention_offset,
        limit=limit,
    )
    ctx.budget_tracker.check_payload_size(payload, label="ground_documents result")
    ctx.coord().emit(
        "TOOL_RESULT",
        {
            "tool_name": "ground_documents",
            "ok": True,
            "summary": f"{len(payload['documents'])} documents",
        },
    )
    return payload


def validate_agent_rel_update(
    op: UpdateRelationshipMetadata, eff_ont: GraphAOntology, locked_links: set[str], *, run_id: str
) -> None:
    """Enforce additive-only UpdateRelationshipMetadata rules for agent proposals."""
    if (
        op.relationship_uri in locked_links or op.standard_property_uri is not None
        or op.role_uri is not None or op.played_by_uri is not None
    ):
        raise OpenDVError(
            f"Agent cannot modify locked/structural relationship '{op.relationship_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=run_id,
        )
    rel = next(
        (r for r in eff_ont.relationships if r.relationship_uri == op.relationship_uri), None
    )
    if rel is not None and (
        rel.target_link in locked_links
        or (
            op.description is not None
            and not is_auto_generated_description(rel.relationship_name, rel.description)
            and op.description != rel.description
        )
        or (op.grain_semantics is not None and rel.grain_semantics.strip()
            and op.grain_semantics != rel.grain_semantics)
    ):
        raise OpenDVError(
            f"UpdateRelationshipMetadata violates additive/lock rules on '{op.relationship_uri}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION, run_id=run_id,
        )


def resolve_op_citations_in_ctx(
    ctx: BrokerToolContext, view: ProjectView, op: OntologyDelta
) -> tuple[OntologyDelta, int, VerifierDiagnostic | None]:
    """Resolve citations against loaded/attached project docs with allow_newline_snap=True."""
    if not (cits := _inline_citations(op)):
        return op, 0, None
    doc_idx: dict[str, tuple[DocumentMap, SourceSummary]] = {}
    for src in view.sources:
        if src.kind in DOC_SOURCE_KINDS:
            try:
                src_dm, _ = load_doc_map_for_source(
                    ctx.project_service, view, src, wave_id=ctx.wave_id
                )
                doc_idx[src.source_id] = doc_idx[src_dm.doc_id] = (src_dm, src)
            except OpenDVError as exc:
                if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                    raise
    verified, resolved = 0, {}
    for cit in cits:
        ir = ctx.parsed_irs.get(cit.doc_id)
        pages = ctx.parsed_pages.get(cit.doc_id)
        entry = doc_idx.get(cit.doc_id)
        if ir is None and pages is None and entry is None:
            continue
        dm: DocumentMap | None = entry[0] if entry is not None else None
        sr: SourceSummary | None = entry[1] if entry is not None else None
        ir = ir or (load_doc_ir_for_ctx(ctx, sr.source_id, dm, sr) if sr is not None else None)
        dm_ap = list(dm.approved_scan_pages) if dm else None
        approved = list(sr.approved_scan_pages or dm_ap or ()) if sr else dm_ap
        try:
            req = CitationResolveReq(
                doc_id=cit.doc_id,
                page_number=cit.page_number,
                verbatim_quote=cit.verbatim_quote,
                occurrence=cit.occurrence,
                content_sha256=cit.content_sha256,
                allow_newline_snap=True,
            )
            sp = verify_and_resolve_citation(
                req,
                parsed_ir=ir,
                parsed_pages=pages,
                document_map=dm,
                approved_scan_pages=approved,
                allow_absent_binary=bool(sr and sr.status == "METADATA_ONLY_BINARY_ABSENT"),
            )
        except OpenDVError as exc:
            if exc.error_code in (
                ErrorCode.REDACTED_PLACEHOLDER_LEAK, ErrorCode.UNREDACTED_SCAN_BLOCKED
            ):
                raise
            ptr = (
                getattr(op, "concept_uri", None)
                or getattr(op, "relationship_uri", None)
                or getattr(op, "enum_uri", None)
                or op.op_type
            )
            return op, verified, VerifierDiagnostic(
                gate="V4", rule_id="V4-CITATION-UNRESOLVED", severity="ERROR",
                entity_name=str(ptr), concept_uri=getattr(op, "concept_uri", None),
                message=str(exc),
            )
        verified += 1
        resolved[cit.model_dump_json()] = snap_citation_ref(
            cit, sp, parsed_ir=ir, parsed_pages=pages
        )
    return (
        map_op_citations(op, lambda c: resolved.get(c.model_dump_json(), c)) if resolved else op
    ), verified, None


__all__ = [
    "coord_ground_documents",
    "resolve_op_citations_in_ctx",
    "validate_agent_rel_update",
]
