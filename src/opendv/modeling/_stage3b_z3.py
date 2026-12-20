"""Conditional Stage-3B Zone-3 synthesis via K=3 Steiner subgraphs over Z2EntitySkeleton."""

from __future__ import annotations

import asyncio
import re
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import Field

from opendv.modeling._sharding_exec import run_turn_retry
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingTurnRequest,
    resolve_model_for_agent,
)
from opendv.modeling.prompts import _load_pack_text
from opendv.modeling.token_utils import compact_json_dumps
from opendv.models.business_vault import DraftBusinessRuleSatSpec, DraftMartViewSpec
from opendv.models.competency import CompetencyQuestionSpec
from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.diagnostics import AntiPatternJustification, StrictModel
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget
from opendv.models.vault_ir import (
    DraftBridgeSpec,
    DraftLinkSpec,
    DraftPitSpec,
    DraftVaultIR,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.verifier.l1_codemods import merge_mounted_contracts

MAX_STAGE3B_ENTITIES_PER_TURN = 40
STEINER_HOP_LIMIT = 3
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class Z2EntitySkeleton(StrictModel):
    """Minimal Zone-2 topology skeleton passed into Stage-3B (~20x smaller than DraftVaultIR)."""

    hubs: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    sat_names: list[str] = Field(default_factory=list)
    mounted_contracts: list[MountedEntityContractSpec] = Field(default_factory=list)
    cq_ids: list[str] = Field(default_factory=list)


class Stage3BDraftPatch(StrictModel):
    """Structured Stage-3B Zone-3 patch emitted by the ship-vault agent."""

    pits: list[DraftPitSpec] = Field(default_factory=list)
    bridges: list[DraftBridgeSpec] = Field(default_factory=list)
    business_rule_sats: list[DraftBusinessRuleSatSpec] = Field(default_factory=list)
    links: list[DraftLinkSpec] = Field(default_factory=list)
    information_marts: list[DraftMartViewSpec] = Field(default_factory=list)
    justifications: list[AntiPatternJustification] = Field(default_factory=list)


def should_run_stage3b(
    *,
    stage3a_sharded: bool,
    table_count: int,
    column_count: int,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    competency_questions: Sequence[CompetencyQuestionSpec] = (),
    has_zone3_consumer: bool = False,
    has_zone3_rules: bool = False,
) -> bool:
    """Return True iff Stage 3B Zone-3 synthesis should execute after Stage 3A.

    Skips single-turn unsharded (<= 40 tables AND <= 150 columns) local DraftVaultIR runs
    when no mounted contracts or dedicated Zone-3 consumers are present.
    """
    if (
        not stage3a_sharded
        and not mounted_contracts
        and not has_zone3_consumer
        and table_count <= 40
        and column_count <= 150
    ):
        return False
    has_trigger = stage3a_sharded or bool(mounted_contracts) or has_zone3_consumer
    has_z3_input = bool(mounted_contracts) or bool(competency_questions) or has_zone3_rules
    return has_trigger and has_z3_input


def _add_edge(adj: dict[str, set[str]], a: str, b: str, known: set[str]) -> None:
    if a != b and a in known and b in known:
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)


def _concept_uri_to_hubs(
    draft: DraftVaultIR,
    ontology: GraphAOntology | None,
) -> dict[str, set[str]]:
    uri_map: dict[str, set[str]] = {}
    hub_names = {h.hub_name for h in draft.hubs}
    for h in draft.hubs:
        if h.concept_uri:
            uri_map.setdefault(h.concept_uri, set()).add(h.hub_name)
    if ontology is not None:
        for c in ontology.concepts:
            slug = _SLUG_RE.sub("_", c.concept_name.strip().lower()).strip("_")
            cand = f"hub_{slug}"
            if cand in hub_names:
                uri_map.setdefault(c.concept_uri, set()).add(cand)
    return uri_map


