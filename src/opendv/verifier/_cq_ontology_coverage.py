"""Stage-2 CQ2Onto coverage verification (`ONT-AP-006`) using NetworkX Steiner connectivity.

Layer 2b (`opendv.verifier`): zero duckdb, sqlglot, opendv.sources, or opendv.storage imports.
"""

from __future__ import annotations

import itertools

import networkx as nx  # type: ignore[import-untyped]

from opendv.models.competency import CompetencyQuestionSpec
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.vault_ir import PredicateBranch, PredicateLeaf, PredicateNode
from opendv.verifier._v6b_ontology_ap_local import ont_diag

_BITEMPORAL_ROLES = frozenset({"bitemporal_effective", "valid_at", "valid_from"})
_INTERVAL_ROLES = frozenset({"bitemporal_effective", "valid_at", "valid_from", "valid_to"})


def _resolve_concept_attrs(
    concept_uri: str,
    active_concepts: dict[str, CanonicalBusinessConcept],
) -> dict[str, ConceptAttribute]:
    chain: list[CanonicalBusinessConcept] = []
    seen: set[str] = set()
    cur: str | None = concept_uri
    while cur is not None and cur not in seen:
        seen.add(cur)
        concept = active_concepts.get(cur)
        if concept is None:
            break
        chain.append(concept)
        cur = concept.parent_concept_uri
    resolved: dict[str, ConceptAttribute] = {}
    for concept in reversed(chain):
        for attr in concept.attributes:
            resolved[attr.name] = attr
    return resolved


def _iter_predicate_leaves(node: PredicateNode | None) -> list[PredicateLeaf]:
    if node is None:
        return []
    if isinstance(node, PredicateLeaf):
        return [node]
    if isinstance(node, PredicateBranch):
        leaves: list[PredicateLeaf] = []
        for child in node.children:
            leaves.extend(_iter_predicate_leaves(child))
        return leaves
    return []


def _split_qualified_col(
    column: str,
    active_concepts: dict[str, CanonicalBusinessConcept],
    active_rels: dict[str, OntologyRelationship],
) -> tuple[str, str]:
    owner_r, col_r = column.rsplit(".", 1)
    for c in active_concepts.values():
        if c.concept_name == owner_r or c.concept_uri == owner_r:
            return owner_r, col_r
    for r in active_rels.values():
        if owner_r in (r.relationship_uri, r.relationship_name, r.target_link):
            return owner_r, col_r
    owner_l, col_l = column.split(".", 1)
    return owner_l, col_l


def _add_parent_edges(
    graph: nx.MultiGraph,
    active_concepts: dict[str, CanonicalBusinessConcept],
) -> None:
    for concept in active_concepts.values():
        parent_uri = concept.parent_concept_uri
        if parent_uri and parent_uri in active_concepts:
            graph.add_edge(concept.concept_uri, parent_uri, rel_uri=None)


