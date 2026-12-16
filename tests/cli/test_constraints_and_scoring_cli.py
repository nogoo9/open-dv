"""Contract, parity, gating, bounds, and MCP tests for `opendv constraints` and `opendv score`."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from opendv.cli.main import build_cli_app
from opendv.cli.mcp_stdio import create_mcp_stdio_server
from opendv.models import CliEnvelope, CliExitCode, ErrorCode, OpenDVError, ProblemDetails
from opendv.models.diagnostics import AntiPatternJustification
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    RunStateRecord,
    WaveMutation,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import RunStateResp
from opendv.models.wire_dtos_vault import AttemptSnapshotSpec
from opendv.service.vault_analysis_svc import VaultAnalysisService
from opendv.service.workflows._run_telemetry import record_run_state
from opendv.verifier.l1_codemods import run_l1_codemods
from tests.api.test_visibility_routes import _seed_project
from tests.cli._cli_test_helpers import run_loopback_api_server


def _build_stateless_fixtures(
    tmp_path: Path,
    *,
    with_waiver: bool = False,
    extra_sats: int = 0,
) -> tuple[Path, Path, Path, Path, Path, DraftVaultIR, CertifiedVaultIR]:
    source_id = "src1"
    table_id = "src1:orders"
    sats = [
        DraftSatelliteSpec(
            sat_name="sat_order_core",
            sat_kind="STANDARD",
            parent_name="hub_order",
            source_bindings=[
                DraftSourceBinding(
                    source_id=source_id,
                    table_id=table_id,
                    col_mappings={"amount": "amount"},
                )
            ],
            attributes=[
                DraftField(
                    name="amount",
                    logical_type="INT32",
                    nullable=True,
                    is_pii=False,
                )
            ],
        )
    ]
    triage = [
        ColumnTriageEntry(
            table_id=table_id,
            col_name="order_id",
            disposition="MODELED",
            target_ref="hub_order.order_id",
        ),
        ColumnTriageEntry(
            table_id=table_id,
            col_name="amount",
            disposition="MODELED",
            target_ref="sat_order_core.amount",
        ),
    ]
    for idx in range(extra_sats):
        sname = f"sat_order_ext_{idx:03d}"
        cname = f"attr_{idx:03d}"
        sats.append(
            DraftSatelliteSpec(
                sat_name=sname,
                sat_kind="STANDARD",
                parent_name="hub_order",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={cname: cname},
                    )
                ],
                attributes=[
                    DraftField(
                        name=cname,
                        logical_type="INT32",
                        nullable=True,
                        is_pii=False,
                    )
                ],
            )
        )
        triage.append(
            ColumnTriageEntry(
                table_id=table_id,
                col_name=cname,
                disposition="MODELED",
                target_ref=f"{sname}.{cname}",
            )
        )

    key_tier = "TIER_3_LOCAL_SCOPED" if with_waiver else "TIER_1_GLOBAL_STANDARD"
    draft = DraftVaultIR(
        project_id="stateless-p1",
        wave_number=1,
        ontology_version="1.0.0",
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier=key_tier,
                business_keys=[
                    BusinessKeyPart(
                        table_id=table_id,
                        col_name="order_id",
                        source_id=source_id,
                        key_tier=key_tier,
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            )
        ],
        satellites=sats,
        column_triage=triage,
    )
    profiles = [
        SourceProfile(
            source_id=source_id,
            schema_fingerprint="fp-src1",
            table_count=1,
            tables=[
                TableProfile(
                    table_id=table_id,
                    table_name="orders",
                    row_count_est=100,
                    columns=[
                        ColumnProfile(
                            col_name="order_id",
                            sql_type="VARCHAR",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=100,
                        ),
                        ColumnProfile(
                            col_name="amount",
                            sql_type="INTEGER",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=50,
                        ),
                    ],
                )
            ],
        )
    ]
    ontology = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="orders_test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:test:Order",
                concept_name="Order",
                description="Customer order",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="order_id",
                    )
                ],
            )
        ],
    )
    _, cert_ir, _ = run_l1_codemods(draft, profiles=profiles)
    if with_waiver:
        cert_ir = cert_ir.model_copy(
            update={
                "justifications": [
                    AntiPatternJustification(
                        waiver_id="W-1",
                        rule_id="DV-AP-003",
                        entity_name="hub_order",
                        rationale="Verified local-scoped key tier for Wave 1.",
                        actor="human",
                    ),
                ]
            }
        )

    ir_path = tmp_path / "vault_ir.json"
    draft_path = tmp_path / "draft_ir.json"
    prof_path = tmp_path / "profiles.json"
    ont_path = tmp_path / "ontology.json"
    patches_path = tmp_path / "patches.json"

    ir_path.write_text(cert_ir.model_dump_json(), encoding="utf-8")
    draft_path.write_text(draft.model_dump_json(), encoding="utf-8")
    prof_path.write_text(
        json.dumps([p.model_dump(mode="json") for p in profiles]), encoding="utf-8"
    )
    ont_path.write_text(ontology.model_dump_json(), encoding="utf-8")
    patches_path.write_text(
        json.dumps(
            [
                {
                    "patch_id": "p-type",
                    "title": "Widen amount to DECIMAL(18,2)",
                    "ops": [
                        {
                            "operator": "WIDEN_TYPE_TO_DECIMAL",
                            "sat_name": "sat_order_core",
                            "params": {
                                "target_column": "amount",
                                "precision": "18",
                                "scale": "2",
                            },
                        }
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    return ir_path, draft_path, prof_path, ont_path, patches_path, draft, cert_ir


def _parse_mcp_problem(exc: BaseException) -> ProblemDetails:
    txt = str(exc)
    return ProblemDetails.model_validate_json(txt[txt.find("{") :])


def _decode_mcp(res: Any) -> Any:
    assert not res.is_error, f"Unexpected MCP error: {res.content}"
    if res.structured_content is not None:
        return res.structured_content.get("result", res.structured_content)
    return json.loads(res.content[0].text)


def test_constraints_and_scoring_cli_stateless_and_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise spec, stateless --ir, flag conflicts, --min-score/--ignore-waivers, and simulate."""
    monkeypatch.delenv("OPENDV_API_URL", raising=False)
    ir_path, draft_path, prof_path, ont_path, patches_path, _, cert_ir = _build_stateless_fixtures(
        tmp_path, with_waiver=True
    )
    runner = CliRunner()
    app = build_cli_app()

    # 1. Spec commands (JSON & plain)
    r_cspec = runner.invoke(app, ["--json", "constraints", "spec"])
    assert r_cspec.exit_code == 0, r_cspec.output
    assert len(json.loads(r_cspec.output)["data"]["rules"]) == 13

    r_sspec = runner.invoke(app, ["--json", "score", "spec"])
    assert r_sspec.exit_code == 0, r_sspec.output
    assert len(json.loads(r_sspec.output)["data"]["pillars"]) == 6

    # 2. Stateless --ir analyze & evaluate parity with VaultAnalysisService
    r_ca = runner.invoke(
        app,
        [
            "--json",
            "constraints",
            "analyze",
            "--ir",
            str(ir_path),
            "--profile",
            str(prof_path),
            "--ontology",
            str(ont_path),
        ],
    )
    assert r_ca.exit_code == 0, r_ca.output
    ca_data = json.loads(r_ca.output)["data"]
    assert ca_data["freshness"] is None
    assert ca_data["page"] is None
    svc = VaultAnalysisService()
    expected_ca = svc.analyze_stateless(
        ir_path, profile_path=prof_path, ontology_path=ont_path
    ).model_dump(mode="json")
    assert ca_data == expected_ca

    # 3. Mixing --ir with --project or --api-url fails with SYNTAX_INVALID_ARGUMENT
    for bad_args in (
        ["--json", "constraints", "analyze", "--ir", str(ir_path), "--project", "p1"],
        ["--api-url", "http://127.0.0.1:8420", "--json", "constraints", "analyze", "--ir", str(ir_path)],
        ["--json", "constraints", "analyze"],
        ["--json", "score", "evaluate", "--ir", str(ir_path), "--project", "p1"],
        ["--api-url", "http://127.0.0.1:8420", "--json", "score", "evaluate", "--ir", str(ir_path)],
        ["--json", "score", "evaluate"],
        ["--api-url", "http://127.0.0.1:8420", "--json", "score", "simulate", "--patches", str(patches_path)],
    ):
        r_bad = runner.invoke(app, bad_args)
        assert r_bad.exit_code == int(CliExitCode.VALIDATION_ERROR), bad_args
        assert json.loads(r_bad.output)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    # 4. --min-score & --ignore-waivers gating
    gov_eval = svc.evaluate_stateless(ir_path, profile_path=prof_path, ontology_path=ont_path)
    raw_eval = svc.evaluate_stateless(
        ir_path, profile_path=prof_path, ontology_path=ont_path, ignore_waivers=True
    )
    assert gov_eval.report.overall_score > raw_eval.report.overall_score
    mid_threshold = (gov_eval.report.overall_score + raw_eval.report.overall_score) / 2.0

    r_pass = runner.invoke(
        app,
        [
            "--json",
            "score",
            "evaluate",
            "--ir",
            str(ir_path),
            "--profile",
            str(prof_path),
            "--ontology",
            str(ont_path),
            "--min-score",
            str(mid_threshold),
        ],
    )
    assert r_pass.exit_code == 0, r_pass.output

    r_fail = runner.invoke(
        app,
        [
            "--json",
            "score",
            "evaluate",
            "--ir",
            str(ir_path),
            "--profile",
            str(prof_path),
            "--ontology",
            str(ont_path),
            "--ignore-waivers",
            "--min-score",
            str(mid_threshold),
        ],
    )
    assert r_fail.exit_code == int(CliExitCode.VALIDATION_ERROR)
    fail_env = CliEnvelope.model_validate_json(r_fail.output)
    assert fail_env.ok is False
    assert fail_env.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert isinstance(fail_env.data, dict)
    assert fail_env.data["overall_score"] == raw_eval.report.overall_score

    # 5. Stateless simulate: APPLIED_VERIFIED, UNSIMULATABLE_NO_DRAFT_IR, UNSIMULATABLE_STALE_DRAFT
    r_sim_ok = runner.invoke(
        app,
        [
            "--json",
            "score",
            "simulate",
            "--draft-ir",
            str(draft_path),
            "--profile",
            str(prof_path),
            "--ontology",
            str(ont_path),
            "--patches",
            str(patches_path),
        ],
    )
    assert r_sim_ok.exit_code == 0, r_sim_ok.output
    sim_ok_data = json.loads(r_sim_ok.output)["data"]
    assert sim_ok_data["status"] == "READY"
    assert sim_ok_data["results"][0]["status"] == "APPLIED_VERIFIED"

    r_sim_nodraft = runner.invoke(
        app,
        ["--json", "score", "simulate", "--patches", str(patches_path)],
    )
    assert r_sim_nodraft.exit_code == 0, r_sim_nodraft.output
    assert json.loads(r_sim_nodraft.output)["data"]["status"] == "UNSIMULATABLE_NO_DRAFT_IR"

    stale_ir_path = tmp_path / "stale_ir.json"
    stale_ir = cert_ir.model_copy(update={"ontology_version": "9.9.9"})
    stale_ir_path.write_text(stale_ir.model_dump_json(), encoding="utf-8")
    r_sim_stale = runner.invoke(
        app,
        [
            "--json",
            "score",
            "simulate",
            "--draft-ir",
            str(draft_path),
            "--ir",
            str(stale_ir_path),
            "--patches",
            str(patches_path),
        ],
    )
    assert r_sim_stale.exit_code == 0, r_sim_stale.output
    assert json.loads(r_sim_stale.output)["data"]["status"] == "UNSIMULATABLE_STALE_DRAFT"