def _rel_uri_to_links(
    draft: DraftVaultIR,
    ontology: GraphAOntology | None,
) -> dict[str, set[str]]:
    uri_map: dict[str, set[str]] = {}
    link_names = {lnk.link_name for lnk in draft.links}
    for lnk in draft.links:
        if lnk.relationship_uri:
            uri_map.setdefault(lnk.relationship_uri, set()).add(lnk.link_name)
    if ontology is not None:
        for rel in ontology.relationships:
            if rel.target_link in link_names:
                uri_map.setdefault(rel.relationship_uri, set()).add(rel.target_link)
    return uri_map


def _collect_ports_for_contract(mc: MountedEntityContractSpec) -> list[str]:
    names = [lp.port_view_name for lp in mc.logical_ports]
    if mc.hub_contract is not None:
        names.extend(lp.port_view_name for lp in mc.hub_contract.exported_ports)
    return list(dict.fromkeys(names))


def _bfs_bounded(
    seed: str,
    adj: Mapping[str, set[str]],
    *,
    hop_limit: int,
    max_entities: int,
) -> list[str]:
    visited: dict[str, int] = {seed: 0}
    queue: deque[tuple[str, int]] = deque([(seed, 0)])
    while queue and len(visited) < max_entities:
        node, dist = queue.popleft()
        if dist >= hop_limit:
            continue
        for nb in sorted(adj.get(node, ())):
            if nb not in visited:
                visited[nb] = dist + 1
                queue.append((nb, dist + 1))
                if len(visited) >= max_entities:
                    break
    return sorted(visited)


