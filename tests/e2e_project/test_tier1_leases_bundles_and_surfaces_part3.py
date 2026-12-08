"""Tier 1 opaque-box happy-path E2E tests for Features 13-14 (Import Modes & Security)."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    build_minimal_bundle_v2,
    create_csv_fixture,
    jcs_bytes,
    jcs_sha256,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import GOLDEN_BUNDLE_V2, E2EProjectWorkspace


def _build_nested_dict(levels: int, leaf: Any) -> dict[str, Any]:
    cur: Any = leaf
    for _ in range(levels):
        cur = {"n": cur}
    return cur


def _run_certified_build(
    ws: E2EProjectWorkspace,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    pid: str,
) -> None:
    init_r = client.post(
        "/api/v1/projects", json={"project_id": pid, "domain_namespace": "ibor"}
    )
    assert init_r.status_code == 200
    base_rev = init_r.json()["active_ontology_rev_id"]
    csv_path = create_csv_fixture(ws.workspace / pid / "accounts.csv")
    att = client.post(
        f"/api/v1/projects/{pid}/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    )
    assert att.status_code == 200
    sid = att.json()["source_id"]
    tid = client.get(f"/api/v1/projects/{pid}/evidence/tables/index").json()[0]["table_id"]
    assert (
        client.post(
            f"/api/v1/projects/{pid}/ontology/commit",
            json={
                "yaml_text": build_account_ontology_yaml(source_id=sid, table_id=tid),
                "base_revision_id": base_rev,
                "rationale": "Commit initial account ontology for bundle import E2E.",
                "waive_quarantine": True,
            },
        ).status_code
        == 200
    )
    agy = write_fake_agy_bin(
        ws.root / f"agy_{pid}", draft_ir=build_account_draft_ir_dict(pid, sid, tid)
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    r = client.post(f"/api/v1/projects/{pid}/runs", json={"policy": "balanced"})
    assert r.status_code == 202
    rid = r.json()["run_id"]
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        st = client.get(f"/api/v1/projects/{pid}/runs/{rid}").json()
        if st["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            assert st["status"] == "COMPLETED"
            return
        time.sleep(0.1)
    raise TimeoutError(f"Run {rid} timed out")


# ---- Feature 13: Import conflict modes, rename re-hash, DuckDB routing, receipts ----


def test_f13_t1_import_golden_bundle_and_verify(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    resp = rest_client.post(
        "/api/v1/projects/import",
        json={"bundle_path": str(GOLDEN_BUNDLE_V2), "conflict": "fail"},
    )
    assert resp.status_code == 200
    assert resp.json()["project_id"] == "am-golden-w1"
    assert resp.json()["resolved_conflict"] == "none"
    ver = rest_client.post("/api/v1/projects/am-golden-w1/verify")
    assert ver.status_code == 200 and ver.json()["ok"] is True


def test_f13_t1_import_conflict_rename_produces_copy_and_copy1_with_rehash(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(GOLDEN_BUNDLE_V2), "conflict": "fail"},
        ).status_code
        == 200
    )
    r_copy = rest_client.post(
        "/api/v1/projects/import",
        json={"bundle_path": str(GOLDEN_BUNDLE_V2), "conflict": "rename"},
    )
    assert r_copy.status_code == 200 and r_copy.json()["project_id"] == "am-golden-w1-copy"
    assert r_copy.json()["resolved_conflict"] == "renamed"

    r_copy1 = rest_client.post(
        "/api/v1/projects/import",
        json={"bundle_path": str(GOLDEN_BUNDLE_V2), "conflict": "rename"},
    )
    assert r_copy1.status_code == 200 and r_copy1.json()["project_id"] == "am-golden-w1-copy-1"
    for pid in ("am-golden-w1-copy", "am-golden-w1-copy-1"):
        assert rest_client.post(f"/api/v1/projects/{pid}/verify").json()["ok"] is True
        assert rest_client.get(f"/api/v1/projects/{pid}/vault/ir").json()["project_id"] == pid


def test_f13_t1_import_conflict_replace_swaps_and_purges_runtime(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f13-rep")
    assert len(rest_client.get("/api/v1/projects/f13-rep/runs").json()) == 1
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f13_rep.opendv.zip", project_id="f13-rep", domain_namespace="wealth"
    )
    rep = rest_client.post(
        "/api/v1/projects/import",
        json={"bundle_path": str(bpath), "conflict": "replace"},
    )
    assert rep.status_code == 200 and rep.json()["resolved_conflict"] == "replaced"
    assert rest_client.get("/api/v1/projects/f13-rep").json()["domain_namespace"] == "wealth"
    assert rest_client.get("/api/v1/projects/f13-rep/runs").json() == []
    assert list((e2e_ws.opendv_home / "projects").glob(".backup-replace-*")) == []


def test_f13_t1_import_full_demo_routes_duckdb_into_runtime_and_queries(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_certified_build(e2e_ws, rest_client, monkeypatch, "f13-duck")
    assert (
        rest_client.post(
            "/api/v1/projects/f13-duck/storage/migrate",
            json={"target_id": "duckdb_local", "wave_id": "wave-1"},
        ).status_code
        == 200
    )
    exp = e2e_ws.workspace / "f13_duck_demo.opendv.zip"
    exp.write_bytes(rest_client.get("/api/v1/projects/f13-duck/bundle?mode=full_demo").content)
    imp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(exp), "conflict": "rename"}
    )
    assert imp.status_code == 200
    new_pid = imp.json()["project_id"]
    assert new_pid == "f13-duck-copy"
    duck_file = (
        e2e_ws.runtime_project_dir(new_pid) / "targets" / "duckdb_local" / f"{new_pid}.duckdb"
    )
    assert duck_file.is_file()
    qry = rest_client.post(
        f"/api/v1/projects/{new_pid}/storage/query",
        json={"sql": "SELECT COUNT(*) FROM raw_vault.hub_account", "limit": 10},
    )
    assert qry.status_code == 200 and qry.json()["rows"][0][0] >= 2


def test_f13_t1_import_preserves_approved_scan_pages_and_flags_unverified_receipts(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    mcp_rec = {
        "receipt_id": "mcp-rcpt-1",
        "server_id": "ext-1",
        "tool_name": "query_catalog",
        "args_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "masked_excerpt": "ok",
    }
    gr_rec = {
        "receipt_id": "gr-rcpt-1",
        "target_kind": "table_anchor",
        "table_id": "tbl-1",
        "schema_fingerprint": "f" * 64,
        "standard_uri": "urn:fibo:Account",
        "reference_pack_id": "fibo-core",
        "reference_pack_sha256": "0" * 64,
        "confidence": "0.95",
        "mapping_type": "skos:exactMatch",
        "provenance": "server_verified",
    }
    src_summary = {
        "source_id": "src-doc",
        "kind": "domain_note",
        "uri_or_filename": "note.md",
        "status": "READY_OFFLINE",
        "table_count": 0,
        "page_count": 2,
        "approved_scan_pages": [1],
        "attached_at": "2026-11-28T00:00:00Z",
    }
    from tests.e2e_project._e2e_bundles_fixtures import artifact_envelope_dict

    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f13_rcpt.opendv.zip",
        project_id="f13-rcpt",
        extra_entries={
            "artifacts/external_mcp_receipts.jsonl": jcs_bytes(
                artifact_envelope_dict(
                    "core.mcp_receipt", "mcp-rcpt-1", mcp_rec, is_active=False
                )
            )
            + b"\n",
            "artifacts/grounding_receipts.jsonl": jcs_bytes(
                artifact_envelope_dict(
                    "core.grounding_receipt", "gr-rcpt-1", gr_rec, is_active=False
                )
            )
            + b"\n",
        },
        extra_json_entries={
            "sources.json": [src_summary],
            "source_digests.json": {"src-doc": {"binary_sha256": None, "approved_scan_pages": [1]}},
            "project.json": {
                "project_id": "f13-rcpt",
                "domain_namespace": "ibor",
                "active_ontology_rev_id": None,
                "open_wave_id": "wave-1",
                "latest_sealed_wave_id": None,
                "active_vault_ir_rev_id": None,
                "settings_snapshot": {},
                "sources": [src_summary],
                "revision_keys": [],
            },
        },
    )
    with bpath.open("rb") as fh:
        imp = rest_client.post(
            "/api/v1/projects/import",
            files={"file": ("f13_rcpt.opendv.zip", fh, "application/zip")},
            data={"conflict": "fail"},
        )
    assert imp.status_code == 200
    assert set(imp.json()["unverified_receipt_ids"]) == {"mcp-rcpt-1", "gr-rcpt-1"}
    sources = rest_client.get("/api/v1/projects/f13-rcpt/sources").json()
    assert sources[0]["approved_scan_pages"] == [1]


# ---- Feature 14: Bundle security caps & parser boundaries (valid boundaries) ----


def test_f14_t1_import_accepts_exact_500_entries_limit(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    extra = {f"notes/item_{i:03d}.txt": b"ok\n" for i in range(486)}
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_500.opendv.zip", project_id="f14-500", extra_entries=extra
    )
    resp = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
    )
    assert resp.status_code == 200 and resp.json()["project_id"] == "f14-500"


def test_f14_t1_import_accepts_json_depth_64_boundary(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    nested_payload = _build_nested_dict(61, "leaf")
    env_obj = {
        "revision_id": "tcfg-depth64",
        "kind": "core.target_config",
        "key": "duckdb_local",
        "wave_id": None,
        "run_id": None,
        "parent_rev_id": None,
        "content_sha256": jcs_sha256(nested_payload),
        "payload": nested_payload,
        "input_provenance": None,
        "attachment_ref": None,
        "metadata": {"actor": "human", "reason": "depth 64 boundary"},
        "is_active": True,
        "created_at": "2026-11-28T00:00:00Z",
    }
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_d64.opendv.zip",
        project_id="f14-d64",
        extra_entries={"artifacts/target_configs.json": jcs_bytes([env_obj]) + b"\n"},
    )
    assert (
        rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
        ).status_code
        == 200
    )


def test_f14_t1_import_allows_many_braces_inside_string_literals(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    payload = {"template": "{" * 120 + "jinja_expr" + "}" * 120, "arr": "[" * 90 + "]" * 90}
    env_obj = {
        "revision_id": "tcfg-strbrace",
        "kind": "core.target_config",
        "key": "dbt",
        "wave_id": None,
        "run_id": None,
        "parent_rev_id": None,
        "content_sha256": jcs_sha256(payload),
        "payload": payload,
        "input_provenance": None,
        "attachment_ref": None,
        "metadata": {"actor": "human", "reason": "string braces"},
        "is_active": True,
        "created_at": "2026-11-28T00:00:00Z",
    }
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_strbrace.opendv.zip",
        project_id="f14-str",
        extra_entries={"artifacts/target_configs.json": jcs_bytes([env_obj]) + b"\n"},
    )
    assert (
        rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
        ).status_code
        == 200
    )


def test_f14_t1_import_accepts_valid_target_manifest_json_and_renames(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f14_tm.opendv.zip", project_id="f14-tm", include_target_manifest=True
    )
    assert (
        rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
        ).status_code
        == 200
    )
    ren = rest_client.post(
        "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "rename"}
    )
    assert ren.status_code == 200 and ren.json()["project_id"] == "f14-tm-copy"
    tm_path = (
        e2e_ws.runtime_project_dir("f14-tm-copy")
        / "targets"
        / "duckdb_local"
        / "target_manifest.json"
    )
    assert "f14-tm-copy.duckdb" in json.loads(tm_path.read_text(encoding="utf-8"))["generated_files"]


def test_f14_t1_import_cross_os_source_os_posix_and_nt(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    for idx, src_os in enumerate(("posix", "nt")):
        pid = f"f14-os-{idx}"
        bpath = build_minimal_bundle_v2(
            e2e_ws.workspace / f"{pid}.opendv.zip", project_id=pid, source_os=src_os
        )
        r = rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
        )
        assert r.status_code == 200 and r.json()["project_id"] == pid
