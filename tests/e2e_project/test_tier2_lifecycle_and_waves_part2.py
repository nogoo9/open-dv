"""Opaque-box Tier 2 boundary/error tests for Features 5-8 (Waves, Drift, Sealing, Guards)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    create_csv_fixture,
    create_scanned_pdf,
    open_rest_client,
    write_fake_agy_bin,
)


def _ok(cli: Any, cmd: str, *extra: str) -> Any:
    r = cli([*cmd.split(), *extra])
    assert r.returncode == 0, r.stderr or r.stdout
    return r.data


def _err(cli: Any, code: int, err_code: str, cmd: str, *extra: str) -> Any:
    r = cli([*cmd.split(), *extra])
    assert r.returncode == code and r.error_code == err_code, f"{cmd} -> {r.returncode} {r.error_code}"
    return r


def _api(ws: Any, method: str, pid: str, sub: str, **kw: Any) -> Any:
    with open_rest_client(ws) as c:
        return getattr(c, method)(f"/api/v1/projects/{pid}{sub}", **kw)


def _agy(mp: Any, d: Path, ir: dict[str, Any], *, mode: str = "default") -> None:
    mp.setenv("OPENDV_AGY_CLI_BIN", str(write_fake_agy_bin(d, mode=mode, draft_ir=ir)))


def _draft(pid: str, s1: str, t1: str, *, wave: int = 1) -> dict[str, Any]:
    d = build_account_draft_ir_dict(pid, s1, t1, wave_number=wave)
    d["hubs"][0]["business_keys"][0]["bkcc_value"] = "GLOBAL"
    return d


def _cert(ws: Any, cli: Any, mp: Any, pid: str, *, policy: str = "balanced", pdf: bool = False, pages: str | None = None, seal: bool = False) -> dict[str, Any]:
    yp = ws.workspace / f"{pid}_ont.yaml"
    yp.write_text(build_account_ontology_yaml(), encoding="utf-8")
    _ok(cli, f"project init --project {pid} --namespace ibor --baseline", str(yp))
    cp = create_csv_fixture(ws.workspace / pid / "accounts.csv")
    with open_rest_client(ws) as c:
        src = c.post(f"/api/v1/projects/{pid}/sources", json={"kind": "csv", "uri_or_filename": str(cp)}).json()
        tid = c.get(f"/api/v1/projects/{pid}/evidence/tables/index").json()[0]["table_id"]
        psid = c.post(f"/api/v1/projects/{pid}/sources", json={"kind": "pdf", "uri_or_filename": str(create_scanned_pdf(ws.workspace / pid / "scan.pdf", num_pages=2))}).json()["source_id"] if pdf else None
    if pdf and pages and psid:
        _ok(cli, f"source approve-scan --project {pid} --doc {psid} --pages {pages} --rationale Consent")
    agy_dir = ws.root / f"agy_{pid}"
    _agy(mp, agy_dir, _draft(pid, src["source_id"], tid))
    _ok(cli, f"vault build --project {pid} --policy {policy} --wait" + (" --seal" if seal else ""))
    return {"source_id": src["source_id"], "table_id": tid, "pdf_id": psid, "csv_path": cp, "agy_dir": agy_dir}


# ---- F5 Tier 2 ----


def test_f5_t2_01_wave_missing_project_404(e2e_ws, cli_fast):
    """Missing project wave 404."""
    _err(cli_fast, 3, "RESOURCE_NOT_FOUND", "project wave list --project no-p")
    _err(cli_fast, 3, "RESOURCE_NOT_FOUND", "project wave show --project no-p --wave wave-1")
    assert _api(e2e_ws, "get", "no-p", "/waves").status_code == 404
    assert _api(e2e_ws, "get", "no-p", "/waves/wave-1").status_code == 404


def test_f5_t2_02_wave_show_missing_wave_404(e2e_ws, cli_fast):
    """Missing wave 404."""
    _ok(cli_fast, "project init --project w5-m --namespace ibor")
    _err(cli_fast, 3, "RESOURCE_NOT_FOUND", "project wave show --project w5-m --wave wave-99")
    assert _api(e2e_ws, "get", "w5-m", "/waves/wave-99").status_code == 404


def test_f5_t2_03_locked_in_wave_ignores_open_wave2(e2e_ws, cli_fast, monkeypatch):
    """OPEN wave-2 source has locked_in_wave=None."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w5-u", seal=True)
    s2 = _ok(cli_fast, "source attach --project w5-u --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "w5_u2.csv", rows=[["ACC-010", "U", "OPEN"]])))["source_id"]
    by_id = {s["source_id"]: s for s in _ok(cli_fast, "source list --project w5-u")}
    assert by_id[info["source_id"]]["locked_in_wave"] == "wave-1" and by_id[s2]["locked_in_wave"] is None


def test_f5_t2_04_wave_seal_missing_wave_404(cli_fast):
    """Seal missing wave 404."""
    _ok(cli_fast, "project init --project w5-sm --namespace ibor")
    _err(cli_fast, 3, "RESOURCE_NOT_FOUND", "project wave seal --project w5-sm --wave wave-99")


def test_f5_t2_05_wave_list_ordering_three_waves(e2e_ws, cli_fast, monkeypatch):
    """wave list ordering [1, 2, 3]."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w5-3w", seal=True)
    _agy(monkeypatch, info["agy_dir"], _draft("w5-3w", info["source_id"], info["table_id"], wave=2))
    _ok(cli_fast, "vault build --project w5-3w --policy balanced --seal --wait")
    _agy(monkeypatch, info["agy_dir"], _draft("w5-3w", info["source_id"], info["table_id"], wave=3))
    _ok(cli_fast, "vault build --project w5-3w --policy balanced --wait")
    assert [(w["wave_number"], w["status"]) for w in _ok(cli_fast, "project wave list --project w5-3w")] == [(1, "SEALED"), (2, "SEALED"), (3, "OPEN")]


# ---- F6 Tier 2 ----


def test_f6_t2_01_verify_before_build_404(e2e_ws, cli_fast):
    """vault verify before build 404."""
    _ok(cli_fast, "project init --project w6-nb --namespace ibor")
    _err(cli_fast, 3, "RESOURCE_NOT_FOUND", "vault verify --project w6-nb")
    assert _api(e2e_ws, "post", "w6-nb", "/vault/verify").status_code == 404


def test_f6_t2_02_verify_422_settings_drift(e2e_ws, cli_fast, monkeypatch):
    """Settings drift -> verify 422, GET IR 200."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w6-sd")
    _ok(cli_fast, "project settings set --project w6-sd --dbt-sql-dialect snowflake")
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "vault verify --project w6-sd")
    assert _api(e2e_ws, "post", "w6-sd", "/vault/verify").status_code == 422
    assert _api(e2e_ws, "get", "w6-sd", "/vault/ir").status_code == 200


