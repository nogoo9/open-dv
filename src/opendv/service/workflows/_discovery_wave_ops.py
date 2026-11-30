"""Shared Discovery wave-resolution, OCR receipt matching, and candidate merge helpers."""

from __future__ import annotations

import re
import urllib.parse
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.project import (
    EvolutionLockSpec,
    OntologyProposalSpec,
    OntologyWaiverSpec,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectView,
    WaveMutation,
    WavePinOp,
    WaveRecord,
)
from opendv.models.sources import DocumentMap, SourceSummary
from opendv.models.wire_dtos_discovery import OntologyCommitReq
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service._wave_doc_resolve import resolve_sealed_wave_pin, resolve_wave_from_view

_RFC3987_IRI_RE = re.compile(
    r"\A[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`\x00-\x1f\x7f-\x9f]+\Z"
)


_KIND_TO_PIN_ROLE: dict[ArtifactKind, str] = {
    ArtifactKind.SOURCE_PROFILE: "source_profile",
    ArtifactKind.DOCUMENT_MAP: "document_map",
    ArtifactKind.SOURCE_ATTACHMENT: "source_attachment",
    ArtifactKind.ONTOLOGY: "ontology",
    ArtifactKind.EVOLUTION_LOCK: "evolution_lock",
}


def filter_superseded_pins(
    pins: Sequence[WavePinOp],
    writes: Sequence[ArtifactWriteOp],
) -> list[WavePinOp]:
    """Drop inherited WavePinOps whose (role, source_id) or parent is superseded by writes."""
    if not pins or not writes:
        return list(pins)
    superseded: set[tuple[str, str | None]] = set()
    written_parents = {op.parent_rev_id for op in writes if op.parent_rev_id is not None}
    for op in writes:
        role = _KIND_TO_PIN_ROLE.get(op.kind)
        if role is None:
            continue
        policy = ARTIFACT_KIND_POLICIES[op.kind]
        source_id = op.key if policy.scope == "source" else None
        superseded.add((role, source_id))
    return [
        pin
        for pin in pins
        if pin.revision_id not in written_parents
        and (pin.role, pin.source_id) not in superseded
    ]


def resolve_wave_record(view: ProjectView, wave_id: str | None) -> WaveRecord | None:
    """Resolve wave_id against ProjectView.waves, raising 404 if unknown."""
    return resolve_wave_from_view(view, wave_id)


def resolve_governed_write_wave(
    project_service: ProjectService,
    view: ProjectView,
    *,
    requested_wave_id: str | None = None,
    allow_auto_open: bool = True,
) -> tuple[str, list[WaveMutation], list[WavePinOp]]:
    """Resolve target OPEN wave for governed Discovery writes or auto-open Wave N+1."""
    if requested_wave_id is not None:
        wave = resolve_wave_record(view, requested_wave_id)
        assert wave is not None
        if wave.status == "SEALED":
            raise OpenDVError(
                f"Wave '{requested_wave_id}' is SEALED and immutable.",
                error_code=ErrorCode.WAVE_SEALED,
                context={"wave_id": requested_wave_id},
            )
        return wave.wave_id, [], []

    if view.open_wave_id is not None:
        return view.open_wave_id, [], []

    opened = project_service.open_next_wave_if_needed(view, allow_auto_open=allow_auto_open)
    assert opened is not None
    wave_mut, inherited_pins = opened
    return wave_mut.wave_id, [wave_mut], inherited_pins


def open_and_commit_governed_wave(
    project_service: ProjectService,
    project_id: str,
    *,
    requested_wave_id: str | None = None,
    allow_auto_open: bool = True,
) -> tuple[ProjectView, str]:
    """Lock project, resolve or auto-open Wave N+1, commit if opened, and return (view, wave_id)."""
    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        eff_wave_id, wave_muts, pins = resolve_governed_write_wave(
            project_service,
            view,
            requested_wave_id=requested_wave_id,
            allow_auto_open=allow_auto_open,
        )
        if wave_muts or pins:
            project_service.commit_changeset(
                ProjectChangeSet(
                    project_id=project_id,
                    required_lease_epoch=view.lease_fence_epoch,
                    wave_mutations=wave_muts,
                    pin_revisions=pins,
                )
            )
            view = project_service.get_project_view(project_id)
        return view, eff_wave_id


