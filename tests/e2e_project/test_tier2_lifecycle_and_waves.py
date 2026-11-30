"""Opaque-box Tier 2 boundary/error tests for Features 1-3 (Lifecycle, Settings, Doctor)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from typing import Any

import pytest

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    CliRunResult,
    build_account_ontology_yaml,
    create_digital_pdf,
    open_rest_client,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _init_rest(client: Any, pid: str, *, baseline_yaml: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"project_id": pid, "domain_namespace": "ibor"}
    if baseline_yaml is not None:
        body["baseline_content"] = baseline_yaml
        body["baseline_format"] = "yaml"
    r = client.post("/api/v1/projects", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---- F1 Tier 2: Boundaries & Errors ----


def test_f1_t2_01_duplicate_project_id_conflict_409(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """Duplicate project init fails 409 PROJECT_ID_CONFLICT (CLI exit 4)."""
    assert cli_fast(["project", "init", "--project", "dup-p", "--namespace", "ibor"]).returncode == 0
    dup_cli = cli_fast(["project", "init", "--project", "dup-p", "--namespace", "ibor"])
    assert dup_cli.returncode == 4 and dup_cli.error_code == "PROJECT_ID_CONFLICT"
    with open_rest_client(e2e_ws) as c:
        r = c.post("/api/v1/projects", json={"project_id": "dup-p", "domain_namespace": "ibor"})
        assert r.status_code == 409 and r.json()["error_code"] == "PROJECT_ID_CONFLICT"


def test_f1_t2_02_show_missing_project_404(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """Showing a nonexistent project fails 404 RESOURCE_NOT_FOUND (CLI exit 3)."""
    res = cli_fast(["project", "show", "--project", "missing-proj"])
    assert res.returncode == 3 and res.error_code == "RESOURCE_NOT_FOUND"
    with open_rest_client(e2e_ws) as c:
        r = c.get("/api/v1/projects/missing-proj")
        assert r.status_code == 404 and r.json()["error_code"] == "RESOURCE_NOT_FOUND"


@pytest.mark.parametrize(
    "bad_id",
    ["Bad_Upper", "-leading", "import", "con", "nul", "a" * 65, "has space"],
)
def test_f1_t2_03_invalid_project_id_syntax_rejected(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult], bad_id: str
) -> None:
    """Invalid/reserved project_id syntax fails 400 SYNTAX_INVALID_ARGUMENT (CLI exit 2)."""
    res = cli_fast(["project", "init", "--project", bad_id, "--namespace", "ibor"])
    assert res.returncode == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"
    with open_rest_client(e2e_ws) as c:
        r = c.post("/api/v1/projects", json={"project_id": bad_id, "domain_namespace": "ibor"})
        assert r.status_code == 400 and r.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"


@pytest.mark.parametrize("bad_ns", ["1bad", "Bad-Ns", "", "ns with space"])
def test_f1_t2_04_invalid_domain_namespace_syntax_rejected(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult], bad_ns: str
) -> None:
    """Invalid domain_namespace fails 400 SYNTAX_INVALID_ARGUMENT (CLI exit 2)."""
    res = cli_fast(["project", "init", "--project", "ns-p", "--namespace", bad_ns])
    assert res.returncode == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"
    with open_rest_client(e2e_ws) as c:
        r = c.post("/api/v1/projects", json={"project_id": "ns-p", "domain_namespace": bad_ns})
        assert r.status_code == 400 and r.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"


def test_f1_t2_05_show_corrupt_sqlite_fails_while_list_skips(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """show on corrupt project.sqlite fails explicitly while list skips the corrupt dir."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "good-p")
        _init_rest(c, "bad-p")
    e2e_ws.project_sqlite("bad-p").write_bytes(b"NOT_A_SQLITE_DB")

    show_bad = cli_fast(["project", "show", "--project", "bad-p"])
    assert show_bad.returncode == CliExitCode.EXECUTION_ERROR
    assert show_bad.error_code == ErrorCode.INTERNAL_SERVER_ERROR
    with open_rest_client(e2e_ws) as c:
        bad_r = c.get("/api/v1/projects/bad-p")
        assert bad_r.status_code == 500
        assert bad_r.json()["error_code"] == ErrorCode.INTERNAL_SERVER_ERROR
        ids = [p["project_id"] for p in c.get("/api/v1/projects").json()]
        assert ids == ["good-p"]


