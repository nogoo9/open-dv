"""Active ONTOLOGY_WAIVER loader and Gate-3 batch guard for Step-4 MCP staging."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.enrichment import ContradictionProvenance
from opendv.models.errors import ErrorCode
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.project import (
    EvolutionLockSpec,
    OntologyWaiverSpec,
    ReviewFlagKind,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import SourceProfile
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service._mcp_receipt_helpers import build_delta_candidate_spec
from opendv.service.workflows._doc_contradictions import detect_prose_schema_contradictions
from opendv.service.workflows._doc_enrichment_verify import (
    check_enrichment_lock_collision,
    classify_delta_risk,
)
from opendv.verifier._v6b_ontology_ap import lint_local_op_antipatterns

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext


def load_active_ontology_waivers(ps: ProjectService, pid: str) -> list[OntologyWaiverSpec]:
    """Load active OntologyWaiverSpec artifacts persisted in a project."""
    waivers: list[OntologyWaiverSpec] = []
    for env in list_all_project_artifacts(
        ps, pid, kind=ArtifactKind.ONTOLOGY_WAIVER, is_active_only=True, include_payload=True
    ):
        raw = env.payload
        if isinstance(raw, dict):
            waivers.append(OntologyWaiverSpec.model_validate(raw))
    return waivers


def stage_prepared_batch_with_gate3(
    ctx: BrokerToolContext,
    prepared: Sequence[tuple[OntologyDelta, str, str | None, list[ReviewFlagKind]]],
    batch_paths: Sequence[Any],
    *,
    eff_ont: GraphAOntology,
    uri_to_name: Mapping[str, str],
    locks: Sequence[EvolutionLockSpec],
    diags_out: list[VerifierDiagnostic],
    origin: str | None,
    proj_tag: str,
    run_tag: str,
) -> tuple[
    list[tuple[str, str, StagedCandidateSpec, RevisionMetadata]],
    list[tuple[OntologyDelta, StagedCandidateSpec, str, str | None]],
    int,
    int,
    int,
]:
    """Run Gate-3 local ONT-AP + prose-schema contradictions and build StagedCandidateSpecs."""
    ps, pid = ctx.project_service, ctx.project_id
    waivers = load_active_ontology_waivers(ps, pid) if prepared else []
    table_profiles = [tp for _, tp in ctx.table_profiles_by_id.values()]
    eff_profiles = (
        [
            SourceProfile(
                source_id="src-ctx",
                schema_fingerprint="0" * 64,
                table_count=len(table_profiles),
                tables=table_profiles,
            )
        ]
        if table_profiles
        else []
    )
    c_prov_map, c_rejected = (
        detect_prose_schema_contradictions(
            [p[0] for p in prepared],
            eff_ont,
            eff_profiles,
            locks=locks,
            ontology_waivers=waivers,
            prose_origin=False,
        )
        if prepared
        else ({}, [])
    )
    c_rejected_set = set(c_rejected)
    g3_uris: set[str] = set()
    if origin != "grounded_projection" and prepared:
        ap_diags = lint_local_op_antipatterns(
            [p[0] for p in prepared],
            eff_ontology=eff_ont,
            table_profiles=table_profiles,
            ontology_waivers=waivers,
        )
        diags_out.extend(ap_diags)
        g3_uris = {d.concept_uri for d in ap_diags if d.concept_uri}

    staged_records: list[tuple[str, str, StagedCandidateSpec, RevisionMetadata]] = []
    pending_q: list[tuple[OntologyDelta, StagedCandidateSpec, str, str | None]] = []
    d_low = d_high = d_lock = 0
    for idx, ((op, _tname, turi, r_flags), gpath) in enumerate(
        zip(prepared, batch_paths, strict=True)
    ):
        if idx in c_rejected_set:
            for ch in c_prov_map.get(idx, ()):
                diags_out.append(
                    VerifierDiagnostic(
                        gate="V6b",
                        rule_id=ch.check_id,
                        severity="ERROR",
                        entity_name=ch.column_name or ch.table_id,
                        concept_uri=turi,
                        message=f"{ErrorCode.ONT_EVO_CONTRACT_VIOLATION.value}: {ch.schema_fact}",
                        waivable=False,
                    )
                )
            continue
        tier = classify_delta_risk(op, eff_ont, actor="agent")
        g3_hit = bool(turi and turi in g3_uris)
        c_hits: list[ContradictionProvenance] = c_prov_map.get(idx, [])
        if g3_hit or c_hits:
            tier = "HIGH_STRUCTURAL"
        flags_out = list(r_flags)
        if c_hits and "PROSE_SCHEMA_CONTRADICTION" not in flags_out:
            flags_out.append("PROSE_SCHEMA_CONTRADICTION")
        adv = check_enrichment_lock_collision(op, eff_ont, locks)
        d_lock += int(adv is not None)
        d_low += int(tier == "LOW_DESCRIPTIVE")
        d_high += int(tier != "LOW_DESCRIPTIVE")
        raw_spec = build_delta_candidate_spec(
            ctx,
            op,
            eff_ont=eff_ont,
            uri_to_name=uri_to_name,
            risk_tier=tier,
            origin=origin,
            run_tag=run_tag,
        )
        spec = raw_spec.model_copy(
            update={
                "grounding_path": gpath,
                "review_flags": flags_out,
                "contradictions": c_hits,
                "requires_confirmation": raw_spec.requires_confirmation or g3_hit or bool(c_hits),
            }
        )
        pending_q.append((op, spec, tier, adv))
        reason = f"{origin}:{op.op_type}" if origin else op.op_type
        staged_records.append(
            (
                f"rev-{proj_tag}-{spec.candidate_id}",
                spec.candidate_id,
                spec,
                RevisionMetadata(actor="agent", reason=reason),
            )
        )
    return staged_records, pending_q, d_low, d_high, d_lock


def accumulate_verification_metrics(
    prev: Mapping[str, int] | None, cur: Mapping[str, int]
) -> dict[str, int]:
    """Accumulate EnrichmentVerificationMetrics counters across multiple propose batches."""
    out = {k: max(0, int(v)) for k, v in (prev or {}).items()}
    for k, v in cur.items():
        out[k] = out.get(k, 0) + max(0, int(v))
    return out


def build_mcp_hold_resume_payload(
    ctx: BrokerToolContext, q_ids: Sequence[str]
) -> dict[str, Any]:
    """Assemble hold resume_payload preserving steward_answers, metrics scalars & browse count."""
    prior = dict(ctx.prior_resume_payload or {})
    merged: dict[str, Any] = {
        **prior,
        "phase": "S4-HOLD",
        "pending_question_ids": list(q_ids),
        "discovery_mode": ctx.discovery_mode,
        "steward_control": ctx.steward_control,
        "doc_browse_calls_used": max(0, int(ctx.doc_browse_calls_used)),
    }
    merged.pop("draft_sha256", None)
    merged.pop("steward_answers_map", None)
    if ctx.wave_id:
        merged["wave_id"] = ctx.wave_id
    for k, v in (ctx.step4_metrics_scalars or {}).items():
        if isinstance(v, int) and not isinstance(v, bool):
            merged[k] = max(0, v)
    ans: dict[str, str] = {}
    if (
        isinstance(raw_j := prior.get("steward_answers_json"), str)
        and raw_j.strip().startswith("{")
    ):
        try:
            decoded = json.loads(raw_j)
            if isinstance(decoded, Mapping):
                ans.update({str(k): str(v) for k, v in decoded.items()})
        except json.JSONDecodeError:
            pass
    if isinstance(ctx.steward_answers, Mapping):
        ans.update({str(k): str(v) for k, v in ctx.steward_answers.items()})
    if ans:
        merged["steward_answers_json"] = json.dumps(ans, sort_keys=True)
        merged["steward_answers"] = [f"{k}={v}" for k, v in sorted(ans.items())]
    return merged


__all__ = [
    "accumulate_verification_metrics",
    "build_mcp_hold_resume_payload",
    "load_active_ontology_waivers",
    "stage_prepared_batch_with_gate3",
]
