"""Read-only `opendv://skills/...` MCP resource helpers (Layer 5)."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError
from mcp.types import Resource as MCPResource
from pydantic import ValidationError

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.service._mcp_parse_tools import raise_mcp_tool_error
from opendv.service.skills_svc import list_bundled_skills, read_bundled_skill


def build_skill_concrete_resources(remaining_slots: int) -> list[MCPResource]:
    """Return concrete `opendv://skills/<name>` entries fitting inside `remaining_slots`."""
    if remaining_slots <= 0:
        return []
    out: list[MCPResource] = []
    for item in list_bundled_skills():
        if len(out) >= remaining_slots:
            break
        s_name = str(item["name"])
        desc = str(item.get("description") or f"Bundled Open-DV skill '{s_name}'.")[:240]
        out.append(
            MCPResource(
                uri=f"opendv://skills/{s_name}",
                name=f"skill:{s_name}",
                description=desc,
                mime_type="text/markdown",
            )
        )
    return out


def _read_bounded_skill_text(
    uri: str,
    skill_name: str,
    *,
    ref_name: str | None,
    max_bytes: int,
) -> str:
    try:
        md, _ = read_bundled_skill(skill_name, ref_name=ref_name)
        if len(md.encode("utf-8")) > max_bytes:
            raise OpenDVError(
                f"Skill resource '{uri}' exceeds {max_bytes} bytes.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    except (OpenDVError, ValidationError, ValueError, OSError, RuntimeError) as exc:
        err_str = (
            exc.to_problem_details(instance=uri).model_dump_json()
            if isinstance(exc, OpenDVError)
            else str(raise_mcp_tool_error("resources/read", exc))
        )
        raise ResourceError(err_str) from exc
    return md


def register_skill_mcp_resources(
    mcp: MCPServer,
    *,
    max_bytes: int,
) -> Any:
    """Register read-only `opendv://skills/{skill_name}` and `references/{ref_name}` templates."""

    @mcp.resource(
        "opendv://skills/{skill_name}",
        name="bundled_skill_template",
        description="Read bundled public skill SKILL.md markdown.",
        mime_type="text/markdown",
    )
    async def read_skill(skill_name: str) -> str:
        return await asyncio.to_thread(
            _read_bounded_skill_text,
            f"opendv://skills/{skill_name}",
            skill_name,
            ref_name=None,
            max_bytes=max_bytes,
        )

    @mcp.resource(
        "opendv://skills/{skill_name}/references/{ref_name}",
        name="bundled_skill_reference_template",
        description="Read a reference markdown file under a bundled skill.",
        mime_type="text/markdown",
    )
    async def read_skill_ref(skill_name: str, ref_name: str) -> str:
        return await asyncio.to_thread(
            _read_bounded_skill_text,
            f"opendv://skills/{skill_name}/references/{ref_name}",
            skill_name,
            ref_name=ref_name,
            max_bytes=max_bytes,
        )

    return read_skill, read_skill_ref


__all__ = [
    "build_skill_concrete_resources",
    "register_skill_mcp_resources",
]
