"""Stage-2 pre-Phase-A `document_scan` orchestrator and soft table-doc pooling."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, MutableMapping, Sequence
from datetime import UTC, datetime
from typing import Final

from pydantic import ValidationError

from opendv.agents import AgentHarnessPort, AgentTurnRequest
from opendv.grounding.kernel.pii_core import sanitize_untrusted_text
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.unstructured import DocumentBlockIndex, retrieve_for_cluster
from opendv.grounding.unstructured._anchors import _extract_subtokens
from opendv.models.enrichment import (
    DocumentScanDecodeResp,
    DocumentScanTableDecode,
    TableRoleHint,
)
from opendv.models.errors import OpenDVError
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import HarnessBudget
from opendv.models.project import DiscoveryMode
from opendv.models.project_spi import ProjectView, RunStateRecord
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.wire_dtos_vault import DocumentScanPoolManifest
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_grounding_helpers import resolve_active_glossary_labels
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._discovery_progress import (
    Step4RunMetrics,
    emit_discovery_progress,
    remaining_step4_budget,
)
from opendv.service.workflows._doc_enrichment import (
    DocBlockIndexCacheKey,
    EnrichmentDocInput,
    build_cluster_anchor_inventories,
    get_or_build_doc_block_index,
)
from opendv.service.workflows._grounding_reranker_helpers import scrub_jargon_and_pii
from opendv.service.workflows._ontology_knowledge_ctx import build_reference_knowledge_source
from opendv.service.workflows._run_adapters import ServiceRunEventSink
from opendv.service.workflows._semantic_scan_helpers import (
    collect_doc_section_digests_and_leads,
    lexical_fallback_guess,
    load_project_enrichment_doc_inputs,
    parse_decode_output,
    resolve_deterministic_guesses,
)
from opendv.service.workflows._semantic_scan_helpers import (
    compute_document_scan_cache_key as compute_document_scan_cache_key,
)
from opendv.service.workflows._semantic_scan_helpers import (
    extract_phase_a_doc_excerpts_by_cluster as extract_phase_a_doc_excerpts_by_cluster,
)
from opendv.service.workflows._semantic_scan_turn import (
    build_step4_coord_turn_request as build_step4_coord_turn_request,
)
from opendv.verifier._v6b_ontology_ap import classify_table_role_hint

_LOGGER = logging.getLogger(__name__)
_FUSE_MAX_TABLES: Final[int] = 15
_FUSE_MAX_PAGES: Final[int] = 30
_MAX_POOL_BLOCKS_PER_CLUSTER: Final[int] = 8
_SCAN_BUDGET_FRACTION: Final[float] = 0.15


async def _run_residual_scan_batches(
    *,
    residual: Sequence[TableProfile],
    guesses_map: dict[str, DocumentScanTableDecode],
    gating: dict[str, int],
    leads: Sequence[Mapping[str, object]],
    role_hints: Mapping[str, TableRoleHint],
    doc_index: DocumentBlockIndex,
    harness: AgentHarnessPort,
    budget: HarnessBudget,
    metrics: Step4RunMetrics,
    run_id: str,
    model_overrides: Mapping[str, str],
    total_pages: int,
    sink: ServiceRunEventSink,
) -> tuple[int, int, int, bool]:
    if metrics.turns_used >= budget.max_turns or metrics.tokens_used >= budget.max_tokens:
        for tbl in residual:
            if tbl.table_id not in guesses_map:
                guesses_map[tbl.table_id] = lexical_fallback_guess(tbl, doc_index)
                gating["lexical_fallback"] += 1
        return 0, 0, 0, True

    rem_budget = remaining_step4_budget(budget, metrics)
    scan_max_turns = min(
        3, max(1, round(budget.max_turns * _SCAN_BUDGET_FRACTION)), rem_budget.max_turns
    )
    scan_max_tokens = min(
        45_000, max(1, round(budget.max_tokens * _SCAN_BUDGET_FRACTION)), rem_budget.max_tokens
    )
    scan_budget = HarnessBudget(
        max_turns=scan_max_turns,
        max_tokens=scan_max_tokens,
        timeout_seconds=max(1, min(120, rem_budget.timeout_seconds)),
        max_broker_calls=rem_budget.max_broker_calls,
        max_tool_payload_bytes=rem_budget.max_tool_payload_bytes,
    )
    batch_size = (
        len(residual)
        if (len(residual) <= _FUSE_MAX_TABLES and total_pages <= _FUSE_MAX_PAGES)
        else _FUSE_MAX_TABLES
    )
    batches = [residual[i : i + batch_size] for i in range(0, len(residual), batch_size)]

    llm_calls_used = 0
    scan_turns_used = 0
    scan_tokens_used = 0
    fallback_triggered = False

    for batch in batches:
        if scan_turns_used >= scan_max_turns or scan_tokens_used >= scan_max_tokens:
            fallback_triggered = True
            break
        table_specs = [
            {
                "table_id": t.table_id,
                "table_name": t.table_name,
                "role": role_hints[t.table_id].role,
                "columns": [c.col_name for c in t.columns[:25]],
            }
            for t in batch
        ]
        prompt = (
            "Decode the plain-English meaning and search terms for each listed source table "
            "using the provided sanitized document section leads. Return JSON matching "
            "DocumentScanDecodeResp.\n\n"
            f"Tables:\n{json.dumps(table_specs, separators=(',', ':'))}\n\n"
            f"Document leads:\n{json.dumps(list(leads), separators=(',', ':'))}"
        )
        req = AgentTurnRequest(
            run_id=run_id,
            agent_id="document_scan",
            step="step4",
            prompt=prompt,
            system_instructions=(
                "Infer domain meanings, search query_terms, and cross_cutting_topics for "
                "unmapped tables from schema shapes and PII-safe document leads. "
                "Return JSON matching DocumentScanDecodeResp with zero tool calls."
            ),
            output_schema=DocumentScanDecodeResp,
            model_tier="STANDARD_WORKER",
            allowed_tools=[],
            budget=scan_budget,
            metadata={"model_overrides": dict(model_overrides)},
        )
        try:
            turn_res = await harness.run_turn(req, event_sink=sink)
            t_inc = max(1, turn_res.turns_used)
            tok_inc = max(0, turn_res.total_tokens)
            llm_calls_used += 1
            scan_turns_used += t_inc
            scan_tokens_used += tok_inc
            metrics.record_turn(tok_inc, turn_res.token_count_source, turns=t_inc)
            decoded = parse_decode_output(turn_res.structured_output, turn_res.text_output)
            allowed_tids = {t.table_id for t in batch}
            for g in decoded.guesses:
                if g.table_id in allowed_tids and g.table_id not in guesses_map:
                    guesses_map[g.table_id] = DocumentScanTableDecode(
                        table_id=g.table_id,
                        plain_english_meaning=sanitize_untrusted_text(
                            g.plain_english_meaning, max_len=240
                        )
                        or g.table_id,
                        query_terms=[
                            ct
                            for qt in g.query_terms[:16]
                            if (ct := scrub_jargon_and_pii(qt).strip())
                        ],
                        cross_cutting_topics=[
                            ct
                            for tp in g.cross_cutting_topics[:8]
                            if (ct := scrub_jargon_and_pii(tp).strip())
                        ],
                        confidence=g.confidence,
                    )
                    gating["llm_decode"] += 1
        except (OpenDVError, ValidationError, ValueError) as exc:
            _LOGGER.warning("document_scan worker fallback after error: %s", exc)
            fallback_triggered = True
            break

    for tbl in residual:
        if tbl.table_id not in guesses_map:
            fallback_triggered = True
            guesses_map[tbl.table_id] = lexical_fallback_guess(tbl, doc_index)
            gating["lexical_fallback"] += 1

    return llm_calls_used, scan_turns_used, scan_tokens_used, fallback_triggered


async def run_document_scan_and_pool(
    *,
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    run_id: str,
    view: ProjectView,
    eff_wave_id: str,
    eff_mode: DiscoveryMode,
    profiles: Sequence[SourceProfile],
    table_profiles: Sequence[TableProfile],
    catalog_bundles: Mapping[str, CatalogDescriptionBundle],
    overlaps: Sequence[PkContainmentOverlap],
    ontology: GraphAOntology | None,
    matcher: FiboPackQueryAdapter,
    harness: AgentHarnessPort,
    budget: HarnessBudget,
    fp: str,
    sink: ServiceRunEventSink,
    metrics: Step4RunMetrics,
    parsing_service: ParsingService | None = None,
    doc_block_index_cache: MutableMapping[DocBlockIndexCacheKey, DocumentBlockIndex] | None = None,
    enr_inputs_override: Sequence[EnrichmentDocInput] | None = None,
) -> tuple[DocumentScanPoolManifest | None, DocumentBlockIndex | None, list[EnrichmentDocInput]]:
    """Run knowledge-first Stage-2 `document_scan` + soft pooling before Phase A/B."""
    if enr_inputs_override is not None:
        enr_inputs = list(enr_inputs_override)
        total_pages = sum(
            len(d.parsed_ir.pages) if d.parsed_ir is not None else 0 for d in enr_inputs
        )
    else:
        enr_inputs, total_pages = load_project_enrichment_doc_inputs(
            project_service, project_id, parsing_service=parsing_service, wave_id=eff_wave_id
        )

    if not enr_inputs:
        return None, None, []

    doc_index = get_or_build_doc_block_index(enr_inputs, cache=doc_block_index_cache)
    base_src = build_reference_knowledge_source(
        project_service, project_id, fibo_loader=matcher.loader, allow_unverified_as_draft=True
    )
    cat_sha = sha256_jcs(
        {k: catalog_bundles[k].model_dump(mode="json") for k in sorted(catalog_bundles)}
    )
    ov_sha = sha256_jcs([ov.model_dump(mode="json") for ov in overlaps])
    cache_key = compute_document_scan_cache_key(
        sources_fingerprint=fp,
        enr_inputs=enr_inputs,
        active_ontology_rev_id=view.active_ontology_rev_id,
        knowledge_source_sha256=base_src.metadata.sha256,
        catalog_descriptions_sha256=cat_sha,
        discovery_mode=eff_mode,
        domain_mode=view.settings_snapshot.domain_mode,
        containment_overlaps_sha256=ov_sha,
        model_overrides=view.settings_snapshot.model_overrides,
    )

    for rec in reversed(runtime_store.list_run_states(project_id, "document_scan_pool")):
        try:
            cached = DocumentScanPoolManifest.model_validate_json(rec.payload_json)
        except ValidationError:
            continue
        if cached.cache_key == cache_key:
            if rec.run_id != run_id:
                runtime_store.upsert_run_state(
                    RunStateRecord(
                        project_id=project_id,
                        run_id=run_id,
                        record_kind="document_scan_pool",
                        seq=0,
                        payload_json=cached.model_dump_json(),
                        updated_at=datetime.now(tz=UTC).isoformat(),
                    )
                )
            emit_discovery_progress(
                sink, run_id, phase="document_scan",
                stage="Reused cached document & table semantic scan pool",
                item_kind="document", item_label=f"{len(enr_inputs)} doc(s) cached",
                completed=max(1, len(table_profiles)), total=max(1, len(table_profiles)),
                turns_used=metrics.turns_used, tokens_used=metrics.tokens_used,
            )
            return cached, doc_index, enr_inputs

    emit_discovery_progress(
        sink, run_id, phase="document_scan",
        stage=f"Scanning {len(enr_inputs)} doc(s) & {len(table_profiles)} table(s)",
        item_kind="document", item_label=f"{len(enr_inputs)} doc(s)",
        completed=0, total=max(1, len(table_profiles)),
        turns_used=metrics.turns_used, tokens_used=metrics.tokens_used,
    )

    active_labels = resolve_active_glossary_labels(project_service, project_id, base_src)
    guesses_map, residual, gating = resolve_deterministic_guesses(
        table_profiles=table_profiles,
        ontology=ontology,
        base_src=base_src,
        profiles=profiles,
        catalog_bundles=catalog_bundles,
        overlaps=overlaps,
        active_labels=active_labels,
        doc_index=doc_index,
    )
    digests, leads = collect_doc_section_digests_and_leads(doc_index)
    role_hints: dict[str, TableRoleHint] = {
        t.table_id: classify_table_role_hint(t, overlaps) for t in residual
    }

    llm_calls_used = scan_turns_used = scan_tokens_used = 0
    fallback_triggered = False
    if residual:
        llm_calls_used, scan_turns_used, scan_tokens_used, fallback_triggered = (
            await _run_residual_scan_batches(
                residual=residual, guesses_map=guesses_map, gating=gating,
                leads=leads, role_hints=role_hints, doc_index=doc_index,
                harness=harness, budget=budget, metrics=metrics, run_id=run_id,
                model_overrides=view.settings_snapshot.model_overrides,
                total_pages=total_pages, sink=sink,
            )
        )

    inventories = build_cluster_anchor_inventories(
        profiles, catalog_metadata=catalog_bundles, containment_overlaps=overlaps,
        existing_ontology=ontology, active_glossary_labels=active_labels,
    )
    table_by_cluster = {inv.cluster_id: [t.table_id for t in inv.tables] for inv in inventories}
    cluster_pools: dict[str, list[str]] = {}
    section_clusters: dict[str, set[str]] = {}
    cross_topic_tokens = {
        t.lower()
        for guess in guesses_map.values()
        for topic in guess.cross_cutting_topics
        for t in _extract_subtokens(topic)
    }

    for inv in inventories:
        extra_terms: list[str] = []
        for tid in table_by_cluster.get(inv.cluster_id, ()):
            if (tbl_guess := guesses_map.get(tid)) is not None:
                extra_terms.extend(tbl_guess.query_terms)
                extra_terms.extend(tbl_guess.cross_cutting_topics)
        pkt = retrieve_for_cluster(
            doc_index, inv, max_blocks_per_cluster=_MAX_POOL_BLOCKS_PER_CLUSTER,
            extra_query_terms=list(dict.fromkeys(extra_terms))[:24],
        )
        cluster_pools[inv.cluster_id] = [
            b.block_id for b in pkt.blocks[:_MAX_POOL_BLOCKS_PER_CLUSTER]
        ]
        for blk in pkt.blocks:
            for idx_rec in doc_index._records:
                if idx_rec.doc_id == blk.doc_id and idx_rec.block.block_id == blk.block_id:
                    section_clusters.setdefault(idx_rec.section_key, set()).add(inv.cluster_id)
                    break

    global_secs = sorted(
        skey
        for skey, cids in section_clusters.items()
        if len(cids) >= 2
        or any(
            cross_topic_tokens & {t.lower() for t in _extract_subtokens(d)}
            for d in digests
            if f":{skey}:" in d
        )
    )
    ordered_guesses = [guesses_map[t.table_id] for t in table_profiles if t.table_id in guesses_map]
    manifest = DocumentScanPoolManifest(
        cache_key=cache_key,
        table_guesses=ordered_guesses,
        doc_section_digests=digests,
        cluster_pools=cluster_pools,
        global_policy_section_keys=global_secs,
        gating_counts=gating,
        llm_calls_used=llm_calls_used,
        turns_used=scan_turns_used,
        tokens_used=scan_tokens_used,
        fallback_triggered=fallback_triggered,
    )
    runtime_store.upsert_run_state(
        RunStateRecord(
            project_id=project_id, run_id=run_id, record_kind="document_scan_pool",
            seq=0, payload_json=manifest.model_dump_json(),
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    emit_discovery_progress(
        sink, run_id, phase="document_scan",
        stage=f"Completed semantic scan across {len(ordered_guesses)} table(s)",
        item_kind="document",
        item_label=f"{len(ordered_guesses)} table(s) / {len(enr_inputs)} doc(s)",
        completed=max(1, len(table_profiles)), total=max(1, len(table_profiles)),
        turns_used=metrics.turns_used, tokens_used=metrics.tokens_used,
    )
    return manifest, doc_index, enr_inputs


__all__ = [
    "build_step4_coord_turn_request",
    "compute_document_scan_cache_key",
    "extract_phase_a_doc_excerpts_by_cluster",
    "load_project_enrichment_doc_inputs",
    "run_document_scan_and_pool",
]
