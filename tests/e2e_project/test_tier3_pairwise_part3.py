"""Tier 3 pairwise cross-feature E2E tests (Part 3: Scenarios 13-17)."""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from typing import Any

import anyio
import pytest

from opendv.models.errors import CliExitCode, ErrorCode
from tests.e2e_project._e2e_harness import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    call_mcp_json,
    create_csv_fixture,
    loopback_server,
    open_mcp,
    open_rest_client,
    read_mcp_resource_json,
    run_cli_subproc,
    write_fake_agy_bin,
)
from tests.e2e_project.conftest import E2EProjectWorkspace


def _setup_sealed_wave1(
    client: Any,
    ws: E2EProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    project_id: str,
    *,
    agy_dir_name: str,
) -> tuple[str, str, str]:
    resp = client.post(
        "/api/v1/projects",
        json={
            "project_id": project_id,
            "domain_namespace": "ibor",
            "baseline_content": build_account_ontology_yaml(),
            "baseline_format": "yaml",
        },
    )
    assert resp.status_code == 200, resp.text
    csv_path = create_csv_fixture(ws.workspace / f"{project_id}_w1.csv")
    src = client.post(
        f"/api/v1/projects/{project_id}/sources",
        json={"kind": "csv", "uri_or_filename": str(csv_path)},
    )
    assert src.status_code == 200, src.text
    sid = src.json()["source_id"]
    tid = client.get(f"/api/v1/projects/{project_id}/evidence/tables/index").json()[0]["table_id"]
    agy = write_fake_agy_bin(
        ws.root / agy_dir_name,
        draft_ir=build_account_draft_ir_dict(project_id, sid, tid, wave_number=1),
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(agy))
    run = client.post(f"/api/v1/projects/{project_id}/runs", json={"policy": "balanced", "seal": True})
    assert run.status_code == 202, run.text
    run_id = run.json()["run_id"]
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        cur = client.get(f"/api/v1/projects/{project_id}/runs/{run_id}").json()
        if cur["status"] in ("COMPLETED", "FAILED"):
            assert cur["status"] == "COMPLETED"
            return sid, tid, run_id
        time.sleep(0.05)
    raise TimeoutError(f"Run {run_id} did not finish")


def test_t3_13_loopback_d18_middleware_streaming_bundle_and_lifespan_close(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 13: Loopback D18 middleware (Host/Origin/415) x Streaming bundle x OpenDVService.close()."""
    with loopback_server(e2e_ws) as srv, srv.client() as http:
        bad_host = http.get("/api/v1/projects", headers={"Host": "evil.example.com"})
        assert bad_host.status_code == 403
        assert bad_host.headers["content-type"].startswith("application/problem+json")
        assert bad_host.json()["error_code"] == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN

        bad_origin = http.post(
            "/api/v1/projects",
            json={"project_id": "t3-d18", "domain_namespace": "ibor"},
            headers={"Origin": "https://evil.example.com"},
        )
        assert bad_origin.status_code == 403
        assert bad_origin.json()["error_code"] == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN

        bad_ct = http.post(
            "/api/v1/projects",
            content=b'{"project_id":"t3-d18","domain_namespace":"ibor"}',
            headers={"Content-Type": "text/plain"},
        )
        assert bad_ct.status_code == 415
        assert bad_ct.json()["error_code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE

        assert (
            http.post(
                "/api/v1/projects",
                json={"project_id": "t3-d18", "domain_namespace": "ibor"},
            ).status_code
            == 200
        )

        with http.stream("GET", "/api/v1/projects/t3-d18/bundle?mode=core_project_state") as strm:
            assert strm.status_code == 200
            assert strm.headers["content-type"].startswith("application/zip")
            raw_zip = b"".join(strm.iter_bytes())
        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            assert "manifest.json" in zf.namelist()

    db_file = e2e_ws.project_sqlite("t3-d18")
    assert db_file.is_file()
    renamed = db_file.with_suffix(".sqlite.closed")
    db_file.rename(renamed)
    renamed.rename(db_file)


def test_t3_14_grounding_and_mcp_receipts_export_import_downgrade_and_verify(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 14: core.grounding_receipt / core.mcp_receipt export/import (imported_unverified) x verify."""
    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects",
                json={"project_id": "t3-rcpt", "domain_namespace": "ibor"},
            ).status_code
            == 200
        )

    async def _seed_receipts() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="t3-rcpt"
        ) as (sess, _tools):
            g_err, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.grounding_receipt",
                    "key": "grnd-1",
                    "wave_id": "wave-1",
                    "payload": {
                        "receipt_id": "grnd-1",
                        "target_kind": "table_anchor",
                        "table_id": "tbl-acct",
                        "schema_fingerprint": "fp-abc",
                        "standard_uri": "https://spec.edmcouncil.org/fibo/Account",
                        "reference_pack_id": "fibo-core-v2",
                        "reference_pack_sha256": hashlib.sha256(b"pack").hexdigest(),
                        "confidence": "0.92",
                        "mapping_type": "skos:exactMatch",
                        "provenance": "server_verified",
                    },
                },
            )
            assert not g_err
            m_err, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.mcp_receipt",
                    "key": "mcpr-1",
                    "payload": {
                        "receipt_id": "mcpr-1",
                        "server_id": "fibo-ext",
                        "tool_name": "lookup_term",
                        "args_sha256": hashlib.sha256(b"{}").hexdigest(),
                        "content_sha256": hashlib.sha256(b"ok").hexdigest(),
                        "masked_excerpt": "Custody account definition",
                    },
                },
            )
            assert not m_err

    anyio.run(_seed_receipts)

    bundle_path = e2e_ws.workspace / "t3-rcpt.opendv.zip"
    exp = run_cli_subproc(e2e_ws, ["project", "export", "--project", "t3-rcpt", "--out", str(bundle_path)])
    assert exp.returncode == 0
    assert run_cli_subproc(e2e_ws, ["project", "delete", "--project", "t3-rcpt"]).returncode == 0

    imp = run_cli_subproc(e2e_ws, ["project", "import", str(bundle_path)])
    assert imp.returncode == 0, imp.stdout
    assert set(imp.data["unverified_receipt_ids"]) >= {"grnd-1", "mcpr-1"}
    assert imp.data["audit_claim_notice"]

    async def _check_downgrade() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="read_only", project="t3-rcpt"
        ) as (sess, _tools):
            err, page, _ = await call_mcp_json(
                sess, "artifact_list", {"kind": "core.grounding_receipt"}
            )
            assert not err and page["items"]
            rev_id = page["items"][0]["revision_id"]
            g_err, g_env, _ = await call_mcp_json(sess, "artifact_get", {"revision_id": rev_id})
            assert not g_err
            assert g_env["payload"]["provenance"] == "imported_unverified"

    anyio.run(_check_downgrade)
    ver = run_cli_subproc(e2e_ws, ["project", "verify", "--project", "t3-rcpt"])
    assert ver.returncode == 0
    assert ver.data["ok"] is True


