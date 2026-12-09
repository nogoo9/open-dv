"""Tier-3 cross-harness parity tests across configured harnesses (``agy``, ``claude-cli``, ``claude``, ``gemini``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from opendv.agents import AgentTurnRequest
from opendv.models import AddConcept, ConceptAttribute, ConceptTableBinding, WorkspaceSettings
from opendv.models.wire_dtos_discovery import (
    OntologyCommitReq,
    OntologyConstructReq,
    ProjectInitReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import (
    SqlQueryReq,
    StorageCompileReq,
    StorageTargetReq,
    VaultBuildReq,
)
from opendv.service.workflows._discovery_run import Step4CoordinatorOutput
from tests.live._harnesses import (
    HarnessName,
    build_live_harness_runner,
    pinned_models,
    resolve_parity_harnesses,
    verify_harness_probe,
)
from tests.live._helpers import (
    build_accountability_exclusions,
    copy_public_am,
    event_logs_text,
    make_step4_broker,
    resolve_svc_ontology_holds,
    resolve_svc_vault_holds,
)
from tests.parity._v2_parity_helpers import (
    FIXTURE_TIMESTAMP,
    setup_isolated_env,
    snapshot_dir_mtimes,
)


async def _run_p1_for_harness(harness: HarnessName, tmp_path: Path) -> None:
    await verify_harness_probe(harness)
    svc, broker, _ = await make_step4_broker(
        tmp_path / harness, project_id=f"mcp-par-{harness}"
    )
    try:
        runner = build_live_harness_runner(harness)
        res = await runner.run_turn(
            AgentTurnRequest(
                run_id=f"run-par-{harness}",
                agent_id="ontology-first-mate",
                step="step4",
                role_kind="coord",
                broker_url=broker.coord_url,
                role_token=broker.coord_token,
                prompt=(
                    "Call ground_documents to inspect the custody markdown, call "
                    "propose_ontology_delta to stage CustodyCashSweep, and summarize."
                ),
                output_schema=Step4CoordinatorOutput,
            )
        )
        assert isinstance(res.structured_output, Step4CoordinatorOutput)
    finally:
        await broker.stop()
        svc.close()


async def _run_p2_for_harness(
    harness: HarnessName, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await verify_harness_probe(harness)
    env = setup_isolated_env(tmp_path / harness, monkeypatch, preserve_live_auth=True)
    host_before = snapshot_dir_mtimes(env.host_local_opendv)

    canary_secret = f"LIVE-PARITY-CANARY-{harness}-DO-NOT-LEAK"
    monkeypatch.setenv("OPENDV_TEST_CANARY", canary_secret)

    copy_public_am(env.ws, ("am_sec_treasury_ibor.sqlite", "am_stewardship_domain_notes.md"))
    svc = env.make_service(harness=None)
    try:
        svc.update_settings(
            WorkspaceSettings(
                harness_provider=harness,
                secret_backend="user_state_file",
                cegar_policy="fast",
                timeout_seconds=180,
                model_overrides=pinned_models(harness),
                updated_at=FIXTURE_TIMESTAMP,
            )
        )
        svc.set_secret("LIVE_PARITY_CANARY", canary_secret)

        pid = f"parity-am-{harness}"
        proj = svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="asset_mgmt"))
        initial_rev = proj.active_ontology_rev_id
        assert initial_rev is not None

        sqlite_sum = svc.attach_source(
            pid,
            SourceAttachReq(
                kind="sqlite",
                uri_or_filename="public_am/am_sec_treasury_ibor.sqlite",
                selected_tables=["institutional_filers"],
            ),
        )
        svc.attach_source(
            pid,
            SourceAttachReq(
                kind="markdown",
                uri_or_filename="public_am/am_stewardship_domain_notes.md",
            ),
        )

        run4 = await svc.start_ontology_construction(
            pid,
            OntologyConstructReq(
                hint="Focus on institutional_filers only; keep output concise."
            ),
        )
        run4 = await resolve_svc_ontology_holds(svc, pid, run4.run_id)
        assert run4.status == "COMPLETED"
        assert svc.get_project(pid).active_ontology_rev_id == initial_rev
        assert canary_secret not in event_logs_text(svc, pid, run4.run_id)

        commit_ops = [
            AddConcept(
                concept_uri="urn:asset_mgmt:InstitutionalFiler",
                concept_name="Institutional Filer",
                description="Registered institutional manager filing Form 13F.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_default="SEC_CIK",
                attributes=[
                    ConceptAttribute(
                        name="filer_cik",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    ),
                    ConceptAttribute(
                        name="filer_name",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=False,
                        is_pii=False,
                    ),
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id=sqlite_sum.source_id,
                        table_id=f"{sqlite_sum.source_id}:institutional_filers",
                        col_name="filer_cik",
                    )
                ],
            )
        ]
        exclusions = build_accountability_exclusions(
            svc, pid, commit_ops, base_revision_id=initial_rev
        )
        svc.commit_ontology(
            pid,
            OntologyCommitReq(
                operations=commit_ops,
                base_revision_id=initial_rev,
                rationale=f"Steward commits grounded InstitutionalFiler for {harness} parity.",
                confirmed_exclusions=exclusions,
            ),
        )

        run6 = await svc.build_vault(pid, VaultBuildReq(policy="fast"))
        run6 = await resolve_svc_vault_holds(svc, pid, run6.run_id)
        assert canary_secret not in event_logs_text(svc, pid, run6.run_id)

        vault_ir = svc.get_vault_ir(pid)
        assert len(vault_ir.hubs) >= 1
        assert svc.verify_vault(pid).passed is True

        bundle = svc.compile_target(
            pid, StorageCompileReq(target_id="duckdb_local", verify_runtime=True)
        )
        assert bundle.artifacts
        mig = svc.migrate_target(pid, StorageTargetReq(target_id="duckdb_local"))
        assert mig.verified and mig.rows_loaded >= 1

        hub_name = vault_ir.hubs[0].hub_name
        res = svc.query_target(
            pid, SqlQueryReq(sql=f"SELECT COUNT(*) AS cnt FROM raw_vault.{hub_name}")
        )
        assert int(res.rows[0][0] or 0) >= 1
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == host_before


@pytest.mark.live_provider
@pytest.mark.live_parity
@pytest.mark.asyncio
async def test_live_parity_probe_and_step4_mcp_broker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P-1: Tier-2 probe + 1-turn Step-4 MCP broker contract across all resolved harnesses."""
    setup_isolated_env(tmp_path / "env", monkeypatch, preserve_live_auth=True)
    harnesses = resolve_parity_harnesses()
    failures: list[str] = []
    for harness in harnesses:
        try:
            await _run_p1_for_harness(harness, tmp_path)
        except Exception as exc:
            failures.append(f"[{harness}] {type(exc).__name__}: {exc}")
    assert not failures, (
        f"P-1 parity failed across harnesses {harnesses}:\n" + "\n".join(failures)
    )


@pytest.mark.live_provider
@pytest.mark.live_parity
@pytest.mark.asyncio
async def test_live_parity_minimal_stage2_to_duckdb_and_canary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P-2: 1-table institutional_filers Stage 2 -> Stage 3 fast -> DuckDB + canary across harnesses."""
    harnesses = resolve_parity_harnesses()
    failures: list[str] = []
    for harness in harnesses:
        try:
            await _run_p2_for_harness(harness, tmp_path, monkeypatch)
        except Exception as exc:
            failures.append(f"[{harness}] {type(exc).__name__}: {exc}")
    assert not failures, (
        f"P-2 parity failed across harnesses {harnesses}:\n" + "\n".join(failures)
    )
