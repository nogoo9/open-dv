"""Tier 2 opaque-box boundary/corner/error E2E tests for Feature 14 (Bundle Security & Caps)."""

from __future__ import annotations

import os
import random
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opendv.models.errors import ErrorCode
from tests.e2e_project._e2e_harness import (
    build_minimal_bundle_v2,
    jcs_bytes,
    jcs_sha256,
    tamper_zip_bytes,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _build_nested_dict(levels: int, leaf: Any) -> dict[str, Any]:
    cur: Any = leaf
    for _ in range(levels):
        cur = {"n": cur}
    return cur


# ---- Feature 14 Tier 2: Bundle security caps, lexer, prefixes, traversal, attrs ----


def test_f14_t2_rejects_501_entries_archive_security_violation(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    extra = {f"notes/item_{i:03d}.txt": b"x\n" for i in range(498)}
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_501.opendv.zip", project_id="f14-501", extra_entries=extra
    )
    imp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
    )
    assert imp.status_code == 422 and imp.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_f14_t2_rejects_json_depth_65_and_manifest_over_4mb(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    # depth 65: '[' (1) + env '{' (2) + payload '{' (3) + 63 nested '{"n":...}' => max_depth 65 > 64
    nested = _build_nested_dict(63, "too_deep")
    env_obj = {
        "revision_id": "tcfg-d65",
        "kind": "core.target_config",
        "key": "duckdb_local",
        "wave_id": None,
        "run_id": None,
        "parent_rev_id": None,
        "content_sha256": jcs_sha256(nested),
        "payload": nested,
        "input_provenance": None,
        "attachment_ref": None,
        "metadata": {"actor": "human", "reason": "depth 65"},
        "is_active": True,
        "created_at": "2026-11-28T00:00:00Z",
    }
    b_d65 = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_d65.opendv.zip",
        project_id="f14-d65",
        extra_entries={"artifacts/target_configs.json": jcs_bytes([env_obj]) + b"\n"},
    )
    r65 = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(b_d65), "conflict": "fail"}
    )
    assert r65.status_code == 422 and r65.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # Manifest > 4 MB (incompressible random hex so ratio < 100x and size cap 413 triggers)
    big_manifest = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_m4base.opendv.zip", project_id="f14-m4"
    )
    incompressible = random.Random(42).randbytes(2_100_000).hex().encode("ascii")
    oversized_manifest = b'{"pad":"' + incompressible + b'"}'
    b_m4 = tamper_zip_bytes(
        big_manifest,
        e2e_ws.workspace / "f14_m4.opendv.zip",
        replace_entries={"manifest.json": oversized_manifest},
    )
    rm4 = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(b_m4), "conflict": "fail"}
    )
    assert rm4.status_code == 413 and rm4.json()["error_code"] == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED


def test_f14_t2_rejects_invalid_target_manifest_schema_422(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_badtm.opendv.zip",
        project_id="f14-badtm",
        target_manifest_override={"unexpected_field": 123},
    )
    imp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
    )
    assert imp.status_code == 422 and imp.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "bad_name",
    [
        ".runtime/x.json",
        ".trash-123/x.json",
        ".backup-replace-123/x.json",
        ".lock/x.json",
        ".staging-1/x.json",
        ".tmp/x.json",
        "../escape.json",
        "dir\\sub.json",
        "//server/share/a.json",
        "foo:ads.json",
        "CON.json",
    ],
)
def test_f14_t2_rejects_forbidden_prefixes_traversal_ads_and_reserved_names(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    bad_name: str,
) -> None:
    base = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_base.opendv.zip", project_id="f14-badname"
    )
    bad = e2e_ws.workspace / "f14_badname.opendv.zip"
    if "\\" in bad_name:
        placeholder = bad_name.replace("\\", "_")
        tamper_zip_bytes(base, bad, add_raw_entries=[(placeholder, b"{}")])
        raw = bad.read_bytes()
        assert raw.count(placeholder.encode("utf-8")) == 2
        bad.write_bytes(raw.replace(placeholder.encode("utf-8"), bad_name.encode("utf-8")))
    else:
        tamper_zip_bytes(base, bad, add_raw_entries=[(bad_name, b"{}")])
    imp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bad), "conflict": "fail"}
    )
    assert imp.status_code == 422 and imp.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION


def test_f14_t2_rejects_symlink_reparse_ratio_hash_mismatch_and_250mb_cap(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    base = build_minimal_bundle_v2(e2e_ws.workspace / "f14_symbase.opendv.zip", project_id="f14-sec")

    # 1. Symlink external_attr (POSIX S_IFLNK = 0o120000 << 16)
    sym_info = zipfile.ZipInfo("notes/link.txt")
    sym_info.create_system = 3
    sym_info.external_attr = 0o120777 << 16
    z_sym = tamper_zip_bytes(
        base, e2e_ws.workspace / "f14_sym.opendv.zip", add_raw_entries=[(sym_info, b"/etc/passwd")]
    )
    r_sym = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(z_sym), "conflict": "fail"}
    )
    assert r_sym.status_code == 422 and r_sym.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 2. Windows reparse point attr (0x0400)
    rep_info = zipfile.ZipInfo("notes/reparse.txt")
    rep_info.external_attr = 0x0400
    z_rep = tamper_zip_bytes(
        base, e2e_ws.workspace / "f14_rep.opendv.zip", add_raw_entries=[(rep_info, b"data")]
    )
    r_rep = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(z_rep), "conflict": "fail"}
    )
    assert r_rep.status_code == 422 and r_rep.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 3. Compression ratio > 100x (include entry in manifest so ratio guard triggers)
    z_bomb = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_bomb.opendv.zip",
        project_id="f14-bomb",
        extra_entries={"notes/bomb.txt": b"\x00" * (2 * 1024 * 1024)},
    )
    r_bomb = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(z_bomb), "conflict": "fail"}
    )
    assert r_bomb.status_code == 422 and r_bomb.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 4. SHA-256 hash mismatch -> 422 BUNDLE_HASH_MISMATCH
    z_hash = tamper_zip_bytes(
        base,
        e2e_ws.workspace / "f14_hash.opendv.zip",
        replace_entries={"sources.json": b"[]   \n"},
    )
    r_hash = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(z_hash), "conflict": "fail"}
    )
    assert r_hash.status_code == 422 and r_hash.json()["error_code"] == ErrorCode.BUNDLE_HASH_MISMATCH

    # 5. > 250 MB request body cap -> 413 ARCHIVE_SIZE_LIMIT_EXCEEDED
    r_413 = rest_client.post(
        "/api/v1/projects/import",
        content=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(262_144_001),
        },
    )
    assert r_413.status_code == 413 and r_413.json()["error_code"] == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED
    assert os.name in ("nt", "posix")
