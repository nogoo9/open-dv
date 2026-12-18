"""Tests for shard synthesis cache, O(1) event tails, pruning exemptions, and conformance sealing."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import RunStreamEvent
from opendv.models.json_hasher import dumps_jcs, dumps_jcs_bytes, sha256_jcs
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    InputProvenance,
    ProjectChangeSet,
    RunStateRecord,
    WaveMutation,
)
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import build_input_provenance
from opendv.project.spi import RuntimeCoordinationStore
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.project.stores.sqlite import SqliteProjectStore
from opendv.service.workflows._vault_provenance import compute_wave_input_provenance


def _meta(reason: str = "test") -> RevisionMetadata:
    return RevisionMetadata(actor="human", reason=reason)


def _json_op(
    revision_id: str,
    kind: ArtifactKind,
    key: str,
    payload: dict[str, object],
    *,
    wave_id: str = "wave-1",
    input_provenance: InputProvenance | None = None,
) -> ArtifactWriteOp:
    return ArtifactWriteOp(
        revision_id=revision_id,
        kind=kind,
        key=key,
        wave_id=wave_id,
        content_sha256=sha256_jcs(payload),
        payload=payload,
        input_provenance=input_provenance,
        metadata=_meta(),
    )


def _make_services(tmp_path: Path) -> tuple[ProjectService, SqliteProjectStore, SqliteRuntimeStore]:
    home = tmp_path / ".opendv"
    proj = SqliteProjectStore(home)
    rt = SqliteRuntimeStore(home)
    svc = ProjectService(proj, rt, opendv_home=home, sweep_on_init=False)
    return svc, proj, rt


def test_shard_synthesis_cache_roundtrip_and_purge(tmp_path: Path) -> None:
    svc, _, rt = _make_services(tmp_path)
    assert isinstance(rt, RuntimeCoordinationStore)
    assert rt.get_shard_cache("missing") is None

    payload_a = b'{"hubs":[{"hub_name":"hub_a"}]}'
    payload_b = b'{"hubs":[{"hub_name":"hub_b"}]}'
    rt.put_shard_cache("k-a", "proj-a", "run-1", "cluster_001", "a" * 64, payload_a)
    rt.put_shard_cache("k-b", "proj-b", "run-1", "cluster_001", "b" * 64, payload_b)
    assert rt.get_shard_cache("k-a") == payload_a
    assert rt.get_shard_cache("k-b") == payload_b

    payload_a2 = b'{"hubs":[{"hub_name":"hub_a2"}]}'
    rt.put_shard_cache("k-a", "proj-a", "run-2", "cluster_001", "c" * 64, payload_a2)
    assert rt.get_shard_cache("k-a") == payload_a2

    rt.purge_project_runtime_state("proj-a")
    assert rt.get_shard_cache("k-a") is None
    assert rt.get_shard_cache("k-b") == payload_b
    svc.close()


def test_max_run_event_seq_and_milestone_pruning_exemption(tmp_path: Path) -> None:
    rt = SqliteRuntimeStore(tmp_path / ".opendv")
    assert rt.max_run_event_seq("proj-ev", "run-1") == 0

    def _ev(seq: int, event_type: str) -> RunStreamEvent:
        return RunStreamEvent(
            seq=seq,
            run_id="run-1",
            ts="2026-01-01T00:00:00Z",
            event_type=event_type,  # type: ignore[arg-type]
            step="step6",
            payload={"seq": seq},
        )

    rt.append_run_event("proj-ev", _ev(1, "STAGE_UPDATE"))
    conn = sqlite3.connect(str(rt.db_path))
    try:
        rows = []
        for s in range(2, 10_100):
            etype = (
                "RUN_COMPLETED"
                if s == 50
                else ("RUN_FAILED" if s == 80 else ("THOUGHT_DELTA" if s % 2 == 0 else "TEXT_DELTA"))
            )
            rows.append(
                ("proj-ev", "run-1", s, "2026-01-01T00:00:00Z", etype, "step6", _ev(s, etype).model_dump_json())
            )
        conn.executemany(
            "INSERT INTO run_events (project_id, run_id, seq, ts, event_type, step, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()

    assert rt.append_run_event("proj-ev", _ev(10_100, "TEXT_DELTA")) == 10_100
    assert rt.max_run_event_seq("proj-ev", "run-1") == 10_100

    kept = rt.tail_run_events("proj-ev", "run-1", since_seq=0).events
    kept_seqs = {ev.seq for ev in kept}
    assert {1, 50, 80, 101, 10_100}.issubset(kept_seqs)
    assert 2 not in kept_seqs and 100 not in kept_seqs
    assert len(kept) == 10_003


def test_conformance_and_mounted_contract_inheritance_and_seal_validation(tmp_path: Path) -> None:
    svc, proj, _ = _make_services(tmp_path)
    try:
        # 1. Clean seal when neither conformance_snapshot nor mounted_contract is present.
        svc.init_project("proj-none", "general", ProjectSettingsSnapshot())
        view_none = svc.get_project_view("proj-none")
        prov_none = build_input_provenance(view_none, active_artifacts=[])
        assert prov_none.conformance_registry_sha256 is None
        assert prov_none.mounted_contract_digests == {}
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="proj-none",
                required_lease_epoch=view_none.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="ir-none-1",
                    )
                ],
                artifact_writes=[
                    _json_op(
                        "ir-none-1",
                        ArtifactKind.VAULT_IR,
                        "default",
                        {"project_id": "proj-none", "wave_number": 1},
                        input_provenance=prov_none,
                    )
                ],
            )
        )
        sealed_none = svc.seal_wave("proj-none", actor="human")
        assert sealed_none.wave_id == "wave-1"

        # 2. Active conformance_snapshot + mounted_contract recorded, pinned, and inherited.
        svc.init_project("proj-conf", "finance", ProjectSettingsSnapshot())
        view_c1 = svc.get_project_view("proj-conf")
        snap_payload = {"git_commit_sha": "abc123", "hubs": [], "crosswalks": [], "domains": []}
        mount_payload = {
            "upstream_project_id": "equities",
            "upstream_wave_number": 1,
            "entity_name": "hub_instrument",
            "mount_role": "EXTERNAL_READ_ONLY",
            "contract_epoch": 1,
            "contract_sha256": "1" * 64,
        }
        snap_op = _json_op("conf-r1", ArtifactKind.CONFORMANCE_SNAPSHOT, "default", snap_payload)
        mount_op = _json_op(
            "mnt-r1", ArtifactKind.MOUNTED_CONTRACT, "equities:hub_instrument", mount_payload
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="proj-conf",
                required_lease_epoch=view_c1.lease_fence_epoch,
                artifact_writes=[snap_op, mount_op],
            )
        )
        active_c1 = svc.list_artifacts("proj-conf", is_active_only=True, limit=50).items
        prov_c1 = build_input_provenance(view_c1, active_artifacts=active_c1)
        assert prov_c1.conformance_registry_sha256 == snap_op.content_sha256
        assert prov_c1.mounted_contract_digests == {
            "equities:hub_instrument": mount_op.content_sha256
        }

        svc.commit_changeset(
            ProjectChangeSet(
                project_id="proj-conf",
                required_lease_epoch=svc.get_project_view("proj-conf").lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-1",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="ir-conf-1",
                    )
                ],
                artifact_writes=[
                    _json_op(
                        "ir-conf-1",
                        ArtifactKind.VAULT_IR,
                        "default",
                        {"project_id": "proj-conf", "wave_number": 1},
                        input_provenance=prov_c1,
                    )
                ],
            )
        )
        # Caller expected_provenance drift fails closed with 409 REVISION_CONFLICT.
        stale_expected = prov_c1.model_copy(
            update={"mounted_contract_digests": {"equities:hub_instrument": "9" * 64}}
        )
        with pytest.raises(OpenDVError) as exc_exp:
            svc.seal_wave("proj-conf", actor="human", expected_provenance=stale_expected)
        assert exc_exp.value.error_code == ErrorCode.REVISION_CONFLICT

        svc.seal_wave("proj-conf", actor="human")
        pins_w1 = {(p.role, p.revision_id) for p in svc.list_wave_pins("proj-conf", "wave-1")}
        assert ("conformance_snapshot", "conf-r1") in pins_w1
        assert ("mounted_contract", "mnt-r1") in pins_w1

        # Auto-open Wave 2 inherits both active conformance_snapshot and mounted_contract pins.
        opened = svc.open_next_wave_if_needed(
            svc.get_project_view("proj-conf"), allow_auto_open=True
        )
        assert opened is not None
        wave2_mut, wave2_pins = opened
        assert wave2_mut.wave_id == "wave-2"
        inherited = {(p.role, p.revision_id) for p in wave2_pins}
        assert ("conformance_snapshot", "conf-r1") in inherited
        assert ("mounted_contract", "mnt-r1") in inherited

        # 3. Drift in conformance_snapshot triggers 409 REVISION_CONFLICT on seal.
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="proj-conf",
                required_lease_epoch=svc.get_project_view("proj-conf").lease_fence_epoch,
                wave_mutations=[wave2_mut],
                pin_revisions=wave2_pins,
            )
        )
        ir_w2_op = _json_op(
            "ir-conf-2",
            ArtifactKind.VAULT_IR,
            "default",
            {"project_id": "proj-conf", "wave_number": 2},
            wave_id="wave-2",
            input_provenance=prov_c1,
        )
        snap_drift_op = _json_op(
            "conf-r2",
            ArtifactKind.CONFORMANCE_SNAPSHOT,
            "default",
            {"git_commit_sha": "def456", "hubs": [], "crosswalks": [], "domains": []},
            wave_id="wave-2",
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="proj-conf",
                required_lease_epoch=svc.get_project_view("proj-conf").lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-2",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="ir-conf-2",
                    )
                ],
                artifact_writes=[ir_w2_op, snap_drift_op],
            )
        )
        with pytest.raises(OpenDVError) as exc_drift:
            svc.seal_wave("proj-conf", wave_id="wave-2", actor="human")
        assert exc_drift.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_drift.value.context or {}).get("reason") == "conformance_provenance_drift"

        # 4. Raw payload tamper on active mounted_contract fails closed with 409 REVISION_CONFLICT.
        prov_w2_live = build_input_provenance(
            svc.get_project_view("proj-conf"),
            active_artifacts=svc.list_artifacts("proj-conf", is_active_only=True, limit=50).items,
            target_wave_id="wave-2",
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id="proj-conf",
                required_lease_epoch=svc.get_project_view("proj-conf").lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id="wave-2",
                        certification_status="CERTIFIED",
                        active_vault_ir_rev_id="ir-conf-3",
                    )
                ],
                artifact_writes=[
                    _json_op(
                        "ir-conf-3",
                        ArtifactKind.VAULT_IR,
                        "default",
                        {"project_id": "proj-conf", "wave_number": 2, "rev": 3},
                        wave_id="wave-2",
                        input_provenance=prov_w2_live,
                    )
                ],
            )
        )
        db_path = proj.project_db_path("proj-conf")
        conn = sqlite3.connect(str(db_path))
        try:
            tampered = dict(mount_payload, contract_epoch=99)
            conn.execute(
                "UPDATE artifacts SET payload_json = ? WHERE revision_id = 'mnt-r1'",
                (dumps_jcs(tampered),),
            )
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(OpenDVError) as exc_tamper:
            svc.seal_wave("proj-conf", wave_id="wave-2", actor="human")
        assert exc_tamper.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_tamper.value.context or {}).get("reason") == "conformance_provenance_drift"
    finally:
        svc.close()


def test_mounted_contract_drift_and_multikey_conformance_snapshot_provenance(
    tmp_path: Path,
) -> None:
    svc, _, _ = _make_services(tmp_path)
    try:
        pid = "proj-multi-conf"
        svc.init_project(pid, "finance", ProjectSettingsSnapshot())
        view = svc.get_project_view(pid)
        snap_default = _json_op(
            "conf-def-1", ArtifactKind.CONFORMANCE_SNAPSHOT, "default",
            {"git_commit_sha": "aaa111", "hubs": [], "crosswalks": [], "domains": []},
        )
        snap_extra = _json_op(
            "conf-ext-1", ArtifactKind.CONFORMANCE_SNAPSHOT, "secondary",
            {"git_commit_sha": "bbb222", "hubs": [], "crosswalks": [], "domains": []},
        )
        mount_op = _json_op(
            "mnt-eq-1", ArtifactKind.MOUNTED_CONTRACT, "equities:hub_instrument",
            {"entity_name": "hub_instrument", "contract_epoch": 1, "contract_sha256": "1" * 64},
        )
        # compute_wave_input_provenance includes pending writes and hashes all active snapshots.
        expected_multi = sha256_jcs(
            {"default": snap_default.content_sha256, "secondary": snap_extra.content_sha256}
        )
        prov_pending = compute_wave_input_provenance(
            svc, view, "wave-1", pending_writes=[snap_default, snap_extra, mount_op]
        )
        assert prov_pending.conformance_registry_sha256 == expected_multi
        assert prov_pending.mounted_contract_digests == {
            "equities:hub_instrument": mount_op.content_sha256
        }

        svc.commit_changeset(
            ProjectChangeSet(
                project_id=pid,
                required_lease_epoch=view.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update", wave_id="wave-1",
                        certification_status="CERTIFIED", active_vault_ir_rev_id="ir-multi-1",
                    )
                ],
                artifact_writes=[
                    snap_default, snap_extra, mount_op,
                    _json_op(
                        "ir-multi-1", ArtifactKind.VAULT_IR, "default",
                        {"project_id": pid, "wave_number": 1}, input_provenance=prov_pending,
                    ),
                ],
            )
        )
        # Changing non-default snapshot key drifts conformance_registry_sha256 -> 409.
        snap_extra_v2 = _json_op(
            "conf-ext-2", ArtifactKind.CONFORMANCE_SNAPSHOT, "secondary",
            {"git_commit_sha": "ccc333", "hubs": [], "crosswalks": [], "domains": []},
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id=pid,
                required_lease_epoch=svc.get_project_view(pid).lease_fence_epoch,
                artifact_writes=[snap_extra_v2],
            )
        )
        with pytest.raises(OpenDVError) as exc_multi:
            svc.seal_wave(pid, actor="human")
        assert exc_multi.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_multi.value.context or {}).get("reason") == "conformance_provenance_drift"

        # Refresh IR provenance with multi-key snapshot, then drift mounted_contract -> 409.
        prov_after_multi = compute_wave_input_provenance(svc, svc.get_project_view(pid), "wave-1")
        mount_v2 = _json_op(
            "mnt-eq-2", ArtifactKind.MOUNTED_CONTRACT, "equities:hub_instrument",
            {"entity_name": "hub_instrument", "contract_epoch": 2, "contract_sha256": "2" * 64},
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id=pid,
                required_lease_epoch=svc.get_project_view(pid).lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update", wave_id="wave-1",
                        certification_status="CERTIFIED", active_vault_ir_rev_id="ir-multi-2",
                    )
                ],
                artifact_writes=[
                    _json_op(
                        "ir-multi-2", ArtifactKind.VAULT_IR, "default",
                        {"project_id": pid, "wave_number": 1, "rev": 2},
                        input_provenance=prov_after_multi,
                    ),
                    mount_v2,
                ],
            )
        )
        with pytest.raises(OpenDVError) as exc_mnt:
            svc.seal_wave(pid, actor="human")
        assert exc_mnt.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_mnt.value.context or {}).get("reason") == "conformance_provenance_drift"
    finally:
        svc.close()


def test_gc_unpinned_blobs_preserves_live_runtime_roots(tmp_path: Path) -> None:
    svc, proj, rt = _make_services(tmp_path)
    try:
        pid = "proj-gc-roots"
        svc.init_project(pid, "general", ProjectSettingsSnapshot())
        blobs = {
            name: (dumps_jcs_bytes({"name": name}), sha256_jcs({"name": name}))
            for name in ("draft", "ir", "preview", "orphan")
        }
        for name, (raw, sha) in blobs.items():
            svc.put_entity_blob(
                pid, sha, f"runtime_{name}", sha, raw, skip_canonical_reparse=True
            )

        rt.upsert_run_state(
            RunStateRecord(
                project_id=pid,
                run_id="run-gc-1",
                record_kind="attempt_snapshot",
                seq=0,
                payload_json=(
                    f'{{"attempt":1,"ir_sha256":"{blobs["ir"][1]}",'
                    f'"summary_json":{{"draft_ir_sha256":"{blobs["draft"][1]}"}}}}'
                ),
                updated_at="2026-01-01T00:00:00Z",
            )
        )
        rt.upsert_draft_preview(
            pid,
            "run-gc-1",
            f'{{"run_id":"run-gc-1","ir_sha256":"{blobs["preview"][1]}"}}',
            updated_at="2026-01-01T00:00:00Z",
        )
        deleted = svc.gc_unpinned_blobs(pid)
        assert deleted == 1
        assert svc.get_entity_blob(pid, blobs["draft"][1]) == {"name": "draft"}
        assert svc.get_entity_blob(pid, blobs["ir"][1]) == {"name": "ir"}
        assert svc.get_entity_blob(pid, blobs["preview"][1]) == {"name": "preview"}
        assert svc.get_entity_blob(pid, blobs["orphan"][1]) is None
        assert proj.verify_project_report(pid, deep_verify=True).ok
    finally:
        svc.close()
