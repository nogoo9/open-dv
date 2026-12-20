"""Zero-SQL Business Vault expression AST and Zone-3 BusinessRuleSatSpec DTOs (Layer 1).

Strictly Layer 1: imports only stdlib, pydantic, and sibling Layer-1 leaf models.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import Field, model_validator

from opendv.models._portable_type_parser import PortableLogicalType
from opendv.models._predicate_eval import PredicateBranch, PredicateLeaf, PredicateNode
from opendv.models._vault_ir_z1_z3 import (
    IRField,
    PhysicalLayoutHints,
    _assert_monotonic_field_ids,
)
from opendv.models.diagnostics import StrictModel

_IDENT_RE = r"^[A-Za-z_][A-Za-z0-9_]*$"


class ColRefExpr(StrictModel):
    """Typed column reference scoped to a declared BusinessSatInputSpec alias."""

    expr_kind: Literal["COL_REF"] = "COL_REF"
    source_alias: str = Field(min_length=1, pattern=_IDENT_RE)
    column_name: str = Field(min_length=1, pattern=_IDENT_RE)


class LiteralExpr(StrictModel):
    """Typed scalar literal expression inside a BusinessExprNode AST."""

    expr_kind: Literal["LITERAL"] = "LITERAL"
    value: str | int | float | bool | None = None
    logical_type: PortableLogicalType | None = None

    @model_validator(mode="after")
    def _validate_finite_float(self) -> LiteralExpr:
        """Reject NaN/Inf float literals."""
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError(f"LiteralExpr float value must be finite, got {self.value!r}")
        return self


class BinaryArithExpr(StrictModel):
    """Binary arithmetic expression supporting safe division (DIV_SAFE -> NULLIF(..., 0))."""

    expr_kind: Literal["BINARY_ARITH"] = "BINARY_ARITH"
    op: Literal["ADD", "SUB", "MUL", "DIV_SAFE"]
    left: BusinessExprNode
    right: BusinessExprNode


class CoalesceExpr(StrictModel):
    """Ordered COALESCE expression over one or more BusinessExprNode arguments."""

    expr_kind: Literal["COALESCE"] = "COALESCE"
    args: list[BusinessExprNode] = Field(min_length=1)


class CaseWhenBranch(StrictModel):
    """Single WHEN <PredicateNode> THEN <BusinessExprNode> branch."""

    when_predicate: PredicateNode
    then_expr: BusinessExprNode


class CaseWhenExpr(StrictModel):
    """Searched CASE WHEN ... ELSE ... END expression AST."""

    expr_kind: Literal["CASE_WHEN"] = "CASE_WHEN"
    branches: list[CaseWhenBranch] = Field(min_length=1)
    else_expr: BusinessExprNode


class CastExpr(StrictModel):
    """Explicit type cast to a PortableLogicalType."""

    expr_kind: Literal["CAST"] = "CAST"
    expr: BusinessExprNode
    target_type: PortableLogicalType


BusinessExprNode = Annotated[
    ColRefExpr | LiteralExpr | BinaryArithExpr | CoalesceExpr | CaseWhenExpr | CastExpr,
    Field(discriminator="expr_kind"),
]
BinaryArithExpr.model_rebuild()
CoalesceExpr.model_rebuild()
CaseWhenBranch.model_rebuild()
CaseWhenExpr.model_rebuild()
CastExpr.model_rebuild()


class BusinessSatInputSpec(StrictModel):
    """Declared Zone-2/Zone-3 upstream entity input for a BusinessRuleSatSpec."""

    alias: str = Field(min_length=1, pattern=_IDENT_RE)
    entity_name: str = Field(
        min_length=1,
        pattern=r"^(?:hub|lnk|t_lnk|hal|sat|mas|esat|pit|brg|sal|bv_sat|ref|vw_port)_[a-z0-9_]+$",
    )
    join_kind: Literal["ANCHOR", "INNER", "LEFT"] = "LEFT"
    join_on_hk_col: str | None = Field(default=None, pattern=_IDENT_RE)
    latest_only: bool = True


class BusinessComputedFieldSpec(StrictModel):
    """Computed payload attribute materialized in a Zone-3 BusinessRuleSatSpec."""

    name: str = Field(min_length=1, pattern=_IDENT_RE)
    logical_type: PortableLogicalType
    nullable: bool = True
    is_pii: bool = False
    expr: BusinessExprNode
    description: str | None = None


def _default_bv_physical_hints() -> PhysicalLayoutHints:
    return PhysicalLayoutHints(iceberg_tags={"zone": "Z3", "sat_kind": "BUSINESS_RULE"})


def _expected_parent_hk_col(parent_name: str) -> str:
    if parent_name.startswith("hub_"):
        return f"hk_{parent_name.removeprefix('hub_')}"
    if parent_name.startswith(("sal_", "hal_")):
        return f"hk_{parent_name}"
    return f"hk_{parent_name.removeprefix('lnk_').removeprefix('t_lnk_')}"


def _validate_predicate_aliases(
    node: PredicateNode,
    declared_aliases: set[str],
    ctx: str,
) -> None:
    if isinstance(node, PredicateBranch):
        for child in node.children:
            _validate_predicate_aliases(child, declared_aliases, ctx)
        return
    if isinstance(node, PredicateLeaf) and "." in node.column:
        parts = node.column.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(f"{ctx}: invalid qualified predicate column {node.column!r}")
        if parts[0] not in declared_aliases:
            raise ValueError(
                f"{ctx}: predicate column {node.column!r} references undeclared alias {parts[0]!r}"
            )


def _validate_expr_aliases(
    node: BusinessExprNode,
    declared_aliases: set[str],
    ctx: str,
) -> None:
    if isinstance(node, ColRefExpr):
        if node.source_alias not in declared_aliases:
            raise ValueError(
                f"{ctx}: ColRefExpr references undeclared input alias {node.source_alias!r}"
            )
        return
    if isinstance(node, LiteralExpr):
        return
    if isinstance(node, BinaryArithExpr):
        _validate_expr_aliases(node.left, declared_aliases, ctx)
        _validate_expr_aliases(node.right, declared_aliases, ctx)
        return
    if isinstance(node, CoalesceExpr):
        for arg in node.args:
            _validate_expr_aliases(arg, declared_aliases, ctx)
        return
    if isinstance(node, CaseWhenExpr):
        for branch in node.branches:
            _validate_predicate_aliases(branch.when_predicate, declared_aliases, ctx)
            _validate_expr_aliases(branch.then_expr, declared_aliases, ctx)
        _validate_expr_aliases(node.else_expr, declared_aliases, ctx)
        return
    if isinstance(node, CastExpr):
        _validate_expr_aliases(node.expr, declared_aliases, ctx)


def _validate_bv_sat_spec(
    *,
    sat_name: str,
    parent_name: str,
    parent_hk_col: str,
    inputs: list[BusinessSatInputSpec],
    filter_predicate: PredicateNode | None,
    computed_fields: list[BusinessComputedFieldSpec],
) -> None:
    seen_aliases_cf: set[str] = set()
    declared_aliases: set[str] = set()
    anchors: list[BusinessSatInputSpec] = []
    for inp in inputs:
        alias_cf = inp.alias.casefold()
        if alias_cf in seen_aliases_cf:
            raise ValueError(f"{sat_name}: duplicate input alias {inp.alias!r}")
        seen_aliases_cf.add(alias_cf)
        declared_aliases.add(inp.alias)
        if inp.join_kind == "ANCHOR":
            anchors.append(inp)

    if len(anchors) != 1:
        raise ValueError(
            f"{sat_name}: requires exactly 1 input with join_kind='ANCHOR', found {len(anchors)}"
        )
    if anchors[0].entity_name != parent_name:
        raise ValueError(
            f"{sat_name}: ANCHOR input entity_name {anchors[0].entity_name!r} "
            f"must match parent_name {parent_name!r}"
        )

    reserved_cf = {parent_hk_col.casefold(), "load_dts", "rec_src", "hash_diff"}
    seen_fields_cf: set[str] = set()
    for cf in computed_fields:
        fname_cf = cf.name.casefold()
        if fname_cf in reserved_cf:
            raise ValueError(
                f"{sat_name}: computed field {cf.name!r} collides with reserved Vault column"
            )
        if fname_cf in seen_fields_cf:
            raise ValueError(f"{sat_name}: duplicate computed field {cf.name!r}")
        seen_fields_cf.add(fname_cf)

    if filter_predicate is not None:
        _validate_predicate_aliases(filter_predicate, declared_aliases, sat_name)
    for cf in computed_fields:
        _validate_expr_aliases(cf.expr, declared_aliases, f"{sat_name}.{cf.name}")


class DraftBusinessRuleSatSpec(StrictModel):
    """Pre-L1 Draft specification for a Zone-3 Business Vault rule Satellite (bv_sat_*)."""

    sat_name: str = Field(min_length=1, pattern=r"^bv_sat_[a-z0-9_]+$")
    parent_name: str = Field(min_length=1, pattern=r"^(?:hub|lnk|sal|hal|t_lnk)_[a-z0-9_]+$")
    rule_id: str = Field(min_length=1)
    inputs: list[BusinessSatInputSpec] = Field(min_length=1)
    filter_predicate: PredicateNode | None = None
    computed_fields: list[BusinessComputedFieldSpec] = Field(min_length=1)
    rationale: str = ""

    @model_validator(mode="after")
    def _validate_draft_bv_sat(self) -> DraftBusinessRuleSatSpec:
        """Validate anchor, alias uniqueness, col refs, and computed field names."""
        _validate_bv_sat_spec(
            sat_name=self.sat_name,
            parent_name=self.parent_name,
            parent_hk_col=_expected_parent_hk_col(self.parent_name),
            inputs=self.inputs,
            filter_predicate=self.filter_predicate,
            computed_fields=self.computed_fields,
        )
        return self


class DraftMartViewSpec(StrictModel):
    """Compact draft Zone-3/Z4 mart declaration emitted by Stage-3B synthesis."""

    mart_name: str = Field(min_length=1)
    zone_id: Literal["Z3", "Z4"] = "Z4"
    view_kind: Literal["CURRENT", "ESAT_INTERVALS"] = "CURRENT"
    root_entity: str = Field(min_length=1)
    joined_entities: list[str] = Field(default_factory=list)
    select_exprs: dict[str, str] = Field(default_factory=dict)
    dedup_field_specs: list[str] = Field(default_factory=list)


class BusinessRuleSatSpec(StrictModel):
    """Certified Zone-3 Business Vault rule Satellite specification (bv_sat_*)."""

    sat_name: str = Field(min_length=1, pattern=r"^bv_sat_[a-z0-9_]+$")
    zone_id: Literal["Z3"] = "Z3"
    parent_name: str = Field(min_length=1, pattern=r"^(?:hub|lnk|sal|hal|t_lnk)_[a-z0-9_]+$")
    parent_hk_col: str = Field(min_length=1, pattern=r"^hk_[a-z0-9_]+$")
    rule_id: str = Field(min_length=1)
    inputs: list[BusinessSatInputSpec] = Field(min_length=1)
    filter_predicate: PredicateNode | None = None
    computed_fields: list[BusinessComputedFieldSpec] = Field(min_length=1)
    columns: list[IRField] = Field(default_factory=list)
    physical_hints: PhysicalLayoutHints = Field(default_factory=_default_bv_physical_hints)
    rationale: str = ""

    @model_validator(mode="after")
    def _validate_certified_bv_sat(self) -> BusinessRuleSatSpec:
        """Validate inputs, col refs, computed_fields, and monotonic field_ids."""
        _validate_bv_sat_spec(
            sat_name=self.sat_name,
            parent_name=self.parent_name,
            parent_hk_col=self.parent_hk_col,
            inputs=self.inputs,
            filter_predicate=self.filter_predicate,
            computed_fields=self.computed_fields,
        )
        if self.columns:
            _assert_monotonic_field_ids(self.columns, f"BusinessRuleSatSpec({self.sat_name})")
        return self


__all__ = [
    "BinaryArithExpr",
    "BusinessComputedFieldSpec",
    "BusinessExprNode",
    "BusinessRuleSatSpec",
    "BusinessSatInputSpec",
    "CaseWhenBranch",
    "CaseWhenExpr",
    "CastExpr",
    "CoalesceExpr",
    "ColRefExpr",
    "DraftBusinessRuleSatSpec",
    "DraftMartViewSpec",
    "LiteralExpr",
]
