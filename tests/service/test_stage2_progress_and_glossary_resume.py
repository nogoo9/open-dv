"""Service & API tests for Stage 2 progress telemetry, checkpoints, Genesis commit, glossary patch, staged merge, and attribute recall."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any, Literal

import httpx

from opendv.agents import AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.api.server import create_app
from opendv.grounding.kernel import ProjectGraphASource
from opendv.models.events import DiscoveryProgressPayload, RunCheckpointRecord
from opendv.models.grounding import InferredValueProfile
from opendv.models.grounding_ext import (
    GlossaryCoverageStats,
    GlossaryPatchOp,
    GlossaryPatchProposal,
    GlossaryTermSpec,
    PinnedGlossaryRevision,
)
from opendv.models.grounding_spi import (
    RerankCandidateSummary,
    RerankColumnPacket,
    TableRerankAssignment,
    TableRerankResult,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    ConceptAttribute,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.ontology_deltas import AddAttribute, AddConcept, UpdateAttributeMetadata
from opendv.models.project import RevisionMetadata, StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.sources import ColumnShapeStats
from opendv.models.vault_ir import ArrayType, DecimalType, MapType
from opendv.models.wire_dtos_discovery import (
    GlossaryApproveReq,
    OntologyCommitReq,
    OntologyValidateReq,
    ProjectInitReq,
    RunStateResp,
    SourceAttachReq,
)
from opendv.service import OpenDVService
from opendv.service._glossary_store import save_pinned_glossary, save_staged_glossary_patch
from opendv.service.workflows._discovery_progress import Step4RunMetrics, emit_discovery_progress
from opendv.service.workflows._glossary_approval import approve_glossary
from opendv.service.workflows._grounding_reranker import AgentHarnessReranker
from opendv.service.workflows._run_adapters import (
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
    record_run_state,
)
from opendv.service.workflows._run_telemetry import load_latest_run_state
from opendv.service.workflows._staged_merge import merge_staged_candidates
from opendv.service.workflows._visibility_ontology import get_ontology_glossary
from tests.helpers import InMemoryKeyringBackend


def _setup_svc(tmp_path: Path, project_id: str = "proj-s2") -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )
    svc.init_project(
        ProjectInitReq(project_id=project_id, domain_namespace="test", domain_mode="glossary")
    )
    return svc


def _attr(name: str, *, bk: bool = False, desc: str | None = None) -> ConceptAttribute:
    return ConceptAttribute(
        name=name,
        logical_type="UTF8_STRING",
        sql_type_hint="VARCHAR",
        nullable=not bk,
        is_business_key=bk,
        is_pii=False,
        description=desc,
    )


def _cand_write(rev_id: str, cand: StagedCandidateSpec, reason: str) -> ArtifactWriteOp:
    payload = cand.model_dump(mode="json")
    return ArtifactWriteOp(
        revision_id=rev_id,
        kind=ArtifactKind.STAGED_CANDIDATE,
        key=cand.candidate_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=RevisionMetadata(actor="agent", reason=reason),
    )


class _RecordingRerankHarness:
    provider_name: Literal["agy"] = "agy"

    def __init__(self, *, token_source: str = "reported", tokens: int = 120) -> None:
        self.token_source = token_source
        self.tokens = tokens
        self.seen_sinks: list[RunEventSink | None] = []

    async def probe_readiness(self) -> Any:
        return None

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = scout_dispatcher
        self.seen_sinks.append(event_sink)
        out = TableRerankResult(
            assignments=[
                TableRerankAssignment(
                    column_name="acct_code",
                    table_id="crm:accounts",
                    selected_index=0,
                    abstain=False,
                    confidence=0.92,
                    rationale="Direct match to Account Code.",
                )
            ]
        )
        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="fake-model",
            text_output=out.model_dump_json(),
            structured_output=out.model_dump(mode="json"),
            turns_used=1,
            total_tokens=self.tokens,
            token_count_source=self.token_source,  # type: ignore[arg-type]
        )


def test_discovery_progress_pii_redaction_and_quotas(tmp_path: Path) -> None:
    svc = _setup_svc(tmp_path)
    sink = ServiceRunEventSink(svc.runtime_store, "proj-s2")
    run_id = "run-progress-1"

    # PII + forbidden jargon redaction + <= 50 recent_items + <= 8 KiB byte cap
    ok = emit_discovery_progress(
        sink,
        run_id,
        phase="phase_b_discovery",
        stage="Inspecting BKCC for alice@example.com 123-45-6789",
        item_kind="table",
        item_label="bob@corp.org 999-88-7777",
        completed=1,
        total=5,
        recent_items=[f"item_{i}_" + ("x" * 150) for i in range(60)],
    )
    assert ok is True
    events = svc.runtime_store.tail_run_events("proj-s2", run_id, since_seq=0).events
    assert len(events) == 1
    payload = DiscoveryProgressPayload.model_validate(events[0].payload)
    assert "alice@example.com" not in payload.stage
    assert "123-45-6789" not in payload.stage
    assert "BKCC" not in payload.stage
    assert "business field" in payload.stage
    assert "bob@corp.org" not in payload.item_label
    assert len(payload.recent_items) <= 50
    serialized = json.dumps(events[0].payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert len(serialized) <= 8192

    # 250-frame quota cap (1 already emitted; next 249 succeed, 251st returns False)
    for idx in range(2, 251):
        assert emit_discovery_progress(
            sink, run_id, phase="phase_b_grounding", stage=f"Step {idx}",
            item_kind="batch", item_label=f"b{idx}", completed=idx, total=250,
        )
    assert not emit_discovery_progress(
        sink, run_id, phase="phase_b_grounding", stage="Over cap",
        item_kind="batch", item_label="b251", completed=250, total=250,
    )


def test_agent_harness_reranker_sink_and_step4_metrics(tmp_path: Path) -> None:
    svc = _setup_svc(tmp_path)
    sink = ServiceRunEventSink(svc.runtime_store, "proj-s2")
    run_id = "run-rerank-1"
    metrics = Step4RunMetrics()
    assert metrics.token_count_source == "estimated"

    async def _charge(tokens: int, src: str) -> None:
        metrics.record_turn(tokens, src)  # type: ignore[arg-type]

    harness = _RecordingRerankHarness(token_source="reported", tokens=120)
    reranker = AgentHarnessReranker(
        harness,
        token_source_charge_fn=_charge,
        event_sink=sink,
        run_id=run_id,
    )
    pkt = RerankColumnPacket(
        column_name="acct_code", data_type="VARCHAR",
        table_id="crm:accounts", table_name="accounts",
        inferred_value_profile=InferredValueProfile(
            observed_sample_count=10, non_null_count=10, masked_count=0,
            declared_logical_type="UTF8_STRING", inferred_logical_type="UTF8_STRING",
            type_confidence=1.0,
            shape=ColumnShapeStats(
                profiled_non_null_count=10, distinct_ratio=1.0,
                observed_enum_values=[], pii_suppressed=False,
            ),
        ),
        candidates=[
            RerankCandidateSummary(
                index=0, label="Account Code", entry_kind="datatype_property",
                definition="Account identifier.", prior_score=0.85,
            )
        ],
    )
    res = asyncio.run(
        reranker("accounts", [pkt], anchor_labels=["Account"], steward_notes=[])
    )
    assert res.assignments[0].selected_index == 0
    assert harness.seen_sinks == [sink]
    assert metrics.turns_used == 1
    assert metrics.tokens_used == 120
    reported_src: str = metrics.token_count_source
    assert reported_src == "reported"

    ev_page = svc.runtime_store.tail_run_events("proj-s2", run_id, since_seq=0)
    assert any(
        e.event_type == "STAGE_UPDATE" and e.payload.get("phase") == "phase_b_reranking"
        for e in ev_page.events
    )

    metrics.record_turn(40, "estimated")
    assert metrics.turns_used == 2
    assert metrics.tokens_used == 160
    assert metrics.token_count_source == "estimated"


def test_checkpoint_turn_token_persistence_and_genesis_validate_commit(tmp_path: Path) -> None:
    svc = _setup_svc(tmp_path)
    run_id = "run-ckpt-1"
    ckpt_store = ServiceRunCheckpointStore(svc.runtime_store, "proj-s2")
    ckpt = RunCheckpointRecord(
        run_id=run_id,
        step="step4",
        phase="glossary_approval",
        status="HOLD_CHECKPOINTED",
        last_seq=3,
        ontology_rev_id=None,
        sources_fingerprint="f" * 64,
        pending_questions=[],
        budget_turns_used=4,
        budget_tokens_used=950,
        token_count_source="reported",
        resume_payload={"phase": "glossary_approval"},
    )
    ckpt_store.save_checkpoint(ckpt)
    loaded_ckpt = ckpt_store.load_checkpoint(run_id)
    assert loaded_ckpt is not None
    assert loaded_ckpt.budget_turns_used == 4
    assert loaded_ckpt.budget_tokens_used == 950
    assert loaded_ckpt.token_count_source == "reported"

    record_run_state(
        svc.runtime_store,
        "proj-s2",
        RunStateResp(
            run_id=run_id,
            project_id="proj-s2",
            step="step4",
            status="HOLD_CHECKPOINTED",
            phase="glossary_approval",
            attempt=1,
            budget_turns_used=4,
            budget_tokens_used=950,
            last_seq=3,
        ),
    )
    loaded_state = load_latest_run_state(svc.runtime_store, "proj-s2", run_id)
    assert loaded_state.budget_turns_used == 4
    assert loaded_state.budget_tokens_used == 950

    # Genesis v0.0.0 base_revision_id="genesis" validate & commit (when active_ontology_rev_id is None)
    snap = svc.get_project("proj-s2").settings_snapshot
    gen_view = svc.project_service.init_project(
        "proj-genesis",
        "test",
        snap,
        initial_artifacts=[],
    )
    assert gen_view.active_ontology_rev_id is None
    add_op = AddConcept(
        concept_uri="urn:opendv:test:Account",
        concept_name="Account",
        description="Customer account.",
        attributes=[_attr("acct_code", bk=True, desc="Primary account business code.")],
    )
    val = svc.validate_ontology(
        "proj-genesis",
        OntologyValidateReq(base_revision_id="genesis", operations=[add_op]),
    )
    assert val.valid is True
    assert val.proposed_bump.next_version == "0.1.0"

    rev = svc.commit_ontology(
        "proj-genesis",
        OntologyCommitReq(
            base_revision_id="genesis",
            operations=[add_op],
            waive_quarantine=True,
            rationale="Genesis commit for unit test verification.",
        ),
    )
    assert rev.ontology_version == "0.1.0"


def test_commit_gate_422_and_scalar_problem_details_context(tmp_path: Path) -> None:
    svc = _setup_svc(tmp_path)
    db_path = tmp_path / "ws" / "crm.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE accounts (acct_code TEXT PRIMARY KEY, unmapped_notes TEXT)"
        )
        conn.execute("INSERT INTO accounts VALUES ('A-1', 'first note')")
        conn.commit()
    attached = svc.attach_source(
        "proj-s2",
        SourceAttachReq(kind="sqlite", uri_or_filename="crm.sqlite"),
    )
    src_id = attached.source_id
    prof_env = svc.project_service.get_artifact(
        "proj-s2", kind=ArtifactKind.SOURCE_PROFILE, key=src_id
    )
    assert prof_env.payload is not None
    tbl_id = prof_env.payload["tables"][0]["table_id"]
    view = svc.project_service.get_project_view("proj-s2")
    assert view.active_ontology_rev_id is not None
    active_rev_id = view.active_ontology_rev_id

    add_op = AddConcept(
        concept_uri="urn:opendv:test:Account",
        concept_name="Account",
        description="Account.",
        attributes=[_attr("acct_code", bk=True)],
        table_bindings=[
            ConceptTableBinding(
                source_id=src_id,
                table_id=tbl_id,
                col_name="acct_code",
                attribute_name="acct_code",
            )
        ],
    )

    async def _post_commit() -> httpx.Response:
        app = create_app(svc)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.post(
                "/api/v1/projects/proj-s2/ontology/commit",
                json=OntologyCommitReq(
                    base_revision_id=active_rev_id,
                    operations=[add_op],
                    waive_quarantine=True,
                    rationale="Attempt commit with unmapped column present.",
                ).model_dump(mode="json"),
            )

    resp = asyncio.run(_post_commit())
    assert resp.status_code == 422
    body = resp.json()
    assert body["error_code"] == "ONT_EVO_CONTRACT_VIOLATION"
    ctx = body["context"]
    assert ctx["gate"] == "column_accountability"
    assert ctx["unmapped_count"] == 1
    assert all(isinstance(v, (str, int, float, bool)) or v is None for v in ctx.values())


def test_wave_n_glossary_patch_preview_approve_staged_merge_dismiss_and_recall(
    tmp_path: Path,
) -> None:
    svc = _setup_svc(tmp_path)
    ps = svc.project_service

    # 1) Wave N+1 glossary pending-patch filtering + draft_merged_preview_yaml + approve_patch
    base_yaml = (
        "version: 1\n"
        "terms:\n"
        "  account:\n"
        "    label: Account\n"
        "    definition: Customer financial account.\n"
        "    kind: entity\n"
    )
    base_sha = sha256_jcs({"yaml": base_yaml})
    pin_rev = save_pinned_glossary(
        ps,
        "proj-s2",
        PinnedGlossaryRevision(
            rev_key="v0001",
            glossary_sha256=base_sha,
            approved_by="steward",
            approved_at_utc="2026-12-01T00:00:00Z",
            yaml_text=base_yaml,
            term_count=1,
        ),
        parent_rev_id=None,
    )
    patch_op = GlossaryPatchOp(
        op="add_term",
        term_id="margin_call",
        term_spec=GlossaryTermSpec(
            label="Margin Call",
            definition="Collateral top-up demand.",
            kind="event",
        ),
    )
    patch_sha = sha256_jcs([patch_op.model_dump(mode="json")])
    save_staged_glossary_patch(
        ps, "proj-s2",
        GlossaryPatchProposal(
            patch_sha256=patch_sha,
            base_glossary_sha256=base_sha,
            approval_status="PENDING_STEWARD_APPROVAL",
            operations=[patch_op],
            coverage_preview=GlossaryCoverageStats(
                total_tables=1, total_columns=2,
                anchored_tables_pct=100.0, covered_columns_pct=100.0,
                high_conf_fks_wired=0, composite_fks_wired=0,
                self_hierarchies_wired=0, ap12_tables_detected=0,
            ),
        ),
        metadata=RevisionMetadata(actor="agent", reason="wave 2 patch", base_revision_id=pin_rev),
    )

    g_pending = get_ontology_glossary(ps, "proj-s2")
    assert g_pending.status == "DRAFT_PENDING"
    assert g_pending.draft_kind == "patch"
    assert g_pending.draft_approval_status == "PENDING_STEWARD_APPROVAL"
    assert g_pending.draft_merged_preview_yaml is not None
    assert "margin_call" in g_pending.draft_merged_preview_yaml

    edited_preview = g_pending.draft_merged_preview_yaml.replace(
        "Collateral top-up demand.",
        "Edited steward definition for collateral demand.",
    )
    pinned_v2, _ = approve_glossary(
        ps,
        svc.runtime_store,
        "proj-s2",
        GlossaryApproveReq(
            expected_draft_sha256=patch_sha,
            approved_by="steward",
            approve_patch=True,
            draft_yaml=edited_preview,
        ),
    )
    assert "Edited steward definition" in pinned_v2.yaml_text

    # Pending-patch filter hides APPROVED patch after approval
    g_after = get_ontology_glossary(ps, "proj-s2")
    assert g_after.status == "ACTIVE"
    assert g_after.draft_kind is None
    assert g_after.draft_merged_preview_yaml is None

    # 2) layer="all" staged aggregation without duplicate URIs + DISMISSED retirement
    base_ont_rev = ps.get_project_view("proj-s2").active_ontology_rev_id
    assert base_ont_rev is not None
    commit_rev = svc.commit_ontology(
        "proj-s2",
        OntologyCommitReq(
            base_revision_id=base_ont_rev,
            operations=[
                AddConcept(
                    concept_uri="urn:opendv:test:Account",
                    concept_name="Account",
                    description="Committed account concept.",
                    attributes=[
                        _attr(
                            "risk_weight",
                            desc="Basel standardized credit risk weight factor.",
                        )
                    ],
                )
            ],
            waive_quarantine=True,
            rationale="Commit Account for Wave N+1 recall and merge tests.",
        ),
    )
    view = ps.get_project_view("proj-s2")
    cand_update = StagedCandidateSpec(
        candidate_id="cand-acct-attr",
        concept_name="Account",
        concept_uri="urn:opendv:test:Account",
        grounding_path="PATH_A2",
        status="QUARANTINED",
        staged_ops=[
            AddAttribute(
                concept_uri="urn:opendv:test:Account",
                attribute=_attr("status_code"),
            )
        ],
    )
    cand_dismiss = StagedCandidateSpec(
        candidate_id="cand-facility-dismiss",
        concept_name="Facility",
        concept_uri="urn:opendv:test:Facility",
        grounding_path="PATH_B2",
        status="QUARANTINED",
        staged_ops=[
            AddConcept(
                concept_uri="urn:opendv:test:Facility",
                concept_name="Facility",
                description="Credit facility candidate.",
            )
        ],
    )
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="proj-s2",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                _cand_write("rev-cand-1", cand_update, "stage attr"),
                _cand_write("rev-cand-2", cand_dismiss, "stage facility"),
            ],
        )
    )

    page_all = svc.list_ontology_concepts("proj-s2", layer="all")
    uris = [item.concept_uri for item in page_all.items]
    assert uris.count("urn:opendv:test:Account") == 1
    assert "urn:opendv:test:Facility" in uris
    acct_item = next(i for i in page_all.items if i.concept_uri == "urn:opendv:test:Account")
    assert acct_item.layer == "committed"
    assert acct_item.has_staged_updates is True
    assert acct_item.attr_count == 2

    # Retire cand-facility-dismiss via dismissed_proposal_ids
    svc.commit_ontology(
        "proj-s2",
        OntologyCommitReq(
            base_revision_id=commit_rev.revision_id,
            operations=[],
            dismissed_proposal_ids=["cand-facility-dismiss"],
            rationale="Dismiss unwanted Facility candidate.",
        ),
    )
    dismissed_env = ps.get_artifact("proj-s2", kind=ArtifactKind.STAGED_CANDIDATE, key="cand-facility-dismiss")
    assert dismissed_env.payload is not None
    assert dismissed_env.payload["status"] == "DISMISSED"

    page_after_dismiss = svc.list_ontology_concepts("proj-s2", layer="all")
    assert [i.concept_uri for i in page_after_dismiss.items] == ["urn:opendv:test:Account"]

    ont_committed = GraphAOntology.model_validate(
        ps.get_artifact(
            "proj-s2", revision_id=ps.get_project_view("proj-s2").active_ontology_rev_id or ""
        ).payload
    )
    merged = merge_staged_candidates(ps, "proj-s2", ont_committed)
    assert [c.concept_uri for c in merged.concepts] == ["urn:opendv:test:Account"]

    # 3) ConceptAttribute.description Wave N+1 recall via ProjectGraphASource._index_ontology()
    src = ProjectGraphASource(ont_committed)
    hits = src.recall_by_text("Basel standardized credit risk weight factor")
    assert any(h.entry_id == "urn:opendv:test:Account#risk_weight" for h in hits)


def test_concept_detail_formats_portable_logical_type_variants_as_str(tmp_path: Path) -> None:
    """Regression: DecimalType/ArrayType/MapType in AddAttribute & UpdateAttributeMetadata must emit str ConceptAttrSpec.logical_type."""
    svc = _setup_svc(tmp_path, project_id="proj-ltype")
    view = svc.project_service.get_project_view("proj-ltype")
    uri = "urn:opendv:test:13fHolding"
    cand = StagedCandidateSpec(
        candidate_id="cand-holding-dec",
        concept_name="13fHolding",
        concept_uri=uri,
        grounding_path="PATH_A2",
        status="QUARANTINED",
        staged_ops=[
            AddConcept(
                concept_uri=uri,
                concept_name="13fHolding",
                description="Holding position",
                attributes=[
                    ConceptAttribute(
                        name="committed_mv",
                        logical_type=DecimalType(precision=18, scale=4),
                        sql_type_hint="DECIMAL(18,4)",
                        nullable=False,
                        is_business_key=False,
                        is_pii=False,
                    )
                ],
            ),
            AddAttribute(
                concept_uri=uri,
                attribute=ConceptAttribute(
                    name="market_value_usd",
                    logical_type=DecimalType(precision=38, scale=10),
                    sql_type_hint="REAL",
                    nullable=False,
                    is_business_key=False,
                    is_pii=False,
                ),
            ),
            UpdateAttributeMetadata(
                concept_uri=uri,
                attribute_name="market_value_usd",
                logical_type=DecimalType(precision=38, scale=10),
            ),
            AddAttribute(
                concept_uri=uri,
                attribute=ConceptAttribute(
                    name="tags_list",
                    logical_type=ArrayType(element_type="UTF8_STRING"),
                    sql_type_hint="TEXT",
                    nullable=True,
                    is_business_key=False,
                    is_pii=False,
                ),
            ),
            AddAttribute(
                concept_uri=uri,
                attribute=ConceptAttribute(
                    name="weights_map",
                    logical_type=MapType(
                        key_type="UTF8_STRING",
                        value_type=DecimalType(precision=10, scale=4),
                    ),
                    sql_type_hint="JSON",
                    nullable=True,
                    is_business_key=False,
                    is_pii=False,
                ),
            ),
        ],
    )
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-ltype",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[_cand_write("rev-ltype-1", cand, "stage decimal/array/map attrs")],
        )
    )

    detail = svc.get_ontology_concept_detail("proj-ltype", uri)
    by_name = {a.name: a.logical_type for a in detail.attributes}
    assert all(isinstance(v, str) for v in by_name.values())
    assert by_name["committed_mv"] == "DECIMAL(18,4)"
    assert by_name["market_value_usd"] == "DECIMAL(38,10)"
    assert by_name["tags_list"] == "ARRAY<UTF8_STRING>"
    assert by_name["weights_map"] == "MAP<UTF8_STRING, DECIMAL(10,4)>"

    dumped = detail.model_dump(mode="json")
    assert dumped["attributes"][1]["logical_type"] == "DECIMAL(38,10)"
    assert isinstance(dumped["attributes"][1]["logical_type"], str)