def test_f1_t2_06_init_missing_baseline_file_fails_exit_3(
    cli_fast: Callable[..., CliRunResult],
) -> None:
    """init with missing --baseline path fails exit 3 RESOURCE_NOT_FOUND."""
    res = cli_fast(["project", "init", "--project", "miss-b", "--namespace", "ibor", "--baseline", "nope.yaml"])
    assert res.returncode == 3 and res.error_code == "RESOURCE_NOT_FOUND"


# ---- F2 Tier 2: Settings Boundaries & Retired Command ----


def test_f2_t2_01_retired_settings_project_set_fails_exit_2(
    cli_subproc: Callable[..., CliRunResult],
) -> None:
    """Retired `opendv settings project-set` fails with exit code 2."""
    res = cli_subproc(["settings", "project-set", "--project", "any", "--hints-text", "x"], expect_json=False)
    assert res.returncode == 2


def test_f2_t2_02_missing_hints_file_fails_exit_3(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """project settings set with missing --hints-file fails exit 3 RESOURCE_NOT_FOUND."""
    assert cli_fast(["project", "init", "--project", "hm-p", "--namespace", "ibor"]).returncode == 0
    res = cli_fast(["project", "settings", "set", "--project", "hm-p", "--hints-file", "missing_hints.md"])
    assert res.returncode == 3 and res.error_code == "RESOURCE_NOT_FOUND"


def test_f2_t2_03_empty_patch_and_no_flags_rejected(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """Empty PATCH body and CLI settings set with zero flags both fail validation."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "ep-p")
        assert c.patch("/api/v1/projects/ep-p/settings", json={}).status_code == 400
        assert c.patch("/api/v1/projects/ep-p/settings", json={"model_overrides": {}}).status_code == 400
    res = cli_fast(["project", "settings", "set", "--project", "ep-p"])
    assert res.returncode == 2 and res.error_code == "SYNTAX_INVALID_ARGUMENT"


def test_f2_t2_04_invalid_proving_rows_and_unknown_pref_rejected(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """Out-of-bounds --proving-sample-rows and unknown --pref fail exit 2."""
    assert cli_fast(["project", "init", "--project", "inv-s", "--namespace", "ibor"]).returncode == 0
    for args in (
        ["--proving-sample-rows", "0"],
        ["--proving-sample-rows", "5001"],
        ["--pref", "nonexistent_pref=true"],
        ["--pref", "missing_equals"],
    ):
        r = cli_fast(["project", "settings", "set", "--project", "inv-s", *args])
        assert r.returncode == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def test_f2_t2_05_conflicting_hints_clear_and_strict_tier_rejected(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """Conflicting --hints-file/--hints-text, --clear/--max-turns, and strict+STANDARD_WORKER fail."""
    assert cli_fast(["project", "init", "--project", "conf-s", "--namespace", "ibor"]).returncode == 0
    hp = e2e_ws.workspace / "h.md"
    hp.write_text("hi", encoding="utf-8")
    for args in (
        ["--hints-file", str(hp), "--hints-text", "hi"],
        ["--max-turns", "5", "--clear", "max-turns"],
        ["--cegar-policy", "strict", "--v7-critic-tier", "STANDARD_WORKER"],
    ):
        r = cli_fast(["project", "settings", "set", "--project", "conf-s", *args])
        assert r.returncode == 2 and r.error_code == "SYNTAX_INVALID_ARGUMENT"


def test_f2_t2_06_extra_forbid_and_null_non_nullable_patch_rejected(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """PATCH /settings rejects unknown fields (extra='forbid') and null non-nullable fields."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "ex-p")
        r1 = c.patch("/api/v1/projects/ex-p/settings", json={"bogus_key": 123})
        assert r1.status_code == 400 and r1.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"
        r2 = c.patch("/api/v1/projects/ex-p/settings", json={"cegar_policy": None})
        assert r2.status_code == 400 and r2.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"


# ---- F3 Tier 2: verify & doctor failure modes ----


def test_f3_t2_01_verify_missing_project_404(
    e2e_ws: E2EProjectWorkspace, cli_fast: Callable[..., CliRunResult]
) -> None:
    """verify on nonexistent project fails 404 RESOURCE_NOT_FOUND (CLI exit 3)."""
    assert cli_fast(["project", "verify", "--project", "no-such"]).returncode == 3
    with open_rest_client(e2e_ws) as c:
        r = c.post("/api/v1/projects/no-such/verify")
        assert r.status_code == 404 and r.json()["error_code"] == "RESOURCE_NOT_FOUND"


def test_f3_t2_02_verify_detects_tampered_jcs_payload(e2e_ws: E2EProjectWorkspace) -> None:
    """verify returns ok=False when an artifact payload_json is tampered without updating content_sha256."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "tamper-jcs", baseline_yaml=build_account_ontology_yaml(version="1.0.0"))
    with closing(sqlite3.connect(e2e_ws.project_sqlite("tamper-jcs"))) as conn:
        conn.execute(
            "UPDATE artifacts SET payload_json = '{\"tampered\":true}' WHERE kind = 'core.ontology'"
        )
        conn.commit()
    with open_rest_client(e2e_ws) as c:
        rep = c.post("/api/v1/projects/tamper-jcs/verify").json()
        assert rep["ok"] is False and rep["integrity_ok"] is True and len(rep["errors"]) >= 1


def test_f3_t2_03_verify_detects_tampered_and_missing_attachment(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """verify returns ok=False when a source attachment binary is modified or deleted."""
    pdf_path = create_digital_pdf(e2e_ws.workspace / "doc.pdf")
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "tamper-att")
        r = c.post(
            "/api/v1/projects/tamper-att/sources",
            json={"kind": "pdf", "uri_or_filename": str(pdf_path)},
        )
        assert r.status_code == 200, r.text

    att_files = list((e2e_ws.project_dir("tamper-att") / "sources").rglob("*.pdf"))
    assert len(att_files) == 1
    att_files[0].write_bytes(b"TAMPERED-PDF-BYTES")

    with open_rest_client(e2e_ws) as c:
        rep1 = c.post("/api/v1/projects/tamper-att/verify").json()
        assert rep1["ok"] is False and len(rep1["errors"]) >= 1

    att_files[0].unlink()
    with open_rest_client(e2e_ws) as c:
        rep2 = c.post("/api/v1/projects/tamper-att/verify").json()
        assert rep2["ok"] is False and len(rep2["errors"]) >= 1


def test_f3_t2_04_verify_detects_corrupt_sqlite_header(e2e_ws: E2EProjectWorkspace) -> None:
    """verify on corrupted project.sqlite header fails explicitly with INTERNAL_SERVER_ERROR."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "ver-bad")
    e2e_ws.project_sqlite("ver-bad").write_bytes(b"corrupt-sqlite-header-bytes")
    with open_rest_client(e2e_ws) as c:
        r = c.post("/api/v1/projects/ver-bad/verify")
        assert r.status_code == 500 and r.json()["error_code"] == "INTERNAL_SERVER_ERROR"
        diag = c.get("/api/v1/system/doctor").json()["project_store"]
        assert any(d["project_id"] == "ver-bad" for d in diag["degraded_projects"])


def test_f3_t2_05_doctor_aggregates_anomalies_while_serving_healthy(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """doctor aggregates degraded projects, leftovers, and obsolete root sqlite cleanly."""
    with open_rest_client(e2e_ws) as c:
        _init_rest(c, "ok-1")
    e2e_ws.opendv_home.mkdir(parents=True, exist_ok=True)
    (e2e_ws.opendv_home / "project.sqlite").write_bytes(b"old")
    pr = e2e_ws.opendv_home / "projects"
    (pr / "bad-a").mkdir(parents=True, exist_ok=True)
    (pr / "bad-a" / "project.sqlite").write_bytes(b"corrupt")
    (pr / ".trash-t1").mkdir(exist_ok=True)

    with open_rest_client(e2e_ws) as c:
        ps = c.get("/api/v1/system/doctor").json()["project_store"]
        assert ps["total_projects"] == 1
        assert len(ps["degraded_projects"]) == 1 and ps["degraded_projects"][0]["project_id"] == "bad-a"
        assert ps["obsolete_root_sqlite"] is True
        assert ".trash-t1" in ps["leftover_trash_dirs"]
