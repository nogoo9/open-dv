"""Self-referencing agent relationships are named as Hierarchical Links (hal_*)."""

from __future__ import annotations

import pytest

from opendv.models.ontology import OntologyRelationship
from opendv.models.ontology_deltas import AddRelationship
from opendv.service._self_link import with_hal_for_self_reference

_EMP = "urn:opendv:northwind:Employee"


def _op(link: str, *, src: str = _EMP, dst: str = _EMP) -> AddRelationship:
    return AddRelationship(
        relationship=OntologyRelationship(
            relationship_uri="urn:opendv:northwind:rel:reports_to",
            relationship_name="ReportsTo",
            source_concept_uri=src,
            target_concept_uri=dst,
            cardinality="MANY_TO_ONE",
            target_link=link,
            grain_semantics="Per employee manager.",
            description="Employee reports to manager.",
        )
    )


def test_self_reference_lnk_becomes_hal() -> None:
    out = with_hal_for_self_reference(_op("lnk_employee_manager"))
    assert out.relationship.target_link == "hal_employee_manager"
    assert out.relationship.relationship_uri == "urn:opendv:northwind:rel:reports_to"


@pytest.mark.parametrize("link", ["hal_reportsto", "sal_employee_alias", "t_lnk_employee_manager"])
def test_self_reference_keeps_other_link_kinds(link: str) -> None:
    op = _op(link)
    assert with_hal_for_self_reference(op).relationship.target_link == link


def test_cross_concept_relationship_untouched() -> None:
    op = _op("lnk_orders", dst="urn:opendv:northwind:Order")
    assert with_hal_for_self_reference(op) is op
