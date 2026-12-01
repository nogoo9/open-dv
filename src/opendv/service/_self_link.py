"""Deterministic Hierarchical-Link naming for self-referencing relationships."""

from __future__ import annotations

from opendv.models.ontology_deltas import AddRelationship

_PLAIN_LINK_PREFIX = "lnk_"
_HIERARCHICAL_LINK_PREFIX = "hal_"


def with_hal_for_self_reference(op: AddRelationship) -> AddRelationship:
    """Rename ``lnk_*`` to ``hal_*`` when a concept relates to itself (DV 2.0 hierarchy).

    The grounded projection already names self-table hierarchies ``hal_*``; agent-proposed
    self-references must match regardless of harness. ``sal_*``/``t_lnk_*``/``hal_*`` are kept.
    """
    rel = op.relationship
    if (
        rel.source_concept_uri
        and rel.source_concept_uri == rel.target_concept_uri
        and rel.target_link.startswith(_PLAIN_LINK_PREFIX)
    ):
        link = _HIERARCHICAL_LINK_PREFIX + rel.target_link[len(_PLAIN_LINK_PREFIX) :]
        return op.model_copy(update={"relationship": rel.model_copy(update={"target_link": link})})
    return op