def test_t3_15_untargeted_step6_no_auto_open_vs_explicit_sealed_wave_409(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 15: Untargeted Step-6 (vault waive / horizon) when open_wave_id is None vs --wave wave-1."""
    with open_rest_client(e2e_ws) as client:
        _, _, run_id = _setup_sealed_wave1(
            client, e2e_ws, monkeypatch, "t3-step6w", agy_dir_name="agy_t3_15"
        )
        assert client.get("/api/v1/projects/t3-step6w").json()["open_wave_id"] is None

        w_sealed = client.post(
            "/api/v1/projects/t3-step6w/vault/waivers",
            json={
                "waiver_id": "w-sealed",
                "rule_id": "V6B-01",
                "entity_name": "hub_account",
                "rationale": "Explicit sealed wave waiver must fail with WAVE_SEALED.",
                "wave_id": "wave-1",
            },
        )
        assert w_sealed.status_code == 409
        assert w_sealed.json()["error_code"] == ErrorCode.WAVE_SEALED

        h_sealed = client.post(
            f"/api/v1/projects/t3-step6w/runs/{run_id}/horizon",
            json={"action": "accept", "notes": "Reject sealed wave-1", "wave_id": "wave-1"},
        )
        assert h_sealed.status_code == 409
        assert h_sealed.json()["error_code"] == ErrorCode.WAVE_SEALED

        # Untargeted Step-6 waiver/horizon disallows auto-open (422 no_open_wave)
        w_untargeted = client.post(
            "/api/v1/projects/t3-step6w/vault/waivers",
            json={
                "waiver_id": "w-auto",
                "rule_id": "V6B-01",
                "entity_name": "hub_account",
                "rationale": "Untargeted waiver when open_wave_id is None must fail.",
            },
        )
        assert w_untargeted.status_code == 422
        assert w_untargeted.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED
        assert w_untargeted.json()["context"]["reason"] == "no_open_wave"

        h_untargeted = client.post(
            f"/api/v1/projects/t3-step6w/runs/{run_id}/horizon",
            json={"action": "accept", "notes": "Untargeted horizon when no OPEN wave"},
        )
        assert h_untargeted.status_code == 422
        assert h_untargeted.json()["error_code"] == ErrorCode.VERIFICATION_GATE_FAILED
        assert client.get("/api/v1/projects/t3-step6w").json()["open_wave_id"] is None


def test_t3_16_steward_artifact_put_18_policies_and_cursor_pagination(
    e2e_ws: E2EProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair 16: steward_full artifact_put x sealed-wave freeze vs append_only x cursor pagination."""
    with open_rest_client(e2e_ws) as client:
        _setup_sealed_wave1(client, e2e_ws, monkeypatch, "t3-art", agy_dir_name="agy_t3_16")

    async def _exercise_artifacts() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="t3-art"
        ) as (sess, _tools):
            for kind, key, payload in (
                (
                    "core.vault_waiver",
                    "w-frz",
                    {
                        "waiver_id": "w-frz",
                        "rule_id": "V6B-01",
                        "entity_name": "hub_account",
                        "rationale": "Freeze policy must reject sealed wave-1 mutations.",
                        "actor": "human",
                    },
                ),
                (
                    "core.ontology_waiver",
                    "ow-frz",
                    {
                        "rule_id": "ONT-AP-001",
                        "concept_uri": "urn:ibor:Account",
                        "rationale": "Freeze policy blocks ontology waiver on sealed wave-1.",
                    },
                ),
            ):
                err, res, _ = await call_mcp_json(
                    sess,
                    "artifact_put",
                    {"kind": kind, "key": key, "wave_id": "wave-1", "payload": payload},
                )
                assert err and res["error_code"] == ErrorCode.WAVE_SEALED

            ok_cfg, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.target_config",
                    "key": "duckdb_local",
                    "wave_id": "wave-1",
                    "payload": {"schema_prefix": "dv2_"},
                },
            )
            assert not ok_cfg
            ok_tm, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.target_manifest",
                    "key": "duckdb_local",
                    "wave_id": "wave-1",
                    "payload": {
                        "target_id": "duckdb_local",
                        "last_compiled_wave": 1,
                        "last_materialized_wave": 1,
                        "verification_tier": "RUNTIME_VERIFIED",
                        "certification_status": "CERTIFIED",
                    },
                },
            )
            assert not ok_tm

            for idx in range(14):
                a_err, _, _ = await call_mcp_json(
                    sess,
                    "artifact_put",
                    {
                        "kind": "core.audit_log",
                        "key": f"audit-{idx:02d}",
                        "wave_id": "wave-1",
                        "payload": {
                            "event_type": "STEWARD_NOTE",
                            "actor": "human",
                            "step": "step6",
                            "summary": f"Audit event {idx}",
                        },
                    },
                )
                assert not a_err

            seen_revs: list[str] = []
            cursor: str | None = None
            pages = 0
            while True:
                args: dict[str, Any] = {"kind": "core.audit_log", "limit": 5}
                if cursor is not None:
                    args["cursor"] = cursor
                p_err, page, _ = await call_mcp_json(sess, "artifact_list", args)
                assert not p_err
                pages += 1
                seen_revs.extend(item["revision_id"] for item in page["items"])
                cursor = page.get("next_cursor")
                if cursor is None:
                    break
            assert pages >= 3
            assert len(seen_revs) >= 14
            assert len(seen_revs) == len(set(seen_revs))

    anyio.run(_exercise_artifacts)


