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


def _commit_acct_ontology(svc: OpenDVService, pid: str, source_id: str, table_id: str) -> str:
    from opendv.models.ontology import ConceptAttribute, ConceptTableBinding
    from opendv.models.ontology_deltas import AddConcept

    base_rev = svc.get_project(pid).active_ontology_rev_id
    assert base_rev is not None
    rev = svc.commit_ontology(
        pid,
        OntologyCommitReq(
            base_revision_id=base_rev,
            operations=[
                AddConcept(
                    concept_uri="urn:finance:Account",
                    concept_name="Account",
                    description="Financial account entity.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_default="GLOBAL",
                    attributes=[
                        ConceptAttribute(
                            name="acct_id",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        ),
                        ConceptAttribute(
                            name="balance",
                            logical_type="INT64",
                            sql_type_hint="BIGINT",
                            nullable=False,
                            is_business_key=False,
                            is_pii=False,
                        ),
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=source_id,
                            table_id=table_id,
                            col_name="acct_id",
                            attribute_name="acct_id",
                        ),
                        ConceptTableBinding(
                            source_id=source_id,
                            table_id=table_id,
                            col_name="balance",
                            attribute_name="balance",
                        ),
                    ],
                )
            ],
            waive_quarantine=True,
            rationale="Commit Account concept.",
        ),
    )
    return rev.ontology_version


def _acct_draft_ir(pid: str, source_id: str, table_id: str, ont_ver: str) -> Any:
    from opendv.models.vault_ir import (
        BusinessKeyPart,
        ColumnTriageEntry,
        DraftField,
        DraftHubSpec,
        DraftSatelliteSpec,
        DraftSourceBinding,
        DraftVaultIR,
    )

    return DraftVaultIR(
        project_id=pid,
        ontology_version=ont_ver,
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=table_id,
                        col_name="acct_id",
                        source_id=source_id,
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"acct_id": "acct_id"},
                    )
                ],
            )
        ],
        links=[],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_account_core",
                sat_kind="STANDARD",
                parent_name="hub_account",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"balance": "balance"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="balance",
                        logical_type="INT64",
                        nullable=False,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id=table_id, col_name="acct_id", disposition="MODELED", target_ref="hub_account"
            ),
            ColumnTriageEntry(
                table_id=table_id, col_name="balance", disposition="MODELED", target_ref="sat_account_core"
            ),
        ],
    )


