"""Phase 4 tests: Phase-A glossary bootstrap, Steward Gate, Step 4-5 resume, and MCP."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from opendv.agents import AgentTurnRequest, AgentTurnResult
from opendv.agents.ports import RunEventSink, ScoutToolDispatcher
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryDraftBundle,
    GlossaryPatchProposal,
    PinnedGlossaryRevision,
    RawDescriptionEntry,
    SidecarMatchReport,
)
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapTermItem,
    GlossaryBootstrapPacketBundle,
)
from opendv.models.grounding_spi import TableRerankAssignment, TableRerankResult
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.ontology_deltas import AddConcept
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.sources import ColumnProfile, ConnectorConfigPayload, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import (
    ClientAdditiveOp,
    GlossaryApproveReq,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
    HoldAnswersReq,
    OntologyCommitReq,
    OntologyConstructReq,
    OntologyValidateReq,
    ProjectInitReq,
)
from opendv.service._mcp_grounding_tool import coord_ground_columns
from opendv.service._mcp_scout_tools import scout_inspect_table_cluster
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service._glossary_store import (
    get_latest_pinned_glossary,
    get_staged_glossary_draft,
    list_pinned_glossary_envelopes,
    save_catalog_descriptions,
    save_pinned_glossary,
)
from opendv.service.app_service import OpenDVService
from opendv.service.settings_store import SettingsStore
from opendv.service.workflows._discovery_source_ops import commit_source_mutation
from opendv.service.workflows._discovery_run_ctx import (
    _select_pk_fk_first_columns,
    build_post_pin_projection_digest,
)
from opendv.service.workflows._glossary_approval import preview_glossary_coverage
from opendv.service.workflows._glossary_bootstrap import bootstrap_glossary_phase_a
from opendv.service.workflows._glossary_packets import build_bootstrap_packets


def _sha_dict(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _col(
    name: str,
    sql_type: str = "VARCHAR(64)",
    *,
    is_pk: bool = False,
    nullable: bool = False,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=nullable,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0,
        distinct_count_est=10,
        sample_values=["VAL_1", "VAL_2"],
    )


def _table(
    table_id: str,
    table_name: str,
    cols: list[ColumnProfile],
    *,
    cluster_id: str | None = "cluster_00",
    pk: list[str] | None = None,
) -> TableProfile:
    _ = pk
    return TableProfile(
        table_id=table_id,
        table_name=table_name,
        cluster_id=cluster_id,
        row_count_est=50,
        columns=cols,
    )


class _FakeGlossaryAndStep4Harness:
    """Deterministic fake AgentHarnessPort covering Phase A, repair/budget, Phase B, and Step 4."""

    provider_name = "agy"

    def __init__(
        self,
        *,
        fail_first_bootstrap_validation: bool = False,
        exhaust_after_first_shard: bool = False,
        emit_created_at_term: bool = False,
        emit_only_audit_terms: bool = False,
    ) -> None:
        self.fail_first_bootstrap_validation = fail_first_bootstrap_validation
        self.exhaust_after_first_shard = exhaust_after_first_shard
        self.emit_created_at_term = emit_created_at_term
        self.emit_only_audit_terms = emit_only_audit_terms
        self.seen_prompts: list[str] = []
        self.rerank_calls = 0
        self.bootstrap_calls_by_shard: dict[str, int] = {}

    async def probe_readiness(self) -> Any:
        raise NotImplementedError

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: RunEventSink | None = None,
        scout_dispatcher: ScoutToolDispatcher | None = None,
    ) -> AgentTurnResult:
        _ = (event_sink, scout_dispatcher)
        self.seen_prompts.append(request.prompt)

        if request.agent_id == "glossary-bootstrapper":
            shard_id = request.cluster_id or "shard_0"
            self.bootstrap_calls_by_shard[shard_id] = (
                self.bootstrap_calls_by_shard.get(shard_id, 0) + 1
            )
            call_no = self.bootstrap_calls_by_shard[shard_id]
            if self.fail_first_bootstrap_validation and call_no == 1 and shard_id.endswith("_s1"):
                return AgentTurnResult(
                    agent_id=request.agent_id,
                    provider="agy",
                    model_id="fake-model",
                    structured_output={"bad": "schema"},
                    text_output="",
                    turns_used=1,
                )
            if self.emit_only_audit_terms:
                return AgentTurnResult(
                    agent_id=request.agent_id,
                    provider="agy",
                    model_id="fake-model",
                    structured_output=BootstrapDraftOutput(
                        terms=[
                            BootstrapTermItem(
                                term_id="created_at",
                                label="Created At",
                                definition="Audit timestamp.",
                                kind="temporal",
                            )
                        ]
                    ),
                    text_output="",
                    turns_used=1,
                )
            if request.metadata.get("mode") == "additive_patch":
                return AgentTurnResult(
                    agent_id=request.agent_id,
                    provider="agy",
                    model_id="fake-model",
                    structured_output={
                        "patch_sha256": "0" * 64,
                        "base_glossary_sha256": "0" * 64,
                        "approval_status": "PENDING_STEWARD_APPROVAL",
                        "operations": [
                            {
                                "op": "add_term",
                                "term_id": "port_code",
                                "term_spec": {
                                    "label": "Port Code",
                                    "definition": "UN/LOCODE port identifier.",
                                    "kind": "code",
                                    "domain_entity": "shipment",
                                },
                            }
                        ],
                        "coverage_preview": {
                            "total_tables": 1,
                            "total_columns": 1,
                            "anchored_tables_pct": 100.0,
                            "covered_columns_pct": 100.0,
                            "high_conf_fks_wired": 0,
                            "composite_fks_wired": 0,
                            "self_hierarchies_wired": 0,
                            "ap12_tables_detected": 0,
                        },
                    },
                    text_output="",
                    turns_used=1,
                )

            terms = [
                BootstrapTermItem(
                    term_id="shipment",
                    label="Shipment",
                    definition="Commercial freight movement tracked from origin to destination.",
                    aliases=["shipment_id", "freight_shipment"],
                    kind="entity",
                ),
                BootstrapTermItem(
                    term_id="carrier_code",
                    label="Carrier Code",
                    definition="SCAC code identifying logistics carrier.",
                    aliases=["scac_code", "carrier_cd"],
                    kind="code",
                    domain_entity="shipment",
                ),
            ]
            if self.emit_created_at_term:
                terms.append(
                    BootstrapTermItem(
                        term_id="created_at",
                        label="Created At",
                        definition="Technical audit timestamp.",
                        aliases=["created_at"],
                        kind="temporal",
                    )
                )
            tokens_reported = (
                1_000_000 if self.exhaust_after_first_shard and shard_id.endswith("_s1") else 0
            )
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="fake-model",
                structured_output=BootstrapDraftOutput(terms=terms),
                text_output="",
                turns_used=1,
                total_tokens=tokens_reported,
            )

        if request.step == "step4" and request.output_schema is TableRerankResult:
            self.rerank_calls += 1
            assignments: list[TableRerankAssignment] = []
            json_lines = [ln for ln in request.prompt.splitlines() if ln.strip().startswith("{")]
            if json_lines:
                payload = json.loads(json_lines[0])
                for col_item in payload.get("columns", []):
                    assignments.append(
                        TableRerankAssignment(
                            column_name=col_item["column_name"],
                            table_id=col_item.get("table_id") or "t_ship",
                            signature_id=col_item.get("signature_id"),
                            selected_index=None,
                            abstain=True,
                            confidence=0.0,
                            rationale="Deterministic rerank abstain in mock",
                        )
                    )
            else:
                seen_cols: list[str] = []
                for cname in re.findall(r'"column_name"\s*:\s*"([^"]+)"', request.prompt):
                    if cname not in seen_cols:
                        seen_cols.append(cname)
                assignments = [
                    TableRerankAssignment(
                        column_name=cname,
                        table_id="t_ship",
                        selected_index=None,
                        abstain=True,
                        confidence=0.0,
                        rationale="Deterministic rerank abstain in mock",
                    )
                    for cname in seen_cols
                ]
            return AgentTurnResult(
                agent_id=request.agent_id,
                provider="agy",
                model_id="fake-model",
                structured_output=TableRerankResult(assignments=assignments),
                text_output="",
                turns_used=1,
            )

        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="fake-model",
            structured_output={
                "proposed_ops": [
                    {
                        "op_type": "AddConcept",
                        "concept_uri": "urn:opendv:glossary:shipment",
                        "concept_name": "Shipment",
                        "description": "Freight shipment entity.",
                        "key_authority_tier": "TIER_2_ENTERPRISE_SOR",
                        "rationale": "Bootstrap confirmed Shipment entity.",
                    }
                ],
                "clarification_questions": [],
                "staged_candidate_ids": [],
                "summary": "Proposed Shipment from pinned glossary.",
            },
            text_output="",
            turns_used=1,
        )


def _setup_app_and_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: _FakeGlossaryAndStep4Harness,
    *,
    domain_mode: str = "glossary",
    tables: list[TableProfile] | None = None,
) -> tuple[OpenDVService, str]:
    from opendv.models.project import TrustedWorkspaceSpec, WorkspaceSettings

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "home"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    monkeypatch.chdir(ws)

    settings_store = SettingsStore(user_state_dir=state_dir)
    settings_store.save_settings(
        WorkspaceSettings(
            harness_provider="agy",
            trusted_workspaces=[
                TrustedWorkspaceSpec(
                    workspace_root=str(ws.resolve()),
                    agent_pack_sha256="0" * 64,
                    trusted_at="2026-11-28T00:00:00Z",
                )
            ],
        )
    )
    app = OpenDVService(ws, state_dir=state_dir, harness=harness)
    proj = app.init_project(
        ProjectInitReq(
            project_id="fleet-proj",
            domain_namespace="logistics",
            domain_mode=domain_mode,  # type: ignore[arg-type]
        )
    )
    t_list = tables or [
        _table(
            "t_ship",
            "shipments",
            [
                _col("shipment_id", is_pk=True),
                _col("carrier_code"),
                _col("created_at", "TIMESTAMP"),
            ],
            pk=["shipment_id"],
        )
    ]
    prof = SourceProfile(
        source_id="src_fleet",
        schema_fingerprint=_sha_dict([t.table_name for t in t_list]),
        table_count=len(t_list),
        tables=t_list,
    )
    commit_source_mutation(
        app.project_service,
        project_id=proj.project_id,
        source_id="src_fleet",
        kind="csv",
        uri_or_filename="mem://fleet.csv",
        binary_sha256="a" * 64,
        cfg=ConnectorConfigPayload(
            adapter_id="csv", display_name="csv", uri_or_path="mem://fleet.csv", options={}
        ),
        status="READY_OFFLINE",
        profile=prof,
        doc_map=None,
        tables_index=[],
        approved_scan_pages=[],
        req_wave_id=None,
        reason="test_setup",
    )
    return app, proj.project_id


def test_cluster_sharding_audit_pruning_and_empty_shard_guard(tmp_path: Path) -> None:
    """Cluster >40 tables splits deterministically and strips Row-10 audit columns."""
    many_tables = [
        _table(
            f"t_{i:03d}",
            f"table_{i:03d}",
            [_col("shipment_id", is_pk=True), _col("created_at", "TIMESTAMP")],
            cluster_id="cluster_00",
        )
        for i in range(45)
    ]
    bundle = build_bootstrap_packets(many_tables, mode="cold_start")
    assert len(bundle.shards) == 2
    assert bundle.shards[0].shard_id.endswith("_s1")
    assert bundle.shards[1].shard_id.endswith("_s2")
    assert bundle.shards[0].total_shards == 2
    # Row-10 audit column `created_at` stripped pre-LLM
    all_sig_cols = [
        name
        for pkt in bundle.shards
        for sig in pkt.deduplicated_signatures
        for name in sig.sample_col_names
    ]
    assert "created_at" not in all_sig_cols
    assert "shipment_id" in all_sig_cols

    # Empty shard-bundle guard must fail closed
    empty_bundle = GlossaryBootstrapPacketBundle(
        packet_bundle_sha256="0" * 64,
        shards=[],
    )
    empty_app = OpenDVService(tmp_path / "empty_ws", state_dir=tmp_path / "empty_home")
    empty_app.init_project(
        ProjectInitReq(
            project_id="empty-shard-p", domain_namespace="logistics", domain_mode="glossary"
        )
    )
    ps = empty_app.project_service
    with pytest.raises(OpenDVError) as exc_info:
        import asyncio

        asyncio.run(
            bootstrap_glossary_phase_a(
                ps,
                "empty-shard-p",
                harness=_FakeGlossaryAndStep4Harness(),
                packets=empty_bundle,
                table_profiles=many_tables[:1],
                source_profiles=[],
            )
        )
    assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_bootstrap_repair_partial_checkpoint_resume_and_symbolic_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repair loop, partial-shard UNCERTIFIED_DRAFT resume, post-LLM audit strip, zero-LLM preview."""
    many_tables = [
        _table(
            f"t_{i:03d}",
            f"table_{i:03d}",
            [_col("shipment_id", is_pk=True), _col("carrier_code"), _col("created_at")],
            cluster_id="cluster_00",
        )
        for i in range(45)
    ]
    harness = _FakeGlossaryAndStep4Harness(
        fail_first_bootstrap_validation=True,
        exhaust_after_first_shard=True,
        emit_created_at_term=True,
    )
    app, pid = _setup_app_and_project(tmp_path, monkeypatch, harness, tables=many_tables)

    with pytest.raises(OpenDVError) as exc_info:
        await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="cold_start"))
    assert exc_info.value.error_code == ErrorCode.UNCERTIFIED_DRAFT

    # Shard 1 completed (2 calls due to repair retry), shard 2 deferred at budget ceiling
    assert harness.bootstrap_calls_by_shard["cluster_00_s1"] == 2
    assert harness.bootstrap_calls_by_shard.get("cluster_00_s2", 0) == 0

    # Resume must skip already completed shard 1 and only invoke shard 2
    draft = await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="cold_start"))
    assert isinstance(draft, GlossaryDraftBundle)
    assert draft.approval_status == "PENDING_STEWARD_APPROVAL"
    assert harness.bootstrap_calls_by_shard["cluster_00_s1"] == 2
    assert harness.bootstrap_calls_by_shard["cluster_00_s2"] == 1
    # Post-LLM pruning stripped hallucinated created_at term
    assert "created_at:" not in draft.draft_glossary_yaml
    assert "shipment:" in draft.draft_glossary_yaml

    # Zero-LLM symbolic preview creates 0 grounding receipts
    before_receipts = len(
        app.project_service.list_artifacts(pid, kind=ArtifactKind.GROUNDING_RECEIPT).items
    )
    stats = preview_glossary_coverage(draft.draft_glossary_yaml, many_tables[:5])
    after_receipts = len(
        app.project_service.list_artifacts(pid, kind=ArtifactKind.GROUNDING_RECEIPT).items
    )
    assert stats.total_tables == 5
    assert stats.anchored_tables_pct >= 0.0
    assert before_receipts == after_receipts


