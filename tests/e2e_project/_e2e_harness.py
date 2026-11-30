"""Opaque-box E2E harness barrel re-exporting CLI, REST, MCP, fake-agy, bundle, and fixture helpers."""

from __future__ import annotations

from tests.e2e_project._e2e_bundles_fixtures import (
    build_account_draft_ir_dict,
    build_account_ontology_yaml,
    build_minimal_bundle_v2,
    copy_public_am_file,
    create_csv_fixture,
    create_digital_pdf,
    create_scanned_pdf,
    jcs_bytes,
    jcs_sha256,
    tamper_zip_bytes,
)
from tests.e2e_project._e2e_cli_rest import (
    CliRunResult,
    LoopbackServer,
    loopback_server,
    open_rest_client,
    run_cli_fast,
    run_cli_subproc,
)
from tests.e2e_project._e2e_mcp_agy import (
    RawMcpProcess,
    call_mcp_json,
    open_mcp,
    raw_mcp_proc,
    read_mcp_resource_json,
    update_fake_agy_wave,
    write_fake_agy_bin,
)

__all__ = [
    "CliRunResult",
    "LoopbackServer",
    "RawMcpProcess",
    "build_account_draft_ir_dict",
    "build_account_ontology_yaml",
    "build_minimal_bundle_v2",
    "call_mcp_json",
    "copy_public_am_file",
    "create_csv_fixture",
    "create_digital_pdf",
    "create_scanned_pdf",
    "jcs_bytes",
    "jcs_sha256",
    "loopback_server",
    "open_mcp",
    "open_rest_client",
    "raw_mcp_proc",
    "read_mcp_resource_json",
    "run_cli_fast",
    "run_cli_subproc",
    "tamper_zip_bytes",
    "update_fake_agy_wave",
    "write_fake_agy_bin",
]
