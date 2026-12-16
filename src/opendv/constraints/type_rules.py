"""Deterministic numeric precision & closed-enum lock-in rules (`CON-TYP-001..002`)."""

from __future__ import annotations

from typing import Final

from opendv.constraints._catalog import build_finding
from opendv.models.constraints import ConstraintFinding
from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import VaultSignalIndex, resolve_dv_entity_role

_MIN_DECIMAL_PRECISION: Final[int] = 18


def is_narrow_numeric_type(logical_type: PortableLogicalType) -> bool:
    """Return True for INT32 or DecimalType(precision < 18), excluding floats and INT64."""
    if logical_type == "INT32":
        return True
    return isinstance(logical_type, DecimalType) and logical_type.precision < _MIN_DECIMAL_PRECISION


def evaluate_type_rules(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    """Evaluate CON-TYP-001 (narrow numerics) and CON-TYP-002 (closed reference enums)."""
    _ = signal_index
    findings: list[ConstraintFinding] = []
    for sat in ir.satellites:
        role = resolve_dv_entity_role(sat)
        for attr in sat.attributes:
            if not is_narrow_numeric_type(attr.logical_type):
                continue
            type_label = (
                f"DECIMAL({attr.logical_type.precision},{attr.logical_type.scale})"
                if isinstance(attr.logical_type, DecimalType)
                else str(attr.logical_type)
            )
            findings.append(
                build_finding(
                    "CON-TYP-001",
                    kind="RISK",
                    entity_name=sat.sat_name,
                    entity_role=role,
                    attribute_name=attr.name,
                    signal_source="structural",
                    title=f"Narrow numeric type {type_label} on {sat.sat_name}.{attr.name}",
                    summary=(
                        f"Attribute {sat.sat_name}.{attr.name} uses {type_label}, which may "
                        "overflow if quantities or currency totals grow."
                    ),
                    breaking_business_shape=(
                        "Transaction volumes or currency values exceed configured precision bounds."
                    ),
                    impact="Numeric overflow during downstream inserts or schema widening churn.",
                    recommended_action=(
                        "Widen numeric attributes to INT64 or DECIMAL(38, 10) before seal."
                    ),
                )
            )

    for ref in ir.reference_tables:
        if not ref.codes:
            continue
        findings.append(
            build_finding(
                "CON-TYP-002",
                kind="COMMITMENT",
                entity_name=ref.ref_name,
                entity_role="ref",
                attribute_name=ref.code_col,
                signal_source="structural",
                title=f"Reference table {ref.ref_name} locks {len(ref.codes)} enum codes",
                summary=f"Reference enum {ref.ref_name} fixed at {len(ref.codes)} known codes.",
                breaking_business_shape=(
                    "Upstream systems introduce unmapped status or category codes."
                ),
                impact="Unrecognized codes route to default/unknown buckets unless extended.",
                recommended_action=(
                    "Confirm code list coverage or add additive code handling in next wave."
                ),
            )
        )
    return findings