def test_managed_rest_cli_parity_and_simulate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify managed CLI (--project) matches --api-url REST and simulates active draft IR."""
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))

    svc, _, wid = _seed_project(tmp_path)
    # Seed matching DraftVaultIR + CertifiedVaultIR for managed score simulate
    srcs = svc.list_sources("proj-vis")
    sid = srcs[0].source_id
    tid = svc.list_tables_index("proj-vis")[0].table_id
    draft_ir = DraftVaultIR(
        project_id="proj-vis",
        wave_number=1,
        ontology_version="1",
        hubs=[
            DraftHubSpec(
                hub_name="hub_customer",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name="cust_id",
                        source_id=sid,
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=sid,
                        table_id=tid,
                        col_mappings={"cust_id": "cust_id"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_customer_core",
                sat_kind="STANDARD",
                parent_name="hub_customer",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=sid,
                        table_id=tid,
                        col_mappings={"tier_code": "tier_code"},
                    )
                ],
                attributes=[
                    DraftField(name="tier_code", logical_type="INT32", nullable=True, is_pii=False)
                ],
            )
        ],
        column_triage=[
            ColumnTriageEntry(
                table_id=tid,
                col_name="cust_id",
                disposition="MODELED",
                target_ref="hub_customer.cust_id",
            ),
            ColumnTriageEntry(
                table_id=tid,
                col_name="tier_code",
                disposition="MODELED",
                target_ref="sat_customer_core.tier_code",
            ),
        ],
    )
    prof_env = svc.get_artifact("proj-vis", kind=ArtifactKind.SOURCE_PROFILE, key=sid)
    assert prof_env is not None
    profiles = [SourceProfile.model_validate(prof_env.payload)]
    _, aligned_cert_ir, _ = run_l1_codemods(draft_ir, profiles=profiles)
    cert_payload = aligned_cert_ir.model_dump(mode="json")
    view = svc.project_service.get_project_view("proj-vis")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-vis",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ir-rev-sim",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid,
                    run_id="run-sim-1",
                    content_sha256=sha256_jcs(cert_payload),
                    payload=cert_payload,
                    metadata=RevisionMetadata(actor="human", reason="align ir for sim"),
                )
            ],
            project_updates=ProjectHeadUpdate(active_vault_ir_rev_id="ir-rev-sim"),
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wid,
                    active_vault_ir_rev_id="ir-rev-sim",
                    certification_status="CERTIFIED",
                )
            ],
        )
    )
    record_run_state(
        svc.runtime_store,
        "proj-vis",
        RunStateResp(
            run_id="run-sim-1",
            project_id="proj-vis",
            step="step6",
            status="RUNNING",
            policy="balanced",
            phase="gates",
            attempt=1,
            budget_turns_used=1,
            budget_tokens_used=10,
            last_seq=1,
        ),
    )
    snap = AttemptSnapshotSpec(
        attempt=1,
        ir_sha256=sha256_jcs(draft_ir.model_dump(mode="json")),
        draft_ir=draft_ir,
    )
    svc.runtime_store.upsert_run_state(
        RunStateRecord(
            project_id="proj-vis",
            run_id="run-sim-1",
            seq=1,
            record_kind="attempt_snapshot",
            payload_json=snap.model_dump_json(),
            updated_at="2026-01-01T00:00:00Z",
        )
    )
    patches_path = tmp_path / "managed_patches.json"
    patches_path.write_text(
        json.dumps(
            [
                {
                    "patch_id": "p-tier",
                    "ops": [
                        {
                            "operator": "WIDEN_TYPE_TO_DECIMAL",
                            "sat_name": "sat_customer_core",
                            "params": {
                                "target_column": "tier_code",
                                "precision": "18",
                                "scale": "2",
                            },
                        }
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )

    runner = CliRunner()
    app = build_cli_app()
    try:
        with run_loopback_api_server(svc) as api_url:
            for cmd in (
                ["constraints", "analyze", "--project", "proj-vis", "--no-commitments", "--limit", "10"],
                ["score", "evaluate", "--project", "proj-vis", "--limit", "10"],
            ):
                r_local = runner.invoke(app, ["--json", *cmd])
                r_remote = runner.invoke(app, ["--api-url", api_url, "--json", *cmd])
                assert r_local.exit_code == 0, r_local.output
                assert r_remote.exit_code == 0, r_remote.output
                assert json.loads(r_local.output)["data"] == json.loads(r_remote.output)["data"]

            r_sim = runner.invoke(
                app,
                ["--json", "score", "simulate", "--project", "proj-vis", "--patches", str(patches_path)],
            )
            assert r_sim.exit_code == 0, r_sim.output
            sim_data = json.loads(r_sim.output)["data"]
            assert sim_data["status"] == "READY"
            assert sim_data["results"][0]["status"] == "APPLIED_VERIFIED"

            async def _check_managed_mcp() -> None:
                mcp_srv = create_mcp_stdio_server(
                    profile="project",
                    capability="read_only",
                    project_id="proj-vis",
                    workspace_root=tmp_path / "ws",
                    state_dir=state_root,
                    service=svc,
                )
                vc = _decode_mcp(await mcp_srv.call_tool("vault_constraints", {"limit": 10}))
                assert len(vc["report"]["evo_guarantees"]) == 8
                vs = _decode_mcp(await mcp_srv.call_tool("vault_score", {"limit": 10}))
                assert len(vs["report"]["pillars"]) == 6
                vsim = _decode_mcp(
                    await mcp_srv.call_tool(
                        "vault_simulate",
                        {"patches": json.loads(patches_path.read_text(encoding="utf-8"))},
                    )
                )
                assert vsim["status"] == "READY"
                assert vsim["results"][0]["status"] == "APPLIED_VERIFIED"

            asyncio.run(_check_managed_mcp())
    finally:
        svc.close()


def test_bounded_io_limits_null_byte_and_invalid_utf8(tmp_path: Path) -> None:
    """Enforce 32 MiB per-file, 64 MiB cumulative, \\x00 parent guard, and invalid UTF-8 check."""
    svc = VaultAnalysisService()
    allowed = tmp_path / "allowed"
    allowed.mkdir()

    # 1. Null byte in parent directory fails cleanly with SYNTAX_INVALID_ARGUMENT
    with pytest.raises(OpenDVError) as exc_null:
        svc.analyze_stateless(allowed / "bad\x00dir" / "ir.json")
    assert exc_null.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # 2. Invalid UTF-8 file fails cleanly with SYNTAX_INVALID_ARGUMENT
    bad_utf8 = allowed / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x80")
    with pytest.raises(OpenDVError) as exc_utf8:
        svc.analyze_stateless(bad_utf8, allowed_roots=[allowed])
    assert exc_utf8.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    # 3. Single file > 32 MiB fails with ARCHIVE_SIZE_LIMIT_EXCEEDED
    oversize = allowed / "too_big.json"
    with oversize.open("wb") as fh:
        fh.seek(33_554_432)
        fh.write(b" ")
    with pytest.raises(OpenDVError) as exc_32m:
        svc.analyze_stateless(oversize, allowed_roots=[allowed])
    assert exc_32m.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 4. Cumulative > 64 MiB across three valid-sized (< 32 MiB) inputs fails with ARCHIVE_SIZE_LIMIT_EXCEEDED
    ir_path, _, _, ont_path, _, _, _ = _build_stateless_fixtures(allowed)
    pad = " " * 25_000_000
    f1 = allowed / "ir_25m.json"
    f2 = allowed / "prof_25m.json"
    f3 = allowed / "ont_25m.json"
    f1.write_text(ir_path.read_text(encoding="utf-8") + pad, encoding="utf-8")
    f2.write_text("[]" + pad, encoding="utf-8")
    f3.write_text(ont_path.read_text(encoding="utf-8") + pad, encoding="utf-8")
    with pytest.raises(OpenDVError) as exc_64m:
        svc.analyze_stateless(
            f1,
            profile_path=f2,
            ontology_path=f3,
            allowed_roots=[allowed],
        )
    assert exc_64m.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED


def test_mcp_analysis_containment_pagination_and_64k_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify --profile analysis containment, pagination bounds, and 64 KiB payload cap."""
    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "home"))
    allowed_dir = tmp_path / "allowed"
    outside_dir = tmp_path / "outside"
    allowed_dir.mkdir()
    outside_dir.mkdir()

    ir_path, draft_path, prof_path, ont_path, patches_path, _, _ = _build_stateless_fixtures(
        allowed_dir, extra_sats=0
    )
    outside_ir = outside_dir / "outside_ir.json"
    outside_ir.write_text(ir_path.read_text(encoding="utf-8"), encoding="utf-8")

    # Build a large IR whose unfiltered payload exceeds 65,536 bytes to verify truncation descriptor
    big_dir = allowed_dir / "big"
    big_dir.mkdir()
    big_ir_path, _, _, _, _, _, _ = _build_stateless_fixtures(big_dir, extra_sats=60)

    async def _run() -> None:
        srv = create_mcp_stdio_server(
            profile="analysis",
            capability="read_only",
            allow_roots=[allowed_dir],
            workspace_root=allowed_dir,
            state_dir=tmp_path / "state",
        )
        # 1. Path containment rejects outside_dir
        with pytest.raises(ToolError) as exc_out:
            await srv.call_tool("constraints_analyze", {"ir_path": str(outside_ir)})
        assert _parse_mcp_problem(exc_out.value).error_code in (
            ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

        # 2. Pagination bounds (limit > 100 rejected)
        with pytest.raises(ToolError) as exc_lim:
            await srv.call_tool("constraints_analyze", {"ir_path": str(ir_path), "limit": 101})
        assert _parse_mcp_problem(exc_lim.value).error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        # 3. Happy path stateless analysis & simulation
        ca = _decode_mcp(
            await srv.call_tool(
                "constraints_analyze",
                {
                    "ir_path": str(ir_path),
                    "profile_path": str(prof_path),
                    "ontology_path": str(ont_path),
                },
            )
        )
        assert all(item["kind"] == "RISK" for item in ca["items"])

        sc = _decode_mcp(
            await srv.call_tool(
                "score_evaluate",
                {
                    "ir_path": str(ir_path),
                    "profile_path": str(prof_path),
                    "ontology_path": str(ont_path),
                },
            )
        )
        assert len(sc["report"]["pillars"]) == 6

        patches_payload = json.loads(patches_path.read_text(encoding="utf-8"))
        sim = _decode_mcp(
            await srv.call_tool(
                "simulate_patch_plan",
                {
                    "draft_ir_path": str(draft_path),
                    "ir_path": str(ir_path),
                    "profile_path": str(prof_path),
                    "patches": patches_payload,
                },
            )
        )
        assert sim["status"] == "READY"
        assert sim["results"][0]["status"] == "APPLIED_VERIFIED"

        # 4. > 65,536-byte payload returns bounded truncation descriptor
        big_res = _decode_mcp(
            await srv.call_tool(
                "constraints_analyze",
                {"ir_path": str(big_ir_path), "include_commitments": True, "limit": 100},
            )
        )
        assert big_res["truncated"] is True
        assert big_res["total_bytes"] > 65_536

    asyncio.run(_run())


def test_score_brief_and_horizon_ratify_cli_and_mcp_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `opendv score brief`, `--run`-less `vault horizon` guards, and `vault_brief` MCP."""
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    monkeypatch.setenv("OPENDV_HOME", str(tmp_path / "ws"))
    monkeypatch.delenv("OPENDV_API_URL", raising=False)

    ir_path, _, prof_path, ont_path, _, _, _ = _build_stateless_fixtures(tmp_path)
    runner = CliRunner()
    app = build_cli_app()

    # 1. `opendv score brief` fails closed without harness and rejects invalid flag combinations
    with monkeypatch.context() as mp:
        mp.setenv("PATH", "")
        for env_key in (
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "OPENDV_CLAUDE_BIN",
            "OPENDV_AGY_BIN",
            "CLAUDE_CODE_USE_BEDROCK",
        ):
            mp.delenv(env_key, raising=False)
        r_no_harness = runner.invoke(
            app,
            [
                "--json",
                "score",
                "brief",
                "--ir",
                str(ir_path),
                "--profile",
                str(prof_path),
                "--ontology",
                str(ont_path),
            ],
        )
    assert r_no_harness.exit_code != 0
    assert json.loads(r_no_harness.output)["error_code"] in (
        ErrorCode.AGENT_NOT_CONFIGURED.value,
        ErrorCode.DRIVER_MISSING.value,
    )

    for bad_brief in (
        ["--json", "score", "brief", "--project", "p1", "--workspace", str(tmp_path)],
        ["--json", "score", "brief", "--ir", str(ir_path), "--project", "p1"],
    ):
        r_bad = runner.invoke(app, bad_brief)
        assert r_bad.exit_code == int(CliExitCode.VALIDATION_ERROR)
        assert json.loads(r_bad.output)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    # 2. `--run`-less `opendv vault horizon` rejects steer/revert/--wait/missing brk_code
    svc, _, _ = _seed_project(tmp_path)
    try:
        for bad_hor in (
            ["--json", "vault", "horizon", "--project", "proj-vis", "--action", "steer", "--brk-code", "BRK-01"],
            ["--json", "vault", "horizon", "--project", "proj-vis", "--action", "revert", "--brk-code", "BRK-01"],
            ["--json", "vault", "horizon", "--project", "proj-vis", "--action", "accept", "--brk-code", "BRK-01", "--wait"],
            ["--json", "vault", "horizon", "--project", "proj-vis", "--action", "accept"],
        ):
            r_h = runner.invoke(app, bad_hor)
            assert r_h.exit_code == int(CliExitCode.VALIDATION_ERROR), bad_hor
            assert json.loads(r_h.output)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

        # 3. `vault_brief` MCP tool denied under `read_only` and available under `agent_stage`
        async def _check_mcp() -> None:
            ro_srv = create_mcp_stdio_server(
                profile="project",
                capability="read_only",
                project_id="proj-vis",
                workspace_root=tmp_path / "ws",
                state_dir=state_root,
                service=svc,
            )
            assert "vault_brief" not in {t.name for t in await ro_srv.list_tools()}
            with pytest.raises(ToolError) as exc_ro:
                await ro_srv.call_tool("vault_brief", {})
            assert _parse_mcp_problem(exc_ro.value).error_code == ErrorCode.CAPABILITY_DENIED

            ag_srv = create_mcp_stdio_server(
                profile="project",
                capability="agent_stage",
                project_id="proj-vis",
                workspace_root=tmp_path / "ws",
                state_dir=state_root,
                service=svc,
            )
            assert "vault_brief" in {t.name for t in await ag_srv.list_tools()}

        asyncio.run(_check_mcp())
    finally:
        svc.close()
