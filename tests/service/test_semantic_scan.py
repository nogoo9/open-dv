"""Tests for Stage-2 pre-Phase-A `document_scan`, caching, budget fallback, and progress telemetry."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Literal

from opendv.agents import AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.unstructured import DocumentBlockIndex
from opendv.models.document_ir import (
    DocumentBlock,
    PageSlice,
    PageSpan,
    ParsedDocumentIR,
    ParseProvenance,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.enrichment import (
    DocumentScanDecodeResp,
    DocumentScanTableDecode,
    TableRoleHint,
)
from opendv.models.events import DiscoveryProgressPayload
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.policy import HarnessBudget
from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service import OpenDVService
from opendv.service.workflows._discovery_progress import Step4RunMetrics, emit_discovery_progress
from opendv.service.workflows._discovery_run_phases import should_trigger_phase_a
from opendv.service.workflows._doc_enrichment import EnrichmentDocInput
from opendv.service.workflows._glossary_packets import build_bootstrap_packets
from opendv.service.workflows._run_adapters import ServiceRunEventSink
from opendv.service.workflows._semantic_scan import (
    compute_document_scan_cache_key,
    run_document_scan_and_pool,
)
from opendv.service.workflows._semantic_scan_helpers import resolve_deterministic_guesses
from tests.helpers import InMemoryKeyringBackend


class _FakeScanHarness:
    provider_name: Literal["agy"] = "agy"

    def __init__(self, *, guesses: list[DocumentScanTableDecode] | None = None) -> None:
        self.calls: list[AgentTurnRequest] = []
        self._guesses = guesses or []

    async def probe_readiness(self) -> Any:
        return None

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = (event_sink, scout_dispatcher)
        self.calls.append(request)
        resp = DocumentScanDecodeResp(guesses=self._guesses)
        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="fake-fast",
            structured_output=resp,
            text_output=resp.model_dump_json(),
            turns_used=1,
            total_tokens=150,
            token_count_source="reported",
        )


def _col(name: str, *, pk: bool = False) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type="VARCHAR",
        nullable=not pk,
        is_pk=pk,
        pk_ord=1 if pk else None,
        null_ratio=0.0,
        distinct_count_est=120,
        shape_stats=ColumnShapeStats(profiled_non_null_count=120, distinct_ratio=1.0),
    )


def _sample_profiles() -> list[SourceProfile]:
    return [
        SourceProfile(
            source_id="src-ops",
            schema_fingerprint="a" * 64,
            table_count=1,
            tables=[
                TableProfile(
                    table_id="clinic_visit_hdr",
                    table_name="clinic_visit_hdr",
                    row_count_est=120,
                    columns=[_col("vst_id", pk=True), _col("pat_id"), _col("triage_lvl")],
                )
            ],
        )
    ]


def _make_doc_input(
    doc_id: str, *, ocr_sha: str | None = None, approved: tuple[int, ...] = ()
) -> EnrichmentDocInput:
    pg1 = normalize_page_text(
        "1. Intake & Triage Policy\nEach clinic visit header captures triage_lvl and pat_id."
    )
    ir = ParsedDocumentIR(
        provenance=ParseProvenance(
            parser_id="test_semantic_scan",
            parser_version="1.0",
            source_uri_sanitized=f"file:///{doc_id}.md",
            binary_sha256="b" * 64,
            format_id="markdown",
            page_count=1,
        ),
        pages=[
            PageSlice(
                page_number=1,
                slice_kind="physical_page",
                renderable=True,
                canonical_text=pg1,
                canonical_text_sha256=compute_canonical_text_sha256(pg1),
                raw_text_length=len(pg1),
                non_ws_chars=len("".join(pg1.split())),
                image_block_count=0,
                needs_ocr=False,
                extracted_via="native_text",
            )
        ],
        blocks=[
            DocumentBlock(
                block_id="sec-1-h",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=25)],
                text="1. Intake & Triage Policy",
            ),
            DocumentBlock(
                block_id="sec-1-p",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=1, char_start=26, char_end=len(pg1))],
                text="Each clinic visit header captures triage_lvl and pat_id.",
            ),
        ],
    )
    return EnrichmentDocInput(
        doc_id=doc_id,
        filename=f"{doc_id}.md",
        binary_sha256="b" * 64,
        parsed_ir=ir,
        approved_scan_pages=approved,
        ocr_receipts_sha256=ocr_sha,
    )


def _setup(tmp_path: Path, pid: str = "proj-scan") -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )
    svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="health", domain_mode="arbitrary"))
    return svc


def test_document_scan_fast_path_cache_reuse_invalidation_and_fallback(tmp_path: Path) -> None:
    svc = _setup(tmp_path)
    try:
        view = svc.get_project("proj-scan")
        profs = _sample_profiles()
        tables = profs[0].tables
        matcher = FiboPackQueryAdapter()
        sink = ServiceRunEventSink(svc.runtime_store, "proj-scan")
        harness = _FakeScanHarness(
            guesses=[
                DocumentScanTableDecode(
                    table_id="clinic_visit_hdr",
                    plain_english_meaning="Clinic intake visit header recording triage level.",
                    query_terms=["triage_lvl", "pat_id", "intake policy"],
                    cross_cutting_topics=["Intake Policy"],
                    confidence=0.88,
                )
            ]
        )
        budget = HarnessBudget(max_turns=12, max_tokens=100_000, timeout_seconds=300)

        # 1. docs == [] zero-LLM fast-path.
        m_empty, idx_empty, inputs_empty = asyncio.run(
            run_document_scan_and_pool(
                project_service=svc.project_service, runtime_store=svc.runtime_store,
                project_id="proj-scan", run_id="run-empty", view=view,
                eff_wave_id=view.open_wave_id or "wave-1", eff_mode="cold_start",
                profiles=profs, table_profiles=tables, catalog_bundles={}, overlaps=(),
                ontology=None, matcher=matcher, harness=harness, budget=budget,
                fp="a" * 64, sink=sink, metrics=Step4RunMetrics(), enr_inputs_override=[],
            )
        )
        assert m_empty is None and idx_empty is None and inputs_empty == []
        assert len(harness.calls) == 0

        # 2. Initial scan runs once & caches in runtime_store; second run reuses cache with 0 LLM calls.
        doc_v1 = _make_doc_input("doc-clinic")
        m1, idx1, _ = asyncio.run(
            run_document_scan_and_pool(
                project_service=svc.project_service, runtime_store=svc.runtime_store,
                project_id="proj-scan", run_id="run-1", view=view,
                eff_wave_id=view.open_wave_id or "wave-1", eff_mode="cold_start",
                profiles=profs, table_profiles=tables, catalog_bundles={}, overlaps=(),
                ontology=None, matcher=matcher, harness=harness, budget=budget,
                fp="a" * 64, sink=sink, metrics=Step4RunMetrics(), enr_inputs_override=[doc_v1],
            )
        )
        assert m1 is not None and idx1 is not None
        assert len(harness.calls) == 1
        assert harness.calls[0].agent_id == "document_scan"
        assert harness.calls[0].allowed_tools == []
        assert m1.llm_calls_used == 1
        assert m1.table_guesses[0].table_id == "clinic_visit_hdr"

        m2, _, _ = asyncio.run(
            run_document_scan_and_pool(
                project_service=svc.project_service, runtime_store=svc.runtime_store,
                project_id="proj-scan", run_id="run-2", view=view,
                eff_wave_id=view.open_wave_id or "wave-1", eff_mode="cold_start",
                profiles=profs, table_profiles=tables, catalog_bundles={}, overlaps=(),
                ontology=None, matcher=matcher, harness=harness, budget=budget,
                fp="a" * 64, sink=sink, metrics=Step4RunMetrics(), enr_inputs_override=[doc_v1],
            )
        )
        assert m2 is not None and m2.cache_key == m1.cache_key
        assert len(harness.calls) == 1

        # 3. Cache invalidates on ocr_receipts_sha256 or approved_scan_pages change.
        doc_ocr = _make_doc_input("doc-clinic", ocr_sha="f" * 64)
        k_base = compute_document_scan_cache_key(
            sources_fingerprint="a" * 64, enr_inputs=[doc_v1], active_ontology_rev_id=None,
            knowledge_source_sha256="k" * 64, catalog_descriptions_sha256="c" * 64,
            discovery_mode="cold_start", domain_mode="arbitrary",
            containment_overlaps_sha256="o" * 64, model_overrides={},
        )
        k_ocr = compute_document_scan_cache_key(
            sources_fingerprint="a" * 64, enr_inputs=[doc_ocr], active_ontology_rev_id=None,
            knowledge_source_sha256="k" * 64, catalog_descriptions_sha256="c" * 64,
            discovery_mode="cold_start", domain_mode="arbitrary",
            containment_overlaps_sha256="o" * 64, model_overrides={},
        )
        k_pages = compute_document_scan_cache_key(
            sources_fingerprint="a" * 64,
            enr_inputs=[_make_doc_input("doc-clinic", approved=(2,))],
            active_ontology_rev_id=None,
            knowledge_source_sha256="k" * 64, catalog_descriptions_sha256="c" * 64,
            discovery_mode="cold_start", domain_mode="arbitrary",
            containment_overlaps_sha256="o" * 64, model_overrides={},
        )
        assert k_base != k_ocr
        assert k_base != k_pages

        m3, _, _ = asyncio.run(
            run_document_scan_and_pool(
                project_service=svc.project_service, runtime_store=svc.runtime_store,
                project_id="proj-scan", run_id="run-3", view=view,
                eff_wave_id=view.open_wave_id or "wave-1", eff_mode="cold_start",
                profiles=profs, table_profiles=tables, catalog_bundles={}, overlaps=(),
                ontology=None, matcher=matcher, harness=harness, budget=budget,
                fp="a" * 64, sink=sink, metrics=Step4RunMetrics(), enr_inputs_override=[doc_ocr],
            )
        )
        assert m3 is not None and m3.cache_key != m1.cache_key
        assert len(harness.calls) == 2

        # 4. Budget-exhausted metrics fall back deterministically to lexical guesses.
        exhausted = Step4RunMetrics(turns_used=12, tokens_used=100_000)
        m_fb, _, _ = asyncio.run(
            run_document_scan_and_pool(
                project_service=svc.project_service, runtime_store=svc.runtime_store,
                project_id="proj-scan", run_id="run-fb", view=view,
                eff_wave_id=view.open_wave_id or "wave-1", eff_mode="cold_start",
                profiles=profs, table_profiles=tables, catalog_bundles={}, overlaps=(),
                ontology=None, matcher=matcher, harness=harness, budget=budget,
                fp="d" * 64, sink=sink, metrics=exhausted, enr_inputs_override=[doc_v1],
            )
        )
        assert m_fb is not None
        assert m_fb.fallback_triggered is True
        assert m_fb.gating_counts.get("lexical_fallback") == 1
        assert len(harness.calls) == 2
    finally:
        svc.close()


def test_phase_a_trigger_packets_and_discovery_progress_phases(tmp_path: Path) -> None:
    svc = _setup(tmp_path, pid="proj-pa")
    try:
        view = svc.get_project("proj-pa")
        profs = _sample_profiles()
        tables = profs[0].tables
        matcher = FiboPackQueryAdapter()

        assert (
            should_trigger_phase_a(
                svc.project_service, "proj-pa", view.settings_snapshot, profs, {}, (), matcher
            )
            is True
        )
        bound_ont = GraphAOntology(
            domain_namespace="health",
            ontology_version="1.0.0",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:health:ClinicVisit",
                    concept_name="ClinicVisit",
                    description="Clinic visit record.",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id="src-ops",
                            table_id="clinic_visit_hdr",
                            col_name="vst_id",
                            attribute_name="vst_id",
                        )
                    ],
                )
            ],
        )
        assert (
            should_trigger_phase_a(
                svc.project_service,
                "proj-pa",
                view.settings_snapshot,
                profs,
                {},
                (),
                matcher,
                ontology=bound_ont,
            )
            is False
        )

        # Empty doc_excerpts/table_role_hints preserve packet_sha256 identically.
        pkt_plain = build_bootstrap_packets(tables)
        pkt_empty_opt = build_bootstrap_packets(
            tables, doc_excerpts_by_cluster={}, table_role_hints_by_table={}
        )
        assert pkt_plain.shards[0].packet_sha256 == pkt_empty_opt.shards[0].packet_sha256

        cid = pkt_plain.shards[0].shard_id
        pkt_with_docs = build_bootstrap_packets(
            tables,
            doc_excerpts_by_cluster={cid: ["Policy excerpt A", "Policy excerpt B", "Ex 3", "Ex 4", "Ex 5"]},
            table_role_hints_by_table={
                "clinic_visit_hdr": TableRoleHint(table_id="clinic_visit_hdr", role="entity_table")
            },
        )
        assert len(pkt_with_docs.shards[0].doc_excerpts) <= 4
        assert len(pkt_with_docs.shards[0].table_role_hints) == 1

        # DiscoveryProgressPayload supports new phases & trims oversized enrichment_retrieval_metrics.
        sink = ServiceRunEventSink(svc.runtime_store, "proj-pa")
        oversized_metrics = {
            "blocks_stripped_boilerplate": 4,
            "blocks_shrunk_pii": 2,
            "excessive_list": [f"item-{i}-" + ("x" * 100) for i in range(40)],
        }
        assert emit_discovery_progress(
            sink, "run-prog",
            phase="phase_b_doc_enrichment",
            stage="Verifying document citations",
            item_kind="document",
            item_label="2 docs",
            completed=2,
            total=2,
            enrichment_retrieval_metrics=oversized_metrics,
        )
        events = svc.runtime_store.tail_run_events("proj-pa", "run-prog", since_seq=0).events
        assert len(events) == 1
        parsed = DiscoveryProgressPayload.model_validate(events[0].payload)
        assert parsed.phase == "phase_b_doc_enrichment"
        assert len(json.dumps(events[0].payload).encode("utf-8")) <= 4096
        assert parsed.enrichment_retrieval_metrics is not None
        assert parsed.enrichment_retrieval_metrics["blocks_stripped_boilerplate"] == 4
    finally:
        svc.close()


def test_resolve_deterministic_guesses_passes_tokenized_label_to_expand_query_terms() -> None:
    glossary_yaml = """
