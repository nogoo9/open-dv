"""Tests for Phase-2 `browse_documents`, `cross_cutting_blocks`, Checks 1-5, atomic digest, & views."""

from __future__ import annotations

import json
import pytest
import re
from pathlib import Path

from opendv.agents import sdk_runner, subprocess_runner
from opendv.models.diagnostics import DocumentCitationRef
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
    ContradictionProvenance,
    EnrichmentDeltaBatch,
    EnrichmentProposedOp,
    RetrievedDocumentBlock,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunCheckpointRecord, RunStreamEvent
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
    OntologyEnumeration,
)
from opendv.models.ontology_deltas import (
    AddAttribute,
    AddConcept,
    AddEnumeration,
    SetConceptKeyAuthority,
    UpdateAttributeMetadata,
)
from opendv.models.project import EvolutionLockSpec, RevisionMetadata, StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet, RunStateRecord
from opendv.models.sources import ColumnProfile, ColumnShapeStats, DocumentMap, PageMapSpec, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import ProjectInitReq, RunStateResp
from opendv.models.wire_dtos_vault import DocumentScanPoolManifest
from opendv.service import OpenDVService
from opendv.service._mcp_doc_browse_tools import coord_browse_documents
from opendv.service._mcp_doc_grounding_tool import coord_ground_documents
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service.workflows._discovery_run_ctx import build_post_pin_projection_digest
from opendv.service.workflows._discovery_run_ctx_helpers import pack_post_pin_digest_atomic
from opendv.service.workflows._doc_contradictions import detect_prose_schema_contradictions
from opendv.service.workflows._doc_enrichment import EnrichmentDocInput, get_or_build_doc_block_index
from opendv.service.workflows._doc_enrichment_verify import verify_and_classify_enrichment_deltas
from opendv.service.workflows._visibility_ontology import get_ontology_concept_detail
from tests.helpers import InMemoryKeyringBackend


def _setup(tmp_path: Path, pid: str = "proj-p2") -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )
    svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="ops", domain_mode="arbitrary"))
    return svc


def _col(
    name: str,
    *,
    pk: bool = False,
    distinct: float = 1.0,
    null_ratio: float = 0.0,
    pii: list[str] | None = None,
    enums: list[str] | None = None,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type="VARCHAR",
        nullable=not pk,
        is_pk=pk,
        pk_ord=1 if pk else None,
        pii_tags=pii or [],
        null_ratio=null_ratio,
        distinct_count_est=100 if distinct >= 0.9 else 10,
        shape_stats=ColumnShapeStats(
            profiled_non_null_count=max(0, round(100 * (1.0 - null_ratio))),
            distinct_ratio=distinct,
            observed_enum_values=enums or [],
            looks_like_enum=bool(enums),
        ),
    )


def _make_doc(doc_id: str, text: str) -> tuple[ParsedDocumentIR, EnrichmentDocInput, DocumentMap]:
    norm = normalize_page_text(text)
    sha1 = compute_canonical_text_sha256(norm)
    ir = ParsedDocumentIR(
        provenance=ParseProvenance(
            parser_id="test_p2",
            parser_version="1.0",
            source_uri_sanitized=f"file:///{doc_id}.md",
            binary_sha256="1" * 64,
            format_id="markdown",
            page_count=1,
        ),
        pages=[
            PageSlice(
                page_number=1,
                slice_kind="physical_page",
                renderable=True,
                canonical_text=norm,
                canonical_text_sha256=sha1,
                raw_text_length=len(norm),
                non_ws_chars=len("".join(norm.split())),
                image_block_count=0,
                needs_ocr=False,
                extracted_via="native_text",
            )
        ],
        blocks=[
            DocumentBlock(
                block_id="blk-1",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=min(30, len(norm)))],
                text="1. Governance & Controls",
            ),
            DocumentBlock(
                block_id="blk-2",
                kind="paragraph",
                reading_order=1,
                spans=[PageSpan(page_number=1, char_start=0, char_end=len(norm))],
                text=norm,
            ),
        ],
    )
    dmap = DocumentMap(
        doc_id=doc_id,
        filename=f"{doc_id}.md",
        format="markdown",
        page_count=1,
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=len(norm),
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=sha1,
            )
        ],
    )
    enr = EnrichmentDocInput(
        doc_id=doc_id,
        filename=f"{doc_id}.md",
        binary_sha256="1" * 64,
        parsed_ir=ir,
    )
    return ir, enr, dmap


