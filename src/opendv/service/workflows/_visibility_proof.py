"""Layer 4 Async Orchestration & Caching for Stage-3 :memory: DuckDB Sample-Row Proof."""

from __future__ import annotations

import asyncio
import uuid
from weakref import WeakKeyDictionary

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_visibility import SampleProofReq, SampleProofResp
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._run_adapters import validate_project_id_or_error
from opendv.service.workflows._vault_proving import load_cached_proving_samples
from opendv.service.workflows._visibility_freshness import (
    compute_freshness_envelope,
    resolve_wave_and_ir_envelope,
)
from opendv.storage.prover.sample_proof import run_entity_sample_proof


def _resolve_scope_focus(ir: CertifiedVaultIR, req: SampleProofReq) -> list[str]:
    if req.scope_type == "cluster":
        needle = (req.cluster or "").strip().lower()
        hits: list[str] = []
        for h in ir.hubs:
            if needle in h.hub_name.lower() or any(
                needle in b.table_id.lower() for b in h.source_bindings
            ):
                hits.append(h.hub_name)
        for sat in ir.satellites:
            if needle in sat.sat_name.lower() or needle in sat.source_table_id.lower():
                hits.append(sat.sat_name)
        if not hits:
            hits = [h.hub_name for h in ir.hubs[:3] if not h.is_planned_concept]
        return sorted(set(hits))

    if req.focus_entity:
        all_names = (
            {b.table_name for b in ir.bronze_tables}
            | {r.ref_name for r in ir.reference_tables}
            | {s.view_name for s in ir.staging_views}
            | {h.hub_name for h in ir.hubs}
            | {lk.link_name for lk in ir.links}
            | {sat.sat_name for sat in ir.satellites}
            | {p.object_name for p in ir.pit_bridges}
            | {m.view_name for m in ir.information_marts}
        )
        if req.focus_entity not in all_names:
            raise OpenDVError(
                f"Vault entity '{req.focus_entity}' not found in CertifiedVaultIR.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        return [req.focus_entity]

    marts = sorted(m.view_name for m in ir.information_marts if m.zone_id == "Z4")
    if marts:
        return [marts[0]]
    hubs = sorted(h.hub_name for h in ir.hubs if not h.is_planned_concept)
    if hubs:
        return [hubs[0]]
    return []


def _semaphore_for_loop(
    holder: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore],
) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = holder.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(2)
        holder[loop] = sem
    return sem


async def run_sample_proof(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore,
    project_id: str,
    req: SampleProofReq,
    *,
    semaphore_holder: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None,
) -> SampleProofResp:
    """Execute or return cached bounded :memory: DuckDB Z0->Z4 Sample-Row Proof trace."""
    clean_pid = validate_project_id_or_error(project_id)
    _, target_wave, ir_env, _ = resolve_wave_and_ir_envelope(
        project_service, clean_pid, wave_id=req.wave_id
    )
    if ir_env is None or not isinstance(ir_env.payload, dict):
        raise OpenDVError(
            f"Project '{clean_pid}' has no active certified Vault IR.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    ir = CertifiedVaultIR.model_validate(ir_env.payload)
    eff_wave_id = target_wave.wave_id if target_wave else (req.wave_id or "wave-001")
    freshness = compute_freshness_envelope(project_service, clean_pid, wave_id=eff_wave_id)
    focus_entities = _resolve_scope_focus(ir, req)

    _, loaded_profiles = await asyncio.to_thread(
        load_source_profiles_for_wave, project_service, clean_pid, wave_id=eff_wave_id
    )
    profiles: list[SourceProfile] = [p for p in loaded_profiles if p.tables]
    if not profiles:
        profiles = [
            SourceProfile.model_validate(a.payload)
            for a in list_all_project_artifacts(
                project_service,
                clean_pid,
                kind=ArtifactKind.SOURCE_PROFILE,
                is_active_only=True,
                include_payload=True,
            )
            if isinstance(a.payload, dict)
        ]

    source_rows: dict[str, list[dict[str, object]]] | None = None
    if req.sample_data_mode == "real_masked":
        raw_rows, _ = await asyncio.to_thread(
            load_cached_proving_samples,
            runtime_store,
            secret_store,
            clean_pid,
            profiles,
            proving_sample_rows=req.max_rows_per_table,
            real_row_proving=True,
        )
        if raw_rows:
            source_rows = {
                tid: list(rows[: req.max_rows_per_table])
                for tid, rows in sorted(raw_rows.items())
                if rows
            }

    samples_digest = sha256_jcs(source_rows) if source_rows else "none"
    cache_key = sha256_jcs(
        {
            "wave_id": eff_wave_id,
            "vault_ir_sha256": ir_env.content_sha256,
            "scope_type": req.scope_type,
            "scope_ids": focus_entities,
            "sample_data_mode": req.sample_data_mode,
            "max_rows_per_table": req.max_rows_per_table,
            "max_tables": req.max_tables,
            "scoped_proving_samples_digest": samples_digest,
        }
    )

    cached_json = await asyncio.to_thread(runtime_store.get_sample_proof, clean_pid, cache_key)
    if cached_json is not None:
        cached = SampleProofResp.model_validate_json(cached_json)
        return cached.model_copy(update={"freshness": freshness, "cache_status": "HIT"})

    if freshness.is_stale:
        badge_st: SampleProofResp = SampleProofResp(
            freshness=freshness,
            cache_status="STALE_CACHE_MISS",
            data_badge="SYNTHETIC_EDGE",
            badge_label="Stale Wave Replay Unavailable (Rebuild Vault to Re-Prove)",
            trace_id=f"sp-miss-{uuid.uuid4().hex[:8]}",
            included_tables=[],
            truncated_neighbors=[],
            tables=[],
            row_links=[],
            elapsed_ms=0,
        )
        return badge_st

    holder = semaphore_holder if semaphore_holder is not None else WeakKeyDictionary()
    sem = _semaphore_for_loop(holder)
    async with sem:
        exec_res = await asyncio.to_thread(
            run_entity_sample_proof,
            ir,
            profiles,
            focus_entities=focus_entities,
            source_rows_by_table=source_rows,
            sample_data_mode=req.sample_data_mode,
            max_rows_per_table=req.max_rows_per_table,
            max_tables=req.max_tables,
        )

    resp = SampleProofResp(
        freshness=freshness,
        cache_status="COMPUTED",
        data_badge=exec_res.data_badge,
        badge_label=exec_res.badge_label,
        trace_id=f"sp-{uuid.uuid4().hex[:10]}",
        included_tables=exec_res.included_tables,
        truncated_neighbors=exec_res.truncated_neighbors,
        tables=exec_res.tables,
        row_links=exec_res.row_links,
        elapsed_ms=exec_res.elapsed_ms,
    )
    await asyncio.to_thread(
        runtime_store.upsert_sample_proof,
        clean_pid,
        cache_key=cache_key,
        wave_id=eff_wave_id,
        vault_ir_sha256=ir_env.content_sha256,
        payload_json=resp.model_dump_json(),
    )
    return resp
