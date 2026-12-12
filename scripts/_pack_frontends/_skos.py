"""SKOS concept scheme and controlled taxonomy frontend for Pack v2 compilation."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import rdflib
from rdflib import OWL, RDF, RDFS, SKOS
from rdflib.namespace import DCTERMS
from scripts._pack_frontends import inherit_and_classify_classes
from scripts._pack_frontends._owl_rdfs import (
    SCHEMA_HTTP_DESC,
    SCHEMA_HTTP_NAME,
    SCHEMA_HTTPS_DESC,
    SCHEMA_HTTPS_NAME,
    extract_node_annotations,
    extract_rdf_individuals,
    extract_rdf_properties,
    extract_replaced_by,
    is_builtin_metamodel_uri,
    is_deprecated_node,
    load_rdf_sources,
    matches_namespace_prefixes,
)

_SKOS_LABEL_PREDS: Final[tuple[rdflib.URIRef, ...]] = (
    SKOS.prefLabel,
    RDFS.label,
    SCHEMA_HTTPS_NAME,
    SCHEMA_HTTP_NAME,
)
_SKOS_DEF_PREDS: Final[tuple[rdflib.URIRef, ...]] = (
    SKOS.definition,
    SKOS.scopeNote,
    RDFS.comment,
    DCTERMS.description,
    SCHEMA_HTTPS_DESC,
    SCHEMA_HTTP_DESC,
)
_SKOS_SYN_PREDS: Final[tuple[rdflib.URIRef, ...]] = (
    SKOS.altLabel,
    SKOS.hiddenLabel,
    SKOS.notation,
)


def _is_valid_concept_node(
    node: rdflib.Node,
    namespace_prefixes: Sequence[str] | None,
) -> rdflib.URIRef | None:
    if not isinstance(node, rdflib.URIRef):
        return None
    uri = str(node)
    if is_builtin_metamodel_uri(uri) or uri.startswith(str(SKOS)):
        return None
    if not matches_namespace_prefixes(uri, namespace_prefixes):
        return None
    return node


def extract_skos_pack_v2(
    sources: Sequence[Path],
    *,
    namespace_prefixes: Sequence[str] | None = None,
    default_module: str = "CORE",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Extract Pack v2 classes (from skos:Concept), properties ({} if pure SKOS), and individuals.

    Normalizes skos:broader and inverse skos:narrower into deduplicated sub_class_of,
    preserves skos:prefLabel/altLabel/hiddenLabel/notation, and handles owl:deprecated
    + skos:exactMatch / dcterms:isReplacedBy replacement pointers.
    """
    g = load_rdf_sources(sources)

    concept_nodes: set[rdflib.URIRef] = set()
    for candidate in (
        *g.subjects(RDF.type, SKOS.Concept),
        *g.objects(None, SKOS.hasTopConcept),
        *g.subjects(SKOS.inScheme, None),
        *g.subjects(SKOS.topConceptOf, None),
    ):
        if (valid := _is_valid_concept_node(candidate, namespace_prefixes)) is not None:
            concept_nodes.add(valid)

    # Normalize both skos:broader (child -> parent) and inverse skos:narrower (parent -> child)
    parents_map: dict[str, set[str]] = {}
    for subj, obj in g.subject_objects(SKOS.broader):
        if isinstance(subj, rdflib.URIRef) and isinstance(obj, rdflib.URIRef):
            s_uri, o_uri = str(subj), str(obj)
            if s_uri != o_uri:
                parents_map.setdefault(s_uri, set()).add(o_uri)
    for parent, child in g.subject_objects(SKOS.narrower):
        if isinstance(parent, rdflib.URIRef) and isinstance(child, rdflib.URIRef):
            p_uri, c_uri = str(parent), str(child)
            if p_uri != c_uri:
                parents_map.setdefault(c_uri, set()).add(p_uri)

    classes: dict[str, dict[str, Any]] = {}
    for c_ref in sorted(concept_nodes, key=str):
        uri = str(c_ref)
        label, definition, syns = extract_node_annotations(
            g,
            c_ref,
            label_preds=_SKOS_LABEL_PREDS,
            def_preds=_SKOS_DEF_PREDS,
            syn_preds=_SKOS_SYN_PREDS,
        )
        dep = is_deprecated_node(g, c_ref)
        repl_by = extract_replaced_by(
            g,
            c_ref,
            deprecated=dep,
            equiv_preds=(SKOS.exactMatch, OWL.equivalentClass),
        )
        entry: dict[str, Any] = {
            "associated_properties": [],
            "definition": definition,
            "deprecated": dep,
            "disjoint_with": [],
            "identified_entity_uris": [],
            "is_played_by": [],
            "label": label,
            "module": default_module,
            "sub_class_of": sorted(parents_map.get(uri, ())),
            "synonyms": syns,
            "uri": uri,
        }
        if repl_by is not None:
            entry["replaced_by"] = repl_by
        classes[uri] = entry

    has_hybrid_props = any(
        isinstance(p, rdflib.URIRef)
        and not is_builtin_metamodel_uri(str(p))
        and matches_namespace_prefixes(str(p), namespace_prefixes)
        for p_type in (OWL.ObjectProperty, OWL.DatatypeProperty, RDF.Property)
        for p in g.subjects(RDF.type, p_type)
    )
    properties = (
        extract_rdf_properties(
            g,
            classes,
            namespace_prefixes=namespace_prefixes,
            default_module=default_module,
        )
        if has_hybrid_props
        else {}
    )
    inherit_and_classify_classes(classes, is_skos_taxonomy=not bool(properties))
    individuals = extract_rdf_individuals(
        g,
        classes,
        properties,
        namespace_prefixes=namespace_prefixes,
        default_module=default_module,
    )
    return classes, properties, individuals


__all__ = ["extract_skos_pack_v2"]
