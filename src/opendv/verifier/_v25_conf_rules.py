"""Symbolic Enterprise Conformance rules (DV-CONF-001..004) and error translation.

Zero duckdb, sqlglot, opendv.sources, or opendv.storage imports (REQ-CORE-01 Layer-2a).
"""

from __future__ import annotations

from collections.abc import Sequence

from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.vault_ir import PortableLogicalType
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.verifier._v5_lock_specs import extract_contract_epochs
from opendv.verifier._v25_conf_mounts import (
    collect_effective_mounts_and_ports,
    compare_hub_to_contract,
    compare_port_compat,
    conf_diag,
    contract_rank,
    grain_signature,
    index_contract_hubs,
    index_mounted_refs,
    mounted_hub_stubs_for_v1b,
    shared_binding_bkcc_conflicts,
    type_compat,
    validate_pit_bridges_with_mounts,
)

_RAW_SAT_PREFIXES = ("sat_", "mas_", "esat_")
_index_contract_hubs = index_contract_hubs
_grain_signature = grain_signature
_compare_hub_to_contract = compare_hub_to_contract
_type_compat = type_compat
_compare_port_compat = compare_port_compat


def verify_v1_conformance(
    ir: CertifiedVaultIR,
    *,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
) -> list[VerifierDiagnostic]:
    """Run Gate V1 conformance checks (DV-CONF-002 and DV-CONF-003)."""
    mounts, ports = collect_effective_mounts_and_ports(ir, mounted_contracts, logical_ports)
    diags: list[VerifierDiagnostic] = []
    _, preferred = _index_contract_hubs(conformance_pack, mounts)
    shared_by_uri: dict[str, list[EnterpriseHubContractSpec]] = {}
    for hc in preferred.values():
        if hc.concept_uri and hc.status != "SUPERSEDED":
            shared_by_uri.setdefault(hc.concept_uri, []).append(hc)
    contracted_names = set(preferred)
    for hub in ir.hubs:
        if hub.is_planned_concept or hub.hub_name in contracted_names or not hub.concept_uri:
            continue
        matches = shared_by_uri.get(hub.concept_uri, [])
        if matches and hub.key_tier != "TIER_3_LOCAL_SCOPED":
            targets = ", ".join(sorted(m.hub_name for m in matches))
            diags.append(
                conf_diag(
                    "V1",
                    "DV-CONF-002",
                    hub.hub_name,
                    f"Unmerged shared Hub '{hub.hub_name}' matches [{targets}] for "
                    f"'{hub.concept_uri}' and must use TIER_3_LOCAL_SCOPED.",
                    concept_uri=hub.concept_uri,
                )
            )
    local_sats = {s.sat_name for s in ir.satellites}
    mounted_names = {mc.entity_name for mc in mounts}
    for mc in mounts:
        if mc.entity_name.startswith(_RAW_SAT_PREFIXES):
            diags.append(
                conf_diag(
                    "V1",
                    "DV-CONF-003",
                    mc.entity_name,
                    f"Direct cross-project raw Satellite mount '{mc.entity_name}' is forbidden; "
                    "expose a typed vw_port_* view.",
                )
            )
    for lp in ports:
        if not lp.port_view_name.startswith("vw_port_"):
            diags.append(
                conf_diag(
                    "V1",
                    "DV-CONF-003",
                    lp.port_view_name,
                    f"Logical Port '{lp.port_view_name}' must use the 'vw_port_*' prefix.",
                )
            )
    has_fed_ctx = bool(mounts or conformance_pack is not None or ports)
    refs: list[tuple[str, str]] = [
        *((bv.sat_name, inp.entity_name) for bv in ir.business_rule_sats for inp in bv.inputs),
        *(
            (m.view_name, ent)
            for m in ir.information_marts
            for ent in (m.root_entity, *m.joined_entities)
        ),
    ]
    for owner, ent in refs:
        if ent.startswith(_RAW_SAT_PREFIXES) and ent not in local_sats and (
            has_fed_ctx or ent in mounted_names
        ):
            diags.append(
                conf_diag(
                    "V1",
                    "DV-CONF-003",
                    owner,
                    f"'{owner}' references cross-project raw Satellite '{ent}'; "
                    "bind through a typed vw_port_* Logical Port.",
                )
            )
    for pb in ir.pit_bridges:
        for tgt in pb.target_satellites_or_links:
            if tgt.startswith(_RAW_SAT_PREFIXES) and tgt not in local_sats and tgt in mounted_names:
                diags.append(
                    conf_diag(
                        "V1",
                        "DV-CONF-003",
                        pb.object_name,
                        f"PIT/Bridge '{pb.object_name}' references mounted raw Satellite "
                        f"'{tgt}'; use a typed vw_port_* Logical Port.",
                    )
                )
    return diags