@pytest.mark.asyncio
async def test_storage_configs_sealed_fallback_uploaded_bytes_and_stale_waiver_guard(
    tmp_path: Path,
) -> None:
    """Cover target configs, migrate --seal from uploaded bytes, sealed compile fallback, and stale-wave waiver guard."""
    from opendv.models import OpenDVError, SqlQueryReq, StorageCompileReq, StorageTargetReq
    from opendv.models.project_spi import ArtifactKind
    from opendv.models.wire_dtos_vault import VaultBuildReq, WaiverSubmitReq
    from opendv.service._mcp_ports import list_all_project_artifacts
    from tests.helpers import InMemoryKeyringBackend, build_deterministic_vault_selector

    ws = tmp_path / "ws_store"
    ws.mkdir(parents=True, exist_ok=True)
    seed_svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state_store",
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        seed_svc.init_project(ProjectInitReq(project_id="p-store", domain_namespace="finance"))
        up = seed_svc.upload_source(
            "p-store",
            filename="accounts.csv",
            content=b"acct_id,balance\nA1,100\nA2,200\n",
            kind="csv",
        )
        tid = f"{up.source_id}:accounts"
        ont_ver = _commit_acct_ontology(seed_svc, "p-store", up.source_id, tid)
        assert seed_svc.upsert_target_config("p-store", "duckdb_local", {"threads": 2}) == {
            "threads": 2
        }
        assert seed_svc.project_service.get_artifact(
            "p-store", kind=ArtifactKind.TARGET_CONFIG, key="duckdb_local"
        ).payload == {"threads": 2}
        with pytest.raises(OpenDVError):
            seed_svc.upsert_target_config("p-store", "duckdb_local", {"api_key": "bad"})
    finally:
        seed_svc.close()

    harness = DeterministicMockHarness(
        selector=build_deterministic_vault_selector(
            draft_ir=_acct_draft_ir("p-store", up.source_id, tid, ont_ver),
            v7_score=92,
            v8_score=88,
            extract_wave_from_prompt=True,
        )
    )
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state_store",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        # 1. Fast policy cannot seal; migrate --seal cleans up without creating .duckdb
        await svc.build_vault("p-store", VaultBuildReq(policy="fast"))
        duck_db = svc.runtime_store.runtime_project_dir("p-store") / "targets" / "duckdb_local" / "p-store.duckdb"
        with pytest.raises(OpenDVError) as fast_exc:
            svc.migrate_target("p-store", StorageTargetReq(target_id="duckdb_local"), seal=True)
        assert fast_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert not duck_db.exists()

        # 2. Balanced build -> drift settings -> stale open wave rejects waivers without mutating artifacts
        await svc.build_vault("p-store", VaultBuildReq(policy="balanced"))
        cur_settings = svc.get_project("p-store").settings_snapshot
        svc.update_project_settings(
            "p-store", cur_settings.model_copy(update={"business_context_hints": "stale-trigger"})
        )
        waivers_before = len(
            list_all_project_artifacts(svc.project_service, "p-store", kind=ArtifactKind.VAULT_WAIVER)
        )
        waiver_req = WaiverSubmitReq(
            waiver_id="WAIV-placeholder",
            rule_id="DV-AP-003",
            entity_name="sat_account_core",
            rationale="Should not persist onto stale open wave.",
        )
        with pytest.raises(OpenDVError) as stale_exc:
            svc.apply_vault_waivers("p-store", [waiver_req])
        assert stale_exc.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (stale_exc.value.context or {}).get("reason") == "stale_open_wave_ir"
        assert (
            len(list_all_project_artifacts(svc.project_service, "p-store", kind=ArtifactKind.VAULT_WAIVER))
            == waivers_before
        )

        # 3. Rebuild balanced -> migrate --seal atomically from uploaded bytes & sealed compile fallback
        await svc.build_vault("p-store", VaultBuildReq(policy="balanced"))
        mig = svc.migrate_target("p-store", StorageTargetReq(target_id="duckdb_local"), seal=True)
        assert mig.verified is True and mig.rows_loaded == 2 and duck_db.is_file()
        assert svc.get_project("p-store").latest_sealed_wave_id == "wave-1"

        with pytest.raises(OpenDVError) as no_open:
            svc.migrate_target("p-store", StorageTargetReq(target_id="duckdb_local"))
        assert no_open.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

        compiled = svc.compile_target("p-store", StorageCompileReq(target_id="duckdb_local"))
        assert not isinstance(compiled, list) and compiled.manifest.last_compiled_wave == 1
        q_res = svc.query_target(
            "p-store", SqlQueryReq(sql="SELECT COUNT(*) AS cnt FROM staging.stg_accounts")
        )
        assert q_res.rows == [[2]]
        regen = svc.regenerate_target(
            "p-store", StorageTargetReq(target_id="duckdb_local"), wave_id="wave-1"
        )
        assert regen.verified is True and regen.rows_loaded == 2
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_api_tasks_failure_release_and_preflight_cancel_cleanup(tmp_path: Path) -> None:
    """Cover _ensure_failed_state_and_release and await_cancellable_preflight cancellation cleanup."""
    import asyncio

    from opendv.api._tasks import RunTaskManager, _ensure_failed_state_and_release
    from opendv.models.events import RunStreamEvent
    from opendv.service.workflows._run_adapters import (
        ServiceRunEventSink,
        acquire_project_job_lease,
    )
    from opendv.service.workflows._run_telemetry import (
        RunPreflightCancelledError,
        await_cancellable_preflight,
        bind_run_preflight_gate,
        check_run_preflight_not_cancelled,
        load_latest_run_state,
    )
    from tests.helpers import InMemoryKeyringBackend

    ws = tmp_path / "ws_tasks"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state_tasks",
        keyring_backend=InMemoryKeyringBackend(),
    )
    try:
        svc.init_project(ProjectInitReq(project_id="p-task-fail", domain_namespace="finance"))
        acquire_project_job_lease(
            svc.project_service,
            "p-task-fail",
            "run-fail-1",
            harness_provider="claude",
            step="step4",
        )
        epoch_before = svc.project_service.get_project_view("p-task-fail").lease_fence_epoch
        ServiceRunEventSink(svc.runtime_store, "p-task-fail").emit(
            RunStreamEvent(
                seq=1,
                run_id="run-fail-1",
                ts="2026-11-28T00:00:00Z",
                event_type="SESSION_START",
                step="step4",
                payload={},
            )
        )
        _ensure_failed_state_and_release(
            svc,
            "p-task-fail",
            "run-fail-1",
            "step4",
            None,
            error_code=str(ErrorCode.AGENT_EXECUTION_FAILED),
            detail="simulated crash",
        )
        assert load_latest_run_state(svc.runtime_store, "p-task-fail", "run-fail-1").status == "FAILED"
        assert svc.list_leases("p-task-fail") == []
        assert svc.project_service.get_project_view("p-task-fail").lease_fence_epoch > epoch_before

        # Preflight cancel cleanup via await_cancellable_preflight + bind_run_preflight_gate
        tm = RunTaskManager()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _cancellable_preflight_coro() -> None:
            acquire_project_job_lease(
                svc.project_service,
                "p-task-fail",
                "run-cancel-1",
                harness_provider="agy",
                step="step6",
            )
            async def _slow_work() -> str:
                entered.set()
                await release.wait()
                check_run_preflight_not_cancelled()
                return "done"

            await await_cancellable_preflight(
                _slow_work(),
                project_service=svc.project_service,
                runtime_store=svc.runtime_store,
                project_id="p-task-fail",
                run_id="run-cancel-1",
            )

        with bind_run_preflight_gate():
            task = asyncio.create_task(_cancellable_preflight_coro())
            await entered.wait()
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert svc.list_leases("p-task-fail") == []

        # Also exercise check_run_preflight_not_cancelled raising when gate is pre-cancelled
        with bind_run_preflight_gate() as pre_gate:
            pre_gate.cancel_event.set()
            with pytest.raises(RunPreflightCancelledError):
                check_run_preflight_not_cancelled()
        await tm.shutdown()
    finally:
        svc.close()
