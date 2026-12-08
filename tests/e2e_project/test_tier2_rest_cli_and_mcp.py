"""Tier 2 opaque-box boundary/corner/error E2E tests for Features 15-16 (REST D18 & CLI)."""

from __future__ import annotations

import socket
from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from opendv.models.errors import CliExitCode, ErrorCode, ProblemDetails
from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    loopback_server,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import GOLDEN_BUNDLE_V2, E2EProjectWorkspace


# ---- Feature 15 Tier 2: REST error contracts, D18 loopback, 36 ErrorCodes ----


@pytest.mark.parametrize("policy", ["fast", "symbolic_only"])
def test_f15_t2_vault_build_seal_with_fast_or_symbolic_fails_upfront_422(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    policy: str,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": f"f15-{policy}", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    r = rest_client.post(
        f"/api/v1/projects/f15-{policy}/runs",
        json={"policy": policy, "seal": True},
    )
    assert r.status_code == 422
    assert r.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED
    assert r.json()["context"]["policy"] == policy


def test_f15_t2_extra_forbid_rejects_retired_active_wave_id_400(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    r_init = rest_client.post(
        "/api/v1/projects",
        json={"project_id": "f15-ext", "domain_namespace": "ibor", "active_wave_id": "wave-1"},
    )
    assert r_init.status_code == 400 and r_init.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT

    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f15-ext2", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    r_patch = rest_client.patch(
        "/api/v1/projects/f15-ext2/settings",
        json={"max_turns": 10, "active_wave_id": "wave-1"},
    )
    assert r_patch.status_code == 400 and r_patch.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT


