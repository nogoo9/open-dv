"""SemVer bump calculation and Path A/B grounding checks for GraphAOntology."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, Literal

from opendv.grounding.providers.fibo.loader import (
    FiboPackQueryAdapter,
    get_bundled_fibo_pack_sha256,
)
from opendv.grounding.spi import KnowledgeSource
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ExternalMapping,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import (
    AddAttribute,
    AddConcept,
    AddEnumeration,
    AddRelationship,
    AddSourceCitation,
    OntologyDelta,
    UpdateAttributeMetadata,
    UpdateRelationshipMetadata,
)
from opendv.models.pii_tokenizer import ensure_no_redacted_placeholder
from opendv.models.project import EvolutionLockSpec
from opendv.models.wire_dtos_discovery import OntologyCommitReq, ValidationBumpSpec

GROUNDING_MIN_CONFIDENCE: Decimal = Decimal("0.6500")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _norm_slug(val: str) -> str:
    return _SLUG_RE.sub("_", val.strip().lower()).strip("_")


def is_attribute_sat_locked(
    concept: CanonicalBusinessConcept,
    attr_name: str,
    locks: Sequence[EvolutionLockSpec],
) -> bool:
    """Return True if attr_name is locked in any non-_pii EvolutionLockSpec SAT hash-diff."""
    if not locks:
        return False
    c_slug = _norm_slug(concept.concept_name)
    tbl_slugs = {
        s
        for tb in concept.table_bindings
        for s in (_norm_slug(tb.table_id.split(":", 1)[-1]), _norm_slug(tb.table_id))
        if s
    }
    attr_slug = _norm_slug(attr_name)
    for lk in locks:
        for sat_name, cols in lk.locked_sat_hash_diffs.items():
            sat_slug = _norm_slug(sat_name)
            if sat_slug.endswith("_pii") or "_pii_" in sat_slug:
                continue
            if not ((c_slug and c_slug in sat_slug) or any(ts in sat_slug for ts in tbl_slugs)):
                continue
            if attr_name in cols or attr_slug in {_norm_slug(col) for col in cols}:
                return True
    return False


def check_sat_and_pii_lock_diff(
    old: CanonicalBusinessConcept,
    new: CanonicalBusinessConcept,
    locks: Sequence[EvolutionLockSpec],
) -> None:
    """Reject is_pii flips and locked SAT hash-diff mutations under active EvolutionLockSpec."""
    new_attrs = {a.name: a for a in new.attributes}
    for oa in old.attributes:
        na = new_attrs.get(oa.name)
        if na is not None and oa.is_pii != na.is_pii:
            raise OpenDVError(
                f"Cannot flip is_pii on '{old.concept_uri}.{oa.name}' under evolution locks.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        if is_attribute_sat_locked(old, oa.name, locks) and (
            na is None
            or na.logical_type != oa.logical_type
            or na.sql_type_hint != oa.sql_type_hint
            or na.nullable != oa.nullable
            or na.is_business_key != oa.is_business_key
        ):
            raise OpenDVError(
                f"Cannot mutate locked SAT hash-diff attribute '{old.concept_uri}.{oa.name}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )


ATTR_SCALAR_PATCH_FIELDS: tuple[str, ...] = (
    "logical_type",
    "sql_type_hint",
    "nullable",
    "is_business_key",
    "is_pii",
    "pii_category",
    "enum_uri",
    "temporal_role",
    "standard_property_uri",
)


def extract_attr_scalar_patch(op: UpdateAttributeMetadata) -> dict[str, Any]:
    """Extract non-None scalar metadata fields from UpdateAttributeMetadata."""
    return {f: val for f in ATTR_SCALAR_PATCH_FIELDS if (val := getattr(op, f)) is not None}


def dedupe_citations(
    existing: Sequence[DocumentCitationRef], extra: Sequence[DocumentCitationRef]
) -> list[DocumentCitationRef]:
    """Append citations preserving order while rejecting placeholder leaks and duplicates."""
    seen = {c.model_dump_json() for c in existing}
    out = list(existing)
    for cit in extra:
        ensure_no_redacted_placeholder(cit.verbatim_quote)
        key = cit.model_dump_json()
        if key not in seen:
            seen.add(key)
            out.append(cit)
    return out


def apply_update_attribute_metadata(
    c: CanonicalBusinessConcept,
    op: UpdateAttributeMetadata,
    *,
    actor: Literal["human", "agent"],
    locks: Sequence[EvolutionLockSpec],
) -> CanonicalBusinessConcept:
    """Apply UpdateAttributeMetadata with PII downgrade, SAT lock, and description guards."""
    target = next((a for a in c.attributes if a.name == op.attribute_name), None)
    if actor == "agent" and op.is_pii is False and (target is None or target.is_pii):
        raise OpenDVError(
            f"Agent cannot downgrade is_pii=False on '{op.concept_uri}.{op.attribute_name}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    if target is None:
        raise OpenDVError(
            f"Attribute '{op.attribute_name}' not found on '{op.concept_uri}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if op.is_pii is True and is_attribute_sat_locked(c, op.attribute_name, locks):
        raise OpenDVError(
            f"Cannot set is_pii=True on locked SAT attribute "
            f"'{op.concept_uri}.{op.attribute_name}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
        )
    patch: dict[str, Any] = extract_attr_scalar_patch(op)
    if op.description is not None:
        ensure_no_redacted_placeholder(op.description)
        if (
            actor == "agent"
            and not is_auto_generated_description(target.name, target.description)
            and op.description != target.description
        ):
            raise OpenDVError(
                f"Agent cannot overwrite description on '{op.concept_uri}.{op.attribute_name}'.",
                error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            )
        patch["description"] = op.description
    if op.synonyms_add:
        patch["synonyms"] = list(
            dict.fromkeys([*target.synonyms, *(s for s in op.synonyms_add if s)])
        )
    if op.source_citations_add:
        patch["source_citations"] = dedupe_citations(
            target.source_citations, op.source_citations_add
        )
    return c.model_copy(
        update={
            "attributes": [
                a.model_copy(update=patch) if a.name == op.attribute_name else a
                for a in c.attributes
            ]
        }
    )


def apply_add_source_citation(
    op: AddSourceCitation,
    *,
    concepts: dict[str, CanonicalBusinessConcept],
    rels: dict[str, OntologyRelationship],
    enums: dict[str, OntologyEnumeration],
) -> None:
    """Attach a deduplicated DocumentCitationRef to concept, attribute, relationship, or enum."""
    ensure_no_redacted_placeholder(op.citation.verbatim_quote)
    if op.relationship_uri is not None:
        rel = rels.get(op.relationship_uri)
        if rel is None:
            raise OpenDVError(
                f"Relationship '{op.relationship_uri}' not found.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        rels[op.relationship_uri] = rel.model_copy(
            update={"source_citations": dedupe_citations(rel.source_citations, [op.citation])}
        )
        return
    if op.enum_uri is not None:
        en = enums.get(op.enum_uri)
        if en is None:
            raise OpenDVError(
                f"Enumeration '{op.enum_uri}' not found in Graph A ontology.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        enums[op.enum_uri] = en.model_copy(
            update={"source_citations": dedupe_citations(en.source_citations, [op.citation])}
        )
        return
    c = concepts.get(op.concept_uri or "")
    if c is None:
        raise OpenDVError(
            f"Concept '{op.concept_uri}' not found in Graph A ontology.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    if op.attribute_name is not None:
        if not any(a.name == op.attribute_name for a in c.attributes):
            raise OpenDVError(
                f"Attribute '{op.attribute_name}' not found on '{op.concept_uri}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        concepts[c.concept_uri] = c.model_copy(
            update={
                "attributes": [
                    a.model_copy(
                        update={
                            "source_citations": dedupe_citations(a.source_citations, [op.citation])
                        }
                    )
                    if a.name == op.attribute_name
                    else a
                    for a in c.attributes
                ]
            }
        )
    else:
        concepts[c.concept_uri] = c.model_copy(
            update={"source_citations": dedupe_citations(c.source_citations, [op.citation])}
        )


def is_auto_generated_description(concept_name: str, description: str | None) -> bool:
    """Return True if description is blank or matches a generated placeholder template."""
    clean = " ".join((description or "").strip().split())
    if not clean:
        return True
    lower = clean.casefold()
    if lower == f"{concept_name.strip().casefold()} business concept.":
        return True
    if lower.startswith(
        ("document concept extracted from ", "document table concept extracted from ")
    ):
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


def _inline_citations(op: OntologyDelta) -> list[DocumentCitationRef]:
    if isinstance(op, AddSourceCitation):
        return [op.citation]
    if isinstance(op, AddConcept):
        return [*op.source_citations, *(c for a in op.attributes for c in a.source_citations)]
    if isinstance(op, AddAttribute):
        return list(op.attribute.source_citations)
    if isinstance(op, (UpdateAttributeMetadata, UpdateRelationshipMetadata)):
        return list(op.source_citations_add)
    if isinstance(op, AddRelationship):
        return [
            *op.relationship.source_citations,
            *(c for la in op.relationship.link_attributes for c in la.source_citations),
        ]
    if isinstance(op, AddEnumeration):
        return list(op.enumeration.source_citations)
    return []


def map_op_citations(
    op: OntologyDelta, fn: Callable[[DocumentCitationRef], DocumentCitationRef]
) -> OntologyDelta:
    """Apply `fn` across all DocumentCitationRefs attached to `op`."""
    if isinstance(op, AddSourceCitation):
        return op.model_copy(update={"citation": fn(op.citation)})
    if isinstance(op, AddConcept):
        return op.model_copy(update={
            "source_citations": [fn(c) for c in op.source_citations],
            "attributes": [
                a.model_copy(update={"source_citations": [fn(c) for c in a.source_citations]})
                for a in op.attributes
            ],
        })
    if isinstance(op, AddAttribute):
        attr = op.attribute.model_copy(
            update={"source_citations": [fn(c) for c in op.attribute.source_citations]}
        )
        return op.model_copy(update={"attribute": attr})
    if isinstance(op, (UpdateAttributeMetadata, UpdateRelationshipMetadata)):
        return op.model_copy(
            update={"source_citations_add": [fn(c) for c in op.source_citations_add]}
        )
    if isinstance(op, AddRelationship):
        rel = op.relationship.model_copy(
            update={
                "source_citations": [fn(c) for c in op.relationship.source_citations],
                "link_attributes": [
                    la.model_copy(update={"source_citations": [fn(c) for c in la.source_citations]})
                    for la in op.relationship.link_attributes
                ],
            }
        )
        return op.model_copy(update={"relationship": rel})
    if isinstance(op, AddEnumeration):
        en = op.enumeration.model_copy(
            update={"source_citations": [fn(c) for c in op.enumeration.source_citations]}
        )
        return op.model_copy(update={"enumeration": en})
    return op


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
