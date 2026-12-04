"""Visibility & Sample-Proof CLI subcommands (`ontology concepts *`, `vault *`)."""

from __future__ import annotations

from typing import Annotated, Literal

import typer

from opendv.cli.commands_core import ProjectOpt, run_cli_action
from opendv.models import (
    OntologyConceptDetailResp,
    OntologyConceptsPageResp,
    SampleProofReq,
    SampleProofResp,
    VaultEntitiesPageResp,
    VaultEntityDetailResp,
    VaultFragilityResp,
    VaultLineageResp,
    VaultScorecardResp,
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


def _fmt_fragility(res: VaultFragilityResp) -> str:
    return (
        f"Fragility ({res.page.total} items, V8={res.tier_b_v8_status}, "
        f"EVO={len(res.safe_absorptions)})"
    )


def _fmt_sample_proof(res: SampleProofResp) -> str:
    return (
        f"Sample Proof [{res.cache_status}/{res.data_badge}] {res.badge_label} | "
        f"tables={len(res.included_tables)} | links={len(res.row_links)} ({res.elapsed_ms}ms)"
    )


@ontology_concepts_app.command("list")
def ontology_concepts_list(
    ctx: typer.Context,
    project: ProjectOpt,
    layer: Annotated[str, typer.Option("--layer", help="committed or staged.")] = "committed",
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
    eff_layer: Literal["committed", "staged"] = "staged" if layer == "staged" else "committed"
    run_cli_action(
        ctx,
        lambda c: c.list_ontology_concepts(
            project,
            layer=eff_layer,
            q=q,
            cluster=cluster,
            source_origin=source_origin,
            grounding=grounding,
            tier=tier,
            locked=locked,
            limit=limit,
            offset=offset,
        ),
        plain_formatter=_fmt_concepts_page,
    )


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
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
) -> None:
    """List paginated Data Vault Z0-Z4 entities."""
    run_cli_action(
        ctx,
        lambda c: c.list_vault_entities(
            project,
            zone=zone,
            role=role,
            cluster=cluster,
            q=q,
            wave_only=wave_only,
            limit=limit,
            offset=offset,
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


def vault_fragility(
    ctx: typer.Context,
    project: ProjectOpt,
    category: Annotated[
        str | None, typer.Option("--category", help="Fragility category filter.")
    ] = None,
    entity: Annotated[str | None, typer.Option("--entity", help="Entity name filter.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search query.")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Page size (1..200).")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
) -> None:
    """Inspect deterministic Tier-A constraint fragility and EVO-01..08 guarantees."""
    run_cli_action(
        ctx,
        lambda c: c.get_vault_fragility(
            project, category=category, entity=entity, q=q, limit=limit, offset=offset
        ),
        plain_formatter=_fmt_fragility,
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
    "ontology_concepts_app",
    "vault_entities_app",
    "vault_fragility",
    "vault_lineage",
    "vault_sample_proof",
    "vault_scorecard",
]
