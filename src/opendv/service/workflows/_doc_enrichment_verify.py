"""Layer-4 Gate V4 verification, server-side risk tiering, and lock checks for enrichments."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Literal

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import ParsedDocumentIR
from opendv.models.enrichment import (
    ContradictionProvenance,
    EnrichmentDeltaBatch,
    EnrichmentProjectionResult,
    EnrichmentProposedOp,
    EnrichmentRiskTier,
    EnrichmentVerificationMetrics,
    RejectedEnrichmentClaim,
    RetrievedDocumentBlock,
    StewardControlLevel,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import (
    OntologyDelta,
    is_agent_op_permitted,
)
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.sources import DocumentMap, SourceProfile, TableProfile
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.service.workflows._discovery_run_ctx import build_eff_ont_and_attrs
from opendv.service.workflows._doc_contradictions import detect_prose_schema_contradictions
from opendv.service.workflows._doc_enrichment_verify_helpers import (
    _apply_inline_resolutions,
    _fix_hint,
    _target_pointer,
    check_op_no_leaks,
    snap_citation_ref,
)
from opendv.service.workflows._ontology_deltas import is_attribute_sat_locked
from opendv.service.workflows._ontology_grounding import (
    _inline_citations,
    is_auto_generated_description,
    map_op_citations,
)
from opendv.service.workflows._ontology_human_ops import (
    is_concept_locked,
    locked_hub_keys,
    locked_link_keys,
)
from opendv.verifier._citation_verify import verify_and_resolve_citation
from opendv.verifier._v6b_ontology_ap import lint_local_op_antipatterns

_ATTR_STRUCTURAL_FIELDS = (
    "logical_type",
    "sql_type_hint",
    "nullable",
    "is_business_key",
    "pii_category",
    "enum_uri",
    "standard_property_uri",
)
_REL_STRUCTURAL_FIELDS = (
    "grain_semantics",
    "standard_property_uri",
    "role_uri",
    "played_by_uri",
)


def classify_delta_risk(
    op: OntologyDelta,
    ontology: GraphAOntology,
    *,
    actor: Literal["agent", "human"] = "agent",
) -> EnrichmentRiskTier:
    """Classify an OntologyDelta deterministically on the server, ignoring LLM self-labels."""
    concepts = {c.concept_uri: c for c in ontology.concepts}
    rels = {r.relationship_uri: r for r in ontology.relationships}

    if op.op_type == "UpdateAttributeMetadata":
        c = concepts.get(op.concept_uri)
        attr = next((a for a in c.attributes if a.name == op.attribute_name), None) if c else None
        if actor == "agent" and op.is_pii is False and (attr is None or attr.is_pii):
            raise OpenDVError(
                f"Agent cannot downgrade is_pii=False on '{op.concept_uri}.{op.attribute_name}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        if op.is_pii is not None:
            return "HIGH_STRUCTURAL"
        if any(getattr(op, fld) is not None for fld in _ATTR_STRUCTURAL_FIELDS):
            return "HIGH_STRUCTURAL"
        if (
            op.description is not None
            and attr is not None
            and not is_auto_generated_description(attr.name, attr.description or "")
            and op.description.strip() != (attr.description or "").strip()
        ):
            return "HIGH_STRUCTURAL"
        return "LOW_DESCRIPTIVE"

    if op.op_type == "UpdateRelationshipMetadata":
        if any(getattr(op, fld) is not None for fld in _REL_STRUCTURAL_FIELDS):
            return "HIGH_STRUCTURAL"
        rel = rels.get(op.relationship_uri)
        if (
            op.description is not None
            and rel is not None
            and not is_auto_generated_description(rel.relationship_name, rel.description)
            and op.description.strip() != rel.description.strip()
        ):
            return "HIGH_STRUCTURAL"
        return "LOW_DESCRIPTIVE"

    if op.op_type == "SetDescription":
        c = concepts.get(op.concept_uri)
        if (
            c is None
            or is_auto_generated_description(c.concept_name, c.description)
            or op.description.strip() == c.description.strip()
        ):
            return "LOW_DESCRIPTIVE"
        return "HIGH_STRUCTURAL"

    if op.op_type in ("AddSynonym", "AddSourceCitation", "AddMcpEvidence"):
        return "LOW_DESCRIPTIVE"

    return "HIGH_STRUCTURAL"


def check_enrichment_lock_collision(
    op: OntologyDelta,
    ontology: GraphAOntology,
    locks: Sequence[EvolutionLockSpec],
) -> str | None:
    """Return a concise advisory message if `op` collides with sealed Wave `EvolutionLockSpec`."""
    if not locks:
        return None
    concepts = {c.concept_uri: c for c in ontology.concepts}
    rels = {r.relationship_uri: r for r in ontology.relationships}
    locked_hubs = locked_hub_keys(locks)
    locked_links = locked_link_keys(locks)

    if op.op_type == "UpdateAttributeMetadata":
        c = concepts.get(op.concept_uri)
        if c is None:
            return None
        attr = next((a for a in c.attributes if a.name == op.attribute_name), None)
        if attr is not None and op.is_pii is not None and op.is_pii != attr.is_pii:
            return (
                f"Lock advisory: is_pii flip on '{op.concept_uri}.{op.attribute_name}' "
                "requires Steward review under active Wave EvolutionLockSpec."
            )
        if is_concept_locked(c, locked_hubs) and (
            op.is_business_key is not None
            or (
                attr is not None
                and attr.is_business_key
                and any(
                    getattr(op, f) is not None
                    for f in ("logical_type", "sql_type_hint", "nullable")
                )
            )
        ):
            return (
                f"Lock advisory: '{op.concept_uri}.{op.attribute_name}' touches a "
                "locked Hub business key."
            )
        if is_attribute_sat_locked(c, op.attribute_name, locks) and (
            op.is_pii is True
            or any(getattr(op, fld) is not None for fld in _ATTR_STRUCTURAL_FIELDS)
        ):
            return (
                f"Lock advisory: '{op.concept_uri}.{op.attribute_name}' touches a "
                "locked Satellite hash-diff column."
            )
        return None

    if op.op_type in ("SetConceptKeyAuthority", "AddKeyAuthorityPattern"):
        c_uri = getattr(op, "concept_uri", "")
        if is_concept_locked(concepts.get(c_uri), locked_hubs):
            return f"Lock advisory: '{op.op_type}' on locked Hub '{c_uri}'."
        return None

    if op.op_type == "AddAttribute" and op.attribute.is_business_key:
        if is_concept_locked(concepts.get(op.concept_uri), locked_hubs):
            return (
                f"Lock advisory: new business key '{op.attribute.name}' "
                f"on locked Hub '{op.concept_uri}'."
            )
        return None

    if op.op_type == "AddRelationship" and (
        op.relationship.relationship_uri in locked_links
        or op.relationship.target_link in locked_links
    ):
        return (
            f"Lock advisory: AddRelationship touches locked link "
            f"'{op.relationship.target_link}'."
        )

    if op.op_type == "UpdateRelationshipMetadata":
        rel = rels.get(op.relationship_uri)
        if op.relationship_uri in locked_links or (
            rel is not None and rel.target_link in locked_links
        ):
            return (
                f"Lock advisory: UpdateRelationshipMetadata touches locked link "
                f"'{op.relationship_uri}'."
            )
        return None

    if op.op_type in ("DeleteConcept", "RenameConcept", "ReparentConcept", "ClearParentConcept"):
        c_uri = str(getattr(op, "concept_uri", ""))
        if is_concept_locked(concepts.get(c_uri), locked_hubs):
            return f"Lock advisory: '{op.op_type}' targets locked Hub '{c_uri}'."
    elif op.op_type == "RemoveAttribute":
        c = concepts.get(op.concept_uri)
        attr = next((a for a in c.attributes if a.name == op.attribute_name), None) if c else None
        if is_concept_locked(c, locked_hubs) and attr is not None and attr.is_business_key:
            return (
                f"Lock advisory: RemoveAttribute on locked BK "
                f"'{op.concept_uri}.{op.attribute_name}'."
            )
    elif op.op_type == "DeleteRelationship":
        rel = rels.get(op.relationship_uri)
        if op.relationship_uri in locked_links or (
            rel is not None and rel.target_link in locked_links
        ):
            return f"Lock advisory: DeleteRelationship on locked link '{op.relationship_uri}'."
    elif op.op_type == "ChangeDomainNamespace":
        return "Lock advisory: ChangeDomainNamespace blocked while EvolutionLockSpec is active."
    return None


def verify_and_classify_enrichment_deltas(
    batch: EnrichmentDeltaBatch,
    *,
    existing_ontology: GraphAOntology,
    parsed_docs: Mapping[str, ParsedDocumentIR],
    approved_scan_pages: Mapping[str, Collection[int]] | None = None,
    document_maps: Mapping[str, DocumentMap] | None = None,
    ocr_receipts: Sequence[OcrPageReceipt] = (),
    evolution_locks: Sequence[EvolutionLockSpec] = (),
    steward_control: StewardControlLevel = "structural",
    actor: Literal["agent", "human"] = "agent",
    table_profiles: Sequence[TableProfile] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    profiles: Sequence[SourceProfile] = (),
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    retrieved_blocks: Sequence[RetrievedDocumentBlock] = (),
) -> EnrichmentProjectionResult:
    """Verify enrichment citations via Gate V4, contradictions, risk, and steward_control."""
    eff_ont_all, _ = build_eff_ont_and_attrs(existing_ontology, (), [x.op for x in batch.ops])
    eff_profiles = list(profiles)
    if not eff_profiles and table_profiles:
        eff_profiles = [
            SourceProfile(
                source_id="src-profiles",
                schema_fingerprint="0" * 64,
                table_count=len(table_profiles),
                tables=list(table_profiles),
            )
        ]
    c_prov_map, c_rejected = detect_prose_schema_contradictions(
        [x.op for x in batch.ops],
        eff_ont_all,
        eff_profiles,
        containment_overlaps=containment_overlaps,
        locks=evolution_locks,
        retrieved_blocks=retrieved_blocks,
        ontology_waivers=ontology_waivers,
    )
    c_rejected_set = set(c_rejected)
    contradictions_out: list[ContradictionProvenance] = [
        cp for cps in c_prov_map.values() for cp in cps
    ]

    prepared: list[tuple[int, EnrichmentProposedOp, EnrichmentRiskTier]] = []
    rejected_claims: list[RejectedEnrichmentClaim] = []
    deltas_rejected = 0
    for idx, item in enumerate(batch.ops):
        op = item.op
        if actor == "agent" and not is_agent_op_permitted(op.op_type):
            raise OpenDVError(
                f"Agent actor cannot propose '{op.op_type}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        check_op_no_leaks(op, item.citation_proposals)
        if idx in c_rejected_set:
            deltas_rejected += 1
            c_items = c_prov_map.get(idx, ())
            msg = "; ".join(f"{ci.check_id}: {ci.schema_fact}" for ci in c_items) or (
                "Prose claim contradicted PII tag."
            )
            rejected_claims.append(
                RejectedEnrichmentClaim(
                    op_index=idx,
                    op_type=op.op_type,
                    target_pointer=_target_pointer(op),
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION.value,
                    message=msg,
                    fix_hint="Preserve is_pii=True on columns tagged with PII.",
                )
            )
            continue
        tier = classify_delta_risk(op, existing_ontology, actor=actor)
        if idx in c_prov_map:
            tier = "HIGH_STRUCTURAL"
        prepared.append((idx, item, tier))

    auto_staged: list[OntologyDelta] = []
    steward_review: list[OntologyDelta] = []
    blocked_review: list[OntologyDelta] = []
    lock_advisories: list[str] = []
    citations_verified = 0
    citations_rejected_v4 = 0
    deltas_low = 0
    deltas_high = 0
    deltas_lock_downgraded = 0

    for idx, item, tier in prepared:
        op = item.op
        reqs: list[tuple[CitationResolveReq, str, DocumentCitationRef | None]] = [
            (
                CitationResolveReq(
                    doc_id=cp.doc_id,
                    page_number=cp.page_number,
                    verbatim_quote=cp.verbatim_quote,
                    occurrence=cp.occurrence or 1,
                    block_id=cp.block_id,
                    allow_newline_snap=True,
                ),
                cp.doc_id,
                None,
            )
            for cp in item.citation_proposals
        ]
        reqs.extend(
            (
                CitationResolveReq(
                    doc_id=cit.doc_id,
                    page_number=cit.page_number,
                    verbatim_quote=cit.verbatim_quote,
                    occurrence=cit.occurrence,
                    content_sha256=cit.content_sha256,
                    allow_newline_snap=True,
                ),
                cit.doc_id,
                cit,
            )
            for cit in _inline_citations(op)
        )

        claim_error: OpenDVError | None = None
        failed_doc_id = ""
        failed_page = 1
        verified_in_op = 0
        inline_resolved: dict[str, DocumentCitationRef] = {}
        for req, did, inline_cit in reqs:
            ir = parsed_docs.get(did)
            dmap = document_maps.get(did) if document_maps else None
            if ir is None:
                claim_error = OpenDVError(
                    f"Referenced document '{did}' is not available in parsed_docs.",
                    error_code=ErrorCode.SOURCE_BINARY_ABSENT,
                )
                failed_doc_id, failed_page = did, req.page_number
                break
            doc_approved = (
                approved_scan_pages.get(did, dmap.approved_scan_pages if dmap else ())
                if approved_scan_pages is not None
                else (dmap.approved_scan_pages if dmap is not None else ())
            )
            try:
                sp = verify_and_resolve_citation(
                    req,
                    parsed_ir=ir,
                    ocr_receipts=ocr_receipts,
                    document_map=dmap,
                    approved_scan_pages=doc_approved,
                    allow_absent_binary=False,
                )
                verified_in_op += 1
                if inline_cit is not None:
                    inline_resolved[inline_cit.model_dump_json()] = snap_citation_ref(
                        inline_cit, sp, parsed_ir=ir
                    )
            except OpenDVError as exc:
                if exc.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK:
                    raise
                claim_error = exc
                failed_doc_id, failed_page = did, req.page_number
                break

        if claim_error is not None:
            citations_rejected_v4 += 1
            deltas_rejected += 1
            rejected_claims.append(
                RejectedEnrichmentClaim(
                    op_index=idx,
                    op_type=op.op_type,
                    target_pointer=_target_pointer(op),
                    error_code=claim_error.error_code.value,
                    message=str(claim_error),
                    fix_hint=_fix_hint(claim_error.error_code, failed_doc_id, failed_page),
                )
            )
            continue

        if inline_resolved:
            op = _apply_inline_resolutions(op, inline_resolved)

        citations_verified += verified_in_op

        advisory = check_enrichment_lock_collision(op, existing_ontology, evolution_locks)
        if advisory is not None:
            lock_advisories.append(advisory)
            deltas_lock_downgraded += 1
            continue

        eff_ont, _ = build_eff_ont_and_attrs(
            existing_ontology, (), [*auto_staged, *steward_review]
        )
        ap_diags = lint_local_op_antipatterns(
            [op],
            eff_ontology=eff_ont,
            table_profiles=table_profiles,
            ontology_waivers=ontology_waivers,
        )
        c_hits = c_prov_map.get(idx, [])
        if c_hits:
            for ch in c_hits:
                lock_advisories.append(
                    f"PROSE_SCHEMA_CONTRADICTION {ch.check_id}: {ch.schema_fact}"
                )
        if ap_diags or c_hits:
            for d in ap_diags:
                lock_advisories.append(
                    f"Gate-3 {d.rule_id}: {d.message} (waiver_id={d.suggested_waiver_id})"
                )
            deltas_high += 1
            if steward_control == "off":
                blocked_review.append(op)
            else:
                steward_review.append(op)
            continue

        if tier == "LOW_DESCRIPTIVE":
            deltas_low += 1
        else:
            deltas_high += 1

        if steward_control == "off" or (
            steward_control == "structural" and tier == "LOW_DESCRIPTIVE"
        ):
            auto_staged.append(op)
        else:
            steward_review.append(op)

    return EnrichmentProjectionResult(
        auto_staged_deltas=auto_staged,
        steward_review_deltas=steward_review,
        blocked_review_deltas=blocked_review,
        contradictions=contradictions_out,
        lock_advisories=lock_advisories,
        rejected_claims=rejected_claims,
        metrics=EnrichmentVerificationMetrics(
            citations_verified=citations_verified,
            citations_rejected_v4=citations_rejected_v4,
            deltas_low_descriptive=deltas_low,
            deltas_high_structural=deltas_high,
            deltas_lock_downgraded=deltas_lock_downgraded,
            deltas_rejected=deltas_rejected,
        ),
    )


__all__ = [
    "_inline_citations",
    "check_enrichment_lock_collision",
    "check_op_no_leaks",
    "classify_delta_risk",
    "map_op_citations",
    "snap_citation_ref",
    "verify_and_classify_enrichment_deltas",
]