def test_browse_documents_cap_redaction_and_runner_parity(tmp_path: Path) -> None:
    svc = _setup(tmp_path, pid="proj-browse")
    try:
        full_text = normalize_page_text(
            "1. SLA Governance\n"
            + "\n".join([f"SLA block {i}: " + ("Retention policy details. " * 40) for i in range(45)])
        )
        blocks = [
            DocumentBlock(
                block_id="blk-h",
                kind="heading",
                heading_level=1,
                reading_order=0,
                spans=[PageSpan(page_number=1, char_start=0, char_end=17)],
                text="1. SLA Governance",
            )
        ] + [
            DocumentBlock(
                block_id=f"blk-{i}",
                kind="paragraph",
                reading_order=i + 1,
                spans=[PageSpan(page_number=1, char_start=18 + i * 20, char_end=18 + i * 20 + 20)],
                text=f"SLA block {i}: " + ("Retention policy details. " * 40),
            )
            for i in range(45)
        ]
        sha1 = compute_canonical_text_sha256(full_text)
        ir = ParsedDocumentIR(
            provenance=ParseProvenance(
                parser_id="test_browse",
                parser_version="1.0",
                source_uri_sanitized="file:///doc-sla.md",
                binary_sha256="1" * 64,
                format_id="markdown",
                page_count=1,
            ),
            pages=[
                PageSlice(
                    page_number=1,
                    slice_kind="physical_page",
                    renderable=True,
                    canonical_text=full_text,
                    canonical_text_sha256=sha1,
                    raw_text_length=len(full_text),
                    non_ws_chars=len("".join(full_text.split())),
                    image_block_count=0,
                    needs_ocr=False,
                    extracted_via="native_text",
                )
            ],
            blocks=blocks,
        )
        enr = EnrichmentDocInput(
            doc_id="doc-sla",
            filename="doc-sla.md",
            binary_sha256="1" * 64,
            parsed_ir=ir,
        )
        doc_idx = get_or_build_doc_block_index([enr])
        ctx = BrokerToolContext(
            project_id="proj-browse",
            run_id="run-browse",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
            doc_block_index=doc_idx,
        )

        # Call 1: sections
        r1 = coord_browse_documents(ctx, action="sections", limit=8)
        assert r1["cap_reached"] is False
        assert r1["sections"]
        sec_key = r1["sections"][0]["section_key"]

        # Call 2: search — PII/secret query raises OpenDVError & redacts telemetry; clean query succeeds.
        with pytest.raises(OpenDVError):
            coord_browse_documents(ctx, action="search", query="sk-proj-secret1234567890 SLA", limit=4)
        r2 = coord_browse_documents(ctx, action="search", query="SLA", limit=4)
        assert r2["cap_reached"] is False

        # Call 4: read (64 KiB cap check -> reaches 4-call cap)
        r3 = coord_browse_documents(ctx, action="read", section_key=sec_key, limit=40)
        assert r3["cap_reached"] is False and ctx.doc_browse_calls_used == 4
        assert len(json.dumps(r3, ensure_ascii=False).encode("utf-8")) <= 65_536

        # Call 5: hits per-run cap -> cap_reached=True without raising.
        r5 = coord_browse_documents(ctx, action="search", query="SLA")
        assert r5["cap_reached"] is True
        assert ctx.doc_browse_calls_used == 4

        evs = svc.runtime_store.tail_run_events("proj-browse", "run-browse", since_seq=0).events
        search_calls = [
            e for e in evs
            if e.event_type == "TOOL_CALL" and e.payload.get("tool_name") == "browse_documents"
        ]
        assert search_calls
        assert "sk-proj-secret1234567890" not in json.dumps(
            [e.model_dump(mode="json") for e in search_calls]
        )

        # Cross-cutting blocks returned [] on non-anchored coord_ground_documents call & populated on anchored call.
        assert "cross_cutting_blocks" in coord_ground_documents(ctx, doc_ids=[])
        non_anch = coord_ground_documents(ctx, table_ids=[])
        assert non_anch.get("cross_cutting_blocks") == []

        # Runner & SKILL.md parity checks.
        assert "browse_documents" in sdk_runner._COORD_TOOL_NAMES
        src_sub = Path(subprocess_runner.__file__).read_text(encoding="utf-8")
        assert '"document_scan"' in src_sub
        skill_txt = (
            Path(__file__).resolve().parents[2]
            / "src"
            / "opendv"
            / "agents"
            / "packs"
            / "ontology-first-mate"
            / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert "browse_documents" in skill_txt
        assert "[...]" in skill_txt
    finally:
        svc.close()


def test_prose_schema_contradictions_checks_1_to_5_and_quarantine() -> None:
    prof = SourceProfile(
        source_id="src-p",
        schema_fingerprint="a" * 64,
        table_count=2,
        tables=[
            TableProfile(
                table_id="orders",
                table_name="orders",
                row_count_est=100,
                columns=[
                    _col("ord_id", pk=True),
                    _col("status", enums=["OPEN", "CLOSED", "PENDING"]),
                    _col("dup_ref", distinct=0.25, null_ratio=0.3),
                    _col("legacy_note", distinct=0.5, null_ratio=0.1),
                    _col("email_addr", pii=["EMAIL"]),
                    _col("ship_city"),
                    _col("ship_zip"),
                ],
            ),
            TableProfile(
                table_id="order_status_ref",
                table_name="order_status_ref",
                row_count_est=3,
                columns=[_col("status_cd", pk=True, enums=["OPEN", "CLOSED", "PENDING"])],
            ),
        ],
    )
    ont = GraphAOntology(
        domain_namespace="ops",
        ontology_version="1.0.0",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:ops:Order",
                concept_name="Order",
                description="Customer order.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="email_addr",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=True,
                    ),
                    ConceptAttribute(
                        name="legacy_note",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="src-p", table_id="orders", col_name="ord_id", attribute_name="ord_id"),
                    ConceptTableBinding(source_id="src-p", table_id="orders", col_name="email_addr", attribute_name="email_addr"),
                    ConceptTableBinding(source_id="src-p", table_id="orders", col_name="legacy_note", attribute_name="legacy_note"),
                    ConceptTableBinding(source_id="src-p", table_id="orders", col_name="dup_ref", attribute_name="dup_ref"),
                ],
            )
        ],
    )
    doc_text = "Order policy handbook: status covers OPEN and CLOSED; legacy_note is deprecated and unused."
    ir, enr, dmap = _make_doc("doc-ord", doc_text)
    sha1 = ir.pages[0].canonical_text_sha256
    exact_cit = DocumentCitationRef(
        doc_id="doc-ord",
        page_number=1,
        verbatim_quote="status covers OPEN and CLOSED",
        occurrence=1,
        content_sha256=sha1,
    )
    dep_block = RetrievedDocumentBlock(
        doc_id="doc-ord",
        filename="doc-ord.md",
        page_number=1,
        block_id="blk-2",
        block_kind="paragraph",
        text_sanitized="legacy_note is deprecated and unused.",
        score=1.0,
        page_content_sha256=sha1,
    )

    ops = [
        # op 0: Check 1 (missing PENDING)
        AddEnumeration(
            enumeration=OntologyEnumeration(
                enum_uri="urn:ops:OrderStatus",
                enumeration_name="OrderStatus",
                target_reference_table="order_status_ref",
                codes={"OPEN": "Open", "CLOSED": "Closed"},
                description="Order status codes.",
                source_citations=[exact_cit],
            ),
            rationale="Status enum from handbook.",
        ),
        # op 1: Check 2 (non-unique dup_ref as BK + locked Hub)
        SetConceptKeyAuthority(
            concept_uri="urn:ops:Order",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
            rationale="Treat Order key as Tier 1.",
        ),
        # op 2: Check 2 (low distinct_ratio BK attribute)
        AddAttribute(
            concept_uri="urn:ops:Order",
            attribute=ConceptAttribute(
                name="dup_ref",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=False,
                is_business_key=True,
                is_pii=False,
            ),
            rationale="Promote dup_ref to BK.",
        ),
        # op 3: Check 3 (populated column deprecation claim)
        UpdateAttributeMetadata(
            concept_uri="urn:ops:Order",
            attribute_name="legacy_note",
            description="legacy_note is deprecated and unused per docs.",
            rationale="Mark deprecated in description.",
        ),
        # op 4: Check 4 (keyless multi-attr split from single table)
        AddConcept(
            concept_uri="urn:ops:ShippingAddress",
            concept_name="ShippingAddress",
            description="Address split.",
            attributes=[
                ConceptAttribute(name="ship_city", logical_type="UTF8_STRING", sql_type_hint="VARCHAR", nullable=True, is_business_key=False, is_pii=False),
                ConceptAttribute(name="ship_zip", logical_type="UTF8_STRING", sql_type_hint="VARCHAR", nullable=True, is_business_key=False, is_pii=False),
            ],
            table_bindings=[
                ConceptTableBinding(source_id="src-p", table_id="orders", col_name="ship_city", attribute_name="ship_city"),
                ConceptTableBinding(source_id="src-p", table_id="orders", col_name="ship_zip", attribute_name="ship_zip"),
            ],
            source_citations=[exact_cit],
            rationale="Split shipping attributes.",
        ),
        # op 5: Check 5 (PII dismissal -> must be quarantined BEFORE classify_delta_risk raises!)
        UpdateAttributeMetadata(
            concept_uri="urn:ops:Order",
            attribute_name="email_addr",
            is_pii=False,
            rationale="Prose says email is public.",
        ),
    ]

    locks = [EvolutionLockSpec(wave_number=1, locked_hub_bks={"hub_order": ["ord_id"]})]
    prov, rejected = detect_prose_schema_contradictions(
        ops, ont, [prof], locks=locks, retrieved_blocks=[dep_block]
    )
    check_ids = {c.check_id for items in prov.values() for c in items}
    assert check_ids == {
        "ENUM_DOMAIN_MISMATCH",
        "BK_UNIQUENESS_OR_LOCK",
        "POPULATED_COL_DEPRECATION",
        "KEYLESS_VALUE_OBJECT_SPLIT",
        "PII_DISMISSAL",
    }
    assert rejected == [5]

    batch = EnrichmentDeltaBatch(ops=[EnrichmentProposedOp(op=op) for op in ops])
    res = verify_and_classify_enrichment_deltas(
        batch,
        existing_ontology=ont,
        parsed_docs={"doc-ord": ir},
        document_maps={"doc-ord": dmap},
        table_profiles=prof.tables,
        profiles=[prof],
        evolution_locks=locks,
        retrieved_blocks=[dep_block],
    )
    # Check 5 did NOT raise OpenDVError; instead quarantined cleanly via RejectedEnrichmentClaim.
    assert any(
        r.op_index == 5 and r.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION.value
        for r in res.rejected_claims
    )
    # Checks 1-4 forced into steward_review / lock downgrade (never auto_staged).
    assert not res.auto_staged_deltas
    assert len(res.steward_review_deltas) == 3
    assert res.metrics.deltas_lock_downgraded == 2
    assert len(res.contradictions) >= 5

    # Uncited structured AddConcept with low-cardinality BK skips Check 2 under prose_origin=False,
    # whereas adding source_citations triggers BK_UNIQUENESS_OR_LOCK.
    uncited_bk_concept = AddConcept(
        concept_uri="urn:ops:DupSeries",
        concept_name="Dup Series",
        description="Time-series grouping concept.",
        attributes=[
            ConceptAttribute(
                name="dup_ref",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR",
                nullable=False,
                is_business_key=True,
                is_pii=False,
            )
        ],
        table_bindings=[
            ConceptTableBinding(
                source_id="src-p", table_id="orders", col_name="dup_ref", attribute_name="dup_ref"
            )
        ],
    )
    uncited_prov, _ = detect_prose_schema_contradictions(
        [uncited_bk_concept], ont, [prof], prose_origin=False
    )
    assert "BK_UNIQUENESS_OR_LOCK" not in {
        c.check_id for items in uncited_prov.values() for c in items
    }
    cited_prov, _ = detect_prose_schema_contradictions(
        [uncited_bk_concept.model_copy(update={"source_citations": [exact_cit]})],
        ont,
        [prof],
        prose_origin=False,
    )
    assert "BK_UNIQUENESS_OR_LOCK" in {
        c.check_id for items in cited_prov.values() for c in items
    }


