"""Opaque-box Tier 1 tests for Features 5-8 (Multi-Wave Lifecycle, Drift, Sealing, Guards)."""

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


def _api(ws: Any, method: str, pid: str, sub: str, **kw: Any) -> Any:
    with open_rest_client(ws) as c:
        return getattr(c, method)(f"/api/v1/projects/{pid}{sub}", **kw)


def _agy(mp: Any, d: Path, ir: dict[str, Any]) -> None:
    mp.setenv("OPENDV_AGY_CLI_BIN", str(write_fake_agy_bin(d, draft_ir=ir)))


def _draft(pid: str, s1: str, t1: str, *, wave: int = 1, s2: str | None = None, t2: str | None = None) -> dict[str, Any]:
    d = build_account_draft_ir_dict(pid, s1, t1, wave_number=wave)
    d["hubs"][0]["business_keys"][0]["bkcc_value"] = "GLOBAL"
    if s2 and t2:
        d["hubs"][0]["source_bindings"].append({"source_id": s2, "table_id": t2, "col_mappings": {"account_id": "account_id"}})
        d["satellites"].append(
            {
                "sat_name": "sat_account_extra",
                "sat_kind": "STANDARD",
                "parent_name": "hub_account",
                "source_bindings": [{"source_id": s2, "table_id": t2, "col_mappings": {"account_name": "account_name", "status": "status"}}],
                "attributes": d["satellites"][0]["attributes"],
            }
        )
        for col, tgt in (("account_id", "hub_account"), ("account_name", "sat_account_extra"), ("status", "sat_account_extra")):
            d["column_triage"].append({"table_id": t2, "col_name": col, "disposition": "MODELED", "target_ref": tgt, "rationale": "M"})
    return d


def _cert(
    ws: Any, cli: Any, mp: Any, pid: str,
    *, pdf: bool = False, pages: str | None = None, seal: bool = False,
) -> dict[str, Any]:
    yp = ws.workspace / f"{pid}_ont.yaml"
    yp.write_text(build_account_ontology_yaml(), encoding="utf-8")
    _ok(cli, f"project init --project {pid} --namespace ibor --baseline", str(yp))
    cp = create_csv_fixture(ws.workspace / pid / "accounts.csv")
    with open_rest_client(ws) as c:
        src = c.post(f"/api/v1/projects/{pid}/sources", json={"kind": "csv", "uri_or_filename": str(cp)}).json()
        tid = c.get(f"/api/v1/projects/{pid}/evidence/tables/index").json()[0]["table_id"]
        pdf_sid = None
        if pdf:
            pp = create_scanned_pdf(ws.workspace / pid / "scan.pdf", num_pages=2)
            pdf_sid = c.post(f"/api/v1/projects/{pid}/sources", json={"kind": "pdf", "uri_or_filename": str(pp)}).json()["source_id"]
    if pdf and pages and pdf_sid:
        _ok(cli, f"source approve-scan --project {pid} --doc {pdf_sid} --pages {pages} --rationale Consent")
    agy_dir = ws.root / f"agy_{pid}"
    _agy(mp, agy_dir, _draft(pid, src["source_id"], tid))
    _ok(cli, f"vault build --project {pid} --policy balanced --wait" + (" --seal" if seal else ""))
    return {"source_id": src["source_id"], "table_id": tid, "pdf_id": pdf_sid, "agy_dir": agy_dir}


# ---- F5 ----


def test_f5_t1_01_init_wave1_list_show(cli_fast: Any) -> None:
    """Init opens wave-1; wave list/show work."""
    _ok(cli_fast, "project init --project w5-i --namespace ibor")
    wl = _ok(cli_fast, "project wave list --project w5-i")
    assert len(wl) == 1 and (wl[0]["wave_id"], wl[0]["wave_number"], wl[0]["status"]) == ("wave-1", 1, "OPEN")
    ws = _ok(cli_fast, "project wave show --project w5-i --wave wave-1")
    assert ws["wave"]["wave_id"] == "wave-1" and ws["pinned_revisions"] == []