def test_f6_t2_03_verify_422_scan_drift(e2e_ws, cli_fast, monkeypatch):
    """Scan drift -> verify 422."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w6-sc2", pdf=True, pages="1")
    _ok(cli_fast, f"source approve-scan --project w6-sc2 --doc {info['pdf_id']} --pages 2 --rationale Drift")
    r = _api(e2e_ws, "post", "w6-sc2", "/vault/verify")
    assert r.status_code == 422 and r.json()["error_code"] == "VERIFICATION_GATE_FAILED"


def test_f6_t2_04_attach_drift_invalidates_cert(e2e_ws, cli_fast, monkeypatch):
    """Attach drift invalidates verify/seal."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w6-sa")
    _ok(cli_fast, "source attach --project w6-sa --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "w6_extra.csv", rows=[["ACC-020", "X", "OPEN"]])))
    assert _api(e2e_ws, "post", "w6-sa", "/vault/verify").status_code == 422
    s = _api(e2e_ws, "post", "w6-sa", "/waves/wave-1/seal")
    assert s.status_code == 422 and s.json()["error_code"] == "VERIFICATION_GATE_FAILED"


def test_f6_t2_05_ont_commit_drift_invalidates_cert(e2e_ws, cli_fast, monkeypatch):
    """Ontology drift invalidates verify/seal."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w6-oc")
    rev = _ok(cli_fast, "project show --project w6-oc")["active_ontology_rev_id"]
    y2 = e2e_ws.workspace / "w6_oc.yaml"
    y2.write_text(
        build_account_ontology_yaml(
            version="1.1.0",
            extra_concept="Portfolio",
            source_id=info["source_id"],
            table_id=info["table_id"],
        ),
        encoding="utf-8",
    )
    _ok(cli_fast, f"ontology commit --project w6-oc --base-revision {rev} --waive-quarantine --yaml", str(y2), "--rationale", "Steward waived additive Portfolio for drift")
    assert _api(e2e_ws, "post", "w6-oc", "/vault/verify").status_code == 422
    s = _api(e2e_ws, "post", "w6-oc", "/waves/wave-1/seal")
    assert s.status_code == 422 and s.json()["error_code"] == "VERIFICATION_GATE_FAILED"


# ---- F7 Tier 2 ----


def test_f7_t2_01_build_seal_fast_rejected_upfront_422(e2e_ws, cli_fast):
    """seal=True + fast/symbolic_only rejected 422 upfront."""
    yp = e2e_ws.workspace / "f7_up.yaml"
    yp.write_text(build_account_ontology_yaml(), encoding="utf-8")
    _ok(cli_fast, "project init --project w7-up --namespace ibor --baseline", str(yp))
    _ok(cli_fast, "source attach --project w7-up --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "w7_up.csv")))
    for pol in ("fast", "symbolic_only"):
        r = _api(e2e_ws, "post", "w7-up", "/runs", json={"policy": pol, "seal": True})
        assert r.status_code == 422 and r.json()["error_code"] == "VERIFICATION_GATE_FAILED"
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "vault build --project w7-up --policy fast --seal")


def test_f7_t2_02_seal_blocks_certified_fast_422(e2e_ws, cli_fast, monkeypatch):
    """Sealing CERTIFIED_FAST fails 422."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-fast", policy="fast")
    assert _ok(cli_fast, "vault status --project w7-fast")["certification_status"] == "CERTIFIED_FAST"
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "project wave seal --project w7-fast")
    assert _ok(cli_fast, "project wave show --project w7-fast --wave wave-1")["wave"]["status"] == "OPEN"


