"""SemVer bump calculation and Path A/B grounding checks for GraphAOntology."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from opendv.grounding.providers.fibo.loader import (
    FiboPackQueryAdapter,
    get_bundled_fibo_pack_sha256,
)
from opendv.grounding.spi import KnowledgeSource
from opendv.models.ontology import CanonicalBusinessConcept, ExternalMapping, GraphAOntology
from opendv.models.wire_dtos_discovery import OntologyCommitReq, ValidationBumpSpec

GROUNDING_MIN_CONFIDENCE: Decimal = Decimal("0.6500")


def is_auto_generated_description(concept_name: str, description: str) -> bool:
    """Return True if description is blank or matches a generated placeholder template."""
    clean = " ".join(description.strip().split())
    if not clean:
        return True
    lower = clean.casefold()
    if lower == f"{concept_name.strip().casefold()} business concept.":
        return True
    return lower.startswith("staged (") and lower.endswith(")")


def rescore_mapping(
    concept: CanonicalBusinessConcept,
    mapping: ExternalMapping,
    matcher: KnowledgeSource | FiboPackQueryAdapter,
    *,
    clear_receipt: bool = False,
) -> ExternalMapping:
    """Recompute lexical score (and pack metadata on KnowledgeSource) for an ExternalMapping."""
    if mapping.grounding_receipt_id is not None and not clear_receipt:
        return mapping
    if clear_receipt and mapping.grounding_receipt_id is not None:
        mapping = mapping.model_copy(update={"grounding_receipt_id": None})
    if mapping.mapping_type not in {"skos:exactMatch", "skos:closeMatch"}:
        return mapping
    terms = [t for t in (concept.concept_name, *concept.synonyms) if t.strip()]
    if isinstance(matcher, FiboPackQueryAdapter):
        best = max(
            (h for t in terms if (h := matcher.score(t, mapping.standard_uri)) is not None),
            default=None,
        )
        if best is None:
            return mapping.model_copy(update={"confidence": Decimal("0.0000")})
        return mapping.model_copy(
            update={
                "confidence": best,
                "reference_pack_sha256": (
                    mapping.reference_pack_sha256 or get_bundled_fibo_pack_sha256()
                ),
            }
        )
    if matcher.get_item(mapping.standard_uri) is None:
        return mapping.model_copy(update={"confidence": Decimal("0.0000")})
    best_score = max(
        (matcher.score(t, mapping.standard_uri) for t in terms),
        default=Decimal("0.0000"),
    )
    resolver = getattr(matcher, "resolve_entry_source", None)
    meta = resolver(mapping.standard_uri) if callable(resolver) else None
    if meta is None:
        meta = matcher.metadata
    is_draft = mapping.reference_pack_id == "draft_glossary"
    pack_id = (
        meta.source_id
        if not is_draft and meta.origin_kind == "reference_standard"
        else mapping.reference_pack_id
    )
    pack_sha = (
        meta.sha256
        if not is_draft and meta.origin_kind == "reference_standard"
        else mapping.reference_pack_sha256
    )
    return mapping.model_copy(
        update={
            "confidence": best_score,
            "reference_pack_id": pack_id,
            "reference_pack_sha256": pack_sha,
        }
    )


def rescore_concept(
    concept: CanonicalBusinessConcept,
    matcher: KnowledgeSource | FiboPackQueryAdapter,
    *,
    clear_receipts: bool = False,
) -> CanonicalBusinessConcept:
    """Rescore every ExternalMapping on concept against matcher."""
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


def _bump_semver(current: str, bump_kind: Literal["NONE", "PATCH", "MINOR", "MAJOR"]) -> str:
    clean = current.lstrip("v")
    parts = clean.split(".")
    nums = [int(p) if p.isdigit() else 0 for p in [*parts, "0", "0", "0"][:3]]
    major, minor, patch = nums
    if bump_kind == "NONE":
        return f"{major}.{minor}.{patch}"
    if bump_kind == "MAJOR":
        return f"{major + 1}.0.0"
    if bump_kind == "MINOR":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def compute_bump_spec(
    base: GraphAOntology,
    candidate: GraphAOntology,
) -> ValidationBumpSpec:
    """Compute SemVer bump kind and breaking reasons between two GraphAOntology states."""
    breaking: list[str] = []
    if base.domain_namespace != candidate.domain_namespace:
        breaking.append(
            f"domain_namespace changed: {base.domain_namespace} -> {candidate.domain_namespace}"
        )
    base_c = {c.concept_uri: c for c in base.concepts}
    cand_c = {c.concept_uri: c for c in candidate.concepts}
    for uri, old in base_c.items():
        new = cand_c.get(uri)
        if new is None:
            breaking.append(f"Removed concept {uri}")
            continue
        if new.concept_name != old.concept_name:
            breaking.append(f"Renamed concept {uri}: {old.concept_name} -> {new.concept_name}")
        old_bks = {a.name for a in old.attributes if a.is_business_key}
        new_bks = {a.name for a in new.attributes if a.is_business_key}
        if not old_bks.issubset(new_bks):
            removed = sorted(old_bks - new_bks)
            breaking.append(f"Removed business-key attribute(s) on {uri}: {removed}")
        if new.key_authority_tier != old.key_authority_tier:
            breaking.append(f"Changed key_authority_tier on {uri}")

    base_r = {r.relationship_uri for r in base.relationships}
    cand_r = {r.relationship_uri for r in candidate.relationships}
    for rel_uri in sorted(base_r - cand_r):
        breaking.append(f"Removed relationship {rel_uri}")

    base_e = {e.enum_uri for e in base.enumerations}
    cand_e = {e.enum_uri for e in candidate.enumerations}
    for enum_uri in sorted(base_e - cand_e):
        breaking.append(f"Removed enumeration {enum_uri}")

    bump_kind: Literal["NONE", "PATCH", "MINOR", "MAJOR"]
    if breaking:
        bump_kind = "MAJOR"
    elif (
        set(cand_c) != set(base_c)
        or set(cand_r) != set(base_r)
        or set(cand_e) != set(base_e)
    ):
        bump_kind = "MINOR"
    elif (
        candidate.model_copy(update={"ontology_version": base.ontology_version}) != base
        or base.column_exclusions != candidate.column_exclusions
    ):
        bump_kind = "PATCH"
    else:
        bump_kind = "NONE"

    next_ver = _bump_semver(base.ontology_version, bump_kind)
    return ValidationBumpSpec(
        current_version=base.ontology_version,
        next_version=next_ver,
        bump_kind=bump_kind,
        breaking_reasons=breaking,
    )


def _has_path_a(concept: CanonicalBusinessConcept) -> bool:
    return any(
        m.mapping_type in {"skos:exactMatch", "skos:closeMatch"}
        and m.confidence >= GROUNDING_MIN_CONFIDENCE
        for m in concept.external_mappings
    )


def _has_path_b1(
    concept: CanonicalBusinessConcept,
    explicit_uris: set[str],
) -> bool:
    return bool(
        concept.table_bindings
        or concept.source_citations
        or concept.mcp_evidence
        or concept.concept_uri in explicit_uris
    )


def collect_explicit_grounding_uris(req: OntologyCommitReq) -> set[str]:
    """Collect concept URIs carrying explicit Steward evidence grounding rationale."""
    uris: set[str] = set()
    items = list(req.evidence_grounding or [])
    if req.grounding_waiver and req.grounding_waiver.evidence_grounding:
        items.extend(req.grounding_waiver.evidence_grounding)
    for item in items:
        if item.source_refs and item.rationale.strip():
            uris.add(item.concept_uri)
    return uris


def collect_ungrounded_changed_concepts(
    base: GraphAOntology,
    candidate: GraphAOntology,
    explicit_uris: set[str],
) -> list[CanonicalBusinessConcept]:
    """Return modified or added concepts lacking Path A or Path B1 grounding."""
    base_by_uri = {c.concept_uri: c for c in base.concepts}
    ungrounded: list[CanonicalBusinessConcept] = []
    for concept in candidate.concepts:
        prior = base_by_uri.get(concept.concept_uri)
        if prior is not None and prior == concept:
            continue
        if _has_path_a(concept) or _has_path_b1(concept, explicit_uris):
            continue
        ungrounded.append(concept)
    return ungrounded