def build_stage3b_steiner_skeletons(
    draft: DraftVaultIR,
    *,
    certified_ir: CertifiedVaultIR | None = None,
    ontology: GraphAOntology | None = None,
    competency_questions: Sequence[CompetencyQuestionSpec] = (),
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    hop_limit: int = STEINER_HOP_LIMIT,
    max_entities_per_turn: int = MAX_STAGE3B_ENTITIES_PER_TURN,
) -> list[Z2EntitySkeleton]:
    """Build deterministic K=3 Steiner Z2EntitySkeleton batches bounded at <= 40 entities."""
    hub_names = {h.hub_name for h in draft.hubs}
    link_names = {lnk.link_name for lnk in draft.links}
    sat_names = {s.sat_name for s in draft.satellites}
    all_mounts = merge_mounted_contracts(
        [
            *(certified_ir.mounted_contracts if certified_ir is not None else ()),
            *draft.mounted_contracts,
            *mounted_contracts,
        ]
    )
    if certified_ir is not None:
        hub_names.update(h.hub_name for h in certified_ir.hubs)
        link_names.update(lnk.link_name for lnk in certified_ir.links)
        sat_names.update(s.sat_name for s in certified_ir.satellites)

    mount_nodes: set[str] = set()
    mount_by_node: dict[str, list[MountedEntityContractSpec]] = {}
    for mc in all_mounts:
        mount_nodes.add(mc.entity_name)
        mount_by_node.setdefault(mc.entity_name, []).append(mc)
        for pvn in _collect_ports_for_contract(mc):
            mount_nodes.add(pvn)
            mount_by_node.setdefault(pvn, []).append(mc)

    known_entities = hub_names | link_names | sat_names | mount_nodes
    if not known_entities:
        return []

    adj: dict[str, set[str]] = {n: set() for n in known_entities}
    for lnk in draft.links:
        for p in lnk.participants:
            _add_edge(adj, lnk.link_name, p.hub_name, known_entities)
    for sat in draft.satellites:
        _add_edge(adj, sat.sat_name, sat.parent_name, known_entities)
    if certified_ir is not None:
        for lnk_c in certified_ir.links:
            for p in lnk_c.participants:
                _add_edge(adj, lnk_c.link_name, p.hub_name, known_entities)
        for sat_c in certified_ir.satellites:
            _add_edge(adj, sat_c.sat_name, sat_c.parent_name, known_entities)
    for mc in all_mounts:
        for pvn in _collect_ports_for_contract(mc):
            _add_edge(adj, mc.entity_name, pvn, known_entities)

    c_uri_map = _concept_uri_to_hubs(draft, ontology)
    r_uri_map = _rel_uri_to_links(draft, ontology)
    cq_by_node: dict[str, set[str]] = {}
    terminals: set[str] = set()

    for cq in competency_questions:
        matched: set[str] = set()
        for c_uri in (cq.anchor_concept_uri, *cq.required_concept_uris):
            matched.update(c_uri_map.get(c_uri, ()))
        for r_uri in cq.required_relationship_uris:
            matched.update(r_uri_map.get(r_uri, ()))
        for ent in matched & known_entities:
            terminals.add(ent)
            cq_by_node.setdefault(ent, set()).add(cq.cq_id)

    terminals.update(mount_nodes & known_entities)

    for pit in draft.pits:
        for ent in (pit.root_entity, *pit.target_satellites):
            if ent in known_entities:
                terminals.add(ent)
    for brg in draft.bridges:
        for ent in (brg.root_hub, *(h.link_name for h in brg.hops)):
            if ent in known_entities:
                terminals.add(ent)
        if brg.recursive_hal_link and brg.recursive_hal_link in known_entities:
            terminals.add(brg.recursive_hal_link)
    for bv in draft.business_rule_sats:
        for ent in (bv.parent_name, *(inp.entity_name for inp in bv.inputs)):
            if ent in known_entities:
                terminals.add(ent)
    if certified_ir is not None:
        for pb in certified_ir.pit_bridges:
            for ent in (pb.root_hub, *pb.target_satellites_or_links):
                if ent in known_entities:
                    terminals.add(ent)
        for bv_c in certified_ir.business_rule_sats:
            for ent in (bv_c.parent_name, *(inp.entity_name for inp in bv_c.inputs)):
                if ent in known_entities:
                    terminals.add(ent)

    if not terminals:
        return []

    eff_cap = max(1, min(max_entities_per_turn, MAX_STAGE3B_ENTITIES_PER_TURN))
    ordered_terminals = sorted(terminals)
    neighborhoods = [
        _bfs_bounded(t, adj, hop_limit=hop_limit, max_entities=eff_cap)
        for t in ordered_terminals
    ]

    # Merge overlapping neighborhoods up to eff_cap in deterministic terminal order.
    batches: list[set[str]] = []
    for nb_list in neighborhoods:
        nb_set = set(nb_list)
        placed = False
        for cur in batches:
            if (cur & nb_set) and len(cur | nb_set) <= eff_cap:
                cur.update(nb_set)
                placed = True
                break
        if not placed:
            batches.append(nb_set)

    # Secondary deterministic split safeguard ensuring every Z2EntitySkeleton <= eff_cap.
    skeletons: list[Z2EntitySkeleton] = []
    for batch in batches:
        ordered = sorted(batch)
        chunks = [ordered[i : i + eff_cap] for i in range(0, len(ordered), eff_cap)]
        for ch in chunks:
            ch_set = set(ch)
            mc_dedup: dict[tuple[str, str], MountedEntityContractSpec] = {}
            cqs: set[str] = set()
            for node in ch:
                cqs.update(cq_by_node.get(node, ()))
                for mc in mount_by_node.get(node, ()):
                    mc_dedup[(mc.upstream_project_id, mc.entity_name)] = mc
            skeletons.append(
                Z2EntitySkeleton(
                    hubs=sorted(ch_set & hub_names),
                    links=sorted(ch_set & link_names),
                    sat_names=sorted(ch_set & sat_names),
                    mounted_contracts=[mc_dedup[k] for k in sorted(mc_dedup)],
                    cq_ids=sorted(cqs),
                )
            )
    return skeletons