version: 1
terms:
  widget_batch:
    label: Widget Batch
    kind: entity
    definition: Physical manufacturing lot of processed wafers.
    aliases:
      - wafer_lot
      - lot_serial
"""
    src = GlossaryKnowledgeSource(glossary_text=glossary_yaml)
    prof = SourceProfile(
        source_id="src-mfg",
        schema_fingerprint="b" * 64,
        table_count=1,
        tables=[
            TableProfile(
                table_id="tbl-wb",
                table_name="widget_batch_events",
                row_count_est=100,
                columns=[_col("widget_batch_id", pk=True)],
            )
        ],
    )
    guesses, remaining, gating = resolve_deterministic_guesses(
        table_profiles=prof.tables,
        ontology=None,
        base_src=src,
        profiles=[prof],
        catalog_bundles={},
        overlaps=(),
        active_labels=src.glossary_labels,
        doc_index=DocumentBlockIndex(
            docs_indexed=0,
            blocks_scanned=0,
            pages_skipped_unapproved_scan=0,
            records=(),
            lexical=LexicalIndex(),
        ),
    )
    assert remaining == []
    assert gating["knowledge_resolved"] == 1
    decode = guesses["tbl-wb"]
    assert "widget" in decode.query_terms
    assert "wafer" in decode.query_terms or "lot" in decode.query_terms
    assert all(len(t) > 1 for t in decode.query_terms)