@pytest.mark.asyncio
async def test_steward_gate_hold_resume_agy_parity_and_commit_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 4 Phase-A hold blocks answer_hold/commit, then approve resumes Phase B + agy digest."""
    harness = _FakeGlossaryAndStep4Harness()
    app, pid = _setup_app_and_project(tmp_path, monkeypatch, harness)

    hold_state = await app.discovery.start_ontology_construction(
        pid, OntologyConstructReq(discovery_mode="incremental_new")
    )
    assert hold_state.status == "HOLD_CHECKPOINTED"
    assert hold_state.phase == "glossary_approval"

    # answer_hold must fail on glossary_approval holds
    with pytest.raises(OpenDVError) as ans_err:
        await app.discovery.answer_ontology_hold(
            pid, hold_state.run_id, HoldAnswersReq(answers={"q1": "yes"})
        )
    assert ans_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # Step 5 commit blocked while Step 4 is HOLD_CHECKPOINTED
    base_rev = app.project_service.get_project_view(pid).active_ontology_rev_id or "rev-0001"
    with pytest.raises(OpenDVError) as hold_commit_err:
        app.discovery.commit_ontology(
            pid,
            OntologyCommitReq(
                base_revision_id=base_rev,
                yaml_text=None,
                operations=[
                    AddConcept(
                        op_type="AddConcept",
                        concept_uri="urn:opendv:glossary:x",
                        concept_name="X",
                        description="X def",
                        key_authority_tier="TIER_2_ENTERPRISE_SOR",
                        rationale="test",
                    )
                ],
                rationale="try while hold",
            ),
        )
    assert hold_commit_err.value.error_code == ErrorCode.HOLD_CHECKPOINTED

    draft = get_staged_glossary_draft(app.project_service, pid)
    assert draft is not None

    # Fail-closed on invalid YAML edit: HOLD remains intact
    with pytest.raises(OpenDVError) as bad_yaml_err:
        app.discovery.approve_glossary(
            pid,
            GlossaryApproveReq(
                draft_yaml="terms: {}",
                expected_draft_sha256=draft.draft_sha256,
                approved_by="alice",
            ),
        )
    assert bad_yaml_err.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # Valid approval pins v0001 and returns paused_run_id; resume completes Step 4
    pin, paused_run_id = app.discovery.approve_glossary(
        pid,
        GlossaryApproveReq(
            expected_draft_sha256=draft.draft_sha256,
            approved_by="alice",
        ),
    )
    assert pin.rev_key == "v0001"
    assert pin.provenance == "local_steward_pinned"
    assert paused_run_id == hold_state.run_id

    resumed = await app.discovery.resume_glossary_approved_run(pid, paused_run_id)
    assert resumed.status == "COMPLETED"

    # agy parity helpers: Post-Pin Projection Digest & PK/FK-first bounded column slice
    digest = build_post_pin_projection_digest(
        pinned_glossary=pin,
        suggested_deltas=[],
        clarification_questions=[],
        pack_id="glossary",
        pack_sha256=pin.glossary_sha256,
    )
    assert "v0001" in digest
    selected_cols, overflow = _select_pk_fk_first_columns(
        [_col("z_nonkey"), _col("a_pk", is_pk=True), _col("b_nonkey")],
        {"b_nonkey"},
        max_cols=1,
    )
    assert [(c.col_name, tag) for c, tag in selected_cols] == [
        ("a_pk", "(PK)"),
        ("b_nonkey", "(FK)"),
    ]
    assert overflow == 1

    # Audit events emitted cleanly without inventing ErrorCode values
    audit_rows = app.project_service.list_artifacts(
        pid, kind=ArtifactKind.AUDIT_LOG, include_payload=True
    ).items
    event_types = {(r.payload or {}).get("event_type") for r in audit_rows}
    assert "GLOSSARY_DRAFT_GENERATED" in event_types
    assert "GLOSSARY_PINNED" in event_types


@pytest.mark.asyncio
async def test_reject_wave2_patch_8mib_cap_and_imported_unverified_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject feedback propagates, Wave-2 patch pins v0002, imported_unverified requires confirm."""
    harness = _FakeGlossaryAndStep4Harness()
    app, pid = _setup_app_and_project(tmp_path, monkeypatch, harness)

    draft = await app.discovery.bootstrap_glossary(pid)
    assert isinstance(draft, GlossaryDraftBundle)
    rejected = app.discovery.reject_glossary(
        pid,
        GlossaryRejectReq(
            expected_draft_sha256=draft.draft_sha256,
            feedback="Add SCAC carrier domain context.",
        ),
    )
    assert rejected.approval_status == "REJECTED"

    draft2 = await app.discovery.bootstrap_glossary(pid)
    assert isinstance(draft2, GlossaryDraftBundle)
    assert any("Add SCAC carrier domain context." in p for p in harness.seen_prompts)

    # Oversized > 8 MiB draft YAML rejected deterministically (before approving draft2)
    with pytest.raises(OpenDVError) as big_err:
        app.discovery.approve_glossary(
            pid,
            GlossaryApproveReq(
                draft_yaml="x" * (8 * 1024 * 1024 + 8),
                expected_draft_sha256=draft2.draft_sha256,
                approved_by="steward1",
            ),
        )
    assert big_err.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    pin1, _ = app.discovery.approve_glossary(
        pid,
        GlossaryApproveReq(expected_draft_sha256=draft2.draft_sha256, approved_by="steward1"),
    )
    assert pin1.rev_key == "v0001"

    # Wave-2 additive patch -> v0002
    patch = await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="additive_patch"))
    assert isinstance(patch, GlossaryPatchProposal)
    pin2, _ = app.discovery.approve_glossary(
        pid,
        GlossaryApproveReq(
            approve_patch=True,
            expected_draft_sha256=patch.patch_sha256,
            approved_by="steward1",
        ),
    )
    assert pin2.rev_key == "v0002"
    assert pin2.parent_sha256 == pin1.glossary_sha256

    # Imported unverified pin blocks validate/commit until confirm_imported_glossary runs
    imp_yaml = "version: 1\nterms:\n  shipment:\n    label: Shipment\n    definition: Imported.\n"
    imp_sha = hashlib.sha256(imp_yaml.encode("utf-8")).hexdigest()
    imp_pin = PinnedGlossaryRevision(
        rev_key="v0003",
        glossary_sha256=imp_sha,
        parent_sha256=pin2.glossary_sha256,
        approved_by="exporter",
        approved_at_utc="2026-11-28T00:00:00Z",
        provenance="imported_unverified",
        yaml_text=imp_yaml,
        term_count=1,
    )
    existing_pins = list_pinned_glossary_envelopes(app.project_service, pid)
    save_pinned_glossary(
        app.project_service,
        pid,
        imp_pin,
        parent_rev_id=existing_pins[-1].revision_id if existing_pins else None,
        metadata=RevisionMetadata(actor="human", reason="import"),
    )

    base_rev = app.project_service.get_project_view(pid).active_ontology_rev_id or "rev-0001"
    with pytest.raises(OpenDVError) as imp_block:
        app.discovery.commit_ontology(
            pid,
            OntologyCommitReq(
                base_revision_id=base_rev,
                yaml_text=None,
                operations=[
                    AddConcept(
                        op_type="AddConcept",
                        concept_uri="urn:opendv:glossary:shipment",
                        concept_name="Shipment",
                        description="Freight.",
                        key_authority_tier="TIER_2_ENTERPRISE_SOR",
                        rationale="test",
                    )
                ],
                rationale="commit unconfirmed",
            ),
        )
    assert imp_block.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    confirmed = app.discovery.confirm_imported_glossary(
        pid,
        GlossaryConfirmReq(expected_glossary_sha256=imp_sha, confirmed_by="steward2"),
    )
    assert confirmed.rev_key == "v0004"
    assert confirmed.provenance == "local_steward_pinned"
    latest = get_latest_pinned_glossary(app.project_service, pid)
    assert latest is not None and latest.rev_key == "v0004"

    # Draft glossary mapping on candidate rejected cleanly in commit gate
    with pytest.raises(OpenDVError) as draft_map_err:
        app.discovery.commit_ontology(
            pid,
            OntologyCommitReq(
                base_revision_id=base_rev,
                yaml_text=None,
                operations=[
                    AddConcept(
                        op_type="AddConcept",
                        concept_uri="urn:opendv:glossary:shipment",
                        concept_name="Shipment",
                        description="Freight.",
                        key_authority_tier="TIER_2_ENTERPRISE_SOR",
                        external_mappings=[
                            ExternalMapping(
                                reference_pack_id="draft_glossary",
                                reference_pack_sha256="0" * 64,
                                standard_uri="urn:opendv:glossary:shipment",
                                mapping_type="skos:exactMatch",
                                confidence=Decimal("0.8"),
                            )
                        ],
                        rationale="test draft block",
                    )
                ],
                rationale="draft mapping",
            ),
        )
    assert draft_map_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION


def test_mcp_cursor_pagination_snapshot_cache_and_cluster_shard_resp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """coord_ground_columns cursor + cache & scout_inspect_table_cluster ClusterContextShardResp."""
    ws = tmp_path / "mcp_ws"
    ws.mkdir(parents=True, exist_ok=True)
    home_dir = tmp_path / "mcp_home"
    monkeypatch.setenv("OPENDV_HOME", str(home_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    app = OpenDVService(ws, state_dir=home_dir)
    app.init_project(
        ProjectInitReq(project_id="p-mcp", domain_namespace="logistics", domain_mode="glossary")
    )
    ps = app.project_service
    rt = app.runtime_store
    tables = [
        _table(
            f"t_{i}",
            f"tbl_{i}",
            [_col("shipment_id", is_pk=True), _col("carrier_code")],
            cluster_id="cluster_00" if i < 2 else "cluster_01",
        )
        for i in range(4)
    ]
    prof = SourceProfile(
        source_id="src_1",
        schema_fingerprint="f" * 64,
        table_count=len(tables),
        tables=tables,
    )
    commit_source_mutation(
        ps,
        project_id="p-mcp",
        source_id="src_1",
        kind="csv",
        uri_or_filename="mem://mcp.csv",
        binary_sha256="b" * 64,
        cfg=ConnectorConfigPayload(
            adapter_id="csv", display_name="csv", uri_or_path="mem://mcp.csv", options={}
        ),
        status="READY_OFFLINE",
        profile=prof,
        doc_map=None,
        tables_index=[],
        approved_scan_pages=[],
        req_wave_id=None,
        reason="test_mcp",
    )
    # Save DF-cleaned/raw CatalogDescriptionBundle and containment overlaps (1 kept, 1 suppressed)
    cat = CatalogDescriptionBundle(
        bundle_sha256="c" * 64,
        entries=[
            RawDescriptionEntry(
                source_id="src_1",
                table_id="t_0",
                column_name="carrier_code",
                raw_text="Carrier SCAC code contact ops@carrier.example",
                origin="sidecar_csv",
                origin_locator="dict.csv:2",
                pii_spans_stripped=1,
            )
        ],
        sidecar_report=SidecarMatchReport(matched_columns=1, unmatched_total=0),
    )
    save_catalog_descriptions(
        ps,
        "p-mcp",
        "src_1",
        cat,
        metadata=RevisionMetadata(actor="human", reason="test_cat"),
    )
    pin_yaml = (
        "version: 1\nterms:\n  shipment:\n    label: Shipment\n    definition: Freight.\n"
        "  carrier_code:\n    label: Carrier Code\n    definition: SCAC code.\n    kind: code\n"
    )
    save_pinned_glossary(
        ps,
        "p-mcp",
        PinnedGlossaryRevision(
            rev_key="v0001",
            glossary_sha256=hashlib.sha256(pin_yaml.encode("utf-8")).hexdigest(),
            approved_by="steward",
            approved_at_utc="2026-11-28T00:00:00Z",
            yaml_text=pin_yaml,
            term_count=2,
        ),
        parent_rev_id=None,
        metadata=RevisionMetadata(actor="human", reason="test_pin"),
    )
    ctx = BrokerToolContext(
        project_id="p-mcp",
        run_id="run4-mcp",
        project_service=ps,
        runtime_store=rt,
    )
    _ = STEP4_DEFAULT_BUDGET

    shard_resp = scout_inspect_table_cluster(ctx, "cluster_00")
    assert shard_resp.cluster_id == "cluster_00"
    assert len(shard_resp.tables) == 2
    assert shard_resp.sidecar_summary is not None
    assert shard_resp.sidecar_summary.matched_columns == 1
    assert "t_0" in shard_resp.descriptions_by_table
    _ = PkContainmentOverlap

    # Cursor pagination walks cluster shards across single cached snapshot
    p1 = coord_ground_columns(ctx)
    assert [t["table_id"] for t in p1["tables"]] == ["t_0", "t_1"]
    assert p1["next_cursor"] == "cluster_01"
    p2 = coord_ground_columns(ctx, cursor=p1["next_cursor"])
    assert [t["table_id"] for t in p2["tables"]] == ["t_2", "t_3"]
    assert p2["next_cursor"] is None
    assert len(ctx.grounding_snapshot_cache) == 1

    with pytest.raises(OpenDVError) as both_err:
        coord_ground_columns(ctx, table_ids=["t_0"], cursor="cluster_01")
    assert both_err.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    _ = (OntologyValidateReq, save_catalog_descriptions)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["agy", "claude-cli"])
async def test_phase_b_71_tables_chunks_auto_staged_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """71-table Phase-B run chunks >64 KiB suggested_deltas identically for every harness."""

    def _uniq_pk(name: str) -> ColumnProfile:
        return ColumnProfile(
            col_name=name,
            sql_type="VARCHAR(64)",
            nullable=False,
            is_pk=True,
            pk_ord=1,
            null_ratio=0.0,
            distinct_count_est=50,
            sample_values=["KEY-01", "KEY-02"],
        )

    tables = [
        _table(
            f"t_wide_{i:02d}",
            f"domain_item_{i:02d}",
            [
                _uniq_pk(f"item_{i:02d}_id"),
                _col(f"item_{i:02d}_code"),
                _col(f"item_{i:02d}_amount", "DECIMAL(10,2)"),
                _col(f"item_{i:02d}_notes"),
                _col(f"item_{i:02d}_category"),
            ],
            cluster_id=f"cluster_{i // 20:02d}",
        )
        for i in range(71)
    ]
    harness = _FakeGlossaryAndStep4Harness()
    harness.provider_name = provider  # type: ignore[assignment]
    app, pid = _setup_app_and_project(tmp_path, monkeypatch, harness, tables=tables)

    hold_state = await app.discovery.start_ontology_construction(
        pid, OntologyConstructReq(discovery_mode="incremental_new")
    )
    assert hold_state.status == "HOLD_CHECKPOINTED"

    draft = get_staged_glossary_draft(app.project_service, pid)
    assert draft is not None
    _, paused_run_id = app.discovery.approve_glossary(
        pid,
        GlossaryApproveReq(expected_draft_sha256=draft.draft_sha256, approved_by="steward1"),
    )
    assert paused_run_id == hold_state.run_id

    resumed = await app.discovery.resume_glossary_approved_run(pid, paused_run_id)
    assert resumed.status == "COMPLETED"

    staged = []
    _cur: str | None = None
    while True:
        _page = app.project_service.list_artifacts(
            pid, kind=ArtifactKind.STAGED_CANDIDATE, include_payload=True, cursor=_cur, limit=200
        )
        staged.extend(_page.items)
        if _page.next_cursor is None:
            break
        _cur = _page.next_cursor
    grounded_staged = [
        r for r in staged if str(r.metadata.reason or "").startswith("grounded_projection:")
    ]
    # 71 distinct concepts * >= 6 additive ops/concept > 400 ops (> 64 KiB total, chunked)
    assert len(grounded_staged) >= 400
    tool_calls = [
        ev.payload
        for ev in app.runtime_store.tail_run_events(pid, paused_run_id, since_seq=0).events
        if ev.event_type == "TOOL_CALL" and ev.payload.get("tool_name") == "propose_ontology_delta"
    ]
    assert len(tool_calls) >= 2


def test_mcp_cursor_pagination_isolates_cluster_suggested_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paginated coord_ground_columns must never leak foreign-cluster suggested_deltas."""
    ws = tmp_path / "mcp_iso_ws"
    ws.mkdir(parents=True, exist_ok=True)
    home_dir = tmp_path / "mcp_iso_home"
    monkeypatch.setenv("OPENDV_HOME", str(home_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    app = OpenDVService(ws, state_dir=home_dir)
    app.init_project(
        ProjectInitReq(project_id="p-iso", domain_namespace="commerce", domain_mode="glossary")
    )
    ps = app.project_service
    rt = app.runtime_store

    def _uniq_pk(name: str) -> ColumnProfile:
        return ColumnProfile(
            col_name=name,
            sql_type="VARCHAR(64)",
            nullable=False,
            is_pk=True,
            pk_ord=1,
            null_ratio=0.0,
            distinct_count_est=50,
            sample_values=["KEY-01", "KEY-02"],
        )

    tables = [
        _table(
            "t_0",
            "orders",
            [_uniq_pk("order_id"), _col("order_total", "DECIMAL(10,2)")],
            cluster_id="cluster_00",
        ),
        _table(
            "t_1",
            "order_lines",
            [_uniq_pk("line_id"), _col("line_qty", "INTEGER")],
            cluster_id="cluster_00",
        ),
        _table(
            "t_2",
            "customers",
            [_uniq_pk("customer_id"), _col("customer_tier")],
            cluster_id="cluster_01",
        ),
        _table(
            "t_3",
            "invoices",
            [_uniq_pk("invoice_id"), _col("invoice_status")],
            cluster_id="cluster_01",
        ),
    ]
    prof = SourceProfile(
        source_id="src_1",
        schema_fingerprint="e" * 64,
        table_count=len(tables),
        tables=tables,
    )
    commit_source_mutation(
        ps,
        project_id="p-iso",
        source_id="src_1",
        kind="csv",
        uri_or_filename="mem://iso.csv",
        binary_sha256="d" * 64,
        cfg=ConnectorConfigPayload(
            adapter_id="csv", display_name="csv", uri_or_path="mem://iso.csv", options={}
        ),
        status="READY_OFFLINE",
        profile=prof,
        doc_map=None,
        tables_index=[],
        approved_scan_pages=[],
        req_wave_id=None,
        reason="test_iso",
    )
    pin_yaml = (
        "version: 1\nterms:\n"
        "  order:\n    label: Order\n    definition: Sales order.\n"
        "    kind: entity\n    aliases: [order_id]\n"
        "  order_line:\n    label: Order Line\n    definition: Sales order line item.\n"
        "    kind: entity\n    aliases: [line_id]\n"
        "  customer:\n    label: Customer\n    definition: Commercial customer.\n"
        "    kind: entity\n    aliases: [customer_id]\n"
        "  invoice:\n    label: Invoice\n    definition: Billing invoice.\n"
        "    kind: entity\n    aliases: [invoice_id]\n"
    )
    save_pinned_glossary(
        ps,
        "p-iso",
        PinnedGlossaryRevision(
            rev_key="v0001",
            glossary_sha256=hashlib.sha256(pin_yaml.encode("utf-8")).hexdigest(),
            approved_by="steward",
            approved_at_utc="2026-11-28T00:00:00Z",
            yaml_text=pin_yaml,
            term_count=4,
        ),
        parent_rev_id=None,
        metadata=RevisionMetadata(actor="human", reason="test_pin"),
    )
    ctx = BrokerToolContext(project_id="p-iso", run_id="run4-iso", project_service=ps, runtime_store=rt)

    p1 = coord_ground_columns(ctx)
    p2 = coord_ground_columns(ctx, cursor=p1["next_cursor"])

    p1_deltas = [d for tbl in p1["tables"] for d in tbl["suggested_deltas"]]
    p2_deltas = [d for tbl in p2["tables"] for d in tbl["suggested_deltas"]]
    p1_concepts = {d.get("concept_uri") for d in p1_deltas if d.get("concept_uri")}
    p2_concepts = {d.get("concept_uri") for d in p2_deltas if d.get("concept_uri")}

    assert p1_deltas and p2_deltas
    assert p1_concepts.isdisjoint(p2_concepts)
    assert all("Customer" not in c and "Invoice" not in c for c in p1_concepts)
    assert all("Order" not in c for c in p2_concepts)


@pytest.mark.asyncio
async def test_rejection_feedback_persists_across_uncertified_draft_and_additive_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Feedback persists across UNCERTIFIED_DRAFT shard resume and additive_patch re-draft."""
    many_tables = [
        _table(
            f"t_{i:03d}",
            f"table_{i:03d}",
            [_col("shipment_id", is_pk=True), _col("carrier_code")],
            cluster_id="cluster_00",
        )
        for i in range(45)
    ]
    harness_init = _FakeGlossaryAndStep4Harness()
    app, pid = _setup_app_and_project(tmp_path, monkeypatch, harness_init, tables=many_tables)

    draft1 = await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="cold_start"))
    assert isinstance(draft1, GlossaryDraftBundle)
    app.discovery.reject_glossary(
        pid,
        GlossaryRejectReq(
            expected_draft_sha256=draft1.draft_sha256,
            feedback="Include carrier SCAC details across all shards.",
        ),
    )

    # Shard 1 exhausts budget -> saves partial UNCERTIFIED_DRAFT checkpoint with rejection_feedback
    harness_exhaust = _FakeGlossaryAndStep4Harness(exhaust_after_first_shard=True)
    app.discovery._injected_harness = harness_exhaust
    with pytest.raises(OpenDVError) as exc_info:
        await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="cold_start"))
    assert exc_info.value.error_code == ErrorCode.UNCERTIFIED_DRAFT

    # Shard 2 resumes -> must still see the rejection feedback
    harness_resume = _FakeGlossaryAndStep4Harness()
    app.discovery._injected_harness = harness_resume
    draft2 = await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="cold_start"))
    assert isinstance(draft2, GlossaryDraftBundle)
    assert len(harness_resume.seen_prompts) == 1
    assert "Include carrier SCAC details across all shards." in harness_resume.seen_prompts[0]

    # Pin v0001 then test additive_patch rejection feedback propagation
    pin1, _ = app.discovery.approve_glossary(
        pid,
        GlossaryApproveReq(expected_draft_sha256=draft2.draft_sha256, approved_by="steward1"),
    )
    assert pin1.rev_key == "v0001"

    patch1 = await app.discovery.bootstrap_glossary(
        pid, GlossaryBootstrapReq(mode="additive_patch")
    )
    assert isinstance(patch1, GlossaryPatchProposal)
    app.discovery.reject_glossary(
        pid,
        GlossaryRejectReq(
            expected_draft_sha256=patch1.patch_sha256,
            feedback="Refine Wave-2 patch aliases for port codes.",
        ),
    )

    harness_patch2 = _FakeGlossaryAndStep4Harness()
    app.discovery._injected_harness = harness_patch2
    patch2 = await app.discovery.bootstrap_glossary(
        pid, GlossaryBootstrapReq(mode="additive_patch")
    )
    assert isinstance(patch2, GlossaryPatchProposal)
    assert any(
        "Refine Wave-2 patch aliases for port codes." in p for p in harness_patch2.seen_prompts
    )