def test_t3_17_mcp_allow_unredacted_capability_gate_and_resource_templates_truncation(
    e2e_ws: E2EProjectWorkspace,
) -> None:
    """Pair 17: --allow-unredacted capability gate x resources/templates/list & <=64KB truncation."""
    denied = run_cli_subproc(
        e2e_ws,
        [
            "mcp",
            "serve",
            "--profile",
            "parsing",
            "--capability",
            "read_only",
            "--allow-unredacted",
        ],
    )
    assert denied.returncode == CliExitCode.VALIDATION_ERROR
    assert denied.error_code == ErrorCode.CAPABILITY_DENIED

    with open_rest_client(e2e_ws) as client:
        assert (
            client.post(
                "/api/v1/projects", json={"project_id": "t3-res", "domain_namespace": "ibor"}
            ).status_code
            == 200
        )

    async def _check_resources() -> None:
        async with open_mcp(
            e2e_ws, profile="state", capability="steward_full", project="t3-res"
        ) as (sess, _tools):
            tmpls = await sess.list_resource_templates()
            uris = {t.uri_template for t in tmpls.resource_templates}
            assert uris == {
                "opendv://projects/{project_id}",
                "opendv://projects/{project_id}/waves",
                "opendv://projects/{project_id}/waves/{wave_id}",
                "opendv://projects/{project_id}/artifacts/{kind}/{key}",
                "opendv://projects/{project_id}/sources",
                "opendv://skills/{skill_name}",
                "opendv://skills/{skill_name}/references/{ref_name}",
            }
            p_err, _, _ = await call_mcp_json(
                sess,
                "artifact_put",
                {
                    "kind": "core.audit_log",
                    "key": "big-audit",
                    "payload": {
                        "event_type": "BIG_EVENT",
                        "actor": "human",
                        "step": "step1",
                        "summary": "X" * 75_000,
                    },
                },
            )
            assert not p_err
            res_obj = await read_mcp_resource_json(
                sess, "opendv://projects/t3-res/artifacts/core.audit_log/big-audit"
            )
            assert res_obj["truncated"] is True
            assert res_obj["total_bytes"] > 65_536
            assert len(res_obj["sha256"]) == 64
            assert len(json.dumps(res_obj).encode("utf-8")) <= 65_536

    anyio.run(_check_resources)
