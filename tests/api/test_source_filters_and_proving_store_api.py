"""API, service, and CLI parity tests for source filtering, manifests, and ACL proving store."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from opendv.api.server import create_app
from opendv.cli.main import build_cli_app
from opendv.models import ErrorCode, ProjectInitReq
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import SourceProfile
from opendv.service.app_service import OpenDVService
from opendv.service.os_platform import verify_owner_only_permissions
from opendv.service.workflows._vault_proving import (
    RuntimeProvingRowStore,
    proving_checkpoints_dir,
    proving_samples_dir,
)
from tests.helpers import InMemoryKeyringBackend


def _create_catalog_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE DIM_ACCOUNT ("
            "acct_id INTEGER PRIMARY KEY, owner_email TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO DIM_ACCOUNT VALUES (1, 'owner1@corp.example')")
        conn.execute("CREATE TABLE dim_tmp (x INTEGER)")
        conn.execute("INSERT INTO dim_tmp VALUES (99)")
        conn.execute("CREATE TABLE FACT_TRADES (trade_id INTEGER PRIMARY KEY, acct_id INTEGER)")
        conn.execute("INSERT INTO FACT_TRADES VALUES (10, 1)")
        conn.execute("CREATE TABLE staging_scratch (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO staging_scratch VALUES (1)")
        conn.commit()
    finally:
        conn.close()


def _make_svc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[OpenDVService, Path]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(state_dir))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    svc = OpenDVService(
        ws,
        state_dir=state_dir / "opendv",
        keyring_backend=InMemoryKeyringBackend(),
    )
    return svc, ws


def test_api_source_filters_manifest_acls_and_traversal_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REST inspect/attach/reattach apply globs, .txt/.json manifests, ACLs, & fail closed."""
    svc, ws = _make_svc(tmp_path, monkeypatch)
    db_path = ws / "ledger.sqlite"
    _create_catalog_db(db_path)

    txt_manifest = ws / "tables.txt"
    txt_manifest.write_text("DIM_ACCOUNT\ndim_tmp\nFACT_TRADES\n", encoding="utf-8")

    json_manifest = ws / "tables.json"
    json_manifest.write_text(json.dumps(["DIM_ACCOUNT", "FACT_TRADES"]), encoding="utf-8")

    outside_manifest = tmp_path / "outside.txt"
    outside_manifest.write_text("DIM_ACCOUNT\n", encoding="utf-8")

    svc.init_project(ProjectInitReq(project_id="proj-filt", domain_namespace="finance"))
    app = create_app(service=svc)

    with TestClient(app) as client:
        # 1. Inspect with .txt manifest + exclude_patterns override
        r_insp = client.post(
            "/api/v1/sources/inspect",
            json={
                "kind": "sqlite",
                "uri_or_path": "ledger.sqlite",
                "tables_manifest_path": "tables.txt",
                "exclude_patterns": ["*TMP*"],
            },
        )
        assert r_insp.status_code == 200, r_insp.text
        insp_names = {t["table_name"] for t in r_insp.json()["tables"]}
        assert insp_names == {"DIM_ACCOUNT", "FACT_TRADES"}

        # 2. Traversal / escape rejection on OPENDV_WORKSPACE_ROOTS
        r_trav = client.post(
            "/api/v1/sources/inspect",
            json={
                "kind": "sqlite",
                "uri_or_path": "ledger.sqlite",
                "tables_manifest_path": "../outside.txt",
            },
        )
        assert r_trav.status_code in (400, 403, 422), r_trav.text
        assert r_trav.json()["error_code"] in (
            ErrorCode.ARCHIVE_SECURITY_VIOLATION.value,
            ErrorCode.SYNTAX_INVALID_ARGUMENT.value,
        )

        r_esc = client.post(
            "/api/v1/sources/inspect",
            json={
                "kind": "sqlite",
                "uri_or_path": "ledger.sqlite",
                "tables_manifest_path": str(outside_manifest),
            },
        )
        assert r_esc.status_code in (400, 403, 422), r_esc.text
        assert r_esc.json()["error_code"] in (
            ErrorCode.ARCHIVE_SECURITY_VIOLATION.value,
            ErrorCode.SYNTAX_INVALID_ARGUMENT.value,
        )

        # 3. Attach with .json manifest + select/exclude precedence
        r_att = client.post(
            "/api/v1/projects/proj-filt/sources",
            json={
                "kind": "sqlite",
                "uri_or_filename": "ledger.sqlite",
                "tables_manifest_path": "tables.json",
                "exclude_patterns": ["fact_*"],
            },
        )
        assert r_att.status_code == 200, r_att.text
        sid = r_att.json()["source_id"]
        assert r_att.json()["table_count"] == 1

        prof_env = svc.get_artifact("proj-filt", kind=ArtifactKind.SOURCE_PROFILE, key=sid)
        prof = SourceProfile.model_validate(prof_env.payload)
        assert [t.table_name for t in prof.tables] == ["DIM_ACCOUNT"]

        # Verify ACL-hardened proving_samples directory, checkpoints, & zero plaintext PII
        pdir = proving_samples_dir(svc.runtime_store, "proj-filt")
        assert pdir.is_dir()
        verify_owner_only_permissions(pdir)
        sample_files = list((pdir / "tables" / sid).glob("*.json"))
        assert len(sample_files) == 1
        verify_owner_only_permissions(sample_files[0])
        assert "owner1@corp.example" not in sample_files[0].read_text(encoding="utf-8")

        cdir = proving_checkpoints_dir(svc.runtime_store, "proj-filt")
        verify_owner_only_permissions(cdir)
        ckpt_files = list((cdir / sid).glob("*.json"))
        assert len(ckpt_files) == 1
        verify_owner_only_permissions(ckpt_files[0])

        # 4. Reattach with select_patterns switching to FACT_TRADES:
        #    proves stale DIM_ACCOUNT table file is cleared & FACT_TRADES is populated
        r_reat = client.patch(
            f"/api/v1/projects/proj-filt/sources/{sid}",
            json={
                "select_patterns": ["FACT_*"],
            },
        )
        assert r_reat.status_code == 200, r_reat.text
        prof_after = SourceProfile.model_validate(
            svc.get_artifact("proj-filt", kind=ArtifactKind.SOURCE_PROFILE, key=sid).payload
        )
        assert [t.table_name for t in prof_after.tables] == ["FACT_TRADES"]
        row_store = RuntimeProvingRowStore(svc.runtime_store, "proj-filt")
        rows_after, flags_after, _ = row_store.load_tables_for_batch(
            [f"{sid}:DIM_ACCOUNT", f"{sid}:FACT_TRADES"]
        )
        assert f"{sid}:DIM_ACCOUNT" not in rows_after
        assert f"{sid}:FACT_TRADES" in rows_after
        assert flags_after == {f"{sid}:FACT_TRADES": True}

        # 5. Reattach with explicit selected_tables=[] clears selection to all 4 tables
        r_clear = client.patch(
            f"/api/v1/projects/proj-filt/sources/{sid}",
            json={"selected_tables": []},
        )
        assert r_clear.status_code == 200, r_clear.text
        assert r_clear.json()["table_count"] == 4

        # 6. Symlink / NTFS junction manifest inside workspace is rejected fail-closed
        target_sub = ws / "real_dir"
        target_sub.mkdir(exist_ok=True)
        (target_sub / "m.txt").write_text("DIM_ACCOUNT\n", encoding="utf-8")
        link_sub = ws / "link_dir"
        if os.name == "nt":
            mk = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_sub), str(target_sub)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert mk.returncode == 0, mk.stdout + mk.stderr
        else:
            os.symlink(target_sub, link_sub)
        r_sym = client.post(
            "/api/v1/sources/inspect",
            json={
                "kind": "sqlite",
                "uri_or_path": "ledger.sqlite",
                "tables_manifest_path": "link_dir/m.txt",
            },
        )
        assert r_sym.status_code in (400, 403, 422), r_sym.text
        assert r_sym.json()["error_code"] == ErrorCode.ARCHIVE_SECURITY_VIOLATION.value