def merge_stage3b_patches(patches: Sequence[Stage3BDraftPatch]) -> Stage3BDraftPatch:
    """Deterministically deduplicate merged Stage3BDraftPatch records by entity name."""
    pits: dict[str, DraftPitSpec] = {}
    bridges: dict[str, DraftBridgeSpec] = {}
    bv_sats: dict[str, DraftBusinessRuleSatSpec] = {}
    links: dict[str, DraftLinkSpec] = {}
    marts: dict[str, DraftMartViewSpec] = {}
    justs: dict[tuple[str, str, str], AntiPatternJustification] = {}
    for patch in patches:
        for p in patch.pits:
            pits.setdefault(p.pit_name, p)
        for b in patch.bridges:
            bridges.setdefault(b.bridge_name, b)
        for bv in patch.business_rule_sats:
            bv_sats.setdefault(bv.sat_name, bv)
        for lnk in patch.links:
            links.setdefault(lnk.link_name, lnk)
        for m in patch.information_marts:
            marts.setdefault(m.mart_name, m)
        for j in patch.justifications:
            justs.setdefault((j.rule_id, j.entity_name, j.waiver_id), j)
    return Stage3BDraftPatch(
        pits=[pits[k] for k in sorted(pits)],
        bridges=[bridges[k] for k in sorted(bridges)],
        business_rule_sats=[bv_sats[k] for k in sorted(bv_sats)],
        links=[links[k] for k in sorted(links)],
        information_marts=[marts[k] for k in sorted(marts)],
        justifications=[justs[k] for k in sorted(justs)],
    )


def apply_stage3b_patch(
    draft: DraftVaultIR, patch: Stage3BDraftPatch
) -> tuple[DraftVaultIR, list[DraftMartViewSpec]]:
    """Merge a Stage3BDraftPatch into DraftVaultIR and return (updated_draft, draft_marts)."""
    pits = {p.pit_name: p for p in draft.pits}
    for p in patch.pits:
        pits[p.pit_name] = p
    bridges = {b.bridge_name: b for b in draft.bridges}
    for b in patch.bridges:
        bridges[b.bridge_name] = b
    bv_sats = {bv.sat_name: bv for bv in draft.business_rule_sats}
    for bv in patch.business_rule_sats:
        bv_sats[bv.sat_name] = bv
    links = {lnk.link_name: lnk for lnk in draft.links}
    for lnk in patch.links:
        links.setdefault(lnk.link_name, lnk)
    justs = {(j.rule_id, j.entity_name, j.waiver_id): j for j in draft.justifications}
    for j in patch.justifications:
        justs.setdefault((j.rule_id, j.entity_name, j.waiver_id), j)
    updated = draft.model_copy(
        update={
            "pits": [pits[k] for k in sorted(pits)],
            "bridges": [bridges[k] for k in sorted(bridges)],
            "business_rule_sats": [bv_sats[k] for k in sorted(bv_sats)],
            "links": [links[k] for k in sorted(links)],
            "justifications": [justs[k] for k in sorted(justs)],
        }
    )
    return updated, list(patch.information_marts)


def build_stage3b_prompt(
    skeleton: Z2EntitySkeleton,
    *,
    project_id: str,
    wave_number: int,
    batch_index: int,
    total_batches: int,
    competency_questions: Sequence[CompetencyQuestionSpec] = (),
) -> str:
    """Render compact Stage-3B Zone-3 prompt over a Z2EntitySkeleton slice."""
    cq_lookup = {cq.cq_id: cq.model_dump(mode="json") for cq in competency_questions}
    matched_cqs = [cq_lookup[cid] for cid in skeleton.cq_ids if cid in cq_lookup]
    payload: dict[str, Any] = {
        "stage": "stage3b_zone3",
        "project_id": project_id,
        "wave_number": wave_number,
        "batch": f"{batch_index}/{total_batches}",
        "z2_skeleton": skeleton.model_dump(mode="json"),
        "competency_questions": matched_cqs,
    }
    return (
        "Synthesize Zone-3 PITs, Bridges, BusinessRuleSats (bv_sat_*), cross-domain Links, "
        "and draft Information Mart declarations strictly over the provided Z2EntitySkeleton. "
        "Return ONLY valid JSON matching Stage3BDraftPatch.\n\n"
        + compact_json_dumps(payload)
    )


