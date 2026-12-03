"""Tier 4 realistic multi-feature E2E application workflows (Part 3: E2E-W7..W8)."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import anyio

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_bundles_fixtures import artifact_envelope_dict, jcs_bytes
from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    build_minimal_bundle_v2,
    call_mcp_json,
    create_csv_fixture,
    create_digital_pdf,
    open_mcp,
    open_rest_client,
    read_mcp_resource_json,
    run_cli_subproc,
    tamper_zip_bytes,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _nested_json(depth: int) -> dict[str, Any]:
    obj: dict[str, Any] = {"leaf": 1}
    for _ in range(depth - 1):
        obj = {"n": obj}
    return obj


def test_e2e_w7_untrusted_bundle_hardening_target_manifest_and_replace_rollback(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """E2E-W7: Untrusted External Bundle Hardening, target_manifest.json & Atomic replace Rollback."""
    # 1) Adversarial bundles rejected without polluting workspace
    zip_501 = build_minimal_bundle_v2(
        e2e_ws.workspace / "adv_501.opendv.zip",
        project_id="w7-adv",
        extra_entries={f"extra/f_{i:03d}.txt": b"x" for i in range(498)},
    )
    zip_depth65 = build_minimal_bundle_v2(
        e2e_ws.workspace / "adv_depth65.opendv.zip",
        project_id="w7-adv",
        extra_json_entries={"nested.json": _nested_json(65)},
    )
    zip_bad_tm = build_minimal_bundle_v2(
        e2e_ws.workspace / "adv_bad_tm.opendv.zip",
        project_id="w7-adv",
        target_manifest_override={"invalid_manifest": True},
    )
    zip_runtime = build_minimal_bundle_v2(
        e2e_ws.workspace / "adv_runtime.opendv.zip",
        project_id="w7-adv",
        extra_entries={".runtime/evil.json": b"{}"},
    )
    base_good = build_minimal_bundle_v2(e2e_ws.workspace / "base_good.opendv.zip", project_id="w7-adv")
    zip_tamper = tamper_zip_bytes(
        base_good,
        e2e_ws.workspace / "adv_tamper.opendv.zip",
        replace_entries={"sources.json": b'[{"tampered":true}]\n'},
    )

    with open_rest_client(e2e_ws) as client:
        for bad_zip, expected_code in (
            (zip_501, ErrorCode.ARCHIVE_SECURITY_VIOLATION),
            (zip_depth65, ErrorCode.ARCHIVE_SECURITY_VIOLATION),
            (zip_bad_tm, ErrorCode.ARCHIVE_SECURITY_VIOLATION),
            (zip_runtime, ErrorCode.ARCHIVE_SECURITY_VIOLATION),
            (zip_tamper, ErrorCode.BUNDLE_HASH_MISMATCH),
        ):
            r = client.post(
                "/api/v1/projects/import",
                json={"bundle_path": str(bad_zip), "conflict": "fail"},
            )
            assert r.status_code == 422, (bad_zip.name, r.text)
            assert r.json()["error_code"] == expected_code
        assert client.get("/api/v1/projects").json() == []

        # 2) Seed existing project w7-rep with a completed runtime run
        assert (
            client.post(
                "/api/v1/projects",
                json={
                    "project_id": "w7-rep",
                    "domain_namespace": "ibor",
                    "baseline_content": build_account_ontology_yaml(),
                    "baseline_format": "yaml",
                },
            ).status_code
            == 200
        )
        csv_path = create_csv_fixture(e2e_ws.workspace / "w7.csv")
        sid = client.post(
            "/api/v1/projects/w7-rep/sources",
            json={"kind": "csv", "uri_or_filename": str(csv_path)},
        ).json()["source_id"]
        tid = client.get("/api/v1/projects/w7-rep/evidence/tables/index").json()[0]["table_id"]
        agy = write_fake_agy_bin(
            e2e_ws.root / "agy_w7",
            draft_ir=build_account_draft_ir_dict("w7-rep", sid, tid, wave_number=1),
        )
        old_env = os.environ.get("OPENDV_AGY_CLI_BIN")
        os.environ["OPENDV_AGY_CLI_BIN"] = str(agy)
        try:
            run = client.post("/api/v1/projects/w7-rep/runs", json={"policy": "balanced"})
            assert run.status_code == 202
            rid = run.json()["run_id"]
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if client.get(f"/api/v1/projects/w7-rep/runs/{rid}").json()["status"] == "COMPLETED":
                    break
                time.sleep(0.05)
        finally:
            if old_env is None:
                os.environ.pop("OPENDV_AGY_CLI_BIN", None)
            else:
                os.environ["OPENDV_AGY_CLI_BIN"] = old_env

        prior_runs = client.get("/api/v1/projects/w7-rep/runs").json()
        assert len(prior_runs) == 1

        # 3) Rollback check: failing replace import leaves prior project DB & runtime runs intact
        broken_replace = build_minimal_bundle_v2(
            e2e_ws.workspace / "w7_broken_replace.opendv.zip",
            project_id="w7-rep",
            extra_json_entries={"project.json": {"invalid_snapshot": True}},
        )
        fail_rep = client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(broken_replace), "conflict": "replace"},
        )
        assert fail_rep.status_code == 422
        assert len(client.get("/api/v1/projects/w7-rep/runs").json()) == 1
        assert client.get("/api/v1/projects/w7-rep").json()["source_count"] == 1

        # 4) Valid full_demo replace with '{'/'[' inside OCR text + valid target_manifest.json
        ocr_text = "Section {1}: Balance [Tier-A] {braces} OK"
        ocr_payload = {
            "receipt_id": "ocr-w7-1",
            "doc_id": "doc-w7",
            "page_number": 1,
            "ocr_text_masked": ocr_text,
            "content_sha256": hashlib.sha256(ocr_text.encode("utf-8")).hexdigest(),
            "ocr_box_count": 1,
        }
        ocr_line = jcs_bytes(
            artifact_envelope_dict("core.ocr_receipt", "ocr-w7-1", ocr_payload, is_active=False)
        ) + b"\n"
        valid_replace = build_minimal_bundle_v2(
            e2e_ws.workspace / "w7_valid_replace.opendv.zip",
            project_id="w7-rep",
            mode="full_demo",
            include_target_manifest=True,
            extra_entries={"artifacts/ocr_receipts.jsonl": ocr_line},
        )
        ok_rep = client.post(
            "/api/v1/projects/import",
            json={"bundle_path": str(valid_replace), "conflict": "replace"},
        )
        assert ok_rep.status_code == 200, ok_rep.text
        assert ok_rep.json()["resolved_conflict"] == "replaced"
        assert client.get("/api/v1/projects/w7-rep/runs").json() == []
        tm_disk = (
            e2e_ws.runtime_project_dir("w7-rep")
            / "targets"
            / "duckdb_local"
            / "target_manifest.json"
        )
        assert tm_disk.is_file()
        assert json.loads(tm_disk.read_text(encoding="utf-8"))["target_id"] == "duckdb_local"
        assert client.post("/api/v1/projects/w7-rep/verify").json()["ok"] is True


def test_e2e_w8_mcp_pagination_spillover_resources_and_legacy_retirement(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """E2E-W8: MCP Bounded Pagination, SpilloverRef, Resource Templates & Legacy Retirement."""
    # Retired command check
    retired = run_cli_subproc(
        e2e_ws, ["settings", "project-set", "--project", "w8-mcp", "--proving-sample-rows", "10"]
    )
    assert retired.returncode == CliExitCode.VALIDATION_ERROR

    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "w8-mcp", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )

    hints_file = e2e_ws.workspace / "w8_hints.txt"
    hints_file.write_text("Preserve historical audit lineage.", encoding="utf-8")
    set_ok = run_cli_subproc(
        e2e_ws,
        [
            "project",
            "settings",
            "set",
            "--project",
            "w8-mcp",
            "--pref",
            "max_survey_questions=12",
            "--hints-file",
            str(hints_file),
            "--proving-sample-rows",
            "250",
            "--real-row-proving",
        ],
    )
    assert set_ok.returncode == 0
    assert set_ok.data["settings_snapshot"]["proving_sample_rows"] == 250
    assert set_ok.data["settings_snapshot"]["real_row_proving"] is True

    pdf_path = create_digital_pdf(
        e2e_ws.workspace / "w8_spill.pdf",
        pages=[
            "Page 1: Governance " + ("Custody reconciliation rules. " * 20),
            "Page 2: Settlement " + ("Bitemporal restatement clauses. " * 20),
        ],
    )
    spill_dir = e2e_ws.state_dir / "parse_spill"
    spill_files: list[Path] = []

    async def _exercise_mcp_bounds() -> None:
        async with open_mcp(
            e2e_ws,
            profile="all",
            capability="steward_full",
            project="w8-mcp",
            allow_roots=[e2e_ws.workspace],
            max_inline_bytes=256,
            spill_dir=spill_dir,
        ) as (sess, _tools):
            for idx in range(62):
                a_err, _, _ = await call_mcp_json(
                    sess,
                    "artifact_put",
                    {
                        "kind": "core.audit_log",
                        "key": f"w8-log-{idx:03d}",
                        "payload": {
                            "event_type": "W8_BATCH",
                            "actor": "human",
                            "step": "step1",
                            "summary": f"Batch item {idx}",
                        },
                    },
                )
                assert not a_err

            collected: list[str] = []
            cursor: str | None = None
            while True:
                args: dict[str, Any] = {"kind": "core.audit_log", "limit": 20}
                if cursor is not None:
                    args["cursor"] = cursor
                p_err, page, _ = await call_mcp_json(sess, "artifact_list", args)
                assert not p_err
                collected.extend(item["revision_id"] for item in page["items"])
                cursor = page.get("next_cursor")
                if cursor is None:
                    break
            assert len(collected) >= 62
            assert len(collected) == len(set(collected))

            resources = await sess.list_resources()
            assert len(resources.resources) <= 25
            tmpls = await sess.list_resource_templates()
            assert len(tmpls.resource_templates) == 5

            big_err, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.audit_log",
                    "key": "w8-big",
                    "payload": {
                        "event_type": "W8_BIG",
                        "actor": "human",
                        "step": "step1",
                        "summary": "Z" * 72_000,
                    },
                },
            )
            assert not big_err
            trunc = await read_mcp_resource_json(
                sess, "opendv://projects/w8-mcp/artifacts/core.audit_log/w8-big"
            )
            assert trunc["truncated"] is True
            assert len(json.dumps(trunc).encode("utf-8")) <= 65_536

            sp_err, sp_data, _ = await call_mcp_json(
                sess, "parse_extract", {"uri": str(pdf_path), "redact": True}
            )
            assert not sp_err and sp_data["spilled"] is True
            sp_path = Path(sp_data["spill_path"])
            assert sp_path.is_file()
            spill_files.append(sp_path)

    anyio.run(_exercise_mcp_bounds)
    old_ts = time.time() - 7200.0
    for sp in spill_files:
        os.utime(sp, (old_ts, old_ts))

    assert run_cli_subproc(e2e_ws, ["doctor"]).returncode == 0
    for sp in spill_files:
        assert not sp.exists()
