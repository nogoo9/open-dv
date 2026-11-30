"""Tests for `ProjectService` and `opendv.project.core.waves` multi-wave lifecycle."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import ActorKind, ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactDeleteOp,
    ArtifactKind,
    ArtifactWriteOp,
    InputProvenance,
    ProjectChangeSet,
    ProjectHeadUpdate,
    SourceMutation,
    WaveMutation,
    WavePinOp,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.project._os.proc_fs import local_host_id
from opendv.project.core.waves import (
    build_input_provenance,
    compute_preferences_sha256,
    compute_settings_modeling_sha256,
)


def _make_service(tmp_path: Path) -> ProjectService:
    opendv_home = tmp_path / ".opendv"
    user_state = tmp_path / "user_state"
    host_id = local_host_id(state_dir=user_state)
    return ProjectService(
        SqliteProjectStore(opendv_home),
        SqliteRuntimeStore(opendv_home, host_id=host_id),
        user_state_dir=user_state,
        host_id=host_id,
    )


def _meta(actor: ActorKind = "human", reason: str = "test") -> RevisionMetadata:
    return RevisionMetadata(actor=actor, reason=reason)


def _json_op(
    revision_id: str,
    kind: ArtifactKind,
    key: str,
    payload: dict[str, object],
    *,
    wave_id: str | None = None,
    parent_rev_id: str | None = None,
    input_provenance: InputProvenance | None = None,
) -> ArtifactWriteOp:
    return ArtifactWriteOp(
        revision_id=revision_id,
        kind=kind,
        key=key,
        wave_id=wave_id,
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        input_provenance=input_provenance,
        metadata=_meta(),
    )


def _source_upsert(
    source_id: str,
    *,
    filename: str = "src.csv",
    approved_scan_pages: list[int] | None = None,
) -> SourceMutation:
    return SourceMutation(
        action="upsert",
        source_id=source_id,
        kind="csv",
        uri_or_filename=filename,
        connector_config={"adapter_id": "csv", "display_name": "CSV"},
        status="READY_OFFLINE",
        table_count=1,
        page_count=3,
        approved_scan_pages=approved_scan_pages or [],
    )


def _live_provenance_for(svc: ProjectService, project_id: str, wave_id: str) -> InputProvenance:
    view = svc.get_project_view(project_id)
    active = svc.list_artifacts(project_id, is_active_only=True, limit=200, include_payload=True).items
    wave_arts = svc.list_artifacts(project_id, wave_id=wave_id, limit=200, include_payload=True).items
    ocrs = svc.list_artifacts(
        project_id, kind=ArtifactKind.OCR_RECEIPT, limit=200, include_payload=True
    ).items
    return build_input_provenance(
        view,
        active_artifacts=active,
        wave_artifacts=wave_arts,
        ocr_receipts=ocrs,
        target_wave_id=wave_id,
    )


def _setup_certified_wave1(
    svc: ProjectService,
    project_id: str = "p1",
) -> InputProvenance:
    ont_op = _json_op("ont-1", ArtifactKind.ONTOLOGY, "default", {"concepts": ["Customer"]}, wave_id="wave-1")
    svc.init_project(
        project_id,
        "finance",
        ProjectSettingsSnapshot(),
        initial_artifacts=[ont_op],
        audit_records=[
            AuditLogRecord(
                event_type="PROJECT_CREATED",
                actor="human",
                step="step1",
                summary="init",
            )
        ],
    )
    csv_bytes = b"id,name\n1,Alice\n"
    att_sha = hashlib.sha256(csv_bytes).hexdigest()
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=0,
            source_mutations=[_source_upsert("src-1", approved_scan_pages=[1])],
            artifact_writes=[
                _json_op("prof-1", ArtifactKind.SOURCE_PROFILE, "src-1", {"tables": ["t1"]}, wave_id="wave-1"),
                _json_op(
                    "dmap-1",
                    ArtifactKind.DOCUMENT_MAP,
                    "src-1",
                    {
                        "doc_id": "doc-1",
                        "pages": [{"page_number": 1, "canonical_text_sha256": "pg-sha-1"}],
                    },
                    wave_id="wave-1",
                ),
                ArtifactWriteOp(
                    revision_id="att-1",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-1",
                    wave_id="wave-1",
                    content_sha256=att_sha,
                    attachment_bytes=csv_bytes,
                    attachment_filename="src.csv",
                    metadata=_meta(),
                ),
                _json_op(
                    "ocr-1",
                    ArtifactKind.OCR_RECEIPT,
                    "src-1",
                    {
                        "receipt_id": "ocr-1",
                        "doc_id": "doc-1",
                        "page_number": 1,
                        "ocr_text_masked": "text",
                        "content_sha256": "pg-sha-1",
                        "ocr_box_count": 2,
                        "source_binary_sha256": att_sha,
                        "document_map_rev_id": "dmap-1",
                    },
                    wave_id="wave-1",
                ),
                _json_op(
                    "ocr-stale",
                    ArtifactKind.OCR_RECEIPT,
                    "src-1",
                    {
                        "receipt_id": "ocr-stale",
                        "doc_id": "doc-1",
                        "page_number": 1,
                        "ocr_text_masked": "stale",
                        "content_sha256": "pg-sha-old",
                        "ocr_box_count": 1,
                        "source_binary_sha256": "0" * 64,
                        "document_map_rev_id": "dmap-1",
                    },
                    wave_id="wave-1",
                ),
                _json_op("waiv-1", ArtifactKind.VAULT_WAIVER, "w-1", {"rule": "DV-AP-001"}, wave_id="wave-1"),
                _json_op("ha-1", ArtifactKind.HORIZON_ASSUMPTION, "ha-1", {"brk": "BRK-01"}, wave_id="wave-1"),
            ],
        )
    )
    prov = _live_provenance_for(svc, project_id, "wave-1")
    ir_op = _json_op(
        "ir-1",
        ArtifactKind.VAULT_IR,
        "default",
        {"hubs": ["h_customer"]},
        wave_id="wave-1",
        input_provenance=prov,
    )
    lock_op = _json_op(
        "lock-1",
        ArtifactKind.EVOLUTION_LOCK,
        "default",
        {"wave_number": 1},
        wave_id="wave-1",
    )
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-1",
                    evolution_lock_rev_id="lock-1",
                )
            ],
            artifact_writes=[ir_op, lock_op],
        )
    )
    return prov


def test_init_project_opens_wave1_and_commits_initial_state(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    ont_op = _json_op("ont-init", ArtifactKind.ONTOLOGY, "default", {"concepts": ["Order"]}, wave_id="wave-1")
    view = svc.init_project(
        "p1",
        "finance",
        ProjectSettingsSnapshot(),
        initial_artifacts=[ont_op],
        audit_records=[
            AuditLogRecord(
                event_type="PROJECT_CREATED",
                actor="human",
                step="step1",
                summary="created p1",
            )
        ],
    )
    assert view.open_wave_id == "wave-1"
    assert view.latest_sealed_wave_id is None
    assert view.lease_fence_epoch == 0
    assert view.active_ontology_rev_id == "ont-init"
    assert len(view.waves) == 1
    assert view.waves[0].status == "OPEN"
    assert view.waves[0].wave_number == 1
    assert view.waves[0].ontology_rev_id == "ont-init"

    waves = svc.list_waves("p1")
    assert len(waves) == 1
    detail = svc.get_wave_detail("p1", "wave-1")
    assert detail.wave.wave_id == "wave-1"
    assert detail.pinned_revisions == []

    audits = svc.list_artifacts("p1", kind=ArtifactKind.AUDIT_LOG, include_payload=True)
    assert audits.total_count == 1
    assert audits.items[0].is_active is False

    with pytest.raises(OpenDVError) as exc_missing:
        svc.get_wave_detail("p1", "wave-99")
    assert exc_missing.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

    with pytest.raises(OpenDVError) as exc_dup:
        svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    assert exc_dup.value.error_code == ErrorCode.PROJECT_ID_CONFLICT
    svc.close()


def test_seal_wave_rejects_uncertified_and_certified_fast(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    # certification_status=None
    with pytest.raises(OpenDVError) as exc_none:
        svc.seal_wave("p1", actor="human")
    assert exc_none.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    # CERTIFIED_FAST -> rejected
    ir_op = _json_op("ir-fast", ArtifactKind.VAULT_IR, "default", {"hubs": []}, wave_id="wave-1")
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED_FAST",
                    active_vault_ir_rev_id="ir-fast",
                )
            ],
            artifact_writes=[ir_op],
        )
    )
    with pytest.raises(OpenDVError) as exc_fast:
        svc.seal_wave("p1", actor="human")
    assert exc_fast.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    # CERTIFIED without input_provenance -> rejected
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_no_prov:
        svc.seal_wave("p1", actor="human")
    assert exc_no_prov.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    view = svc.get_project_view("p1")
    assert view.open_wave_id == "wave-1"
    assert view.waves[0].status == "OPEN"
    svc.close()


def test_seal_wave_rejects_input_provenance_drift(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    prov = _setup_certified_wave1(svc, "p1")

    # 1. Newer core.ontology while keeping CERTIFIED explicitly on wave-1 to test seal_wave drift check
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
            artifact_writes=[
                _json_op(
                    "ont-2",
                    ArtifactKind.ONTOLOGY,
                    "default",
                    {"concepts": ["Customer", "Order"]},
                    wave_id="wave-1",
                    parent_rev_id="ont-1",
                )
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_ont:
        svc.seal_wave("p1", actor="human")
    assert exc_ont.value.error_code == ErrorCode.REVISION_CONFLICT

    # Restore matching ontology and test (2) newer source_profile
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
            artifact_writes=[
                _json_op(
                    "ont-1b",
                    ArtifactKind.ONTOLOGY,
                    "default",
                    {"concepts": ["Customer"]},
                    wave_id="wave-1",
                    parent_rev_id="ont-2",
                ),
                _json_op(
                    "prof-2",
                    ArtifactKind.SOURCE_PROFILE,
                    "src-1",
                    {"tables": ["t1", "t2"]},
                    wave_id="wave-1",
                    parent_rev_id="prof-1",
                ),
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_prof:
        svc.seal_wave("p1", actor="human")
    assert exc_prof.value.error_code == ErrorCode.REVISION_CONFLICT

    # Rebuild IR for current state, then test (3) update_consent drift
    prov2 = _live_provenance_for(svc, "p1", "wave-1")
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-2",
                )
            ],
            artifact_writes=[
                _json_op(
                    "ir-2",
                    ArtifactKind.VAULT_IR,
                    "default",
                    {"hubs": ["h_customer"]},
                    wave_id="wave-1",
                    parent_rev_id="ir-1",
                    input_provenance=prov2,
                )
            ],
        )
    )
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
            source_mutations=[
                SourceMutation(action="update_consent", source_id="src-1", approved_scan_pages=[1, 2])
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_consent:
        svc.seal_wave("p1", actor="human")
    assert exc_consent.value.error_code == ErrorCode.REVISION_CONFLICT

    # Test (4) modeling settings drift
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
            source_mutations=[
                SourceMutation(action="update_consent", source_id="src-1", approved_scan_pages=[1])
            ],
            project_updates=ProjectHeadUpdate(
                settings_snapshot=ProjectSettingsSnapshot(dbt_sql_dialect="postgres")
            ),
        )
    )
    with pytest.raises(OpenDVError) as exc_settings:
        svc.seal_wave("p1", actor="human")
    assert exc_settings.value.error_code == ErrorCode.REVISION_CONFLICT

    # Restore settings and rebuild IR, then test (5) mismatched caller expected_provenance
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            project_updates=ProjectHeadUpdate(settings_snapshot=ProjectSettingsSnapshot()),
        )
    )
    prov3 = _live_provenance_for(svc, "p1", "wave-1")
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-3",
                )
            ],
            artifact_writes=[
                _json_op(
                    "ir-3",
                    ArtifactKind.VAULT_IR,
                    "default",
                    {"hubs": ["h_customer"]},
                    wave_id="wave-1",
                    parent_rev_id="ir-2",
                    input_provenance=prov3,
                )
            ],
        )
    )
    wrong_prov = prov.model_copy(update={"ontology_rev_id": "nonexistent-rev"})
    with pytest.raises(OpenDVError) as exc_caller:
        svc.seal_wave("p1", actor="human", expected_provenance=wrong_prov)
    assert exc_caller.value.error_code == ErrorCode.REVISION_CONFLICT

    assert svc.get_project_view("p1").waves[0].status == "OPEN"
    assert svc.list_wave_pins("p1", "wave-1") == []
    svc.close()


def test_seal_wave_success_pins_freezes_consent_and_releases_lease(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    prov = _setup_certified_wave1(svc, "p1")
    assert prov.ocr_receipt_rev_ids == ["ocr-1"]
    assert prov.preferences_sha256 == compute_preferences_sha256(ProjectSettingsSnapshot())
    assert prov.settings_modeling_sha256 == compute_settings_modeling_sha256(
        ProjectSettingsSnapshot()
    )

    lease = svc.claim_job_lease(
        "p1",
        lease_kind="active_job_lease",
        holder_run_id="run-seal",
        ttl_seconds=60,
        step="step7",
    )
    assert lease.lease_epoch == 1

    resp = svc.seal_wave(
        "p1",
        actor="human",
        expected_provenance=prov,
        release_lease_key=lease.lease_key,
        holder_run_id="run-seal",
    )
    assert resp.wave_id == "wave-1"
    assert resp.pinned_count >= 9
    assert resp.lease_fence_epoch == 2
    assert svc.list_leases("p1") == []

    view = svc.get_project_view("p1")
    assert view.open_wave_id is None
    assert view.latest_sealed_wave_id == "wave-1"
    assert view.waves[0].status == "SEALED"
    assert view.waves[0].frozen_source_consent == {"src-1": [1]}
    assert view.sources[0].locked_in_wave == "wave-1"

    pins = svc.list_wave_pins("p1", "wave-1")
    pin_revs = {p.revision_id: p for p in pins}
    assert "ocr-1" in pin_revs
    assert "ocr-stale" not in pin_revs
    for role_name in ("source_profile", "document_map", "source_attachment", "ocr_receipt"):
        matched = [p for p in pins if p.role == role_name]
        assert matched and matched[0].source_id == "src-1"
    svc.close()


def test_open_wave_pins_do_not_lock_source_and_delete_guards(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            source_mutations=[
                _source_upsert("src-unsealed"),
                _source_upsert("src-sealed", approved_scan_pages=[1]),
            ],
            artifact_writes=[
                _json_op("prof-u", ArtifactKind.SOURCE_PROFILE, "src-unsealed", {"t": 1}, wave_id="wave-1"),
                _json_op("prof-s", ArtifactKind.SOURCE_PROFILE, "src-sealed", {"t": 2}, wave_id="wave-1"),
            ],
            pin_revisions=[
                WavePinOp(wave_id="wave-1", revision_id="prof-u", role="source_profile", source_id="src-unsealed")
            ],
        )
    )
    view_open = svc.get_project_view("p1")
    assert all(s.locked_in_wave is None for s in view_open.sources)

    # Deleting unsealed source succeeds even with an OPEN-wave pin
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            source_mutations=[SourceMutation(action="delete", source_id="src-unsealed")],
        )
    )
    assert [s.source_id for s in svc.get_project_view("p1").sources] == ["src-sealed"]

    # Seal wave-1 with src-sealed -> deleting src-sealed fails 409 SOURCE_COMMITTED_IN_VAULT
    prov = _live_provenance_for(svc, "p1", "wave-1")
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-s",
                )
            ],
            artifact_writes=[
                _json_op("ir-s", ArtifactKind.VAULT_IR, "default", {"h": 1}, wave_id="wave-1", input_provenance=prov)
            ],
        )
    )
    svc.seal_wave("p1", actor="human")

    with pytest.raises(OpenDVError) as exc_del:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                source_mutations=[SourceMutation(action="delete", source_id="src-sealed")],
            )
        )
    assert exc_del.value.error_code == ErrorCode.SOURCE_COMMITTED_IN_VAULT
    svc.close()


def test_post_seal_explicit_wave_writes_and_deletes_return_wave_sealed(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    _setup_certified_wave1(svc, "p1")
    svc.seal_wave("p1", actor="human")

    # 1. Explicit sealed wave write on freeze kind
    with pytest.raises(OpenDVError) as exc_write:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                artifact_writes=[
                    _json_op("ont-bad", ArtifactKind.ONTOLOGY, "default", {"x": 1}, wave_id="wave-1", parent_rev_id="ont-1")
                ],
            )
        )
    assert exc_write.value.error_code == ErrorCode.WAVE_SEALED

    # 2. ArtifactDeleteOp on pinned revision
    with pytest.raises(OpenDVError) as exc_del:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                artifact_deletes=[ArtifactDeleteOp(revision_id="prof-1")],
            )
        )
    assert exc_del.value.error_code == ErrorCode.WAVE_SEALED

    # 3. WaveMutation(action="update") on sealed wave
    with pytest.raises(OpenDVError) as exc_wmut:
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="p1",
                required_lease_epoch=0,
                wave_mutations=[WaveMutation(action="update", wave_id="wave-1", status="OPEN")],
            )
        )
    assert exc_wmut.value.error_code == ErrorCode.WAVE_SEALED

    # 4. seal_wave when open_wave_id is None
    with pytest.raises(OpenDVError) as exc_seal:
        svc.seal_wave("p1", actor="human")
    assert exc_seal.value.error_code == ErrorCode.WAVE_SEALED
    svc.close()


def test_open_next_wave_if_needed_auto_open_and_pin_inheritance(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    _setup_certified_wave1(svc, "p1")
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_writes=[
                _json_op("cm-1", ArtifactKind.CONCEPT_MEMORY, "Customer", {"state": "PINNED"}),
                _json_op("tc-1", ArtifactKind.TARGET_CONFIG, "duckdb", {"dialect": "duckdb"}),
            ],
        )
    )
    # Recompute IR with concept_memory included before sealing
    prov = _live_provenance_for(svc, "p1", "wave-1")
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-cm",
                )
            ],
            artifact_writes=[
                _json_op("ir-cm", ArtifactKind.VAULT_IR, "default", {"h": 1}, wave_id="wave-1", parent_rev_id="ir-1", input_provenance=prov)
            ],
        )
    )
    # When open_wave_id is set, open_next_wave_if_needed returns None
    assert svc.open_next_wave_if_needed(svc.get_project_view("p1"), allow_auto_open=True) is None

    svc.seal_wave("p1", actor="human")
    sealed_view = svc.get_project_view("p1")
    assert sealed_view.open_wave_id is None

    with pytest.raises(OpenDVError) as exc_disallow:
        svc.open_next_wave_if_needed(sealed_view, allow_auto_open=False)
    assert exc_disallow.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    opened = svc.open_next_wave_if_needed(sealed_view, allow_auto_open=True)
    assert opened is not None
    wave_mut, inherited_pins = opened
    assert wave_mut.action == "insert"
    assert wave_mut.wave_id == "wave-2"
    assert wave_mut.wave_number == 2
    assert wave_mut.status == "OPEN"

    pin_roles = {p.role for p in inherited_pins}
    assert pin_roles == {
        "source_profile",
        "document_map",
        "source_attachment",
        "ontology",
        "evolution_lock",
        "concept_memory",
    }
    assert not any(
        p.role in {"vault_ir", "vault_waiver", "horizon_assumption", "ocr_receipt"}
        for p in inherited_pins
    )

    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[wave_mut],
            pin_revisions=inherited_pins,
        )
    )
    view2 = svc.get_project_view("p1")
    assert view2.open_wave_id == "wave-2"
    assert svc.get_artifact("p1", kind=ArtifactKind.TARGET_CONFIG, key="duckdb").is_active is True
    svc.close()


def test_wave2_source_drift_and_consent_preserve_sealed_wave1_history(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    _setup_certified_wave1(svc, "p1")
    svc.seal_wave("p1", actor="human")

    opened = svc.open_next_wave_if_needed(svc.get_project_view("p1"), allow_auto_open=True)
    assert opened is not None
    wave2_mut, inherited_pins = opened
    new_bytes = b"id,name,email\n1,Alice,a@example.com\n"
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[wave2_mut],
            pin_revisions=inherited_pins,
            source_mutations=[_source_upsert("src-1", filename="src_v2.csv", approved_scan_pages=[1, 2, 3])],
            artifact_writes=[
                _json_op("prof-w2", ArtifactKind.SOURCE_PROFILE, "src-1", {"tables": ["t1_v2"]}, wave_id="wave-2", parent_rev_id="prof-1"),
                ArtifactWriteOp(
                    revision_id="att-w2",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src-1",
                    wave_id="wave-2",
                    parent_rev_id="att-1",
                    content_sha256=hashlib.sha256(new_bytes).hexdigest(),
                    attachment_bytes=new_bytes,
                    attachment_filename="src_v2.csv",
                    metadata=_meta(),
                ),
                _json_op("ont-w2", ArtifactKind.ONTOLOGY, "default", {"concepts": ["Customer", "Email"]}, wave_id="wave-2", parent_rev_id="ont-1"),
            ],
        )
    )

    w1_detail = svc.get_wave_detail("p1", "wave-1")
    assert w1_detail.wave.frozen_source_consent == {"src-1": [1]}
    w1_pin_map = {p.role: p.revision_id for p in w1_detail.pinned_revisions}
    assert w1_pin_map["source_profile"] == "prof-1"
    assert w1_pin_map["source_attachment"] == "att-1"
    assert w1_pin_map["ontology"] == "ont-1"

    view2 = svc.get_project_view("p1")
    assert view2.sources[0].locked_in_wave == "wave-1"
    assert view2.sources[0].approved_scan_pages == [1, 2, 3]
    assert svc.get_artifact("p1", revision_id="prof-1").payload == {"tables": ["t1"]}
    assert svc.get_artifact("p1", kind=ArtifactKind.SOURCE_PROFILE, key="src-1").revision_id == "prof-w2"
    svc.close()


def test_modeling_settings_or_consent_change_clears_open_wave_certification(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    _setup_certified_wave1(svc, "p1")

    # Modeling settings change resets certification_status to None while keeping active_vault_ir_rev_id
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            project_updates=ProjectHeadUpdate(
                settings_snapshot=ProjectSettingsSnapshot(cegar_policy="strict")
            ),
        )
    )
    view1 = svc.get_project_view("p1")
    assert view1.waves[0].certification_status is None
    assert view1.waves[0].active_vault_ir_rev_id == "ir-1"
    assert view1.active_vault_ir_rev_id == "ir-1"

    # Re-certify, then change approved_scan_pages -> also clears certification_status
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
        )
    )
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            source_mutations=[
                SourceMutation(action="update_consent", source_id="src-1", approved_scan_pages=[1, 2])
            ],
        )
    )
    view2 = svc.get_project_view("p1")
    assert view2.waves[0].certification_status is None
    assert view2.waves[0].active_vault_ir_rev_id == "ir-1"
    svc.close()


def test_seal_wave_detects_null_wave_waiver_drift_and_pins_included_waivers(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    _setup_certified_wave1(svc, "p1")

    # Committing a wave_id=None waiver while keeping CERTIFIED must fail seal_wave with 409
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(action="update", wave_id="wave-1", certification_status="CERTIFIED")
            ],
            artifact_writes=[
                _json_op("waiv-null-1", ArtifactKind.VAULT_WAIVER, "w-null", {"rule": "DV-NULL"}, wave_id=None),
                _json_op("owaiv-null-1", ArtifactKind.ONTOLOGY_WAIVER, "ow-null", {"rule": "ONT-NULL"}, wave_id=None),
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_drift:
        svc.seal_wave("p1", actor="human")
    assert exc_drift.value.error_code == ErrorCode.REVISION_CONFLICT
    assert svc.get_project_view("p1").waves[0].status == "OPEN"
    assert svc.list_wave_pins("p1", "wave-1") == []

    # Recompute provenance including wave_id=None waivers, rebuild IR, and seal -> pins both waivers
    view = svc.get_project_view("p1")
    active = svc.list_artifacts("p1", is_active_only=True, limit=200, include_payload=True).items
    wave_arts = [
        *svc.list_artifacts("p1", wave_id="wave-1", limit=200, include_payload=True).items,
        *svc.list_artifacts("p1", kind=ArtifactKind.VAULT_WAIVER, limit=200, include_payload=True).items,
        *svc.list_artifacts("p1", kind=ArtifactKind.ONTOLOGY_WAIVER, limit=200, include_payload=True).items,
    ]
    ocrs = svc.list_artifacts("p1", kind=ArtifactKind.OCR_RECEIPT, limit=200, include_payload=True).items
    prov = build_input_provenance(
        view, active_artifacts=active, wave_artifacts=wave_arts, ocr_receipts=ocrs, target_wave_id="wave-1"
    )
    assert {"waiv-1", "waiv-null-1", "owaiv-null-1"}.issubset(set(prov.waiver_rev_ids))

    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id="ir-waiv",
                )
            ],
            artifact_writes=[
                _json_op(
                    "ir-waiv",
                    ArtifactKind.VAULT_IR,
                    "default",
                    {"hubs": ["h_customer"]},
                    wave_id="wave-1",
                    parent_rev_id="ir-1",
                    input_provenance=prov,
                )
            ],
        )
    )
    resp = svc.seal_wave("p1", actor="human", expected_provenance=prov)
    assert resp.wave_id == "wave-1"
    pinned_ids = {p.revision_id for p in svc.list_wave_pins("p1", "wave-1")}
    assert {"waiv-1", "waiv-null-1", "owaiv-null-1"}.issubset(pinned_ids)
    svc.close()


def test_vault_ir_write_syncs_open_wave_pointer_without_overwriting_explicit_mutation(
    tmp_path: Path,
) -> None:
    """GAP-3: committing core.vault_ir syncs waves.active_vault_ir_rev_id unless explicitly overridden."""
    svc = _make_service(tmp_path)
    svc.init_project("p1", "finance", ProjectSettingsSnapshot())

    # 1. Implicit wave pointer sync when caller passes no WaveMutation
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            artifact_writes=[
                _json_op("ir-auto", ArtifactKind.VAULT_IR, "default", {"hubs": ["h_a"]}, wave_id="wave-1")
            ],
        )
    )
    view1 = svc.get_project_view("p1")
    assert view1.active_vault_ir_rev_id == "ir-auto"
    assert view1.waves[0].active_vault_ir_rev_id == "ir-auto"

    # 2. Explicit caller WaveMutation(active_vault_ir_rev_id=...) is honored
    svc.commit_changeset(
        ProjectChangeSet(
            project_id="p1",
            required_lease_epoch=0,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id="wave-1",
                    active_vault_ir_rev_id="ir-explicit-override",
                )
            ],
            artifact_writes=[
                _json_op(
                    "ir-next",
                    ArtifactKind.VAULT_IR,
                    "default",
                    {"hubs": ["h_b"]},
                    wave_id="wave-1",
                    parent_rev_id="ir-auto",
                )
            ],
        )
    )
    view2 = svc.get_project_view("p1")
    assert view2.active_vault_ir_rev_id == "ir-next"
    assert view2.waves[0].active_vault_ir_rev_id == "ir-explicit-override"
    svc.close()


def test_seal_wave_and_wave_detail_reject_blank_identifiers(tmp_path: Path) -> None:
    """GAP-R7-1 & GAP-R7-3: explicit blank wave_id/lease_key fail closed without sealing."""
    svc = _make_service(tmp_path)
    _setup_certified_wave1(svc, "p-blank")
    for blank in ("", "   "):
        with pytest.raises(OpenDVError) as exc_seal:
            svc.seal_wave("p-blank", wave_id=blank, actor="human")
        assert exc_seal.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert svc.get_project_view("p-blank").open_wave_id == "wave-1"

        with pytest.raises(OpenDVError) as exc_det:
            svc.get_wave_detail("p-blank", blank)
        assert exc_det.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        with pytest.raises(OpenDVError) as exc_pins:
            svc.list_wave_pins("p-blank", blank)
        assert exc_pins.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        with pytest.raises(OpenDVError) as exc_lease:
            svc.force_release_lease("p-blank", lease_key=blank, actor="human", reason="test")
        assert exc_lease.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    sealed = svc.seal_wave("p-blank", wave_id=None, actor="human")
    assert sealed.wave_id == "wave-1"
    assert svc.get_project_view("p-blank").open_wave_id is None
    svc.close()