def test_atomic_post_pin_digest_and_views_surface_scan_and_contradictions(tmp_path: Path) -> None:
    # 1. Atomic XML packing never leaves unclosed <untrusted_document_evidence> tags.
    blocks = [
        RetrievedDocumentBlock(
            doc_id="doc-policy",
            filename="policy.md",
            page_number=1,
            block_id=f"blk-{i}",
            block_kind="paragraph",
            text_sanitized=("Clause wording for business concept provenance check. " * 12),
            score=1.0,
            page_content_sha256="2" * 64,
        )
        for i in range(6)
    ]
    packed = pack_post_pin_digest_atomic(
        ["Active Knowledge Pack: ops"],
        cross_cutting_blocks=blocks,
        max_chars=900,
    )
    assert len(packed) <= 900
    assert packed.count("<untrusted_document_evidence ") == packed.count("</untrusted_document_evidence>")
    assert not re.search(r"<untrusted_document_evidence[^>]*$", packed)

    digest = build_post_pin_projection_digest(
        pack_id="ops",
        pack_sha256="3" * 64,
        pinned_glossary=None,
        suggested_deltas=[],
        clarification_questions=[],
        cross_cutting_blocks=blocks[:2],
        max_chars=2500,
    )
    assert digest.count("<untrusted_document_evidence ") == digest.count("</untrusted_document_evidence>")

    # 2. build_vault_guided_view & get_ontology_concept_detail surface scan summary, telemetry, & contradictions.
    svc = _setup(tmp_path, pid="proj-views")
    try:
        manifest = DocumentScanPoolManifest(
            cache_key="4" * 64,
            table_guesses=[],
            doc_section_digests=["doc-policy:sec-1:Governance"],
            cluster_pools={"cluster_001": ["blk-0"]},
            global_policy_section_keys=["doc-policy:sec-1"],
            gating_counts={"ontology_resolved": 1, "llm_decode": 0},
            llm_calls_used=1,
            fallback_triggered=False,
        )
        svc.runtime_store.upsert_run_state(
            RunStateRecord(
                project_id="proj-views",
                run_id="run-s4-v",
                record_kind="document_scan_pool",
                seq=0,
                payload_json=manifest.model_dump_json(),
                updated_at="2026-01-01T00:00:00+00:00",
            )
        )
        svc.runtime_store.upsert_run_state(
            RunStateRecord(
                project_id="proj-views",
                run_id="run-s4-v",
                record_kind="run_state",
                seq=1,
                payload_json=RunStateResp(
                    run_id="run-s4-v",
                    project_id="proj-views",
                    step="step4",
                    status="HOLD_CHECKPOINTED",
                    phase="discovery_hold",
                    attempt=1,
                    budget_turns_used=3,
                    budget_tokens_used=1200,
                ).model_dump_json(),
                updated_at="2026-01-01T00:00:01+00:00",
            )
        )
        svc.runtime_store.append_run_event(
            "proj-views",
            RunStreamEvent(
                run_id="run-s4-v",
                step="step4",
                seq=1,
                event_type="STAGE_UPDATE",
                ts="2026-01-01T00:00:01+00:00",
                payload={
                    "phase": "phase_b_doc_enrichment",
                    "enrichment_retrieval_metrics": {"blocks_stripped_boilerplate": 3, "blocks_shrunk_pii": 1},
                    "enrichment_verification_metrics": {"citations_verified": 4, "citations_rejected_v4": 1},
                },
            ),
        )
        ckpt = RunCheckpointRecord(
            run_id="run-s4-v",
            step="step4",
            phase="discovery_hold",
            status="HOLD_CHECKPOINTED",
            last_seq=1,
            ontology_rev_id="genesis",
            sources_fingerprint="5" * 64,
            budget_turns_used=3,
            budget_tokens_used=1200,
            token_count_source="reported",
            resume_payload={"doc_browse_calls_used": 2},
        )
        svc.runtime_store.upsert_run_state(
            RunStateRecord(
                project_id="proj-views",
                run_id="run-s4-v",
                record_kind="run_checkpoint",
                seq=1,
                payload_json=ckpt.model_dump_json(),
                updated_at="2026-01-01T00:00:01+00:00",
            )
        )

        # Stage a candidate carrying ContradictionProvenance & review flag.
        contra = ContradictionProvenance(
            op_index=0,
            check_id="KEYLESS_VALUE_OBJECT_SPLIT",
            disposition="STAGED_HIGH_STRUCTURAL",
            table_id="orders",
            schema_fact="Table 'orders' columns ['ship_city', 'ship_zip'] lack PK/BK authority",
            prose_claim="Split shipping address into separate concept.",
        )
        cand = StagedCandidateSpec(
            candidate_id="cand-split-1",
            concept_uri="urn:ops:ShippingAddress",
            concept_name="ShippingAddress",
            status="QUARANTINED",
            review_flags=["PROSE_SCHEMA_CONTRADICTION"],
            contradictions=[contra],
            staged_ops=[
                AddConcept(
                    concept_uri="urn:ops:ShippingAddress",
                    concept_name="ShippingAddress",
                    description="Shipping split.",
                )
            ],
            grounding_path="PATH_B2",
            requires_confirmation=True,
        )
        cpayload = cand.model_dump(mode="json")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-views",
                required_lease_epoch=svc.project_service.get_project_view("proj-views").lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="cand-rev-1",
                        kind=ArtifactKind.STAGED_CANDIDATE,
                        key="cand-split-1",
                        content_sha256=sha256_jcs(cpayload),
                        payload=cpayload,
                        metadata=RevisionMetadata(actor="agent", reason="test contradiction"),
                    )
                ],
            )
        )

        gv = svc.get_guided_view("proj-views", "run-s4-v")
        assert gv.document_scan_summary is not None
        assert gv.document_scan_summary.global_policy_sections == ["doc-policy:sec-1"]
        assert gv.technical_drawer["doc_browse_calls_used"] == 2
        assert gv.technical_drawer["blocks_stripped_boilerplate"] == 3
        assert gv.technical_drawer["citations_verified"] == 4
        assert gv.technical_drawer["contradictions_count"] == 1

        detail = get_ontology_concept_detail(svc.project_service, "proj-views", "urn:ops:ShippingAddress")
        assert len(detail.contradictions) == 1
        assert detail.contradictions[0].check_id == "KEYLESS_VALUE_OBJECT_SPLIT"
    finally:
        svc.close()
