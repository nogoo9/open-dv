"""Wide-catalog deterministic clustering, single-turn parallel sharding, and merge."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import ValidationError

from opendv.modeling._interrupt_policy import (
    deduplicate_clarifications,
    select_decisions_for_shard,
)
from opendv.modeling._modeling_progress import emit_modeling_progress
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
    ModelingTurnResult,
    resolve_model_for_agent,
)
from opendv.modeling.prompts import _load_pack_text, build_ship_vault_prompt
from opendv.modeling.token_utils import (
    DEFAULT_CONTEXT_SOFT_CEILING_TOKENS,
    count_tokens,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences, RemediationHint, TableCluster
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy, HarnessBudget
from opendv.models.project import EvolutionLockSpec, HorizonAssumptionSpec, OntologyProposalSpec
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.vault_ir import DraftBridgeSpec, DraftHubSpec, DraftShardIR, DraftVaultIR
from opendv.models.wire_dtos_discovery import HoldAnswersReq
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.verifier.l1_codemods import inject_unresolved_triage, merge_draft_shards
from opendv.verifier.ports import VerifierReport

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_MAX_PROJ_OUT = 6_500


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


def preserve_post_merge_draft(
    merged: DraftVaultIR, *, prior_draft_ir: DraftVaultIR | None = None,
    frozen_shared_hubs: Mapping[str, Sequence[str]] | None = None,
) -> DraftVaultIR:
    """Preserve multi-shard Bridges, Hub survivorship priority, and frozen Hub key order."""
    if prior_draft_ir is None and not frozen_shared_hubs:
        return merged
    hnames = {h.hub_name for h in merged.hubs}
    lnames = {k.link_name for k in merged.links}
    hubs: list[DraftHubSpec] = list(merged.hubs)
    if prior_draft_ir is not None:
        pmap = {h.hub_name: h for h in prior_draft_ir.hubs}
        hubs = [
            h.model_copy(update={"survivorship_priority": list(dict.fromkeys(
                [*pmap[h.hub_name].survivorship_priority, *h.survivorship_priority]
            ))})
            if h.hub_name in pmap and pmap[h.hub_name].survivorship_priority else h
            for h in hubs
        ]
    if frozen_shared_hubs:
        reord: list[DraftHubSpec] = []
        for h in hubs:
            fc = list(frozen_shared_hubs.get(h.hub_name, ()))
            if fc and h.business_keys:
                oi = {c: i for i, c in enumerate(fc)}
                bks = sorted(h.business_keys,
                             key=lambda b: (oi.get(b.col_name, 999), b.table_id, b.col_name))
                h = h.model_copy(update={"business_keys": bks})
            reord.append(h)
        hubs = reord

    bridges: list[DraftBridgeSpec] = list(merged.bridges)
    if prior_draft_ir is not None and prior_draft_ir.bridges:
        seen = {b.bridge_name for b in bridges}
        bridges.extend(
            b for b in prior_draft_ir.bridges
            if b.bridge_name not in seen and b.root_hub in hnames
            and all(hop.link_name in lnames for hop in b.hops)
        )
    return merged.model_copy(update={"hubs": hubs, "bridges": bridges})


async def _run_turn_retry[T: (DraftShardIR, DraftVaultIR)](
    *, harness: ModelingHarnessPort, req: ModelingTurnRequest,
    schema: type[T], sink: ModelingEventSink | None, max_retries: int = 2,
) -> tuple[T, ModelingTurnResult, int]:
    active = req
    effective_retries = min(max_retries, max(0, req.budget.max_turns - 1))
    for n in range(effective_retries + 1):
        try:
            raw = await harness.run_turn(active, event_sink=sink)
            res = (
                raw if isinstance(raw, ModelingTurnResult)
                else ModelingTurnResult.model_validate(raw)
            )
            out = (res.structured_output if isinstance(res.structured_output, schema)
                   else schema.model_validate(res.structured_output))
            return out, res, n
        except OpenDVError as exc:
            if n >= effective_retries or exc.error_code != ErrorCode.AGENT_EXECUTION_FAILED:
                raise
            err = str(exc)
        except (ValidationError, ValueError) as exc:
            if n >= effective_retries:
                raise OpenDVError(
                    f"Structured output validation failed for {schema.__name__}: {exc}",
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED, run_id=req.run_id,
                ) from exc
            err = str(exc)
        active = req.model_copy(update={
            "prompt": f"{req.prompt}\n\nINVALID OUTPUT RETRY:\n{err[:240]}\n"
                      "Return ONLY one valid compact JSON object."
        })
    raise OpenDVError(f"Exceeded {effective_retries} retries.",
                      error_code=ErrorCode.AGENT_EXECUTION_FAILED, run_id=req.run_id)


def _collect_props(res: ModelingTurnResult, wave_number: int) -> list[OntologyProposalSpec]:
    out: list[OntologyProposalSpec] = []
    for ev in res.tool_events:
        raw = ev.get("ontology_proposals")
        if not isinstance(raw, list):
            continue
        for idx, item in enumerate(raw):
            if isinstance(item, OntologyProposalSpec):
                out.append(item.model_copy(update={"status": "PENDING_STEWARD"}))
            elif isinstance(item, dict):
                merged = {"wave_number": wave_number, "status": "PENDING_STEWARD", **item}
                merged.setdefault("proposal_id", f"prop-w{wave_number}-{idx + 1}")
                out.append(OntologyProposalSpec.model_validate(merged))
    return out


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
) -> tuple[DraftVaultIR, list[OntologyProposalSpec], int, int, Literal["reported", "estimated"]]:
    """Execute @ship-vault in single-turn or parallel sharded mode with triage preservation."""
    sys_inst = _load_pack_text("ship-vault", pack_loader)
    pre_hubs = preallocate_canonical_hubs(ontology)
    resolved = resolve_model_for_agent(
        harness.provider_name, "STANDARD_WORKER", agent_id="ship-vault",
        model_overrides=model_overrides, cegar_policy=policy,
    )
    ship_ovr = resolved.model_id if resolved.source != "default" else None
    batches = resolve_cluster_assignments(profiles, clusters, preallocated_hubs=pre_hubs)
    total_tables = sum(len(p.tables) for p in profiles)
    total_cols = sum(len(t.columns) for p in profiles for t in p.tables)
    overflow_dropped_max = 0

    def _prompt(cid: str | None = None, ctbls: Sequence[TableProfile] = ()) -> str:
        nonlocal overflow_dropped_max
        sel_decs, _used_tok, dropped = select_decisions_for_shard(
            active_modeling_decisions,
            profiles=profiles,
            ontology=ontology,
            preallocated_hubs=pre_hubs,
            cluster_tables=ctbls,
            prior_draft_ir=prior_draft_ir,
        )
        if dropped > overflow_dropped_max:
            overflow_dropped_max = dropped
        if telemetry is not None and dropped > 0:
            telemetry["decision_overflow_dropped"] = max(
                int(telemetry.get("decision_overflow_dropped", 0)), dropped
            )
        return build_ship_vault_prompt(
            project_id=project_id, wave_number=wave_number, ontology=ontology,
            profiles=profiles, locks=locks, prior_report=prior_report, hints=hints,
            hold_answers=hold_answers, preallocated_hubs=pre_hubs, cluster_id=cid,
            cluster_tables=ctbls, prior_v7_verdict=prior_v7_verdict,
            modeling_preferences=modeling_preferences,
            business_context_hints=business_context_hints, guide_markdown=guide_markdown,
            pack_loader=pack_loader, remediation_hints=remediation_hints,
            horizon_assumptions=horizon_assumptions, prior_v8_verdict=prior_v8_verdict,
            prior_draft_ir=prior_draft_ir, frozen_shared_hubs=frozen_shared_hubs,
            active_modeling_decisions=sel_decs, answered_dedup_keys=answered_dedup_keys,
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

    if should_shard and batches:
        ct_map = {cid: [t.table_id for t in c_tbls] for cid, c_tbls in batches}
        total_shards = len(batches)
        done_shards = 0
        shard_turns_acc = 0
        shard_tokens_acc = 0
        recent_shards: list[str] = []

        def _make_done_cb(
            cid: str,
        ) -> Callable[[asyncio.Task[tuple[DraftShardIR, ModelingTurnResult, int]]], None]:
            def _on_done(
                task: asyncio.Task[tuple[DraftShardIR, ModelingTurnResult, int]],
            ) -> None:
                nonlocal done_shards, shard_turns_acc, shard_tokens_acc
                if task.cancelled() or task.exception() is not None:
                    return
                _draft_s, res_s, failed_s = task.result()
                done_shards += 1
                shard_turns_acc += res_s.turns_used + failed_s
                shard_tokens_acc += res_s.total_tokens
                recent_shards.append(cid)
                if on_shard_complete is not None:
                    on_shard_complete(done_shards, total_shards, cid)
                emit_modeling_progress(
                    event_sink,
                    run_id,
                    seq_ref=seq_ref,
                    sanitize_text=sanitize_text,
                    phase="synthesis",
                    stage_id="S6-02",
                    stage=(
                        f"Synthesizing Data Vault candidate "
                        f"(Attempt {attempt}, Shard {done_shards}/{total_shards})"
                    ),
                    attempt=attempt,
                    max_attempts=max_attempts,
                    item_kind="shard",
                    item_label=cid,
                    completed=done_shards,
                    total=total_shards,
                    recent_items=recent_shards[-50:],
                    turns_used=turns_offset + shard_turns_acc,
                    tokens_used=tokens_offset + shard_tokens_acc,
                    decision_overflow_dropped=overflow_dropped_max,
                )

            return _on_done

        tasks: list[asyncio.Task[tuple[DraftShardIR, ModelingTurnResult, int]]] = []
        for cid, c_tbls in batches:
            task = asyncio.create_task(
                _run_turn_retry(
                    harness=harness,
                    req=_req(
                        _prompt(cid, c_tbls),
                        DraftShardIR,
                        scale_shard_budget(budget, c_tbls, num_shards=total_shards),
                        cid,
                        sum(len(t.columns) for t in c_tbls),
                    ),
                    schema=DraftShardIR,
                    sink=event_sink,
                )
            )
            task.add_done_callback(_make_done_cb(cid))
            tasks.append(task)
        outs = await asyncio.gather(*tasks)
        raw_shards = [o[0] for o in outs]
        b_neighbors = compute_boundary_neighbors_by_shard(profiles, ct_map)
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
            prior_draft_ir=prior_draft_ir, frozen_shared_hubs=frozen_shared_hubs,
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
        props = [p for o in outs for p in _collect_props(o[1], wave_number)]
        src: Literal["reported", "estimated"] = (
            "reported" if any(o[1].token_count_source == "reported" for o in outs) else "estimated"
        )
        shard_turns = sum(o[1].turns_used + o[2] for o in outs)
        return merged, props, shard_turns, sum(o[1].total_tokens for o in outs), src

    draft, res, failed = await _run_turn_retry(
        harness=harness, req=_req(full_prompt or _prompt(), DraftVaultIR, budget),
        schema=DraftVaultIR, sink=event_sink,
    )
    emit_modeling_progress(
        event_sink,
        run_id,
        seq_ref=seq_ref,
        sanitize_text=sanitize_text,
        phase="synthesis",
        stage_id="S6-02",
        attempt=attempt,
        max_attempts=max_attempts,
        item_kind="attempt",
        item_label=f"Attempt {attempt} synthesis",
        completed=1,
        total=1,
        hub_count=len(draft.hubs),
        link_count=len(draft.links),
        sat_count=len(draft.satellites),
        turns_used=turns_offset + res.turns_used + failed,
        tokens_used=tokens_offset + res.total_tokens,
        decision_overflow_dropped=overflow_dropped_max,
    )
    draft = preserve_post_merge_draft(
        inject_unresolved_triage(draft, profiles),
        prior_draft_ir=prior_draft_ir, frozen_shared_hubs=frozen_shared_hubs,
    )
    tok_src: Literal["reported", "estimated"] = (
        "reported" if res.token_count_source == "reported" else "estimated"
    )
    return (
        draft,
        _collect_props(res, wave_number),
        res.turns_used + failed,
        res.total_tokens,
        tok_src,
    )


__all__ = [
    "preallocate_canonical_hubs", "preserve_post_merge_draft",
    "resolve_cluster_assignments", "run_ship_vault_synthesis", "scale_shard_budget",
]
