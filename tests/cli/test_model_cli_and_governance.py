"""Tests for stateless `opendv model {spec,profile,verify,run}` and governance CLI parity."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from opendv.agents.ports import AgentTurnRequest, AgentTurnResult
from opendv.cli._client import CliClient
from opendv.cli._output import CliGlobalOptions
from opendv.cli.main import app, main
from opendv.modeling.token_utils import count_tokens
from opendv.models import (
    BusinessKeyPart,
    CanonicalBusinessConcept,
    ClarificationQuestion,
    CliEnvelope,
    CliExitCode,
    ColumnTriageEntry,
    ConceptAttribute,
    ConceptTableBinding,
    DocumentMap,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    ErrorCode,
    GraphAOntology,
    HarnessProvider,
    HoldAnswersReq,
    HorizonCriticVerdict,
    ModelingPreferences,
    OpenDVError,
    PII_TOKEN_RE,
    ProfileBundle,
    ProjectInitReq,
    ProjectSettingsUpdateReq,
    ScanApprovalReq,
    SemanticCriticVerdict,
    SourceAttachReq,
    VaultBuildReq,
)
from opendv.service import OpenDVService
from opendv.service.workflows._discovery_run import Step4CoordinatorOutput
from opendv.service.workflows.modeling_stateless import profile_sources_stateless
from tests.cli._cli_test_helpers import (
    build_account_ontology,
    build_account_ontology_yaml,
    run_loopback_api_server,
    sample_question,
)
from tests.helpers import write_fake_agy_wrapper

_RUNNER = CliRunner()


def _invoke_cli(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
) -> tuple[int, str, dict[str, Any] | None]:
    result = _RUNNER.invoke(app, args, env=env)
    parsed: dict[str, Any] | None = None
    if "--json" in args and result.stdout.strip():
        parsed = json.loads(result.stdout)
        CliEnvelope.model_validate(parsed)
    return result.exit_code, result.stdout, parsed


def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work_dir: Path) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    state_root = tmp_path / "user_state"
    state_root.mkdir(parents=True, exist_ok=True)
    state_dir = state_root / "opendv"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(work_dir / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_root))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(state_root))
    monkeypatch.delenv("OPENDV_WORKSPACE_ROOTS", raising=False)
    monkeypatch.chdir(work_dir)
    return state_dir


def _build_valid_account_draft(
    project_id: str,
    source_id: str,
    table_id: str,
    *,
    include_email_pii: bool = False,
    use_surrogate_bk: bool = False,
    missing_triage: bool = False,
    hold_question: ClarificationQuestion | None = None,
) -> DraftVaultIR:
    bk_col = "row_id" if use_surrogate_bk else "account_id"
    triage: list[ColumnTriageEntry] = []
    if not missing_triage:
        triage = [
            ColumnTriageEntry(
                table_id=table_id,
                col_name=bk_col,
                disposition="MODELED",
                target_ref="hub_account",
                rationale="Business key",
            ),
            ColumnTriageEntry(
                table_id=table_id,
                col_name="account_name",
                disposition="MODELED",
                target_ref="sat_account_core",
                rationale="Descriptive attribute",
            ),
            ColumnTriageEntry(
                table_id=table_id,
                col_name="status",
                disposition="MODELED",
                target_ref="sat_account_core",
                rationale="Status attribute",
            ),
        ]
        if use_surrogate_bk:
            triage.append(
                ColumnTriageEntry(
                    table_id=table_id,
                    col_name="account_id",
                    disposition="MODELED",
                    target_ref="sat_account_core",
                    rationale="Alternate natural key attribute",
                )
            )
        if include_email_pii:
            triage.append(
                ColumnTriageEntry(
                    table_id=table_id,
                    col_name="email",
                    disposition="MODELED",
                    target_ref="sat_account_pii",
                    rationale="Customer email attribute",
                )
            )

    core_mappings = {"account_name": "account_name", "status": "status"}
    core_attrs = [
        DraftField(
            name="account_name",
            logical_type="UTF8_STRING",
            is_pii=False,
            nullable=False,
        ),
        DraftField(
            name="status",
            logical_type="UTF8_STRING",
            is_pii=False,
            nullable=False,
        ),
    ]
    if use_surrogate_bk:
        core_mappings["account_id"] = "account_id"
        core_attrs.append(
            DraftField(
                name="account_id",
                logical_type="UTF8_STRING",
                is_pii=False,
                nullable=False,
            )
        )
    sats: list[DraftSatelliteSpec] = []
    if include_email_pii:
        sats.append(
            DraftSatelliteSpec(
                sat_name="sat_account_pii",
                sat_kind="PII",
                parent_name="hub_account",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"email": "email"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="email",
                        logical_type="UTF8_STRING",
                        is_pii=True,
                        nullable=False,
                    )
                ],
            )
        )

    sats.insert(
        0,
        DraftSatelliteSpec(
            sat_name="sat_account_core",
            sat_kind="STANDARD",
            parent_name="hub_account",
            source_bindings=[
                DraftSourceBinding(
                    source_id=source_id,
                    table_id=table_id,
                    col_mappings=core_mappings,
                )
            ],
            attributes=core_attrs,
        ),
    )

    return DraftVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id=table_id,
                        col_name=bk_col,
                        source_id=source_id,
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL" if use_surrogate_bk else "IBOR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={bk_col: bk_col},
                    )
                ],
                attributes=[],
            )
        ],
        satellites=sats,
        column_triage=triage,
        pending_clarifications=[hold_question] if hold_question is not None else [],
    )


class _DeterministicModelHarness:
    """Minimal deterministic `AgentHarnessPort` emitting valid INV-05-clean DraftVaultIR."""

    provider_name: HarnessProvider = "agy"

    def __init__(
        self,
        *,
        project_id: str,
        source_id: str,
        table_id: str,
        hold_once: bool = False,
    ) -> None:
        self.project_id = project_id
        self.source_id = source_id
        self.table_id = table_id
        self.hold_once = hold_once
        self._held_runs: set[str] = set()
        self.calls: int = 0

    async def run_turn(
        self,
        request: AgentTurnRequest,
        *,
        event_sink: Any = None,
        scout_dispatcher: Any = None,
    ) -> AgentTurnResult:
        _ = (event_sink, scout_dispatcher)
        self.calls += 1
        out: Any
        if request.step == "step4":
            out = Step4CoordinatorOutput(
                proposed_ops=[],
                clarification_questions=[],
                staged_candidate_ids=[],
                summary="Baseline ontology confirmed.",
            )
        elif request.output_schema is SemanticCriticVerdict:
            out = SemanticCriticVerdict(score=95, findings=[], accepted_waiver_ids=[])
        elif request.output_schema is HorizonCriticVerdict:
            out = HorizonCriticVerdict(
                score=95,
                classification="REASONABLY_STABLE",
                absorbed_natively=[],
                bucket_a_ops=[],
                bucket_b_questions=[],
                bucket_c_watchlist=[],
            )
        else:
            q: ClarificationQuestion | None = None
            if self.hold_once and request.run_id not in self._held_runs:
                self._held_runs.add(request.run_id)
                q = sample_question("q1")
            out = _build_valid_account_draft(
                self.project_id,
                self.source_id,
                self.table_id,
                hold_question=q,
            )
        return AgentTurnResult(
            agent_id=request.agent_id,
            provider="agy",
            model_id="scripted-model",
            text_output=out.model_dump_json(),
            structured_output=out,
        )


def test_stateless_model_spec_and_profile_zero_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stateless `model spec` and `model profile` emit bounded specs/PII-safe bundles with 0 disk."""
    work_dir = tmp_path / "stateless_ws"
    _isolate_env(tmp_path, monkeypatch, work_dir)

    rc, _, spec_env = _invoke_cli(["--json", "model", "spec", "--part", "all"])
    assert rc == 0 and spec_env is not None and spec_env["ok"] is True
    spec_data = spec_env["data"]
    assert {"DraftVaultIR", "DraftHubSpec", "ProfileBundle", "ModelingPreferences"} <= set(
        spec_data["schemas"].keys()
    )
    assert "inv_05" in spec_data["constraints"]
    assert "OMITTED_INTENTIONALLY" in spec_data["constraints"]["column_triage"]
    assert "15" in spec_data["constraints"]["column_triage"]
    assert "ANTI_SILO_VIOLATION" in spec_data["guide_markdown"]
    assert "OMITTED_INTENTIONALLY" in spec_data["guide_markdown"]
    assert count_tokens(spec_data["guide_markdown"]) <= 2500
    assert spec_data["preferences_schema"] == ModelingPreferences.model_json_schema()
    assert not (work_dir / ".opendv").exists()

    sources_dir = tmp_path / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = sources_dir / "crm.sqlite"
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            """
            CREATE TABLE customers (
                customer_code TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                status TEXT NOT NULL,
                tier_code TEXT NOT NULL
            )
            """
        )
        conn.executemany(
            "INSERT INTO customers (customer_code, email, status, tier_code) VALUES (?, ?, ?, ?)",
            [
                ("C001", "alice@example.com", "ACTIVE", "GOLD"),
                ("C002", "bob@example.com", "INACTIVE", "SILVER"),
                ("C003", "carol@example.com", "ACTIVE", "GOLD"),
                ("C004", "dave@example.com", "ACTIVE", "BRONZE"),
                ("C005", "eve@example.com", "INACTIVE", "SILVER"),
            ],
        )
        conn.commit()

    erp_customers = sources_dir / "erp_customers.csv"
    erp_customers.write_text(
        "customer_code,email,segment_code\n"
        "C001,alice@corp.example,ENT\n"
        "C002,bob@corp.example,SMB\n"
        "C003,carol@corp.example,ENT\n"
        "C004,dave@corp.example,SMB\n"
        "C005,eve@corp.example,ENT\n",
        encoding="utf-8",
    )
    erp_orders = sources_dir / "erp_orders.csv"
    erp_orders.write_text(
        "order_id,customer_code,status,currency_code\n"
        "O1,C001,OPEN,USD\n"
        "O2,C002,CLOSED,EUR\n"
        "O3,C001,CLOSED,USD\n"
        "O4,C003,OPEN,GBP\n"
        "O5,C004,OPEN,USD\n",
        encoding="utf-8",
    )
    manifest_yaml = sources_dir / "sources.yaml"
    manifest_yaml.write_text(
        yaml.safe_dump(
            {
                "sources": [
                    {"kind": "csv", "uri": str(erp_customers)},
                    {"kind": "csv", "uri": str(erp_orders)},
                ]
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    sqlite_spec = f"sqlite:{sqlite_path}"
    if os.name == "nt":
        assert ":" in str(sqlite_path)
    bundle_out = tmp_path / "profile_bundle.json"

    rc, _, prof_env = _invoke_cli(
        [
            "--json",
            "model",
            "profile",
            "--source",
            sqlite_spec,
            "--sources-file",
            str(manifest_yaml),
            "--sample-rows",
            "5",
            "--max-questions",
            "2",
            "--questions-offset",
            "0",
            "--out",
            str(bundle_out),
        ]
    )
    assert rc == 0 and prof_env is not None and prof_env["ok"] is True
    assert bundle_out.is_file()
    bundle = ProfileBundle.model_validate_json(bundle_out.read_text(encoding="utf-8"))
    assert len(bundle.profiles) == 3
    assert bundle.pk_containment_overlaps

    email_rows_checked = 0
    for rows in bundle.source_rows_by_table.values():
        for row in rows:
            if "email" in row and row["email"] is not None:
                email_rows_checked += 1
                assert PII_TOKEN_RE.fullmatch(str(row["email"]))
    assert email_rows_checked > 0

    assert bundle.total_candidates >= 3
    assert bundle.returned_count == 2
    assert len(bundle.questions) == 2
    assert bundle.offset == 0
    assert bundle.remaining_count == bundle.total_candidates - 2

    rc, _, page2_env = _invoke_cli(
        [
            "--json",
            "model",
            "profile",
            "--source",
            sqlite_spec,
            "--sources-file",
            str(manifest_yaml),
            "--sample-rows",
            "5",
            "--max-questions",
            "0",
            "--questions-offset",
            "2",
        ]
    )
    assert rc == 0 and page2_env is not None and page2_env["ok"] is True
    page2 = ProfileBundle.model_validate(page2_env["data"])
    assert page2.offset == 2
    assert page2.returned_count == page2.total_candidates - 2
    assert len(page2.questions) == page2.total_candidates - 2
    assert page2.remaining_count == 0
    page1_qids = {q.question_id for q in bundle.questions}
    page2_qids = {q.question_id for q in page2.questions}
    assert page1_qids.isdisjoint(page2_qids)
    assert not (work_dir / ".opendv").exists()
    assert not (tmp_path / ".opendv").exists()


def test_stateless_model_verify_exit_codes_and_inv05(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stateless `model verify` validates drafts, prints full JSON + exit 5 on fail/INV-05."""
    work_dir = tmp_path / "verify_ws"
    _isolate_env(tmp_path, monkeypatch, work_dir)

    csv_path = work_dir / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status,email\n"
        "ACC1,Alpha,OPEN,alpha@example.com\n"
        "ACC2,Beta,CLOSED,beta@example.com\n",
        encoding="utf-8",
    )
    bundle = profile_sources_stateless([f"csv:{csv_path}"], proving_sample_rows=5)
    profile_path = tmp_path / "bundle.json"
    profile_path.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")

    sid = bundle.profiles[0].source_id
    tid = bundle.profiles[0].tables[0].table_id

    req_path = tmp_path / "verify_req.json"
    req_path.write_text(json.dumps({"policy": "balanced"}), encoding="utf-8")

    valid_draft = _build_valid_account_draft("p_verify", sid, tid, include_email_pii=True)
    valid_draft_path = tmp_path / "valid_draft.json"
    valid_draft_path.write_text(valid_draft.model_dump_json(indent=2), encoding="utf-8")

    rc, _, ok_env = _invoke_cli(
        [
            "--json",
            "model",
            "verify",
            "--input",
            str(req_path),
            "--draft-ir",
            str(valid_draft_path),
            "--profile",
            str(profile_path),
        ]
    )
    assert rc == int(CliExitCode.OK)
    assert ok_env is not None and ok_env["ok"] is True
    assert ok_env["data"]["status"] == "CERTIFIED_FAST"
    assert ok_env["data"]["next_action"] == "READY_FOR_DOWNSTREAM"

    missing_triage_draft = _build_valid_account_draft(
        "p_verify", sid, tid, include_email_pii=True, missing_triage=True
    )
    missing_triage_path = tmp_path / "missing_triage.json"
    missing_triage_path.write_text(
        missing_triage_draft.model_dump_json(indent=2), encoding="utf-8"
    )
    rc, stdout_fail, fail_env = _invoke_cli(
        [
            "--json",
            "model",
            "verify",
            "--input",
            str(req_path),
            "--draft-ir",
            str(missing_triage_path),
            "--profile",
            str(profile_path),
        ]
    )
    assert rc == int(CliExitCode.HOLD_OR_UNCERTIFIED)
    assert stdout_fail.strip().startswith("{")
    assert fail_env is not None and fail_env["ok"] is False
    assert fail_env["data"]["status"] == "UNCERTIFIED_DRAFT"
    assert fail_env["data"]["next_action"] == "REPAIR_DRAFT_IR"

    surr_csv = work_dir / "accounts_surrogate.csv"
    surr_csv.write_text(
        "row_id,account_id,account_name,status,email\n"
        "1,ACC1,Alpha,OPEN,alpha@example.com\n"
        "2,ACC2,Beta,CLOSED,beta@example.com\n",
        encoding="utf-8",
    )
    surr_bundle = profile_sources_stateless([f"csv:{surr_csv}"], proving_sample_rows=5)
    surr_profile_path = tmp_path / "surr_bundle.json"
    surr_profile_path.write_text(surr_bundle.model_dump_json(indent=2), encoding="utf-8")
    surr_sid = surr_bundle.profiles[0].source_id
    surr_tid = surr_bundle.profiles[0].tables[0].table_id
    surr_draft = _build_valid_account_draft(
        "p_verify", surr_sid, surr_tid, include_email_pii=True, use_surrogate_bk=True
    )
    surr_draft_path = tmp_path / "surr_draft.json"
    surr_draft_path.write_text(surr_draft.model_dump_json(indent=2), encoding="utf-8")
    rc, _, surr_env = _invoke_cli(
        [
            "--json",
            "model",
            "verify",
            "--input",
            str(req_path),
            "--draft-ir",
            str(surr_draft_path),
            "--profile",
            str(surr_profile_path),
        ]
    )
    assert rc == int(CliExitCode.HOLD_OR_UNCERTIFIED)
    assert surr_env is not None and surr_env["ok"] is False
    assert surr_env["data"]["status"] == "UNCERTIFIED_DRAFT"
    assert surr_env["data"]["next_action"] == "WAIVE_OR_ADJUST_PREFERENCES"
    assert any(
        d["rule_id"] == "DV-AP-003"
        for d in surr_env["data"]["verifier_report"]["v6b_diagnostics"]
    )

    inv05_raw = valid_draft.model_dump(mode="json")
    inv05_raw["hubs"][0]["attributes"] = [
        {
            "name": "account_name",
            "logical_type": "UTF8_STRING",
            "nullable": False,
            "is_pii": False,
        }
    ]
    inv05_path = tmp_path / "inv05_draft.json"
    inv05_path.write_text(json.dumps(inv05_raw, indent=2), encoding="utf-8")
    rc, _, inv05_env = _invoke_cli(
        [
            "--json",
            "model",
            "verify",
            "--input",
            str(req_path),
            "--draft-ir",
            str(inv05_path),
            "--profile",
            str(profile_path),
        ]
    )
    assert rc == int(CliExitCode.HOLD_OR_UNCERTIFIED)
    assert inv05_env is not None and inv05_env["ok"] is False
    assert inv05_env["data"]["status"] == "UNCERTIFIED_DRAFT"
    assert inv05_env["data"]["next_action"] == "REPAIR_DRAFT_IR"
    v1_rules = {
        d["rule_id"] for d in inv05_env["data"]["verifier_report"]["v1_v6_diagnostics"]
    }
    assert "INV-05" in v1_rules

    rc, _, dry_env = _invoke_cli(
        [
            "--json",
            "model",
            "verify",
            "--input",
            str(req_path),
            "--draft-ir",
            str(valid_draft_path),
            "--profile",
            str(profile_path),
            "--dry-run",
        ]
    )
    assert rc == int(CliExitCode.OK)
    assert dry_env is not None and dry_env["ok"] is True
    assert dry_env["data"]["dry_run"] is True
    assert dry_env["data"]["valid"] is True
    assert "verifier_report" not in dry_env["data"]


def test_stateless_model_run_dry_run_guide_security_and_hold_exit5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stateless `model run` enforces --guide containment, override trust, and exit 5/0."""
    work_dir = tmp_path / "run_ws"
    _isolate_env(tmp_path, monkeypatch, work_dir)
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(work_dir))

    csv_path = work_dir / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status\nACC1,Alpha,OPEN\nACC2,Beta,CLOSED\n",
        encoding="utf-8",
    )
    bundle = profile_sources_stateless([f"csv:{csv_path}"], proving_sample_rows=5)
    profile_path = tmp_path / "bundle.json"
    profile_path.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")

    sid = bundle.profiles[0].source_id
    tid = bundle.profiles[0].tables[0].table_id
    req_path = tmp_path / "model_req.json"
    req_path.write_text(
        json.dumps(
            {
                "project_id": "p_run",
                "policy": "balanced",
                "ontology": build_account_ontology().model_dump(mode="json"),
            }
        ),
        encoding="utf-8",
    )

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)
    evil_guide = outside_dir / "evil_guide.md"
    evil_guide.write_text("# Untrusted external guide\n", encoding="utf-8")

    rc, _, err_env = _invoke_cli(
        [
            "--json",
            "model",
            "run",
            "--input",
            str(req_path),
            "--profile",
            str(profile_path),
            "--guide",
            str(evil_guide),
            "--dry-run",
        ]
    )
    assert rc == int(CliExitCode.VALIDATION_ERROR)
    assert err_env is not None and err_env["ok"] is False
    assert err_env["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    trusted_guide = work_dir / "team_guide.md"
    guide_body = "# Trusted Team Guide\nAlways separate PII into sat_*_pii.\n"
    trusted_guide.write_text(guide_body, encoding="utf-8")
    expected_guide_sha = hashlib.sha256(guide_body.encode("utf-8")).hexdigest()

    sentinel_flag = work_dir / "agy_invoked.flag"
    sentinel_script = f"""import pathlib, sys
pathlib.Path({str(sentinel_flag)!r}).write_text("called", encoding="utf-8")
sys.exit(99)
"""
    sentinel_bin = write_fake_agy_wrapper(work_dir, sentinel_script, script_name="sentinel_agy.py")
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(sentinel_bin))

    rc, _, dry_env = _invoke_cli(
        [
            "--json",
            "model",
            "run",
            "--input",
            str(req_path),
            "--profile",
            str(profile_path),
            "--guide",
            str(trusted_guide),
            "--dry-run",
        ]
    )
    assert rc == int(CliExitCode.OK)
    assert dry_env is not None and dry_env["ok"] is True
    assert dry_env["data"]["dry_run"] is True
    assert dry_env["data"]["valid"] is True
    assert dry_env["data"]["guide_sha256"] == expected_guide_sha
    assert not sentinel_flag.exists()

    untrusted_override = work_dir / ".opendv" / "agents" / "dv2-modeling-guide.md"
    untrusted_override.parent.mkdir(parents=True, exist_ok=True)
    untrusted_override.write_text("# Tampered override\n", encoding="utf-8")
    rc, _, untrusted_env = _invoke_cli(
        [
            "--json",
            "model",
            "run",
            "--input",
            str(req_path),
            "--profile",
            str(profile_path),
            "--dry-run",
        ]
    )
    assert rc in (int(CliExitCode.VALIDATION_ERROR), int(CliExitCode.NOT_FOUND))
    assert untrusted_env is not None and untrusted_env["ok"] is False
    assert untrusted_env["error_code"] == ErrorCode.UNTRUSTED_WORKSPACE_OVERRIDE.value

    clean_ws = tmp_path / "clean_run_ws"
    _isolate_env(tmp_path, monkeypatch, clean_ws)
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(clean_ws))

    hold_draft_file = clean_ws / "hold_draft.json"
    cert_draft_file = clean_ws / "cert_draft.json"
    mode_file = clean_ws / "agy_mode.json"
    hold_draft_file.write_text(
        _build_valid_account_draft(
            "p_run", sid, tid, hold_question=sample_question("q1")
        ).model_dump_json(),
        encoding="utf-8",
    )
    cert_draft_file.write_text(
        _build_valid_account_draft("p_run", sid, tid, hold_question=None).model_dump_json(),
        encoding="utf-8",
    )
    mode_file.write_text(json.dumps({"hold": True}), encoding="utf-8")

    fake_agy_script = f"""import json, os, pathlib, sys

args = sys.argv[1:]
schema = {{}}
prompt = ""
for i, a in enumerate(args):
    if a == "--json-schema" and i + 1 < len(args):
        raw = args[i + 1]
        schema = json.loads(pathlib.Path(raw).read_text(encoding="utf-8")) if os.path.isfile(raw) else json.loads(raw)
    elif a.startswith("--print="):
        prompt = a[len("--print="):]
if not prompt and not sys.stdin.isatty():
    prompt = sys.stdin.read()
title = schema.get("title", "")
if "SemanticCriticVerdict" in title or '"title":"SemanticCriticVerdict"' in prompt or '"title": "SemanticCriticVerdict"' in prompt:
    payload = {{"score": 95, "findings": [], "accepted_waiver_ids": []}}
elif "HorizonCriticVerdict" in title or '"title":"HorizonCriticVerdict"' in prompt or '"title": "HorizonCriticVerdict"' in prompt:
    payload = {{
        "score": 95,
        "classification": "REASONABLY_STABLE",
        "absorbed_natively": [],
        "bucket_a_ops": [],
        "bucket_b_questions": [],
        "bucket_c_watchlist": [],
    }}
else:
    hold = json.loads(pathlib.Path({str(mode_file)!r}).read_text(encoding="utf-8"))["hold"]
    src_file = {str(hold_draft_file)!r} if hold else {str(cert_draft_file)!r}
    payload = json.loads(pathlib.Path(src_file).read_text(encoding="utf-8"))
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": json.dumps(payload)}}}}))
"""
    fake_bin = write_fake_agy_wrapper(
        clean_ws, fake_agy_script, script_name="fake_agy_model_run.py"
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(fake_bin))

    rc, _, hold_env = _invoke_cli(
        [
            "--json",
            "model",
            "run",
            "--input",
            str(req_path),
            "--profile",
            str(profile_path),
        ]
    )
    assert rc == int(CliExitCode.HOLD_OR_UNCERTIFIED)
    assert hold_env is not None and hold_env["ok"] is False
    assert hold_env["error_code"] == ErrorCode.HOLD_CHECKPOINTED.value
    assert hold_env["data"]["status"] == "HOLD_CHECKPOINTED"

    mode_file.write_text(json.dumps({"hold": False}), encoding="utf-8")
    rc, _, cert_env = _invoke_cli(
        [
            "--json",
            "model",
            "run",
            "--input",
            str(req_path),
            "--profile",
            str(profile_path),
        ]
    )
    assert rc == int(CliExitCode.OK)
    assert cert_env is not None and cert_env["ok"] is True
    assert cert_env["data"]["status"] == "CERTIFIED"
    assert cert_env["data"]["next_action"] == "READY_FOR_DOWNSTREAM"


