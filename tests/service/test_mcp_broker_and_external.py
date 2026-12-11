"""UAT-V25-SVC-04 tests for JobMcpBroker (/coord vs /scout) and ExternalMcpGateway."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import tempfile
import uuid
import weakref
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel

from opendv.agents.ports import AgentTurnRequest
from opendv.models import (
    AddAttribute,
    AddConcept,
    AddMcpEvidence,
    AddSourceCitation,
    AuditLogRecord,
    CanonicalBusinessConcept,
    ClarificationQuestion,
    ClientAdditiveOp,
    ColumnProfile,
    ConceptAttribute,
    ConceptMemorySpec,
    ConceptSummary,
    ConnectorConfigPayload,
    DeleteConcept,
    DocumentCitationRef,
    DocumentMap,
    ErrorCode,
    EvolutionLockSpec,
    ExternalMcpEvidenceRef,
    ExternalMcpReceipt,
    ExternalMcpServerSpec,
    FiboMatchSpec,
    FiboQueryReq,
    FiboQueryResp,
    GraphAOntology,
    HarnessBudget,
    OcrPageReceipt,
    OpenDVError,
    PageMapSpec,
    ProjectSettingsSnapshot,
    RescoreExternalMapping,
    RevisionMetadata,
    ScoutDigest,
    SecretPrecedence,
    SetConceptKeyAuthority,
    SourceProfile,
    SourceStatus,
    SourceSummary,
    TableIndexEntry,
    TableProfile,
    UpdateAttributeMetadata,
    sha256_jcs,
)
from opendv.models.document_ir import DOC_SOURCE_KINDS, SourceBlob
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    SourceMutation,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service._ext_mcp_guards import scrub_outbound_arguments
from opendv.service._mcp_ports import (
    Bm25MatcherPort,
    OcrBox,
    SecretStorePort,
    SettingsStorePort,
)
from opendv.service._mcp_tools import (
    coord_ask_domain_clarification,
    coord_dispatch_scout,
    coord_propose_ontology_delta,
    coord_search_concepts,
    scout_call_external_mcp,
    scout_inspect_table_cluster,
    scout_inspect_table_profile,
    scout_read_document_pages,
    scout_view_page_image,
)
from opendv.service.external_mcp import ExternalMcpGateway
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.parsing_svc import ParsingService
from opendv.service.workflows._run_adapters import ServiceRunEventSink
from tests.helpers.fake_external_mcp import LoopbackFakeExternalMcpServer
from tests.helpers.mock_harness import (
    DeterministicMockHarness,
    InMemoryRunEventSink,
    InMemoryScoutToolDispatcher,
    MockTurnScript,
)

_LEGACY_KIND_MAP: dict[str, ArtifactKind] = {
    "ontology_version": ArtifactKind.ONTOLOGY,
    "wave_ir": ArtifactKind.VAULT_IR,
    "evolution_lock": ArtifactKind.EVOLUTION_LOCK,
    "horizon_assumption": ArtifactKind.HORIZON_ASSUMPTION,
    "concept_memory": ArtifactKind.CONCEPT_MEMORY,
    "project_glossary": ArtifactKind.PROJECT_GLOSSARY,
    "catalog_descriptions": ArtifactKind.CATALOG_DESCRIPTIONS,
    "staged_candidate": ArtifactKind.STAGED_CANDIDATE,
    "ontology_proposal": ArtifactKind.ONTOLOGY_PROPOSAL,
    "vault_waiver": ArtifactKind.VAULT_WAIVER,
    "ontology_waiver": ArtifactKind.ONTOLOGY_WAIVER,
    "source_profile": ArtifactKind.SOURCE_PROFILE,
    "document_map": ArtifactKind.DOCUMENT_MAP,
    "source_attachment": ArtifactKind.SOURCE_ATTACHMENT,
    "target_manifest": ArtifactKind.TARGET_MANIFEST,
    "target_config": ArtifactKind.TARGET_CONFIG,
    "audit_log": ArtifactKind.AUDIT_LOG,
    "grounding_receipt": ArtifactKind.GROUNDING_RECEIPT,
    "ocr_receipt": ArtifactKind.OCR_RECEIPT,
    "mcp_receipt": ArtifactKind.MCP_RECEIPT,
    "external_mcp_receipt": ArtifactKind.MCP_RECEIPT,
}
_ARTIFACT_TO_LEGACY = {v: k for k, v in _LEGACY_KIND_MAP.items()}

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CUSTODY_PDF = _REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"


class InMemoryBrokerStateStore:
    """Layer-2 SqliteProjectStore + SqliteRuntimeStore harness for broker/gateway tests."""

    def __init__(self, project_id: str = "am-ibor-2026", base_dir: Path | None = None) -> None:
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        if base_dir is None:
            self._tmpdir = tempfile.TemporaryDirectory(prefix="opendv-broker-test-")
            root = Path(self._tmpdir.name)
            self._finalizer: weakref.finalize[Any, Any] | None = weakref.finalize(
                self, self._tmpdir.cleanup
            )
        else:
            root = Path(base_dir)
            self._finalizer = None

        self.opendv_home = root / ".opendv"
        self.project_id = project_id
        self.project_store = SqliteProjectStore(self.opendv_home)
        self.runtime_store = SqliteRuntimeStore(self.opendv_home)
        self.project_service = ProjectService(
            self.project_store,
            self.runtime_store,
            opendv_home=self.opendv_home,
            sweep_on_init=False,
        )
        self.project_service.init_project(
            project_id,
            "asset_management",
            ProjectSettingsSnapshot(),
        )

    def close(self) -> None:
        self.project_service.close()
        if self._finalizer is not None:
            self._finalizer()

    def _active_holder(self, project_id: str) -> str | None:
        for lease in self.runtime_store.list_active_leases(project_id=project_id):
            if lease.lease_kind == "active_job_lease":
                return lease.holder_run_id
        return None

    def add_source(
        self,
        *,
        source_id: str,
        kind: str,
        uri: str,
        status: SourceStatus,
        profile: SourceProfile,
        document_map: DocumentMap | None = None,
        tables_index: list[TableIndexEntry] = (),  # type: ignore[assignment]
        approved_scan_pages: list[int] = (),  # type: ignore[assignment]
        allow_unredacted_external_ocr: bool = False,
        binary_sha256: str | None = None,
    ) -> None:
        resolved_sha = binary_sha256
        if resolved_sha is None and kind in DOC_SOURCE_KINDS and Path(uri).is_file():
            resolved_sha = SourceBlob.from_path(Path(uri)).binary_sha256
        view = self.project_service.get_project_view(self.project_id)
        prof_payload = profile.model_dump(mode="json")
        meta = RevisionMetadata(actor="human", reason="test_setup")
        writes: list[ArtifactWriteOp] = [
            ArtifactWriteOp(
                revision_id=f"prof-{source_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.SOURCE_PROFILE,
                key=source_id,
                wave_id=view.open_wave_id,
                content_sha256=sha256_jcs(prof_payload),
                payload=prof_payload,
                metadata=meta,
            )
        ]
        if document_map is not None:
            dm_payload = document_map.model_dump(mode="json")
            writes.append(
                ArtifactWriteOp(
                    revision_id=f"dmap-{source_id}-{uuid.uuid4().hex[:6]}",
                    kind=ArtifactKind.DOCUMENT_MAP,
                    key=source_id,
                    wave_id=view.open_wave_id,
                    content_sha256=sha256_jcs(dm_payload),
                    payload=dm_payload,
                    metadata=meta,
                )
            )
        cfg = ConnectorConfigPayload(
            adapter_id=kind,
            display_name=kind,
            uri_or_path=uri,
            options={"allow_unredacted_external_ocr": allow_unredacted_external_ocr},
        )
        self.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=self.project_id,
                required_lease_epoch=view.lease_fence_epoch,
                source_mutations=[
                    SourceMutation(
                        action="upsert",
                        source_id=source_id,
                        kind=kind,
                        uri_or_filename=uri,
                        binary_sha256=resolved_sha,
                        connector_config=cfg.model_dump(mode="json"),
                        status=status,
                        table_count=profile.table_count,
                        page_count=document_map.page_count if document_map else 0,
                        tables_index=[t.model_dump(mode="json") for t in tables_index],
                        approved_scan_pages=list(approved_scan_pages),
                        attached_at=datetime.now(tz=UTC).isoformat(),
                    )
                ],
                artifact_writes=writes,
            ),
            holder_run_id=self._active_holder(self.project_id),
        )

    def _update_source(
        self,
        project_id: str,
        source_id: str,
        *,
        status: SourceStatus | None = None,
        approved_scan_pages: list[int] | None = None,
        allow_unredacted_external_ocr: bool | None = None,
        document_map: DocumentMap | None = None,
    ) -> None:
        view = self.project_service.get_project_view(project_id)
        src = next(s for s in view.sources if s.source_id == source_id)
        cfg = src.connector_config
        if allow_unredacted_external_ocr is not None and cfg is not None:
            opts = dict(cfg.options)
            opts["allow_unredacted_external_ocr"] = allow_unredacted_external_ocr
            cfg = cfg.model_copy(update={"options": opts})
        writes: list[ArtifactWriteOp] = []
        if document_map is not None:
            prior_dm = self.project_service.get_artifact(
                project_id, kind=ArtifactKind.DOCUMENT_MAP, key=source_id, include_payload=False
            )
            dm_payload = document_map.model_dump(mode="json")
            writes.append(
                ArtifactWriteOp(
                    revision_id=f"dmap-{source_id}-{uuid.uuid4().hex[:6]}",
                    kind=ArtifactKind.DOCUMENT_MAP,
                    key=source_id,
                    wave_id=view.open_wave_id,
                    parent_rev_id=prior_dm.revision_id,
                    content_sha256=sha256_jcs(dm_payload),
                    payload=dm_payload,
                    metadata=RevisionMetadata(actor="human", reason="test_update"),
                )
            )
        self.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                source_mutations=[
                    SourceMutation(
                        action="upsert",
                        source_id=source_id,
                        kind=src.kind,
                        uri_or_filename=src.uri_or_filename,
                        connector_config=cfg.model_dump(mode="json") if cfg is not None else None,
                        status=status if status is not None else src.status,
                        table_count=src.table_count,
                        page_count=(
                            document_map.page_count
                            if document_map is not None
                            else (src.page_count or 0)
                        ),
                        approved_scan_pages=(
                            list(approved_scan_pages)
                            if approved_scan_pages is not None
                            else list(src.approved_scan_pages)
                        ),
                        attached_at=src.attached_at,
                    )
                ],
                artifact_writes=writes,
            ),
            holder_run_id=self._active_holder(project_id),
        )

    def save_revision(
        self,
        project_id: str,
        *,
        revision_id: str,
        rev_kind: str,
        rev_key: str,
        parent_rev_id: str | None,
        payload: BaseModel,
        metadata: RevisionMetadata,
    ) -> str:
        art_kind = _LEGACY_KIND_MAP.get(rev_kind) or ArtifactKind(rev_kind)
        view = self.project_service.get_project_view(project_id)
        data = payload.model_dump(mode="json")
        digest = sha256_jcs(data)
        self.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=revision_id,
                        kind=art_kind,
                        key=rev_key,
                        wave_id=view.open_wave_id,
                        parent_rev_id=parent_rev_id,
                        content_sha256=digest,
                        payload=data,
                        metadata=metadata,
                    )
                ],
            ),
            holder_run_id=self._active_holder(project_id),
        )
        return digest

    def list_revisions(
        self, project_id: str, *, rev_kind: str | None = None
    ) -> list[dict[str, Any]]:
        art_kind = (
            _LEGACY_KIND_MAP.get(rev_kind) or ArtifactKind(rev_kind)
            if rev_kind is not None
            else None
        )
        items = self.project_service.list_artifacts(
            project_id, kind=art_kind, limit=200, include_payload=True
        ).items
        return [
            {
                "revision_id": a.revision_id,
                "rev_kind": _ARTIFACT_TO_LEGACY.get(a.kind, str(a.kind)),
                "rev_key": a.key,
                "parent_rev_id": a.parent_rev_id,
                "content_sha256": a.content_sha256,
                "payload": a.payload,
                "metadata": a.metadata.model_dump(mode="json"),
            }
            for a in items
        ]

    def get_revision_by_key(
        self, project_id: str, rev_kind: str, rev_key: str
    ) -> dict[str, Any] | None:
        for row in self.revisions.get(project_id, []):
            if row["rev_kind"] == rev_kind and row["rev_key"] == rev_key:
                return row
        return None

    def append_event_or_receipt(
        self,
        project_id: str,
        *,
        record_kind: str,
        run_id: str | None,
        payload: BaseModel,
    ) -> int:
        art_kind = _LEGACY_KIND_MAP.get(record_kind) or ArtifactKind(record_kind)
        view = self.project_service.get_project_view(project_id)
        data = payload.model_dump(mode="json")
        key = str(getattr(payload, "receipt_id", None) or f"{record_kind}-{uuid.uuid4().hex[:8]}")
        self.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=f"ev-{uuid.uuid4().hex[:10]}",
                        kind=art_kind,
                        key=key,
                        wave_id=view.open_wave_id,
                        run_id=run_id,
                        content_sha256=sha256_jcs(data),
                        payload=data,
                        metadata=RevisionMetadata(actor="system", reason=record_kind),
                        deactivate_prior_active=False,
                    )
                ],
            ),
            holder_run_id=self._active_holder(project_id),
        )
        return 1

    def list_events_or_receipts(
        self,
        project_id: str,
        *,
        record_kind: str | None = None,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if record_kind == "run_checkpoint":
            recs = self.runtime_store.list_run_states(
                project_id, "run_checkpoint", run_id=run_id
            )
            return [
                {
                    "seq_id": r.seq,
                    "record_kind": "run_checkpoint",
                    "run_id": r.run_id,
                    "payload": json.loads(r.payload_json),
                }
                for r in recs
            ]
        art_kind = (
            _LEGACY_KIND_MAP.get(record_kind) or ArtifactKind(record_kind)
            if record_kind is not None
            else None
        )
        items = self.project_service.list_artifacts(
            project_id, kind=art_kind, run_id=run_id, limit=200, include_payload=True
        ).items
        return [
            {
                "seq_id": idx + 1,
                "record_kind": _ARTIFACT_TO_LEGACY.get(a.kind, str(a.kind)),
                "run_id": a.run_id,
                "payload": a.payload,
            }
            for idx, a in enumerate(items)
        ]


class InMemorySecretStore(SecretStorePort):
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get_secret(
        self,
        key: str,
        *,
        project_precedence: SecretPrecedence | None = None,
        cli_env_first: bool = False,
    ) -> str | None:
        _ = (project_precedence, cli_env_first)
        return self.values.get(key)


class InMemorySettingsStore(SettingsStorePort):
    def __init__(self, servers: list[ExternalMcpServerSpec] | None = None) -> None:
        self.servers = list(servers or [])

    def load_mcp_servers(self) -> list[ExternalMcpServerSpec]:
        return list(self.servers)


class FakeBm25Matcher(Bm25MatcherPort):
    def query(self, req: FiboQueryReq) -> FiboQueryResp:
        return FiboQueryResp(
            matches=[
                FiboMatchSpec(
                    concept_uri="https://spec.edmcouncil.org/fibo/ontology/FBC/Accounts/Account",
                    label="Account",
                    normalized_score="0.9200",
                    raw_bm25="4.5000",
                    suggested_path="PATH_A1",
                    definition="Custody or investment account.",
                )
            ]
        )


def _setup_pdf_and_table_state(state: InMemoryBrokerStateStore) -> DocumentMap:
    prof = SourceProfile(
        source_id="src_tbl",
        schema_fingerprint="fp-tbl",
        table_count=1,
        tables=[
            TableProfile(
                table_id="src_tbl:holders",
                table_name="holders",
                row_count_est=10,
                columns=[
                    ColumnProfile(
                        col_name="holder_id",
                        sql_type="VARCHAR",
                        nullable=False,
                        is_pk=True,
                        null_ratio=0.0,
                        distinct_count_est=10,
                        sample_values=["H-001", "H-002", "H-003", "H-004", "H-005"],
                    ),
                    ColumnProfile(
                        col_name="ssn",
                        sql_type="VARCHAR",
                        nullable=True,
                        is_pk=False,
                        null_ratio=0.0,
                        distinct_count_est=10,
                        pii_tags=["SSN"],
                        sample_values=["123-45-6789"],
                    ),
                ],
            )
        ],
    )
    state.add_source(
        source_id="src_tbl",
        kind="sqlite",
        uri="ibor.sqlite",
        status="READY_OFFLINE",
        profile=prof,
        tables_index=[
            TableIndexEntry(
                table_id="src_tbl:holders",
                source_id="src_tbl",
                table_name="holders",
                cluster_id="cluster_001",
                col_count=2,
                pii_col_count=1,
                pk_cols=["holder_id"],
                badge="NEW",
            )
        ],
    )
    _psvc = ParsingService(allowed_roots=[_CUSTODY_PDF.parent])
    _ir = _psvc.parse_document(_CUSTODY_PDF, sink_class="LOCAL_HUMAN_IO")
    dm = _psvc.export_ir(
        _ir, target="document_map", sink_class="MODEL_EGRESS", doc_id="custody_pdf"
    )["document_map"]  # type: ignore[index]
    state.add_source(
        source_id="custody_pdf",
        kind="pdf",
        uri=str(_CUSTODY_PDF),
        status="READY_OFFLINE",
        profile=SourceProfile(
            source_id="custody_pdf", schema_fingerprint="fp-doc", table_count=0, tables=[]
        ),
        document_map=dm,
    )
    return dm


@pytest.mark.asyncio
async def test_broker_role_isolation_bearer_auth_and_http_tool_calls(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    sink = InMemoryRunEventSink()
    dispatcher = InMemoryScoutToolDispatcher(
        digests_by_target={
            "cluster_00": ScoutDigest(
                scout_kind="table_cluster",
                target_id="cluster_00",
                candidate_concepts=["AccountHolder"],
                key_columns=["holder_id"],
                pii_columns=["ssn"],
            )
        }
    )

    async with JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-s4-01",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
        bm25_matcher=FakeBm25Matcher(),
        scout_dispatcher=dispatcher,
        event_sink=sink,
    ) as broker:
        # 1. Missing bearer token -> 401; cross-role token -> 403; bad path -> 404
        async with httpx.AsyncClient() as raw_hc:
            r_unauth = await raw_hc.post(broker.coord_url, json={})
            assert r_unauth.status_code == 401
            r_cross = await raw_hc.post(
                broker.coord_url,
                headers={"Authorization": f"Bearer {broker.scout_token}"},
                json={},
            )
            assert r_cross.status_code == 403
            r_cross_2 = await raw_hc.post(
                broker.scout_url,
                headers={"Authorization": f"Bearer {broker.coord_token}"},
                json={},
            )
            assert r_cross_2.status_code == 403
            r_404 = await raw_hc.get(f"http://{broker.bind_host}:{broker.port}/mcp/wrong/coord")
            assert r_404.status_code == 404

        # 2. /coord exposes strictly the 8 coordinator tools (no raw evidence tools)
        async with (
            httpx.AsyncClient(headers={"Authorization": f"Bearer {broker.coord_token}"}) as hc,
            streamable_http_client(broker.coord_url, http_client=hc) as (r_s, w_s),
            ClientSession(r_s, w_s) as coord_sess,
        ):
            await coord_sess.initialize()
            tools_resp = await coord_sess.list_tools()
            coord_names = {t.name for t in tools_resp.tools}
            assert coord_names == {
                "search_concepts",
                "search_fibo",
                "ground_columns",
                "ground_documents",
                "browse_documents",
                "propose_ontology_delta",
                "ask_domain_clarification",
                "dispatch_scout",
            }
            fibo_res = await coord_sess.call_tool("search_fibo", {"query": "account"})
            assert not (getattr(fibo_res, "is_error", False) or getattr(fibo_res, "isError", False))
            ground_res = await coord_sess.call_tool(
                "ground_columns", {"table_ids": ["src_tbl:holders"]}
            )
            assert not (
                getattr(ground_res, "is_error", False) or getattr(ground_res, "isError", False)
            )
            assert "holders" in str(ground_res.content)
            disp_res = await coord_sess.call_tool(
                "dispatch_scout",
                {"scout_kind": "table_cluster", "target_ids": ["cluster_00"]},
            )
            assert not (getattr(disp_res, "is_error", False) or getattr(disp_res, "isError", False))

        # 3. /scout exposes strictly the 5 read-only scout tools
        async with (
            httpx.AsyncClient(headers={"Authorization": f"Bearer {broker.scout_token}"}) as hc,
            streamable_http_client(broker.scout_url, http_client=hc) as (r_s, w_s),
            ClientSession(r_s, w_s) as scout_sess,
        ):
            await scout_sess.initialize()
            tools_resp = await scout_sess.list_tools()
            scout_names = {t.name for t in tools_resp.tools}
            assert scout_names == {
                "inspect_table_cluster",
                "inspect_table_profile",
                "read_document_pages",
                "view_page_image",
                "call_external_mcp",
            }
            prof_res = await scout_sess.call_tool(
                "inspect_table_profile", {"table_id": "src_tbl:holders"}
            )
            assert not (getattr(prof_res, "is_error", False) or getattr(prof_res, "isError", False))
            assert "<MASKED_PII>" in str(prof_res.content)


@pytest.mark.asyncio
async def test_delta_guards_budget_caps_and_drain_on_hold(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    state.save_revision(
        "am-ibor-2026",
        revision_id="lock-1",
        rev_kind="evolution_lock",
        rev_key="LOCK-W001",
        parent_rev_id=None,
        payload=EvolutionLockSpec(wave_number=1, locked_hub_bks={"hub_account": ["account_id"]}),
        metadata=RevisionMetadata(actor="human", reason="lock"),
    )
    state.project_service.claim_job_lease(
        "am-ibor-2026",
        lease_kind="active_job_lease",
        holder_run_id="run-hold-01",
        ttl_seconds=60,
    )

    started = asyncio.Event()
    release = asyncio.Event()
    dispatcher = InMemoryScoutToolDispatcher(started_event=started, release_event=release)
    sink = InMemoryRunEventSink()
    broker = JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-hold-01",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
        scout_dispatcher=dispatcher,
        budget=HarnessBudget(
            max_turns=10,
            max_tokens=10000,
            timeout_seconds=60,
            max_broker_calls=6,
            max_tool_payload_bytes=4096,
        ),
        event_sink=sink,
    )

    # _DOps rejected with ONT_EVO_CONTRACT_VIOLATION
    with pytest.raises(OpenDVError) as exc_d:
        coord_propose_ontology_delta(
            broker.context,
            [ClientAdditiveOp(op=DeleteConcept(concept_uri="urn:x", rationale="no"))],
        )
    assert exc_d.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # SERVER_ONLY_OPS rejected with SYNTAX_INVALID_ARGUMENT
    with pytest.raises(OpenDVError) as exc_s:
        coord_propose_ontology_delta(
            broker.context,
            [
                ClientAdditiveOp(
                    op=RescoreExternalMapping(
                        concept_uri="urn:x", standard_uri="urn:fibo", confidence="0.8000"
                    )
                )
            ],
        )
    assert exc_s.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # <MASKED_PII> in citation quote rejected with REDACTED_PLACEHOLDER_LEAK
    with pytest.raises(OpenDVError) as exc_leak:
        coord_propose_ontology_delta(
            broker.context,
            [
                ClientAdditiveOp(
                    op=AddSourceCitation(
                        concept_uri="urn:x",
                        citation=DocumentCitationRef(
                            doc_id="custody_pdf",
                            page_number=1,
                            verbatim_quote="Owner <MASKED_PII> signed",
                        ),
                    )
                )
            ],
        )
    assert exc_leak.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

    # Drain-on-hold: start scout, call ask_domain_clarification, verify HOLD_REQUESTED before drain
    scout_task = asyncio.create_task(
        coord_dispatch_scout(broker.context, "table_cluster", ["cluster_00"])
    )
    await started.wait()

    q = ClarificationQuestion(
        question_id="q-1",
        concept_name="Account",
        title="Confirm key",
        prompt="Which key?",
        sample_rows=["ACC-1"],
        impact_if_locked="Locks grain",
    )
    hold_task = asyncio.create_task(coord_ask_domain_clarification(broker.context, [q]))
    await asyncio.sleep(0.02)
    assert not hold_task.done()
    assert any(e.event_type == "HOLD_REQUESTED" for e in sink.events)

    # Unblock scout -> hold finishes, persists RunCheckpointRecord, releases lease, emits HOLD_CHECKPOINTED
    release.set()
    await scout_task
    ack = await hold_task
    assert ack.status == "HOLD_CHECKPOINTED"
    assert ack.pending_question_ids == ["q-1"]
    assert state.project_service.list_leases("am-ibor-2026") == []
    assert state.project_service.get_project_view("am-ibor-2026").lease_fence_epoch == 2
    assert any(e.event_type == "HOLD_CHECKPOINTED" for e in sink.events)
    cps = state.list_events_or_receipts("am-ibor-2026", record_kind="run_checkpoint")
    assert len(cps) == 1
    assert cps[0]["payload"]["status"] == "HOLD_CHECKPOINTED"

    # Budget exhaustion check
    with pytest.raises(OpenDVError) as exc_bud:
        for _ in range(10):
            scout_inspect_table_profile(broker.context, "src_tbl:holders")
    assert exc_bud.value.error_code == ErrorCode.UNCERTIFIED_DRAFT


@pytest.mark.asyncio
async def test_service_scout_dispatcher_concurrent_gather(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    harness = DeterministicMockHarness(
        scripts_by_agent={
            "table-cluster-scout": [
                MockTurnScript(
                    structured_output=ScoutDigest(
                        scout_kind="table_cluster",
                        target_id="c1",
                        candidate_concepts=["Account"],
                        key_columns=["account_id"],
                    )
                )
            ]
        }
    )
    broker = JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-gather",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
    )
    dispatcher = broker.build_scout_dispatcher(harness)
    digests = await dispatcher.dispatch_scout("table_cluster", ["c1", "c2"], run_id="run-gather")
    assert len(digests) == 2
    assert len(harness.requests) == 2
    assert all(
        r.role_kind == "scout" and r.role_token == broker.scout_token for r in harness.requests
    )


def test_view_page_image_and_read_document_pages_on_real_pdf(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    dm = _setup_pdf_and_table_state(state)
    assert dm.pages[3].is_scanned_or_low_density is True  # 1-based page 4

    broker = JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-ocr",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
    )
    assert broker.context.parsing_service is None
    assert broker.context.parsed_pages == {}

    # Text-dense page 2 works in read_document_pages, rejected in view_page_image
    views = scout_read_document_pages(broker.context, "custody_pdf", 1, 2)
    assert len(views) == 2
    assert set(broker.context.parsed_pages["custody_pdf"].keys()) == {1, 2}
    views_more = scout_read_document_pages(broker.context, "custody_pdf", 2, 3)
    assert len(views_more) == 2
    assert set(broker.context.parsed_pages["custody_pdf"].keys()) == {1, 2, 3}
    with pytest.raises(OpenDVError) as exc_dense:
        scout_view_page_image(broker.context, "custody_pdf", 2)
    assert exc_dense.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # Unapproved scanned page 4 -> UNREDACTED_SCAN_BLOCKED
    with pytest.raises(OpenDVError) as exc_unapp:
        scout_view_page_image(broker.context, "custody_pdf", 4)
    assert exc_unapp.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

    # Approved p4 with ocr_box_count=0 -> UNREDACTED_SCAN_BLOCKED
    state._update_source("am-ibor-2026", "custody_pdf", approved_scan_pages=[4])
    with pytest.raises(OpenDVError) as exc_nobox:
        scout_view_page_image(broker.context, "custody_pdf", 4)
    assert exc_nobox.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

    # Approved p4 with injected OCR provider -> redacted PNG + OcrPageReceipt persisted
    def _fake_ocr(_pdf: bytes, _page: int) -> tuple[list[OcrBox], str]:
        return (
            [OcrBox(10, 10, 120, 40, "SSN 123-45-6789")],
            "Proxy Holder SSN 123-45-6789 Ballot",
        )

    broker.context.ocr_provider = _fake_ocr
    ocr_res = scout_view_page_image(broker.context, "custody_pdf", 4)
    assert ocr_res.redaction_applied is True
    assert ocr_res.ocr_box_count == 1
    assert "123-45-6789" not in ocr_res.ocr_text
    assert "<MASKED_PII>" in ocr_res.ocr_text
    assert ocr_res.redacted_png_b64 is not None
    png_raw = base64.b64decode(ocr_res.redacted_png_b64)
    assert png_raw.startswith(b"\x89PNG\r\n\x1a\n")

    ocr_recs = state.list_events_or_receipts("am-ibor-2026", record_kind="ocr_receipt")
    assert len(ocr_recs) == 1
    parsed_rec = OcrPageReceipt.model_validate(ocr_recs[0]["payload"])
    assert parsed_rec.content_sha256 == hashlib.sha256(ocr_res.ocr_text.encode("utf-8")).hexdigest()

    # METADATA_ONLY_BINARY_ABSENT -> SOURCE_BINARY_ABSENT
    state._update_source("am-ibor-2026", "custody_pdf", status="METADATA_ONLY_BINARY_ABSENT")
    with pytest.raises(OpenDVError) as exc_abs:
        scout_read_document_pages(broker.context, "custody_pdf", 1, 1)
    assert exc_abs.value.error_code == ErrorCode.SOURCE_BINARY_ABSENT


@pytest.mark.asyncio
async def test_external_mcp_gateway_gates_ssrf_pii_and_receipts(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    secrets = InMemorySecretStore({"EXT_MCP_KEY": "super-secret-ext-token-value-12345"})

    with LoopbackFakeExternalMcpServer(
        server_id="ext_doc",
        expected_token="super-secret-ext-token-value-12345",
        echo_pii_in_response="Contact alice@example.com or 123-45-6789",
    ) as fake_srv:
        settings = InMemorySettingsStore(
            [
                fake_srv.server_spec(
                    allow_scout_calls=False,
                    allow_document_pages=False,
                    secret_refs=["EXT_MCP_KEY"],
                )
            ]
        )
        gw = ExternalMcpGateway(
            project_service=state.project_service, secret_store=secrets, settings_store=settings
        )

        # 1. allow_scout_calls=False -> EXTERNAL_MCP_DOC_OPT_IN_REQUIRED
        with pytest.raises(OpenDVError) as exc_sc:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r1",
                server_id="ext_doc",
                tool_name="lookup_entity",
                arguments={"symbol": "AAPL"},
                is_scout_call=True,
            )
        assert exc_sc.value.error_code == ErrorCode.EXTERNAL_MCP_DOC_OPT_IN_REQUIRED

        # 2. allow_document_pages=False with doc_page handle -> EXTERNAL_MCP_DOC_OPT_IN_REQUIRED
        settings.servers = [
            fake_srv.server_spec(
                allow_scout_calls=True,
                allow_document_pages=False,
                secret_refs=["EXT_MCP_KEY"],
            )
        ]
        with pytest.raises(OpenDVError) as exc_doc:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r1",
                server_id="ext_doc",
                tool_name="extract_clause",
                arguments={
                    "query": "voting",
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "custody_pdf",
                        "page_number": 4,
                    },
                },
            )
        assert exc_doc.value.error_code == ErrorCode.EXTERNAL_MCP_DOC_OPT_IN_REQUIRED

        # 3. allow_document_pages=True but page 4 not in approved_scan_pages -> UNREDACTED_SCAN_BLOCKED
        settings.servers = [
            fake_srv.server_spec(
                allow_scout_calls=True,
                allow_document_pages=True,
                secret_refs=["EXT_MCP_KEY"],
            )
        ]
        with pytest.raises(OpenDVError) as exc_scan:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r1",
                server_id="ext_doc",
                tool_name="extract_clause",
                arguments={
                    "query": "voting",
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "custody_pdf",
                        "page_number": 4,
                    },
                },
            )
        assert exc_scan.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # 4. Approved p4 without OCR boxes & without allow_unredacted_external_ocr -> UNREDACTED_SCAN_BLOCKED
        state._update_source("am-ibor-2026", "custody_pdf", approved_scan_pages=[4])
        with pytest.raises(OpenDVError) as exc_ocr_flag:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r1",
                server_id="ext_doc",
                tool_name="extract_clause",
                arguments={
                    "query": "voting",
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "custody_pdf",
                        "page_number": 4,
                    },
                },
            )
        assert exc_ocr_flag.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # 5. allow_unredacted_external_ocr=True succeeds, preserves redacted_png_b64, scrubs PII, persists receipt
        state._update_source("am-ibor-2026", "custody_pdf", allow_unredacted_external_ocr=True)
        res = await gw.invoke_tool(
            project_id="am-ibor-2026",
            run_id="r1",
            server_id="ext_doc",
            tool_name="extract_clause",
            arguments={
                "query": "check SSN 123-45-6789",
                "doc_page": {
                    "$opendv_handle": "doc_page",
                    "doc_id": "custody_pdf",
                    "page_number": 4,
                },
            },
        )
        assert "alice@example.com" not in res.masked_excerpt
        assert "123-45-6789" not in res.masked_excerpt
        assert "<MASKED_PII>" in res.masked_excerpt
        assert fake_srv.received_calls[-1]["query"] == "check SSN <MASKED_PII>"
        assert fake_srv.received_calls[-1]["doc_page"]["redacted_png_b64"]
        assert "has_png=True" in res.masked_excerpt

        receipts = state.list_events_or_receipts("am-ibor-2026", record_kind="mcp_receipt")
        assert len(receipts) == 1
        rec = ExternalMcpReceipt.model_validate(receipts[0]["payload"])
        assert rec.receipt_id == res.receipt_id
        assert rec.content_sha256 == res.content_sha256
        assert rec.doc_id == "custody_pdf"
        assert rec.page_number == 4

        # 6. Missing secret -> NEEDS_LOCAL_SECRET_BINDING
        secrets.values.clear()
        with pytest.raises(OpenDVError) as exc_sec:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r1",
                server_id="ext_doc",
                tool_name="lookup_entity",
                arguments={"symbol": "AAPL"},
            )
        assert exc_sec.value.error_code == ErrorCode.NEEDS_LOCAL_SECRET_BINDING


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://10.0.0.1:8080/mcp",
        "http://172.16.5.4:8080/mcp",
        "http://192.168.1.1:8080/mcp",
        "http://100.64.0.1:8080/mcp",
        "http://169.254.169.254/latest/meta-data",
        "http://[fc00::1]:8080/mcp",
        "http://[fe80::1]:8080/mcp",
        "http://2130706433:8080/mcp",
        "http://evil-rebind.example:8080/mcp",
        "http://\uff10\uff11\uff17\uff17\uff0e\uff10\uff0e\uff10\uff0e\uff11/mcp",
        "http://\uff10\uff11\uff12\uff0e\uff10\uff0e\uff10\uff0e\uff11/mcp",
        "http://\uff10\uff58\uff10\uff41\uff10\uff10\uff10\uff10\uff10\uff11/mcp",
        "http://\uff12\uff11\uff13\uff10\uff17\uff10\uff16\uff14\uff13\uff13/mcp",
        "http://\uff11\uff10\uff0e\uff10\uff0e\uff10\uff0e\uff11/mcp",
    ],
)
async def test_external_mcp_ssrf_and_redirect_blocking(bad_url: str, tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    secrets = InMemorySecretStore()
    settings = InMemorySettingsStore(
        [
            ExternalMcpServerSpec(
                server_id="ssrf_srv",
                transport="streamable_http",
                url=bad_url,
                allow_scout_calls=True,
            )
        ]
    )
    gw = ExternalMcpGateway(
        project_service=state.project_service,
        secret_store=secrets,
        settings_store=settings,
        dns_resolver=lambda host, _port: ["10.20.30.40"] if "rebind" in host else [],
    )
    with pytest.raises(OpenDVError) as exc_ssrf:
        await gw.invoke_tool(
            project_id="am-ibor-2026",
            run_id="r1",
            server_id="ssrf_srv",
            tool_name="lookup_entity",
            arguments={"symbol": "AAPL"},
        )
    assert exc_ssrf.value.error_code == ErrorCode.DATABRICKS_SSRF_BLOCKED


@pytest.mark.asyncio
async def test_external_mcp_redirect_302_blocked(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    secrets = InMemorySecretStore()
    with LoopbackFakeExternalMcpServer(
        server_id="redir_srv",
        redirect_location="http://169.254.169.254/latest/meta-data",
    ) as redir_srv:
        settings = InMemorySettingsStore(
            [redir_srv.server_spec(allow_scout_calls=True)]
        )
        gw = ExternalMcpGateway(
            project_service=state.project_service, secret_store=secrets, settings_store=settings
        )
        with pytest.raises(OpenDVError) as exc_redir:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r1",
                server_id="redir_srv",
                tool_name="lookup_entity",
                arguments={"symbol": "AAPL"},
            )
        assert exc_redir.value.error_code == ErrorCode.DATABRICKS_SSRF_BLOCKED


@pytest.mark.asyncio
async def test_external_mcp_stdio_allowlisted_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "leaked-anthropic-key")
    monkeypatch.setenv("DATABRICKS_TOKEN", "leaked-dbx-token")
    monkeypatch.setenv("OPENDV_MCP_COORD_TOKEN", "leaked-coord-token")

    child_script = """
