"""Visibility & Sample-Proof CLI subcommands (`ontology concepts *`, `vault *`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

import typer

from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import (
    ErrorCode,
    OntologyConceptDetailResp,
    OntologyConceptsPageResp,
    OpenDVError,
    SampleProofReq,
    SampleProofResp,
    VaultEntitiesPageResp,
    VaultEntityDetailResp,
    VaultLineageResp,
    VaultScorecardResp,
)
from opendv.models.ontology import ColumnExclusionSpec
from opendv.models.wire_dtos_visibility import ColumnAccountabilityEntry, ColumnAccountabilityResp

if TYPE_CHECKING:
    from opendv.cli._client import CliClient

_VALID_CONCEPT_LAYERS: tuple[Literal["committed", "staged", "all"], ...] = (
    "committed",
    "staged",
    "all",
)

ontology_concepts_app = typer.Typer(
    name="concepts",
    help="List or inspect Graph A committed concepts and Extracted Evidence.",
    no_args_is_help=True,
)
vault_entities_app = typer.Typer(
    name="entities",
    help="List or inspect Data Vault Z0-Z4 entities and scoped SQL.",
    no_args_is_help=True,
)


def _fmt_concepts_page(res: OntologyConceptsPageResp) -> str:
    lines = [
        f"Concepts ({res.page.total} total, wave={res.freshness.wave_id}, "
        f"stale={res.freshness.is_stale}):"
    ]
    for item in res.items:
        lines.append(
            f"  [{item.layer}] {item.concept_name} ({item.concept_uri}) "
            f"cluster={item.cluster} origin={item.source_origin} ground={item.grounding_source}"
        )
    return "\n".join(lines)


def _fmt_concept_detail(res: OntologyConceptDetailResp) -> str:
    s = res.summary
    return (
        f"{s.concept_name} ({s.concept_uri}) [{s.layer}]\n"
        f"Cluster: {s.cluster} | Origin: {s.source_origin} | Grounding: {s.grounding_source}\n"
        f"Attributes: {len(res.attributes)} | Relationships: {len(res.relationships)} | "
        f"Bindings: {len(res.table_bindings)} | Citations: {len(res.document_citations)}"
    )


def _fmt_entities_page(res: VaultEntitiesPageResp) -> str:
    lines = [
        f"Vault entities ({res.page.total} total, wave={res.freshness.wave_id}, "
        f"stale={res.freshness.is_stale}):"
    ]
    for item in res.items:
        lines.append(f"  [{item.zone}/{item.dv_role}] {item.entity_name} ({item.col_count} cols)")
    return "\n".join(lines)


def _fmt_entity_detail(res: VaultEntityDetailResp) -> str:
    s = res.summary
    return (
        f"{s.entity_name} [{s.zone}/{s.dv_role}] ({res.dialect})\n"
        f"{res.why_plain_english}\n\n{res.scoped_ddl}"
    )


def _fmt_lineage(res: VaultLineageResp) -> str:
    return (
        f"Lineage focus={res.focus_entity} | nodes={len(res.nodes)} | edges={len(res.edges)} | "
        f"unmapped={res.unmapped_count} | omitted={res.omitted_count}"
    )


def _fmt_scorecard(res: VaultScorecardResp) -> str:
    lines = [
        f"Scorecard ({res.page.total} rules, stale={res.freshness.is_stale}): {res.summary_counts}"
    ]
    for row in res.checks:
        lines.append(f"  [{row.gate}:{row.status}] {row.rule_id} - {row.plain_reason}")
    return "\n".join(lines)


def _fmt_sample_proof(res: SampleProofResp) -> str:
    return (
        f"Sample Proof [{res.cache_status}/{res.data_badge}] {res.badge_label} | "
        f"tables={len(res.included_tables)} | links={len(res.row_links)} ({res.elapsed_ms}ms)"
    )


def _fmt_accountability(res: ColumnAccountabilityResp) -> str:
    lines = [
        f"Column Accountability (commit_allowed={res.commit_allowed}, "
        f"total={res.total_columns}, mapped={res.mapped_count}, "
        f"confirmed_excluded={res.confirmed_exclusion_count}, "
        f"staged_unaccepted={res.staged_unaccepted_count}, "
        f"needs_confirmation={res.needs_confirmation_count}, "
        f"suggested_excluded={res.suggested_exclusion_count}, "
        f"unmapped={res.unmapped_count}, wave={res.freshness.wave_id}, "
        f"stale={res.freshness.is_stale}):"
    ]
    if not res.entries:
        lines.append("  (no profiled source columns)")
        return "\n".join(lines)
    lines.append("  STATE | SOURCE | TABLE | COLUMN | DETAILS")
    for entry in res.entries:
        if entry.state == "MAPPED":
            targets = [
                *entry.mapped_concept_uris,
                *entry.mapped_relationship_uris,
                *entry.mapped_enum_uris,
            ]
            detail = ", ".join(targets)
        elif entry.state == "CONFIRMED_EXCLUSION" and entry.exclusion is not None:
            detail = f"{entry.exclusion.category}: {entry.exclusion.rationale}"
        elif entry.state == "STAGED_UNACCEPTED":
            detail = f"staged: {', '.join(entry.staged_candidate_ids)}"
        elif entry.state == "NEEDS_CONFIRMATION":
            tm = entry.tentative_match
            detail = (
                f"confirm: {tm.suggested_label} ({tm.confidence_point:.0%})"
                if tm is not None
                else "needs confirmation"
            )
        elif entry.state == "SUGGESTED_EXCLUSION":
            detail = (
                f"{entry.suggested_category or 'suggested'}: "
                f"{entry.suggested_rationale or ''}"
            ).strip()
        else:
            detail = "unmapped"
        lines.append(
            f"  {entry.state} | {entry.source_id} | {entry.table_id} | "
            f"{entry.col_name} | {detail}"
        )
    return "\n".join(lines)


@ontology_concepts_app.command("list")
def ontology_concepts_list(
    ctx: typer.Context,
    project: ProjectOpt,
    layer: Annotated[
        str, typer.Option("--layer", help="committed, staged, or all.")
    ] = "committed",
    q: Annotated[str | None, typer.Option("--q", help="Search query.")] = None,
    cluster: Annotated[
        str | None, typer.Option("--cluster", help="Filter by domain cluster.")
    ] = None,
    source_origin: Annotated[
        str | None, typer.Option("--source-origin", help="structured, unstructured, or mixed.")
    ] = None,
    grounding: Annotated[
        str | None, typer.Option("--grounding", help="fibo, glossary, inferred, or mixed.")
    ] = None,
    tier: Annotated[str | None, typer.Option("--tier", help="Filter by confidence tier.")] = None,
    locked: Annotated[
        bool | None, typer.Option("--locked", help="Filter by evolution lock state.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
) -> None:
    """List paginated Graph A concepts or Extracted Evidence inbox."""

    def _run(client: CliClient) -> OntologyConceptsPageResp:
        if layer not in _VALID_CONCEPT_LAYERS:
            raise OpenDVError(
                f"Invalid --layer '{layer}'; expected one of {', '.join(_VALID_CONCEPT_LAYERS)}.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        filters: dict[str, object] = {
            "q": q,
            "cluster": cluster,
            "source_origin": source_origin,
            "grounding": grounding,
            "tier": tier,
            "locked": locked,
            "limit": limit,
            "offset": offset,
        }
        return client.list_ontology_concepts(project, layer=layer, **filters)

    run_cli_action(ctx, _run, plain_formatter=_fmt_concepts_page)


def ontology_accountability(
    ctx: typer.Context,
    project: ProjectOpt,
    wave: Annotated[str | None, typer.Option("--wave", help="Target wave identifier.")] = None,
    table_id: Annotated[
        str | None, typer.Option("--table-id", help="Filter by source table_id.")
    ] = None,
    status: Annotated[
        str | None, typer.Option("--status", help="Filter by accountability state.")
    ] = None,
    search: Annotated[
        str | None, typer.Option("--search", help="Search table, column, source, or state.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
    max_inline_bytes: Annotated[
        int, typer.Option("--max-inline-bytes", help="Max inline JSON payload bytes.")
    ] = 262_144,
) -> None:
    """Inspect Stage 2 source-column mapping and exclusion accountability."""
    run_cli_action(
        ctx,
        lambda c: c.get_ontology_accountability(
            project,
            wave_id=wave,
            table_id=table_id,
            status=status,
            search=search,
            limit=limit,
            offset=offset,
            max_inline_bytes=max_inline_bytes,
        ),
        plain_formatter=_fmt_accountability,
    )


def _parse_exclude_column_spec(raw_spec: str) -> tuple[str, str, str]:
    """Parse `<table_id>.<col_name>=<rationale>` with strict validation."""
    left, sep, right = raw_spec.partition("=")
    if not sep or not left.strip() or "." not in left:
        raise OpenDVError(
            f"Invalid --exclude-column '{raw_spec}'; expected <table_id>.<col_name>=<rationale>.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    raw_table_id, raw_col_name = left.rsplit(".", 1)
    table_id = raw_table_id.strip()
    col_name = raw_col_name.strip()
    rationale = right.strip()
    if not table_id or not col_name:
        raise OpenDVError(
            f"Invalid --exclude-column '{raw_spec}'; table_id and col_name must be non-empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if len(rationale) < 15:
        raise OpenDVError(
            f"Exclusion rationale for '{table_id}.{col_name}' must be at least 15 "
            "non-whitespace characters.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return table_id, col_name, rationale


def resolve_commit_exclusions(
    client: CliClient,
    project_id: str,
    *,
    wave_id: str | None,
    confirm_suggested_exclusions: bool,
    exclude_columns: list[str] | None,
) -> list[ColumnExclusionSpec]:
    """Build deduplicated `ColumnExclusionSpec` list for `opendv ontology commit`."""
    parsed_excludes = [_parse_exclude_column_spec(raw) for raw in (exclude_columns or ())]
    if not confirm_suggested_exclusions and not parsed_excludes:
        return []

    all_entries: list[ColumnAccountabilityEntry] = []
    offset = 0
    while True:
        page_resp = client.get_ontology_accountability(
            project_id,
            wave_id=wave_id,
            limit=200,
            offset=offset,
            max_inline_bytes=16_777_204,
        )
        all_entries.extend(page_resp.entries)
        if not page_resp.page.has_more or not page_resp.entries:
            break
        offset += len(page_resp.entries)
    by_key: dict[tuple[str, str], ColumnExclusionSpec] = {}
    entries_by_key = {(entry.table_id, entry.col_name): entry for entry in all_entries}

    if confirm_suggested_exclusions:
        for entry in all_entries:
            if entry.state != "SUGGESTED_EXCLUSION":
                continue
            category: Literal["technical_surrogate", "system_audit_metadata"] = (
                entry.suggested_category or "system_audit_metadata"
            )
            rationale = (entry.suggested_rationale or "").strip()
            if len(rationale) < 15:
                rationale = f"Confirmed suggested {category.replace('_', ' ')} exclusion."
            by_key[(entry.table_id, entry.col_name)] = ColumnExclusionSpec(
                source_id=entry.source_id,
                table_id=entry.table_id,
                col_name=entry.col_name,
                category=category,
                rationale=rationale,
                confirmed_by="human",
            )

    for table_id, col_name, rationale in parsed_excludes:
        matched = entries_by_key.get((table_id, col_name))
        if matched is not None:
            source_id = matched.source_id
        elif ":" in table_id and table_id.split(":", 1)[0].strip():
            source_id = table_id.split(":", 1)[0].strip()
        else:
            raise OpenDVError(
                f"Unable to resolve source_id for excluded column '{table_id}.{col_name}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        by_key[(table_id, col_name)] = ColumnExclusionSpec(
            source_id=source_id,
            table_id=table_id,
            col_name=col_name,
            category="user_excluded",
            rationale=rationale,
            confirmed_by="human",
        )

    return list(by_key.values())


@ontology_concepts_app.command("show")
def ontology_concepts_show(
    ctx: typer.Context,
    concept_uri: Annotated[str, typer.Argument(help="Target concept URI.")],
    project: ProjectOpt,
) -> None:
    """Inspect a single ontology concept detail, citations, bindings, and scoped YAML."""
    run_cli_action(
        ctx,
        lambda c: c.get_ontology_concept_detail(project, concept_uri),
        plain_formatter=_fmt_concept_detail,
    )


@vault_entities_app.command("list")
def vault_entities_list(
    ctx: typer.Context,
    project: ProjectOpt,
    zone: Annotated[str | None, typer.Option("--zone", help="Z0..Z4 filter.")] = None,
    role: Annotated[str | None, typer.Option("--role", help="DV entity role filter.")] = None,
    cluster: Annotated[str | None, typer.Option("--cluster", help="Cluster filter.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search query.")] = None,
    wave_only: Annotated[
        bool, typer.Option("--wave-only", help="Current wave changes only.")
    ] = False,
    lod_center: Annotated[
        str | None, typer.Option("--lod-center", help="Center entity for LOD neighborhood.")
    ] = None,
    lod_hops: Annotated[
        int, typer.Option("--lod-hops", help="LOD neighborhood hop radius (1..3).")
    ] = 1,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
) -> None:
    """List paginated Data Vault Z0-Z4 entities."""
    run_cli_action(
        ctx,
        lambda c: c.list_vault_entities(
            project,
            zone=zone, role=role, cluster=cluster, q=q,
            wave_only=wave_only, lod_center=lod_center, lod_hops=lod_hops,
            limit=limit, offset=offset,
        ),
        plain_formatter=_fmt_entities_page,
    )


@vault_entities_app.command("show")
def vault_entities_show(
    ctx: typer.Context,
    entity_name: Annotated[str, typer.Argument(help="Target Vault entity name.")],
    project: ProjectOpt,
    dialect: Annotated[str, typer.Option("--dialect", help="Target SQL dialect.")] = "duckdb",
) -> None:
    """Inspect one Data Vault entity with plain-English explainer and scoped DDL/DML."""
    run_cli_action(
        ctx,
        lambda c: c.get_vault_entity_detail(project, entity_name, dialect=dialect),
        plain_formatter=_fmt_entity_detail,
    )


def vault_lineage(
    ctx: typer.Context,
    project: ProjectOpt,
    focus_entity: Annotated[
        str | None, typer.Option("--focus-entity", help="Focus entity name.")
    ] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search query.")] = None,
    zone: Annotated[str | None, typer.Option("--zone", help="Zone Z0..Z4 filter.")] = None,
    cluster: Annotated[str | None, typer.Option("--cluster", help="Cluster filter.")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
) -> None:
    """Inspect bounded 3-hop Source -> Concept -> DV Entity lineage and triage gaps."""
    run_cli_action(
        ctx,
        lambda c: c.get_vault_lineage(
            project,
            focus_entity=focus_entity,
            q=q,
            zone=zone,
            cluster=cluster,
            limit=limit,
            offset=offset,
        ),
        plain_formatter=_fmt_lineage,
    )


def vault_scorecard(
    ctx: typer.Context,
    project: ProjectOpt,
    status: Annotated[str | None, typer.Option("--status", help="Rule status filter.")] = None,
    gate: Annotated[str | None, typer.Option("--gate", help="Gate V1..V6b filter.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search query.")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
) -> None:
    """Inspect live symbolic V1-V5/V6b + wave-matched V6 Rule Scorecard."""
    run_cli_action(
        ctx,
        lambda c: c.get_vault_scorecard(
            project, status=status, gate=gate, q=q, limit=limit, offset=offset
        ),
        plain_formatter=_fmt_scorecard,
    )


def vault_sample_proof(
    ctx: typer.Context,
    project: ProjectOpt,
    wave: Annotated[str | None, typer.Option("--wave", help="Target wave identifier.")] = None,
    scope_type: Annotated[str, typer.Option("--scope-type", help="entity or cluster.")] = "entity",
    focus_entity: Annotated[
        str | None, typer.Option("--focus-entity", help="Focus entity name.")
    ] = None,
    cluster: Annotated[
        str | None, typer.Option("--cluster", help="Cluster filter for cluster scope.")
    ] = None,
    max_rows: Annotated[int, typer.Option("--max-rows", help="Rows per table (1..15).")] = 15,
    max_tables: Annotated[int, typer.Option("--max-tables", help="Tables in slice (1..20).")] = 20,
    mode: Annotated[str, typer.Option("--mode", help="real_masked or synthetic.")] = "real_masked",
) -> None:
    """Execute bounded :memory: DuckDB Z0->Z4 Sample-Row Proof trace."""
    eff_scope: Literal["entity", "cluster"] = "cluster" if scope_type == "cluster" else "entity"
    eff_mode: Literal["synthetic", "real_masked"] = (
        "synthetic" if mode == "synthetic" else "real_masked"
    )
    run_cli_action(
        ctx,
        lambda c: c.run_sample_proof(
            project,
            SampleProofReq(
                wave_id=wave,
                scope_type=eff_scope,
                focus_entity=focus_entity,
                cluster=cluster,
                max_rows_per_table=max_rows,
                max_tables=max_tables,
                sample_data_mode=eff_mode,
            ),
        ),
        plain_formatter=_fmt_sample_proof,
    )


__all__ = [
    "ontology_accountability",
    "ontology_concepts_app",
    "resolve_commit_exclusions",
    "vault_entities_app",
    "vault_lineage",
    "vault_sample_proof",
    "vault_scorecard",
]