def test_settings_project_set_and_vault_status_local_and_http_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `project settings set`, retired `settings project-set`, `vault status`, and `vault waive` parity."""
    ws = tmp_path / "gov_ws"
    state_dir = _isolate_env(tmp_path, monkeypatch, ws)
    csv_path = ws / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status\nACC1,Alpha,OPEN\nACC2,Beta,CLOSED\n",
        encoding="utf-8",
    )

    harness = _DeterministicModelHarness(
        project_id="proj_gov",
        source_id="src_tmp",
        table_id="tbl_tmp",
        hold_once=True,
    )
    svc = OpenDVService(ws, state_dir=state_dir, harness=harness)
    svc.init_project(
        ProjectInitReq(
            project_id="proj_gov",
            domain_namespace="ibor",
            baseline_content=build_account_ontology_yaml(),
            baseline_format="yaml",
        )
    )
    src = svc.attach_source(
        "proj_gov",
        SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)),
    )
    tid = svc.list_tables_index("proj_gov")[0].table_id
    harness.source_id = src.source_id
    harness.table_id = tid

    rc, _, waive_env = _invoke_cli(
        [
            "--json",
            "vault",
            "waive",
            "--project",
            "proj_gov",
            "--rule",
            "DV-AP-009",
            "--entity",
            "sat_bad",
            "--rationale",
            "Accepted legacy PII migration exception for test",
        ]
    )
    assert rc == int(CliExitCode.OK)
    assert waive_env is not None and waive_env["ok"] is True
    assert waive_env["data"]["rule_id"] == "DV-AP-009"
    assert waive_env["data"]["entity_name"] == "sat_bad"
    assert str(waive_env["data"]["waiver_id"]).startswith("WAIV-")

    rc, _, local_pre_status = _invoke_cli(
        ["--json", "vault", "status", "--project", "proj_gov"]
    )
    assert rc == int(CliExitCode.OK) and local_pre_status is not None
    assert [w["rule_id"] for w in local_pre_status["data"]["waived_rules"]] == ["DV-AP-009"]

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_ret = main(
            ["--json", "settings", "project-set", "--project", "proj_gov", "--proving-sample-rows", "50"]
        )
    ret_env = json.loads(buf.getvalue())
    CliEnvelope.model_validate(ret_env)
    assert rc_ret == int(CliExitCode.VALIDATION_ERROR)
    assert ret_env["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    project_set_args = [
        "project",
        "settings",
        "set",
        "--project",
        "proj_gov",
        "--cegar-policy",
        "fast",
        "--pref",
        "multi_source_hub_strategy=companion_hub_with_sal",
        "--pref",
        "disabled_v6b_blocks=DV-AP-001",
        "--proving-sample-rows",
        "50",
        "--real-row-proving",
        "--hints-text",
        "Customer CRM takes priority.",
    ]

    try:
        with run_loopback_api_server(svc) as api_url:
            rc_pre_http, _, http_pre_status = _invoke_cli(
                ["--api-url", api_url, "--json", "vault", "status", "--project", "proj_gov"]
            )
            assert rc_pre_http == int(CliExitCode.OK) and http_pre_status is not None
            assert http_pre_status["data"] == local_pre_status["data"]

            rc, _, local_set_env = _invoke_cli(["--json", *project_set_args])
            assert rc == int(CliExitCode.OK)
            assert local_set_env is not None and local_set_env["ok"] is True

            svc.update_project_settings(
                "proj_gov",
                ProjectSettingsUpdateReq(
                    modeling_preferences=ModelingPreferences(),
                    proving_sample_rows=200,
                    real_row_proving=False,
                    business_context_hints=None,
                ),
            )

            rc, _, http_set_env = _invoke_cli(["--api-url", api_url, "--json", *project_set_args])
            assert rc == int(CliExitCode.OK)
            assert http_set_env is not None and http_set_env["ok"] is True

            for env_payload in (local_set_env, http_set_env):
                snap = env_payload["data"]["settings_snapshot"]
                assert snap["cegar_policy"] == "fast"
                assert (
                    snap["modeling_preferences"]["multi_source_hub_strategy"]
                    == "companion_hub_with_sal"
                )
                assert snap["modeling_preferences"]["disabled_v6b_blocks"] == ["DV-AP-001"]
                assert snap["proving_sample_rows"] == 50
                assert snap["real_row_proving"] is True
                assert snap["business_context_hints"] == "Customer CRM takes priority."

            svc.update_project_settings(
                "proj_gov",
                ProjectSettingsUpdateReq(cegar_policy="balanced"),
            )

            run_hold = asyncio.run(svc.build_vault("proj_gov", VaultBuildReq(policy="balanced")))
            assert run_hold.status == "HOLD_CHECKPOINTED"

            rc, _, local_holds_env = _invoke_cli(
                ["--json", "vault", "status", "--project", "proj_gov", "--holds-only"]
            )
            rc_http, _, http_holds_env = _invoke_cli(
                [
                    "--api-url",
                    api_url,
                    "--json",
                    "vault",
                    "status",
                    "--project",
                    "proj_gov",
                    "--holds-only",
                ]
            )
            assert rc == int(CliExitCode.OK) and rc_http == int(CliExitCode.OK)
            assert local_holds_env is not None and http_holds_env is not None
            assert local_holds_env["data"] == http_holds_env["data"]
            assert local_holds_env["data"]["status"] == "HOLD_CHECKPOINTED"
            assert local_holds_env["data"]["next_action"] == "ASK_HUMAN_HOLD"
            assert len(local_holds_env["data"]["open_holds"]) == 1
            assert local_holds_env["data"]["open_holds"][0]["question_id"] == "q1"
            assert local_holds_env["data"]["waived_rules"] == []

            resumed = asyncio.run(
                svc.submit_vault_decisions(
                    "proj_gov",
                    run_hold.run_id,
                    HoldAnswersReq(answers={"q1": "account_id"}),
                )
            )
            assert resumed.status == "COMPLETED"

            rc_cert_local, _, local_cert_status = _invoke_cli(
                ["--json", "vault", "status", "--project", "proj_gov"]
            )
            rc_cert_http, _, http_cert_status = _invoke_cli(
                ["--api-url", api_url, "--json", "vault", "status", "--project", "proj_gov"]
            )
            assert rc_cert_local == int(CliExitCode.OK) and rc_cert_http == int(CliExitCode.OK)
            assert local_cert_status is not None and http_cert_status is not None
            assert http_cert_status["data"] == local_cert_status["data"]
            assert http_cert_status["data"]["certification_status"] == "CERTIFIED"
            assert http_cert_status["data"]["status"] == "CERTIFIED"
            assert http_cert_status["data"]["next_action"] == "READY_FOR_DOWNSTREAM"
            assert any(
                w["waiver_id"] == waive_env["data"]["waiver_id"]
                for w in http_cert_status["data"]["waived_rules"]
            )
    finally:
        svc.close()


def test_vault_logs_and_get_run_logs_local_and_http_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GAP-R6-1: `get_run_logs` and `opendv vault logs` match in local and `--api-url` modes."""
    ws = tmp_path / "logs_ws"
    state_dir = _isolate_env(tmp_path, monkeypatch, ws)
    csv_path = ws / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status\nACC1,Alpha,OPEN\n",
        encoding="utf-8",
    )

    harness = _DeterministicModelHarness(
        project_id="proj_logs",
        source_id="src_tmp",
        table_id="tbl_tmp",
        hold_once=False,
    )
    svc = OpenDVService(ws, state_dir=state_dir, harness=harness)
    local_cli = CliClient(
        CliGlobalOptions(json_mode=True),
        workspace_root=ws,
        state_dir=state_dir,
    )
    try:
        svc.init_project(
            ProjectInitReq(
                project_id="proj_logs",
                domain_namespace="ibor",
                baseline_content=build_account_ontology_yaml(),
                baseline_format="yaml",
            )
        )
        src = svc.attach_source(
            "proj_logs",
            SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)),
        )
        tid = svc.list_tables_index("proj_logs")[0].table_id
        harness.source_id = src.source_id
        harness.table_id = tid
        run = asyncio.run(svc.build_vault("proj_logs", VaultBuildReq(policy="fast")))

        with run_loopback_api_server(svc) as api_url:
            remote_cli = CliClient(
                CliGlobalOptions(json_mode=True, api_url=api_url),
                workspace_root=ws,
                state_dir=state_dir,
            )
            try:
                assert local_cli.get_run_logs("proj_logs", run.run_id) == remote_cli.get_run_logs(
                    "proj_logs", run.run_id
                )
                assert local_cli.get_run_logs(
                    "proj_logs", run.run_id, since_seq=1, limit=2
                ) == remote_cli.get_run_logs(
                    "proj_logs", run.run_id, since_seq=1, limit=2
                )

                rc_ok_l, _, env_ok_l = _invoke_cli(
                    ["--json", "vault", "logs", "--project", "proj_logs", "--run", run.run_id]
                )
                rc_ok_r, _, env_ok_r = _invoke_cli(
                    [
                        "--api-url",
                        api_url,
                        "--json",
                        "vault",
                        "logs",
                        "--project",
                        "proj_logs",
                        "--run",
                        run.run_id,
                    ]
                )
                assert rc_ok_l == int(CliExitCode.OK) and rc_ok_r == int(CliExitCode.OK)
                assert env_ok_l is not None and env_ok_r is not None
                assert env_ok_l["data"] == env_ok_r["data"]
                assert len(env_ok_l["data"]["events"]) > 0

                for cli in (local_cli, remote_cli):
                    with pytest.raises(OpenDVError) as missing_exc:
                        cli.get_run_logs("proj_logs", "bogus-run")
                    assert missing_exc.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

                    with pytest.raises(OpenDVError) as seq_exc:
                        cli.get_run_logs("proj_logs", run.run_id, since_seq=-1)
                    assert seq_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                    with pytest.raises(OpenDVError) as limit_exc:
                        cli.get_run_logs("proj_logs", run.run_id, limit=0)
                    assert limit_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                for extra_args, expected_exit, expected_code in (
                    (["--run", "bogus-run"], CliExitCode.NOT_FOUND, ErrorCode.RESOURCE_NOT_FOUND),
                    (
                        ["--run", run.run_id, "--since-seq", "-1"],
                        CliExitCode.VALIDATION_ERROR,
                        ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    ),
                    (
                        ["--run", run.run_id, "--limit", "0"],
                        CliExitCode.VALIDATION_ERROR,
                        ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    ),
                ):
                    rc_l, _, env_l = _invoke_cli(
                        ["--json", "vault", "logs", "--project", "proj_logs", *extra_args]
                    )
                    rc_r, _, env_r = _invoke_cli(
                        [
                            "--api-url",
                            api_url,
                            "--json",
                            "vault",
                            "logs",
                            "--project",
                            "proj_logs",
                            *extra_args,
                        ]
                    )
                    assert rc_l == int(expected_exit) and rc_r == int(expected_exit)
                    assert env_l is not None and env_r is not None
                    assert env_l["ok"] is False and env_r["ok"] is False
                    assert env_l["error_code"] == expected_code.value
                    assert env_r["error_code"] == expected_code.value
            finally:
                remote_cli.close()
    finally:
        local_cli.close()
        svc.close()


