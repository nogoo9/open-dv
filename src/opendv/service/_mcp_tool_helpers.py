"""Extracted pure helpers and snapshot cache DTO for Step-4 JobMcpBroker tools."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import GroundingResponse
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.project import ConceptMemorySpec, EvolutionLockSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_discovery import ScoutDigest
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import latest_artifact_payload, list_all_project_artifacts
from opendv.service.workflows._ontology_grounding import GROUNDING_MIN_CONFIDENCE

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext
    from opendv.service.workflows._grounding_projection import GroundingProjectionResult

_REDACTED_LEAK_RE = re.compile(r"(?:<MASKED_PII>|\[REDACTED_)")


@dataclass(frozen=True, slots=True)
class CachedGroundingSnapshot:
    """Cached Phase-B post-pin grounding snapshot shared with MCP tools."""

    response: GroundingResponse
    receipts_by_id: dict[str, GroundingReceipt]
    projection: GroundingProjectionResult


def compute_overlay_sha256(
    existing_ont: GraphAOntology,
    mem_specs: Sequence[ConceptMemorySpec],
    steward_answers: Mapping[str, str] | Sequence[str] | None,
    discovery_mode: str,
) -> str:
    """Return deterministic RFC 8785 JCS digest over overlay inputs."""
    norm_answers: Any
    if isinstance(steward_answers, Mapping):
        norm_answers = [[str(k), str(v)] for k, v in sorted(steward_answers.items())]
    elif steward_answers is not None:
        norm_answers = [str(v) for v in steward_answers]
    else:
        norm_answers = None
    payload = {
        "ontology_sha256": sha256_jcs(existing_ont),
        "concept_memory": [m.model_dump(mode="json") for m in mem_specs],
        "steward_answers": norm_answers,
        "discovery_mode": discovery_mode,
    }
    return sha256_jcs(payload)


def _latest_rev_payload(
    project_service: ProjectService, project_id: str, kind: ArtifactKind
) -> dict[str, Any] | None:
    return latest_artifact_payload(project_service, project_id, kind)


def _norm_slug(name: str) -> str:
    low = name.strip().lower()
    for prefix in ("hub_", "lnk_", "t_lnk_", "sal_", "hal_", "sat_", "mas_", "esat_", "ref_"):
        if low.startswith(prefix):
            low = low[len(prefix) :]
            break
    if low.endswith("_canonical"):
        low = low[: -len("_canonical")]
    return re.sub(r"[^a-z0-9]+", "", low)


def _locked_hub_names(project_service: ProjectService, project_id: str) -> set[str]:
    raw_lock = _latest_rev_payload(project_service, project_id, ArtifactKind.EVOLUTION_LOCK)
    if not raw_lock:
        return set()
    locks = EvolutionLockSpec.model_validate(raw_lock)
    return {_norm_slug(name) for name in locks.locked_hub_bks}


def _locked_link_names(project_service: ProjectService, project_id: str) -> set[str]:
    raw_lock = _latest_rev_payload(project_service, project_id, ArtifactKind.EVOLUTION_LOCK)
    if not raw_lock:
        return set()
    locks = EvolutionLockSpec.model_validate(raw_lock)
    return set(locks.locked_links.keys())


def _slug_key(prefix: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_")[:28] or "concept"
    sha8 = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{slug}-{sha8}"


def _check_quote_no_leaks(text: str, *, context: str) -> None:
    if _REDACTED_LEAK_RE.search(text):
        raise OpenDVError(
            f"Redacted placeholder leaked in {context}.",
            error_code=ErrorCode.REDACTED_PLACEHOLDER_LEAK,
        )


def _derive_grounding_path(op: Any) -> Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"]:
    mappings = list(getattr(op, "external_mappings", ()) or ())
    single = getattr(op, "mapping", None)
    if single is not None:
        mappings.append(single)
    qualifying = [m for m in mappings if m.confidence >= GROUNDING_MIN_CONFIDENCE]
    if any(m.mapping_type == "skos:exactMatch" for m in qualifying):
        return "PATH_A1"
    if any(m.mapping_type == "skos:closeMatch" for m in qualifying):
        return "PATH_A2"
    if (
        getattr(op, "table_bindings", None)
        or getattr(op, "source_citations", None)
        or getattr(op, "mcp_evidence", None)
        or getattr(op, "op_type", "") in ("AddTableBinding", "AddSourceCitation", "AddMcpEvidence")
    ):
        return "PATH_B1"
    return "PATH_B2"


def load_grounding_receipts_index(
    project_service: ProjectService, project_id: str
) -> dict[str, GroundingReceipt]:
    """Load persisted GroundingReceipt artifacts indexed by receipt_id."""
    out: dict[str, GroundingReceipt] = {}
    for env in list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.GROUNDING_RECEIPT,
        is_active_only=False,
        include_payload=True,
    ):
        if env.payload is None:
            continue
        rcpt = GroundingReceipt.model_validate(env.payload)
        out[rcpt.receipt_id] = rcpt
    return out


def reconcile_op_grounding_receipts(
    op: Any,
    receipts_by_id: Mapping[str, GroundingReceipt],
    *,
    run_id: str,
) -> Any:
    """Validate and canonicalize ExternalMapping fields from server-minted GroundingReceipts."""

    def _fix_mapping(m: Any) -> Any:
        rid = getattr(m, "grounding_receipt_id", None)
        if not rid:
            return m
        rcpt = receipts_by_id.get(rid)
        if (
            rcpt is None
            or rcpt.provenance != "server_verified"
            or rcpt.mapping_type == "skos:relatedMatch"
            or rcpt.standard_uri != m.standard_uri
        ):
            raise OpenDVError(
                f"Invalid or mismatched grounding_receipt_id '{rid}' for '{m.standard_uri}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                run_id=run_id,
            )
        return m.model_copy(
            update={
                "reference_pack_id": rcpt.reference_pack_id,
                "reference_pack_sha256": rcpt.reference_pack_sha256,
                "confidence": rcpt.confidence,
                "mapping_type": rcpt.mapping_type,
            }
        )

    if op.op_type == "AddConcept" and op.external_mappings:
        return op.model_copy(
            update={"external_mappings": [_fix_mapping(m) for m in op.external_mappings]}
        )
    if op.op_type == "AddExternalMapping":
        return op.model_copy(update={"mapping": _fix_mapping(op.mapping)})
    return op


async def coord_dispatch_scout(
    ctx: BrokerToolContext,
    scout_kind: Literal["table_cluster", "page_range"],
    target_ids: Sequence[str],
) -> list[ScoutDigest]:
    """Dispatch isolated Step 4 scouts via ScoutToolDispatcher with drain tracking."""
    hc = ctx.coord()
    if hc.hold_requested:
        raise OpenDVError(
            "Cannot dispatch scouts after HOLD_REQUESTED.",
            error_code=ErrorCode.HOLD_CHECKPOINTED,
            run_id=ctx.run_id,
        )
    ctx.budget_tracker.check_and_consume(
        {"scout_kind": scout_kind, "target_ids": list(target_ids)},
        tool_name="dispatch_scout",
    )
    if ctx.scout_dispatcher is None:
        raise OpenDVError(
            "ScoutToolDispatcher is not configured on JobMcpBroker.",
            error_code=ErrorCode.AGENT_NOT_CONFIGURED,
            run_id=ctx.run_id,
        )
    hc.emit(
        "TOOL_CALL",
        {"tool_name": "dispatch_scout", "args_redacted": f"{scout_kind}:{list(target_ids)}"},
    )
    hc.begin_scout()
    try:
        digests = await ctx.scout_dispatcher.dispatch_scout(
            scout_kind, target_ids, run_id=ctx.run_id
        )
    finally:
        hc.end_scout()

    dumped = [d.model_dump(mode="json") for d in digests]
    ctx.budget_tracker.check_payload_size(dumped, label="dispatch_scout result")
    hc.emit(
        "TOOL_RESULT",
        {"tool_name": "dispatch_scout", "ok": True, "summary": f"{len(digests)} digests"},
    )
    return digests


__all__ = [
    "CachedGroundingSnapshot",
    "_check_quote_no_leaks",
    "_derive_grounding_path",
    "_latest_rev_payload",
    "_locked_hub_names",
    "_locked_link_names",
    "_norm_slug",
    "_slug_key",
    "compute_overlay_sha256",
    "coord_dispatch_scout",
    "load_grounding_receipts_index",
    "reconcile_op_grounding_receipts",
]
