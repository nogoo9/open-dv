"""Mid-Term Exam 1 (M1A) tests for Merkle JCS storage, tamper rejection, rename relinking, and streaming bundles."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import sqlite3
import tracemalloc
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import dumps_jcs_bytes, sha256_jcs
from opendv.models.merkle import MerkleArtifactManifest
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    InputProvenance,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import build_input_provenance
from opendv.project.stores._sqlite_ddl import open_sqlite_conn, run_ro_query
from opendv.project.stores._sqlite_merkle import (
    ENTITY_DIFF_EXCEPT_SQL,
    diff_revisions_except,
    gc_unpinned_blobs,
    hydrate_scoped_slice,
)
from opendv.project.stores._sqlite_queries import verify_project_db
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.project.stores.sqlite import SqliteProjectStore
from opendv.service.bundles import (
    export_project_bundle,
    import_project_bundle,
    inspect_and_verify_archive,
)


def _make_env(base_dir: Path) -> tuple[SqliteProjectStore, SqliteRuntimeStore, ProjectService]:
    home = base_dir / ".opendv"
    store = SqliteProjectStore(home)
    rt = SqliteRuntimeStore(home, host_id="m1a-test")
    svc = ProjectService(store, rt, user_state_dir=base_dir / "user_state", host_id="m1a-test")
    return store, rt, svc


def _meta(reason: str) -> RevisionMetadata:
    return RevisionMetadata(actor="human", reason=reason)


def _build_synthetic_ir_dict(
    project_id: str,
    *,
    wave_number: int = 1,
    num_tables: int,
    num_hubs: int,
    num_links: int,
    cols_per_table: int = 20,
    include_bronze_and_staging: bool = False,
) -> dict[str, Any]:
    """Construct a deterministic valid CertifiedVaultIR dictionary at target entity scale."""
    bronze = (
        [
            {
                "table_name": f"brz_{t:04d}",
                "source_id": "src_1",
                "source_table_id": f"t_{t:04d}",
                "zone_id": "Z0",
                "columns": [],
            }
            for t in range(num_tables)
        ]
        if include_bronze_and_staging
        else []
    )
    staging = (
        [
            {
                "view_name": f"stg_{t:04d}",
                "source_id": "src_1",
                "source_table_id": f"t_{t:04d}",
                "zone_id": "Z1",
                "col_lineage_mappings": {"bk_id": "bk_id"},
                "hash_recipes": [],
                "projected_fields": [],
                "lateral_unnests": [],
                "structured_extracts": [],
            }
            for t in range(num_tables)
        ]
        if include_bronze_and_staging
        else []
    )
    hubs = [
        {
            "hub_name": f"hub_{i:04d}",
            "zone_id": "Z2",
            "business_keys": [
                {
                    "table_id": f"t_{i:04d}",
                    "col_name": "bk_id",
                    "source_id": "src_1",
                    "key_tier": "TIER_1_GLOBAL_STANDARD",
                    "bkcc_value": "SYS",
                }
            ],
            "key_tier": "TIER_1_GLOBAL_STANDARD",
            "is_planned_concept": True,
            "source_bindings": [],
            "attributes": [],
            "survivorship_priority": [],
            "columns": [],
        }
        for i in range(num_hubs)
    ]
    links = [
        {
            "link_name": f"lnk_{i:04d}",
            "zone_id": "Z2",
            "link_kind": "STANDARD",
            "participants": [
                {
                    "hub_name": f"hub_{i % num_hubs:04d}",
                    "role_name": "lhs",
                    "fk_col_name": "hk_lhs",
                    "source_col_names": ["bk_id"],
                },
                {
                    "hub_name": f"hub_{(i + 1) % num_hubs:04d}",
                    "role_name": "rhs",
                    "fk_col_name": "hk_rhs",
                    "source_col_names": ["bk_id"],
                },
            ],
            "degenerate_keys": [],
            "source_bindings": [],
            "attributes": [],
            "columns": [],
            "physical_hints": {},
        }
        for i in range(num_links)
    ]
    sats = [
        {
            "sat_name": f"sat_{t:04d}",
            "zone_id": "Z2",
            "sat_kind": "STANDARD",
            "parent_name": f"hub_{t % num_hubs:04d}",
            "source_id": "src_1",
            "source_table_id": f"t_{t:04d}",
            "source_bindings": [],
            "load_mode": "INSERT_ONLY_DELTA",
            "child_dependent_keys": [],
            "driving_keys": [],
            "immutable_payload_fields": [],
            "attributes": [],
            "columns": [],
            "physical_hints": {},
        }
        for t in range(num_tables)
    ]
    triage = [
        {"table_id": f"t_{t:04d}", "col_name": f"c_{c:02d}", "disposition": "MODELED"}
        for t in range(num_tables)
        for c in range(cols_per_table)
    ]
    return {
        "ir_version": "2.0",
        "project_id": project_id,
        "ontology_version": f"1.{wave_number}.0",
        "wave_number": wave_number,
        "bronze_tables": bronze,
        "staging_views": staging,
        "hubs": hubs,
        "links": links,
        "satellites": sats,
        "column_triage": triage,
    }


def _mutate_tables_delta(
    base_ir: dict[str, Any],
    *,
    wave_number: int,
    start_table_idx: int,
    modified_tables: int,
    cols_per_table: int,
) -> dict[str, Any]:
    """Return a shallow-copied IR dict mutating `modified_tables` satellites and triage slices."""
    num_tables = len(base_ir["satellites"])
    sats = list(base_ir["satellites"])
    triage = list(base_ir["column_triage"])
    for offset in range(modified_tables):
        t_idx = (start_table_idx + offset) % num_tables
        sats[t_idx] = {**sats[t_idx], "companion_epoch": wave_number}
        c_idx = t_idx * cols_per_table
        triage[c_idx] = {**triage[c_idx], "rationale": f"wave-{wave_number}-table-{t_idx}"}
    return {
        **base_ir,
        "ontology_version": f"1.{wave_number}.0",
        "wave_number": wave_number,
        "satellites": sats,
        "column_triage": triage,
    }


def _seal_wave_with_ir(
    svc: ProjectService,
    project_id: str,
    ir_payload: dict[str, Any],
    *,
    wave_idx: int,
    parent_ir_rev: str | None,
    include_ontology: bool = False,
    load_prov_payloads: bool = True,
) -> str:
    view = svc.get_project_view(project_id)
    if view.open_wave_id is None:
        opened = svc.open_next_wave_if_needed(view, allow_auto_open=True)
        assert opened is not None
        wave_mut, pin_ops = opened
        svc.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                wave_mutations=[wave_mut],
                pin_revisions=pin_ops,
            )
        )
        view = svc.get_project_view(project_id)
    wid = view.open_wave_id
    assert wid is not None
    if include_ontology:
        ont = {
            "ontology_version": "1.0.0",
            "project_id": project_id,
            "concepts": [{"concept_uri": "urn:m1a:Entity", "label": "Entity"}],
            "relationships": [],
        }
        svc.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=f"ont-w{wave_idx}",
                        kind=ArtifactKind.ONTOLOGY,
                        key="default",
                        wave_id=wid,
                        content_sha256=sha256_jcs(ont),
                        payload=ont,
                        metadata=_meta(f"ontology wave {wave_idx}"),
                    )
                ],
            )
        )
        view = svc.get_project_view(project_id)
    active = svc.list_artifacts(
        project_id, is_active_only=True, limit=200, include_payload=load_prov_payloads
    ).items
    wave_arts = svc.list_artifacts(
        project_id, wave_id=wid, limit=200, include_payload=load_prov_payloads
    ).items
    prov: InputProvenance = build_input_provenance(
        view,
        active_artifacts=active,
        wave_artifacts=wave_arts,
        ocr_receipts=[],
        target_wave_id=wid,
    )
    rev_id = f"vault-w{wave_idx}"
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=view.lease_fence_epoch,
            wave_mutations=[WaveMutation(action="update", wave_id=wid, certification_status="CERTIFIED")],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id=rev_id,
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid,
                    parent_rev_id=parent_ir_rev,
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    input_provenance=prov,
                    metadata=_meta(f"vault wave {wave_idx}"),
                )
            ],
        )
    )
    svc.seal_wave(project_id, wave_id=wid, actor="human")
    return rev_id


def _blob_rows_snapshot(db_path: Path) -> dict[str, tuple[str, str, bytes]]:
    with closing(sqlite3.connect(db_path)) as conn:
        return {
            str(r[0]): (str(r[1]), str(r[2]), bytes(r[3]))
            for r in conn.execute(
                "SELECT entity_sha256, entity_kind, entity_key, jcs_bytes FROM entity_blobs"
            )
        }


def test_m1a_multi_wave_delta_dedup_and_rename_relinking(tmp_path: Path) -> None:
    """20 waves with 50 modified tables/wave grow entity_blobs O(delta) and relink cleanly on rename."""
    src_store, src_rt, src_svc = _make_env(tmp_path / "src_ws")
    pid = "m1a-20waves"
    src_svc.init_project(pid, "finance", ProjectSettingsSnapshot())

    num_tables, num_hubs, num_links, cols_per_table = 500, 50, 150, 20
    ir_cur = _build_synthetic_ir_dict(
        pid,
        wave_number=1,
        num_tables=num_tables,
        num_hubs=num_hubs,
        num_links=num_links,
        cols_per_table=cols_per_table,
    )
    # 500 tables -> 50 hubs + 150 links + 500 sats + 500 triage slices = 1,200 leaves
    expected_base_leaves = num_hubs + num_links + num_tables + num_tables
    parent_rev: str | None = None
    rev_ids: list[str] = []

    for wave_idx in range(1, 21):
        if wave_idx > 1:
            ir_cur = _mutate_tables_delta(
                ir_cur,
                wave_number=wave_idx,
                start_table_idx=(wave_idx - 1) * 50,
                modified_tables=50,
                cols_per_table=cols_per_table,
            )
        parent_rev = _seal_wave_with_ir(
            src_svc,
            pid,
            ir_cur,
            wave_idx=wave_idx,
            parent_ir_rev=parent_rev,
            include_ontology=(wave_idx == 1),
        )
        rev_ids.append(parent_rev)

    db_path = src_store.project_db_path(pid)
    with closing(sqlite3.connect(db_path)) as conn:
        blob_count = int(conn.execute("SELECT COUNT(*) FROM entity_blobs").fetchone()[0])
        lookup_count = int(conn.execute("SELECT COUNT(*) FROM entity_lookup").fetchone()[0])
        pin_count = int(
            conn.execute("SELECT COUNT(*) FROM wave_pinned_revisions WHERE role = 'vault_ir'").fetchone()[0]
        )
    # O(delta): 19 subsequent waves * 50 tables * (1 sat + 1 triage slice) = 1,900 new blobs
    assert blob_count == expected_base_leaves + 19 * 100
    # Lookup rows track all 20 revisions * 1,200 leaves (+1 ontology concept slice=0)
    assert lookup_count == 20 * expected_base_leaves
    assert pin_count == 20
    assert src_svc.verify_project(pid).ok is True

    # Historical Wave 1 and Wave 20 both rehydrate accurately
    w1_ir = CertifiedVaultIR.model_validate(
        src_svc.get_artifact(pid, revision_id=rev_ids[0], include_payload=True).payload
    )
    w20_ir = CertifiedVaultIR.model_validate(
        src_svc.get_artifact(pid, revision_id=rev_ids[-1], include_payload=True).payload
    )
    assert w1_ir.wave_number == 1 and w20_ir.wave_number == 20
    assert w1_ir.satellites[0].companion_epoch is None
    assert w20_ir.satellites[0].companion_epoch == 11  # wrapped twice over 500 tables

    # Export and import twice (original + conflict="rename") into destination workspace
    bundle_zip = tmp_path / "m1a_20waves.core.opendv.zip"
    _, manifest = export_project_bundle(src_svc, src_rt, pid, bundle_zip, mode="core_project_state")
    blob_shards = [n for n in manifest.entries if n.startswith("artifacts/blobs/") and n.endswith(".jsonl")]
    assert blob_shards and len(blob_shards) <= 64

    dst_store, dst_rt, dst_svc = _make_env(tmp_path / "dst_ws")
    rep_orig = import_project_bundle(dst_svc, dst_rt, bundle_zip, conflict="fail")
    rep_ren = import_project_bundle(dst_svc, dst_rt, bundle_zip, conflict="rename")
    assert rep_orig.project_id == pid
    assert rep_ren.project_id == f"{pid}-copy"

    orig_blobs = _blob_rows_snapshot(dst_store.project_db_path(pid))
    ren_blobs = _blob_rows_snapshot(dst_store.project_db_path(rep_ren.project_id))
    assert orig_blobs == ren_blobs  # entity_blobs remain content-addressed and immutable

    # Check relinking of project_id, active_vault_ir_rev_id, and wave_pinned_revisions
    orig_view = dst_svc.get_project_view(pid)
    ren_view = dst_svc.get_project_view(rep_ren.project_id)
    assert ren_view.active_vault_ir_rev_id is not None
    assert ren_view.active_vault_ir_rev_id != orig_view.active_vault_ir_rev_id
    with closing(sqlite3.connect(dst_store.project_db_path(rep_ren.project_id))) as conn:
        ren_pins = conn.execute(
            "SELECT wave_id, revision_id FROM wave_pinned_revisions WHERE role = 'vault_ir'"
        ).fetchall()
        art_revs = {str(r[0]) for r in conn.execute("SELECT revision_id FROM artifacts")}
        orig_pin_revs = {
            p.revision_id
            for w in orig_view.waves
            if w.status == "SEALED"
            for p in dst_svc.list_wave_pins(pid, w.wave_id)
            if p.role == "vault_ir"
        }
    assert len(ren_pins) == 20
    ren_pin_revs = {str(r[1]) for r in ren_pins}
    assert ren_pin_revs.issubset(art_revs)
    assert ren_pin_revs.isdisjoint(orig_pin_revs)
    assert ren_view.active_vault_ir_rev_id in ren_pin_revs
    ren_active_ir = CertifiedVaultIR.model_validate(
        dst_svc.get_artifact(
            rep_ren.project_id, revision_id=ren_view.active_vault_ir_rev_id, include_payload=True
        ).payload
    )
    assert ren_active_ir.project_id == rep_ren.project_id
    assert dst_svc.verify_project(rep_ren.project_id).ok is True


def test_m1a_tamper_rejection_in_verify_project_db_and_zip_guard(tmp_path: Path) -> None:
    """verify_project_db() and zip_guard reject tampered entity_blobs, manifests, and blob shards."""
    store, rt, svc = _make_env(tmp_path / "ws")
    pid = "m1a-tamper"
    svc.init_project(pid, "finance", ProjectSettingsSnapshot())
    ir = _build_synthetic_ir_dict(pid, num_tables=10, num_hubs=2, num_links=3, cols_per_table=4)
    view = svc.get_project_view(pid)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=view.open_wave_id,
                    content_sha256=sha256_jcs(ir),
                    payload=ir,
                    metadata=_meta("seed"),
                )
            ],
        )
    )
    bundle_zip = tmp_path / "clean.core.opendv.zip"
    export_project_bundle(svc, rt, pid, bundle_zip)

    # 1. SQLite tamper: corrupt 1 byte in entity_blobs -> verify_project_db() fails
    db_path = store.project_db_path(pid)
    lpath = store.project_lock_path(pid)
    with closing(sqlite3.connect(db_path)) as conn:
        sha, raw = conn.execute(
            "SELECT entity_sha256, jcs_bytes FROM entity_blobs LIMIT 1"
        ).fetchone()
        corrupted = bytearray(raw)
        corrupted[1] ^= 0x01
        conn.execute(
            "UPDATE entity_blobs SET jcs_bytes = ? WHERE entity_sha256 = ?",
            (bytes(corrupted), sha),
        )
        conn.commit()
    rep_blob = run_ro_query(
        db_path,
        lambda c: verify_project_db(c, pid, db_path.parent, ()),
        stop_roots=(),
        recovery_lock_path=lpath,
    )
    assert rep_blob.ok is False and any("mismatch" in e.lower() for e in rep_blob.errors)

    # Restore valid blob, then corrupt Merkle manifest_sha256 -> verify_project_db() fails
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE entity_blobs SET jcs_bytes = ? WHERE entity_sha256 = ?", (raw, sha))
        raw_manifest = json.loads(
            conn.execute("SELECT payload_json FROM artifacts WHERE revision_id = 'ir-1'").fetchone()[0]
        )
        raw_manifest["header"]["manifest_sha256"] = "0" * 64
        conn.execute(
            "UPDATE artifacts SET payload_json = ? WHERE revision_id = 'ir-1'",
            (dumps_jcs_bytes(raw_manifest).decode("utf-8"),),
        )
        conn.commit()
    rep_hdr = run_ro_query(
        db_path,
        lambda c: verify_project_db(c, pid, db_path.parent, ()),
        stop_roots=(),
        recovery_lock_path=lpath,
    )
    assert rep_hdr.ok is False and any("mismatch" in e.lower() for e in rep_hdr.errors)

    # 2. Archive tamper: corrupt 1 byte inside artifacts/blobs/*.jsonl (even with re-signed manifest.json)
    tampered_blob_zip = tmp_path / "tampered_blob.opendv.zip"
    with zipfile.ZipFile(bundle_zip, "r") as src_zf, zipfile.ZipFile(tampered_blob_zip, "w") as dst_zf:
        manifest_obj = json.loads(src_zf.read("manifest.json").decode("utf-8"))
        for info in src_zf.infolist():
            if info.filename == "manifest.json":
                continue
            data = src_zf.read(info.filename)
            if info.filename.startswith("artifacts/blobs/") and info.filename.endswith(".jsonl"):
                line_obj = json.loads(data.splitlines()[0].decode("utf-8"))
                line_obj["jcs_json"]["_tamper"] = 1
                rest = b"\n".join(data.splitlines()[1:])
                data = dumps_jcs_bytes(line_obj) + b"\n" + (rest + b"\n" if rest else b"")
                manifest_obj["entries"][info.filename] = {
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "uncompressed_bytes": len(data),
                }
            dst_zf.writestr(info.filename, data, compress_type=info.compress_type)
        dst_zf.writestr("manifest.json", dumps_jcs_bytes(manifest_obj) + b"\n", compress_type=zipfile.ZIP_DEFLATED)

    with pytest.raises(OpenDVError) as exc_blob:
        inspect_and_verify_archive(tampered_blob_zip)
    assert exc_blob.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH

    # 3. Archive tamper: non-JSONL entry under artifacts/blobs/ rejected by zip_guard
    non_jsonl_zip = tmp_path / "non_jsonl_blob.opendv.zip"
    with zipfile.ZipFile(bundle_zip, "r") as src_zf, zipfile.ZipFile(non_jsonl_zip, "w") as dst_zf:
        manifest_obj = json.loads(src_zf.read("manifest.json").decode("utf-8"))
        for info in src_zf.infolist():
            if info.filename != "manifest.json":
                dst_zf.writestr(info.filename, src_zf.read(info.filename), compress_type=info.compress_type)
        evil = b"not jsonl"
        dst_zf.writestr("artifacts/blobs/evil.txt", evil, compress_type=zipfile.ZIP_DEFLATED)
        manifest_obj["entries"]["artifacts/blobs/evil.txt"] = {
            "sha256": hashlib.sha256(evil).hexdigest(),
            "uncompressed_bytes": len(evil),
        }
        dst_zf.writestr("manifest.json", dumps_jcs_bytes(manifest_obj) + b"\n", compress_type=zipfile.ZIP_DEFLATED)

    with pytest.raises(OpenDVError) as exc_sec:
        inspect_and_verify_archive(non_jsonl_zip)
    assert exc_sec.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_m1a_streaming_json_array_and_fast_merkle_verify_edge_cases(tmp_path: Path) -> None:
    """Verify streaming JSON array edge cases (1-byte escape split, depth/size) and fast verify."""
    from opendv.service.bundles._streaming_json_array import _JsonArrayStreamParser

    # 1. _JsonArrayStreamParser: 1-byte chunks splitting escaped quote/backslash + depth/size caps
    payload = b'[{"k":"x\\\\\\"\\n\\b"},"tail"]'
    parser = _JsonArrayStreamParser(max_element_bytes=1024, max_depth=64, label="t.json")
    elems = [el for b in payload for el in parser.feed(bytes([b]))]
    parser.finish()
    assert [json.loads(e.decode("utf-8")) for e in elems] == [{"k": 'x\\"\n\b'}, "tail"]

    with pytest.raises(OpenDVError) as exc_depth:
        p_d = _JsonArrayStreamParser(max_element_bytes=1024, max_depth=3, label="d.json")
        list(p_d.feed(b"[[[[1]]]]"))
    assert exc_depth.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    with pytest.raises(OpenDVError) as exc_sz:
        p_s = _JsonArrayStreamParser(max_element_bytes=8, max_depth=64, label="s.json")
        list(p_s.feed(b'[{"too_long":1}]'))
    assert exc_sz.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. Fast batch verify (`deep_verify=False`) catches header/leaves/logical SHA/FK/non-JCS/blobs
    store, _, svc = _make_env(tmp_path / "ws_fast")
    pid = "m1a-fast-edges"
    svc.init_project(pid, "enterprise", ProjectSettingsSnapshot())
    ir = _build_synthetic_ir_dict(pid, wave_number=1, num_tables=2, num_hubs=1, num_links=1, cols_per_table=2)
    view = svc.get_project_view(pid)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-fast",
                    kind=ArtifactKind.VAULT_IR,
                    key="W001",
                    wave_id=view.open_wave_id,
                    content_sha256=sha256_jcs(ir),
                    payload=ir,
                    metadata=_meta("fast edges"),
                )
            ],
        )
    )
    db_path = store.project_db_path(pid)
    orig_row = None
    with closing(sqlite3.connect(db_path)) as conn:
        orig_row = conn.execute(
            "SELECT payload_json, content_sha256 FROM artifacts WHERE revision_id = 'ir-fast'"
        ).fetchone()
    assert orig_row is not None
    orig_json, orig_sha = str(orig_row[0]), str(orig_row[1])

    def _run_verify(*, deep: bool = False) -> Any:
        with closing(open_sqlite_conn(db_path, read_only=True)) as rc:
            return verify_project_db(rc, pid, db_path.parent, (), deep_verify=deep)

    # 2a. Mutated header float non-JCS (`1.0`) even with recomputed manifest_sha256 fails fast check
    m_float = json.loads(orig_json)
    m_float["header"]["extra_f"] = 1
    bad_raw = json.dumps(m_float, separators=(",", ":"), sort_keys=True).replace('"extra_f":1', '"extra_f":1.0')
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE artifacts SET payload_json = ? WHERE revision_id = 'ir-fast'", (bad_raw,))
        conn.commit()
    assert _run_verify().ok is False

    # 2b. Re-signed b"{bad}" blob passes SHA/outer-brace fast check, caught by deep_verify=True
    bad_blob = b"{bad}"
    bad_sha = hashlib.sha256(bad_blob).hexdigest()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE artifacts SET payload_json = ? WHERE revision_id = 'ir-fast'", (orig_json,))
        conn.execute(
            "INSERT INTO entity_blobs (entity_sha256, entity_kind, entity_key, jcs_bytes) "
            "VALUES (?, 'hub', 'hub_bad', ?)",
            (bad_sha, bad_blob),
        )
        conn.commit()
    assert _run_verify(deep=False).ok is True
    assert _run_verify(deep=True).ok is False

    # 2c. Non-object JSON b"[1]" with matching SHA caught by deep_verify=False
    arr_blob = b"[1]"
    arr_sha = hashlib.sha256(arr_blob).hexdigest()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DELETE FROM entity_blobs WHERE entity_sha256 = ?", (bad_sha,))
        conn.execute(
            "INSERT INTO entity_blobs (entity_sha256, entity_kind, entity_key, jcs_bytes) "
            "VALUES (?, 'hub', 'hub_arr', ?)",
            (arr_sha, arr_blob),
        )
        conn.commit()
    assert _run_verify(deep=False).ok is False

    # 2d. Missing FK blob in entity_lookup -> integrity_ok=False parity under deep_verify=False
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DELETE FROM entity_blobs WHERE entity_sha256 = ?", (arr_sha,))
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("UPDATE entity_lookup SET entity_sha256 = ? WHERE revision_id = 'ir-fast'", ("f" * 64,))
        conn.commit()
    rep_fk = _run_verify(deep=False)
    assert rep_fk.ok is False and rep_fk.integrity_ok is False


def _setup_5k_project(tmp_path: Path) -> tuple[SqliteProjectStore, SqliteRuntimeStore, ProjectService, dict[str, Any]]:
    store, rt, svc = _make_env(tmp_path / "ws_5k")
    pid = "m1a-5000-tables"
    svc.init_project(pid, "enterprise", ProjectSettingsSnapshot())
    ir_w1 = _build_synthetic_ir_dict(
        pid, wave_number=1, num_tables=5000, num_hubs=500, num_links=1500, cols_per_table=20
    )
    CertifiedVaultIR.model_validate(ir_w1)
    view = svc.get_project_view(pid)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-5k-w1",
                    kind=ArtifactKind.VAULT_IR,
                    key="W001",
                    wave_id=view.open_wave_id,
                    content_sha256=sha256_jcs(ir_w1),
                    payload=ir_w1,
                    metadata=_meta("5k wave 1"),
                )
            ],
        )
    )
    return store, rt, svc, ir_w1


def test_m1a_5000_table_synthetic_ir_merkle_and_streaming_roundtrip(tmp_path: Path) -> None:
    """5,000-table IR (500 hubs, 1,500 links, 5,000 sats, 100,000 cols) round-trips via Merkle & streaming JSONL."""
    store, rt, svc, ir_w1 = _setup_5k_project(tmp_path)
    pid = "m1a-5000-tables"

    manifest_env = store.get_artifact(
        pid, revision_id="ir-5k-w1", include_payload=True, include_manifest=True
    )
    manifest = MerkleArtifactManifest.model_validate(manifest_env.payload)
    assert len(manifest.sorted_leaves["hub"]) == 500
    assert len(manifest.sorted_leaves["link"]) == 1500
    assert len(manifest.sorted_leaves["satellite"]) == 5000
    assert len(manifest.sorted_leaves["column_triage_slice"]) == 5000

    # Wave 2 50-table delta -> O(delta) 100 modified leaves (50 sats + 50 triage slices)
    ir_w2 = _mutate_tables_delta(
        ir_w1, wave_number=2, start_table_idx=0, modified_tables=50, cols_per_table=20
    )
    view = svc.get_project_view(pid)
    svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-5k-w2",
                    kind=ArtifactKind.VAULT_IR,
                    key="W001",
                    wave_id=view.open_wave_id,
                    parent_rev_id="ir-5k-w1",
                    content_sha256=sha256_jcs(ir_w2),
                    payload=ir_w2,
                    metadata=_meta("5k wave 2 delta"),
                )
            ],
        )
    )
    diff = store.diff_revisions(pid, "ir-5k-w1", "ir-5k-w2")
    assert diff["added"] == [] and diff["removed"] == []
    assert len(diff["modified"]) == 100

    out_zip = tmp_path / "m1a_5k.core.opendv.zip"
    _, b_manifest = export_project_bundle(svc, rt, pid, out_zip)
    blob_shards = [n for n in b_manifest.entries if n.startswith("artifacts/blobs/") and n.endswith(".jsonl")]
    assert blob_shards and len(blob_shards) <= 64

    verified = inspect_and_verify_archive(out_zip)
    assert verified.manifest.project_id == pid

    # Import into same workspace with conflict="rename" and verify full rehydration
    rep = import_project_bundle(svc, rt, out_zip, conflict="rename")
    assert rep.project_id == f"{pid}-copy"
    rehydrated = CertifiedVaultIR.model_validate(
        svc.get_artifact(rep.project_id, kind=ArtifactKind.VAULT_IR, key="W001", include_payload=True).payload
    )
    assert rehydrated.project_id == rep.project_id
    assert len(rehydrated.hubs) == 500
    assert len(rehydrated.links) == 1500
    assert len(rehydrated.satellites) == 5000
    assert len(rehydrated.column_triage) == 100_000


@pytest.mark.benchmark
def test_m1a_5000_table_heap_and_latency_benchmarks(tmp_path: Path) -> None:
    """M1A exam: 5,000-table (22k-leaf) x 20 delta waves (<500 ms verify, <=32 MiB heap, <10 ms diff)."""
    import time

    store, rt, svc = _make_env(tmp_path / "ws_5k_20w")
    pid = "m1a-5000-20waves"
    svc.init_project(pid, "enterprise", ProjectSettingsSnapshot())
    num_tables, num_hubs, num_links, cols_per_table = 5000, 500, 1500, 20
    ir_cur = _build_synthetic_ir_dict(
        pid,
        wave_number=1,
        num_tables=num_tables,
        num_hubs=num_hubs,
        num_links=num_links,
        cols_per_table=cols_per_table,
        include_bronze_and_staging=True,
    )
    CertifiedVaultIR.model_validate(ir_cur)
    # 500 hubs + 1,500 links + 5,000 sats + 5,000 staging + 5,000 bronze + 5,000 triage = 22,000
    expected_base_leaves = num_hubs + num_links + 4 * num_tables
    parent_rev: str | None = None
    rev_ids: list[str] = []
    for wave_idx in range(1, 21):
        if wave_idx > 1:
            ir_cur = _mutate_tables_delta(
                ir_cur,
                wave_number=wave_idx,
                start_table_idx=(wave_idx - 1) * 50,
                modified_tables=50,
                cols_per_table=cols_per_table,
            )
        parent_rev = _seal_wave_with_ir(
            svc,
            pid,
            ir_cur,
            wave_idx=wave_idx,
            parent_ir_rev=parent_rev,
            load_prov_payloads=False,
        )
        rev_ids.append(parent_rev)

    db_path = store.project_db_path(pid)
    with closing(sqlite3.connect(db_path)) as conn:
        blob_count = int(conn.execute("SELECT COUNT(*) FROM entity_blobs").fetchone()[0])
        lookup_count = int(conn.execute("SELECT COUNT(*) FROM entity_lookup").fetchone()[0])
        pin_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM wave_pinned_revisions WHERE role = 'vault_ir'"
            ).fetchone()[0]
        )
    # O(delta): 19 subsequent waves * 50 modified tables * (1 sat + 1 triage slice) = 1,900 new blobs
    assert blob_count == expected_base_leaves + 19 * 100
    assert lookup_count == 20 * expected_base_leaves
    assert pin_count == 20

    # 1. verify_project_db(deep_verify=False) < 500 ms across all 20 waves / 22k leaves
    with closing(open_sqlite_conn(db_path, read_only=True)) as conn:
        t0 = time.perf_counter()
        rep_db = verify_project_db(conn, pid, db_path.parent, (), deep_verify=False)
        verify_ms = (time.perf_counter() - t0) * 1000.0
    assert rep_db.ok is True, rep_db.errors
    print(
        f"\n[M1A] blobs={blob_count} lookups={lookup_count} "
        f"verify_ms={verify_ms:.2f}"
    )
    if os.environ.get("OPENDV_ENFORCE_PERF_SLAS") == "1":
        assert verify_ms < 500.0, f"verify_project_db took {verify_ms:.2f} ms (limit < 500 ms)"
    else:
        assert verify_ms < 15_000.0, f"verify_project_db hung: {verify_ms:.2f} ms"

    # 2. Export / verify / import(rename) streaming bundle peaks <= 32 MiB Python heap
    out_zip = tmp_path / "bench_5k_20w.core.opendv.zip"
    max_heap = 32 * 1024 * 1024
    peaks: dict[str, int] = {}

    gc.collect()
    tracemalloc.start()
    _, b_manifest = export_project_bundle(svc, rt, pid, out_zip)
    _, peaks["export"] = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    blob_shards = [
        n for n in b_manifest.entries if n.startswith("artifacts/blobs/") and n.endswith(".jsonl")
    ]
    assert blob_shards and len(blob_shards) <= 64

    gc.collect()
    tracemalloc.start()
    inspect_and_verify_archive(out_zip)
    _, peaks["verify"] = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    gc.collect()
    tracemalloc.start()
    rep_imp = import_project_bundle(svc, rt, out_zip, conflict="rename")
    _, peaks["import"] = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert rep_imp.project_id == f"{pid}-copy"
    assert svc.verify_project(rep_imp.project_id).ok is True
    peak_summary = " ".join(f"{k}_mib={v / 1048576:.2f}" for k, v in peaks.items())
    print(f"[M1A] shards={len(blob_shards)} {peak_summary}")
    for stage, peak_bytes in peaks.items():
        assert peak_bytes <= max_heap, (
            f"Streaming {stage} tracemalloc peak {peak_bytes / 1048576:.2f} MiB > 32 MiB"
        )

    # 3. SQL EXCEPT wave diff between Wave 19 and Wave 20 < 10 ms
    with closing(open_sqlite_conn(db_path, read_only=True)) as conn:
        _ = conn.execute(ENTITY_DIFF_EXCEPT_SQL, (rev_ids[-2], rev_ids[-1])).fetchall()
        t_diff = time.perf_counter()
        changed = conn.execute(ENTITY_DIFF_EXCEPT_SQL, (rev_ids[-1], rev_ids[-2])).fetchall()
        diff_ms = (time.perf_counter() - t_diff) * 1000.0
        full_diff = diff_revisions_except(conn, rev_ids[-2], rev_ids[-1])
    print(f"[M1A] diff_ms={diff_ms:.2f}")
    assert len(changed) == 100
    assert len(full_diff["modified"]) == 100
    if os.environ.get("OPENDV_ENFORCE_PERF_SLAS") == "1":
        assert diff_ms < 10.0, f"SQL EXCEPT wave diff took {diff_ms:.2f} ms (limit < 10 ms)"
    else:
        assert diff_ms < 5_000.0, f"SQL EXCEPT wave diff hung: {diff_ms:.2f} ms"


def test_sqlite_merkle_hydrate_scoped_slice_diff_and_gc(tmp_path: Path) -> None:
    """Exercise hydrate_scoped_slice, add/remove revision diffs, and pinned-extra GC retention."""
    store, _, svc = _make_env(tmp_path)
    pid = "p-merkle"
    svc.init_project(pid, "finance", ProjectSettingsSnapshot())
    ir1 = _build_synthetic_ir_dict(pid, wave_number=1, num_tables=1, num_hubs=1, num_links=0, cols_per_table=1)
    hub0 = ir1["hubs"][0]
    hub1 = {**hub0, "hub_name": "hub_extra", "concept_uri": "urn:ent:extra"}
    ir2 = {**ir1, "hubs": [hub1]}

    for rev_id, parent_id, ir_dict in (("rev-1", None, ir1), ("rev-2", "rev-1", ir2)):
        view = svc.get_project_view(pid)
        wid = view.open_wave_id
        assert wid is not None
        prov = build_input_provenance(
            view, active_artifacts=[], wave_artifacts=[], ocr_receipts=[], target_wave_id=wid
        )
        svc.commit_changeset(
            ProjectChangeSet(
                project_id=pid,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rev_id,
                        kind=ArtifactKind.VAULT_IR,
                        key="default",
                        wave_id=wid,
                        parent_rev_id=parent_id,
                        content_sha256=sha256_jcs(ir_dict),
                        payload=ir_dict,
                        input_provenance=prov,
                        metadata=_meta(rev_id),
                    )
                ],
            )
        )

    with closing(open_sqlite_conn(store.project_db_path(pid), read_only=False)) as conn:
        slc = hydrate_scoped_slice(conn, pid, "rev-2", {"hub": ["hub_extra"]}, deep_verify=True)
        assert "hub_extra" in slc.entities["hub"]
        d = diff_revisions_except(conn, "rev-1", "rev-2")
        assert d["added"] and d["removed"]
        with pytest.raises(OpenDVError) as exc_info:
            hydrate_scoped_slice(conn, pid, "rev-missing", {"hub": ["hub_extra"]})
        assert exc_info.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
        pinned_sha = str(
            conn.execute("SELECT content_sha256 FROM artifacts WHERE revision_id = 'rev-2'").fetchone()[0]
        )
        assert gc_unpinned_blobs(conn, pinned_extra_sha256s=[pinned_sha]) >= 0