def make_json_write_op(
    *,
    revision_id: str,
    kind: ArtifactKind,
    key: str,
    wave_id: str | None,
    payload: BaseModel | Mapping[str, Any],
    metadata: RevisionMetadata,
    parent_rev_id: str | None = None,
    run_id: str | None = None,
) -> ArtifactWriteOp:
    """Build a canonical JCS-hashed JSON ArtifactWriteOp."""
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload)
    policy = ARTIFACT_KIND_POLICIES[kind]
    return ArtifactWriteOp(
        revision_id=revision_id,
        kind=kind,
        key=key,
        wave_id=wave_id,
        run_id=run_id,
        parent_rev_id=parent_rev_id,
        content_sha256=sha256_jcs(data),
        payload=data,
        metadata=metadata,
        deactivate_prior_active=policy.mutability != "append_only",
    )


def active_evolution_locks_for_project(
    project_service: ProjectService,
    project_id: str,
) -> list[EvolutionLockSpec]:
    """Load all persisted EvolutionLockSpec revisions for project_id."""
    arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.EVOLUTION_LOCK,
        is_active_only=False,
        include_payload=True,
    )
    return [EvolutionLockSpec.model_validate(a.payload) for a in arts if a.payload is not None]


def load_active_ontology_from_service(
    project_service: ProjectService,
    project_id: str,
) -> tuple[ProjectView, str | None, GraphAOntology]:
    """Load ProjectView and active GraphAOntology (or empty 0.0.0 seed if unset)."""
    view = project_service.get_project_view(project_id)
    if view.active_ontology_rev_id is None:
        return (
            view,
            None,
            GraphAOntology(ontology_version="0.0.0", domain_namespace=view.domain_namespace),
        )
    env = project_service.get_artifact(project_id, revision_id=view.active_ontology_rev_id)
    return view, view.active_ontology_rev_id, GraphAOntology.model_validate(env.payload)


