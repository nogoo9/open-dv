"""Deterministic Vault fragility surface projection for V7/V8 prompts and analysis."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from opendv.constraints._catalog import MAS_COL_RE, TEMP_COL_RE, VALIDITY_TEMPORAL_ROLES
from opendv.constraints.type_rules import is_narrow_numeric_type
from opendv.models.domain_packs import is_candidate_alt_bk_column
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.modeling_preferences import SURROGATE_BK_RE, FragilitySurfaceSummary
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile, TableProfile
from opendv.models.vault_ir import DecimalType
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import build_vault_signal_index

_SURROGATE_ALT_CUTOFF: Final[float] = 0.75


def _sorted_tables(profiles: Sequence[SourceProfile]) -> list[TableProfile]:
    return [
        tbl
        for prof in sorted(profiles, key=lambda x: x.source_id)
        for tbl in sorted(prof.tables, key=lambda x: x.table_id)
    ]


def scan_fragility_surface(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None = None,
    ontology: GraphAOntology | None = None,
    *,
    compact_limit_per_kind: int | None = None,
) -> FragilitySurfaceSummary:
    """Scan CertifiedVaultIR, Graph B profiles, locks, and optional GraphAOntology."""
    cap = max(0, compact_limit_per_kind) if compact_limit_per_kind is not None else None
    signal_index = build_vault_signal_index(ir, profiles, ontology, locks)
    tmap = {"TIER_3_LOCAL_SCOPED": 0, "TIER_2_ENTERPRISE_SOR": 1}

    hubs: list[tuple[Any, str]] = [
        (
            (
                tmap.get(h.key_tier, 2),
                not any(SURROGATE_BK_RE.search(b.col_name) for b in bks),
                s,
            ),
            s,
        )
        for h in ir.hubs
        if not h.is_planned_concept
        for bks in (h.business_keys,)
        for s in (f"{h.hub_name}({h.key_tier}):{','.join(b.col_name for b in bks)}",)
    ]
    if locks is not None:
        hubs += [
            ((3, True, s), s)
            for hn, cols in sorted(locks.locked_hub_bks.items())
            for s in (f"LOCKED:{hn}:{','.join(cols)}",)
        ]

    links: list[tuple[Any, str]] = [
        ((-len(ps), not any(p.is_nullable for p in ps), s), s)
        for k in ir.links
        for ps in (k.participants,)
        for s in (
            f"{k.link_name}[{k.link_kind}]:"
            f"{','.join(f'{p.role_name}->{p.hub_name}' for p in ps)}",
        )
    ]

    sas: list[tuple[Any, str]] = []
    narrow: list[tuple[Any, str]] = []
    gaps: list[tuple[Any, str]] = []
    for sat in ir.satellites:
        sn, attrs = sat.sat_name, sat.attributes
        if sat.sat_kind == "STANDARD" and not sat.child_dependent_keys:
            v, n = f"{sn}->{sat.parent_name}", -len(attrs)
            has_ont_mas = any(
                (b := signal_index.bindings_by_table_col.get((sat.source_table_id, a.name)))
                is not None
                and any(tag.lower() == "multi_active" for tag in b[0].governance_tags)
                for a in attrs
            )
            sas.append(
                ((not has_ont_mas, not any(MAS_COL_RE.search(a.name) for a in attrs), n, v), v)
            )
            if not sat.is_bitemporal and not sat.applied_dts_col:
                has_ont_temp = any(
                    (b := signal_index.bindings_by_table_col.get((sat.source_table_id, a.name)))
                    is not None
                    and b[1] is not None
                    and b[1].temporal_role in VALIDITY_TEMPORAL_ROLES
                    for a in attrs
                )
                gaps.append(
                    (
                        (
                            not has_ont_temp,
                            not any(TEMP_COL_RE.search(a.name) for a in attrs),
                            n,
                            sn,
                        ),
                        sn,
                    )
                )
        for attr in attrs:
            lt = attr.logical_type
            if is_narrow_numeric_type(lt):
                pr = lt.precision if isinstance(lt, DecimalType) else 19
                ref = f"{sn}.{attr.name}"
                narrow.append(((pr, ref), ref))

    modeled_bks = {b.col_name for h in ir.hubs for b in h.business_keys}
    alts: list[tuple[Any, str]] = []
    for tbl in _sorted_tables(profiles):
        for col in tbl.columns:
            cn = col.col_name
            if cn in modeled_bks:
                continue
            binding = signal_index.bindings_by_table_col.get((tbl.table_id, cn))
            ont_bk = bool(
                binding is not None and binding[1] is not None and binding[1].is_business_key
            )
            if not (ont_bk or col.is_pk or is_candidate_alt_bk_column(cn) or cn.endswith("_id")):
                continue
            ref = f"{tbl.table_id}.{cn}"
            tier_rank = (
                0
                if is_candidate_alt_bk_column(cn)
                else (1 if col.is_pk and col.surrogate_score < _SURROGATE_ALT_CUTOFF else 2)
            )
            alts.append(((not ont_bk, tier_rank, not col.is_pk, ref), ref))

    return FragilitySurfaceSummary(
        hub_bks=[v for _, v in sorted(hubs)][:cap],
        link_arities=[v for _, v in sorted(links)][:cap],
        single_active_sats=[v for _, v in sorted(sas)][:cap],
        narrow_numeric_cols=[v for _, v in sorted(narrow)][:cap],
        bitemporal_gaps=[v for _, v in sorted(gaps)][:cap],
        candidate_alt_bks=[v for _, v in sorted(alts)][:cap],
    )