def test_cli_source_filter_flags_in_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Typer CLI --select-pattern, --exclude-pattern, and --tables-manifest flags."""
    svc, ws = _make_svc(tmp_path, monkeypatch)
    db_path = ws / "cli_src.sqlite"
    _create_catalog_db(db_path)
    manifest = ws / "keep.txt"
    manifest.write_text("DIM_ACCOUNT\ndim_tmp\n", encoding="utf-8")
    svc.init_project(ProjectInitReq(project_id="proj-cfilt", domain_namespace="finance"))
    svc.close()
    monkeypatch.chdir(ws)

    runner = CliRunner()
    app = build_cli_app()

    res_insp = runner.invoke(
        app,
        [
            "--json",
            "source",
            "inspect",
            "--kind",
            "sqlite",
            "--uri",
            str(db_path),
            "--select-pattern",
            "DIM_*",
            "--select-pattern",
            "fact_*",
            "--exclude-pattern",
            "*tmp*",
        ],
    )
    assert res_insp.exit_code == 0, res_insp.stdout + res_insp.stderr
    insp_tbls = {t["table_name"] for t in json.loads(res_insp.stdout)["data"]["tables"]}
    assert insp_tbls == {"DIM_ACCOUNT", "FACT_TRADES"}

    res_att = runner.invoke(
        app,
        [
            "--json",
            "source",
            "attach",
            "--project",
            "proj-cfilt",
            "--kind",
            "sqlite",
            "--uri",
            str(db_path),
            "--tables-manifest",
            str(manifest),
            "--exclude-pattern",
            "*tmp*",
        ],
    )
    assert res_att.exit_code == 0, res_att.stdout + res_att.stderr
    att_data = json.loads(res_att.stdout)["data"]
    assert att_data["table_count"] == 1
    sid = att_data["source_id"]

    res_reat = runner.invoke(
        app,
        [
            "--json",
            "source",
            "reattach",
            "--project",
            "proj-cfilt",
            "--source",
            sid,
            "--selected-tables",
            "DIM_ACCOUNT,FACT_TRADES",
            "--exclude-pattern",
            "dim_*",
        ],
    )
    assert res_reat.exit_code == 0, res_reat.stdout + res_reat.stderr
    assert json.loads(res_reat.stdout)["data"]["table_count"] == 1

    res_clear = runner.invoke(
        app,
        [
            "--json",
            "source",
            "reattach",
            "--project",
            "proj-cfilt",
            "--source",
            sid,
            "--selected-tables",
            "",
        ],
    )
    assert res_clear.exit_code == 0, res_clear.stdout + res_clear.stderr
    assert json.loads(res_clear.stdout)["data"]["table_count"] == 4
