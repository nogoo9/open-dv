"""Step-4 synchronous MCP ground_documents tool (<= 64 KB, server-minted receipts)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import (
    CandidateMapping,
    DocumentGroundingResult,
    DocumentMentionGroundingResult,
    DocumentTableGroundingResult,
)
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, ExternalMapping, GraphAOntology
from opendv.models.ontology_deltas import (
    AddConcept,
    AddExternalMapping,
    AddSourceCitation,
    AddSynonym,
    OntologyDelta,
)
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp
from opendv.models.sources import DocumentMap, SourceSummary
from opendv.service._mcp_grounding_tool import (
    _ELIGIBLE_PREDICATES,
    _MAX_MCP_GROUND_BYTES,
    _serialize_choice,
    apply_size_cascade_items,
)
from opendv.service._mcp_ports import commit_project_artifacts, resolve_doc_source_path_or_bytes
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_wave_ops import load_doc_map_for_source
from opendv.service.workflows._grounding_reranker import pascal_identifier
from opendv.service.workflows._ontology_knowledge_ctx import (
    build_in_run_ontology,
    build_project_knowledge_source,
    resolve_mapping_pack_meta,
)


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
    payload = rcpt.model_dump(mode="json")
    write_ops.append(
        ArtifactWriteOp(
            revision_id=rcpt.receipt_id,
            kind=ArtifactKind.GROUNDING_RECEIPT,
            key=rcpt.receipt_id,
            wave_id=wave_id,
            run_id=ctx.run_id,
            content_sha256=sha256_jcs(payload),
            payload=payload,
            metadata=RevisionMetadata(actor="system", reason="ground_documents"),
            deactivate_prior_active=False,
        )
    )
    return rcpt


def _project_doc_deltas(
    doc_res: DocumentGroundingResult,
    *,
    domain_namespace: str,
    active_ont: GraphAOntology | None,
    receipts_by_id: dict[str, GroundingReceipt],
) -> list[OntologyDelta]:
    existing_by_uri: dict[str, CanonicalBusinessConcept] = (
        {c.concept_uri: c for c in active_ont.concepts} if active_ont is not None else {}
    )
    deltas: list[OntologyDelta] = []
    added_concepts: dict[str, AddConcept] = {}
    queued_citations: dict[str, set[str]] = {}
    queued_synonyms: dict[str, set[str]] = {}
    queued_mappings: dict[str, set[str]] = {}

    def _emit_existing(
        uri: str,
        cit: DocumentCitationRef,
        top: CandidateMapping | None,
        rcpt_id: str | None,
        synonym: str | None,
    ) -> None:
        cur = existing_by_uri[uri]
        seen_cits = queued_citations.setdefault(
            uri, {c.model_dump_json() for c in cur.source_citations}
        )
        cit_key = cit.model_dump_json()
        if cit_key not in seen_cits:
            seen_cits.add(cit_key)
            deltas.append(AddSourceCitation(concept_uri=uri, citation=cit))
        if synonym:
            seen_syns = queued_synonyms.setdefault(
                uri,
                {cur.concept_name.casefold(), *(s.casefold() for s in cur.synonyms)},
            )
            if synonym.casefold() not in seen_syns:
                seen_syns.add(synonym.casefold())
                deltas.append(AddSynonym(concept_uri=uri, synonym=synonym))
        rcpt = receipts_by_id.get(rcpt_id) if rcpt_id else None
        if (
            top is not None
            and rcpt is not None
            and rcpt.mapping_type in ("skos:exactMatch", "skos:closeMatch")
        ):
            pred: Literal["skos:exactMatch", "skos:closeMatch"] = (
                "skos:exactMatch" if rcpt.mapping_type == "skos:exactMatch" else "skos:closeMatch"
            )
            seen_maps = queued_mappings.setdefault(
                uri, {m.standard_uri for m in cur.external_mappings}
            )
            if top.entry_id not in seen_maps:
                seen_maps.add(top.entry_id)
                deltas.append(
                    AddExternalMapping(
                        concept_uri=uri,
                        mapping=ExternalMapping(
                            standard_uri=top.entry_id,
                            reference_pack_id=rcpt.reference_pack_id,
                            reference_pack_sha256=rcpt.reference_pack_sha256,
                            mapping_type=pred,
                            confidence=rcpt.confidence,
                            grounding_receipt_id=rcpt.receipt_id,
                        ),
                    )
                )

    def _emit_new(
        raw_name: str,
        cit: DocumentCitationRef,
        top: CandidateMapping | None,
        rcpt_id: str | None,
        desc: str,
    ) -> None:
        slug = pascal_identifier(raw_name) or "DocumentConcept"
        uri = f"urn:opendv:{domain_namespace}:{slug}"
        if uri in existing_by_uri:
            _emit_existing(uri, cit, top, rcpt_id, raw_name)
            return
        rcpt = receipts_by_id.get(rcpt_id) if rcpt_id else None
        ext_map: ExternalMapping | None = None
        if (
            top is not None
            and rcpt is not None
            and rcpt.mapping_type in ("skos:exactMatch", "skos:closeMatch")
        ):
            pred_new: Literal["skos:exactMatch", "skos:closeMatch"] = (
                "skos:exactMatch" if rcpt.mapping_type == "skos:exactMatch" else "skos:closeMatch"
            )
            ext_map = ExternalMapping(
                standard_uri=top.entry_id,
                reference_pack_id=rcpt.reference_pack_id,
                reference_pack_sha256=rcpt.reference_pack_sha256,
                mapping_type=pred_new,
                confidence=rcpt.confidence,
                grounding_receipt_id=rcpt.receipt_id,
            )
        if uri in added_concepts:
            cur_add = added_concepts[uri]
            cits = list(cur_add.source_citations)
            if all(c.model_dump_json() != cit.model_dump_json() for c in cits):
                cits.append(cit)
            maps = list(cur_add.external_mappings)
            if ext_map is not None and all(m.standard_uri != ext_map.standard_uri for m in maps):
                maps.append(ext_map)
            added_concepts[uri] = cur_add.model_copy(
                update={"source_citations": cits, "external_mappings": maps}
            )
        else:
            added_concepts[uri] = AddConcept(
                concept_uri=uri,
                concept_name=raw_name,
                description=desc,
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[],
                source_citations=[cit],
                external_mappings=[ext_map] if ext_map is not None else [],
            )

    for m in doc_res.mentions:
        top = m.choices[0] if m.choices else None
        if m.existing_concept_uri is not None and m.existing_concept_uri in existing_by_uri:
            _emit_existing(
                m.existing_concept_uri, m.citation, top, m.grounding_receipt_id, m.surface_form
            )
        elif m.existing_concept_uri is None and m.is_scen04_candidate:
            _emit_new(
                m.surface_form,
                m.citation,
                top,
                m.grounding_receipt_id,
                f"Document concept extracted from {doc_res.filename}.",
            )

    for tbl in doc_res.embedded_tables:
        top = tbl.concept_choices[0] if tbl.concept_choices else None
        if tbl.existing_concept_uri is not None and tbl.existing_concept_uri in existing_by_uri:
            _emit_existing(
                tbl.existing_concept_uri, tbl.citation, top, tbl.grounding_receipt_id, None
            )
        elif tbl.existing_concept_uri is None and tbl.is_scen04_candidate:
            cand_name = tbl.suggested_concept_name or tbl.table_caption or "DocumentTable"
            _emit_new(
                cand_name,
                tbl.citation,
                top,
                tbl.grounding_receipt_id,
                f"Document table concept extracted from {doc_res.filename}.",
            )

    return [*added_concepts.values(), *deltas]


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
) -> dict[str, Any]:
    """Synchronously ground unstructured project documents, mint receipts, and enforce <= 64 KB."""
    ctx.budget_tracker.check_and_consume(
        {
            "doc_ids": doc_ids,
            "mention_offset": mention_offset,
            "steward_notes": steward_notes,
            "max_choices": max_choices,
        },
        tool_name="ground_documents",
    )
    ctx.coord().emit(
        "TOOL_CALL",
        {
            "tool_name": "ground_documents",
            "args_redacted": f"docs={doc_ids},offset={mention_offset}",
        },
    )
    if mention_offset < 0 or max_choices < 1:
        raise OpenDVError(
            "mention_offset must be >= 0 and max_choices must be >= 1.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )

    view = ctx.project_service.get_project_view(ctx.project_id)
    wave_id = ctx.wave_id or view.open_wave_id
    doc_records: list[tuple[str, DocumentMap, SourceSummary]] = []
    index_by_key: dict[str, int] = {}
    for src in view.sources:
        if src.kind not in DOC_SOURCE_KINDS:
            continue
        try:
            dmap, _rev_id = load_doc_map_for_source(
                ctx.project_service, view, src, wave_id=ctx.wave_id
            )
        except OpenDVError as exc:
            if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
                continue
            raise
        idx = len(doc_records)
        doc_records.append((src.source_id, dmap, src))
        index_by_key[src.source_id] = idx
        index_by_key[dmap.doc_id] = idx

    if doc_ids is not None:
        missing = [did for did in doc_ids if did not in index_by_key]
        if missing:
            raise OpenDVError(
                f"Document(s) not found in project '{ctx.project_id}': {missing}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                run_id=ctx.run_id,
            )
        selected_idxs = list(dict.fromkeys(index_by_key[did] for did in doc_ids))
        target_docs = [doc_records[i] for i in selected_idxs]
    else:
        target_docs = doc_records

    if mention_offset > 0 and len(target_docs) != 1:
        raise OpenDVError(
            "mention_offset > 0 requires single-document scope.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )

    doc_inputs: list[DocumentGroundingInput] = []
    for sid, dmap, src_row in target_docs:
        approved = [int(p) for p in (src_row.approved_scan_pages or dmap.approved_scan_pages)]
        absent = DocumentGroundingInput(
            doc_id=dmap.doc_id,
            filename=dmap.filename,
            parsed_ir=None,
            approved_scan_pages=approved,
            metadata_only_binary_absent=True,
        )
        if src_row.status == "METADATA_ONLY_BINARY_ABSENT":
            doc_inputs.append(absent)
            continue
        cached_ir = ctx.parsed_irs.get(dmap.doc_id) or ctx.parsed_irs.get(sid)
        if cached_ir is None:
            src_path, raw_bytes = resolve_doc_source_path_or_bytes(
                ctx.project_service,
                ctx.project_id,
                src_row,
                source_path_resolver=ctx.source_path_resolver,
                wave_id=ctx.wave_id,
            )
            if (src_path is None or not src_path.is_file()) and raw_bytes is None:
                doc_inputs.append(absent)
                continue
            blob_ctx = (
                SourceBlob.from_path(src_path)
                if src_path is not None
                else SourceBlob.from_bytes(raw_bytes or b"", filename_hint=dmap.filename)
            )
            with blob_ctx as blob:
                psvc = ctx.parsing_service or ParsingService(allowed_roots=[blob.path.parent])
                cached_ir = psvc.parse_document(
                    blob,
                    options=None,
                    sink_class="LOCAL_HUMAN_IO",
                    redaction="off",
                )
            ctx.parsed_irs[dmap.doc_id] = cached_ir
            ctx.parsed_irs[sid] = cached_ir
        doc_inputs.append(
            DocumentGroundingInput(
                doc_id=dmap.doc_id,
                filename=dmap.filename,
                parsed_ir=cached_ir,
                approved_scan_pages=approved,
                metadata_only_binary_absent=False,
            )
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


__all__ = ["coord_ground_documents"]
