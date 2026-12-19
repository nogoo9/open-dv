"""Mounted contract & Logical Port resolvers, PIT/Bridge validation, and V1b Hub stubs.

Zero duckdb, sqlglot, opendv.sources, or opendv.storage imports (REQ-CORE-01 Layer-2a).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import GateId, KeyTierEnum, VerifierDiagnostic
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.vault_ir import PortableLogicalType, hub_canonical_bk_cols
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
)
from opendv.verifier._l1_drift_and_bucket_a import is_lossless_type_widening
from opendv.verifier._l1_overlay_helpers import merge_mounted_contracts
from opendv.verifier._v1_bridge_rules import (
    _validate_recursive_bridge_spec,
    validate_bridge_hop_chain,
)
from opendv.verifier._v5_lock_specs import extract_locked_hub_grain

_MOUNTED_LINK_PREFIXES = ("lnk_", "sal_", "hal_", "t_lnk_")
_CONTRACT_STATUS_RANK: dict[str, int] = {"SUPERSEDED": 0, "DEPRECATED": 1, "ACTIVE": 2}


def norm_bkcc(val: str | None) -> str | None:
    """Normalize a BKCC literal by stripping whitespace and uppercasing."""
    if val is None:
        return None
    stripped = val.strip().upper()
    return stripped or None


def contract_rank(hc: EnterpriseHubContractSpec) -> tuple[int, int]:
    """Rank contracts by epoch first, preferring ACTIVE > DEPRECATED > SUPERSEDED on ties."""
    return (hc.contract_epoch, _CONTRACT_STATUS_RANK.get(hc.status, 0))


def shared_binding_bkcc_conflicts(
    old_grain: LockedHubGrainSpec,
    new_grain: LockedHubGrainSpec,
) -> list[str]:
    """Return conflicts where identical table_id keys mutated BKCC literal or bkcc_col."""
    msgs: list[str] = []
    for tid in sorted(set(old_grain.bkcc_literals) & set(new_grain.bkcc_literals)):
        if norm_bkcc(old_grain.bkcc_literals[tid]) != norm_bkcc(new_grain.bkcc_literals[tid]):
            msgs.append(f"binding '{tid}' bkcc_literal mutated")
    for tid in sorted(set(old_grain.bkcc_cols) & set(new_grain.bkcc_cols)):
        if old_grain.bkcc_cols[tid] != new_grain.bkcc_cols[tid]:
            msgs.append(f"binding '{tid}' bkcc_col mutated")
    return msgs


def conf_diag(
    gate: GateId,
    rule_id: str,
    entity_name: str,
    message: str,
    *,
    concept_uri: str | None = None,
) -> VerifierDiagnostic:
    """Build a non-waivable BLOCKER diagnostic for conformance/mounted-ref rules."""
    return VerifierDiagnostic(
        gate=gate,
        rule_id=rule_id,
        severity="BLOCKER",
        entity_name=entity_name,
        concept_uri=concept_uri,
        waivable=False,
        message=message,
    )


def collect_effective_mounts_and_ports(
    ir: CertifiedVaultIR,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> tuple[list[MountedEntityContractSpec], list[LogicalPortContractSpec]]:
    """Merge IR and context mounted contracts and Logical Port declarations deterministically."""
    mounts = merge_mounted_contracts([*ir.mounted_contracts, *mounted_contracts])
    port_map: dict[tuple[str, str], LogicalPortContractSpec] = {}
    for lp in (*ir.logical_ports, *logical_ports):
        port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
    for mc in mounts:
        for lp in mc.logical_ports:
            port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
        if mc.hub_contract is not None:
            for lp in mc.hub_contract.exported_ports:
                port_map[(lp.upstream_project_id, lp.port_view_name)] = lp
    return mounts, [port_map[k] for k in sorted(port_map)]


def index_mounted_refs(
    ir: CertifiedVaultIR,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> tuple[set[str], set[str], dict[str, KeyTierEnum], set[str]]:
    """Return (mounted_hubs, mounted_links, mounted_hub_tiers, port_view_names)."""
    mounts, ports = collect_effective_mounts_and_ports(ir, mounted_contracts, logical_ports)
    hubs: set[str] = set()
    links: set[str] = set()
    tiers: dict[str, KeyTierEnum] = {}
    for mc in mounts:
        if mc.hub_contract is not None or mc.entity_name.startswith("hub_"):
            hubs.add(mc.entity_name)
            if mc.hub_contract is not None and mc.hub_contract.hub_name == mc.entity_name:
                tiers[mc.entity_name] = mc.hub_contract.grain_lock.key_tier
        elif mc.entity_name.startswith(_MOUNTED_LINK_PREFIXES):
            links.add(mc.entity_name)
    return hubs, links, tiers, {lp.port_view_name for lp in ports}


def mounted_hub_stubs_for_v1b(
    ir: CertifiedVaultIR,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    conformance_pack: EnterpriseConformancePack | None = None,
) -> list[CertifiedHubSpec]:
    """Return non-planned stub Hubs for mounted Enterprise Hubs so V1b recognizes them."""
    _ = conformance_pack
    local_names = {h.hub_name for h in ir.hubs}
    mounts, _ = collect_effective_mounts_and_ports(ir, mounted_contracts)
    stubs: list[CertifiedHubSpec] = []
    seen: set[str] = set()
    for mc in mounts:
        if mc.hub_contract is None or mc.entity_name in local_names or mc.entity_name in seen:
            continue
        seen.add(mc.entity_name)
        stubs.append(
            CertifiedHubSpec(
                hub_name=mc.entity_name,
                concept_uri=mc.hub_contract.concept_uri,
                key_tier=mc.hub_contract.grain_lock.key_tier,
                is_planned_concept=False,
                physical_hints=PhysicalLayoutHints(),
            )
        )
    return stubs


def _validate_mounted_pit(
    pb: PitBridgeSpec,
    hubs: Mapping[str, CertifiedHubSpec],
    links: Mapping[str, CertifiedLinkSpec],
    mounted_links: set[str],
    sats: Mapping[str, CertifiedSatelliteSpec],
    ports_by_name: Mapping[str, list[LogicalPortContractSpec]],
) -> list[VerifierDiagnostic]:
    name, root, diags = pb.object_name, pb.root_hub, []
    if pb.recursive_hal_link is not None or pb.max_recursion_depth is not None:
        diags.append(conf_diag("V1", "DV-STR-016", name, f"PIT {name} cannot recurse."))
    if pb.root_entity_kind == "LINK":
        lnk = links.get(root)
        if root in mounted_links and lnk is None:
            diags.append(
                conf_diag(
                    "V1", "DV-STR-016", name,
                    f"PIT {name} cannot root on mounted Link '{root}' without link metadata.",
                )
            )
        elif lnk is None or lnk.link_kind == "TRANSACTIONAL":
            diags.append(conf_diag("V1", "DV-STR-016", name, f"PIT {name} invalid Link '{root}'."))
    elif root not in hubs:
        diags.append(conf_diag("V1", "DV-STR-016", name, f"PIT {name} unknown Hub '{root}'."))
    if not pb.target_satellites_or_links:
        return [*diags, conf_diag("V1", "DV-STR-016", name, f"PIT {name} needs >= 1 target.")]
    for tgt in pb.target_satellites_or_links:
        if tgt in sats:
            sat = sats[tgt]
            if sat.parent_name != root:
                diags.append(
                    conf_diag("V1", "DV-STR-016", name, f"PIT {name} '{tgt}' parent != '{root}'.")
                )
            elif sat.sat_kind == "MAS" or bool(sat.child_dependent_keys):
                diags.append(
                    conf_diag("V1", "DV-STR-016", name, f"PIT {name} cannot target MAS '{tgt}'.")
                )
        elif tgt in ports_by_name:
            matches = ports_by_name[tgt]
            if len(matches) > 1:
                diags.append(
                    conf_diag(
                        "V1", "DV-STR-016", name,
                        f"PIT {name} ambiguous Logical Port '{tgt}' across upstream projects.",
                    )
                )
            elif matches[0].entity_name != root:
                diags.append(
                    conf_diag(
                        "V1", "DV-STR-016", name, f"PIT {name} port '{tgt}' entity != '{root}'."
                    )
                )
        else:
            diags.append(conf_diag("V1", "DV-STR-016", name, f"PIT {name} unknown Sat '{tgt}'."))
    return diags


def validate_pit_bridges_with_mounts(
    ir: CertifiedVaultIR,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> list[VerifierDiagnostic]:
    """Validate PITs and Bridges allowing mounted Hubs and vw_port_* Logical Ports.

    Mounted Links carry no participant/FK contract metadata in MountedEntityContractSpec yet,
    so Bridge hops, recursive_hal_link, Bridge targets, and PIT Link roots referencing a
    mounted Link fail closed with an explicit DV-STR-016 diagnostic instead of being stripped.
    """
    mounted_hubs, mounted_links, mounted_tiers, _ = index_mounted_refs(
        ir, mounted_contracts, logical_ports
    )
    _, ports = collect_effective_mounts_and_ports(ir, mounted_contracts, logical_ports)
    ports_by_name: dict[str, list[LogicalPortContractSpec]] = {}
    for lp in ports:
        ports_by_name.setdefault(lp.port_view_name, []).append(lp)
    hubs: dict[str, CertifiedHubSpec] = {h.hub_name: h for h in ir.hubs}
    for hn in mounted_hubs:
        hubs.setdefault(
            hn,
            CertifiedHubSpec(
                hub_name=hn,
                key_tier=mounted_tiers.get(hn, "TIER_2_ENTERPRISE_SOR"),
                is_planned_concept=False,
                physical_hints=PhysicalLayoutHints(),
            ),
        )
    links: dict[str, CertifiedLinkSpec] = {lk.link_name: lk for lk in ir.links}
    sats: dict[str, CertifiedSatelliteSpec] = {s.sat_name: s for s in ir.satellites}
    diags: list[VerifierDiagnostic] = []
    for pb in ir.pit_bridges:
        if pb.object_kind == "BRIDGE":
            mounted_hop_refs = [
                h.link_name
                for h in pb.hops
                if h.link_name in mounted_links and h.link_name not in links
            ]
            mounted_tgt_refs = [
                t for t in pb.target_satellites_or_links if t in mounted_links and t not in links
            ]
            if mounted_hop_refs or mounted_tgt_refs:
                for ml in dict.fromkeys([*mounted_hop_refs, *mounted_tgt_refs]):
                    diags.append(
                        conf_diag(
                            "V1", "DV-STR-016", pb.object_name,
                            f"Bridge {pb.object_name} cannot traverse mounted Link '{ml}' "
                            "without link contract metadata.",
                        )
                    )
            else:
                diags.extend(
                    validate_bridge_hop_chain(
                        pb.object_name,
                        pb.root_hub,
                        pb.hops,
                        hubs,
                        links,
                        target_satellites_or_links=pb.target_satellites_or_links,
                    )
                )
            if pb.recursive_hal_link is not None or pb.max_recursion_depth is not None:
                if (
                    pb.recursive_hal_link in mounted_links
                    and pb.recursive_hal_link not in links
                ):
                    diags.append(
                        conf_diag(
                            "V1", "DV-STR-016", pb.object_name,
                            f"Bridge {pb.object_name} cannot recurse on mounted Link "
                            f"'{pb.recursive_hal_link}' without link contract metadata.",
                        )
                    )
                else:
                    diags.extend(
                        _validate_recursive_bridge_spec(
                            pb.object_name,
                            pb.root_hub,
                            pb.recursive_hal_link,
                            pb.max_recursion_depth,
                            hubs,
                            links,
                        )
                    )
        else:
            diags.extend(_validate_mounted_pit(pb, hubs, links, mounted_links, sats, ports_by_name))
    return diags


def index_contract_hubs(
    conformance_pack: EnterpriseConformancePack | None,
    mounts: Sequence[MountedEntityContractSpec],
) -> tuple[
    dict[str, list[EnterpriseHubContractSpec]],
    dict[str, EnterpriseHubContractSpec],
]:
    """Index valid mounted and registry Hub contracts by name with precedence ranking."""
    mounted_by_name: dict[str, list[EnterpriseHubContractSpec]] = {}
    all_by_name: dict[str, list[EnterpriseHubContractSpec]] = {}
    if conformance_pack is not None:
        for hc in conformance_pack.hubs:
            all_by_name.setdefault(hc.hub_name, []).append(hc)
    for mc in mounts:
        if mc.hub_contract is not None and mc.hub_contract.hub_name == mc.entity_name:
            mounted_by_name.setdefault(mc.hub_contract.hub_name, []).append(mc.hub_contract)
            all_by_name.setdefault(mc.hub_contract.hub_name, []).append(mc.hub_contract)
    preferred = {hname: max(c_list, key=contract_rank) for hname, c_list in all_by_name.items()}
    return mounted_by_name, preferred


def grain_signature(
    grain: LockedHubGrainSpec,
    recipe: HashRecipeSpec | None,
) -> tuple[object, ...]:
    """Compare canonical Hub grain invariants (excluding table_id-keyed binding dicts)."""
    rec_sig: tuple[object, ...] | None = None
    if recipe is not None:
        rec_sig = (
            recipe.recipe_kind,
            norm_bkcc(recipe.bkcc_literal),
            recipe.bkcc_col,
            recipe.sort_alphabetically,
            recipe.is_optional_inapplicable,
            tuple(recipe.key_columns or recipe.source_columns),
        )
    return (
        grain.canonical_bk_tuple, grain.key_tier,
        tuple(sorted(grain.bk_types.items())), rec_sig,
    )


def compare_hub_to_contract(
    hub: CertifiedHubSpec,
    contract: EnterpriseHubContractSpec,
    ir: CertifiedVaultIR,
) -> list[str]:
    """Return DV-CONF-001 mismatch messages for a local Hub vs its EnterpriseHubContractSpec."""
    msgs: list[str] = []
    actual = extract_locked_hub_grain(hub, ir)
    locked = contract.grain_lock
    actual_bks = tuple(hub_canonical_bk_cols(hub))
    if locked.canonical_bk_tuple and actual_bks != locked.canonical_bk_tuple:
        msgs.append(f"canonical BK grain {actual_bks} != contract {locked.canonical_bk_tuple}")
    if hub.key_tier != locked.key_tier:
        msgs.append(f"key_tier {hub.key_tier} != contract {locked.key_tier}")
    has_typed_cols = bool(hub.columns or ir.bronze_tables or actual.bk_types)
    for col_name, exp_type in locked.bk_types.items():
        act_type = actual.bk_types.get(col_name)
        if act_type is None:
            if has_typed_cols:
                msgs.append(f"BK '{col_name}' missing logical type (contract expects {exp_type})")
        elif act_type != exp_type:
            msgs.append(f"BK '{col_name}' type {act_type} != contract {exp_type}")
    for tid, exp_lit in locked.bkcc_literals.items():
        if tid in actual.bkcc_literals and norm_bkcc(actual.bkcc_literals[tid]) != norm_bkcc(
            exp_lit
        ):
            msgs.append(f"binding '{tid}' bkcc_literal != contract {norm_bkcc(exp_lit)!r}")
    for tid, exp_col in locked.bkcc_cols.items():
        if tid in actual.bkcc_cols and actual.bkcc_cols[tid] != exp_col:
            msgs.append(f"binding '{tid}' bkcc_col {actual.bkcc_cols[tid]!r} != {exp_col!r}")
    c_rec, h_rec = contract.hash_recipe, hub.hash_recipe
    if h_rec is None:
        msgs.append("missing hash_recipe required by conformance contract")
    else:
        act_cols = tuple(h_rec.key_columns or h_rec.source_columns)
        exp_cols = tuple(c_rec.key_columns or c_rec.source_columns)
        if exp_cols and act_cols != exp_cols:
            msgs.append(f"hash_recipe key columns {act_cols} != contract {exp_cols}")
        if locked.key_tier == "TIER_1_GLOBAL_STANDARD":
            if norm_bkcc(h_rec.bkcc_literal) != "GLOBAL" or h_rec.bkcc_col is not None:
                msgs.append("TIER_1 hash_recipe must use bkcc_literal='GLOBAL' and bkcc_col=None")
        else:
            if norm_bkcc(h_rec.bkcc_literal) != norm_bkcc(c_rec.bkcc_literal):
                msgs.append(
                    f"hash_recipe bkcc_literal {norm_bkcc(h_rec.bkcc_literal)!r} != "
                    f"contract {norm_bkcc(c_rec.bkcc_literal)!r}"
                )
            if h_rec.bkcc_col != c_rec.bkcc_col:
                msgs.append(
                    f"hash_recipe bkcc_col {h_rec.bkcc_col!r} != contract {c_rec.bkcc_col!r}"
                )
        if h_rec.recipe_kind != c_rec.recipe_kind:
            msgs.append(f"hash_recipe kind {h_rec.recipe_kind} != contract {c_rec.recipe_kind}")
        if h_rec.sort_alphabetically != c_rec.sort_alphabetically:
            msgs.append("hash_recipe sort_alphabetically differs from contract")
        if h_rec.is_optional_inapplicable != c_rec.is_optional_inapplicable:
            msgs.append("hash_recipe is_optional_inapplicable differs from contract")
    if locked.key_tier == "TIER_1_GLOBAL_STANDARD":
        for bk in hub.business_keys:
            val = norm_bkcc(bk.bkcc_value)
            if (val is not None and val != "GLOBAL") or bk.bkcc_col is not None:
                msgs.append(f"TIER_1 BK '{bk.col_name}' must use bkcc='GLOBAL' and no bkcc_col")
    return msgs


def type_compat(old_t: PortableLogicalType, new_t: PortableLogicalType) -> bool:
    """Return True if new_t equals old_t or losslessly widens it."""
    return old_t == new_t or is_lossless_type_widening(old_t, new_t)


def compare_port_compat(
    old_port: LogicalPortContractSpec,
    new_port: LogicalPortContractSpec,
) -> list[str]:
    """Return DV-CONF-004 messages for breaking changes between port contract versions."""
    msgs: list[str] = []
    if new_port.parent_hk_col != old_port.parent_hk_col:
        msgs.append(
            f"port '{old_port.port_view_name}' parent_hk_col changed "
            f"({old_port.parent_hk_col} -> {new_port.parent_hk_col})"
        )
    new_fields = {f.name: f for f in new_port.exposed_fields}
    for old_f in old_port.exposed_fields:
        new_f = new_fields.get(old_f.name)
        if new_f is None:
            msgs.append(f"port '{old_port.port_view_name}' removed column '{old_f.name}'")
            continue
        if not type_compat(old_f.logical_type, new_f.logical_type):
            msgs.append(
                f"port '{old_port.port_view_name}.{old_f.name}' incompatible type shift "
                f"({old_f.logical_type} -> {new_f.logical_type})"
            )
        if old_f.nullable and not new_f.nullable:
            msgs.append(
                f"port '{old_port.port_view_name}.{old_f.name}' tightened nullability to NOT NULL"
            )
    return msgs


__all__ = [
    "collect_effective_mounts_and_ports",
    "compare_hub_to_contract",
    "compare_port_compat",
    "conf_diag",
    "contract_rank",
    "grain_signature",
    "index_contract_hubs",
    "index_mounted_refs",
    "mounted_hub_stubs_for_v1b",
    "norm_bkcc",
    "shared_binding_bkcc_conflicts",
    "type_compat",
    "validate_pit_bridges_with_mounts",
]
