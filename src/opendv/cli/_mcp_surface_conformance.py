"""Layer-5 stdio MCP conformance registry, mount, and explain-scope tools (D16 split)."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server.mcpserver import MCPServer

from opendv.cli._mcp_resources import McpCapability, bound_json_payload
from opendv.models.conformance import MountEmissionMode
from opendv.models.wire_dtos_vault import ExplainScopeResp
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import run_mcp_sync

CONFORMANCE_READ_ONLY_MCP_TOOL_NAMES: tuple[str, ...] = (
    "registry_status",
    "registry_verify",
    "project_mount_list",
    "project_mount_diff",
    "vault_explain_scope",
)
CONFORMANCE_AGENT_MCP_TOOL_NAMES: tuple[str, ...] = (
    "registry_init",
    "registry_propose",
    "project_mount_add",
    "project_mount_upgrade",
)
CONFORMANCE_MCP_TOOL_NAMES: tuple[str, ...] = (
    *CONFORMANCE_READ_ONLY_MCP_TOOL_NAMES,
    *CONFORMANCE_AGENT_MCP_TOOL_NAMES,
)


def allowed_conformance_tools(capability: McpCapability) -> set[str]:
    """Return allowed conformance MCP tools for the requested capability tier."""
    if capability == "read_only":
        return set(CONFORMANCE_READ_ONLY_MCP_TOOL_NAMES)
    return set(CONFORMANCE_MCP_TOOL_NAMES)


def register_conformance_mcp_tools(
    mcp: MCPServer,
    *,
    svc: OpenDVService,
    project_id: str,
    capability: McpCapability,
) -> None:
    """Register capability-gated conformance registry, mount, and explain-scope MCP tools."""
    allowed = allowed_conformance_tools(capability)

    if "registry_status" in allowed:

        @mcp.tool(
            name="registry_status",
            description="Inspect Git conformance registry counts, HEAD SHA, and Merkle digest.",
        )
        async def registry_status(registry_path: str) -> dict[str, Any]:
            def _call() -> dict[str, Any]:
                res = svc.get_conformance_registry_status(registry_path)
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="registry_status output exceeds 64 KB.",
                    hint="Inspect a smaller registry directory or use opendv registry status.",
                )

            return await asyncio.to_thread(run_mcp_sync, "registry_status", _call)

    if "registry_verify" in allowed:

        @mcp.tool(
            name="registry_verify",
            description="Verify conformance registry JCS schemas, ownership, and witness vectors.",
        )
        async def registry_verify(registry_path: str) -> dict[str, Any]:
            def _call() -> dict[str, Any]:
                res = svc.verify_conformance_registry(registry_path)
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="registry_verify output exceeds 64 KB.",
                    hint="Run opendv registry verify for full verification diagnostics.",
                )

            return await asyncio.to_thread(run_mcp_sync, "registry_verify", _call)

    if "project_mount_list" in allowed:

        @mcp.tool(
            name="project_mount_list",
            description="List pinned upstream mounts with UPSTREAM_WAVE_AVAILABLE advisories.",
        )
        async def project_mount_list(
            wave_id: str | None = None,
            registry_path: str | None = None,
        ) -> list[dict[str, Any]] | dict[str, Any]:
            def _call() -> list[dict[str, Any]] | dict[str, Any]:
                res = svc.list_mounted_contracts(
                    project_id, wave_id=wave_id, registry_path=registry_path
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"project_mount_list ({len(res)} mounts) exceeds 64 KB.",
                    hint="Use opendv project mount list for full output.",
                )

            return await asyncio.to_thread(run_mcp_sync, "project_mount_list", _call)

    if "project_mount_diff" in allowed:

        @mcp.tool(
            name="project_mount_diff",
            description="Diff pinned project mounts against a contract file, bundle, or registry.",
        )
        async def project_mount_diff(
            entity_name: str | None = None,
            contract_file: str | None = None,
            from_bundle: str | None = None,
            registry_path: str | None = None,
            wave_id: str | None = None,
        ) -> list[dict[str, Any]] | dict[str, Any]:
            def _call() -> list[dict[str, Any]] | dict[str, Any]:
                res = svc.diff_mounted_contracts(
                    project_id,
                    contract_file=contract_file,
                    from_bundle=from_bundle,
                    registry_path=registry_path,
                    entity_name=entity_name,
                    wave_id=wave_id,
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"project_mount_diff ({len(res)} entries) exceeds 64 KB.",
                    hint="Pass entity_name to narrow the mount diff.",
                )

            return await asyncio.to_thread(run_mcp_sync, "project_mount_diff", _call)

    if "vault_explain_scope" in allowed:

        @mcp.tool(
            name="vault_explain_scope",
            description="Dry-run dirty-table, Z3 invalidation, shard, and token scope estimate.",
        )
        async def vault_explain_scope(
            wave_id: str | None = None,
            full_rebuild: bool = False,
            registry_path: str | None = None,
        ) -> ExplainScopeResp | dict[str, Any]:
            def _call() -> ExplainScopeResp | dict[str, Any]:
                res = svc.explain_run_scope(
                    project_id,
                    wave_id=wave_id,
                    full_rebuild=full_rebuild,
                    registry_path=registry_path,
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="vault_explain_scope response exceeds 64 KB.",
                    hint="Use opendv vault build --explain-scope for full output.",
                )

            return await asyncio.to_thread(run_mcp_sync, "vault_explain_scope", _call)

    if "registry_init" in allowed:

        @mcp.tool(
            name="registry_init",
            description="Initialize a one-file-per-contract conformance registry directory.",
        )
        async def registry_init(registry_path: str) -> dict[str, Any]:
            def _call() -> dict[str, Any]:
                res = svc.init_conformance_registry(registry_path)
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="registry_init output exceeds 64 KB.",
                    hint="Inspect the initialized directory via registry_status.",
                )

            return await asyncio.to_thread(run_mcp_sync, "registry_init", _call)

    if "registry_propose" in allowed:

        @mcp.tool(
            name="registry_propose",
            description="Write local conformance contract proposals from project IR (no Git push).",
        )
        async def registry_propose(
            registry_path: str,
            hub_name: str | None = None,
            crosswalk_name: str | None = None,
            target_schema_hint: str = "vault_core",
        ) -> dict[str, Any]:
            def _call() -> dict[str, Any]:
                res = svc.propose_conformance_from_project(
                    registry_path,
                    project_id,
                    hub_name=hub_name,
                    crosswalk_name=crosswalk_name,
                    target_schema_hint=target_schema_hint,
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="registry_propose output exceeds 64 KB.",
                    hint="Run opendv registry status to inspect written proposal files.",
                )

            return await asyncio.to_thread(run_mcp_sync, "registry_propose", _call)

    if "project_mount_add" in allowed:

        @mcp.tool(
            name="project_mount_add",
            description="Copy-on-pin a PublishedDomainContract JSON or .opendv.zip into project.",
        )
        async def project_mount_add(
            role: MountEmissionMode = "EXTERNAL_READ_ONLY",
            contract_file: str | None = None,
            from_bundle: str | None = None,
            entity_name: str | None = None,
            wave_id: str | None = None,
        ) -> list[dict[str, Any]] | dict[str, Any]:
            def _call() -> list[dict[str, Any]] | dict[str, Any]:
                res = [
                    m.model_dump(mode="json")
                    for m in svc.mount_conformance_contract(
                        project_id,
                        role=role,
                        contract_file=contract_file,
                        from_bundle=from_bundle,
                        entity_name=entity_name,
                        wave_id=wave_id,
                    )
                ]
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="project_mount_add response exceeds 64 KB.",
                    hint="Inspect mounted contracts with project_mount_list.",
                )

            return await asyncio.to_thread(run_mcp_sync, "project_mount_add", _call)

    if "project_mount_upgrade" in allowed:

        @mcp.tool(
            name="project_mount_upgrade",
            description="Upgrade pinned mounted contracts while enforcing epoch monotonicity.",
        )
        async def project_mount_upgrade(
            entity_name: str | None = None,
            contract_file: str | None = None,
            from_bundle: str | None = None,
            registry_path: str | None = None,
            wave_id: str | None = None,
        ) -> list[dict[str, Any]] | dict[str, Any]:
            def _call() -> list[dict[str, Any]] | dict[str, Any]:
                res = [
                    m.model_dump(mode="json")
                    for m in svc.upgrade_mounted_contract(
                        project_id,
                        entity_name=entity_name,
                        contract_file=contract_file,
                        from_bundle=from_bundle,
                        registry_path=registry_path,
                        wave_id=wave_id,
                    )
                ]
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary="project_mount_upgrade response exceeds 64 KB.",
                    hint="Inspect mounted contracts with project_mount_list.",
                )

            return await asyncio.to_thread(run_mcp_sync, "project_mount_upgrade", _call)


__all__ = [
    "CONFORMANCE_AGENT_MCP_TOOL_NAMES",
    "CONFORMANCE_MCP_TOOL_NAMES",
    "CONFORMANCE_READ_ONLY_MCP_TOOL_NAMES",
    "allowed_conformance_tools",
    "register_conformance_mcp_tools",
]