@pytest.mark.asyncio
async def test_steward_gate_rejects_reapproval_and_term_id_or_role_pii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Steward gate blocks re-approving APPROVED draft/patch, PII in term_id/role, and bad patch."""
    from opendv.grounding.providers.glossary.loader import GlossaryDocument
    from opendv.models.grounding_ext import GlossaryPatchOp
    from opendv.service.workflows._glossary_approval import apply_glossary_patch_ops

    harness = _FakeGlossaryAndStep4Harness()
    app, pid = _setup_app_and_project(tmp_path, monkeypatch, harness)

    draft = await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="cold_start"))
    assert isinstance(draft, GlossaryDraftBundle)

    # PII in term_id or role rejected
    pii_id_yaml = (
        "version: 1\nterms:\n  alice@example.com:\n    label: Contact\n    definition: Email key.\n"
    )
    with pytest.raises(OpenDVError) as pii_id_err:
        app.discovery.approve_glossary(
            pid,
            GlossaryApproveReq(
                draft_yaml=pii_id_yaml,
                expected_draft_sha256=draft.draft_sha256,
                approved_by="steward1",
            ),
        )
    assert pii_id_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    pii_role_yaml = (
        "version: 1\nterms:\n  carrier_role:\n"
        "    label: Carrier Role\n    definition: Role.\n    role: 123-45-6789\n"
    )
    with pytest.raises(OpenDVError) as pii_role_err:
        app.discovery.approve_glossary(
            pid,
            GlossaryApproveReq(
                draft_yaml=pii_role_yaml,
                expected_draft_sha256=draft.draft_sha256,
                approved_by="steward1",
            ),
        )
    assert pii_role_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # Approve once -> succeeds; re-approve or reject same draft -> REVISION_CONFLICT
    app.discovery.approve_glossary(
        pid, GlossaryApproveReq(expected_draft_sha256=draft.draft_sha256, approved_by="steward1")
    )
    with pytest.raises(OpenDVError) as reapprove_draft_err:
        app.discovery.approve_glossary(
            pid,
            GlossaryApproveReq(expected_draft_sha256=draft.draft_sha256, approved_by="steward1"),
        )
    assert reapprove_draft_err.value.error_code == ErrorCode.REVISION_CONFLICT
    with pytest.raises(OpenDVError) as reject_approved_draft_err:
        app.discovery.reject_glossary(
            pid,
            GlossaryRejectReq(
                expected_draft_sha256=draft.draft_sha256,
                feedback="Attempt to reject already approved draft.",
            ),
        )
    assert reject_approved_draft_err.value.error_code == ErrorCode.REVISION_CONFLICT

    # Approve patch once -> succeeds; re-approve or reject same patch -> REVISION_CONFLICT
    patch = await app.discovery.bootstrap_glossary(pid, GlossaryBootstrapReq(mode="additive_patch"))
    assert isinstance(patch, GlossaryPatchProposal)
    app.discovery.approve_glossary(
        pid,
        GlossaryApproveReq(
            approve_patch=True,
            expected_draft_sha256=patch.patch_sha256,
            approved_by="steward1",
        ),
    )
    with pytest.raises(OpenDVError) as reapprove_patch_err:
        app.discovery.approve_glossary(
            pid,
            GlossaryApproveReq(
                approve_patch=True,
                expected_draft_sha256=patch.patch_sha256,
                approved_by="steward1",
            ),
        )
    assert reapprove_patch_err.value.error_code == ErrorCode.REVISION_CONFLICT
    with pytest.raises(OpenDVError) as reject_approved_patch_err:
        app.discovery.reject_glossary(
            pid,
            GlossaryRejectReq(
                expected_draft_sha256=patch.patch_sha256,
                feedback="Attempt to reject already approved patch.",
            ),
        )
    assert reject_approved_patch_err.value.error_code == ErrorCode.REVISION_CONFLICT

    # Explicit ONT_EVO_CONTRACT_VIOLATION when add_term lacks term_spec (even via model_construct)
    from opendv.models.grounding_ext import GlossaryTermSpec

    bad_op = GlossaryPatchOp.model_construct(
        op="add_term", term_id="bad_term", term_spec=None, aliases=[], allowed_values=[]
    )
    seed_doc = GlossaryDocument(
        version=1,
        terms={"seed": GlossaryTermSpec(label="Seed", definition="Seed term.")},
    )
    with pytest.raises(OpenDVError) as bad_patch_err:
        apply_glossary_patch_ops(seed_doc, [bad_op])
    assert bad_patch_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION


def test_mcp_wave2_existing_ontology_cross_cluster_relationship_no_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wave-2 cross-cluster AddRelationship must not misroute existing-concept ops."""
    from opendv.models.ontology import OntologyRelationship
    from opendv.models.ontology_deltas import (
        AddAttribute,
        AddRelationship,
        SetConceptGovernanceTags,
        UpdateAttributeMetadata,
    )
    from opendv.service._mcp_receipt_helpers import _partition_deltas_by_table

    ws = tmp_path / "mcp_w2_ws"
    ws.mkdir(parents=True, exist_ok=True)
    home_dir = tmp_path / "mcp_w2_home"
    monkeypatch.setenv("OPENDV_HOME", str(home_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    app = OpenDVService(ws, state_dir=home_dir)
    app.init_project(
        ProjectInitReq(project_id="p-w2", domain_namespace="commerce", domain_mode="glossary")
    )
    ps = app.project_service
    rt = app.runtime_store

    def _pk_with_samples(name: str, samples: list[str]) -> ColumnProfile:
        return ColumnProfile(
            col_name=name,
            sql_type="VARCHAR(64)",
            nullable=False,
            is_pk=True,
            pk_ord=1,
            null_ratio=0.0,
            distinct_count_est=50,
            sample_values=samples,
        )

    orders_customer_fk = ColumnProfile(
        col_name="customer_id",
        sql_type="VARCHAR(64)",
        nullable=False,
        is_pk=False,
        fk_ref="customers(customer_id)",
        null_ratio=0.0,
        distinct_count_est=25,
        sample_values=["CUST-01", "CUST-02"],
    )
    loyalty_col = ColumnProfile(
        col_name="loyalty_tier",
        sql_type="VARCHAR(64)",
        nullable=False,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=3,
        sample_values=["GOLD", "SILVER"],
    )
    tables = [
        _table(
            "t_0",
            "orders",
            [
                _pk_with_samples("order_id", ["ORD-01", "ORD-02"]),
                orders_customer_fk,
                _col("order_total", "DECIMAL(10,2)"),
            ],
            cluster_id="cluster_00",
        ),
        _table(
            "t_1",
            "order_lines",
            [_pk_with_samples("line_id", ["KEY-01", "KEY-02"]), _col("line_qty", "INTEGER")],
            cluster_id="cluster_00",
        ),
        _table(
            "t_2",
            "customers",
            [_pk_with_samples("customer_id", ["CUST-01", "CUST-02"]), loyalty_col],
            cluster_id="cluster_01",
        ),
        _table(
            "t_3",
            "invoices",
            [_pk_with_samples("invoice_id", ["KEY-01", "KEY-02"]), _col("invoice_status")],
            cluster_id="cluster_01",
        ),
    ]
    prof = SourceProfile(
        source_id="src_1",
        schema_fingerprint="f" * 64,
        table_count=len(tables),
        tables=tables,
    )
    commit_source_mutation(
        ps,
        project_id="p-w2",
        source_id="src_1",
        kind="csv",
        uri_or_filename="mem://w2.csv",
        binary_sha256="e" * 64,
        cfg=ConnectorConfigPayload(
            adapter_id="csv", display_name="csv", uri_or_path="mem://w2.csv", options={}
        ),
        status="READY_OFFLINE",
        profile=prof,
        doc_map=None,
        tables_index=[],
        approved_scan_pages=[],
        req_wave_id=None,
        reason="test_w2",
    )
    pin_yaml = (
        "version: 1\nterms:\n"
        "  order:\n    label: Order\n    definition: Sales order.\n"
        "    kind: entity\n    aliases: [order_id]\n    pattern: '^ORD-[0-9]+$'\n"
        "  order_total:\n    label: Order Total\n    definition: Monetary total of the order.\n"
        "    kind: quantity_measure\n    domain_entity: order\n"
        "    expected_type: decimal\n    aliases: [order_total]\n"
        "  customer:\n    label: Customer\n    definition: Commercial customer.\n"
        "    kind: entity\n    aliases: [customer_id]\n    pattern: '^CUST-[0-9]+$'\n"
        "  loyalty_tier:\n    label: Loyalty Tier\n    definition: Customer loyalty tier.\n"
        "    kind: attribute\n    domain_entity: customer\n"
        "    aliases: [loyalty_tier]\n    allowed_values: [GOLD, SILVER, BRONZE]\n"
        "  invoice:\n    label: Invoice\n    definition: Billing invoice.\n"
        "    kind: entity\n    aliases: [invoice_id]\n"
    )
    pin_sha = hashlib.sha256(pin_yaml.encode("utf-8")).hexdigest()
    existing_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="commerce",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:commerce:Order",
                concept_name="Order",
                description="Sales order.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                external_mappings=[
                    ExternalMapping(
                        standard_uri="urn:opendv:glossary:order",
                        reference_pack_id="glossary",
                        reference_pack_sha256=pin_sha,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.99"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="source", table_id="t_0", col_name="order_id")
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:commerce:Customer",
                concept_name="Customer",
                description="Commercial customer.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                external_mappings=[
                    ExternalMapping(
                        standard_uri="urn:opendv:glossary:customer",
                        reference_pack_id="glossary",
                        reference_pack_sha256=pin_sha,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.99"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="source", table_id="t_2", col_name="customer_id")
                ],
            ),
        ],
    )
    w2_view = ps.get_project_view("p-w2")
    ont_payload = existing_ont.model_dump(mode="json")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="p-w2",
            required_lease_epoch=0,
            expected_revisions={f"{ArtifactKind.ONTOLOGY.value}:default": w2_view.active_ontology_rev_id},
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="rev-0001",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=w2_view.open_wave_id or "wave-1",
                    parent_rev_id=w2_view.active_ontology_rev_id,
                    content_sha256=sha256_jcs(ont_payload),
                    payload=ont_payload,
                    metadata=RevisionMetadata(actor="human", reason="seed_wave1"),
                )
            ],
        )
    )
    save_pinned_glossary(
        ps,
        "p-w2",
        PinnedGlossaryRevision(
            rev_key="v0001",
            glossary_sha256=pin_sha,
            approved_by="steward",
            approved_at_utc="2026-11-28T00:00:00Z",
            yaml_text=pin_yaml,
            term_count=5,
        ),
        parent_rev_id=None,
        metadata=RevisionMetadata(actor="human", reason="test_pin"),
    )
    ctx = BrokerToolContext(project_id="p-w2", run_id="run4-w2", project_service=ps, runtime_store=rt)

    p1 = coord_ground_columns(ctx)
    p2 = coord_ground_columns(ctx, cursor=p1["next_cursor"])

    assert [t["table_id"] for t in p1["tables"]] == ["t_0", "t_1"]
    assert [t["table_id"] for t in p2["tables"]] == ["t_2", "t_3"]

    p1_deltas = [d for tbl in p1["tables"] for d in tbl["suggested_deltas"]]
    p2_t2_deltas = next(t["suggested_deltas"] for t in p2["tables"] if t["table_id"] == "t_2")

    assert any(
        d["op_type"] == "AddRelationship"
        and d["relationship"]["target_concept_uri"] == "urn:opendv:commerce:Customer"
        for d in p1["tables"][0]["suggested_deltas"]
    )
    assert not any(
        d["op_type"] == "AddAttribute" and d.get("concept_uri") == "urn:opendv:commerce:Customer"
        for d in p1_deltas
    )
    assert any(
        d["op_type"] == "AddAttribute"
        and d.get("concept_uri") == "urn:opendv:commerce:Customer"
        and d["attribute"]["name"] == "loyalty_tier"
        for d in p2_t2_deltas
    )

    # Direct partitioning check for SetConceptGovernanceTags / UpdateAttributeMetadata / None src_tid
    direct_ops = [
        AddRelationship(
            relationship=OntologyRelationship(
                relationship_uri="urn:opendv:commerce:OrderToCustomer",
                relationship_name="OrderToCustomer",
                source_concept_uri="urn:opendv:commerce:Order",
                target_concept_uri="urn:opendv:commerce:Customer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_order_customer",
                grain_semantics="Order belongs to Customer",
                description="FK relationship",
                source_table_id=None,
            ),
            rationale="test",
        ),
        AddAttribute(
            concept_uri="urn:opendv:commerce:Customer",
            attribute=ConceptAttribute(
                name="loyalty_tier",
                logical_type="UTF8_STRING",
                sql_type_hint="VARCHAR(64)",
                nullable=True,
                is_business_key=False,
                is_pii=False,
            ),
            rationale="test",
        ),
        UpdateAttributeMetadata(
            concept_uri="urn:opendv:commerce:Customer",
            attribute_name="customer_id",
            nullable=False,
            rationale="test",
        ),
        SetConceptGovernanceTags(
            concept_uri="urn:opendv:commerce:Customer",
            governance_tags=["PII_SENSITIVE"],
            rationale="test",
        ),
    ]
    part_c0 = _partition_deltas_by_table(
        direct_ops,
        ["t_0", "t_1"],
        existing_concept_tids={
            "urn:opendv:commerce:Order": ["t_0"],
            "urn:opendv:commerce:Customer": ["t_2"],
        },
        include_unmapped_fallback=False,
    )
    part_c1 = _partition_deltas_by_table(
        direct_ops,
        ["t_2", "t_3"],
        existing_concept_tids={
            "urn:opendv:commerce:Order": ["t_0"],
            "urn:opendv:commerce:Customer": ["t_2"],
        },
        include_unmapped_fallback=False,
    )
    assert [d["op_type"] for d in part_c0["t_0"]] == ["AddRelationship"]
    assert part_c0["t_1"] == []
    assert [d["op_type"] for d in part_c1["t_2"]] == [
        "AddAttribute",
        "UpdateAttributeMetadata",
        "SetConceptGovernanceTags",
    ]
    assert part_c1["t_3"] == []
