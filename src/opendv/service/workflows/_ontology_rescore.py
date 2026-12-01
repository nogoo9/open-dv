"""ConceptMatcher rescoring, receipt verification, and YAML ontology reconciliation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.grounding.spi import KnowledgeSource
from opendv.models.events import GroundingReceipt
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.sources import SourceProfile
from opendv.service.workflows._receipt_verification import (
    verify_grounding_receipt_binding as verify_grounding_receipt_binding,
)

ConceptMatcher = KnowledgeSource | FiboPackQueryAdapter


def resolve_matcher_pack_sha256(matcher: ConceptMatcher) -> str:
    """Return authoritative pack SHA-256 for FiboPackQueryAdapter or KnowledgeSource."""
    if isinstance(matcher, FiboPackQueryAdapter):
        return matcher.pack_sha256
    return matcher.metadata.sha256


def matcher_replaces_uris(matcher: ConceptMatcher, standard_uri: str) -> list[str] | None:
    """Return replacement URIs for standard_uri from matcher, or None if absent."""
    if isinstance(matcher, FiboPackQueryAdapter):
        entry = matcher.lookup_concept(standard_uri)
        if entry is None:
            return None
        return [str(u) for u in entry.get("replaces_uris", ())]
    item = matcher.get_item(standard_uri)
    if item is None:
        return None
    return list(item.replaces_uris)


def rescore_mapping(
    concept: CanonicalBusinessConcept,
    mapping: ExternalMapping,
    matcher: ConceptMatcher,
    *,
    clear_receipt: bool = False,
) -> ExternalMapping:
    """Recompute lexical mapping confidence against FiboPackQueryAdapter or KnowledgeSource."""
    if mapping.grounding_receipt_id is not None and not clear_receipt:
        return mapping
    if clear_receipt and mapping.grounding_receipt_id is not None:
        mapping = mapping.model_copy(update={"grounding_receipt_id": None})
    if mapping.mapping_type not in {"skos:exactMatch", "skos:closeMatch"}:
        return mapping
    if (
        not isinstance(matcher, FiboPackQueryAdapter)
        and matcher.get_item(mapping.standard_uri) is None
    ):
        return mapping.model_copy(update={"confidence": Decimal("0.0000")})

    terms = [concept.concept_name, *concept.synonyms]
    best: Decimal | None = None
    for term in terms:
        if not term.strip():
            continue
        hit = matcher.score(term, mapping.standard_uri)
        if hit is not None and (best is None or hit > best):
            best = hit
    if best is None:
        return mapping.model_copy(update={"confidence": Decimal("0.0000")})
    return mapping.model_copy(
        update={
            "confidence": best,
            "reference_pack_sha256": (
                mapping.reference_pack_sha256 or resolve_matcher_pack_sha256(matcher)
            ),
        }
    )


def rescore_concept(
    concept: CanonicalBusinessConcept,
    matcher: ConceptMatcher,
    *,
    clear_receipts: bool = False,
) -> CanonicalBusinessConcept:
    """Rescore all external_mappings on concept using matcher."""
    if not concept.external_mappings:
        return concept
    return concept.model_copy(
        update={
            "external_mappings": [
                rescore_mapping(concept, m, matcher, clear_receipt=clear_receipts)
                for m in concept.external_mappings
            ]
        }
    )


def reconcile_yaml_ontology(
    base: GraphAOntology,
    candidate: GraphAOntology,
    matcher: ConceptMatcher,
    *,
    receipts_by_id: Mapping[str, GroundingReceipt],
    profiles: Sequence[SourceProfile],
) -> GraphAOntology:
    """Preserve unchanged committed mappings while verifying/rescoring new/edited mappings."""
    base_by_uri = {c.concept_uri: c for c in base.concepts}
    fp_map = {t.table_id: p.schema_fingerprint for p in profiles for t in p.tables}
    upd: list[CanonicalBusinessConcept] = []
    for c in candidate.concepts:
        bc = base_by_uri.get(c.concept_uri)
        id_ok = (
            bc is not None
            and c.concept_name == bc.concept_name
            and c.synonyms == bc.synonyms
            and all(b in c.table_bindings for b in bc.table_bindings)
        )
        bmaps = {m.standard_uri: m for m in bc.external_mappings} if bc else {}
        nmaps: list[ExternalMapping] = []
        for m in c.external_mappings:
            pm = bmaps.get(m.standard_uri)
            if pm is not None and m == pm:
                nmaps.append(m if id_ok else rescore_mapping(c, m, matcher, clear_receipt=True))
            elif m.grounding_receipt_id is not None:
                verify_grounding_receipt_binding(
                    m,
                    c,
                    actor="human",
                    receipts_by_id=receipts_by_id,
                    table_fp_map=fp_map,
                )
                nmaps.append(m)
            else:
                nmaps.append(rescore_mapping(c, m, matcher, clear_receipt=True))
        upd.append(c.model_copy(update={"external_mappings": nmaps}))
    return candidate.model_copy(update={"concepts": upd})


__all__ = [
    "ConceptMatcher",
    "matcher_replaces_uris",
    "reconcile_yaml_ontology",
    "rescore_concept",
    "rescore_mapping",
    "resolve_matcher_pack_sha256",
    "verify_grounding_receipt_binding",
]