def test_f7_t2_03_seal_blocks_uncertified_and_hold_422(e2e_ws, cli_fast, monkeypatch):
    """Seal blocks unbuilt and HOLD_CHECKPOINTED waves 422."""
    yp = e2e_ws.workspace / "w7_hold.yaml"
    yp.write_text(build_account_ontology_yaml(), encoding="utf-8")
    _ok(cli_fast, "project init --project w7-hold --namespace ibor --baseline", str(yp))
    src = _ok(cli_fast, "source attach --project w7-hold --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "w7_hold.csv")))
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "project wave seal --project w7-hold")
    tid = _api(e2e_ws, "get", "w7-hold", "/evidence/tables/index").json()[0]["table_id"]
    _agy(monkeypatch, e2e_ws.root / "agy_h", _draft("w7-hold", src["source_id"], tid), mode="horizon_hold")
    _err(cli_fast, 5, "HOLD_CHECKPOINTED", "vault build --project w7-hold --policy balanced --wait")
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "project wave seal --project w7-hold")


def test_f7_t2_04_double_seal_409(e2e_ws, cli_fast, monkeypatch):
    """Double-seal returns 409 WAVE_SEALED."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-dbl", seal=True)
    _err(cli_fast, 4, "WAVE_SEALED", "project wave seal --project w7-dbl --wave wave-1")
    _err(cli_fast, 4, "WAVE_SEALED", "project wave seal --project w7-dbl")


def test_f7_t2_05_migrate_seal_blocks_fast_and_drift(e2e_ws, cli_fast, monkeypatch):
    """migrate --seal blocks fast; seal blocks after drift."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-mf", policy="fast")
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "storage migrate --project w7-mf --target duckdb_local --wave wave-1 --seal")
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-dr")
    _ok(cli_fast, "project settings set --project w7-dr --hints-text Drifted")
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "project wave seal --project w7-dr")


# ---- F8 Tier 2 ----


def test_f8_t2_01_explicit_sealed_wave_409(e2e_ws, cli_fast, monkeypatch):
    """Explicit --wave wave-1 fails 409 WAVE_SEALED."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w8-sw", seal=True)
    cp2 = create_csv_fixture(e2e_ws.workspace / "w8_sw2.csv")
    rev = _ok(cli_fast, "project show --project w8-sw")["active_ontology_rev_id"]
    y2 = e2e_ws.workspace / "w8_sw.yaml"
    y2.write_text(build_account_ontology_yaml(version="1.1.0"), encoding="utf-8")
    for cmd, extra in (
        ("source attach --project w8-sw --kind csv --wave wave-1 --uri", (str(cp2),)),
        (f"source reattach --project w8-sw --source {info['source_id']} --wave wave-1", ()),
        ("ontology construct --project w8-sw --wave wave-1", ()),
        (f"ontology commit --project w8-sw --base-revision {rev} --wave wave-1 --yaml", (str(y2), "--rationale", "W1")),
        ("vault build --project w8-sw --policy balanced --wave wave-1", ()),
        ("vault waive --project w8-sw --rule DV-AP-001 --entity hub_account --wave wave-1 --rationale", ("Waiving sealed wave rule",)),
    ):
        _err(cli_fast, 4, "WAVE_SEALED", cmd, *extra)


def test_f8_t2_02_untargeted_step6_interactive_422(e2e_ws, cli_fast, monkeypatch):
    """Untargeted waive/horizon fail 422 when no open wave."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w8-no", seal=True)
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "vault waive --project w8-no --rule DV-AP-001 --entity hub_account --rationale", "Waiver without open wave")
    rid = _api(e2e_ws, "get", "w8-no", "/runs", params={"step": "step6"}).json()[0]["run_id"]
    hz = _api(e2e_ws, "post", "w8-no", f"/runs/{rid}/horizon", json={"action": "accept", "notes": "ok"})
    assert hz.status_code == 422 and hz.json()["error_code"] == "VERIFICATION_GATE_FAILED"
    assert _ok(cli_fast, "project show --project w8-no")["open_wave_id"] is None


