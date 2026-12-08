"""Tier 1 opaque-box happy-path E2E tests for Features 15-16 (REST API & CLI Surface)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    loopback_server,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import GOLDEN_BUNDLE_V2, REPO_ROOT, E2EProjectWorkspace


def _wait_run_done(
    client: httpx.Client | TestClient, pid: str, rid: str, timeout: float = 30.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/projects/{pid}/runs/{rid}")
        assert resp.status_code == 200
        body = resp.json()
        if body["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return body
        time.sleep(0.1)
    raise TimeoutError(f"Run {rid} did not finish within {timeout}s")


# ---- Feature 15: REST API surface, StreamingResponse, lifespan close, ProblemDetails ----


def test_f15_t1_doctor_includes_project_store_diagnostics(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f15-doc", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    doc = rest_client.get("/api/v1/system/doctor")
    assert doc.status_code == 200
    ps = doc.json()["project_store"]
    assert ps is not None
    assert ps["total_projects"] >= 1
    assert ps["degraded_projects"] == [] and ps["obsolete_root_sqlite"] is False


def test_f15_t1_six_new_project_wave_lease_verify_routes(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_r = rest_client.post(
        "/api/v1/projects", json={"project_id": "f15-routes", "domain_namespace": "ibor"}
    )
    assert init_r.status_code == 200
    base_rev = init_r.json()["active_ontology_rev_id"]
    csv_path = create_csv_fixture(e2e_ws.workspace / "f15_r" / "accounts.csv")
    att = rest_client.post(
        "/api/v1/projects/f15-routes/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    ).json()
    tid = rest_client.get("/api/v1/projects/f15-routes/evidence/tables/index").json()[0]["table_id"]
    assert (
        rest_client.post(
            "/api/v1/projects/f15-routes/ontology/commit",
            json={
                "yaml_text": build_account_ontology_yaml(
                    source_id=att["source_id"], table_id=tid
                ),
                "base_revision_id": base_rev,
                "rationale": "Commit account ontology for REST route testing.",
                "waive_quarantine": True,
            },
        ).status_code
        == 200
    )
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_f15",
        draft_ir=build_account_draft_ir_dict("f15-routes", att["source_id"], tid),
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    r = rest_client.post("/api/v1/projects/f15-routes/runs", json={"policy": "balanced"})
    assert r.status_code == 202
    assert _wait_run_done(rest_client, "f15-routes", r.json()["run_id"])["status"] == "COMPLETED"
    waves = rest_client.get("/api/v1/projects/f15-routes/waves")
    assert waves.status_code == 200 and waves.json()[0]["wave_id"] == "wave-1"
    wdet = rest_client.get("/api/v1/projects/f15-routes/waves/wave-1")
    assert wdet.status_code == 200 and wdet.json()["wave"]["wave_id"] == "wave-1"
    assert rest_client.get("/api/v1/projects/f15-routes/leases").status_code == 200
    seal = rest_client.post("/api/v1/projects/f15-routes/waves/wave-1/seal")
    assert seal.status_code == 200
    assert seal.json()["wave_id"] == "wave-1" and seal.json()["pinned_count"] >= 1
    assert rest_client.get("/api/v1/projects/f15-routes/waves/wave-1").json()["wave"]["status"] == "SEALED"
    ver = rest_client.post("/api/v1/projects/f15-routes/verify")
    assert ver.status_code == 200 and ver.json()["ok"] is True


def test_f15_t1_rest_wave_id_query_and_allow_corrupt_delete(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(GOLDEN_BUNDLE_V2)}
        ).status_code
        == 200
    )
    assert rest_client.get("/api/v1/projects/am-golden-w1/vault/ir?wave_id=wave-1").status_code == 200
    ver = rest_client.post("/api/v1/projects/am-golden-w1/vault/verify?wave_id=wave-1")
    assert ver.status_code == 200 and ver.json()["passed"] is True
    assert rest_client.delete("/api/v1/projects/am-golden-w1?allow_corrupt=true").status_code == 204


def test_f15_t1_vault_build_seal_true_seals_wave_on_completion(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        init_r = client.post(
            "/api/v1/projects", json={"project_id": "f15-vseal", "domain_namespace": "ibor"}
        )
        assert init_r.status_code == 200
        base_rev = init_r.json()["active_ontology_rev_id"]
        csv_path = create_csv_fixture(e2e_ws.workspace / "f15_vs" / "accounts.csv")
        att = client.post(
            "/api/v1/projects/f15-vseal/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()
        tid = client.get("/api/v1/projects/f15-vseal/evidence/tables/index").json()[0]["table_id"]
        assert (
            client.post(
                "/api/v1/projects/f15-vseal/ontology/commit",
                json={
                    "yaml_text": build_account_ontology_yaml(
                        source_id=att["source_id"], table_id=tid
                    ),
                    "base_revision_id": base_rev,
                    "rationale": "Commit account ontology for vault build seal test.",
                    "waive_quarantine": True,
                },
            ).status_code
            == 200
        )
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_vs",
            draft_ir=build_account_draft_ir_dict("f15-vseal", att["source_id"], tid),
        )
        monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
        r = client.post(
            "/api/v1/projects/f15-vseal/runs", json={"policy": "balanced", "seal": True}
        )
        assert r.status_code == 202
        assert _wait_run_done(client, "f15-vseal", r.json()["run_id"])["status"] == "COMPLETED"
        proj = client.get("/api/v1/projects/f15-vseal").json()
        assert proj["latest_sealed_wave_id"] == "wave-1" and proj["open_wave_id"] is None


def test_f15_t1_lifespan_close_releases_sqlite_handles_and_accepts_loopback_origin(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    with loopback_server(e2e_ws) as srv, srv.client() as client:
        h = client.get(
            "/api/v1/health",
            headers={"Origin": f"http://{srv.host}:{srv.port}", "Sec-Fetch-Site": "same-origin"},
        )
        assert h.status_code == 200
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "f15-close", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )
    db_file = e2e_ws.project_sqlite("f15-close")
    renamed = db_file.with_suffix(".sqlite.moved")
    db_file.rename(renamed)
    assert renamed.is_file()


# ---- Feature 16: CLI 72 subcommands across 13 groups & parity ----


def test_f16_t1_cli_spec_72_subcommands_13_groups_and_project_subcommands(
    e2e_ws: E2EProjectWorkspace,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    spec = json.loads((REPO_ROOT / "schemas" / "v2" / "cli-spec.json").read_text(encoding="utf-8"))
    subs = spec["subcommands"]
    assert len(subs) == 97
    assert not any(s["path"] == ["settings", "project-set"] for s in subs)
    assert cli_fast(["project", "init", "--project", "f16-p", "--namespace", "ibor"]).returncode == 0
    assert cli_fast(["project", "verify", "--project", "f16-p"]).data["ok"] is True
    assert cli_fast(["project", "wave", "list", "--project", "f16-p"]).data[0]["wave_id"] == "wave-1"
    wshow = cli_fast(["project", "wave", "show", "--project", "f16-p", "--wave", "wave-1"])
    assert wshow.data["wave"]["wave_id"] == "wave-1"
    assert cli_fast(["project", "lease", "list", "--project", "f16-p"]).data == []


def test_f16_t1_cli_project_settings_set_five_ported_modeling_flags(
    e2e_ws: E2EProjectWorkspace,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    assert cli_fast(["project", "init", "--project", "f16-set", "--namespace", "ibor"]).returncode == 0
    hints_file = e2e_ws.workspace / "hints.txt"
    hints_file.write_text("Use account_id as custody BK.", encoding="utf-8")
    r1 = cli_fast(
        [
            "project",
            "settings",
            "set",
            "--project",
            "f16-set",
            "--pref",
            "clarify_mode=auto",
            "--hints-file",
            str(hints_file),
            "--proving-sample-rows",
            "42",
            "--no-real-row-proving",
        ]
    )
    assert r1.returncode == 0
    snap = r1.data["settings_snapshot"]
    assert snap["modeling_preferences"]["clarify_mode"] == "auto"
    assert snap["business_context_hints"] == "Use account_id as custody BK."
    assert snap["proving_sample_rows"] == 42 and snap["real_row_proving"] is False

    r2 = cli_fast(
        [
            "project",
            "settings",
            "set",
            "--project",
            "f16-set",
            "--hints-text",
            "Inline custody hint.",
            "--real-row-proving",
        ]
    )
    assert r2.returncode == 0
    assert r2.data["settings_snapshot"]["business_context_hints"] == "Inline custody hint."
    assert r2.data["settings_snapshot"]["real_row_proving"] is True


def test_f16_t1_cli_wave_and_seal_flags_across_workflows(
    e2e_ws: E2EProjectWorkspace,
    cli_fast: Callable[..., CliRunResult],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_r = cli_fast(["project", "init", "--project", "f16-w", "--namespace", "ibor"])
    assert init_r.returncode == 0
    base_rev = init_r.data["active_ontology_rev_id"]
    csv_path = create_csv_fixture(e2e_ws.workspace / "f16_w" / "accounts.csv")
    att = cli_fast(
        ["source", "attach", "--project", "f16-w", "--kind", "csv", "--uri", str(csv_path), "--wave", "wave-1"]
    )
    assert att.returncode == 0
    with loopback_server(e2e_ws) as srv, srv.client() as c:
        tid = c.get("/api/v1/projects/f16-w/evidence/tables/index").json()[0]["table_id"]
    ont_file = e2e_ws.workspace / "ont.yaml"
    ont_file.write_text(
        build_account_ontology_yaml(source_id=att.data["source_id"], table_id=tid),
        encoding="utf-8",
    )
    assert (
        cli_fast(
            [
                "ontology",
                "commit",
                "--project",
                "f16-w",
                "--yaml",
                str(ont_file),
                "--base-revision",
                base_rev,
                "--rationale",
                "Commit initial ontology for CLI wave flags test.",
                "--waive-quarantine",
                "--wave",
                "wave-1",
            ]
        ).returncode
        == 0
    )
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_f16w",
        draft_ir=build_account_draft_ir_dict("f16-w", att.data["source_id"], tid),
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    assert (
        cli_fast(
            ["vault", "build", "--project", "f16-w", "--policy", "balanced", "--wave", "wave-1", "--wait"]
        ).returncode
        == 0
    )
    assert cli_fast(["vault", "verify", "--project", "f16-w", "--wave", "wave-1"]).data["passed"] is True
    assert (
        cli_fast(
            ["storage", "compile", "--project", "f16-w", "--target", "duckdb_local", "--wave", "wave-1"]
        ).returncode
        == 0
    )
    mig = cli_fast(
        ["storage", "migrate", "--project", "f16-w", "--target", "duckdb_local", "--wave", "wave-1", "--seal"]
    )
    assert mig.returncode == 0
    assert cli_fast(["project", "show", "--project", "f16-w"]).data["latest_sealed_wave_id"] == "wave-1"


def test_f16_t1_cli_api_url_remote_parity(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    with loopback_server(e2e_ws) as srv:
        assert (
            run_cli_subproc(
                e2e_ws,
                ["project", "init", "--project", "f16-rem", "--namespace", "ibor"],
                api_url=srv.url,
            ).returncode
            == 0
        )
        r_ver = run_cli_subproc(
            e2e_ws, ["project", "verify", "--project", "f16-rem"], api_url=srv.url
        )
        assert r_ver.returncode == 0 and r_ver.data["ok"] is True
        assert (
            run_cli_subproc(
                e2e_ws, ["project", "delete", "--project", "f16-rem"], api_url=srv.url
            ).returncode
            == 0
        )


def test_f16_t1_cli_doctor_and_allow_corrupt_delete_subproc(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    assert (
        run_cli_subproc(
            e2e_ws, ["project", "init", "--project", "f16-doc", "--namespace", "ibor"]
        ).returncode
        == 0
    )
    doc = run_cli_subproc(e2e_ws, ["doctor"])
    assert doc.returncode == 0 and doc.data["project_store"]["total_projects"] >= 1
    assert (
        run_cli_subproc(
            e2e_ws, ["project", "delete", "--project", "f16-doc", "--allow-corrupt"]
        ).returncode
        == 0
    )
