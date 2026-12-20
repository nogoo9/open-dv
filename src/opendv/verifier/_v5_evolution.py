"""Gate V5: EvolutionLockSpec parity (DV-EVO-001..004, 006..008), cold-start guard, DV-AP-010.

Note: Legacy EVO-05 incompatible type changes are enforced by DV-EVO-007, and Raw Vault DML
immutability (EVO-05 / INV-01 in legacy docs) is enforced in Gate V6 by DV-AST-002..004 /
EVAL-AST-01.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from opendv.models.conformance import (
    EnterpriseConformancePack,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.evolution_lock import (
    EvolutionLockSpec,
    LockedHubGrainSpec,
    LockedLinkGrainSpec,
    LockedSatelliteSpec,
)
from opendv.models.policy import CEGAR_POLICY_SPECS, CegarPolicy
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    StagingViewSpec,
)
from opendv.verifier._l1_drift_and_bucket_a import is_lossless_type_widening
from opendv.verifier._v5_lock_specs import (
    collect_hub_grain_violations,
    collect_hwm_violations,
    collect_link_grain_violations,
    collect_staging_bk_soft_null_msgs,
    extract_locked_hub_grain,
    extract_locked_link_grain,
    extract_locked_sat_spec,
)
from opendv.verifier._v25_conf_rules import verify_v5_conformance

_FORBIDDEN_Z1_EXPR_RE = re.compile(
    r"(?i)(?:\bJOIN\b|\bGROUP\s+BY\b|\bHAVING\b|\bWHERE\b|\bCASE\b[\s\S]*?\bWHEN\b|\bUNION\b)"
)


def _diag(
    rule_id: str,
    severity: str,
    entity_name: str,
    message: str,
) -> VerifierDiagnostic:
    sev = severity if severity in ("BLOCKER", "ERROR", "WARN", "ADVISORY") else "ERROR"
    return VerifierDiagnostic(
        gate="V5",
        rule_id=rule_id,
        severity=sev,  # type: ignore[arg-type]
        entity_name=entity_name,
        waivable=False,
        message=message,
    )


def _blk(
    diags: list[VerifierDiagnostic],
    rule_id: str,
    entity_name: str,
    message: str,
) -> None:
    diags.append(_diag(rule_id, "BLOCKER", entity_name, message))


def _verify_hub_locks(
    locks: EvolutionLockSpec,
    *,
    hubs_by_name: Mapping[str, CertifiedHubSpec],
    prior_hubs: Mapping[str, CertifiedHubSpec],
    prior_ir: CertifiedVaultIR | None,
    stg_by_table: Mapping[str, StagingViewSpec],
) -> list[VerifierDiagnostic]:
    """Verify locked Hub existence, BK grain/order, KeyTier, BKCC, soft-nulls, and BK types."""
    diags: list[VerifierDiagnostic] = []
    for hub_name in dict.fromkeys([*locks.locked_hub_specs, *locks.locked_hub_bks]):
        hub = hubs_by_name.get(hub_name)
        if hub is None:
            _blk(diags, "DV-EVO-002", hub_name, f"Locked Hub {hub_name} deleted.")
            continue

        h_spec: LockedHubGrainSpec | None = locks.locked_hub_specs.get(hub_name)
        if h_spec is None and hub_name in prior_hubs:
            h_spec = extract_locked_hub_grain(prior_hubs[hub_name], prior_ir)

        if h_spec is None:
            actual_bks = sorted({bk.col_name for bk in hub.business_keys})
            expected_bks = sorted(set(locks.locked_hub_bks.get(hub_name, ())))
            if expected_bks != actual_bks:
                _blk(
                    diags,
                    "DV-EVO-003",
                    hub_name,
                    f"Locked Hub {hub_name} BKs mutated: {expected_bks} != {actual_bks}.",
                )
            for bk in hub.business_keys:
                for msg in collect_staging_bk_soft_null_msgs(
                    hub_name, bk.table_id, (bk.col_name,), stg_by_table,
                    locks.locked_source_columns,
                ):
                    _blk(diags, "DV-EVO-003", hub_name, msg)
            continue

        for msg in collect_hub_grain_violations(
            hub, h_spec, stg_by_table, locks.locked_source_columns
        ):
            _blk(diags, "DV-EVO-003", hub_name, msg)

        for col in hub.columns:
            if col.name in h_spec.bk_types:
                old_bt = h_spec.bk_types[col.name]
                if old_bt != col.logical_type and not is_lossless_type_widening(
                    old_bt, col.logical_type
                ):
                    _blk(
                        diags,
                        "DV-EVO-007",
                        hub_name,
                        f"Locked Hub {hub_name} BK {col.name} narrowed type.",
                    )
    return diags


def _verify_link_locks(
    locks: EvolutionLockSpec,
    *,
    links_by_name: Mapping[str, CertifiedLinkSpec],
    prior_links: Mapping[str, CertifiedLinkSpec],
) -> list[VerifierDiagnostic]:
    """Verify locked Link existence, grain/order/role/BKCC/nullability, and participant_specs."""
    diags: list[VerifierDiagnostic] = []
    for link_name in dict.fromkeys([*locks.locked_link_specs, *locks.locked_links]):
        lnk = links_by_name.get(link_name)
        if lnk is None:
            _blk(diags, "DV-EVO-002", link_name, f"Locked Link {link_name} deleted.")
            continue

        l_spec: LockedLinkGrainSpec | None = locks.locked_link_specs.get(link_name)
        if l_spec is None and link_name in prior_links:
            l_spec = extract_locked_link_grain(prior_links[link_name])

        if l_spec is None:
            actual_hubs = sorted({p.hub_name for p in lnk.participants})
            expected_hubs = sorted(set(locks.locked_links.get(link_name, ())))
            if expected_hubs != actual_hubs:
                _blk(
                    diags,
                    "DV-EVO-004",
                    link_name,
                    f"Locked Link {link_name} participants mutated: "
                    f"{expected_hubs} != {actual_hubs}.",
                )
            continue

        for msg in collect_link_grain_violations(lnk, l_spec):
            _blk(diags, "DV-EVO-004", link_name, msg)
    return diags


def _locked_sat_names(
    locks: EvolutionLockSpec,
    *,
    has_active_locks: bool,
    prior_sats: Mapping[str, CertifiedSatelliteSpec],
) -> dict[str, None]:
    return dict.fromkeys(
        [
            *locks.locked_sat_specs,
            *locks.locked_sat_hash_diffs,
            *(prior_sats if (not locks.locked_sat_specs and has_active_locks) else ()),
        ]
    )


def _check_sat_attr_evolution(
    sat: CertifiedSatelliteSpec,
    s_spec: LockedSatelliteSpec,
) -> list[VerifierDiagnostic]:
    diags: list[VerifierDiagnostic] = []
    attr_names = {a.name for a in sat.attributes}
    fields = [
        *((a.name, a.logical_type, a.nullable) for a in sat.attributes),
        *(
            (c.name, c.logical_type, c.nullable)
            for c in sat.columns
            if c.name not in attr_names and c.name in s_spec.attr_types
        ),
    ]
    for name, ltype, nullable in fields:
        old_t = s_spec.attr_types.get(name)
        if old_t is not None and old_t != ltype and not is_lossless_type_widening(old_t, ltype):
            _blk(diags, "DV-EVO-007", sat.sat_name, f"{sat.sat_name}.{name} narrowed type.")
        if s_spec.attr_nullability.get(name) is True and not nullable:
            _blk(diags, "DV-EVO-008", sat.sat_name, f"{sat.sat_name}.{name} tightened nullable.")
    return diags


def _verify_sat_locks(
    locks: EvolutionLockSpec,
    *,
    has_active_locks: bool,
    sats_by_name: Mapping[str, CertifiedSatelliteSpec],
    prior_sats: Mapping[str, CertifiedSatelliteSpec],
) -> list[VerifierDiagnostic]:
    """Verify locked Satellites (incl. ESAT) for deletion, grain, hash-diff, EXT, types, nulls."""
    diags: list[VerifierDiagnostic] = []
    for sat_name in _locked_sat_names(
        locks, has_active_locks=has_active_locks, prior_sats=prior_sats
    ):
        sat = sats_by_name.get(sat_name)
        if sat is None:
            _blk(diags, "DV-EVO-002", sat_name, f"Locked Satellite {sat_name} deleted.")
            continue

        s_spec: LockedSatelliteSpec | None = locks.locked_sat_specs.get(sat_name)
        if s_spec is None and sat_name in prior_sats:
            s_spec = extract_locked_sat_spec(prior_sats[sat_name])

        expected_cols = (
            set(s_spec.hash_diff_cols)
            if s_spec is not None
            else set(locks.locked_sat_hash_diffs.get(sat_name, ()))
        )
        actual_cols = {a.name for a in sat.attributes}
        missing = expected_cols - actual_cols
        added_in_place = actual_cols - expected_cols
        if missing:
            _blk(diags, "DV-EVO-004", sat_name, f"Sat {sat_name} dropped {sorted(missing)}.")
        if added_in_place:
            _blk(
                diags,
                "DV-EVO-006",
                sat_name,
                f"Sat {sat_name} added {sorted(added_in_place)} in-place.",
            )

        if s_spec is None:
            if (sat.sat_kind == "EXT" or sat.extends_sat_name is not None) and (
                not sat.extends_sat_name or sat.companion_epoch is None
            ):
                _blk(diags, "DV-EVO-006", sat_name, f"EXT {sat_name} missing base/epoch.")
            continue

        if (
            sat.sat_kind != s_spec.sat_kind
            or sat.parent_name != s_spec.parent_name
            or tuple(sat.driving_keys) != s_spec.driving_keys
            or sat.is_bitemporal != s_spec.is_bitemporal
            or sat.applied_dts_col != s_spec.applied_dts_col
            or tuple(sat.child_dependent_keys) != s_spec.child_dependent_keys
        ):
            _blk(diags, "DV-EVO-004", sat_name, f"Sat {sat_name} structural/temporal mutated.")
        if (s_spec.sat_kind == "EXT" or s_spec.extends_sat_name is not None) and (
            sat.companion_epoch != s_spec.companion_epoch
            or sat.extends_sat_name != s_spec.extends_sat_name
        ):
            _blk(diags, "DV-EVO-006", sat_name, f"Retained EXT {sat_name} mutated epoch/base.")
        diags.extend(_check_sat_attr_evolution(sat, s_spec))
    return diags


def _verify_new_ext_satellite(
    sat: CertifiedSatelliteSpec,
    locks: EvolutionLockSpec,
    *,
    sats_by_name: Mapping[str, CertifiedSatelliteSpec],
    prior_sats: Mapping[str, CertifiedSatelliteSpec],
) -> list[VerifierDiagnostic]:
    """Verify Wave-N+1 new companion EXT Satellite epoch monotonicity and MAS CDK inheritance."""
    diags: list[VerifierDiagnostic] = []
    if not sat.extends_sat_name or sat.companion_epoch is None:
        _blk(diags, "DV-EVO-006", sat.sat_name, f"EXT {sat.sat_name} needs base and epoch.")
    else:
        prev_epoch = locks.sat_epochs.get(sat.extends_sat_name, 1)
        if sat.companion_epoch <= prev_epoch:
            _blk(
                diags,
                "DV-EVO-006",
                sat.sat_name,
                f"EXT {sat.sat_name} epoch={sat.companion_epoch} <= prior {prev_epoch}.",
            )
    if sat.extends_sat_name:
        base_is_mas = False
        base_cdks: tuple[str, ...] = ()
        if sat.extends_sat_name in locks.locked_sat_specs:
            base_spec = locks.locked_sat_specs[sat.extends_sat_name]
            base_is_mas = base_spec.sat_kind == "MAS" or bool(base_spec.child_dependent_keys)
            base_cdks = base_spec.child_dependent_keys
        else:
            base_sat = prior_sats.get(sat.extends_sat_name) or sats_by_name.get(
                sat.extends_sat_name
            )
            if base_sat is not None:
                base_is_mas = base_sat.sat_kind == "MAS" or bool(
                    base_sat.child_dependent_keys
                )
                base_cdks = tuple(base_sat.child_dependent_keys)
        if base_is_mas and tuple(sat.child_dependent_keys) != base_cdks:
            _blk(
                diags,
                "DV-EVO-006",
                sat.sat_name,
                f"MAS EXT {sat.sat_name} mutated child_dependent_keys.",
            )
    return diags


def verify_v5_evolution(
    ir: CertifiedVaultIR,
    *,
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
    cold_start_requested: bool = False,
    policy: CegarPolicy = "balanced",
    blocking_v6b_rules: frozenset[str] | None = None,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> list[VerifierDiagnostic]:
    """Run Gate V5 evolution lock checks (DV-EVO-001..004, 006..008) and IR-only DV-AP-010."""
    diags: list[VerifierDiagnostic] = []
    policy_spec = CEGAR_POLICY_SPECS[policy]
    eff_blocking = (
        policy_spec.blocking_v6b_rules if blocking_v6b_rules is None else blocking_v6b_rules
    )
    ap10_sev = (
        "ERROR"
        if ("DV-AP-010" in eff_blocking or policy_spec.require_zero_unwaived_v6b)
        else "ADVISORY"
    )

    z2_sat_sigs: dict[tuple[str, str, tuple[str, ...]], str] = {
        (sat.parent_name, sat.source_table_id, tuple(sorted(a.name for a in sat.attributes))): (
            sat.sat_name
        )
        for sat in ir.satellites
        if sat.zone_id == "Z2" and sat.sat_kind == "STANDARD"
    }
    for sat in ir.satellites:
        if sat.zone_id == "Z3" and sat.sat_kind == "STANDARD":
            sig = (
                sat.parent_name,
                sat.source_table_id,
                tuple(sorted(a.name for a in sat.attributes)),
            )
            if sig in z2_sat_sigs:
                diags.append(
                    _diag(
                        "DV-AP-010",
                        ap10_sev,
                        sat.sat_name,
                        f"Z3 Satellite {sat.sat_name} mirrors Z2 {z2_sat_sigs[sig]} 1:1.",
                    )
                )

    for stg in ir.staging_views:
        if not stg.source_id or not stg.source_table_id:
            diags.append(
                _diag(
                    "DV-AP-010",
                    ap10_sev,
                    stg.view_name,
                    f"StagingViewSpec {stg.view_name} must bind 1 source_id and source_table_id.",
                )
            )
        for target_col, expr in stg.col_lineage_mappings.items():
            if _FORBIDDEN_Z1_EXPR_RE.search(expr):
                diags.append(
                    _diag(
                        "DV-AP-010",
                        ap10_sev,
                        stg.view_name,
                        f"Z1 {stg.view_name}.{target_col} leaks soft SQL ({expr!r}).",
                    )
                )

    diags.extend(
        verify_v5_conformance(
            ir,
            conformance_pack=conformance_pack,
            mounted_contracts=mounted_contracts,
            logical_ports=logical_ports,
            locks=locks,
            prior_ir=prior_ir,
        )
    )

    if locks is None:
        return diags

    has_active_locks = bool(
        locks.locked_hub_bks
        or locks.locked_links
        or locks.locked_sat_hash_diffs
        or locks.locked_hub_specs
        or locks.locked_link_specs
        or locks.locked_sat_specs
    )
    if cold_start_requested and has_active_locks:
        _blk(
            diags,
            "DV-EVO-002",
            "__cold_start__",
            f"__cold_start__ forbidden while Wave {locks.wave_number} locks are active.",
        )

    if (
        ir.seed_records.unknown_hk_hex != "0" * 64
        or ir.seed_records.error_hk_hex != "f" * 64
        or ir.seed_records.ghost_load_dts != "1900-01-01T00:00:00Z"
    ):
        _blk(
            diags,
            "DV-EVO-001",
            "seed_records",
            "SeedRecordsSpec sentinel keys or ghost timestamp mutated across wave.",
        )

    hubs_by_name = {h.hub_name: h for h in ir.hubs}
    links_by_name = {lnk.link_name: lnk for lnk in ir.links}
    sats_by_name = {s.sat_name: s for s in ir.satellites}
    stg_by_table = {stg.source_table_id: stg for stg in ir.staging_views}
    prior_hubs = {h.hub_name: h for h in prior_ir.hubs} if prior_ir is not None else {}
    prior_links = {lnk.link_name: lnk for lnk in prior_ir.links} if prior_ir is not None else {}
    prior_sats = {s.sat_name: s for s in prior_ir.satellites} if prior_ir is not None else {}

    diags.extend(
        _verify_hub_locks(
            locks,
            hubs_by_name=hubs_by_name,
            prior_hubs=prior_hubs,
            prior_ir=prior_ir,
            stg_by_table=stg_by_table,
        )
    )
    diags.extend(
        _verify_link_locks(locks, links_by_name=links_by_name, prior_links=prior_links)
    )
    diags.extend(
        _verify_sat_locks(
            locks,
            has_active_locks=has_active_locks,
            sats_by_name=sats_by_name,
            prior_sats=prior_sats,
        )
    )

    locked_sat_names = _locked_sat_names(
        locks, has_active_locks=has_active_locks, prior_sats=prior_sats
    )
    for sat in ir.satellites:
        if sat.sat_name in locked_sat_names:
            continue
        if sat.sat_kind == "EXT" or sat.extends_sat_name is not None:
            diags.extend(
                _verify_new_ext_satellite(
                    sat, locks, sats_by_name=sats_by_name, prior_sats=prior_sats
                )
            )
        if sat.sat_name in prior_sats:
            p_spec = extract_locked_sat_spec(prior_sats[sat.sat_name])
            if (
                p_spec.sat_kind == "MAS" or bool(p_spec.child_dependent_keys)
            ) and tuple(sat.child_dependent_keys) != p_spec.child_dependent_keys:
                _blk(
                    diags,
                    "DV-EVO-004",
                    sat.sat_name,
                    f"Retained Satellite {sat.sat_name} mutated child_dependent_keys.",
                )
            diags.extend(_check_sat_attr_evolution(sat, p_spec))

    for entity_name, msg in collect_hwm_violations(ir, locks, prior_ir):
        _blk(diags, "DV-EVO-006", entity_name, msg)

    return diags


__all__ = ["verify_v5_evolution"]
