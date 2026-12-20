"""Scoped ProjectModelingDecision ranking, token budgeting, and dropped-ID tracking."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from opendv.modeling.token_utils import count_tokens
from opendv.models.modeling_decisions import (
    MAX_PROJECT_DECISIONS_TOKENS,
    ProjectModelingDecision,
)
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def format_decision_for_prompt(decision: ProjectModelingDecision) -> str:
    """Format a durable ProjectModelingDecision into a compact prompt line."""
    choice = (
        decision.custom_direction
        or decision.selected_option_label
        or decision.selected_option_id
        or ""
    ).strip()
    scope_parts = [*decision.scope_entities, *decision.scope_tables, *decision.scope_concepts]
    scope = f" [scope: {', '.join(scope_parts)}]" if scope_parts else " [scope: global]"
    cat = (decision.risk_category or "general").strip() or "general"
    rat = (
        f" Rationale: {decision.rationale.strip()}"
        if decision.rationale and decision.rationale.strip()
        else ""
    )
    return (
        f"- [{decision.decision_id}] ({cat}, {decision.origin}){scope} "
        f"{decision.title}: {choice}{rat}"
    )


def _matches_scope(
    d: ProjectModelingDecision, t_set: set[str], e_set: set[str], c_set: set[str]
) -> bool:
    if not (d.scope_entities or d.scope_tables or d.scope_concepts):
        return True
    return bool(
        ({x.strip().casefold() for x in d.scope_tables if x.strip()} & t_set)
        or ({x.strip().casefold() for x in d.scope_entities if x.strip()} & (e_set | c_set))
        or ({x.strip().casefold() for x in d.scope_concepts if x.strip()} & c_set)
    )


def _decision_scope_tier(d: ProjectModelingDecision) -> int:
    """Return max specificity tier: entity=3 > table=2 > concept=1 > global=0."""
    if any(x.strip() for x in d.scope_entities):
        return 3
    if any(x.strip() for x in d.scope_tables):
        return 2
    if any(x.strip() for x in d.scope_concepts):
        return 1
    return 0


def _iso_ts_epoch(raw: str) -> float:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return 0.0


def select_decisions_for_prompt_with_dropped(
    decisions: Sequence[ProjectModelingDecision],
    *,
    token_cap: int = MAX_PROJECT_DECISIONS_TOKENS,
    tables: Sequence[str] = (),
    entities: Sequence[str] = (),
    concepts: Sequence[str] = (),
) -> tuple[list[ProjectModelingDecision], int, int, list[str]]:
    """Filter ACTIVE decisions by scope, rank, enforce cap, and return dropped IDs."""
    active = [d for d in decisions if d.status == "ACTIVE"]
    if tables or entities or concepts:
        t_set = {x.strip().casefold() for x in tables if x.strip()}
        e_set = {x.strip().casefold() for x in entities if x.strip()}
        c_set = {x.strip().casefold() for x in concepts if x.strip()}
        matching = [d for d in active if _matches_scope(d, t_set, e_set, c_set)]
    else:
        matching = active

    ordered = sorted(
        matching,
        key=lambda d: (
            -_decision_scope_tier(d),
            -_iso_ts_epoch(d.updated_at),
            -_iso_ts_epoch(d.created_at),
            d.decision_id,
        ),
    )
    selected: list[ProjectModelingDecision] = []
    lines: list[str] = []
    used = 0
    for idx, dec in enumerate(ordered):
        cand = count_tokens("\n".join([*lines, line := format_decision_for_prompt(dec)]))
        if cand <= token_cap:
            selected.append(dec)
            lines.append(line)
            used = cand
        else:
            dropped = ordered[idx:]
            return selected, used, len(dropped), [d.decision_id for d in dropped]
    return selected, used, 0, []


def select_decisions_for_prompt(
    decisions: Sequence[ProjectModelingDecision],
    *,
    token_cap: int = MAX_PROJECT_DECISIONS_TOKENS,
    tables: Sequence[str] = (),
    entities: Sequence[str] = (),
    concepts: Sequence[str] = (),
) -> tuple[list[ProjectModelingDecision], int, int]:
    """Filter ACTIVE decisions by scope, rank by specificity/recency, and enforce token ceiling."""
    selected, used, dropped_cnt, _ = select_decisions_for_prompt_with_dropped(
        decisions, token_cap=token_cap, tables=tables, entities=entities, concepts=concepts
    )
    return selected, used, dropped_cnt


def select_decisions_for_shard_with_dropped(
    decisions: Sequence[ProjectModelingDecision],
    *,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    preallocated_hubs: Sequence[str] = (),
    cluster_tables: Sequence[Any] = (),
    prior_draft_ir: DraftVaultIR | None = None,
) -> tuple[list[ProjectModelingDecision], int, int, list[str]]:
    """Select scoped ACTIVE decisions for a synthesis shard and return dropped IDs."""
    if not decisions:
        return [], 0, 0, []
    act_tbls = list(cluster_tables) if cluster_tables else [t for p in profiles for t in p.tables]
    t_ids = [t.table_id for t in act_tbls]
    t_set = set(t_ids)
    sharded = bool(cluster_tables)
    concepts = [
        c.concept_name
        for c in (ontology.concepts if ontology is not None else ())
        if not sharded or any(tb.table_id in t_set for tb in c.table_bindings)
    ]
    c_hubs = {f"hub_{_SLUG_RE.sub('_', cn.strip().lower()).strip('_')}" for cn in concepts}
    entities = [h for h in preallocated_hubs if not sharded or h in c_hubs]
    if prior_draft_ir is not None:
        in_shard: set[str] = set()
        for hub in prior_draft_ir.hubs:
            if not sharded or any(sb.table_id in t_set for sb in hub.source_bindings):
                entities.append(hub.hub_name)
                in_shard.add(hub.hub_name)
        for lnk in prior_draft_ir.links:
            if not sharded or any(sb.table_id in t_set for sb in lnk.source_bindings):
                entities.append(lnk.link_name)
                in_shard.add(lnk.link_name)
        for sat in prior_draft_ir.satellites:
            if not sharded or any(sb.table_id in t_set for sb in sat.source_bindings):
                entities.append(sat.sat_name)
                in_shard.add(sat.sat_name)
        for bv in prior_draft_ir.business_rule_sats:
            if not sharded or bv.parent_name in in_shard or any(
                inp.entity_name in in_shard for inp in bv.inputs
            ):
                entities.append(bv.sat_name)
                in_shard.add(bv.sat_name)
        for mc in prior_draft_ir.mounted_contracts:
            entities.append(mc.entity_name)
            entities.extend(lp.port_view_name for lp in mc.logical_ports)
            if mc.hub_contract is not None:
                entities.extend(lp.port_view_name for lp in mc.hub_contract.exported_ports)
    return select_decisions_for_prompt_with_dropped(
        decisions, tables=t_ids, entities=entities, concepts=concepts
    )


def select_decisions_for_shard(
    decisions: Sequence[ProjectModelingDecision],
    *,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    preallocated_hubs: Sequence[str] = (),
    cluster_tables: Sequence[Any] = (),
    prior_draft_ir: DraftVaultIR | None = None,
) -> tuple[list[ProjectModelingDecision], int, int]:
    """Select scoped ACTIVE decisions for a synthesis shard or whole catalog."""
    selected, used, dropped_cnt, _ = select_decisions_for_shard_with_dropped(
        decisions,
        profiles=profiles,
        ontology=ontology,
        preallocated_hubs=preallocated_hubs,
        cluster_tables=cluster_tables,
        prior_draft_ir=prior_draft_ir,
    )
    return selected, used, dropped_cnt


def select_decisions_for_synthesis_with_dropped(
    decisions: Sequence[ProjectModelingDecision],
    *,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    preallocated_hubs: Sequence[str] = (),
    cluster_tables: Sequence[Any] = (),
    prior_draft_ir: DraftVaultIR | None = None,
) -> tuple[list[ProjectModelingDecision], int, int, list[str]]:
    """Select scoped ACTIVE decisions for synthesis and return dropped IDs."""
    return select_decisions_for_shard_with_dropped(
        decisions,
        profiles=profiles,
        ontology=ontology,
        preallocated_hubs=preallocated_hubs,
        cluster_tables=cluster_tables,
        prior_draft_ir=prior_draft_ir,
    )


def select_decisions_for_synthesis(
    decisions: Sequence[ProjectModelingDecision],
    *,
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None,
    preallocated_hubs: Sequence[str] = (),
    cluster_tables: Sequence[Any] = (),
    prior_draft_ir: DraftVaultIR | None = None,
) -> tuple[list[ProjectModelingDecision], int, int]:
    """Select scoped ACTIVE decisions for synthesis."""
    return select_decisions_for_shard(
        decisions,
        profiles=profiles,
        ontology=ontology,
        preallocated_hubs=preallocated_hubs,
        cluster_tables=cluster_tables,
        prior_draft_ir=prior_draft_ir,
    )


def select_decisions_for_ir_with_dropped(
    decisions: Sequence[ProjectModelingDecision],
    ir: CertifiedVaultIR,
    ontology: GraphAOntology | None,
    profiles: Sequence[SourceProfile] = (),
) -> tuple[list[ProjectModelingDecision], int, int, list[str]]:
    """Select scoped ACTIVE decisions for Gate V7 over a CertifiedVaultIR and return dropped IDs."""
    if not decisions:
        return [], 0, 0, []
    tables = [
        *(t.table_id for p in profiles for t in p.tables),
        *(sb.table_id for h in ir.hubs for sb in h.source_bindings),
        *(sb.table_id for k in ir.links for sb in k.source_bindings),
        *(sb.table_id for s in ir.satellites for sb in s.source_bindings),
        *(sv.source_table_id for sv in ir.staging_views if sv.source_table_id),
        *(bt.source_table_id for bt in ir.bronze_tables if bt.source_table_id),
    ]
    entities = [
        *(h.hub_name for h in ir.hubs),
        *(k.link_name for k in ir.links),
        *(s.sat_name for s in ir.satellites),
        *(bv.sat_name for bv in ir.business_rule_sats),
        *(pb.object_name for pb in ir.pit_bridges),
        *(mv.view_name for mv in ir.information_marts),
        *(rt.ref_name for rt in ir.reference_tables),
        *(lp.port_view_name for lp in ir.logical_ports),
        *(mc.entity_name for mc in ir.mounted_contracts),
        *(lp.port_view_name for mc in ir.mounted_contracts for lp in mc.logical_ports),
        *(
            lp.port_view_name
            for mc in ir.mounted_contracts
            if mc.hub_contract is not None
            for lp in mc.hub_contract.exported_ports
        ),
    ]
    concepts = [c.concept_name for c in ontology.concepts] if ontology is not None else []
    return select_decisions_for_prompt_with_dropped(
        decisions, tables=tables, entities=entities, concepts=concepts
    )


def select_decisions_for_ir(
    decisions: Sequence[ProjectModelingDecision],
    ir: CertifiedVaultIR,
    ontology: GraphAOntology | None,
    profiles: Sequence[SourceProfile] = (),
) -> tuple[list[ProjectModelingDecision], int, int]:
    """Select scoped ACTIVE decisions for Gate V7 over a CertifiedVaultIR."""
    selected, used, dropped_cnt, _ = select_decisions_for_ir_with_dropped(
        decisions, ir, ontology, profiles
    )
    return selected, used, dropped_cnt


__all__ = [
    "format_decision_for_prompt",
    "select_decisions_for_ir",
    "select_decisions_for_ir_with_dropped",
    "select_decisions_for_prompt",
    "select_decisions_for_prompt_with_dropped",
    "select_decisions_for_shard",
    "select_decisions_for_shard_with_dropped",
    "select_decisions_for_synthesis",
    "select_decisions_for_synthesis_with_dropped",
]
