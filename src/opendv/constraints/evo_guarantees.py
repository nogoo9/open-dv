"""EVO-01..08 safe non-breaking evolution guarantees catalog (Layer 2)."""

from __future__ import annotations

from opendv.models.constraints import EvoGuaranteeItem, EvoRuleId
from opendv.models.vault_ir_certified import CertifiedVaultIR

_EVO_TITLES_AND_MECHANISMS: dict[EvoRuleId, tuple[str, str]] = {
    "EVO-01": (
        "Add New Source Columns to New Satellite",
        "Routes additive attributes to companion/new Satellite without altering existing Hubs.",
    ),
    "EVO-02": (
        "Attach New Source Feeds via Multi-Source Links",
        "Links new source Systems to locked Hubs while keeping prior feeds untouched.",
    ),
    "EVO-03": (
        "Version Descriptive History Without Overwrites",
        "Tracks attribute changes via insert-only Satellites and load_dts.",
    ),
    "EVO-04": (
        "Add New Business Entities & Relationships",
        "Appends new Hubs and Links alongside locked entities with zero schema break.",
    ),
    "EVO-05": (
        "Isolate PII Separately for Erasure & Masking",
        "Segregates regulated columns into sat_*_pii for selective purge or masking.",
    ),
    "EVO-06": (
        "Split Widening Satellites Across Companion Epochs",
        "Allocates new sat_ext companion tables while freezing prior hash diffs.",
    ),
    "EVO-07": (
        "Rebuild PIT & Bridge Query Accelerator Views",
        "Recomputes Zone Z3 PIT/Bridge indexes from immutable Zone Z2 base tables.",
    ),
    "EVO-08": (
        "Refresh Zone Z4 Information Mart Views",
        "Projects updated Current & Bitemporal views without migrating historical tables.",
    ),
}


def _entities_for_evo(evo_id: EvoRuleId, ir: CertifiedVaultIR) -> list[str]:
    if evo_id in ("EVO-01", "EVO-03", "EVO-06"):
        return [s.sat_name for s in ir.satellites if s.sat_kind != "PII"] + [
            b.sat_name for b in ir.business_rule_sats
        ]
    if evo_id in ("EVO-02", "EVO-04"):
        return [h.hub_name for h in ir.hubs]
    if evo_id == "EVO-05":
        return [s.sat_name for s in ir.satellites if s.sat_kind == "PII"]
    if evo_id == "EVO-07":
        return [pb.object_name for pb in ir.pit_bridges]
    return [m.view_name for m in ir.information_marts]


def build_evo_guarantees(ir: CertifiedVaultIR) -> list[EvoGuaranteeItem]:
    """Populate EVO-01..08 safe absorption guarantees mapped to IR entities."""
    return [
        EvoGuaranteeItem(
            evo_id=evo_id,
            title=title,
            mechanism=mechanism,
            applies_to_entities=_entities_for_evo(evo_id, ir),
        )
        for evo_id, (title, mechanism) in _EVO_TITLES_AND_MECHANISMS.items()
    ]


def get_evo_catalog() -> list[EvoGuaranteeItem]:
    """Return static EVO-01..08 catalog specification without IR entity bindings."""
    return [
        EvoGuaranteeItem(evo_id=evo_id, title=title, mechanism=mechanism)
        for evo_id, (title, mechanism) in _EVO_TITLES_AND_MECHANISMS.items()
    ]
