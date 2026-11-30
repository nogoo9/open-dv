"""Atomic FIBO Pack v2 repin compiler and ProjectService changeset committer."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from decimal import Decimal

from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import (
    FiboReferenceOntologyLoader,
)
from opendv.models.events import AuditLogRecord, GroundingReceipt
from opendv.models.grounding import FiboDriftItem
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import (
    OntologyDelta,
    RepinExternalMapping,
    UpdateAttributeMetadata,
    UpdateEnumerationMetadata,
    UpdateRelationshipMetadata,
)
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts, load_source_profiles_for_wave
from opendv.service.workflows._discovery_wave_ops import (
    active_evolution_locks_for_project,
    filter_superseded_pins,
    make_json_write_op,
    resolve_governed_write_wave,
)
from opendv.service.workflows._ontology_grounding import compute_bump_spec
from opendv.service.workflows._receipt_verification import (
    build_doc_maps_by_id,
    collect_active_glossary_digests,
)


def apply_fibo_repin(
    project_service: ProjectService,
    project_id: str,
    active_rev_id: str,
    ontology: GraphAOntology,
    loader: FiboReferenceOntologyLoader,
    items: Sequence[FiboDriftItem],
    *,
    plan_fn: Callable[..., tuple[GroundingReceipt | None, Decimal, str | None]],
    wave_id: str | None = None,
) -> int:
    """Compile and commit live 36-op repin deltas for deprecated_with_replacement FIBO items."""
    preflight_view = project_service.get_project_view(project_id)
    resolve_governed_write_wave(
        project_service, preflight_view, requested_wave_id=wave_id, allow_auto_open=True
    )
    _, profs = load_source_profiles_for_wave(project_service, project_id, wave_id=wave_id)
    fps = {t.table_id: p.schema_fingerprint for p in profs for t in p.tables}
    receipt_arts = list_all_project_artifacts(
        project_service,
        project_id,
        kind=ArtifactKind.GROUNDING_RECEIPT,
        include_payload=True,
    )
    rcpts: dict[str, GroundingReceipt] = {
        r.receipt_id: r
        for row in receipt_arts
        if row.payload is not None and (r := GroundingReceipt.model_validate(row.payload))
    }
    doc_maps_by_id, _ = build_doc_maps_by_id(project_service, project_id)
    active_glossary_digests = collect_active_glossary_digests(
        project_service, project_id, include_historical=False
    )
    fibo_src = FiboKnowledgeSource(loader=loader, verify_integrity=loader.integrity_verified)
    c_map = {c.concept_uri: c for c in ontology.concepts}
    deltas: list[OntologyDelta] = []
    fresh_receipts: list[GroundingReceipt] = []

    for it in items:
        if it.tier != "deprecated_with_replacement" or it.replacement_uri is None:
            continue
        repl = it.replacement_uri
        rat = f"FIBO repin {it.old_standard_uri} -> {repl}"
        if it.target_kind == "concept":
            c = c_map.get(it.target_id)
            ou = it.old_standard_uri
            pm = next((m for m in c.external_mappings if m.standard_uri == ou), None) if c else None
            if c is None or pm is None:
                continue
            lex = max(
                (fibo_src.score(t, repl) for t in [c.concept_name, *c.synonyms] if t.strip()),
                default=Decimal("0.0000"),
            )
            fresh, _cf, nrid = plan_fn(
                concept=c,
                prior_mapping=pm,
                replacement_uri=repl,
                new_pack_id=loader.pack_id,
                new_pack_sha256=loader.pack_sha256,
                lexical_score=lex,
                receipts_by_id=rcpts,
                table_fingerprints=fps,
                doc_maps_by_id=doc_maps_by_id,
            )
            if fresh is not None:
                fresh_receipts.append(fresh)
                rcpts[fresh.receipt_id] = fresh
            deltas.append(
                RepinExternalMapping(
                    concept_uri=c.concept_uri,
                    standard_uri=repl,
                    reference_pack_id=loader.pack_id,
                    reference_pack_sha256=loader.pack_sha256,
                    mapping_type=pm.mapping_type,
                    replaced_standard_uri=it.old_standard_uri,
                    grounding_receipt_id=nrid,
                    rationale=rat,
                )
            )
        elif it.target_kind == "attribute" and "::" in it.target_id:
            cu, an = it.target_id.rsplit("::", 1)
            deltas.append(
                UpdateAttributeMetadata(
                    concept_uri=cu, attribute_name=an, standard_property_uri=repl, rationale=rat
                )
            )
        elif it.target_kind == "relationship":
            deltas.append(
                UpdateRelationshipMetadata(
                    relationship_uri=it.target_id, standard_property_uri=repl, rationale=rat
                )
            )
        elif it.target_kind == "enumeration":
            deltas.append(
                UpdateEnumerationMetadata(
                    enum_uri=it.target_id, standard_uri=repl, rationale=rat
                )
            )

    if not deltas:
        return 0

    from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas

    locks = active_evolution_locks_for_project(project_service, project_id)
    upd = compile_and_apply_deltas(
        ontology,
        deltas,
        actor="human",
        locks=locks,
        matcher=fibo_src,
        receipts_by_id=rcpts,
        profiles=profs,
        doc_maps_by_id=doc_maps_by_id,
        active_glossary_digests=active_glossary_digests,
    )
    b = compute_bump_spec(ontology, upd)
    fver = b.next_version if b.bump_kind != "NONE" else ontology.ontology_version
    rid = f"ont-{fver}-{uuid.uuid4().hex[:8]}"
    updated_ont = upd.model_copy(update={"ontology_version": fver})
    ont_env = project_service.get_artifact(
        project_id, revision_id=active_rev_id, include_payload=False
    )
    ont_key = ont_env.key

    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        target_wave_id, wave_muts, pins = resolve_governed_write_wave(
            project_service,
            view,
            requested_wave_id=wave_id,
            allow_auto_open=True,
        )
        writes: list[ArtifactWriteOp] = [
            make_json_write_op(
                revision_id=rcpt.receipt_id,
                kind=ArtifactKind.GROUNDING_RECEIPT,
                key=rcpt.receipt_id,
                wave_id=target_wave_id,
                payload=rcpt,
                metadata=RevisionMetadata(actor="system", reason="FIBO repin grounding receipt"),
            )
            for rcpt in fresh_receipts
        ]
        writes.append(
            make_json_write_op(
                revision_id=rid,
                kind=ArtifactKind.ONTOLOGY,
                key=ont_key,
                wave_id=target_wave_id,
                parent_rev_id=active_rev_id,
                payload=updated_ont,
                metadata=RevisionMetadata(
                    actor="human",
                    reason=f"FIBO repin ({len(deltas)})",
                    base_revision_id=active_rev_id,
                ),
            )
        )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                expected_revisions={f"{ArtifactKind.ONTOLOGY}:{ont_key}": active_rev_id},
                wave_mutations=wave_muts,
                pin_revisions=filter_superseded_pins(pins, writes),
                artifact_writes=writes,
            ),
            audit_records=[
                AuditLogRecord(
                    event_type="FIBO_REPIN_COMMITTED",
                    actor="human",
                    step="step5",
                    summary=f"Applied {len(deltas)} FIBO repin delta(s) into '{rid}'.",
                    details={"revision_id": rid, "delta_count": len(deltas)},
                )
            ],
        )
    return len(deltas)