@pytest.mark.parametrize(
    "bad_headers",
    [
        {"Host": "evil.example:8420"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"X-Forwarded-For": "203.0.113.5"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_f15_t2_d18_loopback_middleware_rejects_forbidden_headers_403(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    bad_headers: dict[str, str],
) -> None:
    r = rest_client.get("/api/v1/health", headers=bad_headers)
    assert r.status_code == 403
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["error_code"] == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN


def test_f15_t2_non_empty_post_without_json_content_type_returns_415(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    r = rest_client.post(
        "/api/v1/projects",
        content=b'{"project_id":"x","domain_namespace":"ibor"}',
        headers={"Content-Type": "text/plain"},
    )
    assert r.status_code == 415
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["error_code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE


def test_f15_t2_closed_36_error_codes_and_problem_details_schema(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert len(list(ErrorCode)) == 36
    assert ErrorCode.WAVE_SEALED == "WAVE_SEALED"
    assert ErrorCode.CAPABILITY_DENIED == "CAPABILITY_DENIED"
    r = rest_client.get("/api/v1/projects/nonexistent-p")
    assert r.status_code == 404
    pd = ProblemDetails.model_validate(r.json())
    assert pd.error_code == ErrorCode.RESOURCE_NOT_FOUND
    assert pd.type == "urn:opendv:error:resource-not-found"


def test_f15_t2_new_routes_return_404_on_missing_project_or_wave(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f15-404", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    for method, url in (
        ("GET", "/api/v1/projects/missing/waves"),
        ("GET", "/api/v1/projects/f15-404/waves/wave-999"),
        ("POST", "/api/v1/projects/missing/verify"),
        ("DELETE", "/api/v1/projects/missing/leases/active_job_lease:missing"),
    ):
        resp = rest_client.request(method, url)
        assert resp.status_code == 404 and resp.json()["error_code"] == ErrorCode.RESOURCE_NOT_FOUND
    # Leases list intentionally stays inspectable (200 []) even if project directory is absent/corrupt
    assert rest_client.get("/api/v1/projects/missing/leases").json() == []


# ---- Feature 16 Tier 2: CLI retired command, exit codes, invalid flags, remote errors ----


def test_f16_t2_retired_settings_project_set_fails_exit_2(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    res = run_cli_subproc(
        e2e_ws, ["settings", "project-set", "--project", "p1"], expect_json=False
    )
    assert res.returncode == CliExitCode.VALIDATION_ERROR


def test_f16_t2_cli_subprocess_exit_codes_0_2_3_4_5_40(
    e2e_ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exit 0
    assert run_cli_subproc(e2e_ws, ["doctor"]).returncode == CliExitCode.OK
    # Exit 3 (Not found)
    r3 = run_cli_subproc(e2e_ws, ["project", "show", "--project", "missing-proj"])
    assert r3.returncode == CliExitCode.NOT_FOUND and r3.error_code == ErrorCode.RESOURCE_NOT_FOUND
    # Exit 4 (Conflict: duplicate import fail)
    local_bundle = e2e_ws.workspace / GOLDEN_BUNDLE_V2.name
    local_bundle.write_bytes(GOLDEN_BUNDLE_V2.read_bytes())
    assert (
        run_cli_subproc(e2e_ws, ["project", "import", str(local_bundle)]).returncode
        == CliExitCode.OK
    )
    r4 = run_cli_subproc(e2e_ws, ["project", "import", str(local_bundle), "--conflict", "fail"])
    assert r4.returncode == CliExitCode.CONFLICT_OR_LOCKED and r4.error_code == ErrorCode.PROJECT_ID_CONFLICT
    # Exit 40 (Non-loopback serve without --allow-remote-unauthenticated)
    r40 = run_cli_subproc(e2e_ws, ["serve", "--host", "0.0.0.0"])
    assert r40.returncode == CliExitCode.REMOTE_BIND_UNAUTHENTICATED
    assert r40.error_code == ErrorCode.REMOTE_BIND_UNAUTHENTICATED

    # Exit 5 (HOLD_CHECKPOINTED on vault build)
    init_r = run_cli_subproc(e2e_ws, ["project", "init", "--project", "f16-hold", "--namespace", "ibor"])
    base_rev = init_r.data["active_ontology_rev_id"]
    csv_path = create_csv_fixture(e2e_ws.workspace / "f16_h" / "accounts.csv")
    att = run_cli_subproc(
        e2e_ws, ["source", "attach", "--project", "f16-hold", "--kind", "csv", "--uri", str(csv_path)]
    )
    with loopback_server(e2e_ws) as srv, srv.client() as c:
        tid = c.get("/api/v1/projects/f16-hold/evidence/tables/index").json()[0]["table_id"]
    ont_file = e2e_ws.workspace / "f16_h_ont.yaml"
    ont_file.write_text(
        build_account_ontology_yaml(source_id=att.data["source_id"], table_id=tid),
        encoding="utf-8",
    )
    run_cli_subproc(
        e2e_ws,
        [
            "ontology",
            "commit",
            "--project",
            "f16-hold",
            "--yaml",
            str(ont_file),
            "--base-revision",
            base_rev,
            "--rationale",
            "Commit ontology for hold exit code 5 check.",
            "--waive-quarantine",
        ],
    )
    hold_ir = build_account_draft_ir_dict(
        "f16-hold",
        att.data["source_id"],
        tid,
        hold_question={
            "question_id": "q_hold_1",
            "brk_code": "BRK-01",
            "title": "Confirm BK",
            "prompt": "Confirm account_id?",
            "options": [
                {
                    "option_id": "opt1",
                    "label": "Yes",
                    "description": "Use account_id",
                    "implications": "None",
                    "operator_hint": None,
                }
            ],
            "impact_summary": "Low",
        },
    )
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_f16hold",
        mode="horizon_hold",
        draft_ir=build_account_draft_ir_dict("f16-hold", att.data["source_id"], tid),
        hold_draft_ir=hold_ir,
    )
    r5 = run_cli_subproc(
        e2e_ws,
        ["vault", "build", "--project", "f16-hold", "--policy", "balanced", "--wait"],
        env_extra={"OPENDV_AGY_CLI_BIN": str(agy)},
    )
    assert r5.returncode == CliExitCode.HOLD_OR_UNCERTIFIED
    assert r5.error_code == ErrorCode.HOLD_CHECKPOINTED


def test_f16_t2_cli_project_settings_set_rejects_invalid_flags(
    e2e_ws: E2EProjectWorkspace,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    assert cli_fast(["project", "init", "--project", "f16-badset", "--namespace", "ibor"]).returncode == 0
    r_pref = cli_fast(
        ["project", "settings", "set", "--project", "f16-badset", "--pref", "missing_equals"]
    )
    assert r_pref.returncode == CliExitCode.VALIDATION_ERROR
    r_file = cli_fast(
        [
            "project",
            "settings",
            "set",
            "--project",
            "f16-badset",
            "--hints-file",
            str(e2e_ws.workspace / "no_such_hints.txt"),
        ]
    )
    assert r_file.returncode == CliExitCode.NOT_FOUND
    assert r_file.error_code == ErrorCode.RESOURCE_NOT_FOUND
    r_rows = cli_fast(
        ["project", "settings", "set", "--project", "f16-badset", "--proving-sample-rows", "0"]
    )
    assert r_rows.returncode == CliExitCode.VALIDATION_ERROR


def test_f16_t2_cli_api_url_unreachable_fails_cleanly(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]
    res = run_cli_subproc(
        e2e_ws,
        ["project", "list"],
        api_url=f"http://127.0.0.1:{unused_port}",
    )
    assert res.returncode == CliExitCode.EXECUTION_ERROR
    assert res.error_code == ErrorCode.EXTERNAL_MCP_GATEWAY_ERROR
    assert res.problem is not None
    assert res.problem.status == 502
    assert "Traceback" not in res.stdout and "Traceback" not in res.stderr

    res_plain = run_cli_subproc(
        e2e_ws,
        ["project", "list"],
        api_url=f"http://127.0.0.1:{unused_port}",
        expect_json=False,
    )
    assert res_plain.returncode == CliExitCode.EXECUTION_ERROR
    assert ErrorCode.EXTERNAL_MCP_GATEWAY_ERROR in res_plain.stderr
    assert "Traceback" not in res_plain.stdout and "Traceback" not in res_plain.stderr


def test_f16_t2_cli_delete_without_allow_corrupt_rejects_corrupt_db(
    e2e_ws: E2EProjectWorkspace,
    cli_fast: Callable[..., CliRunResult],
) -> None:
    assert cli_fast(["project", "init", "--project", "f16-cor", "--namespace", "ibor"]).returncode == 0
    e2e_ws.project_sqlite("f16-cor").write_bytes(b"NOT A VALID SQLITE FILE" * 64)
    r_fail = cli_fast(["project", "delete", "--project", "f16-cor"])
    assert r_fail.returncode == CliExitCode.EXECUTION_ERROR
    assert r_fail.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    r_ok = cli_fast(["project", "delete", "--project", "f16-cor", "--allow-corrupt"])
    assert r_ok.returncode == CliExitCode.OK