def _verify_single_cq(
    cq: CompetencyQuestionSpec,
    *,
    concepts_by_uri: dict[str, CanonicalBusinessConcept],
    active_concepts: dict[str, CanonicalBusinessConcept],
    rels_by_uri: dict[str, OntologyRelationship],
    active_rels: dict[str, OntologyRelationship],
    concept_attrs: dict[str, dict[str, ConceptAttribute]],
    rel_attrs: dict[str, dict[str, ConceptAttribute]],
    full_graph: nx.MultiGraph,
) -> list[VerifierDiagnostic]:
    diags: list[VerifierDiagnostic] = []

    def _emit(msg: str) -> None:
        diags.append(ont_diag("ONT-AP-006", cq.cq_id, cq.anchor_concept_uri, msg))

    # 1. Missing or deferred concepts
    concept_refs = [
        cq.anchor_concept_uri,
        *cq.required_concept_uris,
        *cq.aggregation_grain_uris,
        *(ref.concept_uri for ref in cq.required_attributes if ref.concept_uri not in rels_by_uri),
    ]
    for uri in dict.fromkeys(concept_refs):
        concept = concepts_by_uri.get(uri)
        if concept is None:
            _emit(f"CQ '{cq.cq_id}' references missing concept '{uri}'.")
        elif concept.is_planned_deferral:
            _emit(f"CQ '{cq.cq_id}' references deferred concept '{uri}'.")

    # 2. Missing or deferred explicit relationships (or inactive endpoints)
    for rel_uri in dict.fromkeys(cq.required_relationship_uris):
        rel = rels_by_uri.get(rel_uri)
        if rel is None:
            _emit(f"CQ '{cq.cq_id}' references missing relationship '{rel_uri}'.")
        elif rel.is_planned_deferral:
            _emit(f"CQ '{cq.cq_id}' references deferred relationship '{rel_uri}'.")
        elif (
            rel.source_concept_uri not in active_concepts
            or rel.target_concept_uri not in active_concepts
        ):
            _emit(
                f"CQ '{cq.cq_id}' relationship '{rel_uri}' has missing or deferred endpoint."
            )

    # 3. Steiner connected-component join tree
    terminal_candidates: list[str] = [
        cq.anchor_concept_uri,
        *cq.required_concept_uris,
        *cq.aggregation_grain_uris,
    ]
    for ref in cq.required_attributes:
        if ref.concept_uri in active_concepts:
            terminal_candidates.append(ref.concept_uri)
        elif ref.concept_uri in active_rels:
            rel = active_rels[ref.concept_uri]
            terminal_candidates.extend([rel.source_concept_uri, rel.target_concept_uri])

    leaves = _iter_predicate_leaves(cq.filter_predicates)
    for leaf in leaves:
        if "." in leaf.column:
            owner, _ = _split_qualified_col(leaf.column, active_concepts, active_rels)
            for c in active_concepts.values():
                if c.concept_name == owner or c.concept_uri == owner:
                    terminal_candidates.append(c.concept_uri)

    active_terminals = [t for t in dict.fromkeys(terminal_candidates) if t in active_concepts]
    scope_concepts: set[str] = set(active_terminals)
    traversed_rels: set[str] = {u for u in cq.required_relationship_uris if u in active_rels}

    if cq.anchor_concept_uri in active_concepts:
        anchor_comp: set[str] = set(nx.node_connected_component(full_graph, cq.anchor_concept_uri))
        disconnected = [t for t in active_terminals if t not in anchor_comp]
        if disconnected:
            _emit(
                f"CQ '{cq.cq_id}' has disconnected concept(s) unreachable from "
                f"'{cq.anchor_concept_uri}': {', '.join(sorted(disconnected))}."
            )

        path_graph = full_graph
        path_comp = anchor_comp
        if cq.required_relationship_uris and len(active_terminals) >= 2:
            explicit_graph = nx.MultiGraph()
            explicit_graph.add_nodes_from(active_concepts.keys())
            for rel_uri in cq.required_relationship_uris:
                rel = active_rels.get(rel_uri)
                if rel is not None:
                    explicit_graph.add_edge(
                        rel.source_concept_uri, rel.target_concept_uri, rel_uri=rel_uri
                    )
            _add_parent_edges(explicit_graph, active_concepts)
            exp_comp = set(nx.node_connected_component(explicit_graph, cq.anchor_concept_uri))
            exp_disconnected = [t for t in active_terminals if t not in exp_comp]
            if exp_disconnected:
                _emit(
                    f"CQ '{cq.cq_id}' explicit relationships fail to connect concept(s): "
                    f"{', '.join(sorted(exp_disconnected))}."
                )
            path_graph = explicit_graph
            path_comp = exp_comp

        for terminal in active_terminals:
            if terminal == cq.anchor_concept_uri or terminal not in path_comp:
                continue
            path = nx.shortest_path(path_graph, cq.anchor_concept_uri, terminal)
            scope_concepts.update(path)
            for u, v in itertools.pairwise(path):
                edge_dict = path_graph.get_edge_data(u, v) or {}
                for edata in edge_dict.values():
                    r_uri = edata.get("rel_uri")
                    if isinstance(r_uri, str):
                        traversed_rels.add(r_uri)

        if not cq.required_relationship_uris:
            for r_uri, rel in active_rels.items():
                if (
                    rel.source_concept_uri in scope_concepts
                    and rel.target_concept_uri in scope_concepts
                    and rel.source_concept_uri != rel.target_concept_uri
                ):
                    traversed_rels.add(r_uri)

    # 4. Attribute & filter column ownership
    for ref in cq.required_attributes:
        if ref.concept_uri in active_concepts:
            if ref.attribute_name not in concept_attrs[ref.concept_uri]:
                _emit(
                    f"CQ '{cq.cq_id}' attribute '{ref.attribute_name}' not found on "
                    f"concept '{ref.concept_uri}'."
                )
        elif ref.concept_uri in active_rels:
            if ref.attribute_name not in rel_attrs[ref.concept_uri]:
                _emit(
                    f"CQ '{cq.cq_id}' link attribute '{ref.attribute_name}' not found on "
                    f"relationship '{ref.concept_uri}'."
                )
        elif ref.concept_uri in rels_by_uri:
            _emit(
                f"CQ '{cq.cq_id}' attribute '{ref.attribute_name}' targets deferred or "
                f"inactive relationship '{ref.concept_uri}'."
            )

    for leaf in leaves:
        if "." in leaf.column:
            owner, col_name = _split_qualified_col(leaf.column, active_concepts, active_rels)
            matched_concepts = [
                c.concept_uri
                for c in active_concepts.values()
                if c.concept_name == owner or c.concept_uri == owner
            ]
            matched_rels = [
                r.relationship_uri
                for r in active_rels.values()
                if owner in (r.relationship_uri, r.relationship_name, r.target_link)
            ]
            if not matched_concepts and not matched_rels:
                _emit(
                    f"CQ '{cq.cq_id}' filter column '{leaf.column}' references unknown or "
                    f"deferred owner '{owner}'."
                )
                continue
            has_col = any(col_name in concept_attrs[uri] for uri in matched_concepts) or any(
                col_name in rel_attrs[uri] for uri in matched_rels
            )
            if not has_col:
                _emit(
                    f"CQ '{cq.cq_id}' filter column '{leaf.column}' not found on '{owner}'."
                )
        else:
            has_col = any(leaf.column in concept_attrs[uri] for uri in scope_concepts) or any(
                leaf.column in rel_attrs[uri] for uri in traversed_rels
            )
            if not has_col:
                _emit(
                    f"CQ '{cq.cq_id}' unqualified filter column '{leaf.column}' "
                    "does not resolve in CQ scope."
                )

    # 5. Temporal mode grounding
    in_scope_attrs = [
        attr
        for uri in scope_concepts
        for attr in concept_attrs[uri].values()
    ] + [
        attr
        for uri in traversed_rels
        for attr in rel_attrs[uri].values()
    ]
    if cq.temporal_mode == "BITEMPORAL_AS_AT":
        if not any(attr.temporal_role in _BITEMPORAL_ROLES for attr in in_scope_attrs):
            _emit(
                f"CQ '{cq.cq_id}' requires BITEMPORAL_AS_AT but no in-scope attribute "
                "declares temporal_role in ('bitemporal_effective', 'valid_at', 'valid_from')."
            )
    elif cq.temporal_mode == "INTERVAL_HISTORY":
        has_interval_attr = any(attr.temporal_role in _INTERVAL_ROLES for attr in in_scope_attrs)
        has_traversed_rel = any(
            (rel := active_rels.get(r_uri)) is not None
            and (
                (
                    rel.source_concept_uri in scope_concepts
                    and rel.target_concept_uri in scope_concepts
                )
                or (
                    r_uri in cq.required_relationship_uris
                    and (
                        rel.source_concept_uri in scope_concepts
                        or rel.target_concept_uri in scope_concepts
                    )
                )
            )
            for r_uri in traversed_rels
        )
        if not (has_traversed_rel or has_interval_attr):
            _emit(
                f"CQ '{cq.cq_id}' requires INTERVAL_HISTORY without a traversed "
                "relationship or in-scope temporal attribute."
            )

    return diags