def load_doc_map_for_source(
    project_service: ProjectService,
    view: ProjectView,
    src: SourceSummary,
    *,
    wave_id: str | None = None,
) -> tuple[DocumentMap, str]:
    """Load DocumentMap and revision_id for src without failing on binary absence."""
    wave = resolve_wave_record(view, wave_id)
    if wave is not None and wave.status == "SEALED":
        dm_pin = resolve_sealed_wave_pin(
            project_service,
            view.project_id,
            wave.wave_id,
            role="document_map",
            source_id=src.source_id,
        )
        if dm_pin is None:
            raise OpenDVError(
                f"Source '{src.source_id}' does not have a DocumentMap.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        dm_env = project_service.get_artifact(view.project_id, revision_id=dm_pin.revision_id)
        dm = DocumentMap.model_validate(dm_env.payload)
        consent = sorted((wave.frozen_source_consent or {}).get(src.source_id, []))
        return dm.model_copy(update={"approved_scan_pages": consent}), dm_env.revision_id

    try:
        dm_env = project_service.get_artifact(
            view.project_id, kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )
    except OpenDVError as exc:
        if exc.error_code == ErrorCode.RESOURCE_NOT_FOUND:
            raise OpenDVError(
                f"Source '{src.source_id}' does not have a DocumentMap.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            ) from exc
        raise
    dm = DocumentMap.model_validate(dm_env.payload)
    consent = sorted(set(src.approved_scan_pages) | set(dm.approved_scan_pages))
    return dm.model_copy(update={"approved_scan_pages": consent}), dm_env.revision_id


def expected_attachment_sha256(
    project_service: ProjectService,
    view: ProjectView,
    source_id: str,
    *,
    wave_id: str | None = None,
) -> str | None:
    """Return pinned or active SOURCE_ATTACHMENT content_sha256 for source_id, if present."""
    wave = resolve_wave_record(view, wave_id)
    if wave is not None and wave.status == "SEALED":
        att_pin = resolve_sealed_wave_pin(
            project_service,
            view.project_id,
            wave.wave_id,
            role="source_attachment",
            source_id=source_id,
        )
        if att_pin is None:
            return None
        att_env = project_service.get_artifact(
            view.project_id, revision_id=att_pin.revision_id, include_payload=False
        )
        return att_env.content_sha256
    try:
        att_env = project_service.get_artifact(
            view.project_id,
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key=source_id,
            include_payload=False,
        )
        return att_env.content_sha256
    except OpenDVError as exc:
        if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
            raise
        return None


def _receipt_matches_context(
    art: ArtifactEnvelope,
    rcpt: OcrPageReceipt,
    *,
    source_id: str,
    dmap: DocumentMap | None,
    dmap_rev_id: str | None,
    expected_binary_sha256: str | None,
) -> bool:
    doc_ids = {source_id}
    if dmap is not None and dmap.doc_id:
        doc_ids.add(dmap.doc_id)
    if art.key not in doc_ids and rcpt.doc_id not in doc_ids:
        return False
    if (
        rcpt.source_binary_sha256
        and expected_binary_sha256 is not None
        and rcpt.source_binary_sha256 != expected_binary_sha256
    ):
        return False
    if (
        rcpt.document_map_rev_id
        and dmap_rev_id is not None
        and rcpt.document_map_rev_id != dmap_rev_id
    ):
        return False
    if (
        not rcpt.source_binary_sha256
        and not rcpt.document_map_rev_id
        and dmap is not None
    ):
        page_shas = {p.canonical_text_sha256 for p in dmap.pages if p.canonical_text_sha256}
        if page_shas and rcpt.content_sha256 not in page_shas:
            return False
    return True


def load_matched_ocr_receipts(
    project_service: ProjectService,
    project_id: str,
    *,
    source_id: str,
    dmap: DocumentMap | None = None,
    dmap_rev_id: str | None = None,
    expected_binary_sha256: str | None = None,
    wave_id: str | None = None,
) -> list[OcrPageReceipt]:
    """Load OcrPageReceipt rows matching binary digest, DocumentMap revision, and wave pins."""
    view = project_service.get_project_view(project_id)
    wave = resolve_wave_record(view, wave_id)
    pinned_ids: set[str] | None = None
    if wave is not None and wave.status == "SEALED":
        pins = project_service.list_wave_pins(project_id, wave.wave_id)
        pinned_ids = {
            p.revision_id
            for p in pins
            if p.role == "ocr_receipt" and (p.source_id is None or p.source_id == source_id)
        }
        if not pinned_ids:
            return []

    arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.OCR_RECEIPT,
        include_payload=True,
    )
    out: list[OcrPageReceipt] = []
    for art in arts:
        if art.payload is None:
            continue
        if pinned_ids is not None:
            if art.revision_id not in pinned_ids:
                continue
        elif wave_id is not None and art.wave_id not in (None, wave_id):
            continue
        rcpt = OcrPageReceipt.model_validate(art.payload)
        if _receipt_matches_context(
            art,
            rcpt,
            source_id=source_id,
            dmap=dmap,
            dmap_rev_id=dmap_rev_id,
            expected_binary_sha256=expected_binary_sha256,
        ):
            out.append(rcpt)
    return out


def safe_staged_uri(raw_uri: str, namespace: str, candidate_id: str) -> str:
    """Validate an IRI or fall back to a project-scoped URN for a staged candidate."""
    cleaned = raw_uri.strip()
    if cleaned and _RFC3987_IRI_RE.match(cleaned):
        parts = urllib.parse.urlsplit(cleaned)
        if parts.scheme.lower() not in ("http", "https") or parts.netloc:
            return cleaned
    return f"urn:{namespace}:{urllib.parse.quote(candidate_id, safe='')}"


def dedupe_models[M: BaseModel](existing: list[M], extra: list[M]) -> list[M]:
    """Deduplicate Pydantic model lists preserving original order."""
    seen = {x.model_dump_json() for x in existing}
    merged = list(existing)
    for item in extra:
        key = item.model_dump_json()
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def merge_staged_candidates(
    project_service: ProjectService,
    project_id: str,
    ont: GraphAOntology,
) -> GraphAOntology:
    """Merge non-promoted active STAGED_CANDIDATE artifacts onto ont for export."""
    revs = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.STAGED_CANDIDATE,
        is_active_only=True,
        include_payload=True,
    )
    if not revs:
        return ont
    concepts = list(ont.concepts)
    by_uri = {c.concept_uri: idx for idx, c in enumerate(concepts)}
    for art in revs:
        if art.payload is None:
            continue
        cand = StagedCandidateSpec.model_validate(art.payload)
        if cand.status == "PROMOTED":
            continue
        uri = safe_staged_uri(cand.concept_uri, ont.domain_namespace, cand.candidate_id)
        if uri in by_uri:
            idx = by_uri[uri]
            cur = concepts[idx]
            syns = list(cur.synonyms)
            if cand.concept_name != cur.concept_name and cand.concept_name not in syns:
                syns.append(cand.concept_name)
            concepts[idx] = cur.model_copy(
                update={
                    "synonyms": syns,
                    "table_bindings": dedupe_models(cur.table_bindings, cand.table_bindings),
                    "source_citations": dedupe_models(cur.source_citations, cand.source_citations),
                    "mcp_evidence": dedupe_models(cur.mcp_evidence, cand.mcp_evidence),
                }
            )
        else:
            by_uri[uri] = len(concepts)
            concepts.append(
                CanonicalBusinessConcept(
                    concept_uri=uri,
                    concept_name=cand.concept_name,
                    description=cand.rationale or f"Staged ({cand.status}, {cand.grounding_path})",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    governance_tags=[f"staged:{cand.status.lower()}"],
                    table_bindings=list(cand.table_bindings),
                    source_citations=list(cand.source_citations),
                    mcp_evidence=list(cand.mcp_evidence),
                )
            )
    return ont.model_copy(update={"concepts": concepts})


