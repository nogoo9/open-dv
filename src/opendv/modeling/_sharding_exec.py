"""Execution, shard cache, fault-isolated retry, and Zone-3 retention helpers."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ValidationError

from opendv.modeling._modeling_progress import emit_modeling_progress
from opendv.modeling.ports import (
    ModelingEventSink,
    ModelingHarnessPort,
    ModelingTurnRequest,
    ModelingTurnResult,
    ShardSynthesisCachePort,
)
from opendv.models.business_vault import DraftBusinessRuleSatSpec
from opendv.models.conformance import MountedEntityContractSpec
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import dumps_jcs_bytes, loads_jcs, sha256_jcs
from opendv.models.project import OntologyProposalSpec
from opendv.models.vault_ir import (
    DraftBridgeSpec,
    DraftHubSpec,
    DraftPitSpec,
    DraftShardIR,
    DraftVaultIR,
)
from opendv.verifier.l1_codemods import merge_mounted_contracts

_LOGGER = logging.getLogger(__name__)
_MAX_PROJ_OUT = 6_500
_HUB_LINK_PREFIXES = ("hub_", "lnk_", "t_lnk_", "sal_", "hal_")
_SAT_PREFIXES = ("sat_", "mas_", "esat_", "bv_sat_", "vw_port_")


def preserve_post_merge_draft(
    merged: DraftVaultIR,
    *,
    prior_draft_ir: DraftVaultIR | None = None,
    frozen_shared_hubs: Mapping[str, Sequence[str]] | None = None,
) -> DraftVaultIR:
    """Retain PITs, Bridges, BusinessRuleSats, Hub survivorship, and frozen Hub key order."""
    if prior_draft_ir is None and not frozen_shared_hubs:
        return merged
    hnames = {h.hub_name for h in merged.hubs}
    lnames = {k.link_name for k in merged.links}
    snames = {s.sat_name for s in merged.satellites}
    parent_names = hnames | lnames
    hubs: list[DraftHubSpec] = list(merged.hubs)
    if prior_draft_ir is not None:
        pmap = {h.hub_name: h for h in prior_draft_ir.hubs}
        hubs = [
            h.model_copy(
                update={
                    "survivorship_priority": list(
                        dict.fromkeys(
                            [*pmap[h.hub_name].survivorship_priority, *h.survivorship_priority]
                        )
                    )
                }
            )
            if h.hub_name in pmap and pmap[h.hub_name].survivorship_priority
            else h
            for h in hubs
        ]
    if frozen_shared_hubs:
        reord: list[DraftHubSpec] = []
        for h in hubs:
            fc = list(frozen_shared_hubs.get(h.hub_name, ()))
            if fc and h.business_keys:
                oi = {c: i for i, c in enumerate(fc)}
                bks = sorted(
                    h.business_keys,
                    key=lambda b: (oi.get(b.col_name, len(fc)), b.table_id, b.col_name),
                )
                h = h.model_copy(update={"business_keys": bks})
            reord.append(h)
        hubs = reord

    pits: list[DraftPitSpec] = list(merged.pits)
    if prior_draft_ir is not None and prior_draft_ir.pits:
        seen_pits = {p.pit_name for p in pits}
        for p in prior_draft_ir.pits:
            if p.pit_name in seen_pits:
                continue
            valid_root = (
                p.root_entity in hnames
                if p.root_entity_kind == "HUB"
                else p.root_entity in lnames
            )
            if valid_root and all(ts in snames for ts in p.target_satellites):
                pits.append(p)
                seen_pits.add(p.pit_name)

    bridges: list[DraftBridgeSpec] = list(merged.bridges)
    if prior_draft_ir is not None and prior_draft_ir.bridges:
        seen_b = {b.bridge_name for b in bridges}
        bridges.extend(
            b
            for b in prior_draft_ir.bridges
            if b.bridge_name not in seen_b
            and b.root_hub in hnames
            and all(hop.link_name in lnames for hop in b.hops)
            and (b.recursive_hal_link is None or b.recursive_hal_link in lnames)
        )

    mounts = list(merged.mounted_contracts)
    if prior_draft_ir is not None and prior_draft_ir.mounted_contracts:
        mounts = merge_mounted_contracts([*prior_draft_ir.mounted_contracts, *mounts])
    port_names = {
        lp.port_view_name for mc in mounts for lp in mc.logical_ports
    } | {
        lp.port_view_name
        for mc in mounts
        if mc.hub_contract is not None
        for lp in mc.hub_contract.exported_ports
    }

    bv_sats: list[DraftBusinessRuleSatSpec] = list(merged.business_rule_sats)
    if prior_draft_ir is not None and prior_draft_ir.business_rule_sats:
        seen_bv = {bv.sat_name for bv in bv_sats}
        valid_sat_port = snames | port_names | seen_bv
        changed = True
        while changed:
            changed = False
            for bv in prior_draft_ir.business_rule_sats:
                if bv.sat_name in seen_bv or bv.parent_name not in parent_names:
                    continue
                missing_ref = False
                for inp in bv.inputs:
                    en = inp.entity_name
                    if en.startswith(_HUB_LINK_PREFIXES) and en not in parent_names:
                        missing_ref = True
                        break
                    if en.startswith(_SAT_PREFIXES) and en not in valid_sat_port:
                        missing_ref = True
                        break
                if not missing_ref:
                    bv_sats.append(bv)
                    seen_bv.add(bv.sat_name)
                    valid_sat_port.add(bv.sat_name)
                    changed = True

    return merged.model_copy(
        update={
            "hubs": hubs,
            "pits": pits,
            "bridges": bridges,
            "business_rule_sats": bv_sats,
            "mounted_contracts": mounts,
        }
    )


def compute_shard_cache_key(
    *,
    prompt: str,
    schema_name: str,
    model_id: str,
    ontology_version: str,
    wave_number: int,
    cluster_id: str,
    project_id: str = "",
    frozen_shared_hubs: Mapping[str, Sequence[str]] | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
) -> tuple[str, str]:
    """Return deterministic (cache_key, input_sha256) for a Stage-3A shard turn."""
    input_sha = sha256_jcs(
        {
            "project_id": project_id,
            "cluster_id": cluster_id,
            "schema": schema_name,
            "model_id": model_id,
            "ontology_version": ontology_version,
            "wave_number": wave_number,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "frozen_shared_hubs": {
                k: list(v) for k, v in sorted((frozen_shared_hubs or {}).items())
            },
            "mounted_contract_digests": sorted(
                (m.upstream_project_id, m.entity_name, m.contract_epoch, m.contract_sha256)
                for m in mounted_contracts
            ),
        }
    )
    return f"shard:{cluster_id}:{input_sha}", input_sha


def _attach_shard_context(
    exc: OpenDVError,
    *,
    cluster_id: str | None,
    attempt: int,
    provider_name: str,
    default_reason: str = "shard_synthesis_failed",
) -> OpenDVError:
    if cluster_id is None:
        return exc
    merged_ctx: dict[str, str | int | bool | None] = dict(exc.context or {})
    merged_ctx["cluster_id"] = cluster_id
    merged_ctx["attempt"] = attempt
    merged_ctx["provider_name"] = provider_name
    if not merged_ctx.get("reason"):
        merged_ctx["reason"] = default_reason
    return OpenDVError(
        exc.message,
        error_code=exc.error_code,
        diagnostics=exc.diagnostics,
        defect_report=exc.defect_report,
        run_id=exc.run_id,
        remediation=exc.remediation,
        context=merged_ctx,
    )


async def run_turn_retry[T: BaseModel](
    *,
    harness: ModelingHarnessPort,
    req: ModelingTurnRequest,
    schema: type[T],
    sink: ModelingEventSink | None,
    max_retries: int = 2,
) -> tuple[T, ModelingTurnResult, int]:
    """Execute a structured turn with bounded retry and shard ProblemDetails.context."""
    active = req
    effective_retries = min(max_retries, max(0, req.budget.max_turns - 1))
    validate = schema.model_validate
    for n in range(effective_retries + 1):
        try:
            raw = await harness.run_turn(active, event_sink=sink)
            res = (
                raw
                if isinstance(raw, ModelingTurnResult)
                else ModelingTurnResult.model_validate(raw)
            )
            out = (
                res.structured_output
                if isinstance(res.structured_output, schema)
                else validate(res.structured_output)
            )
            return out, res, n
        except OpenDVError as exc:
            if n >= effective_retries or exc.error_code != ErrorCode.AGENT_EXECUTION_FAILED:
                raise _attach_shard_context(
                    exc,
                    cluster_id=req.cluster_id,
                    attempt=req.attempt,
                    provider_name=str(harness.provider_name),
                ) from exc
            err = str(exc)
        except (ValidationError, ValueError) as exc:
            if n >= effective_retries:
                raise _attach_shard_context(
                    OpenDVError(
                        f"Structured output validation failed for {schema.__name__}: {exc}",
                        error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                        run_id=req.run_id,
                    ),
                    cluster_id=req.cluster_id,
                    attempt=req.attempt,
                    provider_name=str(harness.provider_name),
                    default_reason="shard_output_validation_failed",
                ) from exc
            err = str(exc)
        active = req.model_copy(
            update={
                "prompt": (
                    f"{req.prompt}\n\nINVALID OUTPUT RETRY:\n{err[:240]}\n"
                    "Return ONLY one valid compact JSON object."
                )
            }
        )
    raise _attach_shard_context(
        OpenDVError(
            f"Exceeded {effective_retries} retries.",
            error_code=ErrorCode.AGENT_EXECUTION_FAILED,
            run_id=req.run_id,
        ),
        cluster_id=req.cluster_id,
        attempt=req.attempt,
        provider_name=str(harness.provider_name),
    )


async def run_cached_shard_turn(
    *,
    harness: ModelingHarnessPort,
    req: ModelingTurnRequest,
    sink: ModelingEventSink | None,
    project_id: str,
    model_id: str,
    ontology_version: str,
    wave_number: int,
    cluster_id: str,
    shard_cache: ShardSynthesisCachePort | None,
    full_rebuild: bool,
    frozen_shared_hubs: Mapping[str, Sequence[str]] | None,
    mounted_contracts: Sequence[MountedEntityContractSpec],
    telemetry: dict[str, Any] | None,
) -> tuple[DraftShardIR, ModelingTurnResult, int]:
    """Run one Stage-3A shard turn backed by ShardSynthesisCachePort unless full_rebuild."""
    cache_key, input_sha = compute_shard_cache_key(
        prompt=req.prompt,
        schema_name=DraftShardIR.__name__,
        model_id=model_id,
        ontology_version=ontology_version,
        wave_number=wave_number,
        cluster_id=cluster_id,
        project_id=project_id,
        frozen_shared_hubs=frozen_shared_hubs,
        mounted_contracts=mounted_contracts,
    )
    if shard_cache is not None and not full_rebuild:
        cached_bytes = shard_cache.get(cache_key)
        if cached_bytes is not None:
            try:
                shard_obj = DraftShardIR.model_validate(loads_jcs(cached_bytes))
            except (ValidationError, ValueError) as exc:
                _LOGGER.warning("Ignoring corrupt shard cache entry %s: %s", cache_key, exc)
            else:
                if telemetry is not None:
                    telemetry["shard_cache_hits"] = int(telemetry.get("shard_cache_hits", 0)) + 1
                hit_res = ModelingTurnResult(
                    agent_id="ship-vault",
                    provider=harness.provider_name,
                    model_id=model_id,
                    turns_used=0,
                    input_tokens=0,
                    output_tokens=0,
                    total_tokens=0,
                    token_count_source="reported",
                )
                return shard_obj, hit_res, 0

    if telemetry is not None and shard_cache is not None:
        telemetry["shard_cache_misses"] = int(telemetry.get("shard_cache_misses", 0)) + 1
    shard_obj, res_obj, failed = await run_turn_retry(
        harness=harness, req=req, schema=DraftShardIR, sink=sink
    )
    if shard_cache is not None:
        shard_cache.put(
            cache_key,
            project_id,
            req.run_id,
            cluster_id,
            input_sha,
            dumps_jcs_bytes(shard_obj.model_dump(mode="json")),
        )
    return shard_obj, res_obj, failed


async def run_shard_batch(
    *,
    items: Sequence[tuple[str, ModelingTurnRequest]],
    harness: ModelingHarnessPort,
    event_sink: ModelingEventSink | None,
    project_id: str,
    run_id: str,
    model_id: str,
    ontology_version: str,
    wave_number: int,
    attempt: int,
    max_attempts: int,
    total_shards: int,
    done_ref: list[int],
    turns_ref: list[int],
    tokens_ref: list[int],
    recent_shards: list[str],
    shard_cache: ShardSynthesisCachePort | None,
    full_rebuild: bool,
    frozen_shared_hubs: Mapping[str, Sequence[str]] | None,
    mounted_contracts: Sequence[MountedEntityContractSpec],
    on_shard_complete: Callable[[int, int, str], None] | None,
    sanitize_text: Callable[[str], str] | None,
    seq_ref: list[int] | None,
    turns_offset: int,
    tokens_offset: int,
    overflow_dropped_max: int,
    telemetry: dict[str, Any] | None,
) -> list[tuple[DraftShardIR, ModelingTurnResult, int]]:
    """Run a batch of shard turns concurrently with fault isolation and progress emission."""
    if not items:
        return []

    def _make_done_cb(
        cid: str,
    ) -> Callable[[asyncio.Task[tuple[DraftShardIR, ModelingTurnResult, int]]], None]:
        def _on_done(
            task: asyncio.Task[tuple[DraftShardIR, ModelingTurnResult, int]],
        ) -> None:
            if task.cancelled() or task.exception() is not None:
                return
            _draft_s, res_s, failed_s = task.result()
            done_ref[0] += 1
            turns_ref[0] += res_s.turns_used + failed_s
            tokens_ref[0] += res_s.total_tokens
            recent_shards.append(cid)
            if on_shard_complete is not None:
                on_shard_complete(done_ref[0], total_shards, cid)
            emit_modeling_progress(
                event_sink,
                run_id,
                seq_ref=seq_ref,
                sanitize_text=sanitize_text,
                phase="synthesis",
                stage_id="S6-02",
                stage=(
                    f"Synthesizing Data Vault candidate "
                    f"(Attempt {attempt}, Shard {done_ref[0]}/{total_shards})"
                ),
                attempt=attempt,
                max_attempts=max_attempts,
                item_kind="shard",
                item_label=cid,
                completed=done_ref[0],
                total=total_shards,
                recent_items=recent_shards[-50:],
                turns_used=turns_offset + turns_ref[0],
                tokens_used=tokens_offset + tokens_ref[0],
                decision_overflow_dropped=int(
                    (telemetry or {}).get("decision_overflow_dropped", overflow_dropped_max)
                ),
                dropped_decision_ids=(telemetry or {}).get("dropped_decision_ids", ()),
            )

        return _on_done

    tasks: list[asyncio.Task[tuple[DraftShardIR, ModelingTurnResult, int]]] = []
    for cid, req in items:
        task = asyncio.create_task(
            run_cached_shard_turn(
                harness=harness,
                req=req,
                sink=event_sink,
                project_id=project_id,
                model_id=model_id,
                ontology_version=ontology_version,
                wave_number=wave_number,
                cluster_id=cid,
                shard_cache=shard_cache,
                full_rebuild=full_rebuild,
                frozen_shared_hubs=frozen_shared_hubs,
                mounted_contracts=mounted_contracts,
                telemetry=telemetry,
            )
        )
        task.add_done_callback(_make_done_cb(cid))
        tasks.append(task)

    results = await asyncio.gather(*tasks, return_exceptions=True)
    failures: list[tuple[str, BaseException]] = []
    outs: list[tuple[DraftShardIR, ModelingTurnResult, int]] = []
    for (cid, _req), res in zip(items, results, strict=True):
        if isinstance(res, BaseException):
            failures.append((cid, res))
        else:
            outs.append(res)
    if failures:
        if telemetry is not None:
            telemetry["failed_shards"] = [cid for cid, _ in failures]
        first_cid, first_exc = failures[0]
        if isinstance(first_exc, OpenDVError):
            raise _attach_shard_context(
                first_exc,
                cluster_id=first_cid,
                attempt=attempt,
                provider_name=str(harness.provider_name),
            ) from first_exc
        if isinstance(first_exc, Exception):
            raise _attach_shard_context(
                OpenDVError(
                    f"Shard '{first_cid}' failed: {type(first_exc).__name__}: {first_exc}",
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                    run_id=run_id,
                ),
                cluster_id=first_cid,
                attempt=attempt,
                provider_name=str(harness.provider_name),
                default_reason=type(first_exc).__name__,
            ) from first_exc
        raise first_exc
    return outs


def collect_props(res: ModelingTurnResult, wave_number: int) -> list[OntologyProposalSpec]:
    """Harvest PENDING_STEWARD OntologyProposalSpec items from turn tool_events."""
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


__all__ = [
    "_MAX_PROJ_OUT",
    "collect_props",
    "compute_shard_cache_key",
    "preserve_post_merge_draft",
    "run_cached_shard_turn",
    "run_shard_batch",
    "run_turn_retry",
]