async def run_stage3b_z3_synthesis(
    draft: DraftVaultIR,
    *,
    certified_ir: CertifiedVaultIR | None = None,
    ontology: GraphAOntology | None = None,
    competency_questions: Sequence[CompetencyQuestionSpec] = (),
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    run_id: str,
    attempt: int,
    policy: CegarPolicy,
    budget: HarnessBudget,
    harness: ModelingHarnessPort,
    pack_loader: ModelingPackLoader | None = None,
    model_overrides: Mapping[str, str] | None = None,
    event_sink: ModelingEventSink | None = None,
    turns_used: int = 0,
    tokens_used: int = 0,
) -> tuple[DraftVaultIR, Stage3BDraftPatch, int, int, Literal["reported", "estimated"]]:
    """Execute Stage-3B Zone-3 synthesis turns over K=3 Steiner Z2EntitySkeleton batches."""
    if tokens_used >= budget.max_tokens or (
        policy != "symbolic_only" and turns_used >= budget.max_turns
    ):
        return draft, Stage3BDraftPatch(), 0, 0, "estimated"
    skeletons = build_stage3b_steiner_skeletons(
        draft,
        certified_ir=certified_ir,
        ontology=ontology,
        competency_questions=competency_questions,
        mounted_contracts=mounted_contracts,
    )
    if not skeletons:
        return draft, Stage3BDraftPatch(), 0, 0, "estimated"

    sys_inst = _load_pack_text("ship-vault", pack_loader)
    resolved = resolve_model_for_agent(
        harness.provider_name,
        "STANDARD_WORKER",
        agent_id="ship-vault",
        model_overrides=model_overrides,
        cegar_policy=policy,
    )
    ship_ovr = resolved.model_id if resolved.source != "default" else None
    total = len(skeletons)
    tasks = []
    for idx, skel in enumerate(skeletons, start=1):
        cid = f"stage3b_{idx:03d}"
        req = ModelingTurnRequest(
            run_id=run_id,
            agent_id="ship-vault",
            step="step6",
            prompt=build_stage3b_prompt(
                skel,
                project_id=draft.project_id,
                wave_number=draft.wave_number,
                batch_index=idx,
                total_batches=total,
                competency_questions=competency_questions,
            ),
            system_instructions=sys_inst,
            output_schema=Stage3BDraftPatch,
            model_tier="STANDARD_WORKER",
            model_override=ship_ovr,
            cegar_policy=policy,
            role_kind="none",
            allowed_tools=[],
            budget=budget,
            attempt=attempt,
            cluster_id=cid,
            metadata={"stage": "stage3b_zone3", "batch_count": total},
        )
        tasks.append(
            run_turn_retry(
                harness=harness, req=req, schema=Stage3BDraftPatch, sink=event_sink
            )
        )
    results = await asyncio.gather(*tasks, return_exceptions=True)
    outs = []
    for res in results:
        if isinstance(res, BaseException):
            raise res
        outs.append(res)
    merged_patch = merge_stage3b_patches([o[0] for o in outs])
    updated_draft, _ = apply_stage3b_patch(draft, merged_patch)
    turns = sum(o[1].turns_used + o[2] for o in outs)
    tokens = sum(o[1].total_tokens for o in outs)
    src: Literal["reported", "estimated"] = (
        "reported" if any(o[1].token_count_source == "reported" for o in outs) else "estimated"
    )
    return updated_draft, merged_patch, turns, tokens, src


__all__ = [
    "MAX_STAGE3B_ENTITIES_PER_TURN",
    "STEINER_HOP_LIMIT",
    "DraftMartViewSpec",
    "Stage3BDraftPatch",
    "Z2EntitySkeleton",
    "apply_stage3b_patch",
    "build_stage3b_prompt",
    "build_stage3b_steiner_skeletons",
    "merge_stage3b_patches",
    "run_stage3b_z3_synthesis",
    "should_run_stage3b",
]