def test_f8_t2_03_migrate_missing_wave_422_empty_404(e2e_ws, cli_fast, monkeypatch):
    """migrate fails 422 without wave and 404 on empty wave-2."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w8-sm", seal=True)
    _err(cli_fast, 2, "VERIFICATION_GATE_FAILED", "storage migrate --project w8-sm --target duckdb_local")
    _ok(cli_fast, "source attach --project w8-sm --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "w8_sm2.csv", rows=[["ACC-077", "Z", "OPEN"]])))
    _err(cli_fast, 3, "RESOURCE_NOT_FOUND", "storage migrate --project w8-sm --target duckdb_local --wave wave-2")


def test_f8_t2_04_tampered_source_detected_on_migrate(e2e_ws, cli_fast, monkeypatch):
    """Tampered/missing source or attachment fails migrate 409."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w8-tam")
    info["csv_path"].write_text("account_id,account_name,status\nTAMPERED,Evil,OPEN\n", encoding="utf-8")
    m1 = _api(e2e_ws, "post", "w8-tam", "/storage/migrate", json={"target_id": "duckdb_local", "wave_id": "wave-1"})
    assert m1.status_code == 409 and m1.json()["error_code"] == "REVISION_CONFLICT"
    _cert(e2e_ws, cli_fast, monkeypatch, "w8-ts", seal=True)
    att = next((e2e_ws.project_dir("w8-ts") / "sources").rglob("*.csv"))
    att.write_bytes(b"TAMPERED-SEALED-CSV")
    m2 = _api(e2e_ws, "post", "w8-ts", "/storage/migrate", json={"target_id": "duckdb_local", "wave_id": "wave-1"})
    assert m2.status_code == 409 and m2.json()["error_code"] == "REVISION_CONFLICT"
    att.unlink()
    m3 = _api(e2e_ws, "post", "w8-ts", "/storage/migrate", json={"target_id": "duckdb_local", "wave_id": "wave-1"})
    assert m3.status_code == 404 and m3.json()["error_code"] == "RESOURCE_NOT_FOUND"


def test_f8_t2_05_sealed_detach_409_and_wave2_reattach_preserves_pins(e2e_ws, cli_fast, monkeypatch):
    """Sealed detach 409; wave-2 reattach preserves wave-1 pins."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w8-re", pdf=True, pages="1", seal=True)
    _err(cli_fast, 4, "SOURCE_COMMITTED_IN_VAULT", f"source detach --project w8-re --source {info['source_id']}")
    w1_prof = next(p["revision_id"] for p in _ok(cli_fast, "project wave show --project w8-re --wave wave-1")["pinned_revisions"] if p["role"] == "source_profile")
    _ok(cli_fast, f"source reattach --project w8-re --source {info['source_id']} --uri", str(create_csv_fixture(e2e_ws.workspace / "w8_re_v2" / "accounts.csv", extra_col="lei_code")))
    _ok(cli_fast, f"source approve-scan --project w8-re --doc {info['pdf_id']} --pages 2 --rationale W2")
    _err(cli_fast, 4, "SOURCE_COMMITTED_IN_VAULT", f"source detach --project w8-re --source {info['source_id']}")
    w1 = _ok(cli_fast, "project wave show --project w8-re --wave wave-1")
    assert next(p["revision_id"] for p in w1["pinned_revisions"] if p["role"] == "source_profile") == w1_prof
    assert w1["wave"]["frozen_source_consent"][info["pdf_id"]] == [1]
    assert "lei_code" in _api(e2e_ws, "get", "w8-re", f"/evidence/tables/{info['table_id']}").json()["columns"]
