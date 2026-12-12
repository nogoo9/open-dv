"""Layer-4 agentic grounding orchestrator with fast-path bypass and 1-retry rescue."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, Literal

from opendv.agents.ports import AgentHarnessPort, RunEventSink
from opendv.agents.sdk_runner import SdkHarnessRunner, load_optional_sdk_module
from opendv.grounding.kernel.calibration import CandidateChannelInputs, select_and_calibrate
from opendv.grounding.spi import KnowledgeSource
from opendv.grounding.structured import steward_context as sc
from opendv.grounding.structured.engine import ColumnGroundingEngine, ColumnSymbolicDraft
from opendv.models import grounding as gm
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_packets import MultiTableRerankBatch
from opendv.models.grounding_spi import (
    CalibrationParams,
    RecallHit,
    RerankColumnPacket,
    TableReasoningContext,
    TableRerankAssignment,
    TableRerankResult,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.pii_tokenizer import strip_pii_spans
from opendv.models.policy import STEP4_DEFAULT_BUDGET, HarnessBudget
from opendv.service.workflows._discovery_progress import (
    Step4RunMetrics,
    emit_discovery_progress,
)
from opendv.service.workflows._grounding_orchestrator_helpers import (
    ProjectionState,
    emit_junction_relationships,
)
from opendv.service.workflows._grounding_reranker import (
    MAX_RERANK_BATCH_SIZE,
    AgentHarnessReranker,
    AsyncRerankFn,
    RerankFn,
    _BudgetExhaustedError,
    _is_timeout_error,
    build_packet_lookup_indexes,
    resolve_assignment_packet_index,
    validate_table_rerank_result,
)

_MAX_CONCURRENT_RERANKS = 4


def _is_budget_exhaustion_error(exc: OpenDVError) -> bool:
    if isinstance(exc, _BudgetExhaustedError):
        return True
    if exc.error_code != ErrorCode.AGENT_EXECUTION_FAILED:
        return False
    if _is_timeout_error(exc):
        return True
    msg = str(exc).lower()
    return "budget exhausted" in msg or "max_tokens" in msg


def _prepare_rescue_packet(
    col_draft: ColumnSymbolicDraft,
    tbl: gm.TableEvidence,
    new_hits: Sequence[RecallHit],
    *,
    source: KnowledgeSource,
    engine: ColumnGroundingEngine,
    query_text: str,
    anchors: list[gm.TableAnchorCandidate],
    paired_columns: list[gm.ColumnPair],
    steward_notes: list[str],
    request: gm.GroundingRequest,
    calibration: CalibrationParams,
) -> RerankColumnPacket:
    td_top = anchors[0].entry_id if anchors else None
    tctx = TableReasoningContext(
        table_name=tbl.table_name, table_id=tbl.table_id, anchor_hypotheses=anchors,
        sibling_summaries=[f"{c.column_name}:{c.data_type}" for c in tbl.columns[:50]],
        paired_columns=paired_columns, steward_notes=steward_notes,
    )
    hit_list = sorted(new_hits, key=lambda h: (-h.raw_score, h.entry_id))[:15]
    evl = source.evaluate_structured_candidates(
        col_draft.column, col_draft.profile, hit_list, table_context=tctx,
    )
    anc_set = set(source.get_ancestors(td_top, max_depth=8)) if td_top else set()
    new_cands: list[CandidateChannelInputs] = sc.build_candidate_channel_inputs(
        source, col_draft.column, col_draft.profile, hit_list,
        {h.entry_id: float(h.raw_score) for h in hit_list}, {}, {r.entry_id: r for r in evl},
        query_text, engine._aligns, anc_on=bool(anchors) and request.policy.enable_table_context,
        top_uri=td_top, top_ancs=anc_set, top_played=engine._played(td_top),
        has_chk=col_draft.base_ctx.has_checksum_pattern,
        has_nochk=col_draft.base_ctx.has_checksumless_pattern,
        is_bool=col_draft.is_boolean_datatype,
    )
    by_id: dict[str, CandidateChannelInputs] = {c.entry_id: c for c in col_draft.candidates}
    for cand in new_cands:
        by_id.setdefault(cand.entry_id, cand)
    col_draft.candidates = list(by_id.values())
    col_draft.symbolic_outcome = select_and_calibrate(
        col_draft.base_ctx, col_draft.candidates, calibration, request.policy,
    )
    pkt = engine._assign_packet(col_draft)
    col_draft.rerank_packet = pkt
    return pkt


def _packet_signature_id(
    pkt: RerankColumnPacket,
    table_anchors: Sequence[str],
) -> str:
    lt = pkt.inferred_value_profile.inferred_logical_type
    sh = pkt.inferred_value_profile.shape
    sig_payload = {
        "column_name": pkt.column_name,
        "data_type": pkt.data_type,
        "steward_note": pkt.steward_note,
        "untrusted_description": pkt.untrusted_description,
        "pii_tags": sorted(pkt.pii_tags),
        "logical_type": lt if isinstance(lt, str) else lt.model_dump(mode="json"),
        "shape": {
            "distinct_ratio": sh.distinct_ratio,
            "surrogate_kind": sh.surrogate_kind,
            "structural_patterns": list(sh.structural_patterns),
            "observed_enum_values": list(sh.observed_enum_values),
            "pii_suppressed": sh.pii_suppressed,
        },
        "fk_neighbors": list(pkt.fk_neighbors),
        "candidates": [
            (c.index, c.label, c.entry_kind, c.definition, c.semantic_hint, c.prior_score)
            for c in pkt.candidates
        ],
        "table_anchors": sorted(table_anchors),
    }
    return f"sig_{sha256_jcs(sig_payload)[:12]}"


def pack_multi_table_rerank_batches(
    request: gm.GroundingRequest,
    draft: Any,
    *,
    packets_by_table: Mapping[str, Sequence[RerankColumnPacket]] | None = None,
    max_batch_size: int = MAX_RERANK_BATCH_SIZE,
    batch_id_prefix: str = "batch_",
) -> list[MultiTableRerankBatch]:
    """Deduplicate identical column+anchor signatures and pack <= max_batch_size per batch."""
    _ = request
    pkt_map = packets_by_table if packets_by_table is not None else draft.rerank_packets
    rep_by_sig: dict[str, RerankColumnPacket] = {}
    fanout: dict[str, list[tuple[str, str]]] = {}
    anchors_by_tid: dict[str, list[str]] = {}
    ordered_sigs: list[str] = []

    for tkey, pkts in pkt_map.items():
        if not pkts:
            continue
        td = draft.table_drafts[tkey]
        anchor_labels = [a.label for a in td.anchors]
        for pkt in pkts:
            eff_tid = pkt.table_id or tkey
            eff_tname = pkt.table_name or td.table_name
            anchors_by_tid[eff_tid] = anchor_labels
            anchors_by_tid.setdefault(tkey, anchor_labels)
            sig_id = _packet_signature_id(pkt, anchor_labels)
            if sig_id not in rep_by_sig:
                ordered_sigs.append(sig_id)
                rep_by_sig[sig_id] = pkt.model_copy(
                    update={
                        "table_id": eff_tid,
                        "table_name": eff_tname,
                        "signature_id": sig_id,
                    }
                )
            fanout.setdefault(sig_id, []).append((tkey, pkt.column_name))

    size = max(1, min(max_batch_size, MAX_RERANK_BATCH_SIZE))
    batches: list[MultiTableRerankBatch] = []
    for idx in range(0, len(ordered_sigs), size):
        chunk_sigs = ordered_sigs[idx : idx + size]
        chunk_pkts = [rep_by_sig[s] for s in chunk_sigs]
        chunk_fanout = {s: list(fanout[s]) for s in chunk_sigs}
        chunk_anchors: dict[str, list[str]] = {}
        for s in chunk_sigs:
            pkt = rep_by_sig[s]
            if pkt.table_id and pkt.table_id in anchors_by_tid:
                chunk_anchors[pkt.table_id] = list(anchors_by_tid[pkt.table_id])
            for target_tid, _ in fanout[s]:
                if target_tid in anchors_by_tid:
                    chunk_anchors[target_tid] = list(anchors_by_tid[target_tid])
        batches.append(
            MultiTableRerankBatch(
                batch_id=f"{batch_id_prefix}{len(batches):04d}",
                packets=chunk_pkts,
                table_anchors_by_id=chunk_anchors,
                signature_fanout=chunk_fanout,
            )
        )
    return batches


def unpack_batch_result_into_assignments(
    batch: MultiTableRerankBatch,
    batch_res: TableRerankResult,
    assignments_by_table: dict[str, dict[str, TableRerankAssignment]],
) -> None:
    """Validate batch_res against batch.packets and fan assignments out to all target tables."""
    validated = validate_table_rerank_result(batch.packets, batch_res)
    by_sig_col, by_tid_col, by_tname_col, by_col = build_packet_lookup_indexes(batch.packets)
    for asgn in validated.assignments:
        idx = resolve_assignment_packet_index(
            asgn,
            by_sig_col=by_sig_col,
            by_tid_col=by_tid_col,
            by_tname_col=by_tname_col,
            by_col=by_col,
        )
        rep_pkt = batch.packets[idx]
        targets = (
            batch.signature_fanout.get(rep_pkt.signature_id, [])
            if rep_pkt.signature_id
            else []
        )
        if not targets:
            targets = [(rep_pkt.table_id or "", rep_pkt.column_name)]
        for tkey, col_name in targets:
            assignments_by_table.setdefault(tkey, {})[col_name] = asgn.model_copy(
                update={"column_name": col_name, "table_id": tkey}
            )


async def ground_columns_orchestrated(
    request: gm.GroundingRequest,
    *,
    source: KnowledgeSource,
    harness: AgentHarnessPort | None = None,
    rerank_fn: RerankFn | AsyncRerankFn | None = None,
    calibration: CalibrationParams | None = None,
    budget: HarnessBudget = STEP4_DEFAULT_BUDGET,
    prior_batch_results: Mapping[str, TableRerankResult] | None = None,
    checkpoint_fn: Callable[[dict[str, TableRerankResult], list[str]], None] | None = None,
    checkpoint_on_budget_exhausted: bool = False,
    event_sink: RunEventSink | None = None,
    run_id: str | None = None,
    metrics: Step4RunMetrics | None = None,
) -> gm.GroundingResponse:
    """Run synchronous Stage 0-2 grounding followed by batched rerank & 1-retry rescue."""
    engine = ColumnGroundingEngine(source, calibration=calibration)
    if request.policy.mode == "deterministic_only":
        return engine.ground(request)
    if rerank_fn is None and harness is None:
        raise OpenDVError(
            "Agentic grounding requires a configured AgentHarnessPort or RerankFn.",
            error_code=ErrorCode.AGENT_NOT_CONFIGURED,
        )
    if isinstance(harness, SdkHarnessRunner):
        load_optional_sdk_module(harness._provider, module_loader=harness._module_loader)

    draft = engine.ground_symbolic(request)
    for n in request.global_steward_notes:
        if cleaned := strip_pii_spans(n, strip_placeholders=True).strip():
            for td in draft.table_drafts.values():
                if cleaned not in td.steward_notes:
                    td.steward_notes.append(cleaned)
    emit_discovery_progress(
        event_sink,
        run_id,
        phase="phase_b_grounding",
        stage=f"Completed symbolic grounding for {len(request.tables)} tables",
        item_kind="table",
        item_label=f"{len(request.tables)} tables",
        completed=len(request.tables),
        total=len(request.tables),
        turns_used=metrics.turns_used if metrics else 0,
        tokens_used=metrics.tokens_used if metrics else 0,
    )
    if all(not pkts for pkts in draft.rerank_packets.values()):
        return engine.finalize(request, draft, rerank_results={})

    sem, turns_used, tokens_used, turn_lock = (
        asyncio.Semaphore(_MAX_CONCURRENT_RERANKS),
        0,
        0,
        asyncio.Lock(),
    )
    deadline = asyncio.get_running_loop().time() + float(budget.timeout_seconds)

    async def _try_reserve_turn() -> bool:
        nonlocal turns_used
        async with turn_lock:
            if (
                turns_used >= budget.max_turns
                or tokens_used >= budget.max_tokens
                or asyncio.get_running_loop().time() >= deadline
            ):
                return False
            turns_used += 1
            return True

    async def _charge_tokens(delta: int) -> None:
        nonlocal tokens_used
        if delta > 0:
            async with turn_lock:
                tokens_used += delta

    async def _charge_token_source(
        delta: int, source_kind: Literal["reported", "estimated"]
    ) -> None:
        if metrics is not None:
            async with turn_lock:
                metrics.record_turn(delta, source_kind)

    active_rerank: RerankFn | AsyncRerankFn = (
        rerank_fn
        if rerank_fn is not None
        else AgentHarnessReranker(
            harness,  # type: ignore[arg-type]
            budget=budget,
            turn_reserve_fn=_try_reserve_turn,
            token_charge_fn=_charge_tokens,
            token_source_charge_fn=_charge_token_source,
            event_sink=event_sink,
            run_id=run_id,
        )
    )
    supports_table_anchors = isinstance(active_rerank, AgentHarnessReranker) or (
        "table_anchors_by_id" in inspect.signature(active_rerank).parameters
        or any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in inspect.signature(active_rerank).parameters.values()
        )
    )
    completed_batches: dict[str, TableRerankResult] = dict(prior_batch_results or {})
    completed_ids: list[str] = list(completed_batches.keys())

    async def _run_batch(
        batch: MultiTableRerankBatch,
    ) -> tuple[MultiTableRerankBatch, TableRerankResult | None]:
        tname = (
            batch.packets[0].table_name or batch.batch_id
            if len({p.table_id for p in batch.packets}) <= 1 and batch.packets
            else f"multi_table_batch:{batch.batch_id}"
        )
        albls = list(
            dict.fromkeys(lbl for lbls in batch.table_anchors_by_id.values() for lbl in lbls)
        )
        notes = list(
            dict.fromkeys(
                [
                    *(p.steward_note for p in batch.packets if p.steward_note),
                    *(
                        note
                        for tkey in dict.fromkeys(p.table_id or p.table_name for p in batch.packets)
                        if tkey and (td := draft.table_drafts.get(tkey)) is not None
                        for note in td.steward_notes
                    ),
                ]
            )
        )
        async with sem:
            if not await _try_reserve_turn():
                if checkpoint_on_budget_exhausted:
                    return batch, None
                raise OpenDVError(
                    f"Grounding rerank budget exhausted (max_turns={budget.max_turns}).",
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                )
            try:
                if supports_table_anchors:
                    raw = active_rerank(  # type: ignore[call-arg]
                        tname,
                        batch.packets,
                        anchor_labels=albls,
                        steward_notes=notes,
                        table_anchors_by_id=batch.table_anchors_by_id,
                    )
                else:
                    raw = active_rerank(
                        tname,
                        batch.packets,
                        anchor_labels=albls,
                        steward_notes=notes,
                    )
                res = await raw if inspect.isawaitable(raw) else raw
            except OpenDVError as exc:
                if checkpoint_on_budget_exhausted and _is_budget_exhaustion_error(exc):
                    return batch, None
                raise
        return batch, res

    async def _execute_batches(
        batches: list[MultiTableRerankBatch],
        assignments_by_table: dict[str, dict[str, TableRerankAssignment]],
    ) -> None:
        pending: list[MultiTableRerankBatch] = []
        for batch in batches:
            if batch.batch_id in completed_batches:
                unpack_batch_result_into_assignments(
                    batch, completed_batches[batch.batch_id], assignments_by_table
                )
            else:
                pending.append(batch)
        if not pending:
            return
        done_count = len(batches) - len(pending)
        emit_discovery_progress(
            event_sink,
            run_id,
            phase="phase_b_reranking",
            stage=f"Reranking {len(pending)} column batches",
            item_kind="batch",
            item_label=pending[0].batch_id,
            completed=done_count,
            total=len(batches),
            turns_used=metrics.turns_used if metrics else turns_used,
            tokens_used=metrics.tokens_used if metrics else tokens_used,
        )
        results = await asyncio.gather(*(_run_batch(b) for b in pending))
        exhausted = False
        for batch, batch_res in results:
            if batch_res is None:
                exhausted = True
                continue
            unpack_batch_result_into_assignments(batch, batch_res, assignments_by_table)
            completed_batches[batch.batch_id] = batch_res
            if batch.batch_id not in completed_ids:
                completed_ids.append(batch.batch_id)
            done_count += 1
            emit_discovery_progress(
                event_sink,
                run_id,
                phase="phase_b_reranking",
                stage=f"Completed rerank batch {batch.batch_id}",
                item_kind="batch",
                item_label=f"{batch.batch_id} ({done_count}/{len(batches)})",
                completed=done_count,
                total=len(batches),
                turns_used=metrics.turns_used if metrics else turns_used,
                tokens_used=metrics.tokens_used if metrics else tokens_used,
            )
        if exhausted:
            if checkpoint_fn is not None:
                checkpoint_fn(dict(completed_batches), list(completed_ids))
            raise OpenDVError(
                f"Grounding rerank paused at budget ceiling (max_turns={budget.max_turns}).",
                error_code=ErrorCode.UNCERTIFIED_DRAFT,
            )

    tables_by_key = {(t.table_id or t.table_name): t for t in request.tables}
    pass1_batches = pack_multi_table_rerank_batches(request, draft)
    assignments_by_table: dict[str, dict[str, TableRerankAssignment]] = {}
    await _execute_batches(pass1_batches, assignments_by_table)

    rescue_by_table: dict[str, list[RerankColumnPacket]] = {}
    for tkey, tbl in tables_by_key.items():
        td, amap = draft.table_drafts[tkey], assignments_by_table.get(tkey, {})
        if not amap:
            continue
        rescue_pkts: list[RerankColumnPacket] = []
        for col_draft in td.column_drafts:
            p1_asgn: TableRerankAssignment | None = amap.get(col_draft.column.column_name)
            terms = (
                [t.strip() for t in p1_asgn.suggested_search_terms if t.strip()][:3]
                if p1_asgn else []
            )
            if not p1_asgn or not terms:
                continue
            p1_out = select_and_calibrate(
                replace(
                    col_draft.base_ctx,
                    rerank_assignment=p1_asgn,
                    rerank_expected=True,
                    is_fast_pathed=False,
                ),
                col_draft.candidates, engine._calibration, request.policy,
            )
            if p1_out.status not in ("NO_MATCH", "AMBIGUOUS"):
                continue
            existing_ids = {c.entry_id for c in col_draft.candidates}
            new_hits: dict[str, RecallHit] = {}
            for term in terms:
                for hit in source.recall_by_text(term, top_k=15):
                    prev_h = new_hits.get(hit.entry_id)
                    if hit.entry_id not in existing_ids and (
                        prev_h is None or hit.raw_score > prev_h.raw_score
                    ):
                        new_hits[hit.entry_id] = hit
            if new_hits:
                rescue_pkts.append(_prepare_rescue_packet(
                    col_draft, tbl, list(new_hits.values()),
                    source=source, engine=engine, query_text=" ".join(terms),
                    anchors=td.anchors, paired_columns=td.paired_columns,
                    steward_notes=td.steward_notes, request=request,
                    calibration=engine._calibration,
                ))
        if rescue_pkts:
            rescue_by_table[tkey] = rescue_pkts

    if rescue_by_table:
        rescue_batches = pack_multi_table_rerank_batches(
            request,
            draft,
            packets_by_table=rescue_by_table,
            batch_id_prefix="rescue_",
        )
        await _execute_batches(rescue_batches, assignments_by_table)

    final_rerank = {
        tkey: TableRerankResult(assignments=list(amap.values()))
        for tkey, amap in assignments_by_table.items()
    }
    return engine.finalize(request, draft, rerank_results=final_rerank)


__all__ = [
    "ProjectionState",
    "emit_junction_relationships",
    "ground_columns_orchestrated",
    "pack_multi_table_rerank_batches",
    "unpack_batch_result_into_assignments",
]