def test_f5_t1_02_locked_in_wave_none_when_open(e2e_ws: Any, cli_fast: Any) -> None:
    """Sources report locked_in_wave=None while wave-1 is OPEN."""
    _ok(cli_fast, "project init --project w5-o --namespace ibor")
    _ok(cli_fast, "source attach --project w5-o --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "o.csv")))
    assert _ok(cli_fast, "source list --project w5-o")[0]["locked_in_wave"] is None


def test_f5_t1_03_locked_in_wave_after_seal(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Seal pins artifacts and sets locked_in_wave='wave-1'."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w5-s", seal=True)
    assert _ok(cli_fast, "source list --project w5-s")[0]["locked_in_wave"] == "wave-1"
    det = _ok(cli_fast, "project wave show --project w5-s --wave wave-1")
    roles = {p["role"] for p in det["pinned_revisions"]}
    assert {"ontology", "vault_ir", "evolution_lock", "source_profile", "source_attachment"}.issubset(roles)
    assert any(p["source_id"] == info["source_id"] and p["role"] == "source_profile" for p in det["pinned_revisions"])


def test_f5_t1_04_multi_wave_min_sealed_wave(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Multi-wave source reports MIN 'wave-1'; wave-2-only reports 'wave-2'."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w5-m", seal=True)
    s1 = info["source_id"]
    cp2 = create_csv_fixture(e2e_ws.workspace / "w5_m2" / "extra.csv", rows=[["ACC-003", "Gamma", "OPEN"]])
    s2 = _ok(cli_fast, "source attach --project w5-m --kind csv --uri", str(cp2))["source_id"]
    t2 = next(t["table_id"] for t in _api(e2e_ws, "get", "w5-m", "/evidence/tables/index").json() if t["source_id"] == s2)
    _agy(monkeypatch, info["agy_dir"], _draft("w5-m", s1, info["table_id"], wave=2, s2=s2, t2=t2))
    _ok(cli_fast, "vault build --project w5-m --policy balanced --seal --wait")
    by_id = {s["source_id"]: s for s in _ok(cli_fast, "source list --project w5-m")}
    assert by_id[s1]["locked_in_wave"] == "wave-1" and by_id[s2]["locked_in_wave"] == "wave-2"


def test_f5_t1_05_wave_show_frozen_consent(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Seal snapshots approved_scan_pages into frozen_source_consent."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w5-c", pdf=True, pages="1", seal=True)
    assert _ok(cli_fast, "project wave show --project w5-c --wave wave-1")["wave"]["frozen_source_consent"][info["pdf_id"]] == [1]


# ---- F6 ----


def test_f6_t1_01_verify_passes_undrifted(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Undrifted CERTIFIED wave passes vault verify."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w6-ok")
    assert _ok(cli_fast, "vault verify --project w6-ok")["passed"] is True
    assert _ok(cli_fast, "vault status --project w6-ok")["certification_status"] == "CERTIFIED"


def test_f6_t1_02_modeling_setting_clears_cert_retains_ir(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Modeling setting clears cert and retains active_vault_ir_rev_id."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w6-set")
    ir_rev = _ok(cli_fast, "project show --project w6-set")["active_vault_ir_rev_id"]
    p = _ok(cli_fast, "project settings set --project w6-set --hints-text Drifted")
    st = _ok(cli_fast, "vault status --project w6-set")
    assert p["active_vault_ir_rev_id"] == ir_rev and st["certification_status"] is None
    assert _api(e2e_ws, "get", "w6-set", "/vault/ir").status_code == 200


def test_f6_t1_03_scan_approval_clears_cert_retains_ir(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Scan approval change clears cert and retains IR."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w6-sc", pdf=True, pages="1")
    ir_rev = _ok(cli_fast, "project show --project w6-sc")["active_vault_ir_rev_id"]
    _ok(cli_fast, f"source approve-scan --project w6-sc --doc {info['pdf_id']} --pages 2 --rationale P2")
    st = _ok(cli_fast, "vault status --project w6-sc")
    assert st["certification_status"] is None and st["active_vault_ir_rev_id"] == ir_rev


def test_f6_t1_04_execution_setting_preserves_cert(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Execution-only setting preserves CERTIFIED."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w6-ex")
    _ok(cli_fast, "project settings set --project w6-ex --max-turns 25 --harness-provider gemini")
    assert _ok(cli_fast, "vault status --project w6-ex")["certification_status"] == "CERTIFIED"
    _ok(cli_fast, "vault verify --project w6-ex")


def test_f6_t1_05_rebuild_after_drift_restores_cert(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Rebuild after drift restores CERTIFIED."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w6-rb")
    _ok(cli_fast, "project settings set --project w6-rb --pref low_cardinality_strategy=keep_in_satellite")
    assert cli_fast(["vault", "verify", "--project", "w6-rb"]).returncode == 2
    _ok(cli_fast, "vault build --project w6-rb --policy balanced --wait")
    _ok(cli_fast, "vault verify --project w6-rb")
    assert _ok(cli_fast, "vault status --project w6-rb")["certification_status"] == "CERTIFIED"


# ---- F7 ----


def test_f7_t1_01_explicit_wave_seal(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """wave seal freezes CERTIFIED wave-1."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-e")
    sealed = _ok(cli_fast, "project wave seal --project w7-e")
    proj = _ok(cli_fast, "project show --project w7-e")
    assert sealed["wave_id"] == "wave-1" and sealed["pinned_count"] >= 1
    assert proj["open_wave_id"] is None and proj["latest_sealed_wave_id"] == "wave-1"


def test_f7_t1_02_vault_build_seal_flag(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """vault build --seal seals wave-1 atomically."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-b", seal=True)
    proj = _ok(cli_fast, "project show --project w7-b")
    assert proj["open_wave_id"] is None and proj["latest_sealed_wave_id"] == "wave-1"


def test_f7_t1_03_storage_migrate_seal_flag(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """storage migrate --seal loads DuckDB and seals wave-1."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-m")
    mig = _ok(cli_fast, "storage migrate --project w7-m --target duckdb_local --wave wave-1 --seal")
    proj = _ok(cli_fast, "project show --project w7-m")
    assert (mig["wave_number"], mig["rows_loaded"]) == (1, 2)
    assert proj["open_wave_id"] is None and proj["latest_sealed_wave_id"] == "wave-1"
    assert len(_ok(cli_fast, "storage query --project w7-m --sql", "SELECT account_id FROM raw_vault.hub_account")["rows"]) >= 2


def test_f7_t1_04_rest_explicit_wave_seal(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """REST POST /waves/wave-1/seal seals CERTIFIED wave."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w7-r")
    r = _api(e2e_ws, "post", "w7-r", "/waves/wave-1/seal")
    assert r.status_code == 200 and r.json()["wave_id"] == "wave-1"


def test_f7_t1_05_wave_two_seal_advances_latest_sealed(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Sealing wave-2 advances latest_sealed_wave_id='wave-2'."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w7-w2", seal=True)
    _ok(cli_fast, "project settings set --project w7-w2 --hints-text W2")
    _agy(monkeypatch, info["agy_dir"], _draft("w7-w2", info["source_id"], info["table_id"], wave=2))
    _ok(cli_fast, "vault build --project w7-w2 --policy balanced --wait")
    assert _ok(cli_fast, "project wave seal --project w7-w2")["wave_id"] == "wave-2"
    proj = _ok(cli_fast, "project show --project w7-w2")
    assert proj["open_wave_id"] is None and proj["latest_sealed_wave_id"] == "wave-2"


# ---- F8 ----


def test_f8_t1_01_untargeted_attach_opens_wave2(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Untargeted source attach auto-opens wave-2 and inherits pins."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w8-att", seal=True)
    cp2 = create_csv_fixture(e2e_ws.workspace / "w8_2.csv", rows=[["ACC-099", "New", "OPEN"]])
    _ok(cli_fast, "source attach --project w8-att --kind csv --uri", str(cp2))
    proj = _ok(cli_fast, "project show --project w8-att")
    w2 = _ok(cli_fast, "project wave show --project w8-att --wave wave-2")
    roles = {p["role"] for p in w2["pinned_revisions"]}
    assert (proj["open_wave_id"], proj["latest_sealed_wave_id"]) == ("wave-2", "wave-1")
    assert w2["wave"]["status"] == "OPEN" and {"ontology", "evolution_lock", "source_profile", "source_attachment"}.issubset(roles)


def test_f8_t1_02_untargeted_approve_scan_opens_wave2(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Untargeted approve-scan opens wave-2 without altering wave-1 consent."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w8-sc", pdf=True, pages="1", seal=True)
    _ok(cli_fast, f"source approve-scan --project w8-sc --doc {info['pdf_id']} --pages 2 --rationale W2")
    assert _ok(cli_fast, "project show --project w8-sc")["open_wave_id"] == "wave-2"
    assert _ok(cli_fast, "project wave show --project w8-sc --wave wave-1")["wave"]["frozen_source_consent"][info["pdf_id"]] == [1]


def test_f8_t1_03_untargeted_ont_commit_and_build_open_wave2(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """Untargeted ontology commit and vault build auto-open wave-2."""
    info = _cert(e2e_ws, cli_fast, monkeypatch, "w8-ont", seal=True)
    rev = _ok(cli_fast, "project show --project w8-ont")["active_ontology_rev_id"]
    y2 = e2e_ws.workspace / "ont_v1_1.yaml"
    y2.write_text(
        build_account_ontology_yaml(
            version="1.1.0",
            extra_concept="Portfolio",
            source_id=info["source_id"],
            table_id=info["table_id"],
        ),
        encoding="utf-8",
    )
    _ok(cli_fast, f"ontology commit --project w8-ont --base-revision {rev} --waive-quarantine --yaml", str(y2), "--rationale", "Steward waived additive Portfolio for W2")
    assert _ok(cli_fast, "project show --project w8-ont")["open_wave_id"] == "wave-2"

    info2 = _cert(e2e_ws, cli_fast, monkeypatch, "w8-vb", seal=True)
    _agy(monkeypatch, info2["agy_dir"], _draft("w8-vb", info2["source_id"], info2["table_id"], wave=2))
    _ok(cli_fast, "vault build --project w8-vb --policy balanced --wait")
    assert _ok(cli_fast, "project show --project w8-vb")["open_wave_id"] == "wave-2"


def test_f8_t1_04_open_source_detach_succeeds(
    e2e_ws: Any, cli_fast: Any
) -> None:
    """Detaching an OPEN-only source succeeds."""
    _ok(cli_fast, "project init --project w8-det --namespace ibor")
    sid = _ok(cli_fast, "source attach --project w8-det --kind csv --uri", str(create_csv_fixture(e2e_ws.workspace / "det.csv")))["source_id"]
    _ok(cli_fast, f"source detach --project w8-det --source {sid}")
    assert _ok(cli_fast, "source list --project w8-det") == []


def test_f8_t1_05_compile_fallback_migrate_and_historical_verify(
    e2e_ws: Any, cli_fast: Any, monkeypatch: Any
) -> None:
    """storage migrate --wave, compile fallback, and historical --wave verify succeed."""
    _cert(e2e_ws, cli_fast, monkeypatch, "w8-cp", seal=True)
    mig = _ok(cli_fast, "storage migrate --project w8-cp --target duckdb_local --wave wave-1")
    assert (mig["wave_number"], mig["rows_loaded"]) == (1, 2)
    assert _ok(cli_fast, "project show --project w8-cp")["open_wave_id"] is None

    cp2 = create_csv_fixture(e2e_ws.workspace / "w8_cp2.csv", rows=[["ACC-050", "Eps", "OPEN"]])
    _ok(cli_fast, "source attach --project w8-cp --kind csv --uri", str(cp2))
    assert _ok(cli_fast, "storage compile --project w8-cp --target duckdb_local")["manifest"]["last_compiled_wave"] == 1
    assert _api(e2e_ws, "get", "w8-cp", "/vault/ir", params={"wave_id": "wave-1"}).json()["wave_number"] == 1
    assert _api(e2e_ws, "post", "w8-cp", "/vault/verify", params={"wave_id": "wave-1"}).json()["passed"] is True
