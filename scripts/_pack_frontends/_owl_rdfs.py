"""Generalized OWL / RDFS / Schema.org ontology frontend for Pack v2 compilation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import rdflib
from rdflib import OWL, RDF, RDFS, SKOS, XSD
from rdflib.namespace import DCTERMS
from scripts._pack_frontends import inherit_and_classify_classes, uri_local_name
from scripts.vendor_fibo_archive import _win_long_path, validate_xml_ontology_bytes

SCHEMA_HTTPS: Final[str] = "https://schema.org/"
SCHEMA_HTTP: Final[str] = "http://schema.org/"

SCHEMA_HTTPS_NAME: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}name")
SCHEMA_HTTP_NAME: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}name")
SCHEMA_HTTPS_DESC: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}description")
SCHEMA_HTTP_DESC: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}description")
SCHEMA_HTTPS_ALT_NAME: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}alternateName")
SCHEMA_HTTP_ALT_NAME: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}alternateName")
SCHEMA_HTTPS_DOMAIN_INC: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}domainIncludes")
SCHEMA_HTTP_DOMAIN_INC: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}domainIncludes")
SCHEMA_HTTPS_RANGE_INC: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}rangeIncludes")
SCHEMA_HTTP_RANGE_INC: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}rangeIncludes")
SCHEMA_HTTPS_SUPERSEDED: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}supersededBy")
SCHEMA_HTTP_SUPERSEDED: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}supersededBy")
SCHEMA_HTTPS_DATATYPE: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTPS}DataType")
SCHEMA_HTTP_DATATYPE: Final[rdflib.URIRef] = rdflib.URIRef(f"{SCHEMA_HTTP}DataType")

FIBO_EXPLANATORY_NOTE: Final[rdflib.URIRef] = rdflib.URIRef(
    "https://spec.edmcouncil.org/fibo/ontology/FND/Utilities/AnnotationVocabulary/explanatoryNote"
)
_CMNS_AV: Final[str] = "https://www.omg.org/spec/Commons/AnnotationVocabulary/"
CMNS_AV_SYNONYM: Final[rdflib.URIRef] = rdflib.URIRef(f"{_CMNS_AV}synonym")
CMNS_AV_ABBREVIATION: Final[rdflib.URIRef] = rdflib.URIRef(f"{_CMNS_AV}abbreviation")
CMNS_AV_ACRONYM: Final[rdflib.URIRef] = rdflib.URIRef(f"{_CMNS_AV}acronym")
CMNS_AV_REPLACED_BY: Final[rdflib.URIRef] = rdflib.URIRef(f"{_CMNS_AV}replacedBy")

_BUILTIN_METAMODEL_PREFIXES: Final[tuple[str, ...]] = (
    str(OWL),
    str(RDF),
    str(RDFS),
    str(XSD),
)

_SCHEMA_PRIMITIVE_NAMES: Final[tuple[str, ...]] = (
    "Text",
    "Number",
    "Integer",
    "Float",
    "Boolean",
    "Date",
    "DateTime",
    "Time",
    "URL",
    "DataType",
)
_PRIMITIVE_DATATYPE_URIS: Final[frozenset[str]] = frozenset(
    {str(RDFS.Literal)}
    | {f"{SCHEMA_HTTPS}{name}" for name in _SCHEMA_PRIMITIVE_NAMES}
    | {f"{SCHEMA_HTTP}{name}" for name in _SCHEMA_PRIMITIVE_NAMES}
)

_ROLE_PLAYED_BY_URIS: Final[frozenset[str]] = frozenset(
    {
        "https://www.omg.org/spec/Commons/RolesAndCompositions/isPlayedBy",
        "https://spec.edmcouncil.org/fibo/ontology/FND/Parties/Roles/isPlayedBy",
    }
)
_ROLE_PLAYED_BY_LOCALS: Final[frozenset[str]] = frozenset({"isPlayedBy", "playedBy"})

_IDENTIFIES_URIS: Final[frozenset[str]] = frozenset(
    {
        "https://www.omg.org/spec/Commons/Identifiers/identifies",
        "https://www.omg.org/spec/Commons/Designators/denotes",
        "https://spec.edmcouncil.org/fibo/ontology/FND/Relations/Relations/denotes",
        "https://spec.edmcouncil.org/fibo/ontology/FND/AgentsAndPeople/Agents/identifies",
    }
)
_IDENTIFIES_LOCALS: Final[frozenset[str]] = frozenset({"identifies", "denotes"})

DEFAULT_LABEL_PREDS: Final[tuple[rdflib.URIRef, ...]] = (
    RDFS.label,
    SKOS.prefLabel,
    SCHEMA_HTTPS_NAME,
    SCHEMA_HTTP_NAME,
)
DEFAULT_DEF_PREDS: Final[tuple[rdflib.URIRef, ...]] = (
    SKOS.definition,
    RDFS.comment,
    DCTERMS.description,
    SCHEMA_HTTPS_DESC,
    SCHEMA_HTTP_DESC,
    FIBO_EXPLANATORY_NOTE,
)
DEFAULT_SYN_PREDS: Final[tuple[rdflib.URIRef, ...]] = (
    SKOS.altLabel,
    SKOS.hiddenLabel,
    SKOS.notation,
    CMNS_AV_SYNONYM,
    CMNS_AV_ABBREVIATION,
    CMNS_AV_ACRONYM,
    SCHEMA_HTTPS_ALT_NAME,
    SCHEMA_HTTP_ALT_NAME,
)

MAX_INDIVIDUALS: Final[int] = 2500

_RDF_SUFFIX_FORMATS: Final[dict[str, str]] = {
    ".ttl": "turtle",
    ".rdf": "xml",
    ".owl": "xml",
    ".nt": "nt",
    ".n3": "n3",
    ".trig": "trig",
    ".jsonld": "json-ld",
}


def is_builtin_metamodel_uri(uri: str) -> bool:
    """Return True if uri belongs to built-in OWL, RDF, RDFS, or XSD vocabularies."""
    return uri.startswith(_BUILTIN_METAMODEL_PREFIXES)


def is_primitive_datatype_uri(uri: str) -> bool:
    """Return True if uri is an XSD, rdfs:Literal, or Schema.org primitive datatype."""
    return uri.startswith(str(XSD)) or uri in _PRIMITIVE_DATATYPE_URIS


def matches_namespace_prefixes(uri: str, namespace_prefixes: Sequence[str] | None) -> bool:
    """Return True if namespace_prefixes is empty/None or uri starts with any prefix."""
    if not namespace_prefixes:
        return True
    return any(uri.startswith(pref) for pref in namespace_prefixes)


def _expand_rdf_files(sources: Sequence[Path]) -> list[Path]:
    files: list[Path] = []
    for src in sources:
        if not src.exists():
            raise FileNotFoundError(f"Ontology source path does not exist: {src}")
        if src.is_dir():
            for f in sorted(_win_long_path(src, force=True).rglob("*")):
                if f.is_file() and f.suffix.lower() in _RDF_SUFFIX_FORMATS:
                    files.append(f)
        else:
            files.append(src)
    if not files:
        raise ValueError("No RDF ontology files found in sources")
    return files


def load_rdf_sources(sources: Sequence[Path]) -> rdflib.Graph:
    """Parse local RDF/Turtle/OWL/JSON-LD files into a single rdflib.Graph."""
    g = rdflib.Graph()
    for path in _expand_rdf_files(sources):
        suffix = path.suffix.lower()
        fmt = _RDF_SUFFIX_FORMATS.get(suffix, "turtle")
        raw_bytes = _win_long_path(path).read_bytes()
        if fmt == "xml":
            validate_xml_ontology_bytes(raw_bytes, path.name)
        g.parse(data=raw_bytes, format=fmt)
    return g


def pick_best_literal(literals: list[rdflib.Literal]) -> str:
    """Select English (@en) or untagged literal, falling back to lexicographical sort."""
    valid = [lit for lit in literals if str(lit).strip()]
    if not valid:
        return ""
    en_lits = [
        str(lit).strip()
        for lit in valid
        if getattr(lit, "language", None)
        and str(getattr(lit, "language", "")).lower().split("-")[0] == "en"
    ]
    if en_lits:
        return sorted(en_lits)[0]
    untagged = [str(lit).strip() for lit in valid if getattr(lit, "language", None) is None]
    if untagged:
        return sorted(untagged)[0]
    return sorted(str(lit).strip() for lit in valid)[0]


def extract_node_annotations(
    g: rdflib.Graph,
    node: rdflib.URIRef,
    *,
    label_preds: Sequence[rdflib.URIRef] = DEFAULT_LABEL_PREDS,
    def_preds: Sequence[rdflib.URIRef] = DEFAULT_DEF_PREDS,
    syn_preds: Sequence[rdflib.URIRef] = DEFAULT_SYN_PREDS,
) -> tuple[str, str, list[str]]:
    """Extract (label, definition, synonyms) for an RDF node with configurable predicates."""
    label = ""
    for pred in label_preds:
        lits = [lit for lit in g.objects(node, pred) if isinstance(lit, rdflib.Literal)]
        picked = pick_best_literal(lits)
        if picked:
            label = picked
            break
    if not label:
        label = uri_local_name(str(node))

    definition = ""
    for pred in def_preds:
        lits = [
            lit
            for lit in g.objects(node, pred)
            if isinstance(lit, rdflib.Literal) and str(lit).strip()
        ]
        picked = pick_best_literal(lits)
        if picked:
            definition = picked
            break

    syn_vals: set[str] = set()
    for pred in syn_preds:
        for lit in g.objects(node, pred):
            if isinstance(lit, rdflib.Literal):
                val = str(lit).strip()
                if val and val.lower() != label.lower():
                    syn_vals.add(val)
    return label, definition, sorted(syn_vals)


def unpack_rdf_list(g: rdflib.Graph, list_node: rdflib.Node) -> list[rdflib.Node]:
    """Traverse an rdf:first/rdf:rest list safely avoiding cycles."""
    items: list[rdflib.Node] = []
    seen: set[rdflib.Node] = set()
    cur: rdflib.Node | None = list_node
    while cur is not None and cur != RDF.nil and cur not in seen:
        seen.add(cur)
        first = g.value(cur, RDF.first)
        if first is not None:
            items.append(first)
        cur = g.value(cur, RDF.rest)
    return items


def collect_filler_uris(
    g: rdflib.Graph, node: rdflib.Node, visited: set[rdflib.Node]
) -> list[str]:
    """Collect named URIs from direct URIRef or owl:unionOf / owl:intersectionOf blank nodes."""
    if node in visited:
        return []
    visited.add(node)
    if isinstance(node, rdflib.URIRef):
        return [str(node)]
    if not isinstance(node, rdflib.BNode):
        return []
    out: list[str] = []
    for coll_pred in (OWL.unionOf, OWL.intersectionOf):
        for lst in g.objects(node, coll_pred):
            for member in unpack_rdf_list(g, lst):
                out.extend(collect_filler_uris(g, member, visited))
    return out


def _collect_class_expr_bnodes(
    g: rdflib.Graph, node: rdflib.Node, visited: set[rdflib.Node]
) -> list[rdflib.BNode]:
    if not isinstance(node, rdflib.BNode) or node in visited:
        return []
    visited.add(node)
    if (node, RDF.type, OWL.Restriction) in g or g.value(node, OWL.onProperty) is not None:
        return [node]
    out: list[rdflib.BNode] = []
    for coll_pred in (OWL.intersectionOf, OWL.unionOf):
        for lst in g.objects(node, coll_pred):
            for member in unpack_rdf_list(g, lst):
                out.extend(_collect_class_expr_bnodes(g, member, visited))
    return out


def _int_literal(node: rdflib.Node | None) -> int | None:
    if isinstance(node, rdflib.Literal):
        try:
            return int(str(node))
        except ValueError:
            return None
    return None


def _parse_restriction(
    g: rdflib.Graph, bnode: rdflib.BNode
) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    on_prop = g.value(bnode, OWL.onProperty)
    if not isinstance(on_prop, rdflib.URIRef):
        return None, [], []
    prop_uri = str(on_prop)
    prop_local = uri_local_name(prop_uri)

    target_uris_raw: list[str] = []
    for pred in (OWL.someValuesFrom, OWL.allValuesFrom, OWL.onClass, OWL.onDataRange):
        for obj in g.objects(bnode, pred):
            target_uris_raw.extend(collect_filler_uris(g, obj, set()))
    target_uris = sorted(dict.fromkeys(u for u in target_uris_raw if u))

    card = _int_literal(
        g.value(bnode, OWL.cardinality) or g.value(bnode, OWL.qualifiedCardinality)
    )
    min_c = _int_literal(
        g.value(bnode, OWL.minCardinality) or g.value(bnode, OWL.minQualifiedCardinality)
    )
    max_c = _int_literal(
        g.value(bnode, OWL.maxCardinality) or g.value(bnode, OWL.maxQualifiedCardinality)
    )

    if card is not None:
        r_kind = "card"
        min_card: int | None = card
        max_card: int | None = card
    elif min_c is not None:
        r_kind = "min"
        min_card, max_card = min_c, max_c
    elif max_c is not None:
        r_kind = "max"
        min_card, max_card = None, max_c
    elif g.value(bnode, OWL.allValuesFrom) is not None:
        r_kind = "all"
        min_card, max_card = None, None
    else:
        r_kind = "some"
        min_card, max_card = None, None

    assoc: dict[str, Any] = {
        "property_uri": prop_uri,
        "restriction_kind": r_kind,
        "target_uris": target_uris,
    }
    if min_card is not None:
        assoc["min_card"] = min_card
    if max_card is not None:
        assoc["max_card"] = max_card

    is_played = prop_uri in _ROLE_PLAYED_BY_URIS or prop_local in _ROLE_PLAYED_BY_LOCALS
    is_ident = prop_uri in _IDENTIFIES_URIS or prop_local in _IDENTIFIES_LOCALS
    played_by = target_uris if is_played else []
    identifies = target_uris if is_ident else []
    return assoc, played_by, identifies


def is_deprecated_node(g: rdflib.Graph, node: rdflib.URIRef) -> bool:
    """Return True if node has truthy owl:deprecated or schema:supersededBy."""
    if any(str(lit).strip().lower() in ("true", "1") for lit in g.objects(node, OWL.deprecated)):
        return True
    return any(
        isinstance(obj, rdflib.URIRef)
        for pred in (SCHEMA_HTTPS_SUPERSEDED, SCHEMA_HTTP_SUPERSEDED)
        for obj in g.objects(node, pred)
    )


def extract_replaced_by(
    g: rdflib.Graph,
    node: rdflib.URIRef,
    *,
    deprecated: bool,
    equiv_preds: Sequence[rdflib.URIRef] = (OWL.equivalentClass,),
) -> str | None:
    """Extract replacement URI from supersededBy, isReplacedBy, or equiv if deprecated."""
    uri_str = str(node)
    for pred in (
        SCHEMA_HTTPS_SUPERSEDED,
        SCHEMA_HTTP_SUPERSEDED,
        DCTERMS.isReplacedBy,
        CMNS_AV_REPLACED_BY,
    ):
        targets = sorted(
            str(o)
            for o in g.objects(node, pred)
            if isinstance(o, rdflib.URIRef) and str(o) != uri_str
        )
        if targets:
            return targets[0]
    if deprecated:
        for pred in equiv_preds:
            eq_targets = sorted(
                str(o)
                for o in g.objects(node, pred)
                if isinstance(o, rdflib.URIRef) and str(o) != uri_str
            )
            if eq_targets:
                return eq_targets[0]
    return None


def _extract_disjoint_map(g: rdflib.Graph) -> dict[str, set[str]]:
    disjoint_map: dict[str, set[str]] = {}
    for s, o in g.subject_objects(OWL.disjointWith):
        if isinstance(s, rdflib.URIRef):
            s_uri = str(s)
            for t_uri in collect_filler_uris(g, o, set()):
                if t_uri != s_uri:
                    disjoint_map.setdefault(s_uri, set()).add(t_uri)
                    disjoint_map.setdefault(t_uri, set()).add(s_uri)
    for adc in g.subjects(RDF.type, OWL.AllDisjointClasses):
        members_list = g.value(adc, OWL.members)
        if members_list is not None:
            m_uris = [
                str(m)
                for m in unpack_rdf_list(g, members_list)
                if isinstance(m, rdflib.URIRef)
            ]
            for m1 in m_uris:
                for m2 in m_uris:
                    if m1 != m2:
                        disjoint_map.setdefault(m1, set()).add(m2)
    return disjoint_map


def _merge_assoc(
    assoc_seen: dict[tuple[str, str], dict[str, Any]],
    assoc: dict[str, Any],
) -> None:
    key = (assoc["property_uri"], assoc["restriction_kind"])
    existing = assoc_seen.get(key)
    if existing is None:
        assoc_seen[key] = assoc
    else:
        existing["target_uris"] = sorted(
            set(existing["target_uris"]) | set(assoc["target_uris"])
        )


def _is_known_object_class(uri: str, classes: Mapping[str, Any]) -> bool:
    return uri in classes and not is_primitive_datatype_uri(uri)


def extract_rdf_properties(
    g: rdflib.Graph,
    classes: Mapping[str, Any],
    *,
    namespace_prefixes: Sequence[str] | None = None,
    default_module: str = "CORE",
) -> dict[str, dict[str, Any]]:
    """Extract OWL ObjectProperty, OWL DatatypeProperty, and RDF.Property entries."""
    properties: dict[str, dict[str, Any]] = {}

    for prop_rdf_type, explicit_type in (
        (OWL.ObjectProperty, "ObjectProperty"),
        (OWL.DatatypeProperty, "DatatypeProperty"),
        (RDF.Property, None),
    ):
        for p in sorted(set(g.subjects(RDF.type, prop_rdf_type)), key=str):
            if not isinstance(p, rdflib.URIRef):
                continue
            uri = str(p)
            if is_builtin_metamodel_uri(uri):
                continue
            if not matches_namespace_prefixes(uri, namespace_prefixes):
                continue

            label, definition, syns = extract_node_annotations(g, p)
            domains = sorted(
                {
                    u
                    for dom_pred in (RDFS.domain, SCHEMA_HTTPS_DOMAIN_INC, SCHEMA_HTTP_DOMAIN_INC)
                    for d in g.objects(p, dom_pred)
                    for u in collect_filler_uris(g, d, set())
                }
            )
            ranges = sorted(
                {
                    u
                    for rng_pred in (RDFS.range, SCHEMA_HTTPS_RANGE_INC, SCHEMA_HTTP_RANGE_INC)
                    for r in g.objects(p, rng_pred)
                    for u in collect_filler_uris(g, r, set())
                }
            )
            sub_props = sorted(
                {
                    str(sp)
                    for sp in g.objects(p, RDFS.subPropertyOf)
                    if isinstance(sp, rdflib.URIRef) and str(sp) != uri
                }
            )
            inv_set: set[str] = {
                str(inv)
                for inv in g.objects(p, OWL.inverseOf)
                if isinstance(inv, rdflib.URIRef) and str(inv) != uri
            }
            for rev_inv in g.subjects(OWL.inverseOf, p):
                if isinstance(rev_inv, rdflib.URIRef) and str(rev_inv) != uri:
                    inv_set.add(str(rev_inv))

            is_func = (p, RDF.type, OWL.FunctionalProperty) in g
            is_inv_func = (p, RDF.type, OWL.InverseFunctionalProperty) in g
            dep = is_deprecated_node(g, p)
            repl_by = extract_replaced_by(
                g, p, deprecated=dep, equiv_preds=(OWL.equivalentProperty,)
            )

            if explicit_type is not None:
                prop_type_name = explicit_type
            elif any(_is_known_object_class(r_uri, classes) for r_uri in ranges):
                prop_type_name = "ObjectProperty"
            else:
                prop_type_name = "DatatypeProperty"

            if uri in properties:
                existing = properties[uri]
                existing["domain"] = sorted(set(existing["domain"]) | set(domains))
                existing["range"] = sorted(set(existing["range"]) | set(ranges))
                existing["sub_property_of"] = sorted(
                    set(existing["sub_property_of"]) | set(sub_props)
                )
                existing["inverse_of"] = sorted(set(existing["inverse_of"]) | inv_set)
                existing["synonyms"] = sorted(set(existing["synonyms"]) | set(syns))
                existing["is_functional"] = existing["is_functional"] or is_func
                existing["is_inverse_functional"] = (
                    existing["is_inverse_functional"] or is_inv_func
                )
                existing["deprecated"] = existing["deprecated"] or dep
                if not existing.get("replaced_by") and repl_by is not None:
                    existing["replaced_by"] = repl_by
                if not existing["definition"] and definition:
                    existing["definition"] = definition
                continue

            prop_entry: dict[str, Any] = {
                "definition": definition,
                "deprecated": dep,
                "domain": domains,
                "inverse_of": sorted(inv_set),
                "is_functional": is_func,
                "is_inverse_functional": is_inv_func,
                "label": label,
                "module": default_module,
                "property_type": prop_type_name,
                "range": ranges,
                "sub_property_of": sub_props,
                "synonyms": syns,
                "uri": uri,
            }
            if repl_by is not None:
                prop_entry["replaced_by"] = repl_by
            properties[uri] = prop_entry

    return properties


def extract_rdf_individuals(
    g: rdflib.Graph,
    classes: Mapping[str, Any],
    properties: Mapping[str, Any],
    *,
    namespace_prefixes: Sequence[str] | None = None,
    default_module: str = "CORE",
    max_individuals: int = MAX_INDIVIDUALS,
) -> dict[str, dict[str, Any]]:
    """Extract owl:NamedIndividual or typed class instances (excluding metamodel types)."""
    candidates: set[rdflib.URIRef] = {
        ind for ind in g.subjects(RDF.type, OWL.NamedIndividual) if isinstance(ind, rdflib.URIRef)
    }
    for cls_uri in classes:
        cls_ref = rdflib.URIRef(cls_uri)
        for ind in g.subjects(RDF.type, cls_ref):
            if isinstance(ind, rdflib.URIRef):
                candidates.add(ind)

    individuals: dict[str, dict[str, Any]] = {}
    for ind in sorted(candidates, key=str):
        if len(individuals) >= max_individuals:
            break
        uri = str(ind)
        if (
            is_builtin_metamodel_uri(uri)
            or uri in classes
            or uri in properties
            or not matches_namespace_prefixes(uri, namespace_prefixes)
        ):
            continue
        rdf_types = sorted(
            str(t)
            for t in g.objects(ind, RDF.type)
            if isinstance(t, rdflib.URIRef)
            and t != OWL.NamedIndividual
            and not is_builtin_metamodel_uri(str(t))
        )
        if not rdf_types and (ind, RDF.type, OWL.NamedIndividual) not in g:
            continue
        label, _defn, syns = extract_node_annotations(g, ind)
        dep = is_deprecated_node(g, ind)
        repl_by = extract_replaced_by(g, ind, deprecated=dep, equiv_preds=(OWL.sameAs,))
        rec: dict[str, Any] = {
            "aliases": syns,
            "deprecated": dep,
            "label": label,
            "module": default_module,
            "types": rdf_types,
            "uri": uri,
        }
        if repl_by is not None:
            rec["replaced_by"] = repl_by
        individuals[uri] = rec
    return individuals


def extract_owl_rdfs_pack_v2(
    sources: Sequence[Path],
    *,
    namespace_prefixes: Sequence[str] | None = None,
    default_module: str = "CORE",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Extract Pack v2 classes, properties, and individuals from OWL/RDFS/Schema.org RDF."""
    g = load_rdf_sources(sources)
    disjoint_map = _extract_disjoint_map(g)

    class_nodes: set[rdflib.URIRef] = {
        c
        for cls_type in (OWL.Class, RDFS.Class)
        for c in g.subjects(RDF.type, cls_type)
        if isinstance(c, rdflib.URIRef)
    }

    classes: dict[str, dict[str, Any]] = {}
    for c in sorted(class_nodes, key=str):
        uri = str(c)
        if is_builtin_metamodel_uri(uri):
            continue
        if (
            is_primitive_datatype_uri(uri)
            or (c, RDF.type, RDFS.Datatype) in g
            or (c, RDF.type, SCHEMA_HTTPS_DATATYPE) in g
            or (c, RDF.type, SCHEMA_HTTP_DATATYPE) in g
        ):
            continue
        if not matches_namespace_prefixes(uri, namespace_prefixes):
            continue

        label, definition, syns = extract_node_annotations(g, c)
        parents: set[str] = set()
        assoc_seen: dict[tuple[str, str], dict[str, Any]] = {}
        direct_played_by: list[str] = []
        direct_identifies: list[str] = []

        for p in g.objects(c, RDFS.subClassOf):
            if isinstance(p, rdflib.URIRef) and str(p) != uri:
                parents.add(str(p))
            elif isinstance(p, rdflib.BNode):
                for bnode in _collect_class_expr_bnodes(g, p, set()):
                    assoc, played, ident = _parse_restriction(g, bnode)
                    if assoc is not None:
                        _merge_assoc(assoc_seen, assoc)
                    direct_played_by.extend(played)
                    direct_identifies.extend(ident)

        for eq in g.objects(c, OWL.equivalentClass):
            if isinstance(eq, rdflib.BNode):
                for bnode in _collect_class_expr_bnodes(g, eq, set()):
                    assoc, played, ident = _parse_restriction(g, bnode)
                    if assoc is not None:
                        _merge_assoc(assoc_seen, assoc)
                    direct_played_by.extend(played)
                    direct_identifies.extend(ident)

        dep = is_deprecated_node(g, c)
        repl_by = extract_replaced_by(g, c, deprecated=dep, equiv_preds=(OWL.equivalentClass,))
        entry: dict[str, Any] = {
            "associated_properties": sorted(
                assoc_seen.values(), key=lambda x: (x["property_uri"], x["restriction_kind"])
            ),
            "definition": definition,
            "deprecated": dep,
            "disjoint_with": sorted(disjoint_map.get(uri, ())),
            "identified_entity_uris": list(dict.fromkeys(direct_identifies)),
            "is_played_by": list(dict.fromkeys(direct_played_by)),
            "label": label,
            "module": default_module,
            "sub_class_of": sorted(parents),
            "synonyms": syns,
            "uri": uri,
        }
        if repl_by is not None:
            entry["replaced_by"] = repl_by
        classes[uri] = entry

    inherit_and_classify_classes(classes, is_skos_taxonomy=False)
    properties = extract_rdf_properties(
        g,
        classes,
        namespace_prefixes=namespace_prefixes,
        default_module=default_module,
    )
    individuals = extract_rdf_individuals(
        g,
        classes,
        properties,
        namespace_prefixes=namespace_prefixes,
        default_module=default_module,
    )
    return classes, properties, individuals


__all__ = [
    "CMNS_AV_REPLACED_BY",
    "DEFAULT_DEF_PREDS",
    "DEFAULT_LABEL_PREDS",
    "DEFAULT_SYN_PREDS",
    "SCHEMA_HTTPS_DESC",
    "SCHEMA_HTTPS_NAME",
    "SCHEMA_HTTP_DESC",
    "SCHEMA_HTTP_NAME",
    "extract_node_annotations",
    "extract_owl_rdfs_pack_v2",
    "extract_rdf_individuals",
    "extract_rdf_properties",
    "extract_replaced_by",
    "is_builtin_metamodel_uri",
    "is_deprecated_node",
    "load_rdf_sources",
    "matches_namespace_prefixes",
]