def build_ontology_commit_writes(
    project_service: ProjectService,
    *,
    project_id: str,
    req: OntologyCommitReq,
    committed_ont: GraphAOntology,
    rev_id: str,
    ont_key: str,
    active_rev: str | None,
    target_wave_id: str,
    now_iso: str,
    waiver_signed: bool,
    waiver_rationale: str | None,
    ungrounded_uris: list[str],
) -> list[ArtifactWriteOp]:
    """Assemble waivers, ontology revision, and proposal/candidate promotions for commit."""
    writes: list[ArtifactWriteOp] = []
    if waiver_signed and ungrounded_uris and waiver_rationale is not None:
        concept_uris = ",".join(ungrounded_uris)
        digest = sha256_jcs(
            {
                "project_id": project_id,
                "rev_id": rev_id,
                "rule_id": "ONT-GROUNDING",
                "concept_uri": concept_uris,
                "rationale": waiver_rationale.strip(),
            }
        )[:8]
        waiver_id = f"ONTW-{digest}"
        waiver = OntologyWaiverSpec(
            waiver_id=waiver_id,
            rule_id="ONT-GROUNDING",
            concept_uri=concept_uris,
            rationale=waiver_rationale,
            created_at=now_iso,
        )
        writes.append(
            make_json_write_op(
                revision_id=f"ontw-{waiver_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.ONTOLOGY_WAIVER,
                key=waiver_id,
                wave_id=target_wave_id,
                parent_rev_id=active_rev,
                payload=waiver,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=waiver_rationale,
                    base_revision_id=active_rev,
                    is_waiver_signed=True,
                    waiver_rationale=waiver_rationale,
                ),
            )
        )

    for idx, waiver_spec in enumerate(req.ont_ap_waivers):
        ap_digest = sha256_jcs(
            {
                "project_id": project_id,
                "rev_id": rev_id,
                "index": idx,
                "rule_id": waiver_spec.rule_id,
                "concept_uri": waiver_spec.concept_uri,
                "rationale": waiver_spec.rationale.strip(),
            }
        )[:8]
        ap_waiver_id = f"ONTW-{ap_digest}"
        stamped_waiver = waiver_spec.model_copy(
            update={"waiver_id": ap_waiver_id, "created_at": now_iso}
        )
        writes.append(
            make_json_write_op(
                revision_id=f"ontw-{ap_waiver_id}-{uuid.uuid4().hex[:6]}",
                kind=ArtifactKind.ONTOLOGY_WAIVER,
                key=ap_waiver_id,
                wave_id=target_wave_id,
                parent_rev_id=active_rev,
                payload=stamped_waiver,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=stamped_waiver.rationale,
                    base_revision_id=active_rev,
                    is_waiver_signed=True,
                    waiver_rationale=stamped_waiver.rationale,
                ),
            )
        )

    writes.append(
        make_json_write_op(
            revision_id=rev_id,
            kind=ArtifactKind.ONTOLOGY,
            key=ont_key,
            wave_id=target_wave_id,
            parent_rev_id=active_rev,
            payload=committed_ont,
            metadata=RevisionMetadata(
                actor="human",
                reason=req.rationale,
                base_revision_id=active_rev,
                is_waiver_signed=waiver_signed,
                waiver_rationale=waiver_rationale,
            ),
        )
    )

    committed_set = set(req.committed_proposal_ids)
    dismissed_set = set(req.dismissed_proposal_ids)
    if committed_set or dismissed_set:
        for row in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.ONTOLOGY_PROPOSAL,
            is_active_only=True,
            include_payload=True,
        ):
            if row.payload is None:
                continue
            prop = OntologyProposalSpec.model_validate(row.payload)
            next_status: Literal["COMMITTED", "DISMISSED"] | None = None
            if prop.proposal_id in committed_set:
                next_status = "COMMITTED"
            elif prop.proposal_id in dismissed_set:
                next_status = "DISMISSED"
            if next_status is not None and prop.status != next_status:
                writes.append(
                    make_json_write_op(
                        revision_id=f"prop-{prop.proposal_id}-{next_status.lower()}-{uuid.uuid4().hex[:4]}",
                        kind=ArtifactKind.ONTOLOGY_PROPOSAL,
                        key=prop.proposal_id,
                        wave_id=target_wave_id,
                        parent_rev_id=row.revision_id,
                        payload=prop.model_copy(update={"status": next_status}),
                        metadata=RevisionMetadata(
                            actor="human",
                            reason=f"Steward commit {rev_id}: {next_status}",
                            base_revision_id=active_rev,
                        ),
                    )
                )
        for row in list_all_project_artifacts(
            project_service,
            project_id,
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=True,
            include_payload=True,
        ):
            if row.payload is None:
                continue
            cand = StagedCandidateSpec.model_validate(row.payload)
            if cand.candidate_id in committed_set and cand.status != "PROMOTED":
                writes.append(
                    make_json_write_op(
                        revision_id=f"cand-{cand.candidate_id}-promoted-{uuid.uuid4().hex[:4]}",
                        kind=ArtifactKind.STAGED_CANDIDATE,
                        key=cand.candidate_id,
                        wave_id=target_wave_id,
                        parent_rev_id=row.revision_id,
                        payload=cand.model_copy(update={"status": "PROMOTED"}),
                        metadata=RevisionMetadata(
                            actor="human",
                            reason=f"Steward commit {rev_id}: PROMOTED",
                            base_revision_id=active_rev,
                        ),
                    )
                )
    return writes