def verify_v5_conformance(
    ir: CertifiedVaultIR,
    *,
    conformance_pack: EnterpriseConformancePack | None = None,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    logical_ports: Sequence[LogicalPortContractSpec] = (),
    locks: EvolutionLockSpec | None = None,
    prior_ir: CertifiedVaultIR | None = None,
) -> list[VerifierDiagnostic]:
    """Run Gate V5 conformance checks (DV-CONF-001 grain/BKCC and DV-CONF-004 epoch/port)."""
    mounts, ports = collect_effective_mounts_and_ports(ir, mounted_contracts, logical_ports)
    diags: list[VerifierDiagnostic] = []
    mounted_by_name, preferred = _index_contract_hubs(conformance_pack, mounts)

    for mc in mounts:
        if mc.hub_contract is not None and mc.hub_contract.hub_name != mc.entity_name:
            diags.append(
                conf_diag(
                    "V5", "DV-CONF-001", mc.entity_name,
                    f"Mounted hub_contract '{mc.hub_contract.hub_name}' != '{mc.entity_name}'.",
                    concept_uri=mc.hub_contract.concept_uri,
                )
            )
    for hname, c_list in sorted(mounted_by_name.items()):
        has_diamond_conflict = len(c_list) > 1 and (
            len({_grain_signature(c.grain_lock, c.hash_recipe) for c in c_list}) > 1
            or any(
                shared_binding_bkcc_conflicts(c_list[i].grain_lock, c_list[j].grain_lock)
                for i in range(len(c_list))
                for j in range(i + 1, len(c_list))
            )
        )
        if has_diamond_conflict:
            diags.append(
                conf_diag(
                    "V5",
                    "DV-CONF-001",
                    hname,
                    f"Diamond conformance conflict on Hub '{hname}': conflicting "
                    "LockedHubGrainSpec or HashRecipeSpec across mounted contracts.",
                    concept_uri=c_list[0].concept_uri,
                )
            )
    for hub in ir.hubs:
        if hub.is_planned_concept or (contract := preferred.get(hub.hub_name)) is None:
            continue
        if mismatches := _compare_hub_to_contract(hub, contract, ir):
            diags.append(
                conf_diag(
                    "V5",
                    "DV-CONF-001",
                    hub.hub_name,
                    f"Hub '{hub.hub_name}' violates conformance contract: " + "; ".join(mismatches),
                    concept_uri=contract.concept_uri,
                )
            )

    ir_epochs = extract_contract_epochs(ir)
    ctx_epochs: dict[str, int] = {}
    for mc in mounted_contracts:
        ckey = f"{mc.upstream_project_id}:{mc.entity_name}"
        ctx_epochs[ckey] = max(ctx_epochs.get(ckey, -1), mc.contract_epoch)
        if mc.hub_contract is not None:
            hkey = f"hub:{mc.hub_contract.hub_name}"
            ctx_epochs[hkey] = max(ctx_epochs.get(hkey, -1), mc.hub_contract.contract_epoch)
    cur_ports = {lp.port_view_name: lp for lp in ports}
    if prior_ir is not None:
        for cid, prev_ep in sorted(extract_contract_epochs(prior_ir).items()):
            if cid in ir_epochs and ir_epochs[cid] < prev_ep:
                diags.append(
                    conf_diag(
                        "V5", "DV-CONF-004", cid,
                        f"Contract '{cid}' epoch regressed in IR "
                        f"({ir_epochs[cid]} < prior {prev_ep}).",
                    )
                )
            if cid in ctx_epochs and ctx_epochs[cid] < prev_ep:
                diags.append(
                    conf_diag(
                        "V5", "DV-CONF-004", cid,
                        f"Contract '{cid}' epoch regressed in ctx "
                        f"({ctx_epochs[cid]} < prior {prev_ep}).",
                    )
                )
            if cid not in ir_epochs and cid not in ctx_epochs:
                diags.append(
                    conf_diag(
                        "V5", "DV-CONF-004", cid,
                        f"Mounted contract '{cid}' (prior epoch {prev_ep}) dropped.",
                    )
                )
        _, prior_ports = collect_effective_mounts_and_ports(prior_ir)
        for old_p in prior_ports:
            new_p = cur_ports.get(old_p.port_view_name)
            if new_p is None:
                diags.append(
                    conf_diag(
                        "V5",
                        "DV-CONF-004",
                        old_p.port_view_name,
                        f"Breaking port removal: Logical Port '{old_p.port_view_name}' removed.",
                    )
                )
            else:
                for msg in _compare_port_compat(old_p, new_p):
                    diags.append(conf_diag("V5", "DV-CONF-004", old_p.port_view_name, msg))

    if locks is not None and locks.locked_sat_specs:
        local_sat_names = {s.sat_name for s in ir.satellites}
        locked_types: dict[tuple[str, str], list[tuple[str, PortableLogicalType]]] = {}
        for s_name in sorted(locks.locked_sat_specs):
            s_spec = locks.locked_sat_specs[s_name]
            for attr_name, attr_type in s_spec.attr_types.items():
                locked_types.setdefault((s_spec.parent_name, attr_name), []).append(
                    (s_name, attr_type)
                )
        for lp in ports:
            is_local_owner = lp.upstream_project_id == ir.project_id
            for fld in lp.exposed_fields:
                for s_name, lt in locked_types.get((lp.entity_name, fld.name), ()):
                    if not is_local_owner and s_name in local_sat_names:
                        continue
                    if not _type_compat(lt, fld.logical_type):
                        diags.append(
                            conf_diag(
                                "V5", "DV-CONF-004", lp.port_view_name,
                                f"Port '{lp.port_view_name}.{fld.name}' incompatible with "
                                f"EvolutionLockSpec '{s_name}' ({lt} -> {fld.logical_type}).",
                            )
                        )

    if conformance_pack is not None:
        pack_by_hub: dict[str, EnterpriseHubContractSpec] = {}
        for hc in conformance_pack.hubs:
            prev_hc = pack_by_hub.get(hc.hub_name)
            if prev_hc is None or contract_rank(hc) > contract_rank(prev_hc):
                pack_by_hub[hc.hub_name] = hc
        for mc in mounts:
            if mc.hub_contract is None:
                continue
            pack_hc = pack_by_hub.get(mc.hub_contract.hub_name)
            if pack_hc is None or pack_hc.contract_epoch <= mc.contract_epoch:
                continue
            reasons: list[str] = []
            if pack_hc.status == "SUPERSEDED":
                reasons.append(f"registry epoch {pack_hc.contract_epoch} is SUPERSEDED")
            if _grain_signature(pack_hc.grain_lock, pack_hc.hash_recipe) != _grain_signature(
                mc.hub_contract.grain_lock, mc.hub_contract.hash_recipe
            ):
                reasons.append("upstream Hub grain or hash recipe changed")
            reasons.extend(
                shared_binding_bkcc_conflicts(mc.hub_contract.grain_lock, pack_hc.grain_lock)
            )
            new_ports = {lp.port_view_name: lp for lp in pack_hc.exported_ports}
            for old_p in (*mc.logical_ports, *mc.hub_contract.exported_ports):
                new_p = new_ports.get(old_p.port_view_name)
                if new_p is None:
                    reasons.append(f"exported port '{old_p.port_view_name}' was removed")
                else:
                    reasons.extend(_compare_port_compat(old_p, new_p))
            if reasons:
                diags.append(
                    conf_diag(
                        "V5",
                        "DV-CONF-004",
                        mc.entity_name,
                        f"Mounted '{mc.upstream_project_id}:{mc.entity_name}' epoch "
                        f"{mc.contract_epoch} superseded by {pack_hc.contract_epoch}: "
                        + "; ".join(dict.fromkeys(reasons)),
                        concept_uri=pack_hc.concept_uri,
                    )
                )
    return diags


