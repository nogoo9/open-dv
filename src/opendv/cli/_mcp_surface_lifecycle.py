"""Layer-5 unified stdio MCP domain lifecycle tool surface (30 tools)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from opendv.cli._mcp_resources import (
    McpCapability,
    bound_json_payload,
    redact_source_summary,
    resolve_scoped_project_id,
)
from opendv.cli._mcp_surface_analysis import (
    MANAGED_AGENT_ANALYSIS_MCP_TOOL_NAMES,
    MANAGED_ANALYSIS_MCP_TOOL_NAMES,
    MANAGED_READ_ONLY_ANALYSIS_MCP_TOOL_NAMES,
)
from opendv.cli._mcp_surface_conformance import (
    CONFORMANCE_AGENT_MCP_TOOL_NAMES,
    CONFORMANCE_MCP_TOOL_NAMES,
    CONFORMANCE_READ_ONLY_MCP_TOOL_NAMES,
)
from opendv.models import (
    CegarPolicy,
    ConceptMemorySpec,
    ConceptMemoryUpdate,
    ConceptSummary,
    DbtSqlDialect,
    DiscoveryMode,
    ErrorCode,
    HoldAnswersReq,
    HorizonActionReq,
    MigrationApplyResp,
    OntologyCommitReq,
    OntologyConstructReq,
    OntologyRevisionResp,
    OntologyValidateReq,
    OntologyValidationResp,
    OpenDVError,
    ProjectState,
    RunControlReq,
    RunStateResp,
    SourceSummary,
    SqlQueryReq,
    SqlQueryResult,
    StorageCompileReq,
    StorageTargetReq,
    TableIndexEntry,
    TargetBundleResp,
    VaultBuildReq,
    VaultVerifyResp,
    WaiverSubmitReq,
)
from opendv.service import OpenDVService
from opendv.service._mcp_parse_tools import (
    raise_mcp_tool_error,
    run_mcp_async,
    run_mcp_sync,
)

_BASE_LIFECYCLE_TOOL_NAMES: tuple[str, ...] = (
    "project_get",
    "source_list",
    "evidence_tables_index",
    "concept_memory_update",
    "ontology_search",
    "ontology_construct",
    "ontology_status",
    "ontology_answer",
    "ontology_validate",
    "ontology_commit",
    "vault_build",
    "vault_status",
    "vault_verify",
    "vault_horizon",
    "storage_compile",
    "storage_migrate",
    "storage_query",
)

MCP_TOOL_NAMES: tuple[str, ...] = (
    *_BASE_LIFECYCLE_TOOL_NAMES,
    *MANAGED_ANALYSIS_MCP_TOOL_NAMES,
    *CONFORMANCE_MCP_TOOL_NAMES,
)

LIFECYCLE_READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "project_get",
        "source_list",
        "evidence_tables_index",
        "ontology_status",
        "ontology_validate",
        "ontology_search",
        "vault_status",
        "vault_verify",
        "storage_query",
        *MANAGED_READ_ONLY_ANALYSIS_MCP_TOOL_NAMES,
        *CONFORMANCE_READ_ONLY_MCP_TOOL_NAMES,
    }
)
LIFECYCLE_AGENT_STAGE_TOOLS: frozenset[str] = LIFECYCLE_READ_ONLY_TOOLS | frozenset(
    {
        "concept_memory_update",
        "ontology_construct",
        "vault_build",
        "storage_compile",
        *MANAGED_AGENT_ANALYSIS_MCP_TOOL_NAMES,
        *CONFORMANCE_AGENT_MCP_TOOL_NAMES,
    }
)
LIFECYCLE_STEWARD_TOOLS: frozenset[str] = frozenset(MCP_TOOL_NAMES)


def allowed_lifecycle_tools(capability: McpCapability) -> set[str]:
    """Return allowed lifecycle tool names for the requested capability tier."""
    if capability == "steward_full":
        return set(LIFECYCLE_STEWARD_TOOLS)
    if capability == "agent_stage":
        return set(LIFECYCLE_AGENT_STAGE_TOOLS)
    return set(LIFECYCLE_READ_ONLY_TOOLS)


def _slug_name(name: str) -> str:
    return "_".join(name.strip().lower().split())


def _search_concepts(svc: OpenDVService, project_id: str, query: str) -> list[ConceptSummary]:
    needle = query.strip().lower()
    bundle = svc.get_ontology_bundle(project_id)
    locked_names = (
        {_slug_name(k) for k in bundle.evolution_locks.locked_hub_bks}
        if bundle.evolution_locks is not None
        else set()
    )
    results: list[ConceptSummary] = []

    if bundle.ontology is not None:
        for concept in bundle.ontology.concepts:
            if (
                not needle
                or needle in concept.concept_name.lower()
                or any(needle in syn.lower() for syn in concept.synonyms)
            ):
                results.append(
                    ConceptSummary(
                        concept_uri=concept.concept_uri,
                        concept_name=concept.concept_name,
                        source_layer="committed_graph_a",
                        locked_in_vault=_slug_name(concept.concept_name) in locked_names,
                    )
                )

    for staged in bundle.staged_candidates:
        if not needle or needle in staged.concept_name.lower():
            results.append(
                ConceptSummary(
                    concept_uri=staged.concept_uri,
                    concept_name=staged.concept_name,
                    source_layer="in_run",
                    locked_in_vault=False,
                )
            )

    for seed in svc.list_workspace_seeds():
        seed_uri = f"seed:{seed.seed_id}"
        if (
            not needle
            or needle in seed.domain_namespace.lower()
            or needle in seed_uri.lower()
        ):
            results.append(
                ConceptSummary(
                    concept_uri=seed_uri,
                    concept_name=seed.domain_namespace,
                    source_layer="workspace_seed",
                    locked_in_vault=False,
                )
            )

    for mem in svc.get_concept_memory(project_id):
        if mem.concept_uri and (
            not needle or needle in mem.term.lower() or needle in mem.concept_uri.lower()
        ):
            results.append(
                ConceptSummary(
                    concept_uri=mem.concept_uri,
                    concept_name=mem.term,
                    source_layer="concept_memory",
                    locked_in_vault=False,
                )
            )

    deduped: list[ConceptSummary] = []
    seen: set[tuple[str, str, str]] = set()
    for hit in results:
        key = (hit.concept_uri, hit.concept_name, hit.source_layer)
        if key not in seen:
            seen.add(key)
            deduped.append(hit)
    return deduped


def register_shared_read_tools(
    mcp: MCPServer,
    *,
    svc: OpenDVService,
    pinned_project_id: str | None,
) -> None:
    """Register the 3 read tools shared between project and state profiles."""

    @mcp.tool(
        name="project_get",
        description="Get active project state and active ontology/vault revisions.",
    )
    async def project_get(project_id: str | None = None) -> ProjectState:
        def _call() -> ProjectState:
            pid = resolve_scoped_project_id(
                project_id, pinned_project_id, tool_name="project_get"
            )
            return svc.get_project(pid)

        return await asyncio.to_thread(run_mcp_sync, "project_get", _call)

    @mcp.tool(
        name="source_list",
        description="List data and document sources attached to project (secrets redacted).",
    )
    async def source_list(project_id: str | None = None) -> list[SourceSummary] | dict[str, Any]:
        def _call() -> list[SourceSummary] | dict[str, Any]:
            pid = resolve_scoped_project_id(
                project_id, pinned_project_id, tool_name="source_list"
            )
            sources = [redact_source_summary(src) for src in svc.list_sources(pid)]
            return bound_json_payload(  # type: ignore[no-any-return]
                sources,
                summary=f"Source list for '{pid}' ({len(sources)} sources) exceeds 64 KB.",
                hint="Read individual sources via opendv://projects/{project_id}/sources.",
            )

        return await asyncio.to_thread(run_mcp_sync, "source_list", _call)

    @mcp.tool(
        name="evidence_tables_index",
        description="List indexed source tables across project (optionally filtered by source_id).",
    )
    async def evidence_tables_index(
        project_id: str | None = None,
        source_id: str | None = None,
    ) -> list[TableIndexEntry] | dict[str, Any]:
        def _call() -> list[TableIndexEntry] | dict[str, Any]:
            pid = resolve_scoped_project_id(
                project_id, pinned_project_id, tool_name="evidence_tables_index"
            )
            rows = svc.list_tables_index(pid)
            filtered = [row for row in rows if source_id is None or row.source_id == source_id]
            return bound_json_payload(  # type: ignore[no-any-return]
                filtered,
                summary=f"Table index for '{pid}' ({len(filtered)} tables) exceeds 64 KB.",
                hint="Pass source_id to narrow the table index result.",
            )

        return await asyncio.to_thread(run_mcp_sync, "evidence_tables_index", _call)


def register_lifecycle_mcp_tools(
    mcp: MCPServer,
    *,
    svc: OpenDVService,
    project_id: str,
    capability: McpCapability,
) -> None:
    """Register capability-filtered Step 1-7 lifecycle MCP tools onto `mcp`."""
    allowed = allowed_lifecycle_tools(capability)
    register_shared_read_tools(mcp, svc=svc, pinned_project_id=project_id)

    if "concept_memory_update" in allowed:

        @mcp.tool(
            name="concept_memory_update",
            description="Pin, mute, or unset a term in concept memory.",
        )
        async def concept_memory_update(
            term: str,
            state: Literal["PINNED", "MUTED", "UNSET"],
            concept_uri: str | None = None,
        ) -> ConceptMemorySpec:
            return await asyncio.to_thread(
                run_mcp_sync,
                "concept_memory_update",
                lambda: svc.upsert_concept_memory(
                    project_id,
                    ConceptMemoryUpdate(term=term, state=state, concept_uri=concept_uri),
                ),
            )

    if "ontology_search" in allowed:

        @mcp.tool(
            name="ontology_search",
            description="Search committed Graph A, staged candidates, concept memory, and seeds.",
        )
        async def ontology_search(query: str) -> list[ConceptSummary] | dict[str, Any]:
            def _call() -> list[ConceptSummary] | dict[str, Any]:
                hits = _search_concepts(svc, project_id, query)
                return bound_json_payload(  # type: ignore[no-any-return]
                    hits,
                    summary=f"ontology_search matched {len(hits)} concepts (> 64 KB).",
                    hint="Provide a narrower query string.",
                )

            return await asyncio.to_thread(run_mcp_sync, "ontology_search", _call)

    if "ontology_construct" in allowed:

        @mcp.tool(name="ontology_construct", description="Run Step 4 ontology construction.")
        async def ontology_construct(
            discovery_mode: DiscoveryMode | None = None,
            hint: str | None = None,
            wave_id: str | None = None,
        ) -> RunStateResp:
            req = OntologyConstructReq(
                discovery_mode=discovery_mode, hint=hint, wave_id=wave_id
            )
            return await run_mcp_async(
                "ontology_construct",
                svc.start_ontology_construction(project_id, req),
            )

    if "ontology_status" in allowed:

        @mcp.tool(
            name="ontology_status",
            description="Fetch Step 4 discovery run status and hold prompts.",
        )
        async def ontology_status(run_id: str) -> RunStateResp:
            return await asyncio.to_thread(
                run_mcp_sync,
                "ontology_status",
                lambda: svc.get_ontology_run(project_id, run_id),
            )

    if "ontology_answer" in allowed:

        @mcp.tool(
            name="ontology_answer",
            description="Submit clarification answers to a paused Step 4 run.",
        )
        async def ontology_answer(run_id: str, answers: dict[str, str]) -> RunStateResp:
            req = HoldAnswersReq(answers=answers)
            return await run_mcp_async(
                "ontology_answer",
                svc.answer_ontology_hold(project_id, run_id, req),
            )

    if "ontology_validate" in allowed:

        @mcp.tool(
            name="ontology_validate",
            description="Dry-run validate Graph A YAML or delta ops.",
        )
        async def ontology_validate(
            yaml_text: str | None = None,
            base_revision_id: str | None = None,
            operations: list[dict[str, Any]] | None = None,
        ) -> OntologyValidationResp:
            def _call() -> OntologyValidationResp:
                req = OntologyValidateReq.model_validate(
                    {
                        "yaml_text": yaml_text,
                        "base_revision_id": base_revision_id,
                        "operations": operations,
                    }
                )
                return svc.validate_ontology(project_id, req)

            return await asyncio.to_thread(run_mcp_sync, "ontology_validate", _call)

    if "ontology_commit" in allowed:

        @mcp.tool(
            name="ontology_commit", description="Commit validated Graph A YAML or delta ops."
        )
        async def ontology_commit(
            base_revision_id: str,
            rationale: str,
            yaml_text: str | None = None,
            waive_quarantine: bool = False,
            operations: list[dict[str, Any]] | None = None,
            wave_id: str | None = None,
        ) -> OntologyRevisionResp:
            def _call() -> OntologyRevisionResp:
                req = OntologyCommitReq.model_validate(
                    {
                        "base_revision_id": base_revision_id,
                        "rationale": rationale,
                        "yaml_text": yaml_text,
                        "waive_quarantine": waive_quarantine,
                        "operations": operations,
                        "wave_id": wave_id,
                    }
                )
                return svc.commit_ontology(project_id, req)

            return await asyncio.to_thread(run_mcp_sync, "ontology_commit", _call)

    if "vault_build" in allowed:

        @mcp.tool(name="vault_build", description="Run Step 6 CEGAR Data Vault 2.0 synthesis.")
        async def vault_build(
            policy: CegarPolicy | None = None,
            wave_id: str | None = None,
            seal: bool = False,
            full_rebuild: bool = False,
        ) -> RunStateResp:
            if seal and capability != "steward_full":
                raise raise_mcp_tool_error(
                    "vault_build",
                    OpenDVError(
                        "vault_build(seal=True) requires --capability steward_full.",
                        error_code=ErrorCode.CAPABILITY_DENIED,
                        context={"capability": capability, "tool": "vault_build"},
                    ),
                )
            req = VaultBuildReq(
                policy=policy, wave_id=wave_id, seal=seal, full_rebuild=full_rebuild
            )
            return await run_mcp_async(
                "vault_build",
                svc.build_vault(project_id, req, wave_id=wave_id, seal=seal),
            )

    if "vault_status" in allowed:

        @mcp.tool(name="vault_status", description="Fetch Step 6 vault build run status.")
        async def vault_status(run_id: str) -> RunStateResp:
            return await asyncio.to_thread(
                run_mcp_sync,
                "vault_status",
                lambda: svc.get_vault_run(project_id, run_id),
            )

    if "vault_verify" in allowed:

        @mcp.tool(
            name="vault_verify", description="Verify Draft/Certified Vault IR deterministically."
        )
        async def vault_verify(wave_id: str | None = None) -> VaultVerifyResp:
            return await asyncio.to_thread(
                run_mcp_sync,
                "vault_verify",
                lambda: svc.verify_vault(project_id, wave_id=wave_id),
            )

    if "vault_horizon" in allowed:

        @mcp.tool(
            name="vault_horizon",
            description=(
                "Accept/steer horizon, answer holds, submit waivers, or control Step 6 runs."
            ),
        )
        async def vault_horizon(
            run_id: str,
            action: Literal["accept", "steer", "answer_hold", "submit_waiver", "control"],
            answers: dict[str, str] | None = None,
            notes: str = "",
            added_fields: list[str] | None = None,
            waiver: dict[str, Any] | None = None,
            control: dict[str, Any] | None = None,
            wave_id: str | None = None,
        ) -> RunStateResp:
            async def _dispatch() -> RunStateResp:
                if action in ("accept", "steer"):
                    req = HorizonActionReq(
                        action=action,
                        answers=answers or {},
                        notes=notes,
                        added_fields=added_fields or [],
                        wave_id=wave_id,
                    )
                    return await svc.submit_horizon_steering(
                        project_id, run_id, req, wave_id=wave_id
                    )
                if action == "answer_hold":
                    return await svc.submit_vault_decisions(
                        project_id,
                        run_id,
                        HoldAnswersReq(answers=answers or {}),
                        wave_id=wave_id,
                    )
                if action == "submit_waiver":

                    def _waiver_sync() -> RunStateResp:
                        raw_w = dict(waiver or {})
                        if wave_id is not None and "wave_id" not in raw_w:
                            raw_w["wave_id"] = wave_id
                        waiver_req = WaiverSubmitReq.model_validate(raw_w)
                        svc.submit_vault_waiver(project_id, waiver_req, wave_id=wave_id)
                        return svc.get_vault_run(project_id, run_id)

                    return await asyncio.to_thread(_waiver_sync)
                control_req = RunControlReq.model_validate(control or {})
                return await svc.send_vault_control(
                    project_id, run_id, control_req, wave_id=wave_id
                )

            return await run_mcp_async("vault_horizon", _dispatch())

    if "storage_compile" in allowed:

        @mcp.tool(
            name="storage_compile",
            description="Compile Step 7 target DDL/DML/dbt/Iceberg artifacts.",
        )
        async def storage_compile(
            target_id: str,
            dbt_sql_dialect: DbtSqlDialect = "duckdb",
            wave_id: str | None = None,
            full_rebuild: bool = False,
            include_estate_tests: bool = False,
            execute_estate_tests: bool = False,
            core_schema_override: str | None = None,
            high_water_mark: str = "1970-01-01T00:00:00Z",
            prefix_len: int = 8,
            crosswalk_contracts: list[dict[str, Any]] | None = None,
        ) -> TargetBundleResp | list[TargetBundleResp] | dict[str, Any]:
            def _call() -> TargetBundleResp | list[TargetBundleResp] | dict[str, Any]:
                req = StorageCompileReq.model_validate(
                    {
                        "target_id": target_id,
                        "dbt_sql_dialect": dbt_sql_dialect,
                        "wave_id": wave_id,
                        "full_rebuild": full_rebuild,
                        "include_estate_tests": include_estate_tests,
                        "execute_estate_tests": execute_estate_tests,
                        "core_schema_override": core_schema_override,
                        "high_water_mark": high_water_mark,
                        "prefix_len": prefix_len,
                        "crosswalk_contracts": crosswalk_contracts or [],
                    }
                )
                res = svc.compile_target(project_id, req, wave_id=wave_id)
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"storage_compile output for '{target_id}' exceeds 64 KB.",
                    hint="Inspect individual target artifacts or use storage_migrate/query.",
                )

            return await asyncio.to_thread(run_mcp_sync, "storage_compile", _call)

    if "storage_migrate" in allowed:

        @mcp.tool(
            name="storage_migrate",
            description="Apply target storage materialization or dbt/warehouse migration.",
        )
        async def storage_migrate(
            target_id: str,
            wave_id: str | None = None,
            seal: bool = False,
            full_rebuild: bool = False,
            include_estate_tests: bool = False,
            execute_estate_tests: bool = False,
            core_schema_override: str | None = None,
            high_water_mark: str = "1970-01-01T00:00:00Z",
            prefix_len: int = 8,
            crosswalk_contracts: list[dict[str, Any]] | None = None,
        ) -> MigrationApplyResp:
            def _call() -> MigrationApplyResp:
                req = StorageTargetReq.model_validate(
                    {
                        "target_id": target_id,
                        "wave_id": wave_id,
                        "seal": seal,
                        "full_rebuild": full_rebuild,
                        "include_estate_tests": include_estate_tests,
                        "execute_estate_tests": execute_estate_tests,
                        "core_schema_override": core_schema_override,
                        "high_water_mark": high_water_mark,
                        "prefix_len": prefix_len,
                        "crosswalk_contracts": crosswalk_contracts or [],
                    }
                )
                return svc.migrate_target(project_id, req, wave_id=wave_id, seal=seal)

            return await asyncio.to_thread(run_mcp_sync, "storage_migrate", _call)

    if "storage_query" in allowed:

        @mcp.tool(
            name="storage_query",
            description="Execute bounded read-only SQL query against local storage.",
        )
        async def storage_query(sql: str, limit: int = 1000) -> SqlQueryResult | dict[str, Any]:
            def _call() -> SqlQueryResult | dict[str, Any]:
                res = svc.query_target(project_id, SqlQueryReq(sql=sql, limit=limit))
                return bound_json_payload(  # type: ignore[no-any-return]
                    res,
                    summary=f"storage_query result ({res.row_count} rows) exceeds 64 KB.",
                    hint="Pass a smaller LIMIT or project fewer columns.",
                )

            return await asyncio.to_thread(run_mcp_sync, "storage_query", _call)


__all__ = [
    "LIFECYCLE_AGENT_STAGE_TOOLS",
    "LIFECYCLE_READ_ONLY_TOOLS",
    "LIFECYCLE_STEWARD_TOOLS",
    "MCP_TOOL_NAMES",
    "allowed_lifecycle_tools",
    "register_lifecycle_mcp_tools",
    "register_shared_read_tools",
]
