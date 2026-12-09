"""Human-only destructive/steward OntologyDelta handlers, receipt checks, and lock checks."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import Any, Literal

from opendv.grounding.kernel.pii_core import detect_pii_in_value
from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.spi import KnowledgeSource
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import AddTableBinding, OntologyDelta
from opendv.models.project import (
    EvolutionLockSpec,
    validate_domain_namespace,
)
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.service.citations import ensure_no_redacted_placeholder
from opendv.service.workflows._fibo_repin import apply_fibo_repin as apply_fibo_repin
from opendv.service.workflows._ontology_grounding import (
    dedupe_citations,
    is_auto_generated_description,
    rescore_concept,
    rescore_mapping,
)
from opendv.service.workflows._receipt_verification import verify_grounding_receipt_binding
from opendv.verifier._citation_verify import iter_ontology_citations


def apply_add_table_binding(
    concepts: dict[str, CanonicalBusinessConcept],
    op: AddTableBinding,
) -> None:
    """Apply AddTableBinding idempotently, upgrading matching attribute_name=None entries."""
    c = require_concept(concepts, op.concept_uri)
    b = op.binding
    updated = list(c.table_bindings)
    exact = (b.source_id, b.table_id, b.col_name, b.attribute_name)
    if any((tb.source_id, tb.table_id, tb.col_name, tb.attribute_name) == exact for tb in updated):
        return
    unlinked = (b.source_id, b.table_id, b.col_name, None)
    if b.attribute_name and any(
        (tb.source_id, tb.table_id, tb.col_name, tb.attribute_name) == unlinked for tb in updated
    ):
        updated = [
            b if (tb.source_id, tb.table_id, tb.col_name, tb.attribute_name) == unlinked else tb
            for tb in updated
        ]
    else:
        updated.append(b)
    concepts[op.concept_uri] = c.model_copy(update={"table_bindings": updated})


def check_attr_description_safe(
    description: str | None,
    *,
    context: str,
    detector: Callable[..., list[str]] = detect_pii_in_value,
) -> None:
    """Reject redacted placeholders and raw PII in untrusted attribute descriptions."""
    if not description:
        return
    ensure_no_redacted_placeholder(description, context=context)
    pii_tags = detector(description, exempt_high_entropy=True)
    if pii_tags:
        raise OpenDVError(
            f"{context} contains raw PII ({','.join(pii_tags)}).",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )


def _binding_preserved(
    base_b: ConceptTableBinding,
    cand_bindings: Sequence[ConceptTableBinding],
) -> bool:
    for cb in cand_bindings:
        if (cb.source_id, cb.table_id, cb.col_name) != (
            base_b.source_id,
            base_b.table_id,
            base_b.col_name,
        ):
            continue
        if base_b.attribute_name is None or cb.attribute_name == base_b.attribute_name:
            return True
    return False


def locked_hub_keys(locks: Sequence[EvolutionLockSpec]) -> set[str]:
    return {k for lk in locks for k in lk.locked_hub_bks}


def locked_link_keys(locks: Sequence[EvolutionLockSpec]) -> set[str]:
    return {k for lk in locks for k in lk.locked_links}


def is_concept_locked(concept: CanonicalBusinessConcept | None, locked_hubs: set[str]) -> bool:
    if concept is None or not locked_hubs:
        return False
    slug = concept.concept_name.lower().replace(" ", "_")
    return (
        concept.concept_uri in locked_hubs
        or concept.concept_name in locked_hubs
        or slug in locked_hubs
        or f"hub_{slug}" in locked_hubs
    )


def require_concept(
    concepts: dict[str, CanonicalBusinessConcept], uri: str
) -> CanonicalBusinessConcept:
    if (item := concepts.get(uri)) is None:
        raise OpenDVError(
            f"Concept '{uri}' not found in Graph A ontology.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return item


def require_enum(enums: dict[str, OntologyEnumeration], uri: str) -> OntologyEnumeration:
    if (item := enums.get(uri)) is None:
        raise OpenDVError(
            f"Enumeration '{uri}' not found in Graph A ontology.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return item


def _require_rel(rels: dict[str, OntologyRelationship], uri: str) -> OntologyRelationship:
    item = rels.get(uri)
    if item is None:
        raise OpenDVError(
            f"Relationship '{uri}' not found.", error_code=ErrorCode.RESOURCE_NOT_FOUND
        )
    return item


def _guard_locked_concept(
    c: CanonicalBusinessConcept, locked_hubs: set[str], verb: str, uri: str
) -> None:
    if is_concept_locked(c, locked_hubs):
        raise OpenDVError(
            f"Cannot {verb} concept '{uri}'.", error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION
        )


def _rescore_ungrounded_doc_maps(
    c: CanonicalBusinessConcept,
    bm25: KnowledgeSource | FiboPackQueryAdapter,
    receipts_by_id: Mapping[str, GroundingReceipt] | None,
    cit_pairs: set[tuple[str, int]] | None = None,
) -> list[ExternalMapping]:
    out: list[ExternalMapping] = []
    for m in c.external_mappings:
        rcpt = (
            (receipts_by_id or {}).get(m.grounding_receipt_id)
            if m.grounding_receipt_id
            else None
        )
        if (
            rcpt is not None
            and rcpt.target_kind in ("document_concept", "document_table")
            and (cit_pairs is None or (rcpt.doc_id, rcpt.page_number) in cit_pairs)
        ):
            out.append(m)
        else:
            out.append(rescore_mapping(c, m, bm25, clear_receipt=True))
    return out


def apply_human_delta_op(
    op: OntologyDelta,
    *,
    concepts: dict[str, CanonicalBusinessConcept],
    rels: dict[str, OntologyRelationship],
    enums: dict[str, OntologyEnumeration],
    namespace: str,
    locks: Sequence[EvolutionLockSpec],
    locked_hubs: set[str],
    locked_links: set[str],
    bm25: KnowledgeSource | FiboPackQueryAdapter,
    receipts_by_id: Mapping[str, GroundingReceipt] | None = None,
    actor: Literal["human", "agent"] = "human",
) -> str:
    """Execute one of the 19 HUMAN_ONLY_OPS onto mutable dicts and return updated namespace."""
    if op.op_type == "ReparentConcept":
        c = require_concept(concepts, op.concept_uri)
        _guard_locked_concept(c, locked_hubs, "reparent locked", op.concept_uri)
        concepts[op.concept_uri] = c.model_copy(
            update={"parent_concept_uri": op.parent_concept_uri}
        )
    elif op.op_type == "ClearParentConcept":
        c = require_concept(concepts, op.concept_uri)
        _guard_locked_concept(c, locked_hubs, "clear parent on locked", op.concept_uri)
        concepts[op.concept_uri] = c.model_copy(update={"parent_concept_uri": None})
    elif op.op_type == "DeleteConcept":
        c = require_concept(concepts, op.concept_uri)
        _guard_locked_concept(c, locked_hubs, "delete Vault-locked", op.concept_uri)
        del concepts[op.concept_uri]
    elif op.op_type == "RenameConcept":
        c = require_concept(concepts, op.concept_uri)
        _guard_locked_concept(c, locked_hubs, "rename Vault-locked", op.concept_uri)
        concepts[op.concept_uri] = rescore_concept(
            c.model_copy(update={"concept_name": op.new_concept_name}), bm25, clear_receipts=True
        )
    elif op.op_type == "RemoveAttribute":
        c = require_concept(concepts, op.concept_uri)
        target_attr = next((a for a in c.attributes if a.name == op.attribute_name), None)
        if target_attr is None:
            raise OpenDVError(
                f"Attribute '{op.attribute_name}' not found on '{op.concept_uri}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        if is_concept_locked(c, locked_hubs) and target_attr.is_business_key:
            raise OpenDVError(
                f"Cannot remove business-key '{op.attribute_name}' on locked concept.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        concepts[op.concept_uri] = c.model_copy(
            update={"attributes": [a for a in c.attributes if a.name != op.attribute_name]}
        )
    elif op.op_type == "RemoveExternalMapping":
        c = require_concept(concepts, op.concept_uri)
        concepts[op.concept_uri] = c.model_copy(
            update={
                "external_mappings": [
                    m for m in c.external_mappings if m.standard_uri != op.standard_uri
                ]
            }
        )
    elif op.op_type == "RemoveSynonym":
        c = require_concept(concepts, op.concept_uri)
        concepts[op.concept_uri] = rescore_concept(
            c.model_copy(update={"synonyms": [s for s in c.synonyms if s != op.synonym]}),
            bm25,
            clear_receipts=False,
        )
    elif op.op_type == "DeleteRelationship":
        rel = _require_rel(rels, op.relationship_uri)
        if rel.relationship_uri in locked_links or rel.target_link in locked_links:
            raise OpenDVError(
                f"Cannot delete Vault-locked relationship '{op.relationship_uri}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        del rels[op.relationship_uri]
    elif op.op_type == "DeleteEnumeration":
        require_enum(enums, op.enum_uri)
        del enums[op.enum_uri]
    elif op.op_type == "RemoveEnumerationCode":
        enum_obj = require_enum(enums, op.enum_uri)
        codes = {k: v for k, v in enum_obj.codes.items() if k != op.code}
        enums[op.enum_uri] = enum_obj.model_copy(update={"codes": codes})
    elif op.op_type == "ChangeDomainNamespace":
        if locks:
            raise OpenDVError(
                "Cannot change domain_namespace while Vault evolution_locks are active.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        return validate_domain_namespace(op.domain_namespace)
    elif op.op_type == "ReviseDescription":
        c = require_concept(concepts, op.concept_uri)
        concepts[op.concept_uri] = c.model_copy(update={"description": op.description})
    elif op.op_type == "RepinExternalMapping":
        c = require_concept(concepts, op.concept_uri)
        if op.replaced_standard_uri is not None:
            if isinstance(bm25, FiboPackQueryAdapter):
                entry = bm25.lookup_concept(op.standard_uri)
                replaces = list(entry.get("replaces_uris", [])) if entry is not None else []
            else:
                item = bm25.get_item(op.standard_uri)
                replaces = list(item.replaces_uris) if item is not None else []
            if op.replaced_standard_uri not in replaces:
                raise OpenDVError(
                    f"Repin '{op.standard_uri}' does not replace '{op.replaced_standard_uri}'.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
        rm_uris = {op.standard_uri} | (
            {op.replaced_standard_uri} if op.replaced_standard_uri else set()
        )
        if op.grounding_receipt_id is not None:
            rcpt = (receipts_by_id or {}).get(op.grounding_receipt_id)
            if (
                rcpt is None or rcpt.provenance != "server_verified"
                or rcpt.standard_uri != op.standard_uri or rcpt.mapping_type == "skos:relatedMatch"
            ):
                raise OpenDVError(
                    f"Invalid grounding_receipt_id '{op.grounding_receipt_id}' for repin.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
            rescored_map = ExternalMapping(
                standard_uri=op.standard_uri, reference_pack_id=op.reference_pack_id,
                reference_pack_sha256=op.reference_pack_sha256, mapping_type=op.mapping_type,
                confidence=rcpt.confidence, grounding_receipt_id=op.grounding_receipt_id,
            )
        else:
            upd = ExternalMapping(
                standard_uri=op.standard_uri, reference_pack_id=op.reference_pack_id,
                reference_pack_sha256=op.reference_pack_sha256, mapping_type=op.mapping_type,
                confidence=Decimal("0.0000"), grounding_receipt_id=None,
            )
            rescored_map = rescore_mapping(c, upd, bm25, clear_receipt=True)
        rest = [m for m in c.external_mappings if m.standard_uri not in rm_uris]
        concepts[op.concept_uri] = c.model_copy(update={"external_mappings": [*rest, rescored_map]})
    elif op.op_type == "RemoveTableBinding":
        c = require_concept(concepts, op.concept_uri)
        trimmed = c.model_copy(update={"table_bindings": [
            b for b in c.table_bindings
            if not (
                (b.source_id, b.table_id, b.col_name) == (op.source_id, op.table_id, op.col_name)
                and (op.attribute_name is None or b.attribute_name == op.attribute_name)
            )
        ]})
        upd_maps = _rescore_ungrounded_doc_maps(trimmed, bm25, receipts_by_id)
        concepts[op.concept_uri] = trimmed.model_copy(update={"external_mappings": upd_maps})
    elif op.op_type == "RemoveSourceCitation":
        def _keep_cit(cit: DocumentCitationRef) -> bool:
            return not (
                cit.doc_id == op.doc_id
                and cit.page_number == op.page_number
                and cit.verbatim_quote == op.verbatim_quote
                and cit.occurrence == op.occurrence
            )

        if op.relationship_uri is not None:
            rel = _require_rel(rels, op.relationship_uri)
            rels[op.relationship_uri] = rel.model_copy(
                update={"source_citations": [c for c in rel.source_citations if _keep_cit(c)]}
            )
        elif op.enum_uri is not None:
            enum_obj = require_enum(enums, op.enum_uri)
            enums[op.enum_uri] = enum_obj.model_copy(
                update={"source_citations": [c for c in enum_obj.source_citations if _keep_cit(c)]}
            )
        elif op.concept_uri is not None and op.attribute_name is not None:
            c = require_concept(concepts, op.concept_uri)
            if not any(a.name == op.attribute_name for a in c.attributes):
                raise OpenDVError(
                    f"Attribute '{op.attribute_name}' not found on '{op.concept_uri}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            concepts[op.concept_uri] = c.model_copy(
                update={
                    "attributes": [
                        a.model_copy(
                            update={
                                "source_citations": [
                                    x for x in a.source_citations if _keep_cit(x)
                                ]
                            }
                        )
                        if a.name == op.attribute_name
                        else a
                        for a in c.attributes
                    ]
                }
            )
        else:
            c = require_concept(concepts, op.concept_uri or "")
            trimmed = c.model_copy(
                update={"source_citations": [cit for cit in c.source_citations if _keep_cit(cit)]}
            )
            cit_pairs = {(cit.doc_id, cit.page_number) for cit in trimmed.source_citations}
            upd_maps = _rescore_ungrounded_doc_maps(trimmed, bm25, receipts_by_id, cit_pairs)
            concepts[c.concept_uri] = trimmed.model_copy(update={"external_mappings": upd_maps})
    elif op.op_type == "RemoveMcpEvidence":
        c = require_concept(concepts, op.concept_uri)
        concepts[op.concept_uri] = c.model_copy(
            update={"mcp_evidence": [ev for ev in c.mcp_evidence if ev.receipt_id != op.receipt_id]}
        )
    elif op.op_type == "RemoveKeyAuthorityPattern":
        c = require_concept(concepts, op.concept_uri)
        concepts[op.concept_uri] = c.model_copy(
            update={
                "key_authority_patterns": [
                    p for p in c.key_authority_patterns if p.authority_name != op.authority_name
                ]
            }
        )
    elif op.op_type == "UpdateRelationshipMetadata":
        rel = _require_rel(rels, op.relationship_uri)
        if actor == "agent":
            if rel.relationship_uri in locked_links or rel.target_link in locked_links:
                raise OpenDVError(
                    f"Cannot modify Vault-locked relationship '{op.relationship_uri}'.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
            for f in ("standard_property_uri", "role_uri", "played_by_uri"):
                if getattr(op, f) is not None:
                    raise OpenDVError(
                        f"Agent cannot set structural URIs on relationship "
                        f"'{op.relationship_uri}'.",
                        error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                    )
            if (
                op.description is not None
                and not is_auto_generated_description(rel.relationship_name, rel.description)
                and op.description != rel.description
            ):
                raise OpenDVError(
                    f"Agent cannot overwrite description on '{op.relationship_uri}'.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
            if (
                op.grain_semantics is not None
                and rel.grain_semantics.strip()
                and op.grain_semantics != rel.grain_semantics
            ):
                raise OpenDVError(
                    f"Agent cannot overwrite grain_semantics on '{op.relationship_uri}'.",
                    error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
                )
        patch: dict[str, Any] = {}
        for f in (
            "standard_property_uri",
            "role_uri",
            "played_by_uri",
            "description",
            "grain_semantics",
        ):
            if (val := getattr(op, f)) is not None:
                if f in ("description", "grain_semantics"):
                    ensure_no_redacted_placeholder(val)
                patch[f] = val
        if op.source_citations_add:
            patch["source_citations"] = dedupe_citations(
                rel.source_citations, op.source_citations_add
            )
        rels[op.relationship_uri] = rel.model_copy(update=patch) if patch else rel
    elif op.op_type == "UpdateEnumerationMetadata":
        enum_obj = require_enum(enums, op.enum_uri)
        if op.standard_uri is not None:
            enums[op.enum_uri] = enum_obj.model_copy(update={"standard_uri": op.standard_uri})
    return namespace


def reconcile_yaml_ontology(
    base: GraphAOntology,
    candidate: GraphAOntology,
    matcher: KnowledgeSource | FiboPackQueryAdapter,
    *,
    receipts_by_id: Mapping[str, GroundingReceipt],
    profiles: Sequence[SourceProfile],
    doc_maps_by_id: Mapping[str, DocumentMap] | None = None,
    active_glossary_digests: AbstractSet[str] = frozenset(),
) -> GraphAOntology:
    """Preserve unchanged committed mappings while verifying/rescoring new/edited mappings."""
    for target in iter_ontology_citations(candidate):
        ensure_no_redacted_placeholder(target.citation.verbatim_quote)
    base_by_uri = {c.concept_uri: c for c in base.concepts}
    fp_map = {t.table_id: p.schema_fingerprint for p in profiles for t in p.tables}
    upd: list[CanonicalBusinessConcept] = []
    for c in candidate.concepts:
        for attr in c.attributes:
            check_attr_description_safe(
                attr.description,
                context=f"Concept '{c.concept_uri}' attribute '{attr.name}' description",
            )
        bc = base_by_uri.get(c.concept_uri)
        same_c = bc is not None and c.concept_name == bc.concept_name
        syns_ok = same_c and bc is not None and c.synonyms == bc.synonyms
        tabs_ok = (
            same_c
            and bc is not None
            and all(_binding_preserved(b, c.table_bindings) for b in bc.table_bindings)
        )
        cits_ok = (
            same_c
            and bc is not None
            and all(cit in c.source_citations for cit in bc.source_citations)
        )
        bmaps = {m.standard_uri: m for m in bc.external_mappings} if bc else {}
        nmaps: list[ExternalMapping] = []
        for m in c.external_mappings:
            pm = bmaps.get(m.standard_uri)
            if pm is not None and m == pm:
                if m.grounding_receipt_id is not None:
                    rcpt = receipts_by_id.get(m.grounding_receipt_id)
                    scope_ok = (
                        cits_ok
                        if rcpt is not None
                        and rcpt.target_kind in ("document_concept", "document_table")
                        else tabs_ok
                    )
                    nmaps.append(
                        m if scope_ok else rescore_mapping(c, m, matcher, clear_receipt=True)
                    )
                else:
                    nmaps.append(
                        m
                        if (syns_ok and tabs_ok)
                        else rescore_mapping(c, m, matcher, clear_receipt=True)
                    )
            elif m.grounding_receipt_id is not None:
                verify_grounding_receipt_binding(
                    m,
                    c,
                    actor="human",
                    receipts_by_id=receipts_by_id,
                    table_fp_map=fp_map,
                    doc_maps_by_id=doc_maps_by_id,
                    active_glossary_digests=active_glossary_digests,
                )
                nmaps.append(m)
            else:
                nmaps.append(rescore_mapping(c, m, matcher, clear_receipt=True))
        upd.append(c.model_copy(update={"external_mappings": nmaps}))
    return candidate.model_copy(update={"concepts": upd})
