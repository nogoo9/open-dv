"""Tests for the closed 23-kind `ArtifactKind` policies, digest verification, and heads."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ActorKind, ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactDeleteOp,
    ArtifactKind,
    ArtifactWriteOp,
    InputProvenance,
    ProjectChangeSet,
    SourceMutation,
    WaveMutation,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.project._os.proc_fs import local_host_id


def _make_svc(tmp_path: Path) -> ProjectService:
    opendv_home = tmp_path / ".opendv"
    user_state = tmp_path / "user_state"
    host_id = local_host_id(state_dir=user_state)
    return ProjectService(
        SqliteProjectStore(opendv_home),
        SqliteRuntimeStore(opendv_home, host_id=host_id),
        user_state_dir=user_state,
        host_id=host_id,
    )


def _meta(actor: ActorKind = "human") -> RevisionMetadata:
    return RevisionMetadata(actor=actor, reason="policy-test")


def _json_op(
    rev_id: str,
    kind: ArtifactKind,
    key: str,
    payload: dict[str, object],
    *,
    wave_id: str | None = None,
    run_id: str | None = None,
    parent_rev_id: str | None = None,
    deactivate_prior_active: bool = True,
) -> ArtifactWriteOp:
    return ArtifactWriteOp(
        revision_id=rev_id,
        kind=kind,
        key=key,
        wave_id=wave_id,
        run_id=run_id,
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        metadata=_meta(),
        deactivate_prior_active=deactivate_prior_active,
    )


def test_closed_19_artifact_kind_policies_and_invalid_kind_rejection(tmp_path: Path) -> None:
    expected = {
        ArtifactKind.ONTOLOGY: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.VAULT_IR: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.EVOLUTION_LOCK: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.HORIZON_ASSUMPTION: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.CONCEPT_MEMORY: ("project", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.STAGED_CANDIDATE: ("wave", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.ONTOLOGY_PROPOSAL: ("wave", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.VAULT_WAIVER: ("wave", "append_only", False, "core_project_state", "freeze"),
        ArtifactKind.ONTOLOGY_WAIVER: ("wave", "append_only", False, "core_project_state", "freeze"),
        ArtifactKind.SOURCE_PROFILE: ("source", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.DOCUMENT_MAP: ("source", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.SOURCE_ATTACHMENT: ("source", "immutable", True, "full_demo", "freeze"),
        ArtifactKind.TARGET_MANIFEST: ("wave", "append_only", False, "core_project_state", "append_only"),
        ArtifactKind.TARGET_CONFIG: ("project", "mutable", False, "core_project_state", "append_only"),
        ArtifactKind.AUDIT_LOG: ("project", "append_only", False, "core_project_state", "append_only"),
        ArtifactKind.GROUNDING_RECEIPT: ("wave", "append_only", False, "core_project_state", "append_only"),
        ArtifactKind.OCR_RECEIPT: ("source", "append_only", False, "core_project_state", "append_only"),
        ArtifactKind.MCP_RECEIPT: ("run", "append_only", False, "core_project_state", "append_only"),
        ArtifactKind.PROJECT_GLOSSARY: ("project", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.CATALOG_DESCRIPTIONS: ("source", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.GLOSSARY_DRAFT: ("project", "mutable", False, "never", "append_only"),
        ArtifactKind.GLOSSARY_PATCH: ("project", "mutable", False, "never", "append_only"),
        ArtifactKind.MODELING_DECISION: ("project", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.CONFORMANCE_SNAPSHOT: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.MOUNTED_CONTRACT: ("wave", "immutable", False, "core_project_state", "freeze"),
    }
    assert len(ArtifactKind) == 25
    assert set(ARTIFACT_KIND_POLICIES) == set(ArtifactKind)
    assert "core.target_artifact" not in {str(k) for k in ArtifactKind}
    for kind, spec in expected.items():
        assert re.fullmatch(r"core\.[a-z_]+", str(kind))
        pol = ARTIFACT_KIND_POLICIES[kind]
        assert (
            pol.scope,
            pol.mutability,
            pol.is_binary,
            pol.export_policy,
            pol.sealed_wave_policy,
        ) == spec

    with pytest.raises(ValueError):
        ArtifactKind("core.target_artifact")

    svc = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    with pytest.raises(OpenDVError) as exc_bad_kind:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                expected_revisions={"core.unknown_kind:default": None},
            )
        )
    assert exc_bad_kind.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    assert exc_bad_kind.value.context == {"artifact_kind": "core.unknown_kind"}
    svc.close()


def test_artifact_write_op_binary_vs_json_validation() -> None:
    # Binary with payload != None
    with pytest.raises(ValidationError):
        ArtifactWriteOp(
            revision_id="b1",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key="s1",
            content_sha256="a" * 64,
            payload={"x": 1},
            attachment_bytes=b"1",
            attachment_filename="a.csv",
            metadata=_meta(),
        )
    # Binary with blank filename
    with pytest.raises(ValidationError):
        ArtifactWriteOp(
            revision_id="b2",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key="s1",
            content_sha256="a" * 64,
            attachment_bytes=b"1",
            attachment_filename="   ",
            metadata=_meta(),
        )
    # Binary with neither attachment_bytes nor staged_attachment_path
    with pytest.raises(ValidationError):
        ArtifactWriteOp(
            revision_id="b3",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key="s1",
            content_sha256="a" * 64,
            attachment_filename="a.csv",
            metadata=_meta(),
        )
    # Binary with both attachment_bytes and staged_attachment_path
    with pytest.raises(ValidationError):
        ArtifactWriteOp(
            revision_id="b4",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key="s1",
            content_sha256="a" * 64,
            attachment_bytes=b"1",
            staged_attachment_path="a.csv",
            attachment_filename="a.csv",
            metadata=_meta(),
        )
    # JSON with payload=None
    with pytest.raises(ValidationError):
        ArtifactWriteOp(
            revision_id="j1",
            kind=ArtifactKind.ONTOLOGY,
            key="default",
            content_sha256="a" * 64,
            payload=None,
            metadata=_meta(),
        )
    # JSON with attachment fields set
    with pytest.raises(ValidationError):
        ArtifactWriteOp(
            revision_id="j2",
            kind=ArtifactKind.ONTOLOGY,
            key="default",
            content_sha256="a" * 64,
            payload={"k": 1},
            attachment_filename="bad.json",
            metadata=_meta(),
        )


def test_commit_changeset_verifies_jcs_and_binary_digests_fail_closed(tmp_path: Path) -> None:
    svc = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    # Wrong JSON digest fails before any write
    with pytest.raises(OpenDVError) as exc_json:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ont-bad",
                        kind=ArtifactKind.ONTOLOGY,
                        key="default",
                        content_sha256="0" * 64,
                        payload={"a": 1},
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_json.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    assert svc.list_artifacts("p1").total_count == 0

    # Wrong binary digest fails before any file/row write
    with pytest.raises(OpenDVError) as exc_bin:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="att-bad",
                        kind=ArtifactKind.SOURCE_ATTACHMENT,
                        key="s1",
                        content_sha256="f" * 64,
                        attachment_bytes=b"hello",
                        attachment_filename="s1.csv",
                        metadata=_meta(),
                    )
                ],
            )
        )
    assert exc_bin.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    assert svc.list_artifacts("p1").total_count == 0

    # Equivalent JCS payloads (float 1.0 == int 1, key order independent)
    jcs_digest = sha256_jcs({"a": 2, "b": 1})
    staged_file = tmp_path / "staged.bin"
    staged_bytes = b"staged-binary-payload"
    staged_file.write_bytes(staged_bytes)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-jcs",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    content_sha256=jcs_digest,
                    payload={"b": 1.0, "a": 2},
                    metadata=_meta(),
                ),
                ArtifactWriteOp(
                    revision_id="att-ok",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="s1",
                    content_sha256=hashlib.sha256(staged_bytes).hexdigest(),
                    staged_attachment_path=str(staged_file),
                    attachment_filename="data.csv",
                    metadata=_meta(),
                ),
            ],
        )
    )
    report = svc.verify_project("p1")
    assert report.ok is True
    assert report.integrity_ok is True
    assert report.checked_revisions == 2
    assert report.checked_attachments == 1
    assert report.checked_pins == 0
    svc.close()


def test_immutable_and_mutable_supersession_vs_append_only_semantics(tmp_path: Path) -> None:
    svc = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_writes=[
                _json_op("ont-v1", ArtifactKind.ONTOLOGY, "default", {"v": 1}, wave_id="wave-1"),
                _json_op("cm-1", ArtifactKind.CONCEPT_MEMORY, "Customer", {"state": "PINNED"}),
            ],
        )
    )
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_writes=[
                _json_op(
                    "ont-v2",
                    ArtifactKind.ONTOLOGY,
                    "default",
                    {"v": 2},
                    wave_id="wave-1",
                    parent_rev_id="ont-v1",
                ),
                _json_op(
                    "cm-2",
                    ArtifactKind.CONCEPT_MEMORY,
                    "Customer",
                    {"state": "MUTED"},
                    parent_rev_id="cm-1",
                ),
                _json_op("aud-1", ArtifactKind.AUDIT_LOG, "shared", {"n": 1}, deactivate_prior_active=True),
                _json_op("aud-2", ArtifactKind.AUDIT_LOG, "shared", {"n": 2}, deactivate_prior_active=True),
                _json_op("aud-3", ArtifactKind.AUDIT_LOG, "shared", {"n": 3}, deactivate_prior_active=True),
            ],
        )
    )

    assert svc.get_artifact("p1", kind=ArtifactKind.ONTOLOGY, key="default").revision_id == "ont-v2"
    v1 = svc.get_artifact("p1", revision_id="ont-v1")
    assert v1.is_active is False

    # Delete unpinned mutable revision succeeds
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_deletes=[ArtifactDeleteOp(revision_id="cm-2")],
        )
    )
    with pytest.raises(OpenDVError) as exc_gone:
        svc.get_artifact("p1", revision_id="cm-2")
    assert exc_gone.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

    # append_only rows all store is_active=False and coexist on same (kind, key)
    aud_page = svc.list_artifacts("p1", kind=ArtifactKind.AUDIT_LOG, limit=10)
    assert aud_page.total_count == 3
    assert all(item.is_active is False for item in aud_page.items)
    with pytest.raises(OpenDVError) as exc_append_get:
        svc.get_artifact("p1", kind=ArtifactKind.AUDIT_LOG, key="shared")
    assert exc_append_get.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    svc.close()


def test_sealed_wave_policy_freeze_vs_append_only_when_no_open_wave(tmp_path: Path) -> None:
    svc = _make_service_for_seal(tmp_path)
    svc.seal_wave("p1", actor="human")
    assert svc.get_project_view("p1").open_wave_id is None

    append_only_kinds = (
        (ArtifactKind.TARGET_CONFIG, "duckdb", {"dialect": "duckdb"}),
        (ArtifactKind.AUDIT_LOG, "a1", {"msg": "ok"}),
        (ArtifactKind.TARGET_MANIFEST, "duckdb", {"target_id": "duckdb"}),
        (ArtifactKind.GROUNDING_RECEIPT, "g1", {"receipt_id": "g1"}),
        (ArtifactKind.OCR_RECEIPT, "src-1", {"receipt_id": "o1"}),
        (ArtifactKind.MCP_RECEIPT, "m1", {"receipt_id": "m1"}),
    )
    for idx, (kind, key, payload) in enumerate(append_only_kinds):
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                artifact_writes=[_json_op(f"ao-{idx}", kind, key, payload)],
            )
        )

    for idx, kind in enumerate(
        (
            ArtifactKind.CONCEPT_MEMORY,
            ArtifactKind.ONTOLOGY,
            ArtifactKind.STAGED_CANDIDATE,
            ArtifactKind.MODELING_DECISION,
        )
    ):
        with pytest.raises(OpenDVError) as exc_freeze:
            svc.commit_changeset(
                ProjectChangeSet(
                    project_id="p1",
                    required_lease_epoch=0,
                    artifact_writes=[_json_op(f"fz-{idx}", kind, "default", {"x": idx})],
                )
            )
        assert exc_freeze.value.error_code == ErrorCode.WAVE_SEALED
    assert svc.get_project_view("p1").open_wave_id is None
    svc.close()


def _make_service_for_seal(tmp_path: Path) -> ProjectService:
    svc = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    active = svc.list_artifacts("p1", is_active_only=True, limit=200).items
    prov = InputProvenance(
        preferences_sha256=sha256_jcs(ProjectSettingsSnapshot().modeling_preferences),
        settings_modeling_sha256=sha256_jcs(
            {
                "business_context_hints": None,
                "cegar_policy": "balanced",
                "dbt_sql_dialect": "duckdb",
                "v7_critic_tier": "FRONTIER_CRITIC",
            }
        ),
    )
    assert active == []
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-1",
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs({"h": 1}),
                    payload={"h": 1},
                    input_provenance=prov,
                    metadata=_meta(),
                )
            ],
        )
    )
    return svc


def test_audit_records_normalization_across_all_actors(tmp_path: Path) -> None:
    svc = _make_svc(tmp_path)
    svc.init_project(
        "p1",
        "finance",
        ProjectSettingsSnapshot(),
        audit_records=[
            AuditLogRecord(
                event_type="INIT",
                actor="human",
                step="step1",
                summary="human init",
                details={"n": 1},
            )
        ],
    )
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
        ),
        audit_records=[
            AuditLogRecord(
                event_type="AGENT_OP",
                actor="agent",
                step="step4",
                summary="agent op",
                details={"ok": True},
            ),
            AuditLogRecord(
                event_type="SYS_OP",
                actor="system",
                step="step6",
                summary="system op",
                details={"k": "v"},
            ),
        ],
    )
    page = svc.list_artifacts("p1", kind=ArtifactKind.AUDIT_LOG, include_payload=True)
    assert page.total_count == 3
    actors = [item.metadata.actor for item in page.items]
    assert actors == ["human", "agent", "system"]
    for item in page.items:
        assert item.is_active is False
        assert item.payload is not None
        assert item.content_sha256 == sha256_jcs(item.payload)
    svc.close()


def test_derived_project_head_updates_and_list_artifacts_pagination(tmp_path: Path) -> None:
    svc = _make_svc(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src-1",
                    kind="csv",
                    uri_or_filename="s1.csv",
                    connector_config={"adapter_id": "csv", "display_name": "CSV"},
                    status="READY_OFFLINE",
                    table_count=1,
                )
            ],
            artifact_writes=[
                _json_op("ont-1", ArtifactKind.ONTOLOGY, "default", {"c": 1}, wave_id="wave-1"),
                _json_op("ir-1", ArtifactKind.VAULT_IR, "default", {"h": 1}, wave_id="wave-1"),
                _json_op("prof-1", ArtifactKind.SOURCE_PROFILE, "src-1", {"t": 1}, wave_id="wave-1"),
                _json_op("doc-1", ArtifactKind.DOCUMENT_MAP, "src-1", {"d": 1}, wave_id="wave-1"),
            ],
        )
    )
    view1 = svc.get_project_view("p1")
    assert view1.active_ontology_rev_id == "ont-1"
    assert view1.active_vault_ir_rev_id == "ir-1"

    # Updating SOURCE_PROFILE alone preserves active_doc_map_rev_id in SQLite
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_writes=[
                _json_op(
                    "prof-2",
                    ArtifactKind.SOURCE_PROFILE,
                    "src-1",
                    {"t": 2},
                    wave_id="wave-1",
                    parent_rev_id="prof-1",
                )
            ],
        )
    )
    store = SqliteProjectStore(tmp_path / ".opendv")
    with sqlite3.connect(os.fspath(store.project_db_path("p1"))) as conn:
        row = conn.execute(
            "SELECT active_profile_rev_id, active_doc_map_rev_id FROM sources WHERE source_id = 'src-1'"
        ).fetchone()
    assert row == ("prof-2", "doc-1")

    # Pagination & diagnostics active_leases merge
    lease = svc.claim_job_lease("p1", lease_kind="active_job_lease", holder_run_id="r-diag", ttl_seconds=60)
    diag = svc.diagnostics()
    assert any(l.lease_key == lease.lease_key for l in diag.active_leases)

    page1 = svc.list_artifacts("p1", is_active_only=True, limit=2, include_payload=False)
    assert len(page1.items) == 2
    assert page1.total_count == 4
    assert page1.next_cursor is not None
    assert all(i.payload is None for i in page1.items)

    page2 = svc.list_artifacts(
        "p1", is_active_only=True, cursor=page1.next_cursor, limit=2, include_payload=True
    )
    assert len(page2.items) == 2
    assert page2.next_cursor is None
    assert all(i.payload is not None for i in page2.items)

    for bad_limit in (0, 201):
        with pytest.raises(OpenDVError) as exc_lim:
            svc.list_artifacts("p1", limit=bad_limit)
        assert exc_lim.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    svc.close()


def test_modeling_decision_policy_seal_pinning_and_wave_inheritance(tmp_path: Path) -> None:
    """MODELING_DECISION policy freezes sealed writes, pins only ACTIVE rows, and inherits on Wave N+1."""
    from opendv.project.core.waves import open_next_wave_if_needed

    pol = ARTIFACT_KIND_POLICIES[ArtifactKind.MODELING_DECISION]
    assert (
        pol.scope,
        pol.mutability,
        pol.is_binary,
        pol.export_policy,
        pol.sealed_wave_policy,
    ) == ("project", "mutable", False, "core_project_state", "freeze")

    svc = _make_svc(tmp_path)
    try:
        svc.init_project("p1", "finance", ProjectSettingsSnapshot())
        dec_active = {
            "decision_id": "dec-act1",
            "status": "ACTIVE",
            "origin": "manual_steward",
            "dedup_key": "general:hub_customer:bk",
            "title": "Use customer_id",
            "custom_direction": "Use customer_id as hub_customer BK.",
            "created_wave_id": "wave-1",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        dec_revoked = {
            "decision_id": "dec-rev1",
            "status": "REVOKED",
            "origin": "manual_steward",
            "dedup_key": "general:hub_order:bk",
            "title": "Revoked order BK",
            "custom_direction": "Old order rule.",
            "created_wave_id": "wave-1",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:01:00Z",
        }
        dec_super = {
            "decision_id": "dec-sup1",
            "status": "SUPERSEDED",
            "origin": "manual_steward",
            "dedup_key": "general:hub_trade:bk",
            "title": "Superseded trade BK",
            "custom_direction": "Old trade rule.",
            "superseded_by": "dec-act1",
            "created_wave_id": "wave-1",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:02:00Z",
        }
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                artifact_writes=[
                    _json_op(
                        "mdec-act1", ArtifactKind.MODELING_DECISION, "dec-act1", dec_active, wave_id="wave-1"
                    ),
                    _json_op(
                        "mdec-rev1", ArtifactKind.MODELING_DECISION, "dec-rev1", dec_revoked, wave_id="wave-1"
                    ),
                    _json_op(
                        "mdec-sup1", ArtifactKind.MODELING_DECISION, "dec-sup1", dec_super, wave_id="wave-1"
                    ),
                ],
            )
        )
        prov = InputProvenance(
            modeling_decision_rev_ids=["mdec-act1"],
            preferences_sha256=sha256_jcs(ProjectSettingsSnapshot().modeling_preferences),
            settings_modeling_sha256=sha256_jcs(
                {
                    "business_context_hints": None,
                    "cegar_policy": "balanced",
                    "dbt_sql_dialect": "duckdb",
                    "v7_critic_tier": "FRONTIER_CRITIC",
                }
            ),
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="ir-1",
                    )
                ],
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="ir-1",
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs({"h": 1}),
                        payload={"h": 1},
                        input_provenance=prov,
                        metadata=_meta(),
                    )
                ],
            )
        )
        svc.seal_wave("p1", actor="human")

        # Wave 1 pins include ONLY the ACTIVE decision revision
        w1_pins = svc.list_wave_pins("p1", "wave-1")
        dec_pins_w1 = [p for p in w1_pins if p.role == "modeling_decision"]
        assert [p.revision_id for p in dec_pins_w1] == ["mdec-act1"]

        # Sealed wave blocks direct MODELING_DECISION writes
        with pytest.raises(OpenDVError) as exc_sealed:
            svc.commit_changeset(
                ProjectChangeSet(
                    project_id="p1",
                    required_lease_epoch=0,
                    artifact_writes=[
                        _json_op(
                            "mdec-sealed",
                            ArtifactKind.MODELING_DECISION,
                            "dec-sealed",
                            dec_active,
                            wave_id="wave-1",
                        )
                    ],
                )
            )
        assert exc_sealed.value.error_code == ErrorCode.WAVE_SEALED

        # Wave 2 lazy inheritance brings forward ONLY ACTIVE modeling decisions
        view_sealed = svc.get_project_view("p1")
        active_arts = svc.list_artifacts("p1", is_active_only=True, include_payload=True, limit=200).items
        opened = open_next_wave_if_needed(
            view_sealed, allow_auto_open=True, active_artifacts=active_arts
        )
        assert opened is not None
        wave2_mut, wave2_pins = opened
        assert wave2_mut.wave_id == "wave-2"
        assert [p.revision_id for p in wave2_pins if p.role == "modeling_decision"] == [
            "mdec-act1"
        ]
    finally:
        svc.close()
