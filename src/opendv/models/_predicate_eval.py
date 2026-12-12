"""10-operator PredicateNode AST models and pure-Python SQL-null-semantic evaluator.

Strictly Layer 1: imports only stdlib, pydantic, and opendv.models.diagnostics.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from opendv.models.diagnostics import StrictModel

PredicateLeafOp = Literal[
    "EQ",
    "NEQ",
    "GT",
    "GTE",
    "LT",
    "LTE",
    "IN",
    "NOT_IN",
    "IS_NULL",
    "IS_NOT_NULL",
]


def _validate_finite_scalar(value: Any) -> None:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ValueError(f"Non-finite float literal is not permitted: {value!r}")


class PredicateLeaf(StrictModel):
    """Atomic filter/sentinel predicate leaf node across 10 SQL operators."""

    op: PredicateLeafOp
    column: str = Field(min_length=1)
    literal: str | int | float | bool | None = None
    literals: list[str | int | float | bool] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_operator_payload(self) -> PredicateLeaf:
        """Validate operator-specific literal/literals invariants."""
        _validate_finite_scalar(self.literal)
        for item in self.literals:
            _validate_finite_scalar(item)

        if self.op in ("IS_NULL", "IS_NOT_NULL"):
            if self.literal is not None or self.literals:
                raise ValueError(f"{self.op} requires literal=None and empty literals")
        elif self.op in ("IN", "NOT_IN"):
            if self.literal is not None or not self.literals:
                raise ValueError(f"{self.op} requires literal=None and non-empty literals")
        else:
            if self.literal is None or self.literals:
                raise ValueError(f"{self.op} requires non-None literal and empty literals")
            if self.op in ("GT", "GTE", "LT", "LTE") and isinstance(self.literal, bool):
                raise ValueError(f"{self.op} does not accept bool literal")
        return self


class PredicateBranch(StrictModel):
    """Boolean conjunction or disjunction over PredicateNode children."""

    op: Literal["AND", "OR"]
    children: list[PredicateNode]


PredicateNode = Annotated[PredicateBranch | PredicateLeaf, Field(discriminator="op")]
PredicateBranch.model_rebuild()


def _scalar_eq(lhs: Any, rhs: Any) -> bool:
    if isinstance(lhs, bool) or isinstance(rhs, bool):
        return isinstance(lhs, bool) and isinstance(rhs, bool) and lhs is rhs
    if isinstance(lhs, Decimal) and isinstance(rhs, float):
        return lhs == Decimal(str(rhs))
    if isinstance(lhs, float) and isinstance(rhs, Decimal):
        return Decimal(str(lhs)) == rhs
    return bool(lhs == rhs)


def _coerce_ord_pair(lhs: Any, rhs: Any) -> tuple[Any, Any]:
    if isinstance(lhs, Decimal) and isinstance(rhs, float):
        return lhs, Decimal(str(rhs))
    if isinstance(lhs, float) and isinstance(rhs, Decimal):
        return Decimal(str(lhs)), rhs
    return lhs, rhs


def evaluate_predicate_node(node: PredicateNode, row: Mapping[str, Any]) -> bool:
    """Evaluate a PredicateNode AST against a single row mapping using SQL NULL semantics."""
    if isinstance(node, PredicateBranch):
        if node.op == "AND":
            return all(evaluate_predicate_node(child, row) for child in node.children)
        return any(evaluate_predicate_node(child, row) for child in node.children)

    if isinstance(node, PredicateLeaf):
        if node.column in row:
            val = row[node.column]
        elif "." in node.column:
            val = row.get(node.column.split(".", 1)[-1])
        else:
            val = None

        if node.op == "IS_NULL":
            return val is None
        if node.op == "IS_NOT_NULL":
            return val is not None
        if val is None:
            return False

        if node.op == "EQ":
            return _scalar_eq(val, node.literal)
        if node.op == "NEQ":
            return not _scalar_eq(val, node.literal)
        if node.op == "IN":
            return any(_scalar_eq(val, item) for item in node.literals)
        if node.op == "NOT_IN":
            return not any(_scalar_eq(val, item) for item in node.literals)

        if isinstance(val, bool) or node.literal is None or isinstance(node.literal, bool):
            return False
        lhs, rhs = _coerce_ord_pair(val, node.literal)
        if node.op == "GT":
            return bool(lhs > rhs)
        if node.op == "GTE":
            return bool(lhs >= rhs)
        if node.op == "LT":
            return bool(lhs < rhs)
        if node.op == "LTE":
            return bool(lhs <= rhs)

    raise TypeError(f"Unsupported PredicateNode: {type(node).__name__}")


__all__ = [
    "PredicateBranch",
    "PredicateLeaf",
    "PredicateLeafOp",
    "PredicateNode",
    "evaluate_predicate_node",
]