def raise_for_conformance_diagnostics(
    diagnostics: Sequence[VerifierDiagnostic],
    *,
    include_contract_violations: bool = True,
    run_id: str | None = None,
) -> None:
    """Translate blocking DV-CONF-004 -> 409 REVISION_CONFLICT (and optionally 001..003 -> 422)."""
    blocking = [d for d in diagnostics if d.severity != "ADVISORY"]
    conf_004 = [d for d in blocking if d.rule_id == "DV-CONF-004"]
    if conf_004:
        first = conf_004[0]
        raise OpenDVError(
            first.message,
            error_code=ErrorCode.REVISION_CONFLICT,
            diagnostics=conf_004,
            run_id=run_id,
            context={
                "reason": MOUNTED_EPOCH_SUPERSEDED,
                "rule_id": "DV-CONF-004",
                "entity_name": first.entity_name,
            },
        )
    if not include_contract_violations:
        return
    conf_other = [d for d in blocking if d.rule_id in ("DV-CONF-001", "DV-CONF-002", "DV-CONF-003")]
    if conf_other:
        first = conf_other[0]
        raise OpenDVError(
            first.message,
            error_code=ErrorCode.VERIFICATION_GATE_FAILED,
            diagnostics=conf_other,
            run_id=run_id,
            context={
                "reason": CONFORMANCE_CONTRACT_VIOLATION,
                "rule_id": first.rule_id,
                "entity_name": first.entity_name,
            },
        )


__all__ = [
    "collect_effective_mounts_and_ports",
    "index_mounted_refs",
    "mounted_hub_stubs_for_v1b",
    "raise_for_conformance_diagnostics",
    "validate_pit_bridges_with_mounts",
    "verify_v1_conformance",
    "verify_v5_conformance",
]
