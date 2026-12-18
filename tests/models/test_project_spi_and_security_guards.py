"""Tests for Layer-1 `project_spi.py`, `_security_guards.py`, and additive Layer-1 extensions."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import zipfile
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from pydantic import ValidationError

import opendv.models as models_pkg
import opendv.models.project as project_models
from opendv.models._security_guards import (
    WIN_REPARSE_ATTR,
    _is_reparse_or_symlink,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    stream_zip_member_bounded,
    validate_containment,
    validate_zip_member_info,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.project import (
    BundleProjectSnapshot,
    ProjectSettingsSnapshot,
    ProjectState,
    ProjectSummary,
    RevisionMetadata,
    compute_workspace_agents_sha256,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ActorKind,
    ArtifactDeleteOp,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactPage,
    ArtifactWriteOp,
    CommitResult,
    DegradedProjectEntry,
    InputProvenance,
    LeaseRecord,
    LeaseReleaseResp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    ProjectVerifyReport,
    ProjectView,
    RunStateRecord,
    SourceMutation,
    StoreDiagnostics,
    WaveDetailResp,
    WaveMutation,
    WavePinOp,
    WaveRecord,
    WaveSealResp,
)
from opendv.models.sources import SourceSummary


def test_d16_barrel_exclusion_and_additive_layer1_extensions(tmp_path: Path) -> None:
    """Verify D16 exclusion from models/__init__.py and additive Layer-1 DTO fields."""
    for hidden_symbol in (
        "ArtifactKind",
        "ARTIFACT_KIND_POLICIES",
        "ProjectView",
        "ProjectChangeSet",
        "validate_zip_member_info",
        "safe_open_no_follow",
    ):
        assert hidden_symbol not in models_pkg.__all__
        assert not hasattr(models_pkg, hidden_symbol)

    assert "ActorKind" in project_models.__all__
    assert "compute_workspace_agents_sha256" in project_models.__all__

    # ActorKind widens RevisionMetadata.actor to accept "system"
    meta_sys = RevisionMetadata(actor="system", reason="audit lease release")
    assert meta_sys.actor == "system"
    actor_val: ActorKind = "agent"
    assert RevisionMetadata(actor=actor_val, reason="agent step").actor == "agent"
    with pytest.raises(ValidationError):
        RevisionMetadata(actor="bot", reason="invalid")  # type: ignore[arg-type]

    # SourceSummary.approved_scan_pages
    src_default = SourceSummary(
        source_id="src-1",
        kind="pdf",
        uri_or_filename="doc.pdf",
        status="READY_OFFLINE",
        table_count=0,
        attached_at="2026-11-28T00:00:00Z",
    )
    assert src_default.approved_scan_pages == []
    src_approved = SourceSummary(
        source_id="src-1",
        kind="pdf",
        uri_or_filename="doc.pdf",
        status="READY_OFFLINE",
        table_count=0,
        page_count=5,
        attached_at="2026-11-28T00:00:00Z",
        approved_scan_pages=[1, 3],
    )
    assert src_approved.approved_scan_pages == [1, 3]

    # OcrPageReceipt additive fields
    ocr_default = OcrPageReceipt(
        receipt_id="ocr-1",
        doc_id="doc-1",
        page_number=1,
        ocr_text_masked="text",
        content_sha256="a" * 64,
        ocr_box_count=2,
    )
    assert ocr_default.source_binary_sha256 is None
    assert ocr_default.document_map_rev_id is None
    ocr_full = OcrPageReceipt(
        receipt_id="ocr-2",
        doc_id="doc-1",
        page_number=2,
        ocr_text_masked="text",
        content_sha256="b" * 64,
        ocr_box_count=1,
        source_binary_sha256="c" * 64,
        document_map_rev_id="rev-dm-1",
    )
    assert ocr_full.source_binary_sha256 == "c" * 64
    assert ocr_full.document_map_rev_id == "rev-dm-1"

    # compute_workspace_agents_sha256 works cleanly
    assert compute_workspace_agents_sha256(tmp_path) is None

    # Step 14 retires active_wave_id in favor of explicit wave/IR pointers
    from opendv.models.wire_dtos_vault import VaultStatusResp

    for model_cls in (ProjectState, ProjectSummary, BundleProjectSnapshot, VaultStatusResp):
        assert "active_wave_id" not in model_cls.model_fields
        assert "open_wave_id" in model_cls.model_fields
        assert "latest_sealed_wave_id" in model_cls.model_fields
        assert "active_vault_ir_rev_id" in model_cls.model_fields
    assert "certification_status" in VaultStatusResp.model_fields


def test_artifact_kind_policies_closed_and_immutable() -> None:
    """All 25 canonical core.* ArtifactKinds have immutable static governance policies."""
    assert len(ArtifactKind) == 25
    assert isinstance(ARTIFACT_KIND_POLICIES, MappingProxyType)
    assert set(ARTIFACT_KIND_POLICIES) == set(ArtifactKind)

    for kind in ArtifactKind:
        assert kind.value.startswith("core.")
        assert ":" not in kind.value
        assert ARTIFACT_KIND_POLICIES[kind].kind == kind

    with pytest.raises(TypeError):
        ARTIFACT_KIND_POLICIES[ArtifactKind.ONTOLOGY] = ARTIFACT_KIND_POLICIES[  # type: ignore[index]
            ArtifactKind.AUDIT_LOG
        ]

    expected: dict[ArtifactKind, tuple[str, str, bool, str, str]] = {
        ArtifactKind.ONTOLOGY: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.VAULT_IR: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.EVOLUTION_LOCK: ("wave", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.HORIZON_ASSUMPTION: (
            "wave",
            "immutable",
            False,
            "core_project_state",
            "freeze",
        ),
        ArtifactKind.CONCEPT_MEMORY: ("project", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.STAGED_CANDIDATE: ("wave", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.ONTOLOGY_PROPOSAL: ("wave", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.VAULT_WAIVER: ("wave", "append_only", False, "core_project_state", "freeze"),
        ArtifactKind.ONTOLOGY_WAIVER: (
            "wave",
            "append_only",
            False,
            "core_project_state",
            "freeze",
        ),
        ArtifactKind.SOURCE_PROFILE: ("source", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.DOCUMENT_MAP: ("source", "immutable", False, "core_project_state", "freeze"),
        ArtifactKind.SOURCE_ATTACHMENT: ("source", "immutable", True, "full_demo", "freeze"),
        ArtifactKind.TARGET_MANIFEST: (
            "wave",
            "append_only",
            False,
            "core_project_state",
            "append_only",
        ),
        ArtifactKind.TARGET_CONFIG: (
            "project",
            "mutable",
            False,
            "core_project_state",
            "append_only",
        ),
        ArtifactKind.AUDIT_LOG: (
            "project",
            "append_only",
            False,
            "core_project_state",
            "append_only",
        ),
        ArtifactKind.GROUNDING_RECEIPT: (
            "wave",
            "append_only",
            False,
            "core_project_state",
            "append_only",
        ),
        ArtifactKind.OCR_RECEIPT: (
            "source",
            "append_only",
            False,
            "core_project_state",
            "append_only",
        ),
        ArtifactKind.MCP_RECEIPT: ("run", "append_only", False, "core_project_state", "append_only"),
        ArtifactKind.PROJECT_GLOSSARY: ("project", "mutable", False, "core_project_state", "freeze"),
        ArtifactKind.CATALOG_DESCRIPTIONS: (
            "source",
            "mutable",
            False,
            "core_project_state",
            "freeze",
        ),
        ArtifactKind.GLOSSARY_DRAFT: ("project", "mutable", False, "never", "append_only"),
        ArtifactKind.GLOSSARY_PATCH: ("project", "mutable", False, "never", "append_only"),
        ArtifactKind.MODELING_DECISION: (
            "project",
            "mutable",
            False,
            "core_project_state",
            "freeze",
        ),
        ArtifactKind.CONFORMANCE_SNAPSHOT: (
            "wave",
            "immutable",
            False,
            "core_project_state",
            "freeze",
        ),
        ArtifactKind.MOUNTED_CONTRACT: (
            "wave",
            "immutable",
            False,
            "core_project_state",
            "freeze",
        ),
    }
    for kind, tup in expected.items():
        pol = ARTIFACT_KIND_POLICIES[kind]
        assert (
            pol.scope,
            pol.mutability,
            pol.is_binary,
            pol.export_policy,
            pol.sealed_wave_policy,
        ) == tup


def test_artifact_write_op_binary_vs_json_xor_validation() -> None:
    """ArtifactWriteOp enforces binary vs JSON payload/attachment XOR invariants."""
    meta = RevisionMetadata(actor="human", reason="attach source")
    ok_bytes = ArtifactWriteOp(
        revision_id="rev-att-1",
        kind=ArtifactKind.SOURCE_ATTACHMENT,
        key="src-1",
        content_sha256="a" * 64,
        attachment_bytes=b"hello",
        attachment_filename="data.csv",
        metadata=meta,
    )
    assert ok_bytes.payload is None

    ok_staged = ArtifactWriteOp(
        revision_id="rev-att-2",
        kind=ArtifactKind.SOURCE_ATTACHMENT,
        key="src-1",
        content_sha256="a" * 64,
        staged_attachment_path="/staging/data.csv",
        attachment_filename="data.csv",
        metadata=meta,
    )
    assert ok_staged.staged_attachment_path == "/staging/data.csv"

    bad_binary_cases: list[dict[str, Any]] = [
        {"payload": {"x": 1}, "attachment_bytes": b"x", "attachment_filename": "a.csv"},
        {"attachment_bytes": b"x", "attachment_filename": "   "},
        {"attachment_bytes": b"x"},
        {"attachment_filename": "a.csv"},
        {
            "attachment_bytes": b"x",
            "staged_attachment_path": "/staging/a.csv",
            "attachment_filename": "a.csv",
        },
        {"staged_attachment_path": "   ", "attachment_filename": "a.csv"},
    ]
    for kwargs in bad_binary_cases:
        with pytest.raises(ValidationError):
            ArtifactWriteOp(
                revision_id="rev-bad",
                kind=ArtifactKind.SOURCE_ATTACHMENT,
                key="src-1",
                content_sha256="a" * 64,
                metadata=meta,
                **kwargs,
            )

    ok_json = ArtifactWriteOp(
        revision_id="rev-ont-1",
        kind=ArtifactKind.ONTOLOGY,
        key="default",
        wave_id="wave-1",
        content_sha256="b" * 64,
        payload={"concepts": []},
        metadata=meta,
    )
    assert ok_json.payload == {"concepts": []}

    bad_json_cases: list[dict[str, Any]] = [
        {},
        {"payload": {"k": 1}, "attachment_bytes": b"x"},
        {"payload": {"k": 1}, "staged_attachment_path": "/staging/x"},
        {"payload": {"k": 1}, "attachment_filename": "x.json"},
    ]
    for kwargs in bad_json_cases:
        with pytest.raises(ValidationError):
            ArtifactWriteOp(
                revision_id="rev-bad-json",
                kind=ArtifactKind.ONTOLOGY,
                key="default",
                content_sha256="b" * 64,
                metadata=meta,
                **kwargs,
            )


def test_all_project_spi_dtos_roundtrip_and_strict_bounds() -> None:
    """All 22 StrictModel DTOs in project_spi.py serialize cleanly and forbid extra fields."""
    meta = RevisionMetadata(actor="system", reason="init")
    prov = InputProvenance(
        ontology_rev_id="rev-ont-1",
        source_profile_rev_ids={"src-1": "rev-sp-1"},
        document_map_rev_ids={"src-1": "rev-dm-1"},
        approved_scan_pages_hashes={"src-1": "c" * 64},
        ocr_receipt_rev_ids=["rev-ocr-1"],
        waiver_rev_ids=["rev-w-1"],
        horizon_assumption_rev_ids=["rev-h-1"],
        concept_memory_rev_id="rev-cm-1",
        preferences_sha256="d" * 64,
        settings_modeling_sha256="e" * 64,
    )
    env = ArtifactEnvelope(
        revision_id="rev-vir-1",
        kind=ArtifactKind.VAULT_IR,
        key="default",
        wave_id="wave-1",
        content_sha256="f" * 64,
        payload={"hubs": []},
        input_provenance=prov,
        metadata=meta,
        created_at="2026-11-28T00:00:00Z",
    )
    wave = WaveRecord(
        wave_id="wave-1",
        wave_number=1,
        status="OPEN",
        created_at="2026-11-28T00:00:00Z",
        updated_at="2026-11-28T00:00:00Z",
    )
    view = ProjectView(
        project_id="p1",
        domain_namespace="asset_management",
        settings_snapshot=ProjectSettingsSnapshot(),
        open_wave_id="wave-1",
        lease_fence_epoch=0,
        waves=[wave],
        sources=[],
        created_at="2026-11-28T00:00:00Z",
        updated_at="2026-11-28T00:00:00Z",
    )
    changeset = ProjectChangeSet(
        project_id="p1",
        required_lease_epoch=0,
        project_updates=ProjectHeadUpdate(open_wave_id="wave-1"),
        wave_mutations=[WaveMutation(action="insert", wave_id="wave-1", wave_number=1)],
        source_mutations=[SourceMutation(action="upsert", source_id="src-1", kind="csv")],
        artifact_writes=[
            ArtifactWriteOp(
                revision_id="rev-vir-1",
                kind=ArtifactKind.VAULT_IR,
                key="default",
                wave_id="wave-1",
                content_sha256="f" * 64,
                payload={"hubs": []},
                input_provenance=prov,
                metadata=meta,
            )
        ],
        artifact_deletes=[ArtifactDeleteOp(revision_id="rev-old")],
        pin_revisions=[WavePinOp(wave_id="wave-1", revision_id="rev-vir-1", role="vault_ir")],
    )
    lease = LeaseRecord(
        lease_key="active_job_lease:p1",
        project_id="p1",
        lease_kind="active_job_lease",
        holder_run_id="run-1",
        holder_pid=1234,
        process_start_ts=99999,
        host_id="host-1",
        lease_epoch=1,
        heartbeat_at="2026-11-28T00:00:00Z",
        expires_at="2026-11-28T00:10:00Z",
    )
    run_rec = RunStateRecord(
        project_id="p1",
        run_id="run-1",
        record_kind="cegar_result",
        payload_json="{}",
        updated_at="2026-11-28T00:00:00Z",
    )
    commit_res = CommitResult(
        project_id="p1",
        committed_revisions=["rev-vir-1"],
        lease_fence_epoch=0,
        committed_at="2026-11-28T00:00:00Z",
    )
    page = ArtifactPage(items=[env], total_count=1)
    wave_detail = WaveDetailResp(wave=wave, pinned_revisions=changeset.pin_revisions)
    wave_seal = WaveSealResp(
        project_id="p1",
        wave_id="wave-1",
        sealed_at="2026-11-28T00:05:00Z",
        pinned_count=1,
        lease_fence_epoch=1,
    )
    lease_rel = LeaseReleaseResp(
        project_id="p1",
        lease_key="active_job_lease:p1",
        released=True,
        audit_revision_id="rev-audit-1",
        lease_fence_epoch=2,
    )
    degraded = DegradedProjectEntry(
        project_id="bad-p",
        path="/tmp/bad-p",
        reason="SQLITE_CORRUPT",
        detail="malformed db",
    )
    diag = StoreDiagnostics(
        backend="sqlite",
        root_path="/tmp/.opendv",
        total_projects=1,
        degraded_projects=[degraded],
        active_leases=[lease],
    )
    verify = ProjectVerifyReport(
        project_id="p1",
        ok=True,
        integrity_ok=True,
        checked_revisions=1,
        checked_attachments=0,
        checked_pins=1,
    )

    for model in (
        view,
        changeset,
        commit_res,
        lease,
        run_rec,
        page,
        wave_detail,
        wave_seal,
        lease_rel,
        diag,
        verify,
    ):
        cls = type(model)
        assert cls.model_validate_json(model.model_dump_json()) == model
        with pytest.raises(ValidationError):
            cls.model_validate({**model.model_dump(), "unexpected_extra": 1})

    with pytest.raises(ValidationError):
        WaveRecord(
            wave_id="wave-0",
            wave_number=0,
            status="OPEN",
            created_at="2026-11-28T00:00:00Z",
            updated_at="2026-11-28T00:00:00Z",
        )


def test_security_guards_paths_containment_and_no_follow(tmp_path: Path) -> None:
    """Verify stop_roots, symlink/reparse rejection, containment, and safe_open_no_follow."""
    root = tmp_path / "workspace"
    nested = root / "projects" / "p1"
    nested.mkdir(parents=True)
    target = nested / "file.txt"
    target.write_bytes(b"payload")

    roots = build_stop_roots([root, root])
    assert root in roots or Path(os.path.realpath(root)) in roots

    # Valid containment & open
    contained = validate_containment(root, target)
    assert contained.name == "file.txt"
    reject_symlinks_on_path_and_ancestors(target, stop_roots=roots)
    fd = safe_open_no_follow(target, os.O_RDONLY, stop_roots=roots)
    try:
        with os.fdopen(fd, "rb") as fh:
            assert fh.read() == b"payload"
    except Exception:
        os.close(fd)
        raise

    # Traversal and containment escape
    with pytest.raises(OpenDVError) as exc_trav:
        reject_symlinks_on_path_and_ancestors(root / ".." / "escape")
    assert exc_trav.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")
    with pytest.raises(OpenDVError) as exc_cont:
        validate_containment(root, outside)
    assert exc_cont.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    with pytest.raises(OpenDVError) as exc_escape:
        safe_open_no_follow(outside, os.O_RDONLY, stop_roots=roots)
    assert exc_escape.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Simulated reparse / symlink via hook (deterministic across Windows/Linux without privileges)
    with pytest.raises(OpenDVError) as exc_reparse:
        reject_symlinks_on_path_and_ancestors(
            target,
            stop_roots=roots,
            reparse_check=lambda p: p.name == "projects",
        )
    assert exc_reparse.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    with pytest.raises(OpenDVError) as exc_target_reparse:
        safe_open_no_follow(
            target,
            os.O_RDONLY,
            stop_roots=roots,
            reparse_check=lambda p: p.name == "file.txt",
        )
    assert exc_target_reparse.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    assert _is_reparse_or_symlink(tmp_path / "does_not_exist") is False


def test_security_guards_zip_info_and_bounded_streaming() -> None:
    """Verify validate_zip_member_info and stream_zip_member_bounded guards."""
    seen: set[str] = set()
    clean_path, is_dir = validate_zip_member_info(
        zipfile.ZipInfo("artifacts/ontology.json"),
        seen_normalized=seen,
        forbidden_names=frozenset({"secrets.json"}),
        forbidden_prefixes=(".lock", ".staging"),
    )
    assert clean_path.as_posix() == "artifacts/ontology.json"
    assert is_dir is False

    # Case/NFC collision
    with pytest.raises(OpenDVError) as exc_col:
        validate_zip_member_info(
            zipfile.ZipInfo("ARTIFACTS/ONTOLOGY.JSON"),
            seen_normalized=seen,
        )
    assert exc_col.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Directory entry behavior
    with pytest.raises(OpenDVError):
        validate_zip_member_info(zipfile.ZipInfo("artifacts/"), allow_dirs=False)
    dir_path, is_dir_true = validate_zip_member_info(zipfile.ZipInfo("artifacts/"), allow_dirs=True)
    assert dir_path.as_posix() == "artifacts"
    assert is_dir_true is True

    # Encrypted rejection
    enc_info = zipfile.ZipInfo("word/document.xml")
    enc_info.flag_bits = 0x1
    with pytest.raises(OpenDVError) as exc_enc:
        validate_zip_member_info(enc_info, reject_encrypted=True)
    assert exc_enc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    # Reparse and Unix symlink rejection
    reparse_info = zipfile.ZipInfo("bad.txt")
    reparse_info.external_attr = WIN_REPARSE_ATTR
    with pytest.raises(OpenDVError):
        validate_zip_member_info(reparse_info)

    symlink_info = zipfile.ZipInfo("link.txt")
    symlink_info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(OpenDVError):
        validate_zip_member_info(symlink_info)

    # Path syntax hazards
    for bad_name in (
        "",
        "a\\b.txt",
        "bad\x00.txt",
        "/etc/passwd",
        "C:drive.txt",
        "file.txt:ads",
        "../escape.txt",
        "trail.",
        "file~1.txt",
        "bad<name>.txt",
        "con.txt",
        "secrets.json",
        ".lock_dir/a.txt",
    ):
        with pytest.raises(OpenDVError) as exc_bad:
            validate_zip_member_info(
                zipfile.ZipInfo(bad_name),
                forbidden_names=frozenset({"secrets.json"}),
                forbidden_prefixes=(".lock",),
            )
        assert exc_bad.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Bounded streaming: valid stream, total limit, ratio bomb, and corrupt stream
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hello.txt", b"hello world" * 100)
        zf.writestr("zeros.bin", b"\x00" * 50_000)

    raw_zip = buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        hello_info = zf.getinfo("hello.txt")
        chunks: list[bytes] = []
        digest, size = stream_zip_member_bounded(
            zf,
            hello_info,
            rel_posix="hello.txt",
            zip_disk_size=len(raw_zip),
            chunk_size=64,
            on_chunk=chunks.append,
        )
        assert size == 1100
        assert digest == hashlib.sha256(b"hello world" * 100).hexdigest()
        assert b"".join(chunks) == b"hello world" * 100

        # Total size exceeded
        with pytest.raises(OpenDVError) as exc_size:
            stream_zip_member_bounded(
                zf,
                hello_info,
                rel_posix="hello.txt",
                zip_disk_size=len(raw_zip),
                max_total_bytes=500,
            )
        assert exc_size.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

        # Ratio bomb check
        zeros_info = zf.getinfo("zeros.bin")
        with pytest.raises(OpenDVError) as exc_ratio:
            stream_zip_member_bounded(
                zf,
                zeros_info,
                rel_posix="zeros.bin",
                zip_disk_size=len(raw_zip),
                max_ratio=2.0,
                ratio_min_entry_bytes=1024,
            )
        assert exc_ratio.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Corrupt archive stream
    corrupt_zip = bytearray(raw_zip)
    corrupt_zip[30] ^= 0xFF
    with zipfile.ZipFile(io.BytesIO(bytes(corrupt_zip)), "r") as zf_bad:
        info_bad = zf_bad.infolist()[0]
        with pytest.raises(OpenDVError) as exc_corrupt:
            stream_zip_member_bounded(
                zf_bad,
                info_bad,
                rel_posix=info_bad.filename,
                zip_disk_size=len(corrupt_zip),
                corrupt_error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            )
        assert exc_corrupt.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED


def test_security_guards_regression_root_orig_filename_and_file_stop_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression tests for drive/FS root containment, empty orig_filename, and file stop_roots."""
    # 1. validate_containment on drive / filesystem root
    target_file = tmp_path / "sub" / "ok.txt"
    target_file.parent.mkdir(parents=True)
    target_file.write_bytes(b"ok")

    drive, _ = os.path.splitdrive(str(target_file))
    fs_root = Path(f"{drive}{os.sep}") if drive else Path(os.sep)
    contained_from_root = validate_containment(fs_root, target_file)
    assert contained_from_root == Path(os.path.normcase(os.path.realpath(target_file)))

    # Simulated POSIX '/' root + cross-root escape
    with monkeypatch.context() as mp:
        mp.setattr(os, "sep", "/")
        mp.setattr(os.path, "normcase", lambda p: str(p))
        mp.setattr(os.path, "realpath", lambda p: Path(p).as_posix())
        assert validate_containment(Path("/"), Path("/var/tmp/ok.txt")) == Path("/var/tmp/ok.txt")
        with pytest.raises(OpenDVError) as exc_posix_escape:
            validate_containment(Path("/foo"), Path("/foobar/ok.txt"))
        assert exc_posix_escape.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 2. validate_zip_member_info must not mask orig_filename == ""
    div_empty_orig = zipfile.ZipInfo("a.txt")
    div_empty_orig.orig_filename = ""
    with pytest.raises(OpenDVError) as exc_div:
        validate_zip_member_info(div_empty_orig)
    assert exc_div.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    assert "divergence" in str(exc_div.value).lower()

    div_mismatch = zipfile.ZipInfo("a.txt")
    div_mismatch.orig_filename = "b.txt"
    with pytest.raises(OpenDVError) as exc_mismatch:
        validate_zip_member_info(div_mismatch)
    assert exc_mismatch.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    no_orig_attr = zipfile.ZipInfo("plain.txt")
    del no_orig_attr.orig_filename
    clean_plain, is_dir_plain = validate_zip_member_info(no_orig_attr)
    assert clean_plain.as_posix() == "plain.txt"
    assert is_dir_plain is False

    # 3. safe_open_no_follow with file-level stop_roots allows symlinked ancestors
    #    while still rejecting a symlinked target file itself
    ws = tmp_path / "ws"
    ws.mkdir()
    bundle = ws / "bundle.zip"
    bundle.write_bytes(b"zip-bytes")

    file_roots = build_stop_roots([bundle])
    fd = safe_open_no_follow(
        bundle,
        os.O_RDONLY,
        stop_roots=file_roots,
        reparse_check=lambda p: p == ws,
    )
    try:
        with os.fdopen(fd, "rb") as fh:
            assert fh.read() == b"zip-bytes"
    except Exception:
        os.close(fd)
        raise

    # Order-independent when a broader ancestor root precedes the file-level stop_root
    mixed_roots = (tmp_path, *file_roots)
    fd2 = safe_open_no_follow(
        bundle,
        os.O_RDONLY,
        stop_roots=mixed_roots,
        reparse_check=lambda p: p == ws,
    )
    try:
        with os.fdopen(fd2, "rb") as fh:
            assert fh.read() == b"zip-bytes"
    except Exception:
        os.close(fd2)
        raise

    # Target file itself being a symlink/reparse point is still rejected
    with pytest.raises(OpenDVError) as exc_target_symlink:
        safe_open_no_follow(
            bundle,
            os.O_RDONLY,
            stop_roots=file_roots,
            reparse_check=lambda p: p == bundle,
        )
    assert exc_target_symlink.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
