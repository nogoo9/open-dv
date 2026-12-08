"""Step-4 synchronous MCP ground_columns tool (<= 64 KB, cached & paginated)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import GroundingPolicy
from opendv.service._mcp_grounding_helpers import (
    _hydrate_project_state,
    _parse_steward_notes,
    load_project_grounding_inputs,
    resolve_active_base_source,
    resolve_latest_pinned_glossary,
)
from opendv.service._mcp_receipt_helpers import (
    _ELIGIBLE_PREDICATES,
    _apply_size_cascade,
    _mint_receipts_for_response,
    _partition_deltas_by_table,
    _serialize_choice,
    apply_size_cascade_items,
)
from opendv.service._mcp_tool_helpers import CachedGroundingSnapshot, compute_overlay_sha256
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service.workflows._discovery_run_ctx import compute_profiles_fp
from opendv.service.workflows._grounding_projection import project_grounding_to_deltas
from opendv.service.workflows._grounding_reranker import slugify_identifier
from opendv.service.workflows._ontology_knowledge_ctx import build_project_knowledge_source
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE

_MAX_MCP_GROUND_BYTES = 65536


def coord_ground_columns(
    ctx: BrokerToolContext,
    *,
    table_ids: list[str] | None = None,
    cursor: str | None = None,
    column_offset: int = 0,
    steward_notes: dict[str, str] | None = None,
    max_choices: int = 3,
) -> dict[str, Any]:
    """Synchronously ground columns (cached + cursor-paginated) and enforce <= 64 KB."""
    ctx.budget_tracker.check_and_consume(
        {
            "table_ids": table_ids,
            "cursor": cursor,
            "column_offset": column_offset,
            "steward_notes": steward_notes,
            "max_choices": max_choices,
        },
        tool_name="ground_columns",
    )
    ctx.coord().emit(
        "TOOL_CALL",
        {
            "tool_name": "ground_columns",
            "args_redacted": f"tables={table_ids},cursor={cursor},offset={column_offset}",
        },
    )
    if column_offset < 0 or max_choices < 1:
        raise OpenDVError(
            "column_offset must be >= 0 and max_choices must be >= 1.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )
    if table_ids is not None and cursor is not None:
        raise OpenDVError(
            "Specify at most one of table_ids or cursor.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=ctx.run_id,
        )

    (
        view,
        source_profiles,
        table_profiles,
        table_fp_map,
        table_id_map,
        catalog_metadata,
        containment_overlaps,
        _diagnostics,
        cluster_shards,
    ) = load_project_grounding_inputs(
        ctx.project_service,
        ctx.project_id,
        runtime_store=ctx.runtime_store,
        secret_store=getattr(ctx, "secret_store", None),
        wave_id=ctx.wave_id,
    )

    if table_ids is not None:
        missing_ids = [tid for tid in table_ids if tid not in table_id_map]
        if missing_ids:
            raise OpenDVError(
                f"Table(s) not found in project '{ctx.project_id}': {missing_ids}",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                run_id=ctx.run_id,
            )
        selected_tids = {table_id_map[tid] for tid in table_ids}
        next_cursor: str | None = None
    elif cluster_shards:
        shard_ids = [cid for cid, _ in cluster_shards]
        if cursor is None:
            shard_idx = 0
        elif cursor in shard_ids:
            shard_idx = shard_ids.index(cursor)
        else:
            raise OpenDVError(
                f"Invalid pagination cursor '{cursor}' for project '{ctx.project_id}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=ctx.run_id,
            )
        selected_tids = set(cluster_shards[shard_idx][1])
        next_cursor = shard_ids[shard_idx + 1] if shard_idx + 1 < len(shard_ids) else None
    else:
        selected_tids = set()
        next_cursor = None

    if column_offset > 0:
        if len(selected_tids) != 1:
            raise OpenDVError(
                "column_offset > 0 requires single-table scope.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=ctx.run_id,
            )
        only_tid = next(iter(selected_tids))
        target_tbl = next(t for t in table_profiles if t.table_id == only_tid)
        if column_offset >= len(target_tbl.columns):
            raise OpenDVError(
                f"column_offset ({column_offset}) exceeds column count for "
                f"'{target_tbl.table_name}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                run_id=ctx.run_id,
            )

    t_notes, c_notes, g_notes = _parse_steward_notes(steward_notes)
    has_adhoc_notes = bool(t_notes or c_notes or g_notes)
    existing_ont, mem_specs, locks = _hydrate_project_state(
        ctx.project_service, ctx.project_id, view.domain_namespace
    )
    raw_sa = ctx.steward_answers
    norm_answers: dict[str, str] | None = None
    answered_qids: frozenset[str] = frozenset(ctx.answered_question_ids)
    if isinstance(raw_sa, Mapping):
        norm_answers = {str(k): str(v) for k, v in raw_sa.items()}
        answered_qids |= frozenset(norm_answers)
    elif isinstance(raw_sa, Sequence) and not isinstance(raw_sa, (str, bytes)):
        paired: dict[str, str] = {}
        for idx, entry in enumerate(raw_sa):
            s = str(entry)
            if idx < len(ctx.answered_question_ids):
                paired[ctx.answered_question_ids[idx]] = s
            elif "=" in s:
                qk, qv = s.split("=", 1)
                paired[qk] = qv
        norm_answers = paired or None
        answered_qids |= frozenset(paired)
    eff_sa = norm_answers if norm_answers is not None else raw_sa

    base_src = resolve_active_base_source(
        ctx.project_service,
        ctx.project_id,
        settings_snapshot=view.settings_snapshot,
        fibo_source=ctx.fibo_source,
        bm25_matcher=ctx.bm25_matcher,
    )
    overlay_sha = compute_overlay_sha256(
        existing_ont, mem_specs, eff_sa, ctx.discovery_mode
    )
    cache_key = (compute_profiles_fp(source_profiles), base_src.metadata.sha256, overlay_sha)
    cached_snap = None if has_adhoc_notes else ctx.grounding_snapshot_cache.get(cache_key)

    if cached_snap is not None:
        updated_resp = cached_snap.response
        proj_res = cached_snap.projection
    else:
        req_tids: set[str] | None = selected_tids if table_ids is not None else None
        request = source_profiles_to_grounding_request(
            source_profiles,
            project_state=None,
            table_ids=req_tids,
            table_steward_notes=t_notes,
            column_steward_notes=c_notes,
            global_steward_notes=g_notes,
            catalog_metadata=catalog_metadata,
            containment_overlaps=containment_overlaps,
            policy=GroundingPolicy(mode="agentic", max_choices=max_choices),
        )
        overlay = build_project_knowledge_source(
            ctx.project_service,
            ctx.project_id,
            run_id=ctx.run_id,
            base_source=base_src,
            discovery_mode=ctx.discovery_mode,
            steward_answers=eff_sa,
        )
        engine = ColumnGroundingEngine(overlay)
        draft = engine.ground_symbolic(request)
        raw_resp = engine.finalize(request, draft, rerank_results=None)
        src_kind: Literal["fibo", "pinned_glossary"] = (
            "pinned_glossary"
            if resolve_latest_pinned_glossary(ctx.project_service, ctx.project_id) is not None
            else "fibo"
        )
        allow_rcpts = base_src.metadata.origin_kind == "reference_standard"
        updated_resp, receipts_by_id = _mint_receipts_for_response(
            ctx,
            raw_resp,
            source=overlay,
            table_id_map=table_id_map,
            table_fp_map=table_fp_map,
            knowledge_source_kind=src_kind,
            allow_receipts=allow_rcpts,
            wave_id=ctx.wave_id or view.open_wave_id,
        )
        proj_res = project_grounding_to_deltas(
            updated_resp,
            table_profiles=table_profiles,
            existing_ontology=existing_ont,
            table_id_map=table_id_map,
            receipts_by_id=receipts_by_id,
            evolution_locks=locks,
            source=overlay,
            containment_overlaps=containment_overlaps,
            answered_question_ids=answered_qids,
            steward_answers=norm_answers,
        )
        if not has_adhoc_notes and table_ids is None:
            ctx.grounding_snapshot_cache[cache_key] = CachedGroundingSnapshot(
                response=updated_resp,
                receipts_by_id=receipts_by_id,
                projection=proj_res,
            )

    filtered_tables = [
        tbl_res
        for tbl_res in updated_resp.tables
        if not selected_tids
        or (tbl_res.table_id or table_id_map.get(tbl_res.table_name) or tbl_res.table_name)
        in selected_tids
    ]
    resp_keys = [t.table_id or t.table_name for t in filtered_tables]
    is_subset = bool(selected_tids) and len(filtered_tables) < len(updated_resp.tables)
    ref_to_tid = {
        f"ref_{slugify_identifier(SOURCE_PREFIX_RE.sub('', t.table_name))}": (
            table_id_map.get(t.table_id or t.table_name) or t.table_id
        )
        for t in table_profiles
    }
    existing_concept_tids = {
        c.concept_uri: [
            table_id_map.get(tb.table_id, tb.table_id)
            for tb in c.table_bindings
            if tb.table_id
        ]
        for c in existing_ont.concepts
        if c.table_bindings
    }
    deltas_by_table = _partition_deltas_by_table(
        proj_res.suggested_deltas,
        resp_keys,
        ref_table_to_id=ref_to_tid,
        existing_concept_tids=existing_concept_tids,
        include_unmapped_fallback=not is_subset,
    )

    out_tables: list[dict[str, Any]] = []
    for tbl_res in filtered_tables:
        tkey = tbl_res.table_id or tbl_res.table_name
        col_entries: list[dict[str, Any]] = []
        for col_res in tbl_res.columns:
            top = _serialize_choice(col_res.choices[0]) if col_res.choices else None
            runners = [_serialize_choice(ch) for ch in col_res.choices[1:]]
            col_entries.append(
                {
                    "column_name": col_res.column_name,
                    "status": col_res.status,
                    "review_reason": col_res.review_reason,
                    "no_match_category": col_res.no_match_category,
                    "grounding_receipt_id": col_res.grounding_receipt_id,
                    "execution_mode_used": col_res.execution_mode_used,
                    "top_choice": top,
                    "runner_ups": runners,
                    "runner_ups_count": len(runners),
                    "steward_summary": col_res.steward_summary,
                }
            )
        sliced_cols = col_entries[column_offset:] if column_offset > 0 else col_entries
        out_tables.append(
            {
                "table_name": tbl_res.table_name,
                "table_id": tbl_res.table_id,
                "anchors": [
                    {
                        "entry_id": anc.entry_id,
                        "label": anc.label,
                        "archetype": anc.archetype,
                        "origin_kind": anc.origin_kind,
                        "confidence": anc.confidence,
                        "suggested_predicate": anc.suggested_predicate,
                        "grounding_receipt_id": anc.grounding_receipt_id,
                        "supporting_columns": list(anc.supporting_columns),
                    }
                    for anc in tbl_res.inferred_table_anchors
                ],
                "paired_columns": [p.model_dump(mode="json") for p in tbl_res.paired_columns],
                "columns": sliced_cols,
                "suggested_deltas": deltas_by_table.get(tkey, []),
                "suggested_deltas_truncated": False,
                "next_column_offset": None,
            }
        )

    payload: dict[str, Any] = {
        "knowledge_source_version": updated_resp.knowledge_source_version,
        "knowledge_source_sha256": updated_resp.knowledge_source_sha256,
        "tables": out_tables,
        "truncated_table_ids": [],
        "next_cursor": next_cursor,
        "clarification_questions": [
            q.model_dump(mode="json") for q in proj_res.clarification_questions
        ],
        "clarification_questions_truncated": False,
        "held_table_ids": list(proj_res.held_table_ids),
        "tentative_count": len(proj_res.tentative_deltas),
    }
    limit = min(_MAX_MCP_GROUND_BYTES, ctx.budget_tracker.budget.max_tool_payload_bytes)
    _apply_size_cascade(payload, column_offset=column_offset, limit=limit)
    ctx.budget_tracker.check_payload_size(payload, label="ground_columns result")
    ctx.coord().emit(
        "TOOL_RESULT",
        {
            "tool_name": "ground_columns",
            "ok": True,
            "summary": f"{len(payload['tables'])} tables",
        },
    )
    return payload


__all__ = [
    "_ELIGIBLE_PREDICATES",
    "_MAX_MCP_GROUND_BYTES",
    "_apply_size_cascade",
    "_mint_receipts_for_response",
    "_serialize_choice",
    "apply_size_cascade_items",
    "coord_ground_columns",
]
