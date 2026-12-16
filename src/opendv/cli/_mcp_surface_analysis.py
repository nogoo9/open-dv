"""Layer-5 unified stdio MCP analysis tool surface (stateless `--profile analysis` & managed)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from opendv.cli._mcp_resources import McpCapability, bound_json_payload
from opendv.models.constraints import (
    ConstraintDomain,
    ConstraintKind,
    VaultConstraintsResp,
)
from opendv.models.diagnostics import ConstraintSeverity
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.scoring import (
    PatchCandidateInput,
    PatchSimulationReport,
    PillarId,
    PreSealBriefReq,
    PreSealBriefResp,
    VaultScoreResp,
)
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import run_mcp_async, run_mcp_sync
from opendv.service.vault_analysis_svc import VaultAnalysisService

STATELESS_ANALYSIS_MCP_TOOL_NAMES: tuple[str, ...] = (
    "constraints_analyze",
    "score_evaluate",
    "simulate_patch_plan",
)
MANAGED_READ_ONLY_ANALYSIS_MCP_TOOL_NAMES: tuple[str, ...] = (
    "vault_constraints",
    "vault_score",
    "vault_simulate",
)
MANAGED_AGENT_ANALYSIS_MCP_TOOL_NAMES: tuple[str, ...] = ("vault_brief",)
MANAGED_ANALYSIS_MCP_TOOL_NAMES: tuple[str, ...] = (
    *MANAGED_READ_ONLY_ANALYSIS_MCP_TOOL_NAMES,
    *MANAGED_AGENT_ANALYSIS_MCP_TOOL_NAMES,
)
ANALYSIS_MCP_TOOL_NAMES: tuple[str, ...] = (
    *STATELESS_ANALYSIS_MCP_TOOL_NAMES,
    *MANAGED_ANALYSIS_MCP_TOOL_NAMES,
)

MCP_ANALYSIS_DEFAULT_LIMIT = 25
MCP_ANALYSIS_MAX_LIMIT = 100


def allowed_stateless_analysis_tools(capability: McpCapability) -> set[str]:
    """Return allowed stateless analysis tools (all 3 are read_only)."""
    _ = capability
    return set(STATELESS_ANALYSIS_MCP_TOOL_NAMES)


def allowed_managed_analysis_tools(capability: McpCapability) -> set[str]:
    """Return allowed managed analysis tools for the requested capability tier."""
    if capability == "read_only":
        return set(MANAGED_READ_ONLY_ANALYSIS_MCP_TOOL_NAMES)
    return set(MANAGED_ANALYSIS_MCP_TOOL_NAMES)


def _validate_mcp_analysis_bounds(limit: int, offset: int) -> None:
    if limit < 1 or limit > MCP_ANALYSIS_MAX_LIMIT:
        raise OpenDVError(
            f"MCP analysis limit must be between 1 and {MCP_ANALYSIS_MAX_LIMIT}, got {limit}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if offset < 0:
        raise OpenDVError(
            f"MCP analysis offset must be >= 0, got {offset}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )


def _parse_patch_inputs(patches: Sequence[dict[str, Any]]) -> list[PatchCandidateInput]:
    try:
        return [PatchCandidateInput.model_validate(item) for item in patches]
    except ValidationError as exc:
        raise OpenDVError(
            f"Invalid PatchCandidateInput payload: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc


def register_stateless_analysis_mcp_tools(
    mcp: MCPServer,
    *,
    analysis_service: VaultAnalysisService,
    allow_roots: Sequence[Path],
    capability: McpCapability = "read_only",
) -> None:
    """Register the 3 stateless file-based analysis MCP tools bounded to `allow_roots`."""
    _ = capability
    roots_tuple = tuple(allow_roots)

    @mcp.tool(
        name="constraints_analyze",
        description="Analyze standalone CertifiedVaultIR JSON for pre-seal lock-in constraints.",
    )
    async def constraints_analyze(
        ir_path: str,
        profile_path: str | None = None,
        ontology_path: str | None = None,
        locks_path: str | None = None,
        kind: ConstraintKind | None = None,
        domain: ConstraintDomain | None = None,
        severity: ConstraintSeverity | None = None,
        entity: str | None = None,
        include_commitments: bool = False,
        limit: int = MCP_ANALYSIS_DEFAULT_LIMIT,
        offset: int = 0,
    ) -> VaultConstraintsResp | dict[str, Any]:
        def _call() -> VaultConstraintsResp | dict[str, Any]:
            _validate_mcp_analysis_bounds(limit, offset)
            res = analysis_service.analyze_stateless(
                ir_path,
                profile_path=profile_path,
                ontology_path=ontology_path,
                locks_path=locks_path,
                kind=kind,
                domain=domain,
                severity=severity,
                entity=entity,
                include_commitments=include_commitments,
                limit=limit,
                offset=offset,
                allowed_roots=roots_tuple,
            )
            return bound_json_payload(  # type: ignore[no-any-return]
                res,
                summary=f"constraints_analyze returned {len(res.items)} items (> 64 KiB).",
                hint="Reduce limit or narrow filters (kind, domain, severity, entity).",
            )

        return await asyncio.to_thread(run_mcp_sync, "constraints_analyze", _call)

    @mcp.tool(
        name="score_evaluate",
        description="Evaluate 6-pillar DV 2.0 quality score on standalone CertifiedVaultIR.",
    )
    async def score_evaluate(
        ir_path: str,
        profile_path: str | None = None,
        ontology_path: str | None = None,
        locks_path: str | None = None,
        pillar: PillarId | None = None,
        entity: str | None = None,
        ignore_waivers: bool = False,
        limit: int = MCP_ANALYSIS_DEFAULT_LIMIT,
        offset: int = 0,
    ) -> VaultScoreResp | dict[str, Any]:
        def _call() -> VaultScoreResp | dict[str, Any]:
            _validate_mcp_analysis_bounds(limit, offset)
            res = analysis_service.evaluate_stateless(
                ir_path,
                profile_path=profile_path,
                ontology_path=ontology_path,
                locks_path=locks_path,
                pillar=pillar,
                entity=entity,
                ignore_waivers=ignore_waivers,
                limit=limit,
                offset=offset,
                allowed_roots=roots_tuple,
            )
            return bound_json_payload(  # type: ignore[no-any-return]
                res,
                summary=f"score_evaluate returned {len(res.entity_items)} entities (> 64 KiB).",
                hint="Reduce limit or filter by pillar or entity.",
            )

        return await asyncio.to_thread(run_mcp_sync, "score_evaluate", _call)

    @mcp.tool(
        name="simulate_patch_plan",
        description="Simulate candidate Bucket-A patch plans on standalone DraftVaultIR JSON.",
    )
    async def simulate_patch_plan(
        draft_ir_path: str | None,
        patches: list[dict[str, Any]],
        ir_path: str | None = None,
        profile_path: str | None = None,
        ontology_path: str | None = None,
        locks_path: str | None = None,
    ) -> PatchSimulationReport | dict[str, Any]:
        def _call() -> PatchSimulationReport | dict[str, Any]:
            parsed_patches = _parse_patch_inputs(patches)
            res = analysis_service.simulate_stateless(
                draft_ir_path,
                parsed_patches,
                ir_path=ir_path,
                profile_path=profile_path,
                ontology_path=ontology_path,
                locks_path=locks_path,
                allowed_roots=roots_tuple,
            )
            return bound_json_payload(  # type: ignore[no-any-return]
                res,
                summary=f"simulate_patch_plan evaluated {len(res.results)} patches (> 64 KiB).",
                hint="Reduce patch batch size.",
            )

        return await asyncio.to_thread(run_mcp_sync, "simulate_patch_plan", _call)


def register_managed_analysis_mcp_tools(
    mcp: MCPServer,
    *,
    svc: OpenDVService,
    project_id: str,
    capability: McpCapability = "read_only",
) -> None:
    """Register managed project constraints, scoring, and patch simulation MCP tools."""
    allowed = allowed_managed_analysis_tools(capability)

    if "vault_constraints" in allowed:

        @mcp.tool(
            name="vault_constraints",
            description="Inspect managed project pre-seal lock-in constraints and EVO-01..08.",
        )
        async def vault_constraints(
            wave_id: str | None = None,
            kind: ConstraintKind | None = None,
            domain: ConstraintDomain | None = None,
            severity: ConstraintSeverity | None = None,
            entity: str | None = None,
            include_commitments: bool = False,
            limit: int = MCP_ANALYSIS_DEFAULT_LIMIT,
            offset: int = 0,
        ) -> VaultConstraintsResp | dict[str, Any]:
            def _call() -> VaultConstraintsResp | dict[str, Any]:
                _validate_mcp_analysis_bounds(limit, offset)
                res = svc.get_vault_constraints(
                    project_id,
                    wave_id=wave_id,
                    kind=kind,
                    domain=domain,
                    severity=severity,
                    entity=entity,
                    include_commitments=include_commitments,
                    limit=limit,
                    offset=offset,
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"vault_constraints for '{project_id}' (> 64 KiB).",
                    hint="Reduce limit or narrow filters (kind, domain, severity, entity).",
                )

            return await asyncio.to_thread(run_mcp_sync, "vault_constraints", _call)

    if "vault_score" in allowed:

        @mcp.tool(
            name="vault_score",
            description="Evaluate 6-pillar Data Vault 2.0 quality score for a managed project.",
        )
        async def vault_score(
            wave_id: str | None = None,
            pillar: PillarId | None = None,
            entity: str | None = None,
            ignore_waivers: bool = False,
            limit: int = MCP_ANALYSIS_DEFAULT_LIMIT,
            offset: int = 0,
        ) -> VaultScoreResp | dict[str, Any]:
            def _call() -> VaultScoreResp | dict[str, Any]:
                _validate_mcp_analysis_bounds(limit, offset)
                res = svc.get_vault_score(
                    project_id,
                    wave_id=wave_id,
                    pillar=pillar,
                    entity=entity,
                    ignore_waivers=ignore_waivers,
                    limit=limit,
                    offset=offset,
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"vault_score for '{project_id}' (> 64 KiB).",
                    hint="Reduce limit or filter by pillar or entity.",
                )

            return await asyncio.to_thread(run_mcp_sync, "vault_score", _call)

    if "vault_simulate" in allowed:

        @mcp.tool(
            name="vault_simulate",
            description="Simulate Bucket-A patch plans against active project DraftVaultIR.",
        )
        async def vault_simulate(
            patches: list[dict[str, Any]],
            wave_id: str | None = None,
        ) -> PatchSimulationReport | dict[str, Any]:
            async def _dispatch() -> PatchSimulationReport | dict[str, Any]:
                parsed_patches = _parse_patch_inputs(patches)
                res = await svc.simulate_vault_patches_async(
                    project_id, parsed_patches, wave_id=wave_id
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"vault_simulate evaluated {len(res.results)} patches (> 64 KiB).",
                    hint="Reduce patch batch size.",
                )

            return await run_mcp_async("vault_simulate", _dispatch())

    if "vault_brief" in allowed:

        @mcp.tool(
            name="vault_brief",
            description="Generate or fetch cached opt-in Pre-Seal Executive Brief.",
        )
        async def vault_brief(
            wave_id: str | None = None,
            force_refresh: bool = False,
        ) -> PreSealBriefResp | dict[str, Any]:
            async def _dispatch() -> PreSealBriefResp | dict[str, Any]:
                res = await svc.generate_pre_seal_brief(
                    project_id,
                    PreSealBriefReq(wave_id=wave_id, force_refresh=force_refresh),
                )
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"vault_brief for '{project_id}' (> 64 KiB).",
                    hint="Inspect brief fields via REST or CLI.",
                )

            return await run_mcp_async("vault_brief", _dispatch())


__all__ = [
    "ANALYSIS_MCP_TOOL_NAMES",
    "MANAGED_AGENT_ANALYSIS_MCP_TOOL_NAMES",
    "MANAGED_ANALYSIS_MCP_TOOL_NAMES",
    "MANAGED_READ_ONLY_ANALYSIS_MCP_TOOL_NAMES",
    "STATELESS_ANALYSIS_MCP_TOOL_NAMES",
    "allowed_managed_analysis_tools",
    "allowed_stateless_analysis_tools",
    "register_managed_analysis_mcp_tools",
    "register_stateless_analysis_mcp_tools",
]