def verify_cq_ontology_coverage(ontology: GraphAOntology) -> list[VerifierDiagnostic]:
    """Verify every CompetencyQuestionSpec against GraphAOntology (`ONT-AP-006`)."""
    if not ontology.competency_questions:
        return []

    concepts_by_uri = {c.concept_uri: c for c in ontology.concepts}
    active_concepts = {
        uri: c for uri, c in concepts_by_uri.items() if not c.is_planned_deferral
    }
    rels_by_uri = {r.relationship_uri: r for r in ontology.relationships}
    active_rels = {
        uri: r
        for uri, r in rels_by_uri.items()
        if (
            not r.is_planned_deferral
            and r.source_concept_uri in active_concepts
            and r.target_concept_uri in active_concepts
        )
    }
    concept_attrs = {
        uri: _resolve_concept_attrs(uri, active_concepts) for uri in active_concepts
    }
    rel_attrs = {
        uri: {a.name: a for a in r.link_attributes} for uri, r in active_rels.items()
    }

    full_graph = nx.MultiGraph()
    full_graph.add_nodes_from(active_concepts.keys())
    for rel in active_rels.values():
        full_graph.add_edge(
            rel.source_concept_uri, rel.target_concept_uri, rel_uri=rel.relationship_uri
        )
    _add_parent_edges(full_graph, active_concepts)

    diags: list[VerifierDiagnostic] = []
    for cq in ontology.competency_questions:
        diags.extend(
            _verify_single_cq(
                cq,
                concepts_by_uri=concepts_by_uri,
                active_concepts=active_concepts,
                rels_by_uri=rels_by_uri,
                active_rels=active_rels,
                concept_attrs=concept_attrs,
                rel_attrs=rel_attrs,
                full_graph=full_graph,
            )
        )
    return diags


__all__ = ["verify_cq_ontology_coverage"]
