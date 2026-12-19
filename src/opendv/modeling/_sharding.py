"""Wide-catalog deterministic clustering, single-turn parallel sharding, and merge."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from opendv.modeling._interrupt_policy import (
    deduplicate_clarifications,
    select_decisions_for_shard_with_dropped,
)
from opendv.modeling._modeling_progress import emit_modeling_progress
from opendv.modeling._sharding_exec import (
    _MAX_PROJ_OUT,
    collect_props,
    preserve_post_merge_draft,
    run_shard_batch,
    run_turn_retry,
)
from opendv.modeling._sharding_helpers import (
    _est_tok,
    _fallback_groups,
    _split_wide_table,
    compute_boundary_neighbors_by_shard,
    enforce_frozen_shared_hub_keys,
    extract_containment_pins,
)
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingPackLoader,
    ModelingTurnRequest,
    ShardSynthesisCachePort,
    resolve_model_for_agent,
)
from opendv.modeling.prompts import _load_pack_text, build_ship_vault_prompt
from opendv.modeling.token_utils import (
    DEFAULT_CONTEXT_SOFT_CEILING_TOKENS,
    count_tokens,
)
from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences, RemediationHint, TableCluster
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec, OntologyProposalSpec
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.vault_ir import DraftShardIR, DraftVaultIR, hub_canonical_bk_cols
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.verifier.l1_codemods import inject_unresolved_triage, merge_draft_shards
from opendv.verifier.ports import VerifierReport

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def preallocate_canonical_hubs(ontology: GraphAOntology) -> list[str]:
    """Derive deterministic canonical Hub names from Graph A concepts."""
    return list(dict.fromkeys(
        f"hub_{slug}" for c in ontology.concepts
        if (slug := _SLUG_RE.sub("_", c.concept_name.strip().lower()).strip("_"))
    ))


def resolve_cluster_assignments(
    profiles: Sequence[SourceProfile],
    clusters: Sequence[tuple[str, Sequence[str]] | TableCluster] = (),
    *,
    max_tables_per_shard: int = 40,
    max_cols_per_shard: int = 150,
    token_threshold: int = DEFAULT_CONTEXT_SOFT_CEILING_TOKENS,
    preallocated_hubs: Sequence[str] = (),
) -> list[tuple[str, list[TableProfile]]]:
    """Resolve deterministic (cluster_id, tables) batches bounded by tables, cols, and tokens."""
    t_id = {t.table_id: t for p in profiles for t in p.tables}
    t_nm = {t.table_name: t for p in profiles for t in p.tables}
    if not t_id:
        return []
    ovs = [o for p in profiles for o in p.pk_containment_overlaps]
    raw_groups: list[tuple[str, list[TableProfile]]] = []
    if clusters:
        seen: set[str] = set()
        norm = [(c.cluster_id, c.table_ids) if isinstance(c, TableCluster) else c for c in clusters]
        for cid, tids in sorted(norm, key=lambda x: x[0]):
            hit = [
                m for tid in tids
                if (m := t_id.get(tid) or t_nm.get(tid)) is not None
                and m.table_id not in seen and not seen.add(m.table_id)  # type: ignore[func-returns-value]
            ]
            if hit:
                raw_groups.append((cid, hit))
        rem = [t for tid, t in sorted(t_id.items()) if tid not in seen]
        if rem:
            raw_groups.append(("cluster_unassigned", rem))
    else:
        raw_groups = _fallback_groups(list(t_id.values()), ovs)

    pin_by_tbl = extract_containment_pins(profiles, t_id, t_nm)
    fk_cols = {nm for t in t_id.values() for c in t.columns if c.fk_ref
               for nm in (c.fk_ref.rsplit(".", 1)[-1].strip('[]"').lower(), c.col_name.lower())}
    hubs = {h.removeprefix("hub_").lower() for h in preallocated_hubs}
    bounded: list[tuple[str, list[TableProfile]]] = []
    for cid, grp in raw_groups:
        exp = [sl for t in grp for sl in _split_wide_table(
            t, max_cols=max_cols_per_shard, tok_cap=token_threshold, fk_cols=fk_cols, hubs=hubs,
            tbl_fk=pin_by_tbl.get(t.table_id, frozenset()),
        )]
        batches: list[list[TableProfile]] = []
        cur: list[TableProfile] = []
        ccols = 0
        for sl in exp:
            sc = len(sl.columns)
            if cur and (len(cur) + 1 > max_tables_per_shard or ccols + sc > max_cols_per_shard
                        or _est_tok([*cur, sl]) > token_threshold):
                batches.append(cur)
                cur, ccols = [sl], sc
            else:
                cur.append(sl)
                ccols += sc
        if cur:
            batches.append(cur)
        if len(batches) == 1:
            bounded.append((cid, batches[0]))
        else:
            bounded.extend((f"{cid}__part{i:02d}", b) for i, b in enumerate(batches, start=1))
    return bounded


def scale_shard_budget(
    base_budget: HarnessBudget, shard_tables: Sequence[TableProfile], *, num_shards: int
) -> HarnessBudget:
    """Scale per-shard output max_tokens dynamically (<= 6,500 ceiling) and local retries."""
    _ = num_shards
    cols = sum(len(t.columns) for t in shard_tables)
    proj = min(_MAX_PROJ_OUT, max(1_024, cols * 45 + 512))
    return base_budget.model_copy(update={
        "max_turns": max(2, min(base_budget.max_turns, 3)),
        "max_tokens": min(base_budget.max_tokens, proj),
    })


async def run_ship_vault_synthesis(
    *, run_id: str, project_id: str, wave_number: int, attempt: int,
    ontology: GraphAOntology, profiles: Sequence[SourceProfile],
    clusters: Sequence[tuple[str, Sequence[str]] | TableCluster] = (),
    locks: EvolutionLockSpec | None = None, prior_report: VerifierReport | None = None,
    hints: Sequence[str] = (), hold_answers: HoldAnswersReq | None = None,
    policy: CegarPolicy = "balanced", budget: HarnessBudget, harness: ModelingHarnessPort,
    pack_loader: ModelingPackLoader | None = None,
    model_overrides: Mapping[str, str] | None = None,
    event_sink: ModelingEventSink | None = None,
    prior_v7_verdict: SemanticCriticVerdict | None = None,
    prior_v8_verdict: HorizonCriticVerdict | None = None,
    prior_draft_ir: DraftVaultIR | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    business_context_hints: str | None = None, guide_markdown: str | None = None,
    remediation_hints: Sequence[RemediationHint] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    frozen_shared_hubs: Mapping[str, Sequence[str]] | None = None,
    max_attempts: int = 1,
    on_shard_complete: Callable[[int, int, str], None] | None = None,
    sanitize_text: Callable[[str], str] | None = None,
    seq_ref: list[int] | None = None,
    turns_offset: int = 0,
    tokens_offset: int = 0,
    active_modeling_decisions: Sequence[ProjectModelingDecision] = (),
    answered_dedup_keys: Sequence[str] = (),
    telemetry: dict[str, Any] | None = None,
    shard_cache: ShardSynthesisCachePort | None = None,
    full_rebuild: bool = False,
    anchor_hub_clusters: frozenset[str] = frozenset(),
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    has_zone3_consumer: bool = False,
) -> tuple[DraftVaultIR, list[OntologyProposalSpec], int, int, Literal["reported", "estimated"]]:
    """Execute @ship-vault in single-turn or anchor-first parallel sharded Stage-3A mode."""
    sys_inst = _load_pack_text("ship-vault", pack_loader)
    pre_hubs = preallocate_canonical_hubs(ontology)
    resolved = resolve_model_for_agent(
        harness.provider_name, "STANDARD_WORKER", agent_id="ship-vault",
        model_overrides=model_overrides, cegar_policy=policy,
    )
    ship_ovr = resolved.model_id if resolved.source != "default" else None
    batches = resolve_cluster_assignments(profiles, clusters, preallocated_hubs=pre_hubs)
    if not batches and (mounted_contracts or has_zone3_consumer):
        if telemetry is not None:
            telemetry["sharded"] = False
            telemetry["stage3a_skipped_zero_tables"] = True
        return (
            DraftVaultIR(
                project_id=project_id,
                ontology_version=ontology.ontology_version,
                wave_number=wave_number,
                mounted_contracts=list(mounted_contracts),
            ),
            [],
            0,
            0,
            "reported",
        )
    total_tables = sum(len(p.tables) for p in profiles)
    total_cols = sum(len(t.columns) for p in profiles for t in p.tables)
    overflow_dropped_max = 0
    dropped_ids_seen: dict[str, None] = {}
    eff_frozen_hubs: dict[str, list[str]] = {
        k: list(v) for k, v in (frozen_shared_hubs or {}).items()
    }
    anchor_ids = set(anchor_hub_clusters) | {
        c.cluster_id for c in clusters if isinstance(c, TableCluster) and c.is_anchor_hub
    }

    def _prompt(
        cid: str | None = None,
        ctbls: Sequence[TableProfile] = (),
        active_frozen: Mapping[str, Sequence[str]] | None = None,
    ) -> str:
        nonlocal overflow_dropped_max
        sel_decs, _used_tok, dropped, dropped_ids = select_decisions_for_shard_with_dropped(
            active_modeling_decisions, profiles=profiles, ontology=ontology,
            preallocated_hubs=pre_hubs, cluster_tables=ctbls, prior_draft_ir=prior_draft_ir,
        )
        for did in dropped_ids:
            dropped_ids_seen[did] = None
        if dropped > overflow_dropped_max:
            overflow_dropped_max = dropped
        if telemetry is not None:
            if dropped > 0:
                telemetry["decision_overflow_dropped"] = max(
                    int(telemetry.get("decision_overflow_dropped", 0)), dropped
                )
            if dropped_ids_seen:
                telemetry["dropped_decision_ids"] = list(dropped_ids_seen)
        return build_ship_vault_prompt(
            project_id=project_id, wave_number=wave_number, ontology=ontology,
            profiles=profiles, locks=locks, prior_report=prior_report, hints=hints,
            hold_answers=hold_answers, preallocated_hubs=pre_hubs, cluster_id=cid,
            cluster_tables=ctbls, prior_v7_verdict=prior_v7_verdict,
            modeling_preferences=modeling_preferences,
            business_context_hints=business_context_hints, guide_markdown=guide_markdown,
            pack_loader=pack_loader, remediation_hints=remediation_hints,
            horizon_assumptions=horizon_assumptions, prior_v8_verdict=prior_v8_verdict,
            prior_draft_ir=prior_draft_ir,
            frozen_shared_hubs=active_frozen or eff_frozen_hubs or None,
            active_modeling_decisions=sel_decs, answered_dedup_keys=answered_dedup_keys,
            mounted_contracts=mounted_contracts,
        )

    def _req(
        prompt: str, schema: type[DraftShardIR] | type[DraftVaultIR],
        tb: HarnessBudget, cid: str | None = None, cols: int = total_cols,
    ) -> ModelingTurnRequest:
        return ModelingTurnRequest(
            run_id=run_id, agent_id="ship-vault", step="step6", prompt=prompt,
            system_instructions=sys_inst, output_schema=schema, model_tier="STANDARD_WORKER",
            model_override=ship_ovr, cegar_policy=policy, role_kind="none", allowed_tools=[],
            budget=tb, attempt=attempt, cluster_id=cid,
            metadata={"model_overrides": dict(model_overrides or {}),
                      "preallocated_hubs": pre_hubs, "sharded": cid is not None,
                      "projected_output_tokens": min(_MAX_PROJ_OUT, max(1_024, cols * 45 + 512)),
                      "shard_count": len(batches)},
        )

    full_prompt: str | None = None
    should_shard = len(batches) > 1 or total_tables > 40 or total_cols > 150
    if not should_shard:
        full_prompt = _prompt()
        if count_tokens(full_prompt) > DEFAULT_CONTEXT_SOFT_CEILING_TOKENS and batches:
            should_shard = True
    if telemetry is not None:
        telemetry["sharded"] = bool(should_shard and batches)

    if should_shard and batches:
        ct_map = {cid: [t.table_id for t in c_tbls] for cid, c_tbls in batches}
        b_neighbors = compute_boundary_neighbors_by_shard(profiles, ct_map)
        total_shards = len(batches)
        done_ref, turns_ref, tokens_ref = [0], [0], [0]
        recent_shards: list[str] = []

        anchor_batches = [
            b for b in batches if b[0] in anchor_ids or b[0].split("__part", 1)[0] in anchor_ids
        ]
        leaf_batches = [
            b
            for b in batches
            if b[0] not in anchor_ids and b[0].split("__part", 1)[0] not in anchor_ids
        ]

        def _build_items(
            sub: Sequence[tuple[str, list[TableProfile]]],
            active_frozen: Mapping[str, Sequence[str]] | None,
        ) -> list[tuple[str, ModelingTurnRequest]]:
            return [
                (
                    cid,
                    _req(
                        _prompt(cid, c_tbls, active_frozen),
                        DraftShardIR,
                        scale_shard_budget(budget, c_tbls, num_shards=total_shards),
                        cid,
                        sum(len(t.columns) for t in c_tbls),
                    ),
                )
                for cid, c_tbls in sub
            ]

        batch_kw: dict[str, Any] = {
            "harness": harness, "event_sink": event_sink, "project_id": project_id,
            "run_id": run_id, "model_id": resolved.model_id,
            "ontology_version": ontology.ontology_version, "wave_number": wave_number,
            "attempt": attempt, "max_attempts": max_attempts, "total_shards": total_shards,
            "done_ref": done_ref, "turns_ref": turns_ref, "tokens_ref": tokens_ref,
            "recent_shards": recent_shards, "shard_cache": shard_cache,
            "full_rebuild": full_rebuild, "mounted_contracts": mounted_contracts,
            "on_shard_complete": on_shard_complete, "sanitize_text": sanitize_text,
            "seq_ref": seq_ref, "turns_offset": turns_offset, "tokens_offset": tokens_offset,
            "telemetry": telemetry,
        }
        outs = []
        if anchor_batches:
            anchor_chunks = [
                anchor_batches[i : i + 40] for i in range(0, len(anchor_batches), 40)
            ]
            for anchor_chunk in anchor_chunks:
                anchor_items = _build_items(anchor_chunk, eff_frozen_hubs or None)
                anchor_outs = await run_shard_batch(
                    items=anchor_items,
                    frozen_shared_hubs=eff_frozen_hubs or None,
                    overflow_dropped_max=overflow_dropped_max,
                    **batch_kw,
                )
                outs.extend(anchor_outs)
                anchor_merged = merge_draft_shards(
                    [o[0] for o in anchor_outs], project_id=project_id,
                    ontology_version=ontology.ontology_version, wave_number=wave_number,
                    cluster_tables_by_id=ct_map, boundary_neighbors_by_shard=b_neighbors,
                )
                for hub in anchor_merged.hubs:
                    canon_bks = hub_canonical_bk_cols(hub)
                    if canon_bks:
                        eff_frozen_hubs.setdefault(hub.hub_name, canon_bks)
            if telemetry is not None:
                telemetry["anchor_hub_shards_synthesized"] = len(anchor_batches)
                telemetry["anchor_hub_batch_count"] = len(anchor_chunks)
                telemetry["frozen_anchor_hubs"] = sorted(eff_frozen_hubs)

        if leaf_batches:
            leaf_items = _build_items(leaf_batches, eff_frozen_hubs or None)
            leaf_outs = await run_shard_batch(
                items=leaf_items,
                frozen_shared_hubs=eff_frozen_hubs or None,
                overflow_dropped_max=overflow_dropped_max,
                **batch_kw,
            )
            outs.extend(leaf_outs)

        raw_shards = [o[0] for o in outs]
        merged = merge_draft_shards(
            raw_shards, project_id=project_id,
            ontology_version=ontology.ontology_version, wave_number=wave_number,
            cluster_tables_by_id=ct_map, boundary_neighbors_by_shard=b_neighbors,
        )
        merged = enforce_frozen_shared_hub_keys(
            merged, raw_shards, prior_draft_ir=prior_draft_ir,
            cluster_tables_by_id=ct_map, boundary_neighbors_by_shard=b_neighbors,
            telemetry=telemetry,
        )
        merged = preserve_post_merge_draft(
            inject_unresolved_triage(merged, profiles),
            prior_draft_ir=prior_draft_ir, frozen_shared_hubs=eff_frozen_hubs or None,
        )
        if merged.pending_clarifications:
            merged = merged.model_copy(
                update={
                    "pending_clarifications": deduplicate_clarifications(
                        merged.pending_clarifications,
                        answered_dedup_keys=answered_dedup_keys,
                        active_decisions=active_modeling_decisions,
                        max_items=5,
                    )
                }
            )
        props = [p for o in outs for p in collect_props(o[1], wave_number)]
        src: Literal["reported", "estimated"] = (
            "reported" if any(o[1].token_count_source == "reported" for o in outs) else "estimated"
        )
        shard_turns = sum(o[1].turns_used + o[2] for o in outs)
        return merged, props, shard_turns, sum(o[1].total_tokens for o in outs), src

    draft, res, failed = await run_turn_retry(
        harness=harness, req=_req(full_prompt or _prompt(), DraftVaultIR, budget),
        schema=DraftVaultIR, sink=event_sink,
    )
    emit_modeling_progress(
        event_sink, run_id, seq_ref=seq_ref, sanitize_text=sanitize_text,
        phase="synthesis", stage_id="S6-02", attempt=attempt, max_attempts=max_attempts,
        item_kind="attempt", item_label=f"Attempt {attempt} synthesis", completed=1, total=1,
        hub_count=len(draft.hubs), link_count=len(draft.links), sat_count=len(draft.satellites),
        turns_used=turns_offset + res.turns_used + failed,
        tokens_used=tokens_offset + res.total_tokens,
        decision_overflow_dropped=overflow_dropped_max,
        dropped_decision_ids=list(dropped_ids_seen),
    )
    draft = preserve_post_merge_draft(
        inject_unresolved_triage(draft, profiles),
        prior_draft_ir=prior_draft_ir, frozen_shared_hubs=eff_frozen_hubs or None,
    )
    tok_src: Literal["reported", "estimated"] = (
        "reported" if res.token_count_source == "reported" else "estimated"
    )
    return (
        draft, collect_props(res, wave_number), res.turns_used + failed, res.total_tokens, tok_src,
    )


__all__ = [
    "preallocate_canonical_hubs", "preserve_post_merge_draft",
    "resolve_cluster_assignments", "run_ship_vault_synthesis", "scale_shard_budget",
]
