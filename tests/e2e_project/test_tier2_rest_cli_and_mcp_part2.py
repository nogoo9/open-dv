"""Tier 2 opaque-box boundary/corner/error E2E tests for Feature 17 (Unified Stdio MCP)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    build_minimal_bundle_v2,
    call_mcp_json,
    create_csv_fixture,
    create_digital_pdf,
    jcs_bytes,
    jcs_sha256,
    open_mcp,
    raw_mcp_proc,
    read_mcp_resource_json,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


@pytest.mark.parametrize(
    ("extra_args", "expected_code"),
    [
        (["--profile", "project"], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "all"], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "parsing", "--project", "p1"], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "project", "--project", "p1", "--allow-root", "."], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "state", "--spill-dir", "."], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "state", "--transport", "streamable_http"], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "parsing", "--max-inline-bytes", "0"], ErrorCode.SYNTAX_INVALID_ARGUMENT),
        (["--profile", "parsing", "--capability", "read_only", "--allow-unredacted"], ErrorCode.CAPABILITY_DENIED),
        (["--profile", "parsing", "--capability", "agent_stage", "--allow-unredacted"], ErrorCode.CAPABILITY_DENIED),
    ],
)
def test_f17_t2_mcp_cli_flag_validation_matrix_exit_2(
    e2e_ws: E2EProjectWorkspace,
    extra_args: list[str],
    expected_code: str,
) -> None:
    res = run_cli_subproc(e2e_ws, ["mcp", "serve", "--transport", "stdio", *extra_args])
    assert res.returncode == CliExitCode.VALIDATION_ERROR
    assert res.error_code == expected_code


def test_f17_t2_mcp_capability_denied_403_on_disallowed_tools_and_pinned_scope(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-pin", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-other", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    other_zip = build_minimal_bundle_v2(
        e2e_ws.workspace / "other.opendv.zip", project_id="f17-other"
    )
    pdf_path = create_digital_pdf(e2e_ws.workspace / "f17_cap.pdf")

    async def _run() -> None:
        # read_only blocks mutations & redact=False
        async with open_mcp(
            e2e_ws,
            profile="all",
            capability="read_only",
            project="f17-pin",
            allow_roots=[e2e_ws.workspace],
        ) as (session, _):
            for tool_name, args in (
                ("wave_seal", {}),
                ("artifact_put", {"kind": "core.target_config", "key": "k", "payload": {}}),
                ("concept_memory_update", {"term": "X", "state": "PINNED"}),
                ("project_get", {"project_id": "f17-other"}),
                ("parse_extract", {"uri": str(pdf_path), "redact": False}),
            ):
                is_err, _, pd = await call_mcp_json(session, tool_name, args)
                assert is_err and pd is not None
                assert pd.error_code == ErrorCode.CAPABILITY_DENIED, (tool_name, pd)

        # agent_stage blocks artifact_put, vault_build(seal=True), storage_migrate
        async with open_mcp(
            e2e_ws, profile="all", capability="agent_stage", project="f17-pin"
        ) as (session, _):
            for tool_name, args in (
                ("artifact_put", {"kind": "core.target_config", "key": "k", "payload": {}}),
                ("vault_build", {"seal": True}),
                ("storage_migrate", {"target_id": "duckdb_local"}),
            ):
                is_err, _, pd = await call_mcp_json(session, tool_name, args)
                assert is_err and pd is not None
                assert pd.error_code == ErrorCode.CAPABILITY_DENIED, (tool_name, pd)

        # steward_full pinned denies rename & cross-project import
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="f17-pin"
        ) as (session, _):
            for args in (
                {"bundle_path": str(other_zip), "conflict": "rename"},
                {"bundle_path": str(other_zip), "conflict": "fail"},
            ):
                is_err, _, pd = await call_mcp_json(session, "project_import", args)
                assert is_err and pd is not None
                assert pd.error_code == ErrorCode.CAPABILITY_DENIED

    asyncio.run(_run())


def test_f17_t2_mcp_artifact_list_cursor_pagination_and_limit_bounds(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-pg", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )

    async def _run() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="f17-pg"
        ) as (session, _):
            for i in range(45):
                err, _, _ = await call_mcp_json(
                    session,
                    "artifact_put",
                    {
                        "kind": "core.audit_log",
                        "key": f"k-{i}",
                        "payload": {
                            "event_type": "TEST_EVENT",
                            "actor": "human",
                            "step": "step5",
                            "summary": f"audit entry {i}",
                        },
                    },
                )
                assert not err
            seen_ids: list[str] = []
            cursor: str | None = None
            while True:
                args: dict[str, object] = {"kind": "core.audit_log", "limit": 20}
                if cursor is not None:
                    args["cursor"] = cursor
                err, page, _ = await call_mcp_json(session, "artifact_list", args)
                assert not err
                seen_ids.extend(item["revision_id"] for item in page["items"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            assert len(seen_ids) >= 45 and len(seen_ids) == len(set(seen_ids))
            for bad_limit in (0, 201):
                is_err, _, pd = await call_mcp_json(
                    session, "artifact_list", {"limit": bad_limit}
                )
                assert is_err and pd is not None and pd.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    asyncio.run(_run())


def test_f17_t2_mcp_64kb_truncation_descriptor_and_2mb_input_cap(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-cap", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    big_payload = {"term": "X" * 75_000, "state": "PINNED"}

    async def _run() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="f17-cap"
        ) as (session, _):
            err, put_res, _ = await call_mcp_json(
                session,
                "artifact_put",
                {"kind": "core.concept_memory", "key": "big", "payload": big_payload},
            )
            assert not err and put_res["truncated"] is True and put_res["total_bytes"] > 65_536
            err, got, _ = await call_mcp_json(
                session, "artifact_get", {"kind": "core.concept_memory", "key": "big"}
            )
            assert not err and got["truncated"] is True and got["total_bytes"] > 65_536 and got["sha256"]
            res_obj = await read_mcp_resource_json(
                session, "opendv://projects/f17-cap/artifacts/core.concept_memory/big"
            )
            assert res_obj["truncated"] is True

    asyncio.run(_run())

    # > 2 MB raw JSON-RPC stdio frame rejected cleanly
    with raw_mcp_proc(e2e_ws, profile="state", capability="read_only", project="f17-cap") as raw:
        raw.initialize()
        resp = raw.send_rpc(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "project_get", "arguments": {"pad": "A" * 2_200_000}},
            }
        )
        assert resp["id"] == 99
        assert resp["result"]["isError"] is True
        err_txt = resp["result"]["content"][0]["text"]
        assert ErrorCode.SYNTAX_INVALID_ARGUMENT in err_txt
        # Server stays alive after oversized frame
        ok_resp = raw.send_rpc({"jsonrpc": "2.0", "id": 100, "method": "tools/list", "params": {}})
        assert ok_resp["id"] == 100 and "tools" in ok_resp["result"]


def test_f17_t2_mcp_pii_and_ocr_consent_redaction_and_unredacted_scan_blocked(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
) -> None:
    pii_csv = create_csv_fixture(e2e_ws.workspace / "pii.csv", include_pii=True)
    assert (
        rest_client.post(
            "/api/v1/projects", json={"project_id": "f17-pii", "domain_namespace": "ibor"}
        ).status_code
        == 200
    )
    assert (
        rest_client.post(
            "/api/v1/projects/f17-pii/sources",
            json={"kind": "csv", "uri_or_filename": str(pii_csv)},
        ).status_code
        == 200
    )
    doc_id = "doc-scan-1"
    src_summary = {
        "source_id": doc_id,
        "kind": "pdf",
        "uri_or_filename": "scan.pdf",
        "status": "READY_OFFLINE",
        "table_count": 0,
        "page_count": 2,
        "approved_scan_pages": [1],
        "attached_at": "2026-11-28T00:00:00Z",
    }
    dm_payload = {
        "doc_id": doc_id,
        "filename": "scan.pdf",
        "format": "pdf",
        "page_count": 2,
        "approved_scan_pages": [],
        "pages": [
            {
                "page_number": 1,
                "is_scanned_or_low_density": True,
                "heading_preview": "Approved Page 1",
                "table_headers": ["ColA"],
                "char_count": 0,
                "has_images": True,
                "ocr_box_count": 1,
                "canonical_text_sha256": "1" * 64,
            },
            {
                "page_number": 2,
                "is_scanned_or_low_density": True,
                "heading_preview": "SECRET UNAPPROVED HEADING",
                "table_headers": ["SecretCol"],
                "char_count": 0,
                "has_images": True,
                "ocr_box_count": 1,
                "canonical_text_sha256": "2" * 64,
            },
        ],
    }
    dm_env = {
        "revision_id": "dm-scan-1",
        "kind": "core.document_map",
        "key": doc_id,
        "wave_id": "wave-1",
        "run_id": None,
        "parent_rev_id": None,
        "content_sha256": jcs_sha256(dm_payload),
        "payload": dm_payload,
        "input_provenance": None,
        "attachment_ref": None,
        "metadata": {"actor": "system", "reason": "doc map"},
        "is_active": True,
        "created_at": "2026-11-28T00:00:00Z",
    }
    ocr_rec_p2 = {
        "receipt_id": "ocr-p2",
        "doc_id": doc_id,
        "page_number": 2,
        "ocr_text_masked": "sensitive unapproved text",
        "content_sha256": "2" * 64,
        "ocr_box_count": 1,
    }
    from tests.e2e_project._e2e_bundles_fixtures import artifact_envelope_dict

    bpath = build_minimal_bundle_v2(
        e2e_ws.workspace / "f17_ocr.opendv.zip",
        project_id="f17-ocr",
        extra_entries={
            "artifacts/document_maps.json": jcs_bytes([dm_env]) + b"\n",
            "artifacts/ocr_receipts.jsonl": jcs_bytes(
                artifact_envelope_dict(
                    "core.ocr_receipt", "ocr-p2", ocr_rec_p2, is_active=False
                )
            )
            + b"\n",
        },
        extra_json_entries={
            "sources.json": [src_summary],
            "source_digests.json": {doc_id: {"binary_sha256": None, "approved_scan_pages": [1]}},
            "project.json": {
                "project_id": "f17-ocr",
                "domain_namespace": "ibor",
                "active_ontology_rev_id": None,
                "open_wave_id": "wave-1",
                "latest_sealed_wave_id": None,
                "active_vault_ir_rev_id": None,
                "settings_snapshot": {},
                "sources": [src_summary],
                "revision_keys": [],
            },
        },
    )
    assert (
        rest_client.post(
            "/api/v1/projects/import", json={"bundle_path": str(bpath), "conflict": "fail"}
        ).status_code
        == 200
    )

    async def _run() -> None:
        # 1. Check PII masking on core.source_profile
        async with open_mcp(e2e_ws, profile="state", capability="read_only", project="f17-pii") as (
            session,
            _,
        ):
            src_id = rest_client.get("/api/v1/projects/f17-pii/sources").json()[0]["source_id"]
            err, prof_env, _ = await call_mcp_json(
                session, "artifact_get", {"kind": "core.source_profile", "key": src_id}
            )
            assert not err
            raw_dump = json.dumps(prof_env)
            assert "alice@example.com" not in raw_dump and "123-45-6789" not in raw_dump

        # 2. Check DocumentMap page-2 mask & OcrPageReceipt UNREDACTED_SCAN_BLOCKED
        async with open_mcp(e2e_ws, profile="state", capability="read_only", project="f17-ocr") as (
            session,
            _,
        ):
            err, dm_got, _ = await call_mcp_json(
                session, "artifact_get", {"kind": "core.document_map", "key": doc_id}
            )
            assert not err
            p2 = next(p for p in dm_got["payload"]["pages"] if p["page_number"] == 2)
            assert p2["heading_preview"] == "" and p2["table_headers"] == []
            err, ocr_page, _ = await call_mcp_json(
                session, "artifact_list", {"kind": "core.ocr_receipt"}
            )
            assert not err and len(ocr_page["items"]) == 1
            ocr_rev = ocr_page["items"][0]["revision_id"]
            is_err, _, pd = await call_mcp_json(
                session, "artifact_get", {"revision_id": ocr_rev}
            )
            assert is_err and pd is not None and pd.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

    asyncio.run(_run())


def test_f17_t2_mcp_steward_artifact_put_wave_sealed_409_and_unknown_kind_400(
    e2e_ws: E2EProjectWorkspace,
    rest_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_r = rest_client.post(
        "/api/v1/projects", json={"project_id": "f17-seal", "domain_namespace": "ibor"}
    )
    base_rev = init_r.json()["active_ontology_rev_id"]
    csv_path = create_csv_fixture(e2e_ws.workspace / "f17_s" / "accounts.csv")
    att = rest_client.post(
        "/api/v1/projects/f17-seal/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    ).json()
    tid = rest_client.get("/api/v1/projects/f17-seal/evidence/tables/index").json()[0]["table_id"]
    rest_client.post(
        "/api/v1/projects/f17-seal/ontology/commit",
        json={
            "yaml_text": build_account_ontology_yaml(
                source_id=att["source_id"], table_id=tid
            ),
            "base_revision_id": base_rev,
            "rationale": "Commit ontology for MCP artifact_put sealed check.",
            "waive_quarantine": True,
        },
    )
    agy = write_fake_agy_bin(
        e2e_ws.root / "agy_f17s",
        draft_ir=build_account_draft_ir_dict("f17-seal", att["source_id"], tid),
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    r = rest_client.post("/api/v1/projects/f17-seal/runs", json={"policy": "balanced", "seal": True})
    assert r.status_code == 202
    import time

    while rest_client.get(f"/api/v1/projects/f17-seal/runs/{r.json()['run_id']}").json()["status"] == "RUNNING":
        time.sleep(0.1)

    async def _run() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="f17-seal"
        ) as (session, _):
            # Unknown kind -> 400 SYNTAX_INVALID_ARGUMENT with context
            is_err, _, pd = await call_mcp_json(
                session,
                "artifact_put",
                {"kind": "custom.unknown", "key": "k", "payload": {}},
            )
            assert is_err and pd is not None
            assert pd.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
            assert pd.context == {"artifact_kind": "custom.unknown"}

            # Sealed wave-1 write -> 409 WAVE_SEALED
            is_err2, _, pd2 = await call_mcp_json(
                session,
                "artifact_put",
                {
                    "kind": "core.vault_waiver",
                    "key": "w1",
                    "wave_id": "wave-1",
                    "payload": {
                        "waiver_id": "w1",
                        "rule_id": "DV2-01",
                        "entity_name": "hub_account",
                        "rationale": "At least twenty characters of waiver rationale text.",
                        "actor": "human",
                    },
                },
            )
            assert is_err2 and pd2 is not None and pd2.error_code == ErrorCode.WAVE_SEALED

    asyncio.run(_run())


def test_f17_t2_mcp_parsing_spillover_ref_when_exceeding_max_inline_bytes(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    pdf_path = create_digital_pdf(
        e2e_ws.workspace / "f17_spill.pdf",
        pages=[f"Page {i}: " + ("Custody Agreement Text " * 30) for i in range(1, 5)],
    )
    spill_dir = e2e_ws.workspace / "spill_out"

    async def _run() -> None:
        async with open_mcp(
            e2e_ws,
            profile="parsing",
            capability="read_only",
            allow_roots=[e2e_ws.workspace],
            max_inline_bytes=128,
            spill_dir=spill_dir,
        ) as (session, _):
            err, res, _ = await call_mcp_json(
                session, "parse_extract", {"uri": str(pdf_path), "redact": True}
            )
            assert not err
            assert "spill_path" in res and Path(res["spill_path"]).is_file()
            assert res["byte_size"] > 128

    asyncio.run(_run())
