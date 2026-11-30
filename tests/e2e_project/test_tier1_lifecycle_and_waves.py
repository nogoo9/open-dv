"""Opaque-box Tier 1 tests for Features 1-4 (Lifecycle, Settings, Diagnostics, Recovery)."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    open_rest_client,
    write_fake_agy_bin,
)


def _ok(cli: Any, cmd: str, *extra: str) -> Any:
    r = cli([*cmd.split(), *extra])
    assert r.returncode == 0, r.stderr or r.stdout
    return r.data


def _get(ws: Any, path: str) -> Any:
    with open_rest_client(ws) as c:
        return c.get(path)


def _init(c: Any, pid: str, *, ns: str = "ibor", yaml_txt: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"project_id": pid, "domain_namespace": ns}
    if yaml_txt is not None:
        body.update({"baseline_content": yaml_txt, "baseline_format": "yaml"})
    r = c.post("/api/v1/projects", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _csv(c: Any, pid: str, p: Path) -> dict[str, Any]:
    r = c.post(f"/api/v1/projects/{pid}/sources", json={"kind": "csv", "uri_or_filename": str(p)})
    assert r.status_code == 200, r.text
    return r.json()


# ---- F1: project init, list, show & ?mode=ro read safety ----


def test_f1_t1_01_init_wave1_open(
    e2e_ws: Any, cli_subproc: Any
) -> None:
    """Init creates per-project SQLite WAL with wave-1 OPEN."""
    res = cli_subproc(["project", "init", "--project", "alpha-p", "--namespace", "ibor"])
    assert res.returncode == 0 and res.envelope is not None and res.envelope.ok
    d = res.data
    assert (d["project_id"], d["domain_namespace"], d["open_wave_id"]) == ("alpha-p", "ibor", "wave-1")
    assert d["latest_sealed_wave_id"] is None and d["active_vault_ir_rev_id"] is None
    assert e2e_ws.project_sqlite("alpha-p").is_file() and not (e2e_ws.opendv_home / "project.sqlite").exists()


def test_f1_t1_02_init_baseline_and_starter_pack(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Init supports --baseline YAML and starter_pack_id."""
    yp = e2e_ws.workspace / "base.yaml"
    yp.write_text(build_account_ontology_yaml(version="1.0.0"), encoding="utf-8")
    assert _ok(cli_fast, "project init --project base-p --namespace ibor --baseline", str(yp))["active_ontology_rev_id"]
    with open_rest_client(e2e_ws) as c:
        assert c.get("/api/v1/projects/base-p/ontology").json()["ontology"]["ontology_version"] == "1.0.0"
        p = c.get("/api/v1/starter-packs").json()[0]
        r = c.post("/api/v1/projects", json={"project_id": "pack-p", "domain_namespace": p["domain_namespace"], "starter_pack_id": p["pack_id"]})
        assert r.status_code == 200 and r.json()["open_wave_id"] == "wave-1" and r.json()["active_ontology_rev_id"]


