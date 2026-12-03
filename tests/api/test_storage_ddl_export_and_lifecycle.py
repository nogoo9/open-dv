"""End-to-end lifecycle & compiled DDL export tests across Wave 1 -> Seal -> Wave 2."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from opendv.api import create_app
from opendv.cli import app as cli_app
from opendv.models import (
    ErrorCode,
    OntologyCommitReq,
    ProjectInitReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.service.app_service import OpenDVService
from tests.api._api_test_helpers import (
    build_wave1_am_draft,
    build_wave1_commit_ops,
    build_wave2_am_draft,
    build_wave2_commit_ops,
    copy_public_am_wave1,
    copy_public_am_wave2,
    load_project_profiles,
    wait_run_via_sse,
)
from tests.helpers.mock_harness import DeterministicMockHarness, MockTurnScript


@pytest.mark.asyncio
async def test_e2e_ddl_export_and_multiwave_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Create project -> ontology -> vault -> compile/export DDL -> seal -> Wave 2 -> export DDL."""
    ws = tmp_path / "ws"
    state_dir = tmp_path / "state"
    copy_public_am_wave1(ws)
    copy_public_am_wave2(ws)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.chdir(ws)
    mode: dict[str, int] = {"wave": 1}

    def _sel(req: Any) -> MockTurnScript:
        if req.agent_id == "ship-vault":
            profs = load_project_profiles(svc, "p-e2e-ddl")
            if mode["wave"] == 1:
                return MockTurnScript(
                    structured_output=build_wave1_am_draft("p-e2e-ddl", "0.1.0", profs)
                )
            return MockTurnScript(
                structured_output=build_wave2_am_draft("p-e2e-ddl", "0.2.0", profs)
            )
        if req.agent_id == "dv-semantic-critic":
            return MockTurnScript(
                structured_output=SemanticCriticVerdict(
                    score=95,
                    accepted_waiver_ids=["WAIV-AP004", "WAIV-AP004-NAV"],
                )
            )
        if req.agent_id == "dv-horizon-critic":
            return MockTurnScript(
                structured_output=HorizonCriticVerdict(score=93, classification="REASONABLY_STABLE")
            )
        return MockTurnScript(text_output="{}")

    svc = OpenDVService(ws, state_dir=state_dir, harness=DeterministicMockHarness(selector=_sel))
    app = create_app(svc)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
    ) as client:
        # 1. Create project & attach Wave 1 sources
        init_r = await client.post(
            "/api/v1/projects",
            json=ProjectInitReq(
                project_id="p-e2e-ddl",
                domain_namespace="asset_mgmt",
            ).model_dump(mode="json"),
        )
        assert init_r.status_code == 200, init_r.text

        src_sql = svc.attach_source(
            "p-e2e-ddl",
            SourceAttachReq(kind="sqlite", uri_or_filename="public_am/am_sec_treasury_ibor.sqlite"),
        )
        src_pq = svc.attach_source(
            "p-e2e-ddl",
            SourceAttachReq(
                kind="parquet", uri_or_filename="public_am/am_esg_stewardship_proxy.parquet"
            ),
        )
        src_md = svc.attach_source(
            "p-e2e-ddl",
            SourceAttachReq(
                kind="markdown", uri_or_filename="public_am/am_stewardship_domain_notes.md"
            ),
        )
        md_q = (
            svc.get_document_pages("p-e2e-ddl", src_md.source_id, page_start=1, page_end=1)[0]
            .masked_text.splitlines()[0]
            .strip()
        )
        svc.commit_ontology(
            "p-e2e-ddl",
            OntologyCommitReq(
                operations=build_wave1_commit_ops(
                    src_sql.source_id, src_pq.source_id, src_md.source_id, md_q
                ),  # type: ignore[arg-type]
                base_revision_id=svc.get_project("p-e2e-ddl").active_ontology_rev_id or "",
                rationale="Wave 1 ontology commit.",
            ),
        )

        # 2. Build Wave 1 Vault IR
        r_b1 = await client.post("/api/v1/projects/p-e2e-ddl/runs", json={"policy": "balanced"})
        assert r_b1.status_code == 202, r_b1.text
        await wait_run_via_sse(
            client, f"/api/v1/projects/p-e2e-ddl/runs/{r_b1.json()['run_id']}/events"
        )

        # 3. Compile duckdb_local & verify REST file listing, reading, traversal block, and zip export
        r_comp1 = await client.post(
            "/api/v1/projects/p-e2e-ddl/storage/compile",
            json={"target_id": "duckdb_local"},
        )
        assert r_comp1.status_code == 200, r_comp1.text

        r_files = await client.get(
            "/api/v1/projects/p-e2e-ddl/storage/targets/duckdb_local/files"
        )
        assert r_files.status_code == 200, r_files.text
        relpaths = [f["relpath"] for f in r_files.json()]
        assert "target_manifest.json" in relpaths
        sql_paths = [p for p in relpaths if p.endswith(".sql")]
        assert sql_paths
        assert not any(p.endswith((".duckdb", ".duckdb.wal", ".tmp")) for p in relpaths)

        r_file = await client.get(
            "/api/v1/projects/p-e2e-ddl/storage/targets/duckdb_local/file",
            params={"path": sql_paths[0]},
        )
        assert r_file.status_code == 200
        assert "CREATE" in r_file.text.upper()

        for bad_path in ("../secret.txt", "/etc/passwd", "sub\\evil.sql", "a/../b.sql"):
            r_bad = await client.get(
                "/api/v1/projects/p-e2e-ddl/storage/targets/duckdb_local/file",
                params={"path": bad_path},
            )
            assert r_bad.status_code == 422
            assert r_bad.json()["error_code"] == str(ErrorCode.ARCHIVE_SECURITY_VIOLATION)

        r_bundle = await client.get(
            "/api/v1/projects/p-e2e-ddl/storage/targets/duckdb_local/bundle"
        )
        assert r_bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_bundle.content), "r") as zf:
            znames = set(zf.namelist())
            assert set(relpaths) <= znames
            assert "CREATE" in zf.read(sql_paths[0]).decode("utf-8").upper()

        # 4. Verify CLI `storage compile --out` and `storage export` (dir + --zip)
        runner = CliRunner()
        cli_compile_dir = tmp_path / "cli_compile_out"
        res_cli_comp = runner.invoke(
            cli_app,
            [
                "--json",
                "storage",
                "compile",
                "--project",
                "p-e2e-ddl",
                "--target",
                "duckdb_local",
                "--out",
                str(cli_compile_dir),
            ],
        )
        assert res_cli_comp.exit_code == 0, res_cli_comp.output
        assert (cli_compile_dir / sql_paths[0]).is_file()

        cli_export_dir = tmp_path / "cli_export_dir"
        res_cli_exp = runner.invoke(
            cli_app,
            [
                "--json",
                "storage",
                "export",
                "--project",
                "p-e2e-ddl",
                "--target",
                "duckdb_local",
                "--out",
                str(cli_export_dir),
            ],
        )
        assert res_cli_exp.exit_code == 0, res_cli_exp.output
        assert (cli_export_dir / sql_paths[0]).is_file()

        cli_export_zip = tmp_path / "cli_export.zip"
        res_cli_zip = runner.invoke(
            cli_app,
            [
                "--json",
                "storage",
                "export",
                "--project",
                "p-e2e-ddl",
                "--target",
                "duckdb_local",
                "--out",
                str(cli_export_zip),
                "--zip",
            ],
        )
        assert res_cli_zip.exit_code == 0, res_cli_zip.output
        assert cli_export_zip.is_file()

        # 5. Seal Wave 1 -> verify state -> attach Wave 2 data -> Wave 2 auto-opens -> compile & export W2 DDL
        r_seal = await client.post("/api/v1/projects/p-e2e-ddl/waves/wave-1/seal")
        assert r_seal.status_code == 200, r_seal.text
        proj_sealed = (await client.get("/api/v1/projects/p-e2e-ddl")).json()
        assert proj_sealed["open_wave_id"] is None
        assert proj_sealed["latest_sealed_wave_id"] == "wave-1"

        for w2_kind, w2_file in (
            ("parquet", "public_am/wave2_eu_custody_lei_and_drift.parquet"),
            ("csv", "public_am/wave2_bitemporal_nav_restatements.csv"),
            ("csv", "public_am/wave2_ambiguous_otc_collateral.csv"),
            ("csv", "public_am/prime_allocations_w2.csv"),
        ):
            r_att = await client.post(
                "/api/v1/projects/p-e2e-ddl/sources",
                json={"kind": w2_kind, "uri_or_filename": w2_file},
            )
            assert r_att.status_code == 200, r_att.text

        proj_w2 = (await client.get("/api/v1/projects/p-e2e-ddl")).json()
        assert proj_w2["open_wave_id"] == "wave-2"

        w2_srcs = (await client.get("/api/v1/projects/p-e2e-ddl/sources")).json()
        svc.commit_ontology(
            "p-e2e-ddl",
            OntologyCommitReq(
                operations=build_wave2_commit_ops(w2_srcs),  # type: ignore[arg-type]
                base_revision_id=svc.get_project("p-e2e-ddl").active_ontology_rev_id or "",
                rationale="Wave 2 ontology expansion.",
            ),
        )
        assert (
            await client.patch(
                "/api/v1/projects/p-e2e-ddl/settings",
                json={"real_row_proving": False},
            )
        ).status_code == 200

        mode["wave"] = 2
        r_b2 = await client.post("/api/v1/projects/p-e2e-ddl/runs", json={"policy": "balanced"})
        assert r_b2.status_code == 202, r_b2.text
        await wait_run_via_sse(
            client, f"/api/v1/projects/p-e2e-ddl/runs/{r_b2.json()['run_id']}/events"
        )

        r_comp2 = await client.post(
            "/api/v1/projects/p-e2e-ddl/storage/compile",
            json={"target_id": "duckdb_local", "wave_id": "wave-2"},
        )
        assert r_comp2.status_code == 200, r_comp2.text
        assert r_comp2.json()["manifest"]["last_compiled_wave"] == 2

        r_bundle2 = await client.get(
            "/api/v1/projects/p-e2e-ddl/storage/targets/duckdb_local/bundle"
        )
        assert r_bundle2.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_bundle2.content), "r") as zf2:
            joined_sql = "\n".join(
                zf2.read(n).decode("utf-8", errors="ignore")
                for n in zf2.namelist()
                if n.endswith(".sql")
            )
            assert len(joined_sql) > 0