def test_cli_client_approve_scan_pages_local_and_http_dto_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GAP-R6-2: `CliClient.approve_scan_pages` returns identical `DocumentMap` locally and remotely."""
    from pypdf import PdfWriter

    ws = tmp_path / "scan_ws"
    state_dir = _isolate_env(tmp_path, monkeypatch, ws)
    pdf_path = ws / "scan.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_blank_page(width=612, height=792)
    with pdf_path.open("wb") as fh:
        writer.write(fh)

    svc = OpenDVService(ws, state_dir=state_dir)
    local_cli = CliClient(
        CliGlobalOptions(json_mode=True),
        workspace_root=ws,
        state_dir=state_dir,
    )
    try:
        svc.init_project(ProjectInitReq(project_id="proj_scan", domain_namespace="ibor"))
        src = svc.attach_source(
            "proj_scan",
            SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_path)),
        )
        with run_loopback_api_server(svc) as api_url:
            remote_cli = CliClient(
                CliGlobalOptions(json_mode=True, api_url=api_url),
                workspace_root=ws,
                state_dir=state_dir,
            )
            try:
                req1 = ScanApprovalReq(page_numbers=[1], rationale="Approve page 1")
                local_dm = local_cli.approve_scan_pages("proj_scan", src.source_id, req1)
                remote_dm = remote_cli.approve_scan_pages("proj_scan", src.source_id, req1)
                assert isinstance(local_dm, DocumentMap)
                assert isinstance(remote_dm, DocumentMap)
                assert remote_dm == local_dm
                assert remote_dm.doc_id == src.source_id
                assert remote_dm.approved_scan_pages == [1]

                req2 = ScanApprovalReq(page_numbers=[2], rationale="Approve page 2")
                remote_dm2 = remote_cli.approve_scan_pages("proj_scan", src.source_id, req2)
                local_dm2 = local_cli.approve_scan_pages("proj_scan", src.source_id, req2)
                assert isinstance(remote_dm2, DocumentMap)
                assert remote_dm2 == local_dm2
                assert remote_dm2.approved_scan_pages == [1, 2]
            finally:
                remote_cli.close()
    finally:
        local_cli.close()
        svc.close()


def test_gap_r7_dual_mode_seal_post_seal_precedence_and_blank_identifiers_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GAP-R7-1/2/3: blank wave seal, post-seal precedence, and list_runs/blank ID parity."""
    import httpx
    from opendv.models import HorizonActionReq, RunStateResp
    from opendv.service.workflows._run_telemetry import record_run_state

    ws = tmp_path / "r7_ws"
    state_dir = _isolate_env(tmp_path, monkeypatch, ws)
    csv_path = ws / "accounts.csv"
    csv_path.write_text("account_id,account_name,status\nACC1,Alpha,OPEN\n", encoding="utf-8")

    harness = _DeterministicModelHarness(
        project_id="proj_r7",
        source_id="src_tmp",
        table_id="tbl_tmp",
        hold_once=False,
    )
    svc = OpenDVService(ws, state_dir=state_dir, harness=harness)
    local_cli = CliClient(
        CliGlobalOptions(json_mode=True),
        workspace_root=ws,
        state_dir=state_dir,
    )
    try:
        svc.init_project(
            ProjectInitReq(
                project_id="proj_r7",
                domain_namespace="ibor",
                baseline_content=build_account_ontology_yaml(),
                baseline_format="yaml",
            )
        )
        src = svc.attach_source(
            "proj_r7",
            SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)),
        )
        tid = svc.list_tables_index("proj_r7")[0].table_id
        harness.source_id = src.source_id
        harness.table_id = tid

        # Build CERTIFIED wave-1 (remain OPEN) and seed a step4 + FAILED + HOLD_CHECKPOINTED run
        run_done = asyncio.run(svc.build_vault("proj_r7", VaultBuildReq(policy="balanced")))
        assert run_done.status == "COMPLETED"
        run_step4 = run_done.model_copy(update={"run_id": "run4-r7-seed", "step": "step4"})
        run_failed = run_done.model_copy(update={"run_id": "run6-r7-fail", "status": "FAILED"})
        run_hold = run_done.model_copy(
            update={"run_id": "run6-r7-hold", "status": "HOLD_CHECKPOINTED"}
        )
        for seeded in (run_step4, run_failed, run_hold):
            record_run_state(svc.runtime_store, "proj_r7", seeded)

        with run_loopback_api_server(svc) as api_url:
            remote_cli = CliClient(
                CliGlobalOptions(json_mode=True, api_url=api_url),
                workspace_root=ws,
                state_dir=state_dir,
            )
            try:
                # --- GAP-R7-1: blank explicit wave_id never seals wave-1 ---
                for blank in ("", "   "):
                    for cli in (local_cli, remote_cli):
                        with pytest.raises(OpenDVError) as seal_exc:
                            cli.seal_wave("proj_r7", wave_id=blank)
                        assert seal_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
                        assert svc.get_project("proj_r7").open_wave_id == "wave-1"

                    for prefix in ([], ["--api-url", api_url]):
                        rc, _, env = _invoke_cli(
                            [*prefix, "--json", "project", "wave", "seal", "--project", "proj_r7", "--wave", blank]
                        )
                        assert rc == int(CliExitCode.VALIDATION_ERROR)
                        assert env is not None and env["ok"] is False
                        assert env["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value
                        assert svc.get_project("proj_r7").open_wave_id == "wave-1"

                # --- GAP-R7-3: list_runs(step=...) & blank path-segment identifier parity ---
                assert local_cli.list_runs("proj_r7") == remote_cli.list_runs("proj_r7")
                assert local_cli.list_runs("proj_r7", step="step6") == remote_cli.list_runs(
                    "proj_r7", step="step6"
                )
                assert local_cli.list_runs("proj_r7", step="step4") == remote_cli.list_runs(
                    "proj_r7", step="step4"
                )
                for bad_step in ("", "bogus"):
                    for cli in (local_cli, remote_cli):
                        with pytest.raises(OpenDVError) as step_exc:
                            cli.list_runs("proj_r7", step=bad_step)
                        assert step_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
                    resp_bad = httpx.get(
                        f"{api_url}/api/v1/projects/proj_r7/runs",
                        params={"step": bad_step},
                    )
                    assert resp_bad.status_code == 400
                    assert resp_bad.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

                for blank in ("", "   "):
                    for fn_call in (
                        lambda c, b=blank: c.get_wave_detail("proj_r7", b),
                        lambda c, b=blank: c.force_release_lease("proj_r7", lease_key=b, reason="x"),
                        lambda c, b=blank: c.get_agent(b),
                        lambda c, b=blank: c.get_vault_run("proj_r7", b),
                        lambda c, b=blank: c.remove_mcp_server(b),
                        lambda c, b=blank: c.delete_secret(b),
                        lambda c, b=blank: c.detach_source("proj_r7", b),
                    ):
                        for cli in (local_cli, remote_cli):
                            with pytest.raises(OpenDVError) as blank_exc:
                                fn_call(cli)
                            assert blank_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                    for cli_args in (
                        ["project", "wave", "show", "--project", "proj_r7", "--wave", blank],
                        ["project", "lease", "release", "--project", "proj_r7", "--lease-key", blank],
                        ["agents", "inspect", blank],
                    ):
                        rc_l, _, env_l = _invoke_cli(["--json", *cli_args])
                        rc_r, _, env_r = _invoke_cli(["--api-url", api_url, "--json", *cli_args])
                        assert rc_l == int(CliExitCode.VALIDATION_ERROR)
                        assert rc_r == int(CliExitCode.VALIDATION_ERROR)
                        assert env_l is not None and env_r is not None
                        assert env_l["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value
                        assert env_r["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

                # Now seal wave-1 legitimately for GAP-R7-2 post-seal parity checks
                sealed = local_cli.seal_wave("proj_r7")
                assert sealed.wave_id == "wave-1"
                assert svc.get_project("proj_r7").open_wave_id is None

                # --- GAP-R7-2: post-seal error-precedence parity ---
                horizon_cases: list[tuple[str, str | None, ErrorCode, CliExitCode]] = [
                    ("bogus-run", None, ErrorCode.RESOURCE_NOT_FOUND, CliExitCode.NOT_FOUND),
                    (run_step4.run_id, None, ErrorCode.RESOURCE_NOT_FOUND, CliExitCode.NOT_FOUND),
                    (
                        run_failed.run_id,
                        None,
                        ErrorCode.SYNTAX_INVALID_ARGUMENT,
                        CliExitCode.VALIDATION_ERROR,
                    ),
                    (
                        run_done.run_id,
                        None,
                        ErrorCode.VERIFICATION_GATE_FAILED,
                        CliExitCode.VALIDATION_ERROR,
                    ),
                    (
                        run_done.run_id,
                        "wave-1",
                        ErrorCode.WAVE_SEALED,
                        CliExitCode.CONFLICT_OR_LOCKED,
                    ),
                ]
                for rid, wid, exp_code, exp_exit in horizon_cases:
                    req = HorizonActionReq(action="accept", wave_id=wid)
                    for cli in (local_cli, remote_cli):
                        with pytest.raises(OpenDVError) as h_exc:
                            cli.submit_horizon_steering("proj_r7", rid, req)
                        assert h_exc.value.error_code == exp_code

                    wave_flags = ["--wave", wid] if wid is not None else []
                    for prefix in ([], ["--api-url", api_url]):
                        rc, _, env = _invoke_cli(
                            [
                                *prefix,
                                "--json",
                                "vault",
                                "horizon",
                                "--project",
                                "proj_r7",
                                "--run",
                                rid,
                                "--action",
                                "accept",
                                *wave_flags,
                            ]
                        )
                        assert rc == int(exp_exit)
                        assert env is not None and env["ok"] is False
                        assert env["error_code"] == exp_code.value

                decision_cases: list[tuple[str, ErrorCode, CliExitCode]] = [
                    ("bogus-run", ErrorCode.RESOURCE_NOT_FOUND, CliExitCode.NOT_FOUND),
                    (run_step4.run_id, ErrorCode.RESOURCE_NOT_FOUND, CliExitCode.NOT_FOUND),
                    (
                        run_done.run_id,
                        ErrorCode.SYNTAX_INVALID_ARGUMENT,
                        CliExitCode.VALIDATION_ERROR,
                    ),
                    (
                        run_failed.run_id,
                        ErrorCode.SYNTAX_INVALID_ARGUMENT,
                        CliExitCode.VALIDATION_ERROR,
                    ),
                    (
                        run_hold.run_id,
                        ErrorCode.VERIFICATION_GATE_FAILED,
                        CliExitCode.VALIDATION_ERROR,
                    ),
                ]
                for rid, exp_code, exp_exit in decision_cases:
                    hold_req = HoldAnswersReq(answers={"q": "a"})
                    for cli in (local_cli, remote_cli):
                        with pytest.raises(OpenDVError) as d_exc:
                            cli.submit_vault_decisions("proj_r7", rid, hold_req)
                        assert d_exc.value.error_code == exp_code

                    for prefix in ([], ["--api-url", api_url]):
                        rc, _, env = _invoke_cli(
                            [
                                *prefix,
                                "--json",
                                "vault",
                                "hold",
                                "--project",
                                "proj_r7",
                                "--run",
                                rid,
                                "--answers-json",
                                '{"q":"a"}',
                            ]
                        )
                        assert rc == int(exp_exit)
                        assert env is not None and env["ok"] is False
                        assert env["error_code"] == exp_code.value
            finally:
                remote_cli.close()
    finally:
        local_cli.close()
        svc.close()


def test_gap_r8_fibo_qa_and_approve_scan_blank_id_dual_mode_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GAP-R8-1 & GAP-R8-3: `fibo_qa(project_id="")` and blank `doc_id` in `approve_scan_pages` parity."""
    import httpx
    from pypdf import PdfWriter

    from opendv.models import FiboQueryReq

    ws = tmp_path / "r8_ws"
    state_dir = _isolate_env(tmp_path, monkeypatch, ws)
    csv_path = ws / "accounts.csv"
    csv_path.write_text("account_id,account_name,status\nACC1,Alpha,OPEN\n", encoding="utf-8")
    pdf_path = ws / "scan.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    with pdf_path.open("wb") as fh:
        writer.write(fh)

    harness = _DeterministicModelHarness(
        project_id="proj_r8",
        source_id="src_tmp",
        table_id="tbl_tmp",
        hold_once=False,
    )
    svc = OpenDVService(ws, state_dir=state_dir, harness=harness)
    local_cli = CliClient(
        CliGlobalOptions(json_mode=True),
        workspace_root=ws,
        state_dir=state_dir,
    )
    try:
        svc.init_project(
            ProjectInitReq(
                project_id="proj_r8",
                domain_namespace="ibor",
                baseline_content=build_account_ontology_yaml(),
                baseline_format="yaml",
            )
        )
        csv_src = svc.attach_source(
            "proj_r8",
            SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)),
        )
        harness.source_id = csv_src.source_id
        harness.table_id = svc.list_tables_index("proj_r8")[0].table_id
        pdf_src = svc.attach_source(
            "proj_r8",
            SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_path)),
        )
        req_scan = ScanApprovalReq(page_numbers=[1], rationale="Blank doc guard check")

        with run_loopback_api_server(svc) as api_url:
            remote_cli = CliClient(
                CliGlobalOptions(json_mode=True, api_url=api_url),
                workspace_root=ws,
                state_dir=state_dir,
            )
            try:
                # --- GAP-R8-1: global project_id=None succeeds; blank project_id rejects in both modes ---
                fibo_req = FiboQueryReq(query="account", top_k=3)
                assert local_cli.fibo_qa(fibo_req, project_id=None) == remote_cli.fibo_qa(
                    fibo_req, project_id=None
                )
                for prefix in ([], ["--api-url", api_url]):
                    rc_ok, _, env_ok = _invoke_cli(
                        [*prefix, "--json", "ontology", "fibo-qa", "--query", "account", "--top-k", "3"]
                    )
                    assert rc_ok == int(CliExitCode.OK)
                    assert env_ok is not None and env_ok["ok"] is True

                for blank in ("", "   "):
                    for cli in (local_cli, remote_cli):
                        with pytest.raises(OpenDVError) as fibo_exc:
                            cli.fibo_qa(fibo_req, project_id=blank)
                        assert fibo_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                    for prefix in ([], ["--api-url", api_url]):
                        rc_bad, _, env_bad = _invoke_cli(
                            [
                                *prefix,
                                "--json",
                                "ontology",
                                "fibo-qa",
                                "--query",
                                "account",
                                "--project",
                                blank,
                            ]
                        )
                        assert rc_bad == int(CliExitCode.VALIDATION_ERROR)
                        assert env_bad is not None and env_bad["ok"] is False
                        assert env_bad["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

                resp_fibo_ws = httpx.post(
                    f"{api_url}/api/v1/projects/%20/ontology/fibo-qa",
                    json={"query": "account", "top_k": 3},
                )
                assert resp_fibo_ws.status_code == 400
                assert resp_fibo_ws.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

                # --- GAP-R8-3: blank doc_id rejects upfront with SYNTAX_INVALID_ARGUMENT (exit 2) ---
                for blank in ("", "   "):
                    with pytest.raises(OpenDVError) as svc_exc:
                        svc.approve_scan_pages("proj_r8", blank, req_scan)
                    assert svc_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                    for cli in (local_cli, remote_cli):
                        with pytest.raises(OpenDVError) as cli_exc:
                            cli.approve_scan_pages("proj_r8", blank, req_scan)
                        assert cli_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

                    for prefix in ([], ["--api-url", api_url]):
                        rc_scan, _, env_scan = _invoke_cli(
                            [
                                *prefix,
                                "--json",
                                "source",
                                "approve-scan",
                                "--project",
                                "proj_r8",
                                "--doc",
                                blank,
                                "--pages",
                                "1",
                                "--rationale",
                                "Blank doc guard check",
                            ]
                        )
                        assert rc_scan == int(CliExitCode.VALIDATION_ERROR)
                        assert env_scan is not None and env_scan["ok"] is False
                        assert env_scan["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

                resp_scan_ws = httpx.post(
                    f"{api_url}/api/v1/projects/proj_r8/evidence/documents/%20/approve-scan",
                    json={"page_numbers": [1], "rationale": "Blank doc REST check"},
                )
                assert resp_scan_ws.status_code == 400
                assert resp_scan_ws.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

                # Valid consent still works and blank doc_id never auto-opens wave-2 after seal
                approved_dm = remote_cli.approve_scan_pages("proj_r8", pdf_src.source_id, req_scan)
                assert approved_dm.approved_scan_pages == [1]
                run = asyncio.run(
                    svc.build_vault("proj_r8", VaultBuildReq(policy="balanced"), seal=True)
                )
                assert run.status == "COMPLETED"
                assert svc.get_project("proj_r8").open_wave_id is None
                with pytest.raises(OpenDVError) as sealed_blank_exc:
                    svc.approve_scan_pages("proj_r8", "   ", req_scan)
                assert sealed_blank_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
                assert svc.get_project("proj_r8").open_wave_id is None
            finally:
                remote_cli.close()
    finally:
        local_cli.close()
        svc.close()


def test_profile_sources_stateless_sidecar_comments_and_composite_dedup(
    tmp_path: Path,
) -> None:
    """Verify sidecar_paths, include_catalog_comments, and composite (left_cols, right_cols) dedup."""
    import sqlite3

    ws = tmp_path / "stateless_desc"
    ws.mkdir(parents=True, exist_ok=True)
    db_path = ws / "orders.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE customers (
                tenant_id TEXT NOT NULL,
                customer_id TEXT NOT NULL, -- Customer unique id
                PRIMARY KEY (tenant_id, customer_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE products (
                tenant_id TEXT NOT NULL,
                product_id TEXT NOT NULL,
                PRIMARY KEY (tenant_id, product_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE orders (
                tenant_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                ref_id TEXT NOT NULL,
                PRIMARY KEY (tenant_id, order_id)
            )
            """
        )
        for i in range(12):
            tid_val = f"T{i % 2}"
            id_val = f"ID-{i:03d}"
            conn.execute("INSERT INTO customers VALUES (?, ?)", (tid_val, id_val))
            conn.execute("INSERT INTO products VALUES (?, ?)", (tid_val, id_val))
            conn.execute("INSERT INTO orders VALUES (?, ?, ?)", (tid_val, f"ORD-{i:03d}", id_val))

    sidecar_csv = ws / "dict.csv"
    sidecar_csv.write_text(
        "table_name,column_name,description\norders,ref_id,Customer or product reference\n",
        encoding="utf-8",
    )

    bundle = profile_sources_stateless(
        [f"sqlite:{db_path}"],
        sidecar_paths=[sidecar_csv],
        include_catalog_comments=True,
        workspace_root=ws,
        allowed_roots=[ws],
    )
    assert len(bundle.profiles) == 1
    sid = bundle.profiles[0].source_id
    assert sid in bundle.catalog_metadata
    descs = {(e.column_name, e.origin): e.raw_text for e in bundle.catalog_metadata[sid].entries}
    assert ("customer_id", "catalog_comment") in descs
    assert ("ref_id", "sidecar_csv") in descs
    assert bundle.containment_diagnostics is not None
    # Both composite overlaps (orders.(tenant_id, ref_id)->customers & ->products) are preserved
    comp_targets = {
        (tuple(o.left_cols), o.right_table_id, tuple(o.right_cols))
        for o in bundle.profiles[0].pk_containment_overlaps
        if len(o.left_cols) == 2
    }
    assert len(comp_targets) >= 2


@pytest.mark.parametrize("use_remote", [False, True])
def test_ontology_commit_exclusions_and_accountability_cli_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_remote: bool,
) -> None:
    """Verify `--confirm-suggested-exclusions` & `--exclude-column` parity locally and over HTTP."""
    ws = tmp_path / "excl_ws"
    state_dir = _isolate_env(tmp_path, monkeypatch, ws)
    csv_path = ws / "items.csv"
    csv_path.write_text(
        "item_code,etl_batch_id,notes_internal\n"
        "ITM-001,BATCH-1,steward internal review note\n"
        "ITM-002,BATCH-2,secondary internal comment\n",
        encoding="utf-8",
    )

    svc = OpenDVService(ws, state_dir=state_dir)
    try:
        base_ont = GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="ibor",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:ibor:Item",
                    concept_name="Item",
                    description="Portfolio catalog item.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    attributes=[
                        ConceptAttribute(
                            name="item_code",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                )
            ],
        )
        proj = svc.init_project(
            ProjectInitReq(
                project_id="proj_excl",
                domain_namespace="ibor",
                baseline_content=yaml.safe_dump(base_ont.model_dump(mode="json"), sort_keys=False),
                baseline_format="yaml",
            )
        )
        base_rev = proj.active_ontology_rev_id or "genesis"
        src = svc.attach_source(
            "proj_excl", SourceAttachReq(kind="csv", uri_or_filename=str(csv_path))
        )
        table_id = svc.list_tables_index("proj_excl")[0].table_id

        mapped_ont = GraphAOntology(
            ontology_version="1.1.0",
            domain_namespace="ibor",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:ibor:Item",
                    concept_name="Item",
                    description="Portfolio catalog item.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    attributes=[
                        ConceptAttribute(
                            name="item_code",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id,
                            table_id=table_id,
                            col_name="item_code",
                            attribute_name="item_code",
                        )
                    ],
                )
            ],
        )
        ont_yaml_path = ws / "mapped_ont.yaml"
        ont_yaml_path.write_text(
            yaml.safe_dump(mapped_ont.model_dump(mode="json"), sort_keys=False),
            encoding="utf-8",
        )

        with run_loopback_api_server(svc) as api_url:
            prefix = ["--api-url", api_url, "--json"] if use_remote else ["--json"]

            # 1. Accountability pre-commit sees item_code + notes_internal unmapped & etl_batch_id suggested
            rc_acc0, _, env_acc0 = _invoke_cli(
                [*prefix, "ontology", "accountability", "--project", "proj_excl"]
            )
            assert rc_acc0 == int(CliExitCode.OK) and env_acc0 is not None
            assert env_acc0["data"]["commit_allowed"] is False
            assert env_acc0["data"]["suggested_exclusion_count"] == 1
            assert env_acc0["data"]["unmapped_count"] == 2

            # 2. Invalid --exclude-column syntax and <15-char rationale fail exit 2 upfront
            for bad_spec in ("not_a_valid_spec", f"{table_id}.notes_internal=too short"):
                rc_syn, _, env_syn = _invoke_cli(
                    [
                        *prefix,
                        "ontology",
                        "commit",
                        "--project",
                        "proj_excl",
                        "--yaml",
                        str(ont_yaml_path),
                        "--base-revision",
                        base_rev,
                        "--rationale",
                        "Test invalid exclude column argument formatting",
                        "--waive-quarantine",
                        "--exclude-column",
                        bad_spec,
                    ]
                )
                assert rc_syn == int(CliExitCode.VALIDATION_ERROR)
                assert env_syn is not None and env_syn["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

            # 3. Commit without exclusions blocked by ONT_EVO_CONTRACT_VIOLATION
            rc_blk, _, env_blk = _invoke_cli(
                [
                    *prefix,
                    "ontology",
                    "commit",
                    "--project",
                    "proj_excl",
                    "--yaml",
                    str(ont_yaml_path),
                    "--base-revision",
                    base_rev,
                    "--rationale",
                    "Attempt commit before resolving excluded columns",
                    "--waive-quarantine",
                ]
            )
            assert rc_blk == int(CliExitCode.VALIDATION_ERROR)
            assert env_blk is not None and env_blk["error_code"] == ErrorCode.ONT_EVO_CONTRACT_VIOLATION.value

            # 4. Confirming suggested exclusions alone still leaves notes_internal unmapped
            rc_half, _, env_half = _invoke_cli(
                [
                    *prefix,
                    "ontology",
                    "commit",
                    "--project",
                    "proj_excl",
                    "--yaml",
                    str(ont_yaml_path),
                    "--base-revision",
                    base_rev,
                    "--rationale",
                    "Confirm suggested system column only while notes remain unmapped",
                    "--waive-quarantine",
                    "--confirm-suggested-exclusions",
                ]
            )
            assert rc_half == int(CliExitCode.VALIDATION_ERROR)
            assert env_half is not None and env_half["error_code"] == ErrorCode.ONT_EVO_CONTRACT_VIOLATION.value
            assert env_half["problem"]["context"]["unmapped_count"] == 1
            assert env_half["problem"]["context"]["unconfirmed_suggested_count"] == 0

            # 5. Combining --confirm-suggested-exclusions and --exclude-column succeeds and persists exclusions
            rc_ok, _, env_ok = _invoke_cli(
                [
                    *prefix,
                    "ontology",
                    "commit",
                    "--project",
                    "proj_excl",
                    "--yaml",
                    str(ont_yaml_path),
                    "--base-revision",
                    base_rev,
                    "--rationale",
                    "Bind item_code and explicitly exclude ETL batch and internal notes",
                    "--waive-quarantine",
                    "--confirm-suggested-exclusions",
                    "--exclude-column",
                    f"{table_id}.notes_internal=Internal steward notes excluded from domain vault.",
                ]
            )
            assert rc_ok == int(CliExitCode.OK) and env_ok is not None and env_ok["ok"] is True

            rc_acc1, _, env_acc1 = _invoke_cli(
                [*prefix, "ontology", "accountability", "--project", "proj_excl"]
            )
            assert rc_acc1 == int(CliExitCode.OK) and env_acc1 is not None
            assert env_acc1["data"]["commit_allowed"] is True
            assert env_acc1["data"]["mapped_count"] == 1
            assert env_acc1["data"]["confirmed_exclusion_count"] == 2
            assert env_acc1["data"]["suggested_exclusion_count"] == 0
            assert env_acc1["data"]["unmapped_count"] == 0

            exclusions = {
                ex.col_name: ex for ex in svc.get_ontology_bundle("proj_excl").ontology.column_exclusions
            }
            assert set(exclusions) == {"etl_batch_id", "notes_internal"}
            assert exclusions["etl_batch_id"].category == "system_audit_metadata"
            assert exclusions["notes_internal"].category == "user_excluded"
            assert exclusions["notes_internal"].confirmed_by == "human"
    finally:
        svc.close()