def test_f1_t1_03_list_skips_dot_and_corrupt(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """List skips dot, trash, and corrupt dirs."""
    with open_rest_client(e2e_ws) as c:
        _init(c, "p-a")
        _init(c, "p-b", ns="custody")
    root = e2e_ws.opendv_home / "projects"
    for d in (".hidden", ".trash-abc", "p-bad"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "p-bad" / "project.sqlite").write_bytes(b"corrupt")
    assert {i["project_id"] for i in _ok(cli_fast, "project list")} == {"p-a", "p-b"}


def test_f1_t1_04_show_ro_safety_and_wal_recovery(
    e2e_ws: Any, cli_subproc: Any
) -> None:
    """RO reads never create missing DBs, never mutate SQLite bytes, and recover WAL."""
    assert cli_subproc(["project", "show", "--project", "absent-p"]).returncode == 3
    assert not e2e_ws.project_dir("absent-p").exists() and not e2e_ws.runtime_sqlite().exists()
    _ok(cli_subproc, "project init --project ro-p --namespace ibor")
    db = e2e_ws.project_sqlite("ro-p")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = db.read_bytes()
    _ok(cli_subproc, "project show --project ro-p")
    assert db.read_bytes() == before
    wal = Path(f"{db}-wal")
    assert not wal.exists() or wal.stat().st_size == 0

    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE projects SET domain_namespace = 'recovered_ns' WHERE project_id = 'ro-p'")
        conn.execute("COMMIT")
    Path(f"{db}-shm").unlink(missing_ok=True)
    assert _ok(cli_subproc, "project show --project ro-p")["domain_namespace"] == "recovered_ns"


def test_f1_t1_05_show_source_and_table_counts(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Show reports source_count, table_count, and has_active_lease."""
    cp = create_csv_fixture(e2e_ws.workspace / "acct.csv")
    with open_rest_client(e2e_ws) as c:
        _init(c, "cnt-p")
        _csv(c, "cnt-p", cp)
        rs = c.get("/api/v1/projects/cnt-p").json()
    cs = _ok(cli_fast, "project show --project cnt-p")
    assert (rs["source_count"], rs["table_count"], rs["has_active_lease"]) == (1, 1, False)
    assert (cs["source_count"], cs["table_count"], cs["has_active_lease"]) == (1, 1, False)


# ---- F2: project settings set ----


def test_f2_t1_01_settings_modeling_flags(cli_subproc: Any) -> None:
    """Set --pref, --hints-text, --proving-sample-rows, --no-real-row-proving."""
    _ok(cli_subproc, "project init --project s-p --namespace ibor")
    s = _ok(
        cli_subproc,
        "project settings set --project s-p --pref low_cardinality_strategy=keep_in_satellite "
        "--pref max_survey_questions=8 --hints-text ISO-17442 --proving-sample-rows 350 --no-real-row-proving",
    )["settings_snapshot"]
    assert s["modeling_preferences"]["low_cardinality_strategy"] == "keep_in_satellite"
    assert s["modeling_preferences"]["max_survey_questions"] == 8
    assert (s["business_context_hints"], s["proving_sample_rows"], s["real_row_proving"]) == ("ISO-17442", 350, False)


def test_f2_t1_02_settings_hints_file_and_real_row(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Load --hints-file and toggle --real-row-proving."""
    _ok(cli_fast, "project init --project h-p --namespace ibor")
    hp = e2e_ws.workspace / "hints.md"
    hp.write_text("Custody BK hint.\n", encoding="utf-8")
    _ok(cli_fast, "project settings set --project h-p --no-real-row-proving")
    s = _ok(cli_fast, "project settings set --project h-p --real-row-proving --hints-file", str(hp))["settings_snapshot"]
    assert "Custody BK" in s["business_context_hints"] and s["real_row_proving"] is True


def test_f2_t1_03_settings_execution_flags(cli_fast: Any) -> None:
    """Update execution flags and --model-override."""
    _ok(cli_fast, "project init --project ex-p --namespace ibor")
    s = _ok(
        cli_fast,
        "project settings set --project ex-p --harness-provider gemini --cegar-policy balanced "
        "--v7-critic-tier STANDARD_WORKER --dbt-sql-dialect snowflake --secret-precedence env_first "
        "--discovery-mode incremental_reverify --max-turns 15 --max-tokens 8192 --timeout-seconds 240 "
        "--model-override ship-vault=gemini-2.5-pro",
    )["settings_snapshot"]
    assert (s["harness_provider"], s["dbt_sql_dialect"], s["max_turns"]) == ("gemini", "snowflake", 15)
    assert s["model_overrides"] == {"ship-vault": "gemini-2.5-pro"}


def test_f2_t1_04_settings_clear_flags(cli_fast: Any) -> None:
    """--clear and --clear-model-override reset nullable fields."""
    _ok(cli_fast, "project init --project cl-p --namespace ibor")
    _ok(
        cli_fast,
        "project settings set --project cl-p --max-turns 10 --max-tokens 4096 --timeout-seconds 90 "
        "--model-override ship-vault=m1 --model-override dv-semantic-critic=m2",
    )
    r1 = _ok(cli_fast, "project settings set --project cl-p --clear max-turns --clear-model-override ship-vault")
    assert r1["settings_snapshot"]["max_turns"] is None
    assert r1["settings_snapshot"]["model_overrides"] == {"dv-semantic-critic": "m2"}
    r2 = _ok(cli_fast, "project settings set --project cl-p --clear all")
    assert r2["settings_snapshot"]["model_overrides"] == {} and r2["settings_snapshot"]["max_tokens"] is None


def test_f2_t1_05_settings_rest_cli_parity(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """REST PATCH/PUT parity with CLI settings show."""
    with open_rest_client(e2e_ws) as c:
        _init(c, "rs-p")
        snap = c.patch("/api/v1/projects/rs-p/settings", json={"dbt_sql_dialect": "postgres", "proving_sample_rows": 400}).json()["settings_snapshot"]
        snap["cegar_policy"], snap["v7_critic_tier"] = "strict", "FRONTIER_CRITIC"
        assert c.put("/api/v1/projects/rs-p/settings", json=snap).status_code == 200
    shown = _ok(cli_fast, "project settings show --project rs-p")
    assert shown["cegar_policy"] == "strict" and shown["dbt_sql_dialect"] == "postgres"


# ---- F3: project verify & doctor ----


def test_f3_t1_01_doctor_healthy_and_latency(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Doctor returns StoreDiagnostics quickly."""
    with open_rest_client(e2e_ws) as c:
        _init(c, "d1")
        _init(c, "d2")
        assert c.get("/api/v1/system/doctor").status_code == 200
        t0 = time.perf_counter()
        ps = c.get("/api/v1/system/doctor").json()["project_store"]
        assert (time.perf_counter() - t0) * 1000.0 < 250.0
        assert ps["backend"] == "sqlite" and ps["total_projects"] == 2
        assert ps["degraded_projects"] == [] and ps["active_leases"] == [] and not ps["obsolete_root_sqlite"]
    assert _ok(cli_fast, "doctor")["project_store"]["total_projects"] == 2


def test_f3_t1_02_verify_healthy(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Verify passes on healthy SQLite, JCS digests, and attachments."""
    cp = create_csv_fixture(e2e_ws.workspace / "verify.csv")
    with open_rest_client(e2e_ws) as c:
        _init(c, "v-ok", yaml_txt=build_account_ontology_yaml())
        _csv(c, "v-ok", cp)
        rep = c.post("/api/v1/projects/v-ok/verify").json()
        assert rep["ok"] and rep["integrity_ok"] and rep["errors"] == []
    assert _ok(cli_fast, "project verify --project v-ok")["ok"] is True


def test_f3_t1_03_doctor_degraded_and_leftovers(e2e_ws: Any) -> None:
    """Doctor flags corrupt dirs and leftover .trash-/.staging-/.backup-replace-."""
    with open_rest_client(e2e_ws) as c:
        _init(c, "ok-p")
    root = e2e_ws.opendv_home / "projects"
    for d in ("bad-p", ".trash-1", ".staging-2", ".backup-replace-3"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "bad-p" / "project.sqlite").write_bytes(b"corrupt")
    with open_rest_client(e2e_ws) as c:
        diag = c.get("/api/v1/system/doctor").json()["project_store"]
        assert [x["project_id"] for x in diag["degraded_projects"]] == ["bad-p"]
        assert ".trash-1" in diag["leftover_trash_dirs"] and ".staging-2" in diag["leftover_staging_dirs"]
        assert ".backup-replace-3" in diag["leftover_backup_dirs"]


def test_f3_t1_04_doctor_obsolete_root_sqlite(e2e_ws: Any) -> None:
    """Doctor flags obsolete .opendv/project.sqlite."""
    e2e_ws.opendv_home.mkdir(parents=True, exist_ok=True)
    (e2e_ws.opendv_home / "project.sqlite").write_bytes(b"legacy")
    assert _get(e2e_ws, "/api/v1/system/doctor").json()["project_store"]["obsolete_root_sqlite"] is True


def test_f3_t1_05_doctor_active_leases(
    e2e_ws: Any, monkeypatch: Any
) -> None:
    """Doctor reports active_job_lease while a run holds a lease."""
    cp = create_csv_fixture(e2e_ws.workspace / "lease.csv")
    sig, barrier = e2e_ws.root / "sig.txt", e2e_ws.root / "bar.txt"
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_l", draft_ir=build_account_draft_ir_dict("ld", "s1", "t1"),
        signal_started_file=sig, barrier_file=barrier,
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    with open_rest_client(e2e_ws) as c:
        _init(c, "ld", yaml_txt=build_account_ontology_yaml())
        _csv(c, "ld", cp)
        rid = c.post("/api/v1/projects/ld/runs", json={"policy": "fast"}).json()["run_id"]
        dl = time.monotonic() + 15.0
        while not sig.exists() and time.monotonic() < dl:
            time.sleep(0.05)
        assert sig.exists()
        leases = c.get("/api/v1/system/doctor").json()["project_store"]["active_leases"]
        assert any(x["project_id"] == "ld" and x["lease_kind"] == "active_job_lease" for x in leases)
        barrier.write_text("go", encoding="utf-8")
        end_dl = time.monotonic() + 20.0
        while time.monotonic() < end_dl:
            if c.get(f"/api/v1/projects/ld/runs/{rid}").json()["status"] in ("COMPLETED", "FAILED"):
                break
            time.sleep(0.05)


# ---- F4: Corrupt-safe delete, tombstone resume, salt cleanup, >1h sweep ----


def test_f4_t1_01_delete_healthy_cleans_dirs(
    e2e_ws: Any, cli_subproc: Any
) -> None:
    """Healthy delete removes durable and .runtime/projects/<id>/ dirs."""
    _ok(cli_subproc, "project init --project d-ok --namespace ibor")
    rt = e2e_ws.runtime_project_dir("d-ok")
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "t.txt").write_text("v", encoding="utf-8")
    _ok(cli_subproc, "project delete --project d-ok")
    assert not e2e_ws.project_dir("d-ok").exists() and not rt.exists()
    assert cli_subproc(["project", "show", "--project", "d-ok"]).returncode == 3


def test_f4_t1_02_delete_allow_corrupt(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """delete --allow-corrupt quarantines corrupt and missing-sqlite dirs."""
    _ok(cli_fast, "project init --project d-bad --namespace ibor")
    e2e_ws.project_sqlite("d-bad").write_bytes(b"corrupted-123456")
    _ok(cli_fast, "project delete --project d-bad --allow-corrupt")
    assert not e2e_ws.project_dir("d-bad").exists()

    gd = e2e_ws.project_dir("ghost-p")
    gd.mkdir(parents=True, exist_ok=True)
    (gd / "orphan.txt").write_text("x", encoding="utf-8")
    with open_rest_client(e2e_ws) as c:
        assert c.delete("/api/v1/projects/ghost-p", params={"allow_corrupt": "true"}).status_code == 204
    assert not gd.exists()


def test_f4_t1_03_tombstone_resume(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Tombstoned project is hidden and resumes delete."""
    _ok(cli_fast, "project init --project tomb-p --namespace ibor")
    with closing(sqlite3.connect(e2e_ws.project_sqlite("tomb-p"))) as conn:
        conn.execute("UPDATE projects SET deleting_at = '2026-01-01T00:00:00Z'")
        conn.commit()
    assert _get(e2e_ws, "/api/v1/projects/tomb-p").status_code == 404
    assert all(p["project_id"] != "tomb-p" for p in _get(e2e_ws, "/api/v1/projects").json())
    _ok(cli_fast, "project delete --project tomb-p")
    assert not e2e_ws.project_dir("tomb-p").exists()


def test_f4_t1_04_startup_sweep_aged_vs_fresh(e2e_ws: Any) -> None:
    """Startup sweep deletes >1h temp dirs while keeping <1h dirs."""
    pr, sr = e2e_ws.opendv_home / "projects", e2e_ws.state_dir / "parse_spill"
    aged = [pr / ".trash-old", pr / ".staging-old", pr / ".backup-replace-old", sr / "old"]
    fresh = [pr / ".trash-new", pr / ".staging-new", pr / ".backup-replace-new", sr / "new"]
    old_ts = time.time() - 7200.0
    for d in aged:
        d.mkdir(parents=True, exist_ok=True)
        (d / "m.txt").write_text("old", encoding="utf-8")
        os.utime(d / "m.txt", (old_ts, old_ts))
        os.utime(d, (old_ts, old_ts))
    for d in fresh:
        d.mkdir(parents=True, exist_ok=True)
        (d / "m.txt").write_text("new", encoding="utf-8")
    assert _get(e2e_ws, "/api/v1/health").status_code == 200
    assert all(not d.exists() for d in aged) and all(d.exists() for d in fresh)


def test_f4_t1_05_proving_salt_cleanup(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Delete removes PROVING_SALT_<id> from secret store."""
    _ok(cli_fast, "settings set --secret-backend user_state_file")
    cp = create_csv_fixture(e2e_ws.workspace / "salt.csv")
    with open_rest_client(e2e_ws) as c:
        _init(c, "salt-p", yaml_txt=build_account_ontology_yaml())
        src = _csv(c, "salt-p", cp)
        tid = c.get("/api/v1/projects/salt-p/evidence/tables/index").json()[0]["table_id"]
    agy = write_fake_agy_bin(e2e_ws.root / "agy_s", draft_ir=build_account_draft_ir_dict("salt-p", src["source_id"], tid))
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    _ok(cli_fast, "vault build --project salt-p --policy fast --wait")
    assert _ok(cli_fast, "secrets list --keys PROVING_SALT_salt-p")[0]["present"] is True
    _ok(cli_fast, "project delete --project salt-p")
    assert _ok(cli_fast, "secrets list --keys PROVING_SALT_salt-p")[0]["present"] is False