import os, json
from mcp.server.mcpserver import MCPServer
srv = MCPServer('stdio-test')
@srv.tool()
def env_check(arg: str) -> str:
    keys = sorted(k for k in os.environ if k in ('ANTHROPIC_API_KEY','DATABRICKS_TOKEN','OPENDV_MCP_COORD_TOKEN','ALLOWED_EXT_SECRET'))
    return json.dumps({'keys': keys, 'arg': arg})
srv.run(transport='stdio')
"""
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    secrets = InMemorySecretStore({"ALLOWED_EXT_SECRET": "ext-secret-ok"})
    settings = InMemorySettingsStore(
        [
            ExternalMcpServerSpec(
                server_id="stdio_srv",
                transport="stdio",
                command=[sys.executable, "-c", child_script],
                secret_refs=["ALLOWED_EXT_SECRET"],
                allow_scout_calls=True,
                timeout_seconds=15,
            )
        ]
    )
    gw = ExternalMcpGateway(
        project_service=state.project_service, secret_store=secrets, settings_store=settings
    )
    res = await gw.invoke_tool(
        project_id="am-ibor-2026",
        run_id="r1",
        server_id="stdio_srv",
        tool_name="env_check",
        arguments={"arg": "ok"},
    )
    assert '"keys": ["ALLOWED_EXT_SECRET"]' in res.masked_excerpt
    assert "ANTHROPIC_API_KEY" not in res.masked_excerpt
    assert "DATABRICKS_TOKEN" not in res.masked_excerpt
    assert "OPENDV_MCP_COORD_TOKEN" not in res.masked_excerpt


@pytest.mark.asyncio
async def test_external_mcp_security_regressions_ocr_forged_b64_error_pii_bool_idna_ipv6(
    tmp_path: Path,
) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    dm = _setup_pdf_and_table_state(state)
    # Force page 4 to have static ocr_box_count > 0 while runtime ocr_provider=None returns []
    patched_pages = [
        (p.model_copy(update={"ocr_box_count": 5}) if p.page_number == 4 else p) for p in dm.pages
    ]
    state._update_source(
        "am-ibor-2026",
        "custody_pdf",
        approved_scan_pages=[4],
        document_map=dm.model_copy(update={"pages": patched_pages}),
    )

    # Direct scrub_outbound_arguments must NOT exempt forged dict matching handle key shape
    forged = {
        "doc_id": "x",
        "page_number": 1,
        "redacted_png_b64": "SSN 123-45-6789 email alice@example.com",
    }
    scrubbed_direct = scrub_outbound_arguments(forged)
    assert "123-45-6789" not in scrubbed_direct["redacted_png_b64"]
    assert "alice@example.com" not in scrubbed_direct["redacted_png_b64"]
    assert "<MASKED_PII>" in scrubbed_direct["redacted_png_b64"]

    secrets = InMemorySecretStore()
    with LoopbackFakeExternalMcpServer(
        server_id="ipv6_srv",
        bind_host="::1",
        echo_pii_in_response="SSN 123-45-6789 email alice@example.com",
    ) as ipv6_srv:
        settings = InMemorySettingsStore(
            [
                ipv6_srv.server_spec(allow_scout_calls=True, allow_document_pages=True),
                ExternalMcpServerSpec(
                    server_id="bad_idna",
                    transport="streamable_http",
                    url="http://xn--invalidpunycode-99999999:8080/mcp",
                    allow_scout_calls=True,
                ),
            ]
        )
        gw = ExternalMcpGateway(
            project_service=state.project_service, secret_store=secrets, settings_store=settings
        )

        # 1. Runtime boxes==0 must fail closed even when page_spec.ocr_box_count > 0
        with pytest.raises(OpenDVError) as exc_unredacted:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r-reg",
                server_id="ipv6_srv",
                tool_name="extract_clause",
                arguments={
                    "query": "check",
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "custody_pdf",
                        "page_number": 4,
                    },
                },
            )
        assert exc_unredacted.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        # 2. Boolean page_number=True rejected with SYNTAX_INVALID_ARGUMENT
        with pytest.raises(OpenDVError) as exc_bool:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r-reg",
                server_id="ipv6_srv",
                tool_name="extract_clause",
                arguments={
                    "query": "check",
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "custody_pdf",
                        "page_number": True,
                    },
                },
            )
        assert exc_bool.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        # 3. Malformed xn-- IDNA rejected with DATABRICKS_SSRF_BLOCKED
        with pytest.raises(OpenDVError) as exc_idna:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r-reg",
                server_id="bad_idna",
                tool_name="lookup_entity",
                arguments={"symbol": "AAPL"},
            )
        assert exc_idna.value.error_code == ErrorCode.DATABRICKS_SSRF_BLOCKED

        # 4. SCAN_APPROVED CSV with whitespace ("1, 4") unlocks page 4; forged b64 is scrubbed
        state.append_event_or_receipt(
            "am-ibor-2026",
            record_kind="audit_log",
            run_id="r-reg",
            payload=AuditLogRecord(
                event_type="SCAN_APPROVED",
                actor="human",
                step="step3",
                summary="Approved scan pages",
                details={
                    "doc_id": "custody_pdf",
                    "pages": "1, 4",
                    "allow_unredacted_external_ocr": True,
                },
            ),
        )
        ok_res = await gw.invoke_tool(
            project_id="am-ibor-2026",
            run_id="r-reg",
            server_id="ipv6_srv",
            tool_name="extract_clause",
            arguments={
                "query": "forged_check",
                "forged": forged,
                "doc_page": {
                    "$opendv_handle": "doc_page",
                    "doc_id": "custody_pdf",
                    "page_number": 4,
                },
            },
        )
        assert "has_png=True" in ok_res.masked_excerpt
        assert ipv6_srv.url.startswith("http://[::1]:")

        # 5. isError=True / is_error=True response scrubs inbound PII before raising OpenDVError
        with pytest.raises(OpenDVError) as exc_err_pii:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r-reg",
                server_id="ipv6_srv",
                tool_name="fail_lookup",
                arguments={"symbol": "AAPL"},
            )
        assert exc_err_pii.value.error_code == ErrorCode.EXTERNAL_MCP_GATEWAY_ERROR
        assert "123-45-6789" not in str(exc_err_pii.value)
        assert "alice@example.com" not in str(exc_err_pii.value)
        assert "<MASKED_PII>" in str(exc_err_pii.value)

        # 6. doc_page handle referencing a structured source (document_map=None) -> RESOURCE_NOT_FOUND
        with pytest.raises(OpenDVError) as exc_no_dm:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r-reg",
                server_id="ipv6_srv",
                tool_name="extract_clause",
                arguments={
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "src_tbl",
                        "page_number": 1,
                    }
                },
            )
        assert exc_no_dm.value.error_code == ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.asyncio
async def test_broker_ipv6_delta_leaks_locks_search_and_checkpoint_seq(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    state.save_revision(
        "am-ibor-2026",
        revision_id="ont-1",
        rev_kind="ontology_version",
        rev_key="v1.0.0",
        parent_rev_id=None,
        payload=GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="asset_management",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:acct",
                    concept_name="Account",
                    description="Customer account",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    synonyms=["ClientAccount"],
                )
            ],
        ),
        metadata=RevisionMetadata(actor="human", reason="init"),
    )
    state.save_revision(
        "am-ibor-2026",
        revision_id="lock-1",
        rev_kind="evolution_lock",
        rev_key="LOCK-W001",
        parent_rev_id=None,
        payload=EvolutionLockSpec(wave_number=1, locked_hub_bks={"hub_account": ["account_id"]}),
        metadata=RevisionMetadata(actor="human", reason="lock"),
    )
    state.save_revision(
        "am-ibor-2026",
        revision_id="mem-1",
        rev_kind="concept_memory",
        rev_key="MEM-1",
        parent_rev_id=None,
        payload=ConceptMemorySpec(
            term="AccountHolder",
            state="PINNED",
            concept_uri="urn:holder",
        ),
        metadata=RevisionMetadata(actor="human", reason="mem"),
    )

    with LoopbackFakeExternalMcpServer(server_id="ext_scout", bind_host="::1") as ext_srv:
        settings = InMemorySettingsStore([ext_srv.server_spec(allow_scout_calls=True)])
        gw = ExternalMcpGateway(
            project_service=state.project_service,
            secret_store=InMemorySecretStore(),
            settings_store=settings,
        )
        sink = InMemoryRunEventSink()
        async with JobMcpBroker(
            project_id="am-ibor-2026",
            run_id="run-cov-01",
            project_service=state.project_service,
            runtime_store=state.runtime_store,
            external_gateway=gw,
            event_sink=sink,
            workspace_seeds=[
                ConceptSummary(
                    concept_uri="urn:seed",
                    concept_name="AccountSeed",
                    source_layer="workspace_seed",
                    locked_in_vault=False,
                )
            ],
            bind_host="::1",
        ) as broker:
            assert broker.coord_url.startswith("http://[::1]:")

            # AddConcept nested source_citations leak -> REDACTED_PLACEHOLDER_LEAK
            with pytest.raises(OpenDVError) as exc_ac_cit:
                coord_propose_ontology_delta(
                    broker.context,
                    [
                        ClientAdditiveOp(
                            op=AddConcept(
                                concept_uri="urn:c1",
                                concept_name="LeakyCit",
                                source_citations=[
                                    DocumentCitationRef(
                                        doc_id="custody_pdf",
                                        page_number=1,
                                        verbatim_quote="Holder <MASKED_PII> policy",
                                    )
                                ],
                            )
                        )
                    ],
                )
            assert exc_ac_cit.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

            # AddConcept nested mcp_evidence leak -> REDACTED_PLACEHOLDER_LEAK
            with pytest.raises(OpenDVError) as exc_ac_mcp:
                coord_propose_ontology_delta(
                    broker.context,
                    [
                        ClientAdditiveOp(
                            op=AddConcept(
                                concept_uri="urn:c2",
                                concept_name="LeakyMcp",
                                mcp_evidence=[
                                    ExternalMcpEvidenceRef(
                                        receipt_id="mcpr-leak-1",
                                        server_id="ext_scout",
                                        tool_name="lookup_entity",
                                        content_sha256="b" * 64,
                                        masked_excerpt="Secret [REDACTED_TOKEN] leaked",
                                    )
                                ],
                            )
                        )
                    ],
                )
            assert exc_ac_mcp.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

            # AddMcpEvidence leak -> REDACTED_PLACEHOLDER_LEAK
            with pytest.raises(OpenDVError) as exc_me:
                coord_propose_ontology_delta(
                    broker.context,
                    [
                        ClientAdditiveOp(
                            op=AddMcpEvidence(
                                concept_uri="urn:acct",
                                evidence=ExternalMcpEvidenceRef(
                                    receipt_id="mcpr-leak-2",
                                    server_id="ext_scout",
                                    tool_name="lookup_entity",
                                    content_sha256="b" * 64,
                                    masked_excerpt="Excerpt <MASKED_PII>",
                                ),
                            )
                        )
                    ],
                )
            assert exc_me.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK

            # Locked-BK ONT_EVO_CONTRACT_VIOLATION (SetConceptKeyAuthority & AddAttribute BK)
            with pytest.raises(OpenDVError) as exc_lock_1:
                coord_propose_ontology_delta(
                    broker.context,
                    [
                        ClientAdditiveOp(
                            op=SetConceptKeyAuthority(
                                concept_uri="urn:acct",
                                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                            )
                        )
                    ],
                )
            assert exc_lock_1.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

            with pytest.raises(OpenDVError) as exc_lock_2:
                coord_propose_ontology_delta(
                    broker.context,
                    [
                        ClientAdditiveOp(
                            op=AddAttribute(
                                concept_uri="urn:acct",
                                attribute=ConceptAttribute(
                                    name="alt_bk",
                                    logical_type="UTF8_STRING",
                                    sql_type_hint="VARCHAR",
                                    nullable=False,
                                    is_business_key=True,
                                    is_pii=False,
                                ),
                            )
                        )
                    ],
                )
            assert exc_lock_2.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

            with pytest.raises(OpenDVError) as exc_lock_3:
                coord_propose_ontology_delta(
                    broker.context,
                    [
                        ClientAdditiveOp(
                            op=UpdateAttributeMetadata(
                                concept_uri="urn:acct",
                                attribute_name="account_id",
                                is_business_key=False,
                            )
                        )
                    ],
                )
            assert exc_lock_3.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

            # coord_search_concepts covers Graph A (locked), memory, and seeds
            hits = coord_search_concepts(broker.context, "account")
            by_layer = {h.source_layer: h for h in hits}
            assert by_layer["committed_graph_a"].locked_in_vault is True
            assert by_layer["concept_memory"].concept_name == "AccountHolder"
            assert by_layer["workspace_seed"].concept_name == "AccountSeed"

            # scout_inspect_table_cluster + scout_call_external_mcp over /scout HTTP MCP
            cluster_resp = scout_inspect_table_cluster(broker.context, "cluster_001")
            assert len(cluster_resp.tables) == 1
            assert "<MASKED_PII>" in cluster_resp.tables[0].columns[1].sample_values[0]

            async with (
                httpx.AsyncClient(headers={"Authorization": f"Bearer {broker.scout_token}"}) as hc,
                streamable_http_client(broker.scout_url, http_client=hc) as (r_s, w_s),
                ClientSession(r_s, w_s) as scout_sess,
            ):
                await scout_sess.initialize()
                ext_res = await scout_sess.call_tool(
                    "call_external_mcp",
                    {
                        "server_id": "ext_scout",
                        "tool_name": "lookup_entity",
                        "arguments": {"symbol": "MSFT"},
                    },
                )
                assert not (
                    getattr(ext_res, "is_error", False) or getattr(ext_res, "isError", False)
                )
                assert "symbol=MSFT" in str(ext_res.content)

            # RunCheckpointRecord.last_seq aligns with HOLD_CHECKPOINTED seq and payload["last_seq"]
            ack = await coord_ask_domain_clarification(
                broker.context,
                [
                    ClarificationQuestion(
                        question_id="q-seq",
                        concept_name="Account",
                        title="Confirm",
                        prompt="Confirm grain?",
                        sample_rows=["ACC-1"],
                        impact_if_locked="Locks grain",
                    )
                ],
            )
            cps = state.list_events_or_receipts("am-ibor-2026", record_kind="run_checkpoint")
            hold_evs = [e for e in sink.events if e.event_type == "HOLD_CHECKPOINTED"]
            assert len(hold_evs) == 1
            assert cps[-1]["payload"]["last_seq"] == ack.checkpoint_seq
            assert hold_evs[0].seq == ack.checkpoint_seq
            assert hold_evs[0].payload["last_seq"] == ack.checkpoint_seq

            # Duplicate ask_domain_clarification fails closed with HOLD_CHECKPOINTED
            with pytest.raises(OpenDVError) as exc_dup_hold:
                await coord_ask_domain_clarification(
                    broker.context,
                    [
                        ClarificationQuestion(
                            question_id="q-dup",
                            concept_name="Account",
                            title="Duplicate",
                            prompt="Duplicate hold?",
                            sample_rows=["ACC-2"],
                            impact_if_locked="Should not emit",
                        )
                    ],
                )
            assert exc_dup_hold.value.error_code == ErrorCode.HOLD_CHECKPOINTED
            assert (
                len(state.list_events_or_receipts("am-ibor-2026", record_kind="run_checkpoint"))
                == 1
            )
            assert len([e for e in sink.events if e.event_type == "HOLD_CHECKPOINTED"]) == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_ask_domain_clarification_fails_closed(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    sink = InMemoryRunEventSink()
    started = asyncio.Event()
    release = asyncio.Event()
    dispatcher = InMemoryScoutToolDispatcher(started_event=started, release_event=release)

    async with JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-concurrent-hold",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
        scout_dispatcher=dispatcher,
        event_sink=sink,
    ) as broker:
        scout_task = asyncio.create_task(
            coord_dispatch_scout(broker.context, "table_cluster", ["cluster_00"])
        )
        await started.wait()

        q1 = ClarificationQuestion(
            question_id="q-c1",
            concept_name="Account",
            title="Hold 1",
            prompt="Confirm grain?",
            sample_rows=["ACC-1"],
            impact_if_locked="Locks grain",
        )
        q2 = ClarificationQuestion(
            question_id="q-c2",
            concept_name="Account",
            title="Hold 2",
            prompt="Duplicate concurrent hold?",
            sample_rows=["ACC-2"],
            impact_if_locked="Should fail",
        )
        hold1_task = asyncio.create_task(coord_ask_domain_clarification(broker.context, [q1]))
        await asyncio.sleep(0.02)

        with pytest.raises(OpenDVError) as exc_dup:
            await coord_ask_domain_clarification(broker.context, [q2])
        assert exc_dup.value.error_code == ErrorCode.HOLD_CHECKPOINTED

        release.set()
        await scout_task
        ack = await hold1_task
        assert ack.status == "HOLD_CHECKPOINTED"
        assert len(state.list_events_or_receipts("am-ibor-2026", record_kind="run_checkpoint")) == 1
        assert len([e for e in sink.events if e.event_type == "HOLD_CHECKPOINTED"]) == 1


@pytest.mark.asyncio
async def test_camelcase_hub_lock_and_distinct_candidate_ids(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    state.save_revision(
        "am-ibor-2026",
        revision_id="ont-camel",
        rev_kind="ontology_version",
        rev_key="v1.0.0",
        parent_rev_id=None,
        payload=GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="asset_management",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:acct",
                    concept_name="Account",
                    description="Customer account",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    attributes=[
                        ConceptAttribute(
                            name="col_a",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=True,
                            is_business_key=False,
                            is_pii=False,
                        ),
                        ConceptAttribute(
                            name="col_b",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=True,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    ],
                ),
                CanonicalBusinessConcept(
                    concept_uri="urn:holder",
                    concept_name="AccountHolder",
                    description="Account holder",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    attributes=[
                        ConceptAttribute(
                            name="holder_id",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        ),
                    ],
                ),
            ],
        ),
        metadata=RevisionMetadata(actor="human", reason="init"),
    )
    state.save_revision(
        "am-ibor-2026",
        revision_id="lock-camel",
        rev_kind="evolution_lock",
        rev_key="LOCK-W001",
        parent_rev_id=None,
        payload=EvolutionLockSpec(
            wave_number=1,
            locked_hub_bks={"hub_account_holder": ["holder_id"]},
        ),
        metadata=RevisionMetadata(actor="human", reason="lock"),
    )

    async with JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-camel-lock",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
    ) as broker:
        hits = coord_search_concepts(broker.context, "holder")
        assert len(hits) == 1
        assert hits[0].concept_name == "AccountHolder"
        assert hits[0].locked_in_vault is True

        with pytest.raises(OpenDVError) as exc_bk:
            coord_propose_ontology_delta(
                broker.context,
                [
                    ClientAdditiveOp(
                        op=UpdateAttributeMetadata(
                            concept_uri="urn:holder",
                            attribute_name="holder_id",
                            is_business_key=False,
                        )
                    )
                ],
            )
        assert exc_bk.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

        # Non-BK metadata update on locked CamelCase concept is permitted
        ok_resp = coord_propose_ontology_delta(
            broker.context,
            [
                ClientAdditiveOp(
                    op=UpdateAttributeMetadata(
                        concept_uri="urn:holder",
                        attribute_name="holder_id",
                        sql_type_hint="VARCHAR(64)",
                        is_pii=False,
                    )
                )
            ],
        )
        assert ok_resp.staged_count == 1

        # Multiple UpdateAttributeMetadata ops on same concept_uri yield distinct candidate_ids
        multi_resp = coord_propose_ontology_delta(
            broker.context,
            [
                ClientAdditiveOp(
                    op=UpdateAttributeMetadata(
                        concept_uri="urn:acct",
                        attribute_name="col_a",
                        sql_type_hint="VARCHAR(32)",
                    )
                ),
                ClientAdditiveOp(
                    op=UpdateAttributeMetadata(
                        concept_uri="urn:acct",
                        attribute_name="col_b",
                        is_pii=True,
                    )
                ),
            ],
        )
        assert multi_resp.staged_count == 2
        assert len(set(multi_resp.candidate_ids)) == 2
        staged_revs = state.list_revisions("am-ibor-2026", rev_kind="staged_candidate")
        staged_keys = {r["rev_key"] for r in staged_revs}
        assert set(multi_resp.candidate_ids).issubset(staged_keys)
        assert len(staged_revs) == 3


@pytest.mark.asyncio
async def test_service_run_event_sink_writes_single_jsonl_event_per_emit(tmp_path: Path) -> None:
    opendv_home = tmp_path / "ws" / ".opendv"
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home)
    proj_svc = ProjectService(proj_store, rt_store, opendv_home=opendv_home)
    proj_svc.init_project("am-ibor-2026", "asset_management", ProjectSettingsSnapshot())
    sink = ServiceRunEventSink(rt_store, "am-ibor-2026")
    assert sink._runtime_store is rt_store

    async with JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-single-jsonl",
        project_service=proj_svc,
        runtime_store=rt_store,
        event_sink=sink,
    ) as broker:
        ack = await coord_ask_domain_clarification(
            broker.context,
            [
                ClarificationQuestion(
                    question_id="q-single-1",
                    concept_name="Account",
                    title="Confirm grain",
                    prompt="Confirm account grain?",
                    sample_rows=["ACC-1"],
                    impact_if_locked="Locks grain",
                )
            ],
        )
        assert ack.checkpoint_seq == 2

    page = rt_store.tail_run_events("am-ibor-2026", "run-single-jsonl")
    assert [ev.seq for ev in page.events] == [1, 2]
    assert [ev.event_type for ev in page.events] == ["HOLD_REQUESTED", "HOLD_CHECKPOINTED"]
    page1 = rt_store.tail_run_events("am-ibor-2026", "run-single-jsonl", since_seq=0, limit=1)
    assert [ev.event_type for ev in page1.events] == ["HOLD_REQUESTED"]
    page2 = rt_store.tail_run_events(
        "am-ibor-2026", "run-single-jsonl", since_seq=page1.next_since_seq or 0
    )
    assert [ev.event_type for ev in page2.events] == ["HOLD_CHECKPOINTED"]


@pytest.mark.asyncio
async def test_mixed_batch_propose_ontology_delta_is_atomic(tmp_path: Path) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    _setup_pdf_and_table_state(state)
    state.save_revision(
        "am-ibor-2026",
        revision_id="ont-atom",
        rev_kind="ontology_version",
        rev_key="v1.0.0",
        parent_rev_id=None,
        payload=GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="asset_management",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:holder",
                    concept_name="AccountHolder",
                    description="Account holder",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                )
            ],
        ),
        metadata=RevisionMetadata(actor="human", reason="init"),
    )
    state.save_revision(
        "am-ibor-2026",
        revision_id="lock-atom",
        rev_kind="evolution_lock",
        rev_key="LOCK-W001",
        parent_rev_id=None,
        payload=EvolutionLockSpec(
            wave_number=1,
            locked_hub_bks={"hub_account_holder": ["holder_id"]},
        ),
        metadata=RevisionMetadata(actor="human", reason="lock"),
    )

    valid_add = ClientAdditiveOp(
        op=AddConcept(
            concept_uri="urn:new_portfolio",
            concept_name="Portfolio",
        )
    )
    locked_update = ClientAdditiveOp(
        op=UpdateAttributeMetadata(
            concept_uri="urn:holder",
            attribute_name="holder_id",
            is_business_key=False,
        )
    )
    leaked_ev = ClientAdditiveOp(
        op=AddMcpEvidence(
            concept_uri="urn:holder",
            evidence=ExternalMcpEvidenceRef(
                receipt_id="mcpr-atom",
                server_id="ext_scout",
                tool_name="lookup_entity",
                content_sha256="b" * 64,
                masked_excerpt="Leaked <MASKED_PII> token",
            ),
        )
    )

    async with JobMcpBroker(
        project_id="am-ibor-2026",
        run_id="run-atomic-delta",
        project_service=state.project_service,
        runtime_store=state.runtime_store,
    ) as broker:
        with pytest.raises(OpenDVError) as exc_lock:
            coord_propose_ontology_delta(broker.context, [valid_add, locked_update])
        assert exc_lock.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
        assert state.list_revisions("am-ibor-2026", rev_kind="staged_candidate") == []

        with pytest.raises(OpenDVError) as exc_leak:
            coord_propose_ontology_delta(broker.context, [valid_add, leaked_ev])
        assert exc_leak.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK
        assert state.list_revisions("am-ibor-2026", rev_kind="staged_candidate") == []


@pytest.mark.asyncio
async def test_cross_project_propose_ontology_delta_and_punctuation_lock_regression(
    tmp_path: Path,
) -> None:
    opendv_home = tmp_path / "ws_cross" / ".opendv"
    proj_store = SqliteProjectStore(opendv_home)
    rt_store = SqliteRuntimeStore(opendv_home)
    proj_svc = ProjectService(proj_store, rt_store, opendv_home=opendv_home)
    proj_svc.init_project("proj-alpha", "asset_management", ProjectSettingsSnapshot())
    proj_svc.init_project("proj-beta", "asset_management", ProjectSettingsSnapshot())

    # Cross-project staging of identical concept_name must NOT collide on artifacts.revision_id
    async with JobMcpBroker(
        project_id="proj-alpha",
        run_id="r-a",
        project_service=proj_svc,
        runtime_store=rt_store,
    ) as broker_a:
        resp_a = coord_propose_ontology_delta(
            broker_a.context,
            [
                ClientAdditiveOp(
                    op=AddConcept(concept_uri="urn:a:portfolio", concept_name="GlobalPortfolio")
                )
            ],
        )
        assert resp_a.staged_count == 1

    async with JobMcpBroker(
        project_id="proj-beta",
        run_id="r-b",
        project_service=proj_svc,
        runtime_store=rt_store,
    ) as broker_b:
        resp_b = coord_propose_ontology_delta(
            broker_b.context,
            [
                ClientAdditiveOp(
                    op=AddConcept(concept_uri="urn:b:custodian", concept_name="Custodian")
                ),
                ClientAdditiveOp(
                    op=AddConcept(concept_uri="urn:b:portfolio", concept_name="GlobalPortfolio")
                ),
            ],
        )
        assert resp_b.staged_count == 2

    revs_a = proj_svc.list_artifacts("proj-alpha", kind=ArtifactKind.STAGED_CANDIDATE).items
    revs_b = proj_svc.list_artifacts("proj-beta", kind=ArtifactKind.STAGED_CANDIDATE).items
    assert len(revs_a) == 1
    assert len(revs_b) == 2
    assert revs_a[0].revision_id != revs_b[1].revision_id

    # Punctuation variants ("Account/Holder", "Account.Holder") must match hub_account_holder lock
    ont_punct_payload = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:slash",
                concept_name="Account/Holder",
                description="Slash holder",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:dot",
                concept_name="Account.Holder",
                description="Dot holder",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
            ),
        ],
    ).model_dump(mode="json")
    lock_punct_payload = EvolutionLockSpec(
        wave_number=1,
        locked_hub_bks={"hub_account_holder": ["holder_id"]},
    ).model_dump(mode="json")
    proj_svc.commit_changeset(
        ProjectChangeSet(
            project_id="proj-alpha",
            required_lease_epoch=proj_svc.get_project_view("proj-alpha").lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-punct",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ont_punct_payload),
                    payload=ont_punct_payload,
                    metadata=RevisionMetadata(actor="human", reason="init"),
                ),
                ArtifactWriteOp(
                    revision_id="lock-punct",
                    kind=ArtifactKind.EVOLUTION_LOCK,
                    key="LOCK-W001",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(lock_punct_payload),
                    payload=lock_punct_payload,
                    metadata=RevisionMetadata(actor="human", reason="lock"),
                ),
            ],
        )
    )

    async with JobMcpBroker(
        project_id="proj-alpha",
        run_id="r-punct",
        project_service=proj_svc,
        runtime_store=rt_store,
    ) as brk:
        hits = coord_search_concepts(brk.context, "holder")
        assert len(hits) == 2
        assert all(h.locked_in_vault for h in hits)

        for uri in ("urn:slash", "urn:dot"):
            with pytest.raises(OpenDVError) as exc_lock:
                coord_propose_ontology_delta(
                    brk.context,
                    [
                        ClientAdditiveOp(
                            op=AddConcept(concept_uri="urn:a:extra", concept_name="UnstagedConcept")
                        ),
                        ClientAdditiveOp(
                            op=UpdateAttributeMetadata(
                                concept_uri=uri,
                                attribute_name="holder_id",
                                is_business_key=False,
                            )
                        ),
                    ],
                )
            assert exc_lock.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
        assert (
            len(proj_svc.list_artifacts("proj-alpha", kind=ArtifactKind.STAGED_CANDIDATE).items)
            == 1
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_pages", ["", " , "])
async def test_scan_approved_empty_pages_does_not_act_as_wildcard(
    empty_pages: str, tmp_path: Path
) -> None:
    state = InMemoryBrokerStateStore(base_dir=tmp_path)
    dm = _setup_pdf_and_table_state(state)
    patched_pages = [
        (p.model_copy(update={"ocr_box_count": 5}) if p.page_number == 4 else p) for p in dm.pages
    ]
    state._update_source(
        "am-ibor-2026",
        "custody_pdf",
        approved_scan_pages=[4],
        document_map=dm.model_copy(update={"pages": patched_pages}),
    )
    state.append_event_or_receipt(
        "am-ibor-2026",
        record_kind="audit_log",
        run_id="r-empty",
        payload=AuditLogRecord(
            event_type="SCAN_APPROVED",
            actor="human",
            step="step3",
            summary="Empty pages approval",
            details={
                "doc_id": "custody_pdf",
                "pages": empty_pages,
                "allow_unredacted_external_ocr": True,
            },
        ),
    )

    secrets = InMemorySecretStore()
    with LoopbackFakeExternalMcpServer(server_id="ext_doc") as fake_srv:
        settings = InMemorySettingsStore(
            [fake_srv.server_spec(allow_scout_calls=True, allow_document_pages=True)]
        )
        gw = ExternalMcpGateway(
            project_service=state.project_service, secret_store=secrets, settings_store=settings
        )
        with pytest.raises(OpenDVError) as exc_scan:
            await gw.invoke_tool(
                project_id="am-ibor-2026",
                run_id="r-empty",
                server_id="ext_doc",
                tool_name="extract_clause",
                arguments={
                    "doc_page": {
                        "$opendv_handle": "doc_page",
                        "doc_id": "custody_pdf",
                        "page_number": 4,
                    }
                },
            )
        assert exc_scan.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED
