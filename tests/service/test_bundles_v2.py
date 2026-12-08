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

    verified = inspect_and_verify_archive(full_zip)
    pre = prevalidate_bundle_entries(verified.json_entries, "am-ibor-2026", "am-ibor-2026-copy")
    vault_envs = [e for e in pre.artifact_envelopes if e.kind == ArtifactKind.VAULT_IR]
    renamed_ir_pre = CertifiedVaultIR.model_validate(vault_envs[0].payload)
    assert renamed_ir_pre.project_id == "am-ibor-2026-copy"
    assert vault_envs[0].content_sha256 == sha256_jcs(renamed_ir_pre)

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
