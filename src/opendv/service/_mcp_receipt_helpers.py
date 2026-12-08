"""Receipt minting, delta partitioning, and payload size-cascade helpers for Step-4 MCP."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from opendv.grounding.spi import KnowledgeSource
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import (
    ColumnGroundingResult,
    GroundingResponse,
    TableAnchorCandidate,
    TableGroundingResult,
)
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.project_spi import ArtifactWriteOp
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import commit_project_artifacts, grounding_receipt_write_op
from opendv.service.workflows._ontology_knowledge_ctx import resolve_mapping_pack_meta

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext

_ELIGIBLE_PREDICATES = frozenset({"skos:exactMatch", "skos:closeMatch"})


def _json_bytes(payload: Any) -> int:
    return len(json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8"))


def mint_receipts_for_response(
    project_service: ProjectService,
    project_id: str,
    run_id: str,
    response: GroundingResponse,
    *,
    source: KnowledgeSource | None = None,
    table_id_map: Mapping[str, str],
    table_fp_map: Mapping[str, str],
    knowledge_source_kind: Literal["fibo", "pinned_glossary"] | None = None,
    allow_receipts: bool = True,
    wave_id: str | None = None,
    expected_lease_epoch: int | None = None,
) -> tuple[GroundingResponse, dict[str, GroundingReceipt]]:
    """Mint server_verified receipts for reference_standard mappings (0 if draft_glossary)."""
    receipts_by_id: dict[str, GroundingReceipt] = {}
    write_ops: list[ArtifactWriteOp] = []
    updated_tables: list[TableGroundingResult] = []
    eff_wave_id = wave_id or project_service.get_project_view(project_id).open_wave_id

    for tbl_res in response.tables:
        tid = (
            table_id_map.get(tbl_res.table_id or tbl_res.table_name)
            or tbl_res.table_id
            or table_id_map.get(tbl_res.table_name)
            or tbl_res.table_name
        )
        fp = table_fp_map.get(tid, "")
        updated_anchors: list[TableAnchorCandidate] = []
        for anc in tbl_res.inferred_table_anchors:
            if (
                allow_receipts
                and fp
                and tid
                and anc.origin_kind == "reference_standard"
                and anc.suggested_predicate in _ELIGIBLE_PREDICATES
            ):
                pack_id, pack_sha = resolve_mapping_pack_meta(
                    anc.entry_id,
                    None,
                    source,
                    fallback_id=response.knowledge_source_id,
                    fallback_sha256=response.knowledge_source_sha256,
                )
                eff_kind: Literal["fibo", "pinned_glossary"] = (
                    (knowledge_source_kind or "fibo") if pack_id == "glossary" else "fibo"
                )
                rcpt = GroundingReceipt(
                    target_kind="table_anchor",
                    table_id=tid,
                    source_column=None,
                    schema_fingerprint=fp,
                    standard_uri=anc.entry_id,
                    reference_pack_id=pack_id,
                    reference_pack_sha256=pack_sha,
                    confidence=anc.to_quantized_confidence(),
                    mapping_type=anc.suggested_predicate,
                    table_anchor_uri=anc.entry_id,
                    provenance="server_verified",
                    knowledge_source_kind=eff_kind,
                )
                write_ops.append(
                    grounding_receipt_write_op(
                        rcpt,
                        run_id=run_id,
                        wave_id=eff_wave_id,
                        reason="grounding_receipt:table_anchor",
                    )
                )
                receipts_by_id[rcpt.receipt_id] = rcpt
                updated_anchors.append(
                    anc.model_copy(update={"grounding_receipt_id": rcpt.receipt_id})
                )
            else:
                updated_anchors.append(anc)

        top_anchor_uri = updated_anchors[0].entry_id if updated_anchors else None
        updated_cols: list[ColumnGroundingResult] = []
        for col_res in tbl_res.columns:
            top = col_res.choices[0] if col_res.choices else None
            if (
                allow_receipts
                and fp
                and tid
                and top is not None
                and col_res.status == "MATCHED"
                and top.origin_kind == "reference_standard"
                and top.suggested_predicate in _ELIGIBLE_PREDICATES
            ):
                pack_id, pack_sha = resolve_mapping_pack_meta(
                    top.entry_id,
                    None,
                    source,
                    fallback_id=response.knowledge_source_id,
                    fallback_sha256=response.knowledge_source_sha256,
                )
                eff_kind_col: Literal["fibo", "pinned_glossary"] = (
                    (knowledge_source_kind or "fibo") if pack_id == "glossary" else "fibo"
                )
                rcpt = GroundingReceipt(
                    target_kind="column",
                    table_id=tid,
                    source_column=col_res.column_name,
                    schema_fingerprint=fp,
                    standard_uri=top.entry_id,
                    reference_pack_id=pack_id,
                    reference_pack_sha256=pack_sha,
                    confidence=top.to_quantized_confidence(),
                    mapping_type=top.suggested_predicate,
                    table_anchor_uri=top_anchor_uri,
                    provenance="server_verified",
                    knowledge_source_kind=eff_kind_col,
                )
                write_ops.append(
                    grounding_receipt_write_op(
                        rcpt,
                        run_id=run_id,
                        wave_id=eff_wave_id,
                        reason="grounding_receipt:column",
                    )
                )
                receipts_by_id[rcpt.receipt_id] = rcpt
                updated_cols.append(
                    col_res.model_copy(update={"grounding_receipt_id": rcpt.receipt_id})
                )
            else:
                updated_cols.append(col_res)

        updated_tables.append(
            tbl_res.model_copy(
                update={
                    "table_id": tbl_res.table_id or tid,
                    "inferred_table_anchors": updated_anchors,
                    "columns": updated_cols,
                }
            )
        )

    if write_ops:
        commit_project_artifacts(
            project_service,
            project_id,
            writes=write_ops,
            run_id=run_id,
            expected_lease_epoch=expected_lease_epoch,
        )

    return response.model_copy(update={"tables": updated_tables}), receipts_by_id


def _mint_receipts_for_response(
    ctx: BrokerToolContext,
    response: GroundingResponse,
    *,
    source: KnowledgeSource | None = None,
    table_id_map: Mapping[str, str],
    table_fp_map: Mapping[str, str],
    knowledge_source_kind: Literal["fibo", "pinned_glossary"] | None = None,
    allow_receipts: bool = True,
    wave_id: str | None = None,
) -> tuple[GroundingResponse, dict[str, GroundingReceipt]]:
    return mint_receipts_for_response(
        ctx.project_service,
        ctx.project_id,
        ctx.run_id,
        response,
        source=source,
        table_id_map=table_id_map,
        table_fp_map=table_fp_map,
        knowledge_source_kind=knowledge_source_kind,
        allow_receipts=allow_receipts,
        wave_id=wave_id or ctx.wave_id,
        expected_lease_epoch=ctx.expected_lease_epoch,
    )


def _add_owner(mapping: dict[str, list[str]], key: str, tid: str) -> None:
    tids = mapping.setdefault(key, [])
    if tid not in tids:
        tids.append(tid)


def _partition_deltas_by_table(
    deltas: list[OntologyDelta],
    table_keys: list[str],
    *,
    ref_table_to_id: Mapping[str, str] | None = None,
    existing_concept_tids: Mapping[str, Sequence[str]] | None = None,
    include_unmapped_fallback: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    by_table: dict[str, list[dict[str, Any]]] = {k: [] for k in table_keys}
    if not table_keys:
        return by_table
    concept_to_tids: dict[str, list[str]] = {}
    if existing_concept_tids:
        for concept_uri, tids in existing_concept_tids.items():
            for tid in tids:
                if tid:
                    _add_owner(concept_to_tids, concept_uri, tid)
    enum_to_tids: dict[str, list[str]] = {}
    for op in deltas:
        if op.op_type == "AddConcept" and op.table_bindings:
            for binding in op.table_bindings:
                _add_owner(concept_to_tids, op.concept_uri, binding.table_id)
        elif op.op_type == "AddTableBinding":
            _add_owner(concept_to_tids, op.concept_uri, op.binding.table_id)
    for op in deltas:
        if op.op_type == "AddRelationship" and op.relationship.source_table_id:
            src_tid = op.relationship.source_table_id
            if op.relationship.source_concept_uri not in concept_to_tids:
                _add_owner(concept_to_tids, op.relationship.source_concept_uri, src_tid)
    for op in deltas:
        cu = getattr(op, "concept_uri", None)
        if op.op_type == "AddEnumeration" and ref_table_to_id:
            ref_tid = ref_table_to_id.get(op.enumeration.target_reference_table)
            if ref_tid:
                _add_owner(enum_to_tids, op.enumeration.enum_uri, ref_tid)
        elif op.op_type == "AddAttribute" and op.attribute.enum_uri and isinstance(cu, str):
            for tid in concept_to_tids.get(cu, ()):
                _add_owner(enum_to_tids, op.attribute.enum_uri, tid)
        elif op.op_type == "UpdateAttributeMetadata" and op.enum_uri and isinstance(cu, str):
            for tid in concept_to_tids.get(cu, ()):
                _add_owner(enum_to_tids, op.enum_uri, tid)

    fallback_tid = table_keys[0]
    for op in deltas:
        resolved_tids: list[str] = []
        if op.op_type == "AddConcept":
            if op.table_bindings:
                resolved_tids = list(dict.fromkeys(b.table_id for b in op.table_bindings))
            else:
                resolved_tids = list(concept_to_tids.get(op.concept_uri, ()))
        elif op.op_type == "AddTableBinding":
            resolved_tids = [op.binding.table_id]
        elif op.op_type == "AddRelationship":
            if op.relationship.source_table_id:
                resolved_tids = [op.relationship.source_table_id]
            else:
                resolved_tids = list(concept_to_tids.get(op.relationship.source_concept_uri, ()))
        elif op.op_type == "AddEnumeration":
            resolved_tids = list(enum_to_tids.get(op.enumeration.enum_uri, ()))
        elif op.op_type == "AddEnumerationCode":
            resolved_tids = list(enum_to_tids.get(op.enum_uri, ()))
        else:
            cu = getattr(op, "concept_uri", None)
            if isinstance(cu, str):
                resolved_tids = list(concept_to_tids.get(cu, ()))
        if resolved_tids:
            chosen = next((tid for tid in resolved_tids if tid in by_table), None)
            if chosen is not None:
                by_table[chosen].append(op.model_dump(mode="json"))
        elif include_unmapped_fallback:
            by_table[fallback_tid].append(op.model_dump(mode="json"))
    return by_table


def _serialize_choice(ch: Any) -> dict[str, Any]:
    return {
        "entry_id": ch.entry_id,
        "label": ch.label,
        "entry_kind": ch.entry_kind,
        "origin_kind": ch.origin_kind,
        "point": ch.confidence.point,
        "lower": ch.confidence.lower,
        "upper": ch.confidence.upper,
        "predicate": ch.suggested_predicate,
    }


def apply_size_cascade_items(
    payload: dict[str, Any],
    *,
    items_key: str,
    subitems_keys: Sequence[str],
    id_getter: Callable[[dict[str, Any]], str],
    truncated_ids_key: str,
    next_offset_key: str,
    offset: int,
    limit: int,
) -> None:
    """Enforce <= limit JSON bytes via deterministic 5-stage pagination cascade."""
    if _json_bytes(payload) <= limit:
        return
    for item in payload[items_key]:
        for sub_key in subitems_keys:
            for entry in item[sub_key]:
                entry["runner_ups"] = []
    if _json_bytes(payload) <= limit:
        return
    primary_key = subitems_keys[0]
    for item in payload[items_key]:
        for entry in item[primary_key]:
            summ = str(entry.get("steward_summary") or "")
            if len(summ) > 160:
                entry["steward_summary"] = summ[:157] + "..."
    if _json_bytes(payload) <= limit:
        return
    for item in reversed(payload[items_key]):
        if item["suggested_deltas"]:
            item["suggested_deltas"] = []
            item["suggested_deltas_truncated"] = True
            if _json_bytes(payload) <= limit:
                return
    while len(payload[items_key]) > 1 and _json_bytes(payload) > limit:
        popped = payload[items_key].pop()
        payload[truncated_ids_key].insert(0, id_getter(popped))
    if _json_bytes(payload) <= limit:
        return
    if len(payload[items_key]) == 1:
        item = payload[items_key][0]
        while len(item[primary_key]) > 1 and _json_bytes(payload) > limit:
            item[primary_key].pop()
            item[next_offset_key] = offset + len(item[primary_key])


def _apply_size_cascade(
    payload: dict[str, Any],
    *,
    column_offset: int,
    limit: int,
) -> None:
    apply_size_cascade_items(
        payload,
        items_key="tables",
        subitems_keys=("columns",),
        id_getter=lambda tbl: str(tbl.get("table_id") or tbl["table_name"]),
        truncated_ids_key="truncated_table_ids",
        next_offset_key="next_column_offset",
        offset=column_offset,
        limit=limit,
    )
    if _json_bytes(payload) <= limit:
        return
    cqs = payload.get("clarification_questions")
    if isinstance(cqs, list):
        for q in cqs:
            if isinstance(q, dict) and q.get("sample_rows"):
                q["sample_rows"] = []
        while cqs and _json_bytes(payload) > limit:
            cqs.pop()
            payload["clarification_questions_truncated"] = True


__all__ = [
    "_ELIGIBLE_PREDICATES",
    "_apply_size_cascade",
    "_json_bytes",
    "_mint_receipts_for_response",
    "_partition_deltas_by_table",
    "_serialize_choice",
    "apply_size_cascade_items",
    "mint_receipts_for_response",
]
