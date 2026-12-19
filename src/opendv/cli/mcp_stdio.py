"""Unified Open-DV MCP stdio server (project, state, parsing, analysis, and all profiles)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, InputRequiredResult
from mcp.types import Resource as MCPResource

from opendv.cli._client import resolve_cli_workspace_root
from opendv.cli._mcp_resources import (
    MCP_MAX_INPUT_BYTES,
    McpCapability,
    McpProfile,
    build_concrete_resources,
    register_opendv_resources,
)
from opendv.cli._mcp_stdio_framing import (
    _BoundedLineStdin as _BoundedLineStdin,
)
from opendv.cli._mcp_stdio_framing import (
    _read_bounded_stdin_line as _read_bounded_stdin_line,
)
from opendv.cli._mcp_surface_analysis import (
    ANALYSIS_MCP_TOOL_NAMES,
    MANAGED_ANALYSIS_MCP_TOOL_NAMES,
    STATELESS_ANALYSIS_MCP_TOOL_NAMES,
    allowed_stateless_analysis_tools,
    register_managed_analysis_mcp_tools,
    register_stateless_analysis_mcp_tools,
)
from opendv.cli._mcp_surface_conformance import register_conformance_mcp_tools
from opendv.cli._mcp_surface_lifecycle import (
    MCP_TOOL_NAMES,
    allowed_lifecycle_tools,
    register_lifecycle_mcp_tools,
)
from opendv.cli._mcp_surface_project import (
    STATE_MCP_TOOL_NAMES,
    allowed_state_tools,
    register_state_mcp_tools,
)
from opendv.models import ErrorCode, OpenDVError
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import (
    PARSING_MCP_TOOL_NAMES,
    raise_mcp_tool_error,
    register_parsing_mcp_tools,
)
from opendv.service.os_platform import resolve_user_state_dir
from opendv.service.parsing_svc import ParsingService
from opendv.service.secrets import scoped_env_first
from opendv.service.vault_analysis_svc import VaultAnalysisService


class OpenDVMCPServer(MCPServer):
    """MCPServer subclass enforcing capability denial, <= 2 MB caps, and opendv:// resources."""

    def __init__(
        self,
        *,
        name: str,
        instructions: str,
        profile: McpProfile,
        capability: McpCapability,
        denied_tools: set[str],
        resource_service: OpenDVService | None,
        pinned_project_id: str | None,
    ) -> None:
        super().__init__(name=name, instructions=instructions)
        self._profile = profile
        self._capability = capability
        self._denied_tools = frozenset(denied_tools)
        self._resource_service = resource_service
        self._pinned_project_id = pinned_project_id

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        """Enforce <= 2 MB input size and fail-closed CAPABILITY_DENIED before tool dispatch."""
        if name == "__frame_too_large__":
            raise raise_mcp_tool_error(
                "mcp_frame",
                OpenDVError(
                    f"MCP input frame exceeds {MCP_MAX_INPUT_BYTES} bytes.",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    context={
                        "max_input_bytes": MCP_MAX_INPUT_BYTES,
                        "actual_bytes": int(arguments.get("actual_bytes", MCP_MAX_INPUT_BYTES + 1)),
                    },
                ),
            )
        try:
            arg_bytes = json.dumps(
                arguments, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except TypeError as exc:
            raise raise_mcp_tool_error(
                name,
                OpenDVError(
                    f"Tool '{name}' arguments are not JSON-serializable: {exc}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ),
            ) from exc
        if len(arg_bytes) > MCP_MAX_INPUT_BYTES:
            raise raise_mcp_tool_error(
                name,
                OpenDVError(
                    f"Tool '{name}' arguments exceed {MCP_MAX_INPUT_BYTES} bytes "
                    f"({len(arg_bytes)} bytes).",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                    context={
                        "max_input_bytes": MCP_MAX_INPUT_BYTES,
                        "actual_bytes": len(arg_bytes),
                        "tool": name,
                    },
                ),
            )
        if name in self._denied_tools:
            raise raise_mcp_tool_error(
                name,
                OpenDVError(
                    f"Tool '{name}' is denied under capability '{self._capability}' "
                    f"(profile '{self._profile}').",
                    error_code=ErrorCode.CAPABILITY_DENIED,
                    context={
                        "capability": self._capability,
                        "profile": self._profile,
                        "tool": name,
                    },
                ),
            )
        return await super().call_tool(name, arguments, context)

    async def list_resources(self) -> list[MCPResource]:
        """Return statically bounded <= 25 concrete opendv:// URIs (no URI templates)."""
        if self._profile not in ("state", "all") or self._resource_service is None:
            return await super().list_resources()
        return await asyncio.to_thread(
            build_concrete_resources,
            self._resource_service,
            pinned_project_id=self._pinned_project_id,
        )

    async def run_stdio_async(self) -> None:
        """Run the server over stdio with a <= 2 MB bounded frame reader."""
        bounded_stdin = cast(anyio.AsyncFile[str], _BoundedLineStdin(MCP_MAX_INPUT_BYTES))
        async with stdio_server(stdin=bounded_stdin) as (read_stream, write_stream):
            await self._lowlevel_server.run(
                read_stream,
                write_stream,
                self._lowlevel_server.create_initialization_options(),
            )


def _validate_mcp_serve_args(
    *,
    transport: str,
    profile: McpProfile,
    capability: McpCapability,
    project_id: str | None,
    allow_roots: Sequence[Path] | None,
    analysis_allow_roots: Sequence[Path] | None,
    allow_unredacted: bool,
    max_inline_bytes: int | None,
    spill_dir: Path | None,
) -> None:
    if transport != "stdio":
        raise OpenDVError(
            f"Unsupported MCP transport '{transport}'; only 'stdio' is supported.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if profile not in ("project", "state", "parsing", "analysis", "all"):
        raise OpenDVError(
            f"Unsupported MCP profile '{profile}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if capability not in ("read_only", "agent_stage", "steward_full"):
        raise OpenDVError(
            f"Unsupported MCP capability '{capability}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if max_inline_bytes is not None and max_inline_bytes < 1:
        raise OpenDVError(
            "--max-inline-bytes must be >= 1.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if profile in ("project", "state"):
        if (
            allow_unredacted
            or allow_roots is not None
            or analysis_allow_roots is not None
            or max_inline_bytes is not None
            or spill_dir is not None
        ):
            raise OpenDVError(
                "Parsing flags (--allow-root, --allow-unredacted, --max-inline-bytes, "
                f"--spill-dir) cannot be used with --profile {profile}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if profile == "project" and (project_id is None or not project_id.strip()):
            raise OpenDVError(
                "--project is required for --profile project.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if profile == "state" and project_id is not None and not project_id.strip():
            raise OpenDVError(
                "--project must not be blank when provided.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    elif profile == "parsing":
        if project_id is not None or analysis_allow_roots is not None:
            raise OpenDVError(
                "--project cannot be passed with --profile parsing.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    elif profile == "analysis":
        if (
            project_id is not None
            or allow_unredacted
            or max_inline_bytes is not None
            or spill_dir is not None
        ):
            raise OpenDVError(
                "--profile analysis accepts only --allow-root; --project, "
                "--allow-unredacted, --max-inline-bytes, and --spill-dir are forbidden.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if capability != "read_only":
            raise OpenDVError(
                "--profile analysis requires --capability read_only.",
                error_code=ErrorCode.CAPABILITY_DENIED,
                context={"capability": capability},
            )
    elif profile == "all" and (project_id is None or not project_id.strip()):
        raise OpenDVError(
            "--project is required for --profile all.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    if allow_unredacted and capability != "steward_full":
        raise OpenDVError(
            "--allow-unredacted requires --capability steward_full.",
            error_code=ErrorCode.CAPABILITY_DENIED,
            context={"capability": capability},
        )


def _compute_denied_tools(
    *,
    profile: McpProfile,
    capability: McpCapability,
    pinned_project: bool,
    allow_analysis_roots: bool = False,
) -> set[str]:
    denied: set[str] = set()
    allowed: set[str] = set()
    if profile == "project":
        denied.update(MCP_TOOL_NAMES)
        allowed.update(allowed_lifecycle_tools(capability))
    elif profile == "state":
        denied.update(STATE_MCP_TOOL_NAMES)
        allowed.update(allowed_state_tools(capability, pinned_project=pinned_project))
    elif profile == "parsing":
        pass
    elif profile == "analysis":
        denied.update(STATELESS_ANALYSIS_MCP_TOOL_NAMES)
        allowed.update(allowed_stateless_analysis_tools(capability))
    elif profile == "all":
        denied.update(MCP_TOOL_NAMES)
        allowed.update(allowed_lifecycle_tools(capability))
        denied.update(STATE_MCP_TOOL_NAMES)
        allowed.update(allowed_state_tools(capability, pinned_project=pinned_project))
        denied.update(STATELESS_ANALYSIS_MCP_TOOL_NAMES)
        if allow_analysis_roots:
            allowed.update(allowed_stateless_analysis_tools(capability))
    return denied - allowed


def _build_instructions(
    *, profile: McpProfile, capability: McpCapability, project_id: str | None
) -> str:
    if profile in ("parsing", "analysis"):
        return (
            f"Open-DV V2 stateless {profile} MCP server (capability={capability}). "
            "Errors carry structured ProblemDetails JSON."
        )
    scope = f"pinned to project '{project_id}'" if project_id is not None else "workspace-scoped"
    return (
        f"Open-DV V2 unified MCP server (profile={profile}, capability={capability}, {scope}). "
        "Errors carry structured ProblemDetails JSON."
    )


def create_mcp_stdio_server(
    *,
    profile: McpProfile = "project",
    capability: McpCapability = "read_only",
    project_id: str | None = None,
    workspace_root: Path | str | None = None,
    state_dir: Path | None = None,
    service: OpenDVService | None = None,
    parsing_service: ParsingService | None = None,
    analysis_service: VaultAnalysisService | None = None,
    allow_roots: Sequence[Path] | None = None,
    analysis_allow_roots: Sequence[Path] | None = None,
    allow_unredacted: bool = False,
    max_inline_bytes: int | None = None,
    spill_dir: Path | None = None,
    transport: str = "stdio",
) -> OpenDVMCPServer:
    """Create unified Open-DV stdio MCP server across project, state, parsing, analysis, or all."""
    _validate_mcp_serve_args(
        transport=transport,
        profile=profile,
        capability=capability,
        project_id=project_id,
        allow_roots=allow_roots,
        analysis_allow_roots=analysis_allow_roots,
        allow_unredacted=allow_unredacted,
        max_inline_bytes=max_inline_bytes,
        spill_dir=spill_dir,
    )

    resolved_root = resolve_cli_workspace_root(workspace_root)
    svc: OpenDVService | None = None
    if profile in ("project", "state", "all"):
        svc = service if service is not None else OpenDVService(resolved_root, state_dir=state_dir)

    eff_analysis_roots: list[Path] | None = None
    if profile == "analysis":
        eff_analysis_roots = (
            list(analysis_allow_roots)
            if analysis_allow_roots is not None
            else (list(allow_roots) if allow_roots is not None else [resolved_root])
        )
    elif profile == "all" and analysis_allow_roots is not None:
        eff_analysis_roots = list(analysis_allow_roots)

    denied_tools = _compute_denied_tools(
        profile=profile,
        capability=capability,
        pinned_project=project_id is not None,
        allow_analysis_roots=eff_analysis_roots is not None,
    )
    mcp = OpenDVMCPServer(
        name="opendv",
        instructions=_build_instructions(
            profile=profile, capability=capability, project_id=project_id
        ),
        profile=profile,
        capability=capability,
        denied_tools=denied_tools,
        resource_service=svc if profile in ("state", "all") else None,
        pinned_project_id=project_id,
    )

    if profile in ("project", "all"):
        assert project_id is not None and svc is not None
        register_lifecycle_mcp_tools(
            mcp, svc=svc, project_id=project_id, capability=capability
        )
        register_managed_analysis_mcp_tools(
            mcp, svc=svc, project_id=project_id, capability=capability
        )
        register_conformance_mcp_tools(
            mcp, svc=svc, project_id=project_id, capability=capability
        )

    if profile in ("state", "all"):
        assert svc is not None
        register_state_mcp_tools(
            mcp,
            svc=svc,
            capability=capability,
            pinned_project_id=project_id,
            include_shared=(profile == "state"),
        )
        register_opendv_resources(mcp, svc=svc, pinned_project_id=project_id)

    if profile in ("parsing", "all"):
        eff_roots = list(allow_roots) if allow_roots is not None else [resolved_root]
        eff_spill = (
            spill_dir
            if spill_dir is not None
            else (resolve_user_state_dir(state_dir) / "parse_spill")
        )
        p_svc = (
            parsing_service
            if parsing_service is not None
            else ParsingService(workspace_root=resolved_root, allowed_roots=eff_roots)
        )
        eff_max_inline = 65_536 if max_inline_bytes is None else max_inline_bytes
        register_parsing_mcp_tools(
            mcp,
            parsing_service=p_svc,
            allow_roots=eff_roots,
            allow_unredacted=allow_unredacted,
            max_inline_bytes=eff_max_inline,
            spill_dir=eff_spill,
            workspace_root=resolved_root,
            capability=capability,
        )

    if eff_analysis_roots is not None:
        a_svc = (
            analysis_service
            if analysis_service is not None
            else VaultAnalysisService(
                workspace_root=resolved_root,
                allowed_roots=eff_analysis_roots,
            )
        )
        register_stateless_analysis_mcp_tools(
            mcp,
            analysis_service=a_svc,
            allow_roots=eff_analysis_roots,
            capability=capability,
        )

    return mcp


def run_mcp_stdio_server(
    *,
    profile: McpProfile = "project",
    capability: McpCapability = "read_only",
    project_id: str | None = None,
    workspace_root: Path | str | None = None,
    state_dir: Path | None = None,
    allow_roots: Sequence[Path] | None = None,
    analysis_allow_roots: Sequence[Path] | None = None,
    allow_unredacted: bool = False,
    max_inline_bytes: int | None = None,
    spill_dir: Path | None = None,
    cli_env_first: bool = False,
    transport: str = "stdio",
) -> None:
    """Start the blocking JSON-RPC stdio loop for the Open-DV MCP server."""
    _validate_mcp_serve_args(
        transport=transport,
        profile=profile,
        capability=capability,
        project_id=project_id,
        allow_roots=allow_roots,
        analysis_allow_roots=analysis_allow_roots,
        allow_unredacted=allow_unredacted,
        max_inline_bytes=max_inline_bytes,
        spill_dir=spill_dir,
    )
    resolved_root = resolve_cli_workspace_root(workspace_root)
    svc: OpenDVService | None = (
        OpenDVService(resolved_root, state_dir=state_dir)
        if profile in ("project", "state", "all")
        else None
    )
    try:
        with scoped_env_first(cli_env_first):
            server = create_mcp_stdio_server(
                profile=profile,
                capability=capability,
                project_id=project_id,
                workspace_root=resolved_root,
                state_dir=state_dir,
                service=svc,
                allow_roots=allow_roots,
                analysis_allow_roots=analysis_allow_roots,
                allow_unredacted=allow_unredacted,
                max_inline_bytes=max_inline_bytes,
                spill_dir=spill_dir,
                transport=transport,
            )
            server.run(transport="stdio")
    finally:
        if svc is not None:
            svc.close()


__all__ = [
    "ANALYSIS_MCP_TOOL_NAMES",
    "MANAGED_ANALYSIS_MCP_TOOL_NAMES",
    "MCP_TOOL_NAMES",
    "PARSING_MCP_TOOL_NAMES",
    "STATELESS_ANALYSIS_MCP_TOOL_NAMES",
    "STATE_MCP_TOOL_NAMES",
    "OpenDVMCPServer",
    "create_mcp_stdio_server",
    "run_mcp_stdio_server",
]
