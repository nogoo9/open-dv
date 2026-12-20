"""Phase 2 & Step 15 Bundle v2 streaming, inner JCS, waves/sources, receipts, and ProjectService tests."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
from opendv.models import (
    BundleEntryDigest,
    BundleManifest,
    CertifiedVaultIR,
    ConnectorConfigPayload,
    DocumentMap,
    ErrorCode,
    ExternalMcpReceipt,
    GraphAOntology,
    OcrPageReceipt,
    OpenDVError,
    PageMapSpec,
    ProjectSettingsSnapshot,
    RevisionMetadata,
    SourceProfile,
    SourceSummary,
    TableProfile,
    TargetManifest,
    dumps_jcs_bytes,
    sha256_jcs,
)
from opendv.models.events import GroundingReceipt
from opendv.models.project_spi import (
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    RunStateRecord,
    SourceMutation,
    WavePinOp,
    WaveRecord,
)
from opendv.service.bundles import (
    export_project_bundle,
    import_project_bundle,
    inspect_and_verify_archive,
)
from opendv.service.bundles._bundle_validate import prevalidate_bundle_entries
from opendv.service.bundles.zip_guard import (
    CHUNK_SIZE,
    MAX_JSON_OBJECT_BYTES,
    TARGET_MANIFEST_ENTRY,
)
from opendv.storage.local_runner import materialize_duckdb_local
from tests.helpers.archive_builder import ArchiveFixtureBuilder
from tests.service.test_bundle_security_and_cross_os import (
    _LocalSecretStore,
    _make_bundle_env,
    _make_sample_ir,
    _seed_project,
)


def _signed_bundle(
    dest: Path,
    *,
    project_id: str = "am-ibor-2026",
    mode: str = "core_project_state",
    entries: dict[str, bytes],
) -> Path:
    manifest_entries: dict[str, BundleEntryDigest] = {}
    with zipfile.ZipFile(dest, "w") as zf:
        for name, raw in sorted(entries.items()):
            comp = (
                zipfile.ZIP_STORED
                if name.startswith(("sources/", "targets/")) and name != TARGET_MANIFEST_ENTRY
                else zipfile.ZIP_DEFLATED
            )
            zf.writestr(name, raw, compress_type=comp)
            manifest_entries[name] = BundleEntryDigest(
                sha256=hashlib.sha256(raw).hexdigest(),
                uncompressed_bytes=len(raw),
            )
        manifest = BundleManifest(
            bundle_version="2.0",
            mode=mode,  # type: ignore[arg-type]
            project_id=project_id,
            created_at=datetime.now(tz=UTC).isoformat(),
            source_os="posix",
            entries=manifest_entries,
        )
        zf.writestr(
            "manifest.json",
            dumps_jcs_bytes(manifest.model_dump(mode="json")) + b"\n",
            compress_type=zipfile.ZIP_DEFLATED,
        )
    return dest


def test_streaming_64kb_export_and_import_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import opendv.project.stores.sqlite as sqlite_mod

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)

    # Replace src_db binary with a 1.25 MB payload so multi-chunk 64 KB reads occur
    big_bytes = (b"SQLite format 3\x00" + (b"Z" * 1008)) * 1280
    big_sha = hashlib.sha256(big_bytes).hexdigest()
    view = src_svc.get_project_view("am-ibor-2026")
    src_svc.commit_changeset(
        ProjectChangeSet(
            project_id="am-ibor-2026",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="att-src_db-big",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src_db",
                    wave_id="wave-1",
                    content_sha256=big_sha,
                    attachment_bytes=big_bytes,
                    attachment_filename="ibor.sqlite",
                    metadata=RevisionMetadata(actor="human", reason="big binary"),
                )
            ],
        )
    )

    read_sizes: list[int] = []
    orig_fdopen = sqlite_mod.os.fdopen

    def _spy_fdopen(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        fh = orig_fdopen(fd, mode, *args, **kwargs)
        if "b" in mode and "r" in mode:
            orig_read = fh.read

            def _tracked_read(size: int = -1) -> bytes:
                read_sizes.append(size)
                return orig_read(size)

            fh.read = _tracked_read  # type: ignore[method-assign]
        return fh

    monkeypatch.setattr(sqlite_mod.os, "fdopen", _spy_fdopen)

    out_zip = tmp_path / "exports" / "streaming.full_demo.opendv.zip"
    _, manifest = export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", out_zip, mode="full_demo"
    )
    assert manifest.bundle_version == "2.0"
    assert "sources.json" in manifest.entries
    att_member = "sources/src_db/att-src_db-big/ibor.sqlite"
    assert att_member in manifest.entries
    assert manifest.entries[att_member].sha256 == big_sha
    assert manifest.entries[att_member].uncompressed_bytes == len(big_bytes)
    # Must read strictly in <= CHUNK_SIZE (64 KB) chunks — never full-file read(-1)
    assert read_sizes
    assert all(0 < sz <= CHUNK_SIZE for sz in read_sizes)
    assert len(read_sizes) >= len(big_bytes) // CHUNK_SIZE

    dst_home = tmp_path / "dst_ws"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    dst_root = dst_home / "projects"
    rep = import_project_bundle(
        dst_svc, dst_rt, out_zip, secret_store=dst_secrets, projects_root=dst_root
    )
    assert rep.project_id == "am-ibor-2026"
    assert "src_db" not in rep.missing_source_ids
    att_env = dst_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.SOURCE_ATTACHMENT, key="src_db")
    assert att_env.attachment_ref == att_member
    assert (dst_root / "am-ibor-2026" / att_env.attachment_ref).read_bytes() == big_bytes
    src_doc = next(s for s in dst_svc.get_project_view("am-ibor-2026").sources if s.source_id == "src_doc")
    assert src_doc.approved_scan_pages == [1]


def test_streaming_export_size_overflow_cleans_temp_zip(
    tmp_path: Path,
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    big_bytes = b"X" * (512 * 1024)
    view = src_svc.get_project_view("am-ibor-2026")
    src_svc.commit_changeset(
        ProjectChangeSet(
            project_id="am-ibor-2026",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="att-src_db-overflow",
                    kind=ArtifactKind.SOURCE_ATTACHMENT,
                    key="src_db",
                    wave_id="wave-1",
                    content_sha256=hashlib.sha256(big_bytes).hexdigest(),
                    attachment_bytes=big_bytes,
                    attachment_filename="ibor.sqlite",
                    metadata=RevisionMetadata(actor="human", reason="overflow"),
                )
            ],
        )
    )

    exports_dir = tmp_path / "exports"
    out_zip = exports_dir / "overflow.opendv.zip"

    with pytest.raises(OpenDVError) as exc_info:
        export_project_bundle(
            src_svc,
            src_rt,
            "am-ibor-2026",
            out_zip,
            mode="full_demo",
            max_uncompressed_bytes=256 * 1024,
        )
    assert exc_info.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED
    assert not out_zip.exists()
    assert list(exports_dir.iterdir()) == []
    assert src_svc.list_leases("am-ibor-2026") == []


def test_sources_json_roundtrip_and_malformed_rejections(tmp_path: Path) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    src_summary = SourceSummary(
        source_id="src_doc",
        kind="pdf",
        uri_or_filename="guide.pdf",
        status="READY_OFFLINE",
        table_count=0,
        page_count=2,
        approved_scan_pages=[1, 2],
        connector_config=ConnectorConfigPayload(
            adapter_id="pdf",
            display_name="PDF",
            uri_or_path="guide.pdf",
            secret_refs=["PDF_KEY"],
        ),
        attached_at=datetime.now(tz=UTC).isoformat(),
    )
    # source_digests omits approved_scan_pages; sources.json supplies them
    entries = builder._base_core_entries(
        sources=[src_summary],
        extra_entries={
            "sources.json": dumps_jcs_bytes([src_summary.model_dump(mode="json")]) + b"\n",
            "source_digests.json": dumps_jcs_bytes({"src_doc": {"binary_sha256": None}}) + b"\n",
        },
    )
    ok_zip = _signed_bundle(tmp_path / "sources_ok.opendv.zip", entries=entries)
    ws_ok = tmp_path / "ws_ok"
    svc, _, rt_store = _make_bundle_env(ws_ok)
    secrets = _LocalSecretStore({"PDF_KEY": "secret"})
    rep = import_project_bundle(
        svc, rt_store, ok_zip, secret_store=secrets, projects_root=ws_ok / "projects"
    )
    assert rep.missing_secret_refs == []
    imported_src = next(s for s in svc.get_project_view("am-ibor-2026").sources if s.source_id == "src_doc")
    assert imported_src.approved_scan_pages == [1, 2]

    # Malformed sources.json cases -> 422 ARCHIVE_SECURITY_VIOLATION
    for bad_name, bad_payload in (
        ("not_list", b'{"bad": 1}\n'),
        (
            "duplicate_id",
            dumps_jcs_bytes(
                [src_summary.model_dump(mode="json"), src_summary.model_dump(mode="json")]
            )
            + b"\n",
        ),
        ("mismatch_vs_snapshot", b"[]\n"),
    ):
        bad_entries = {**entries, "sources.json": bad_payload}
        bad_zip = _signed_bundle(tmp_path / f"bad_src_{bad_name}.opendv.zip", entries=bad_entries)
        bad_ws = tmp_path / f"ws_bad_{bad_name}"
        bad_svc, _, bad_rt = _make_bundle_env(bad_ws)
        with pytest.raises(OpenDVError) as exc_bad:
            import_project_bundle(
                bad_svc,
                bad_rt,
                bad_zip,
                secret_store=secrets,
                projects_root=bad_ws / "projects",
            )
        assert exc_bad.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_waves_and_wave_pins_invariants_valid_and_invalid(tmp_path: Path) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    now = datetime.now(tz=UTC).isoformat()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="asset_management")
    ont_payload = ont.model_dump(mode="json")
    ont_env = ArtifactEnvelope(
        revision_id="rev-ont-1",
        kind=ArtifactKind.ONTOLOGY,
        key="v1.0.0",
        wave_id="wave-1",
        parent_rev_id=None,
        content_sha256=sha256_jcs(ont_payload),
        payload=ont_payload,
        metadata=RevisionMetadata(actor="human", reason="init"),
        created_at=now,
        is_active=True,
    ).model_dump(mode="json")
    src_summary = SourceSummary(
        source_id="src1",
        kind="domain_note",
        uri_or_filename="note.md",
        status="READY_OFFLINE",
        table_count=0,
        attached_at=now,
    )
    waves_ok = [
        WaveRecord(
            wave_id="wave-1",
            wave_number=1,
            status="SEALED",
            certification_status="CERTIFIED",
            ontology_rev_id="rev-ont-1",
            sealed_at=now,
            created_at=now,
            updated_at=now,
        ).model_dump(mode="json"),
        WaveRecord(
            wave_id="wave-2",
            wave_number=2,
            status="OPEN",
            created_at=now,
            updated_at=now,
        ).model_dump(mode="json"),
    ]
    pins_ok = [
        WavePinOp(
            wave_id="wave-1",
            revision_id="rev-ont-1",
            role="ontology",
            source_id="src1",
        ).model_dump(mode="json")
    ]

    valid_entries = builder._base_core_entries(
        sources=[src_summary],
        extra_entries={
            "sources.json": dumps_jcs_bytes([src_summary.model_dump(mode="json")]) + b"\n",
            "artifacts/ontology.json": dumps_jcs_bytes([ont_env]) + b"\n",
            "waves.json": dumps_jcs_bytes(waves_ok) + b"\n",
            "wave_pinned_revisions.json": dumps_jcs_bytes(pins_ok) + b"\n",
        },
    )
    ok_zip = _signed_bundle(tmp_path / "waves_ok.opendv.zip", entries=valid_entries)
    ws_ok = tmp_path / "ws_waves_ok"
    svc_ok, _, rt_ok = _make_bundle_env(ws_ok)
    rep = import_project_bundle(
        svc_ok,
        rt_ok,
        ok_zip,
        secret_store=_LocalSecretStore(),
        projects_root=ws_ok / "projects",
    )
    assert rep.project_id == "am-ibor-2026"
    assert svc_ok.verify_project("am-ibor-2026").ok is True

    # Invalid wave & pin invariants
    bad_cases: list[tuple[str, dict[str, bytes]]] = [
        (
            "two_open_waves",
            {
                **valid_entries,
                "waves.json": dumps_jcs_bytes(
                    [
                        {**waves_ok[1], "wave_id": "wave-1", "wave_number": 1},
                        waves_ok[1],
                    ]
                )
                + b"\n",
            },
        ),
        (
            "sealed_without_certified",
            {
                **valid_entries,
                "waves.json": dumps_jcs_bytes(
                    [{**waves_ok[0], "certification_status": "CERTIFIED_FAST"}]
                )
                + b"\n",
            },
        ),
        (
            "duplicate_wave_number",
            {
                **valid_entries,
                "waves.json": dumps_jcs_bytes(
                    [waves_ok[0], {**waves_ok[1], "wave_number": 1}]
                )
                + b"\n",
            },
        ),
        (
            "pins_without_waves",
            {k: v for k, v in valid_entries.items() if k != "waves.json"},
        ),
        (
            "pin_unknown_wave",
            {
                **valid_entries,
                "wave_pinned_revisions.json": dumps_jcs_bytes(
                    [{**pins_ok[0], "wave_id": "wave-missing"}]
                )
                + b"\n",
            },
        ),
        (
            "pin_unknown_revision",
            {
                **valid_entries,
                "wave_pinned_revisions.json": dumps_jcs_bytes(
                    [{**pins_ok[0], "revision_id": "rev-missing"}]
                )
                + b"\n",
            },
        ),
        (
            "pin_unknown_source",
            {
                **valid_entries,
                "wave_pinned_revisions.json": dumps_jcs_bytes(
                    [{**pins_ok[0], "source_id": "src-missing"}]
                )
                + b"\n",
            },
        ),
    ]
    for tag, bad_entries in bad_cases:
        bad_zip = _signed_bundle(tmp_path / f"waves_{tag}.opendv.zip", entries=bad_entries)
        bad_ws = tmp_path / f"ws_{tag}"
        bad_svc, _, bad_rt = _make_bundle_env(bad_ws)
        with pytest.raises(OpenDVError) as exc_bad:
            import_project_bundle(
                bad_svc,
                bad_rt,
                bad_zip,
                secret_store=_LocalSecretStore(),
                projects_root=bad_ws / "projects",
            )
        assert exc_bad.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION, tag


def test_inner_jcs_content_sha256_verification_and_artifacts_envelopes(tmp_path: Path) -> None:
    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    now = datetime.now(tz=UTC).isoformat()
    ont = GraphAOntology(ontology_version="1.0.0", domain_namespace="asset_management")
    ont_payload = ont.model_dump(mode="json")

    art_env = ArtifactEnvelope(
        revision_id="art-1",
        kind=ArtifactKind.AUDIT_LOG,
        key="default",
        content_sha256=sha256_jcs({"event_type": "INIT", "summary": "ok"}),
        payload={"event_type": "INIT", "summary": "ok"},
        metadata=RevisionMetadata(actor="human", reason="init"),
        created_at=now,
        is_active=False,
    ).model_dump(mode="json")

    ont_env = ArtifactEnvelope(
        revision_id="rev-1",
        kind=ArtifactKind.ONTOLOGY,
        key="v1.0.0",
        parent_rev_id=None,
        content_sha256=sha256_jcs(ont_payload),
        payload=ont_payload,
        metadata=RevisionMetadata(actor="human", reason="init"),
        created_at=now,
        is_active=True,
    ).model_dump(mode="json")
    ok_entries = builder._base_core_entries(
        extra_entries={
            "artifacts/ontology.json": dumps_jcs_bytes([ont_env]) + b"\n",
            "artifacts/audit.jsonl": dumps_jcs_bytes(art_env) + b"\n",
        }
    )
    ok_zip = _signed_bundle(tmp_path / "jcs_ok.opendv.zip", entries=ok_entries)
    ws_ok = tmp_path / "ws_jcs_ok"
    svc_ok, _, rt_ok = _make_bundle_env(ws_ok)
    rep = import_project_bundle(
        svc_ok,
        rt_ok,
        ok_zip,
        secret_store=_LocalSecretStore(),
        projects_root=ws_ok / "projects",
    )
    assert rep.project_id == "am-ibor-2026"

    # Tamper inner content_sha256 on ontology ArtifactEnvelope (outer manifest re-signed!) -> 422 BUNDLE_HASH_MISMATCH
    tampered_rev_entries = {
        **ok_entries,
        "artifacts/ontology.json": dumps_jcs_bytes([{**ont_env, "content_sha256": "0" * 64}])
        + b"\n",
    }
    bad_rev_zip = _signed_bundle(tmp_path / "jcs_bad_rev.opendv.zip", entries=tampered_rev_entries)
    ws_bad_rev = tmp_path / "ws_bad_rev"
    svc_br, _, rt_br = _make_bundle_env(ws_bad_rev)
    with pytest.raises(OpenDVError) as exc_rev:
        import_project_bundle(
            svc_br,
            rt_br,
            bad_rev_zip,
            secret_store=_LocalSecretStore(),
            projects_root=ws_bad_rev / "projects",
        )
    assert exc_rev.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH

    # Tamper inner content_sha256 on ArtifactEnvelope -> 422 BUNDLE_HASH_MISMATCH
    tampered_art_entries = {
        **ok_entries,
        "artifacts/audit.jsonl": dumps_jcs_bytes({**art_env, "content_sha256": "f" * 64}) + b"\n",
    }
    bad_art_zip = _signed_bundle(tmp_path / "jcs_bad_art.opendv.zip", entries=tampered_art_entries)
    ws_bad_art = tmp_path / "ws_bad_art"
    svc_ba, _, rt_ba = _make_bundle_env(ws_bad_art)
    with pytest.raises(OpenDVError) as exc_art:
        import_project_bundle(
            svc_ba,
            rt_ba,
            bad_art_zip,
            secret_store=_LocalSecretStore(),
            projects_root=ws_bad_art / "projects",
        )
    assert exc_art.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH


def test_golden_v2_am_core_bundle_backward_compatible_import(tmp_path: Path) -> None:
    golden_zip = Path(__file__).resolve().parents[1] / "golden_v2" / "am_core_bundle.core.opendv.zip"
    assert golden_zip.is_file()

    verified = inspect_and_verify_archive(golden_zip)
    assert verified.manifest.bundle_version == "2.0"

    ws_home = tmp_path / "golden_ws"
    svc, _, rt_store = _make_bundle_env(ws_home)
    rep = import_project_bundle(
        svc, rt_store, golden_zip, secret_store=_LocalSecretStore(), projects_root=ws_home / "projects"
    )
    assert rep.project_id == verified.manifest.project_id
    assert svc.list_artifacts(rep.project_id).total_count >= 1
    assert svc.verify_project(rep.project_id).ok is True


def test_sequential_conflict_rename_and_jcs_rehash(tmp_path: Path) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    wave_ir = CertifiedVaultIR.model_validate(
        src_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.VAULT_IR, key="W001").payload
    )
    duck_dir = src_rt.runtime_project_dir("am-ibor-2026") / "targets" / "duckdb_local"
    materialize_duckdb_local(wave_ir, duck_dir, metadata_only=True)

    full_zip = tmp_path / "rename_seq.full_demo.opendv.zip"
    export_project_bundle(
        src_svc, src_rt, "am-ibor-2026", full_zip, mode="full_demo"
    )

    from opendv.service.bundles._streaming_jsonl import (
        LOGICAL_SHA_KEY,
        MANIFEST_SHA_KEY,
        compute_manifest_self_sha256,
        read_non_blob_json_entries,
    )
    from opendv.service.bundles.zip_guard import (
        MAX_JSON_OBJECT_BYTES,
        MAX_TOTAL_JSON_BYTES,
        open_verified_archive,
    )

    with open_verified_archive(full_zip) as (verified, zf):
        non_blob = read_non_blob_json_entries(
            zf,
            verified.json_entry_names,
            max_entry_bytes=MAX_JSON_OBJECT_BYTES,
            max_total_bytes=MAX_TOTAL_JSON_BYTES,
        )
    pre = prevalidate_bundle_entries(
        non_blob,
        "am-ibor-2026",
        "am-ibor-2026-copy",
        verified_blob_kinds=verified.verified_blob_kinds,
    )
    vault_envs = [e for e in pre.artifact_envelopes if e.kind == ArtifactKind.VAULT_IR]
    manifest_payload = vault_envs[0].payload or {}
    assert manifest_payload["envelope_version"] == "merkle_v1"
    assert manifest_payload["header"]["project_id"] == "am-ibor-2026-copy"
    assert manifest_payload["header"][LOGICAL_SHA_KEY] == vault_envs[0].content_sha256
    assert manifest_payload["header"][MANIFEST_SHA_KEY] == compute_manifest_self_sha256(
        ArtifactKind.VAULT_IR, manifest_payload["header"], manifest_payload["sorted_leaves"]
    )
    assert pre.merkle_rev_remap

    dst_home = tmp_path / "dst_ws"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    dst_root = dst_home / "projects"

    rep0 = import_project_bundle(
        dst_svc, dst_rt, full_zip, secret_store=dst_secrets, projects_root=dst_root
    )
    rep1 = import_project_bundle(
        dst_svc, dst_rt, full_zip, secret_store=dst_secrets, projects_root=dst_root, conflict="rename"
    )
    rep2 = import_project_bundle(
        dst_svc, dst_rt, full_zip, secret_store=dst_secrets, projects_root=dst_root, conflict="rename"
    )
    assert [rep0.project_id, rep1.project_id, rep2.project_id] == [
        "am-ibor-2026",
        "am-ibor-2026-copy",
        "am-ibor-2026-copy-1",
    ]
    for pid in ("am-ibor-2026-copy", "am-ibor-2026-copy-1"):
        duck = dst_rt.runtime_project_dir(pid) / "targets" / "duckdb_local"
        assert (duck / f"{pid}.duckdb").is_file()
        tm = TargetManifest.model_validate_json(
            (duck / "target_manifest.json").read_text(encoding="utf-8")
        )
        assert f"{pid}.duckdb" in tm.generated_files
        ir_saved = CertifiedVaultIR.model_validate(
            dst_svc.get_artifact(pid, kind=ArtifactKind.VAULT_IR, key="W001").payload
        )
        assert ir_saved.project_id == pid
        assert dst_svc.verify_project(pid).ok is True


def test_json_depth_and_size_bounds_in_v2(tmp_path: Path) -> None:
    from opendv.service.bundles._bundle_validate import parse_json, parse_jsonl
    from opendv.service.bundles.zip_guard import check_json_nesting_depth

    # String-aware lexer allows OCR/Jinja templates with > 64 braces + escapes
    jinja_doc = json.dumps({"template": ("{{" * 40) + ' "q" \\ ' + ("}}" * 40)}).encode("utf-8")
    assert "template" in parse_json(jinja_doc, None, "jinja.json")

    # Depth 64 passes; 65 raises ARCHIVE_SECURITY_VIOLATION
    check_json_nesting_depth(("[" * 64) + "1" + ("]" * 64), label="d64")
    with pytest.raises(OpenDVError) as exc_d65:
        parse_json((("[" * 65) + "1" + ("]" * 65)).encode("utf-8"), None, "d65.json")
    assert exc_d65.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # > 16 MB JSONL line raises ARCHIVE_SIZE_LIMIT_EXCEEDED
    huge_line = b'{"x":"' + (b"a" * MAX_JSON_OBJECT_BYTES) + b'"}\n'
    with pytest.raises(OpenDVError) as exc_16:
        parse_jsonl(huge_line, "huge.jsonl")
    assert exc_16.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED


def test_layer4_receipt_verification_fibo_ocr_and_mcp(tmp_path: Path) -> None:
    from decimal import Decimal

    builder = ArchiveFixtureBuilder(tmp_path / "fixtures")
    bundled_fibo_sha = get_bundled_fibo_pack_sha256()
    quote_sha = hashlib.sha256(b"approved page text").hexdigest()
    now = datetime.now(tz=UTC).isoformat()

    src_summary = SourceSummary(
        source_id="src_doc",
        kind="domain_note",
        uri_or_filename="doc.md",
        status="READY_OFFLINE",
        table_count=1,
        attached_at=now,
    )
    prof = SourceProfile(
        source_id="src_doc",
        schema_fingerprint="fp-ok",
        table_count=1,
        tables=[TableProfile(table_id="src_doc:t1", table_name="t1", row_count_est=1, columns=[])],
    )
    doc_map = DocumentMap(
        doc_id="src_doc",
        filename="doc.md",
        format="markdown",
        page_count=1,
        approved_scan_pages=[1],
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=18,
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=quote_sha,
            )
        ],
    )

    std_uri = "https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/AccountingEquity/Equity"
    g_ok = GroundingReceipt(
        receipt_id="g-ok",
        target_kind="table_anchor",
        table_id="src_doc:t1",
        schema_fingerprint="fp-ok",
        standard_uri=std_uri,
        reference_pack_id="fibo_v2",
        reference_pack_sha256=bundled_fibo_sha,
        confidence=Decimal("0.95"),
        mapping_type="skos:exactMatch",
        provenance="server_verified",
    )
    g_bad_fibo = GroundingReceipt(
        receipt_id="g-bad-fibo",
        target_kind="table_anchor",
        table_id="src_doc:t1",
        schema_fingerprint="fp-ok",
        standard_uri=std_uri,
        reference_pack_id="fibo_v2",
        reference_pack_sha256="0" * 64,
        confidence=Decimal("0.95"),
        mapping_type="skos:exactMatch",
        provenance="server_verified",
    )
    g_bad_fp = GroundingReceipt(
        receipt_id="g-bad-fp",
        target_kind="table_anchor",
        table_id="src_doc:t1",
        schema_fingerprint="fp-drifted",
        standard_uri=std_uri,
        reference_pack_id="fibo_v2",
        reference_pack_sha256=bundled_fibo_sha,
        confidence=Decimal("0.95"),
        mapping_type="skos:exactMatch",
        provenance="server_verified",
    )
    doc_bytes = b"doc"
    doc_bin_sha = hashlib.sha256(doc_bytes).hexdigest()
    ocr_ok = OcrPageReceipt(
        receipt_id="ocr-ok",
        doc_id="src_doc",
        page_number=1,
        ocr_text_masked="approved page text",
        content_sha256=quote_sha,
        ocr_box_count=1,
        source_binary_sha256=doc_bin_sha,
        document_map_rev_id="dm-1",
    )
    ocr_bad_bin = OcrPageReceipt(
        receipt_id="ocr-bad-bin",
        doc_id="src_doc",
        page_number=1,
        ocr_text_masked="approved page text",
        content_sha256=quote_sha,
        ocr_box_count=1,
        source_binary_sha256="b" * 64,
    )
    mcp_rec = ExternalMcpReceipt(
        receipt_id="mcp-1",
        server_id="srv",
        tool_name="tool",
        doc_id="src_doc",
        page_number=1,
        args_sha256="1" * 64,
        content_sha256="2" * 64,
        masked_excerpt="x",
    )

    def _env(kind: ArtifactKind, key: str, model_obj: Any, *, rev_id: str | None = None, is_active: bool = False) -> dict[str, Any]:
        payload = model_obj.model_dump(mode="json")
        return ArtifactEnvelope(
            revision_id=rev_id or f"{kind}:{key}:{sha256_jcs(payload)[:12]}",
            kind=kind,
            key=key,
            wave_id="wave-1",
            content_sha256=sha256_jcs(payload),
            payload=payload,
            metadata=RevisionMetadata(actor="system", reason="fixture"),
            created_at=now,
            is_active=is_active,
        ).model_dump(mode="json")

    entries = builder._base_core_entries(
        sources=[src_summary],
        extra_entries={
            "artifacts/source_profiles.json": dumps_jcs_bytes(
                [_env(ArtifactKind.SOURCE_PROFILE, "src_doc", prof, is_active=True)]
            )
            + b"\n",
            "artifacts/document_maps.json": dumps_jcs_bytes(
                [_env(ArtifactKind.DOCUMENT_MAP, "src_doc", doc_map, rev_id="dm-1", is_active=True)]
            )
            + b"\n",
            "source_digests.json": dumps_jcs_bytes(
                {"src_doc": {"binary_sha256": doc_bin_sha, "approved_scan_pages": [1]}}
            )
            + b"\n",
            "sources/src_doc/doc.md": doc_bytes,
            "artifacts/grounding_receipts.jsonl": b"".join(
                dumps_jcs_bytes(_env(ArtifactKind.GROUNDING_RECEIPT, r.receipt_id, r)) + b"\n"
                for r in (g_ok, g_bad_fibo, g_bad_fp)
            ),
            "artifacts/ocr_receipts.jsonl": b"".join(
                dumps_jcs_bytes(_env(ArtifactKind.OCR_RECEIPT, r.receipt_id, r)) + b"\n"
                for r in (ocr_ok, ocr_bad_bin)
            ),
            "artifacts/external_mcp_receipts.jsonl": dumps_jcs_bytes(
                _env(ArtifactKind.MCP_RECEIPT, mcp_rec.receipt_id, mcp_rec)
            )
            + b"\n",
        },
    )
    zpath = _signed_bundle(tmp_path / "receipts.opendv.zip", entries=entries)
    ws_rec = tmp_path / "ws_receipts"
    svc, _, rt_store = _make_bundle_env(ws_rec)
    rep = import_project_bundle(
        svc,
        rt_store,
        zpath,
        secret_store=_LocalSecretStore(),
        projects_root=ws_rec / "projects",
    )
    assert "g-ok" not in rep.unverified_receipt_ids
    assert "g-bad-fibo" in rep.unverified_receipt_ids
    assert "g-bad-fp" in rep.unverified_receipt_ids
    assert "ocr-ok" not in rep.unverified_receipt_ids
    assert "ocr-bad-bin" in rep.unverified_receipt_ids
    assert "mcp-1" in rep.unverified_receipt_ids

    stored_grounding = svc.list_artifacts(
        "am-ibor-2026", kind=ArtifactKind.GROUNDING_RECEIPT, include_payload=True
    ).items
    assert len(stored_grounding) == 3
    assert all(
        (env.payload or {}).get("provenance") == "imported_unverified"
        for env in stored_grounding
    )


def test_step15_full_demo_export_claims_duckdb_export_read_lease_and_blocks_duckdb_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    ir_env = src_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.VAULT_IR, key="W001")
    wave_ir = CertifiedVaultIR.model_validate(ir_env.payload)
    duck_dir = src_rt.runtime_project_dir("am-ibor-2026") / "targets" / "duckdb_local"
    materialize_duckdb_local(wave_ir, duck_dir, metadata_only=True)
    epoch_before = src_svc.get_project_view("am-ibor-2026").lease_fence_epoch

    observed_during_stream: dict[str, Any] = {}
    orig_zip_open = zipfile.ZipFile.open

    def _spy_zip_open(
        self: zipfile.ZipFile,
        name: str | zipfile.ZipInfo,
        mode: str = "r",
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if (
            isinstance(name, zipfile.ZipInfo)
            and name.filename.startswith("targets/duckdb_local/")
            and not observed_during_stream
        ):
            leases = src_svc.list_leases("am-ibor-2026")
            observed_during_stream["leases"] = leases
            # Concurrent duckdb_write must conflict while duckdb_export_read is held
            with pytest.raises(OpenDVError) as exc_write:
                src_svc.claim_job_lease(
                    "am-ibor-2026",
                    lease_kind="duckdb_write",
                    target_id="duckdb_local",
                    holder_run_id="writer-1",
                    ttl_seconds=60,
                )
            observed_during_stream["write_conflict_code"] = exc_write.value.error_code
            # Concurrent second duckdb_export_read reader must co-exist
            second_reader = src_svc.claim_job_lease(
                "am-ibor-2026",
                lease_kind="duckdb_export_read",
                target_id="duckdb_local",
                holder_run_id="reader-2",
                ttl_seconds=60,
            )
            observed_during_stream["second_reader_key"] = second_reader.lease_key
            src_svc.release_job_lease(
                "am-ibor-2026",
                lease_key=second_reader.lease_key,
                holder_run_id="reader-2",
            )
        return orig_zip_open(self, name, mode, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("zipfile.ZipFile.open", _spy_zip_open)

    out_zip = tmp_path / "lease_handoff.full_demo.opendv.zip"
    export_project_bundle(src_svc, src_rt, "am-ibor-2026", out_zip, mode="full_demo")

    assert len(observed_during_stream["leases"]) == 1
    assert observed_during_stream["leases"][0].lease_kind == "duckdb_export_read"
    assert observed_during_stream["write_conflict_code"] == ErrorCode.PROJECT_JOB_ACTIVE
    assert observed_during_stream["second_reader_key"].startswith("duckdb_export_read:am-ibor-2026:")
    # Lease released in finally and duckdb_export_read never bumps lease_fence_epoch
    assert src_svc.list_leases("am-ibor-2026") == []
    assert src_svc.get_project_view("am-ibor-2026").lease_fence_epoch == epoch_before


def test_step15_prelock_staging_purge_runtime_on_replace_and_post_commit_routing(
    tmp_path: Path,
) -> None:
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    ir_env = src_svc.get_artifact("am-ibor-2026", kind=ArtifactKind.VAULT_IR, key="W001")
    wave_ir = CertifiedVaultIR.model_validate(ir_env.payload)
    duck_dir = src_rt.runtime_project_dir("am-ibor-2026") / "targets" / "duckdb_local"
    materialize_duckdb_local(wave_ir, duck_dir, metadata_only=True)
    tm = TargetManifest.model_validate_json(
        (duck_dir / "target_manifest.json").read_text(encoding="utf-8")
    )
    view = src_svc.get_project_view("am-ibor-2026")
    tm_payload = tm.model_dump(mode="json")
    src_svc.commit_changeset(
        ProjectChangeSet(
            project_id="am-ibor-2026",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="tm-w1",
                    kind=ArtifactKind.TARGET_MANIFEST,
                    key="duckdb_local",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(tm_payload),
                    payload=tm_payload,
                    metadata=RevisionMetadata(actor="system", reason="compiled"),
                    deactivate_prior_active=False,
                )
            ],
        )
    )

    full_zip = tmp_path / "routing.full_demo.opendv.zip"
    export_project_bundle(src_svc, src_rt, "am-ibor-2026", full_zip, mode="full_demo")

    dst_home = tmp_path / "dst_ws"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    dst_secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    import_project_bundle(dst_svc, dst_rt, full_zip, secret_store=dst_secrets)

    # Plant stale runtime files & run_state_records on existing project
    rt_proj_dir = dst_rt.runtime_project_dir("am-ibor-2026")
    stale_marker = rt_proj_dir / "stale_runtime.txt"
    stale_marker.write_text("stale", encoding="utf-8")
    dst_rt.upsert_run_state(
        RunStateRecord(
            project_id="am-ibor-2026",
            run_id="old-run",
            record_kind="cegar_result",
            seq=1,
            payload_json="{}",
            updated_at=datetime.now(tz=UTC).isoformat(),
        )
    )

    # 1. conflict="fail" leaves runtime state untouched
    with pytest.raises(OpenDVError) as exc_fail:
        import_project_bundle(dst_svc, dst_rt, full_zip, secret_store=dst_secrets, conflict="fail")
    assert exc_fail.value.error_code == ErrorCode.PROJECT_ID_CONFLICT
    assert stale_marker.read_text(encoding="utf-8") == "stale"

    # 2. conflict="rename" preserves original .runtime and routes copy to -copy/.runtime + rewrites core.target_manifest
    rep_ren = import_project_bundle(
        dst_svc, dst_rt, full_zip, secret_store=dst_secrets, conflict="rename"
    )
    assert rep_ren.project_id == "am-ibor-2026-copy"
    assert stale_marker.read_text(encoding="utf-8") == "stale"
    copy_duck = dst_rt.runtime_project_dir("am-ibor-2026-copy") / "targets" / "duckdb_local"
    assert (copy_duck / "am-ibor-2026-copy.duckdb").is_file()
    copy_tm_art = dst_svc.get_artifact("am-ibor-2026-copy", revision_id="tm-w1")
    assert "am-ibor-2026-copy.duckdb" in (copy_tm_art.payload or {}).get("generated_files", [])
    assert dst_svc.verify_project("am-ibor-2026-copy").ok is True

    # 3. conflict="replace" purges stale runtime state & records, then places DuckDB post-commit
    rep_rep = import_project_bundle(
        dst_svc, dst_rt, full_zip, secret_store=dst_secrets, conflict="replace"
    )
    assert rep_rep.resolved_conflict == "replaced"
    assert not stale_marker.exists()
    assert dst_rt.list_run_states("am-ibor-2026", "cegar_result") == []
    assert (rt_proj_dir / "targets" / "duckdb_local" / "am-ibor-2026.duckdb").is_file()
    assert dst_svc.verify_project("am-ibor-2026").ok is True


def test_step15_multi_wave_sealed_and_open_roundtrip_verify_ok(tmp_path: Path) -> None:
    now = datetime.now(tz=UTC).isoformat()
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    quote = "Custody account voting policy"
    doc_sha = hashlib.sha256(quote.encode("utf-8")).hexdigest()
    db_bytes_w1 = b"SQLite format 3\x00w1"
    db_sha_w1 = hashlib.sha256(db_bytes_w1).hexdigest()
    db_bytes_w2 = b"SQLite format 3\x00w2"
    db_sha_w2 = hashlib.sha256(db_bytes_w2).hexdigest()

    ont1 = GraphAOntology(ontology_version="1.0.0", domain_namespace="asset_management")
    ont2 = GraphAOntology(ontology_version="2.0.0", domain_namespace="asset_management")
    prof1 = SourceProfile(source_id="src_db", schema_fingerprint="fp-w1", table_count=0, tables=[])
    prof2 = SourceProfile(source_id="src_db", schema_fingerprint="fp-w2", table_count=0, tables=[])
    ir1 = _make_sample_ir("multi-wave-proj", doc_sha, quote)
    meta = RevisionMetadata(actor="human", reason="multi-wave")

    src_svc.replace_project(
        "multi-wave-proj",
        "asset_management",
        ProjectSettingsSnapshot(),
        waves=[
            WaveRecord(
                wave_id="wave-1",
                wave_number=1,
                status="SEALED",
                certification_status="CERTIFIED",
                ontology_rev_id="ont-1",
                active_vault_ir_rev_id="ir-1",
                frozen_source_consent={"src_db": [1]},
                sealed_at=now,
                created_at=now,
                updated_at=now,
            ),
            WaveRecord(
                wave_id="wave-2",
                wave_number=2,
                status="OPEN",
                ontology_rev_id="ont-2",
                created_at=now,
                updated_at=now,
            ),
        ],
        pins=[
            WavePinOp(wave_id="wave-1", revision_id="ont-1", role="ontology"),
            WavePinOp(wave_id="wave-1", revision_id="ir-1", role="vault_ir"),
            WavePinOp(wave_id="wave-1", revision_id="prof-1", role="source_profile", source_id="src_db"),
            WavePinOp(wave_id="wave-1", revision_id="att-1", role="source_attachment", source_id="src_db"),
        ],
        sources=[
            SourceMutation(
                action="upsert",
                source_id="src_db",
                kind="sqlite",
                uri_or_filename="ibor.sqlite",
                binary_sha256=db_sha_w2,
                connector_config=ConnectorConfigPayload(
                    adapter_id="sqlite", display_name="SQLite", uri_or_path="ibor.sqlite"
                ).model_dump(mode="json"),
                status="READY_OFFLINE",
                table_count=0,
                page_count=0,
                tables_index=[],
                approved_scan_pages=[1],
                attached_at=now,
            )
        ],
        artifacts=[
            ArtifactWriteOp(
                revision_id="ont-1",
                kind=ArtifactKind.ONTOLOGY,
                key="default",
                wave_id="wave-1",
                content_sha256=sha256_jcs(ont1),
                payload=ont1.model_dump(mode="json"),
                metadata=meta,
            ),
            ArtifactWriteOp(
                revision_id="ont-2",
                kind=ArtifactKind.ONTOLOGY,
                key="default",
                wave_id="wave-2",
                parent_rev_id="ont-1",
                content_sha256=sha256_jcs(ont2),
                payload=ont2.model_dump(mode="json"),
                metadata=meta,
            ),
            ArtifactWriteOp(
                revision_id="prof-1",
                kind=ArtifactKind.SOURCE_PROFILE,
                key="src_db",
                wave_id="wave-1",
                content_sha256=sha256_jcs(prof1),
                payload=prof1.model_dump(mode="json"),
                metadata=meta,
            ),
            ArtifactWriteOp(
                revision_id="prof-2",
                kind=ArtifactKind.SOURCE_PROFILE,
                key="src_db",
                wave_id="wave-2",
                parent_rev_id="prof-1",
                content_sha256=sha256_jcs(prof2),
                payload=prof2.model_dump(mode="json"),
                metadata=meta,
            ),
            ArtifactWriteOp(
                revision_id="att-1",
                kind=ArtifactKind.SOURCE_ATTACHMENT,
                key="src_db",
                wave_id="wave-1",
                content_sha256=db_sha_w1,
                attachment_bytes=db_bytes_w1,
                attachment_filename="ibor.sqlite",
                metadata=meta,
            ),
            ArtifactWriteOp(
                revision_id="att-2",
                kind=ArtifactKind.SOURCE_ATTACHMENT,
                key="src_db",
                wave_id="wave-2",
                parent_rev_id="att-1",
                content_sha256=db_sha_w2,
                attachment_bytes=db_bytes_w2,
                attachment_filename="ibor.sqlite",
                metadata=meta,
            ),
            ArtifactWriteOp(
                revision_id="ir-1",
                kind=ArtifactKind.VAULT_IR,
                key="default",
                wave_id="wave-1",
                content_sha256=sha256_jcs(ir1),
                payload=ir1.model_dump(mode="json"),
                metadata=meta,
            ),
        ],
        allow_new=True,
    )

    core_zip = tmp_path / "multi_wave.core.opendv.zip"
    _, core_manifest = export_project_bundle(
        src_svc, src_rt, "multi-wave-proj", core_zip, mode="core_project_state"
    )
    assert "waves.json" in core_manifest.entries
    assert "wave_pinned_revisions.json" in core_manifest.entries

    core_dst_svc, _, core_dst_rt = _make_bundle_env(tmp_path / "core_dst")
    import_project_bundle(core_dst_svc, core_dst_rt, core_zip, secret_store=_LocalSecretStore())
    assert core_dst_svc.verify_project("multi-wave-proj").ok is True
    core_view = core_dst_svc.get_project_view("multi-wave-proj")
    assert core_view.open_wave_id == "wave-2"
    assert core_view.latest_sealed_wave_id == "wave-1"
    assert core_view.active_ontology_rev_id == "ont-2"
    assert core_view.active_vault_ir_rev_id == "ir-1"
    assert core_view.sources[0].locked_in_wave == "wave-1"
    assert [p.role for p in core_dst_svc.list_wave_pins("multi-wave-proj", "wave-1")] == [
        "ontology",
        "source_profile",
        "vault_ir",
    ]

    full_zip = tmp_path / "multi_wave.full.opendv.zip"
    export_project_bundle(src_svc, src_rt, "multi-wave-proj", full_zip, mode="full_demo")
    full_dst_svc, _, full_dst_rt = _make_bundle_env(tmp_path / "full_dst")
    import_project_bundle(full_dst_svc, full_dst_rt, full_zip, secret_store=_LocalSecretStore())
    assert full_dst_svc.verify_project("multi-wave-proj").ok is True
    assert {p.role for p in full_dst_svc.list_wave_pins("multi-wave-proj", "wave-1")} == {
        "ontology",
        "source_profile",
        "source_attachment",
        "vault_ir",
    }


def test_import_rejects_poisoned_governance_settings_snapshot(tmp_path: Path) -> None:
    """GAP-R10-2: BundleImporter must enforce _validate_snapshot_governance on settings_snapshot."""
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ws")
    _seed_project(src_svc)
    valid_zip = tmp_path / "valid.opendv.zip"
    export_project_bundle(src_svc, src_rt, "am-ibor-2026", valid_zip, mode="core_project_state")

    with zipfile.ZipFile(valid_zip, "r") as zf:
        base_entries = {name: zf.read(name) for name in zf.namelist() if name != "manifest.json"}

    base_snapshot = json.loads(base_entries["project.json"].decode("utf-8"))

    poisoned_cases: list[tuple[str, dict[str, Any]]] = [
        (
            "strict_with_disabled_v6b",
            {
                **base_snapshot["settings_snapshot"],
                "cegar_policy": "strict",
                "v7_critic_tier": "FRONTIER_CRITIC",
                "modeling_preferences": {
                    **base_snapshot["settings_snapshot"]["modeling_preferences"],
                    "disabled_v6b_blocks": ["DV-AP-001"],
                },
            },
        ),
        (
            "unknown_v6b_rule",
            {
                **base_snapshot["settings_snapshot"],
                "cegar_policy": "balanced",
                "modeling_preferences": {
                    **base_snapshot["settings_snapshot"]["modeling_preferences"],
                    "disabled_v6b_blocks": ["BOGUS_RULE_ID"],
                },
            },
        ),
        (
            "business_context_hints_token_overflow",
            {
                **base_snapshot["settings_snapshot"],
                "business_context_hints": "token " * 1600,
            },
        ),
    ]

    for case_name, bad_snap in poisoned_cases:
        poisoned_project = {**base_snapshot, "settings_snapshot": bad_snap}
        poisoned_entries = {
            **base_entries,
            "project.json": dumps_jcs_bytes(poisoned_project) + b"\n",
        }
        poisoned_zip = _signed_bundle(
            tmp_path / f"poisoned_{case_name}.opendv.zip",
            project_id="am-ibor-2026",
            entries=poisoned_entries,
        )
        dst_home = tmp_path / f"dst_{case_name}"
        dst_svc, _, dst_rt = _make_bundle_env(dst_home)
        dst_root = dst_home / "projects"
        with pytest.raises(OpenDVError) as exc_info:
            import_project_bundle(
                dst_svc,
                dst_rt,
                poisoned_zip,
                secret_store=_LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"}),
                projects_root=dst_root,
                conflict="replace",
            )
        assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert dst_svc.list_projects() == []
        assert not (dst_root / "am-ibor-2026").exists()
        if dst_root.is_dir():
            assert [p for p in dst_root.iterdir() if p.name.startswith(".staging-")] == []


def test_import_rejects_invalid_project_json_and_mismatched_manifest_project_id(
    tmp_path: Path,
) -> None:
    """BundleImporter rejects schema-invalid project.json and manifest/project.json project_id mismatch."""
    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_bad_meta")
    _seed_project(src_svc)
    valid_zip = tmp_path / "valid_meta.opendv.zip"
    export_project_bundle(src_svc, src_rt, "am-ibor-2026", valid_zip, mode="core_project_state")

    with zipfile.ZipFile(valid_zip, "r") as zf:
        base_entries = {name: zf.read(name) for name in zf.namelist() if name != "manifest.json"}

    bad_proj_zip = _signed_bundle(
        tmp_path / "bad_project_schema.opendv.zip",
        project_id="am-ibor-2026",
        entries={**base_entries, "project.json": b'{"project_id": 12345}\n'},
    )
    dst1, _, dst_rt1 = _make_bundle_env(tmp_path / "dst_bad_schema")
    with pytest.raises(OpenDVError) as bad_schema_exc:
        import_project_bundle(
            dst1,
            dst_rt1,
            bad_proj_zip,
            secret_store=_LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"}),
        )
    assert bad_schema_exc.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    mismatch_zip = _signed_bundle(
        tmp_path / "mismatch_pid.opendv.zip",
        project_id="other-project-id",
        entries=base_entries,
    )
    dst2, _, dst_rt2 = _make_bundle_env(tmp_path / "dst_mismatch")
    with pytest.raises(OpenDVError) as mismatch_exc:
        import_project_bundle(
            dst2,
            dst_rt2,
            mismatch_zip,
            secret_store=_LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"}),
        )
    assert mismatch_exc.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH


def test_streaming_merkle_all_kinds_cluster_id_runtime_exclusion_and_conformance(
    tmp_path: Path,
) -> None:
    """Round-trip all 5 decomposable kinds, cluster_id, conformance/mounted artifacts, excluding runtime blobs."""
    import sqlite3

    from opendv.models._security_guards import (
        MAX_ARCHIVE_ENTRIES,
        MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    )
    from opendv.models.conformance import (
        EnterpriseConformancePack,
        MountedEntityContractSpec,
    )
    from opendv.models.evolution_lock import EvolutionLockSpec, LockedSatelliteSpec
    from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
    from opendv.models.modeling_preferences import PkContainmentOverlap
    from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding
    from opendv.models.sources import ColumnProfile

    assert MAX_ARCHIVE_ENTRIES == 500
    assert MAX_ARCHIVE_UNCOMPRESSED_BYTES == 250 * 1024 * 1024

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_merkle")
    _seed_project(src_svc)
    pid = "am-ibor-2026"
    view = src_svc.get_project_view(pid)
    meta = RevisionMetadata(actor="human", reason="wp1a4")

    prof = SourceProfile(
        source_id="src_db",
        schema_fingerprint="fp-clustered",
        table_count=2,
        tables=[
            TableProfile(
                table_id="src_db:acct",
                table_name="acct",
                row_count_est=10,
                cluster_id="cluster_042",
                columns=[
                    ColumnProfile(
                        col_name="acct_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=10,
                    )
                ],
            ),
            TableProfile(
                table_id="src_db:pos",
                table_name="pos",
                row_count_est=20,
                cluster_id="cluster_042",
                columns=[
                    ColumnProfile(
                        col_name="pos_id",
                        sql_type="TEXT",
                        nullable=False,
                        is_pk=True,
                        pk_ord=1,
                        null_ratio=0.0,
                        distinct_count_est=20,
                    )
                ],
            ),
        ],
        pk_containment_overlaps=[
            PkContainmentOverlap(
                left_source_id="src_db",
                left_table_id="src_db:pos",
                left_col="pos_id",
                right_source_id="src_db",
                right_table_id="src_db:acct",
                right_col="acct_id",
                overlap_ratio=0.95,
                compared_hashes=10,
                confidence_tier="HIGH",
            )
        ],
    )
    ont = GraphAOntology(
        ontology_version="2.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Account",
                concept_name="Account",
                description="Investment account",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src_db",
                        table_id="src_db:acct",
                        col_name="acct_id",
                    )
                ],
            )
        ],
    )
    cat = CatalogDescriptionBundle(
        bundle_sha256="a" * 64,
        entries=[
            RawDescriptionEntry(
                source_id="src_db",
                table_id="src_db:acct",
                column_name="acct_id",
                raw_text="Account identifier",
                origin="catalog_comment",
                origin_locator="src_db.acct.acct_id",
            )
        ],
    )
    evo = EvolutionLockSpec(
        wave_number=1,
        locked_source_columns={"src_db:acct": ["acct_id"]},
        locked_source_column_types={"src_db:acct": {"acct_id": "UTF8_STRING"}},
        iceberg_high_water_marks={"src_db:acct": 1},
        physical_aliases={"hub_account": "hub_account"},
        locked_sat_specs={
            "sat_account": LockedSatelliteSpec(
                sat_kind="STANDARD",
                parent_name="hub_account",
                hash_diff_cols=("acct_id",),
            )
        },
    )
    conf_pack = EnterpriseConformancePack(git_commit_sha="deadbeef")
    mounted = MountedEntityContractSpec(
        upstream_project_id="core-ref",
        upstream_wave_number=1,
        entity_name="hub_currency",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="c" * 64,
    )
    writes = [
        ArtifactWriteOp(
            revision_id=f"rev-{tag}",
            kind=kind,
            key=key,
            wave_id="wave-1",
            content_sha256=sha256_jcs(obj.model_dump(mode="json")),
            payload=obj.model_dump(mode="json"),
            metadata=meta,
        )
        for tag, kind, key, obj in (
            ("ont-merkle", ArtifactKind.ONTOLOGY, "default", ont),
            ("prof-cl", ArtifactKind.SOURCE_PROFILE, "src_db", prof),
            ("cat-1", ArtifactKind.CATALOG_DESCRIPTIONS, "src_db", cat),
            ("evo-1", ArtifactKind.EVOLUTION_LOCK, "W001", evo),
            ("conf-1", ArtifactKind.CONFORMANCE_SNAPSHOT, "default", conf_pack),
            ("mnt-1", ArtifactKind.MOUNTED_CONTRACT, "hub_currency", mounted),
        )
    ]
    src_svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=writes,
        )
    )
    # Inject internal runtime blobs that must NEVER leak into exported .opendv.zip shards
    for rkind in ("runtime_draft_ir", "runtime_certified_ir"):
        raw = dumps_jcs_bytes({"internal_kind": rkind})
        src_svc.put_entity_blob(
            pid, hashlib.sha256(raw).hexdigest(), rkind, f"k-{rkind}", raw,
            skip_canonical_reparse=True,
        )

    out_zip = tmp_path / "merkle_all.core.opendv.zip"
    _, manifest = export_project_bundle(src_svc, src_rt, pid, out_zip)
    blob_members = [m for m in manifest.entries if m.startswith("artifacts/blobs/")]
    assert blob_members and len(blob_members) <= 64
    assert "artifacts/conformance_snapshots.json" in manifest.entries
    assert "artifacts/mounted_contracts.json" in manifest.entries
    verified_arc = inspect_and_verify_archive(out_zip)
    assert set(verified_arc.blob_entry_names) == set(blob_members)
    assert not any(n.startswith("artifacts/blobs/") for n in verified_arc.json_entry_names)

    with zipfile.ZipFile(out_zip, "r") as zf:
        for bm in blob_members:
            for line in zf.read(bm).decode("utf-8").splitlines():
                rec = json.loads(line)
                assert rec["entity_kind"] not in ("runtime_draft_ir", "runtime_certified_ir")
                assert set(rec.keys()) == {"entity_sha256", "entity_kind", "entity_key", "jcs_json"}

    dst_home = tmp_path / "dst_merkle"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    import_project_bundle(dst_svc, dst_rt, out_zip, secret_store=secrets)
    assert dst_svc.verify_project(pid).ok is True

    # Verify TableProfile.cluster_id forwarded directly into sources.tables_index_json
    dst_db = dst_home / "projects" / pid / "project.sqlite"
    with sqlite3.connect(dst_db) as conn:
        t_idx_raw = conn.execute(
            "SELECT tables_index_json FROM sources WHERE source_id = 'src_db'"
        ).fetchone()[0]
    t_idx = json.loads(t_idx_raw)
    assert {r["table_id"]: r["cluster_id"] for r in t_idx} == {
        "src_db:acct": "cluster_042",
        "src_db:pos": "cluster_042",
    }

    assert dst_svc.get_artifact(pid, kind=ArtifactKind.ONTOLOGY, key="default").payload == ont.model_dump(mode="json")
    assert dst_svc.get_artifact(pid, kind=ArtifactKind.SOURCE_PROFILE, key="src_db").payload == prof.model_dump(mode="json")
    assert dst_svc.get_artifact(pid, kind=ArtifactKind.CATALOG_DESCRIPTIONS, key="src_db").payload == cat.model_dump(mode="json")
    assert dst_svc.get_artifact(pid, kind=ArtifactKind.EVOLUTION_LOCK, key="W001").payload == evo.model_dump(mode="json")
    assert dst_svc.get_artifact(pid, kind=ArtifactKind.CONFORMANCE_SNAPSHOT, key="default").payload == conf_pack.model_dump(mode="json")
    assert dst_svc.get_artifact(pid, kind=ArtifactKind.MOUNTED_CONTRACT, key="hub_currency").payload == mounted.model_dump(mode="json")

    # Rename conflict keeps entity_blobs immutable and relinks active_vault_ir_rev_id + wave pins
    orig_ir_rev = dst_svc.get_project_view(pid).active_vault_ir_rev_id
    with sqlite3.connect(dst_db) as conn:
        orig_blob_shas = {r[0] for r in conn.execute("SELECT entity_sha256 FROM entity_blobs")}

    rep_ren = import_project_bundle(dst_svc, dst_rt, out_zip, secret_store=secrets, conflict="rename")
    ren_pid = rep_ren.project_id
    assert ren_pid == "am-ibor-2026-copy"
    assert dst_svc.verify_project(ren_pid).ok is True
    assert dst_svc.get_artifact(ren_pid, kind=ArtifactKind.ONTOLOGY, key="default").payload == ont.model_dump(mode="json")
    assert dst_svc.get_artifact(ren_pid, kind=ArtifactKind.SOURCE_PROFILE, key="src_db").payload == prof.model_dump(mode="json")
    assert dst_svc.get_artifact(ren_pid, kind=ArtifactKind.EVOLUTION_LOCK, key="W001").payload == evo.model_dump(mode="json")
    ren_view = dst_svc.get_project_view(ren_pid)
    assert ren_view.active_vault_ir_rev_id is not None
    assert ren_view.active_vault_ir_rev_id != orig_ir_rev
    ren_pins = dst_svc.list_wave_pins(ren_pid, "wave-1")
    assert any(p.role == "vault_ir" and p.revision_id == ren_view.active_vault_ir_rev_id for p in ren_pins)
    ren_db = dst_home / "projects" / ren_pid / "project.sqlite"
    with sqlite3.connect(ren_db) as conn:
        ren_blob_shas = {r[0] for r in conn.execute("SELECT entity_sha256 FROM entity_blobs")}
    assert ren_blob_shas == orig_blob_shas


def test_streaming_blob_tamper_depth_size_and_runtime_kind_rejections(tmp_path: Path) -> None:
    """Reject tampered leaves, tampered manifest headers, depth>64, >4MiB lines, and forbidden blob entries."""
    from opendv.service.bundles._streaming_jsonl import (
        MANIFEST_SHA_KEY,
        MAX_JSONL_LINE_BYTES,
    )

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_tamp")
    _seed_project(src_svc)
    valid_zip = tmp_path / "base.core.opendv.zip"
    export_project_bundle(src_svc, src_rt, "am-ibor-2026", valid_zip)

    with zipfile.ZipFile(valid_zip, "r") as zf:
        base_entries = {n: zf.read(n) for n in zf.namelist() if n != "manifest.json"}
    first_blob = sorted(n for n in base_entries if n.startswith("artifacts/blobs/"))[0]
    first_line = json.loads(base_entries[first_blob].decode("utf-8").splitlines()[0])

    # 1. Tampered leaf jcs_json (outer manifest re-signed) -> BUNDLE_HASH_MISMATCH
    bad_leaf = {**first_line, "jcs_json": {**first_line["jcs_json"], "_tamper": 1}}
    tampered_leaf_zip = _signed_bundle(
        tmp_path / "bad_leaf.opendv.zip",
        entries={**base_entries, first_blob: dumps_jcs_bytes(bad_leaf) + b"\n"},
    )
    with pytest.raises(OpenDVError) as exc_leaf:
        inspect_and_verify_archive(tampered_leaf_zip)
    assert exc_leaf.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH

    # 2. Tampered MerkleArtifactManifest header (self-digest mismatch) -> BUNDLE_HASH_MISMATCH
    v_envs = json.loads(base_entries["artifacts/vault_ir.json"].decode("utf-8"))
    v_envs[0]["payload"]["header"][MANIFEST_SHA_KEY] = "0" * 64
    tampered_hdr_zip = _signed_bundle(
        tmp_path / "bad_hdr.opendv.zip",
        entries={**base_entries, "artifacts/vault_ir.json": dumps_jcs_bytes(v_envs) + b"\n"},
    )
    dst_hdr, _, dst_hdr_rt = _make_bundle_env(tmp_path / "dst_hdr")
    with pytest.raises(OpenDVError) as exc_hdr:
        import_project_bundle(dst_hdr, dst_hdr_rt, tampered_hdr_zip, secret_store=_LocalSecretStore())
    assert exc_hdr.value.error_code == ErrorCode.BUNDLE_HASH_MISMATCH

    # 3. Nesting depth > 64 in blob shard -> ARCHIVE_SECURITY_VIOLATION
    deep_blob = b'{"entity_key":"k","entity_kind":"hub","entity_sha256":"' + (b"0" * 64) + b'","jcs_json":' + (b"{" * 64) + b'"a":1' + (b"}" * 64) + b"}\n"
    deep_zip = _signed_bundle(
        tmp_path / "deep_blob.opendv.zip",
        entries={**base_entries, first_blob: deep_blob},
    )
    with pytest.raises(OpenDVError) as exc_deep:
        inspect_and_verify_archive(deep_zip)
    assert exc_deep.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 4. Line > 4 MiB in blob shard (ZIP_STORED so ratio guard doesn't fire first) -> 413
    oversize_line = (
        b'{"entity_key":"k","entity_kind":"hub","entity_sha256":"'
        + (b"0" * 64)
        + b'","jcs_json":{"p":"'
        + (b"x" * MAX_JSONL_LINE_BYTES)
        + b'"}}\n'
    )
    over_entries = {**base_entries, first_blob: oversize_line}
    over_zip = tmp_path / "over_4mb_blob.opendv.zip"
    over_manifest_entries: dict[str, BundleEntryDigest] = {}
    with zipfile.ZipFile(over_zip, "w") as zf:
        for name, raw in sorted(over_entries.items()):
            zf.writestr(name, raw, compress_type=zipfile.ZIP_STORED)
            over_manifest_entries[name] = BundleEntryDigest(
                sha256=hashlib.sha256(raw).hexdigest(),
                uncompressed_bytes=len(raw),
            )
        over_m = BundleManifest(
            bundle_version="2.0",
            mode="core_project_state",
            project_id="am-ibor-2026",
            created_at=datetime.now(tz=UTC).isoformat(),
            source_os="posix",
            entries=over_manifest_entries,
        )
        zf.writestr(
            "manifest.json",
            dumps_jcs_bytes(over_m.model_dump(mode="json")) + b"\n",
            compress_type=zipfile.ZIP_DEFLATED,
        )
    with pytest.raises(OpenDVError) as exc_over:
        inspect_and_verify_archive(over_zip)
    assert exc_over.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 5. Non-.jsonl entry under artifacts/blobs/ -> ARCHIVE_SECURITY_VIOLATION
    bad_ext_zip = _signed_bundle(
        tmp_path / "bad_ext.opendv.zip",
        entries={**base_entries, "artifacts/blobs/evil.json": b"{}\n"},
    )
    with pytest.raises(OpenDVError) as exc_ext:
        inspect_and_verify_archive(bad_ext_zip)
    assert exc_ext.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 6. Internal runtime_draft_ir inside blob shard -> ARCHIVE_SECURITY_VIOLATION
    rt_bytes = dumps_jcs_bytes({"x": 1})
    rt_line = dumps_jcs_bytes(
        {
            "entity_key": "k",
            "entity_kind": "runtime_draft_ir",
            "entity_sha256": hashlib.sha256(rt_bytes).hexdigest(),
            "jcs_json": {"x": 1},
        }
    ) + b"\n"
    rt_zip = _signed_bundle(
        tmp_path / "rt_kind.opendv.zip",
        entries={**base_entries, first_blob: rt_line},
    )
    with pytest.raises(OpenDVError) as exc_rt:
        inspect_and_verify_archive(rt_zip)
    assert exc_rt.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_streaming_export_verify_import_bounded_heap_tracemalloc(tmp_path: Path) -> None:
    """Multi-thousand-leaf archive streams export -> Pass-1 verify -> Pass-2 import within <= 32 MiB peak heap."""
    import tracemalloc

    from opendv.models.sources import ColumnProfile

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_heap")
    _seed_project(src_svc)
    pid = "am-ibor-2026"
    view = src_svc.get_project_view(pid)
    # 2,500 table_profile leaves (~6 MiB+ decoded JSONL across blob shards)
    tables = [
        TableProfile(
            table_id=f"src_db:t_{i:04d}",
            table_name=f"t_{i:04d}",
            row_count_est=100,
            cluster_id=f"cluster_{i // 25:03d}",
            columns=[
                ColumnProfile(
                    col_name=f"col_{j}",
                    sql_type="VARCHAR",
                    nullable=(j != 0),
                    is_pk=(j == 0),
                    pk_ord=(1 if j == 0 else None),
                    null_ratio=0.0,
                    distinct_count_est=100,
                    sample_values=[f"val_{i}_{j}_{'p' * 24}"],
                )
                for j in range(6)
            ],
        )
        for i in range(2500)
    ]
    prof = SourceProfile(
        source_id="src_db", schema_fingerprint="fp-2500", table_count=len(tables), tables=tables
    )
    prof_payload = prof.model_dump(mode="json")
    src_svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="prof-2500",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src_db",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(prof_payload),
                    payload=prof_payload,
                    metadata=RevisionMetadata(actor="human", reason="2500 tables"),
                )
            ],
        )
    )
    del tables, prof, prof_payload

    out_zip = tmp_path / "heap_2500.core.opendv.zip"
    dst_home = tmp_path / "dst_heap"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    secrets = _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})

    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        export_project_bundle(src_svc, src_rt, pid, out_zip)
        _, exp_peak = tracemalloc.get_traced_memory()

        tracemalloc.reset_peak()
        verified = inspect_and_verify_archive(out_zip)
        _, ver_peak = tracemalloc.get_traced_memory()

        tracemalloc.reset_peak()
        import_project_bundle(dst_svc, dst_rt, out_zip, secret_store=secrets)
        _, imp_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    limit_bytes = 32 * 1024 * 1024
    assert exp_peak <= limit_bytes, f"export peak {exp_peak} > 32 MiB"
    assert ver_peak <= limit_bytes, f"verify peak {ver_peak} > 32 MiB"
    assert imp_peak <= limit_bytes, f"import peak {imp_peak} > 32 MiB"
    assert len(verified.verified_blob_kinds) >= 2500
    assert dst_svc.verify_project(pid).ok is True


def test_streaming_jsonl_dedup_unclustered_overlap_mixed_clusters_and_policy_gates(
    tmp_path: Path,
) -> None:
    """Verify JSONL (sha, ekind) dedup, unclustered overlap forwarding, mixed cluster_id, and _policies gates."""
    import sqlite3

    from opendv.models.merkle import MerkleArtifactManifest
    from opendv.models.modeling_preferences import PkContainmentOverlap
    from opendv.models.sources import ColumnProfile
    from opendv.project.core._policies import validate_and_normalize_artifact_op

    # 1. _policies.py gates: non-decomposable kind and disallowed leaf kind fail closed
    bad_non_decomp = MerkleArtifactManifest(
        envelope_version="merkle_v1",
        artifact_kind=ArtifactKind.MOUNTED_CONTRACT,
        header={"logical_content_sha256": "a" * 64, "manifest_sha256": "b" * 64},
        sorted_leaves={},
    ).model_dump(mode="json")
    with pytest.raises(OpenDVError) as exc_nd:
        validate_and_normalize_artifact_op(
            ArtifactWriteOp(
                revision_id="rev-nd",
                kind=ArtifactKind.MOUNTED_CONTRACT,
                key="k",
                wave_id="wave-1",
                content_sha256="a" * 64,
                payload=bad_non_decomp,
                metadata=RevisionMetadata(actor="human", reason="bad"),
            )
        )
    assert exc_nd.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    bad_leaf_manifest = MerkleArtifactManifest(
        envelope_version="merkle_v1",
        artifact_kind=ArtifactKind.SOURCE_PROFILE,
        header={"logical_content_sha256": "a" * 64, "manifest_sha256": "b" * 64},
        sorted_leaves={"hub": {"hub_evil": "c" * 64}},
    ).model_dump(mode="json")
    with pytest.raises(OpenDVError) as exc_bl:
        validate_and_normalize_artifact_op(
            ArtifactWriteOp(
                revision_id="rev-bl",
                kind=ArtifactKind.SOURCE_PROFILE,
                key="src",
                wave_id="wave-1",
                content_sha256="a" * 64,
                payload=bad_leaf_manifest,
                metadata=RevisionMetadata(actor="human", reason="bad"),
            )
        )
    assert exc_bl.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # 2. Unclustered Merkle SourceProfile with table_overlap_slice merges 2 schema-disjoint 12-table groups
    def _tbl(tid: str, tname: str, prefix: str, cluster_id: str | None = None) -> TableProfile:
        return TableProfile(
            table_id=tid,
            table_name=tname,
            row_count_est=10,
            cluster_id=cluster_id,
            columns=[
                ColumnProfile(
                    col_name=f"{prefix}_{j}",
                    sql_type="TEXT",
                    nullable=(j != 0),
                    is_pk=(j == 0),
                    pk_ord=(1 if j == 0 else None),
                    null_ratio=0.0,
                    distinct_count_est=10,
                )
                for j in range(5)
            ],
        )

    src_svc, _, src_rt = _make_bundle_env(tmp_path / "src_ov")
    _seed_project(src_svc)
    pid = "am-ibor-2026"
    view = src_svc.get_project_view(pid)
    ov_tables = [
        *(_tbl(f"src_db:a_{i:02d}", f"a_{i:02d}", "alpha") for i in range(12)),
        *(_tbl(f"src_db:b_{i:02d}", f"b_{i:02d}", "bravo") for i in range(12)),
    ]
    ov_prof = SourceProfile(
        source_id="src_db",
        schema_fingerprint="fp-ov",
        table_count=len(ov_tables),
        tables=ov_tables,
        pk_containment_overlaps=[
            PkContainmentOverlap(
                left_source_id="src_db",
                left_table_id="src_db:a_00",
                left_col="alpha_0",
                right_source_id="src_db",
                right_table_id="src_db:b_00",
                right_col="bravo_0",
                overlap_ratio=0.95,
                compared_hashes=10,
                confidence_tier="HIGH",
            )
        ],
    )
    ov_payload = ov_prof.model_dump(mode="json")
    src_svc.commit_changeset(
        ProjectChangeSet(
            project_id=pid,
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="prof-ov",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src_db",
                    wave_id="wave-1",
                    content_sha256=sha256_jcs(ov_payload),
                    payload=ov_payload,
                    metadata=RevisionMetadata(actor="human", reason="overlap"),
                )
            ],
        )
    )
    base_zip = tmp_path / "ov_base.opendv.zip"
    export_project_bundle(src_svc, src_rt, pid, base_zip)

    # Duplicate every table_profile line into a second shard and re-sign manifest
    with zipfile.ZipFile(base_zip, "r") as zf:
        raw_entries = {n: zf.read(n) for n in zf.namelist() if n != "manifest.json"}
    tp_shard = next(n for n in sorted(raw_entries) if n.startswith("artifacts/blobs/table_profile_"))
    dup_entries = {**raw_entries, "artifacts/blobs/table_profile_dup_001.jsonl": raw_entries[tp_shard]}
    dup_zip = _signed_bundle(tmp_path / "ov_dup.opendv.zip", entries=dup_entries)

    dst_home = tmp_path / "dst_ov"
    dst_svc, _, dst_rt = _make_bundle_env(dst_home)
    import_project_bundle(
        dst_svc, dst_rt, dup_zip, secret_store=_LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    )
    with sqlite3.connect(dst_home / "projects" / pid / "project.sqlite") as conn:
        idx_rows = json.loads(
            conn.execute(
                "SELECT tables_index_json FROM sources WHERE source_id = 'src_db'"
            ).fetchone()[0]
        )
    assert len(idx_rows) == 24
    assert len({r["table_id"] for r in idx_rows}) == 24
    # Overlap edge merges both 12-table groups into a single 24-table cluster
    assert len({r["cluster_id"] for r in idx_rows}) == 1

    # 3. Non-Merkle mixed clustered + unclustered profile preserves per-table cluster_id
    from opendv.service.bundles._importer_helpers import build_sources_and_readiness

    mixed_prof = SourceProfile(
        source_id="src_db",
        schema_fingerprint="fp-mixed",
        table_count=2,
        tables=[
            _tbl("src_db:m1", "m1", "mx", cluster_id="cluster_custom_7"),
            _tbl("src_db:m2", "m2", "my", cluster_id=None),
        ],
    )
    from opendv.models.project import BundleProjectSnapshot

    snap = BundleProjectSnapshot(
        project_id=pid,
        domain_namespace="asset_management",
        settings_snapshot=ProjectSettingsSnapshot(),
        sources=list(src_svc.get_project_view(pid).sources),
        revision_keys=[],
    )
    pre_mixed = prevalidate_bundle_entries(
        {
            "artifacts/source_profiles.json": dumps_jcs_bytes(
                [
                    ArtifactEnvelope(
                        revision_id="prof-mixed",
                        kind=ArtifactKind.SOURCE_PROFILE,
                        key="src_db",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(mixed_prof.model_dump(mode="json")),
                        payload=mixed_prof.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="human", reason="mixed"),
                        created_at=datetime.now(tz=UTC).isoformat(),
                        is_active=True,
                    ).model_dump(mode="json")
                ]
            )
            + b"\n"
        },
        pid,
        pid,
    )
    s_muts, _, _, _ = build_sources_and_readiness(
        snap, pre_mixed, tmp_path / "empty_staging", _LocalSecretStore({"DATABRICKS_TOKEN": "tok-123"})
    )
    src_db_mut = next(m for m in s_muts if m.source_id == "src_db")
    by_tid = {r["table_id"]: r["cluster_id"] for r in (src_db_mut.tables_index or [])}
    assert by_tid["src_db:m1"] == "cluster_custom_7"
    assert by_tid["src_db:m2"] != ""

