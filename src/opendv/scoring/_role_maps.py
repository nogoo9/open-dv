"""Static pillar role ownership, severity weights, and rule mappings."""

from __future__ import annotations

from typing import Final

from opendv.models.diagnostics import ConstraintSeverity, DiagnosticSeverity
from opendv.models.scoring import PillarId
from opendv.models.vault_signals import DefectFamily, DvEntityRole

PILLAR_ORDER: Final[tuple[PillarId, ...]] = (
    "structural_purity",
    "evolution",
    "auditability",
    "volatility_privacy",
    "temporal_query",
)
PILLAR_WEIGHTS: Final[dict[PillarId, float]] = {
    "structural_purity": 0.25,
    "evolution": 0.25,
    "auditability": 0.15,
    "volatility_privacy": 0.15,
    "temporal_query": 0.10,
    "verification": 0.10,
}
PILLAR_OWNED_ROLES: Final[dict[PillarId, frozenset[DvEntityRole]]] = {
    "structural_purity": frozenset(
        {
            "hub",
            "link",
            "t_link",
            "sal",
            "sat",
            "sat_ext",
            "sat_ai",
            "mas",
            "esat",
            "sat_pii",
            "pit",
            "bridge",
            "ref",
            "mart_view",
        }
    ),
    "evolution": frozenset({"hub", "link", "t_link", "sal", "sat", "sat_ext"}),
    "auditability": frozenset(
        {"sat", "sat_ext", "sat_ai", "mas", "esat", "sat_pii", "ref"}
    ),
    "volatility_privacy": frozenset({"sat", "sat_ext", "mas", "sat_pii"}),
    "temporal_query": frozenset(
        {"hub", "link", "sat", "esat", "pit", "bridge", "mart_view"}
    ),
}
SEVERITY_WEIGHTS: Final[dict[ConstraintSeverity, float]] = {
    "BLOCKER": 25.0,
    "HIGH": 15.0,
    "MEDIUM": 8.0,
    "LOW": 3.0,
    "INFO": 0.0,
}
SEVERITY_RANK: Final[dict[ConstraintSeverity, int]] = {
    "BLOCKER": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "LOW": 3,
    "INFO": 4,
}
DIAG_SEV_TO_CONSTRAINT: Final[dict[DiagnosticSeverity, ConstraintSeverity]] = {
    "BLOCKER": "BLOCKER",
    "ERROR": "HIGH",
    "WARN": "MEDIUM",
    "ADVISORY": "INFO",
}
DEFECT_FAMILY_TO_PILLAR: Final[dict[DefectFamily, PillarId]] = {
    "HUB_KEY_TIER": "evolution",
    "DEMOTED_NATURAL_KEY": "evolution",
    "WEAK_DEPENDENT_HUB": "structural_purity",
    "LINK_ARITY": "structural_purity",
    "TRANSACTIONAL_LINK_MUTABILITY": "evolution",
    "OPTIONAL_LINK_ZERO_KEY_RISK": "structural_purity",
    "SAL_TEMPORAL_GAP": "evolution",
    "SINGLE_ACTIVE_SAT": "structural_purity",
    "FAT_OR_MIXED_VELOCITY_SAT": "volatility_privacy",
    "BITEMPORAL_GAP": "temporal_query",
    "QUERY_FANOUT_NO_PIT": "temporal_query",
    "NUMERIC_PRECISION": "volatility_privacy",
    "CLOSED_ENUM": "auditability",
}
BRK_TO_VERIFIER_RULES: Final[dict[str, frozenset[str]]] = {
    "BRK-01": frozenset({"DV-AP-003", "DV-AP-004"}),
    "BRK-02": frozenset({"DV-AP-002", "DV-AP-007"}),
    "BRK-03": frozenset(),
    "BRK-04": frozenset(),
    "BRK-05": frozenset({"DV-AP-003"}),
    "BRK-06": frozenset({"DV-AP-005", "DV-AP-012"}),
    "BRK-07": frozenset({"DV-AP-007", "DV-AP-008"}),
    "BRK-08": frozenset({"DV-AP-009", "ONT-AP-005"}),
}
BRK_TO_DEFECT_FAMILIES: Final[dict[str, frozenset[DefectFamily]]] = {
    "BRK-01": frozenset({"HUB_KEY_TIER", "DEMOTED_NATURAL_KEY", "WEAK_DEPENDENT_HUB"}),
    "BRK-02": frozenset(
        {"LINK_ARITY", "TRANSACTIONAL_LINK_MUTABILITY", "OPTIONAL_LINK_ZERO_KEY_RISK"}
    ),
    "BRK-02B": frozenset({"OPTIONAL_LINK_ZERO_KEY_RISK"}),
    "BRK-03": frozenset({"SINGLE_ACTIVE_SAT"}),
    "BRK-04": frozenset({"SINGLE_ACTIVE_SAT"}),
    "BRK-05": frozenset({"HUB_KEY_TIER"}),
    "BRK-06": frozenset(
        {"FAT_OR_MIXED_VELOCITY_SAT", "QUERY_FANOUT_NO_PIT", "NUMERIC_PRECISION", "CLOSED_ENUM"}
    ),
    "BRK-07": frozenset(
        {"BITEMPORAL_GAP", "SAL_TEMPORAL_GAP", "TRANSACTIONAL_LINK_MUTABILITY"}
    ),
}
_AUDITABILITY_RULES: Final[frozenset[str]] = frozenset(
    {
        "DV-COL-001",
        "DV-COL-002",
        "DV-STR-015",
        "DV-STR-020",
        "REDACTED_PLACEHOLDER_LEAK",
        "SPAN_HALLUCINATION",
        "ONT-BIND-UNBOUND-ATTR",
    }
)
_VOLATILITY_RULES: Final[frozenset[str]] = frozenset(
    {"DV-AP-009", "DV-AP-011", "ONT-AP-005", "DV-STR-021"}
)
_TEMPORAL_RULES: Final[frozenset[str]] = frozenset(
    {"DV-COL-012", "DV-COL-013", "DV-STR-023", "DV-AP-008", "DV-AP-012"}
)
_EVOLUTION_RULES: Final[frozenset[str]] = frozenset({"DV-AP-003", "DV-AP-007"})


def verifier_rule_pillar(rule_id: str, gate: str, defect_family: str) -> PillarId:
    """Resolve owning Pillar 1-5 for a symbolic VerifierDiagnostic rule."""
    if defect_family in DEFECT_FAMILY_TO_PILLAR:
        return DEFECT_FAMILY_TO_PILLAR[defect_family]
    if rule_id in _VOLATILITY_RULES:
        return "volatility_privacy"
    if rule_id in _TEMPORAL_RULES:
        return "temporal_query"
    if rule_id.startswith("DV-EVO-") or rule_id in _EVOLUTION_RULES:
        return "evolution"
    if gate == "V4" or rule_id in _AUDITABILITY_RULES:
        return "auditability"
    if gate == "V5":
        return "evolution"
    return "structural_purity"
