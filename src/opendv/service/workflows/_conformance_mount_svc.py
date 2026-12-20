"""Copy-on-pin project mount lifecycle for Enterprise Conformance contracts (Layer 4)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
    MountEmissionMode,
    PublishedDomainContract,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.project.core.service import ProjectService
from opendv.service._mcp_ports import list_all_project_artifacts
from opendv.service.workflows._conformance_explain import compute_explain_run_scope
from opendv.service.workflows._conformance_registry_io import (
    conf_error,
    epoch_conflict,
    extract_published_contract_from_bundle,
    open_writable_wave_context,
    read_canonical_jcs_json,
    resolve_confined_path,
    verify_published_contract_digest,
)
from opendv.service.workflows._conformance_registry_svc import (
    _hub_breaking_reasons,
    load_conformance_registry_pack,
)
from opendv.service.workflows._vault_conformance import load_conformance_and_mounts
from opendv.service.workflows._vault_requests import resolve_target_and_prior_wave
from opendv.verifier._v25_conf_mounts import compare_port_compat, contract_rank

_RAW_SAT_PREFIXES = ("sat_", "mas_", "esat_")


def _load_published_contract_source(
    *,
    contract_file: Path | str | None,
    from_bundle: Path | str | None,
    workspace_root: Path | None,
    is_remote_request: bool,
) -> PublishedDomainContract:
    if bool(contract_file) == bool(from_bundle):
        raise OpenDVError(
            "Specify exactly one of contract_file or from_bundle.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if contract_file is not None:
        cpath, stop_roots = resolve_confined_path(
            contract_file,
            workspace_root=workspace_root,
            is_remote_request=is_remote_request,
            must_exist=True,
            expect_dir=False,
            label="contract_file",
        )
        raw, _ = read_canonical_jcs_json(cpath, stop_roots=stop_roots)
        try:
            contract = PublishedDomainContract.model_validate(raw)
        except ValidationError as exc:
            raise conf_error(f"Invalid PublishedDomainContract '{cpath.name}': {exc}") from exc
        verify_published_contract_digest(contract)
        return contract
    assert from_bundle is not None
    bpath, stop_roots = resolve_confined_path(
        from_bundle,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        must_exist=True,
        expect_dir=False,
        label="from_bundle",
    )
    return extract_published_contract_from_bundle(bpath, stop_roots=stop_roots)


def _merged_hub_ports(
    hc: EnterpriseHubContractSpec,
    extra_ports: Sequence[LogicalPortContractSpec] = (),
) -> list[LogicalPortContractSpec]:
    merged = {lp.port_view_name: lp for lp in (*extra_ports, *hc.exported_ports)}
    return [merged[k] for k in sorted(merged)]


def _hub_mount_digest(
    hc: EnterpriseHubContractSpec,
    merged_ports: Sequence[LogicalPortContractSpec],
) -> str:
    return sha256_jcs(
        {
            "hub_contract": {
                k: v for k, v in hc.model_dump(mode="json").items() if k != "contract_sha256"
            },
            "logical_ports": [lp.model_dump(mode="json") for lp in merged_ports],
        }
    )


def _published_to_mounts(
    contract: PublishedDomainContract,
    role: MountEmissionMode,
    *,
    entity_name: str | None = None,
) -> list[MountedEntityContractSpec]:
    ports_by_ent: dict[str, list[LogicalPortContractSpec]] = {}
    for lp in contract.logical_ports:
        ports_by_ent.setdefault(lp.entity_name, []).append(lp)

    specs: list[MountedEntityContractSpec] = []
    seen_entities: set[str] = set()
    for hc in contract.hub_contracts:
        if entity_name is not None and hc.hub_name != entity_name:
            continue
        if hc.hub_name.startswith(_RAW_SAT_PREFIXES):
            raise conf_error(
                f"Direct cross-project raw Satellite mount '{hc.hub_name}' is forbidden.",
                entity_name=hc.hub_name,
            )
        merged_ports = _merged_hub_ports(hc, ports_by_ent.get(hc.hub_name, ()))
        specs.append(
            MountedEntityContractSpec(
                upstream_project_id=contract.project_id,
                upstream_wave_number=contract.wave_number,
                entity_name=hc.hub_name,
                mount_role=role,
                contract_epoch=hc.contract_epoch,
                contract_sha256=_hub_mount_digest(hc, merged_ports),
                hub_contract=hc,
                logical_ports=merged_ports,
            )
        )
        seen_entities.add(hc.hub_name)

    for ent, ent_ports_list in sorted(ports_by_ent.items()):
        if ent in seen_entities or (entity_name is not None and ent != entity_name):
            continue
        if ent.startswith(_RAW_SAT_PREFIXES):
            raise conf_error(
                f"Direct cross-project raw Satellite mount '{ent}' is forbidden.",
                entity_name=ent,
            )
        sorted_ports = sorted(ent_ports_list, key=lambda lp: lp.port_view_name)
        specs.append(
            MountedEntityContractSpec(
                upstream_project_id=contract.project_id,
                upstream_wave_number=contract.wave_number,
                entity_name=ent,
                mount_role=role,
                contract_epoch=contract.contract_epoch,
                contract_sha256=sha256_jcs([lp.model_dump(mode="json") for lp in sorted_ports]),
                hub_contract=None,
                logical_ports=sorted_ports,
            )
        )
    if entity_name is not None and not specs:
        raise OpenDVError(
            f"Entity '{entity_name}' not found in contract for '{contract.project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return specs


def _persist_mounted_specs(
    project_service: ProjectService,
    project_id: str,
    specs: Sequence[MountedEntityContractSpec],
    *,
    wave_id: str | None,
    event_type: str,
) -> list[MountedEntityContractSpec]:
    if not specs:
        return []
    with open_writable_wave_context(project_service, project_id, wave_id) as (view, eff_wave_id):
        existing_arts = {
            art.key: art
            for art in list_all_project_artifacts(
                project_service,
                project_id,
                kind=ArtifactKind.MOUNTED_CONTRACT,
                is_active_only=True,
                include_payload=True,
            )
        }
        writes: list[ArtifactWriteOp] = []
        expected: dict[str, str | None] = {}
        for mc in specs:
            key = f"{mc.upstream_project_id}:{mc.entity_name}"
            prior = existing_arts.get(key)
            prior_rev_id: str | None = None
            if prior is not None and prior.payload is not None:
                prev_mc = MountedEntityContractSpec.model_validate(prior.payload)
                if mc.contract_epoch < prev_mc.contract_epoch:
                    raise epoch_conflict(
                        f"Mounted contract '{key}' epoch regression "
                        f"({mc.contract_epoch} < {prev_mc.contract_epoch}).",
                        entity_name=mc.entity_name,
                    )
                if (
                    mc.contract_epoch == prev_mc.contract_epoch
                    and mc.contract_sha256 != prev_mc.contract_sha256
                ):
                    raise epoch_conflict(
                        f"Mounted contract '{key}' digest mismatch at epoch {mc.contract_epoch}.",
                        entity_name=mc.entity_name,
                    )
                prior_rev_id = prior.revision_id
            payload = mc.model_dump(mode="json")
            expected[f"{ArtifactKind.MOUNTED_CONTRACT}:{key}"] = prior_rev_id
            writes.append(
                ArtifactWriteOp(
                    revision_id=f"mnt-{sha256_jcs(key)[:8]}-{uuid.uuid4().hex[:6]}",
                    kind=ArtifactKind.MOUNTED_CONTRACT,
                    key=key,
                    wave_id=eff_wave_id,
                    parent_rev_id=prior_rev_id,
                    content_sha256=sha256_jcs(payload),
                    payload=payload,
                    metadata=RevisionMetadata(actor="human", reason=event_type.lower()),
                    deactivate_prior_active=True,
                )
            )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=writes,
                expected_revisions=expected,
            ),
            audit_records=[
                AuditLogRecord(
                    event_type=event_type,
                    actor="human",
                    step="step1",
                    summary=f"Persisted {len(writes)} mounted contract(s).",
                    details={"entities": ",".join(m.entity_name for m in specs)},
                )
            ],
        )
    return list(specs)


def mount_conformance_contract(
    project_service: ProjectService,
    project_id: str,
    *,
    role: MountEmissionMode,
    contract_file: Path | str | None = None,
    from_bundle: Path | str | None = None,
    entity_name: str | None = None,
    wave_id: str | None = None,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> list[MountedEntityContractSpec]:
    """Copy-on-pin a PublishedDomainContract (JSON or .opendv.zip) into project.sqlite."""
    contract = _load_published_contract_source(
        contract_file=contract_file,
        from_bundle=from_bundle,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
    )
    specs = _published_to_mounts(contract, role, entity_name=entity_name)
    return _persist_mounted_specs(
        project_service,
        project_id,
        specs,
        wave_id=wave_id,
        event_type="MOUNTED_CONTRACT_ADDED",
    )


def _candidate_hubs_map(
    conformance_pack: EnterpriseConformancePack | None,
    contract: PublishedDomainContract | None,
) -> dict[tuple[str, str], EnterpriseHubContractSpec]:
    hubs: dict[tuple[str, str], EnterpriseHubContractSpec] = {}
    for src_list in (
        conformance_pack.hubs if conformance_pack is not None else (),
        contract.hub_contracts if contract is not None else (),
    ):
        for hc in src_list:
            key = (hc.owner_project_id, hc.hub_name)
            prev = hubs.get(key)
            if prev is None or contract_rank(hc) > contract_rank(prev):
                hubs[key] = hc
    return hubs


def _diff_single_mount(
    mc: MountedEntityContractSpec,
    cand_hubs: Mapping[tuple[str, str], EnterpriseHubContractSpec],
    cand_contract: PublishedDomainContract | None,
) -> dict[str, Any]:
    cand_hc = cand_hubs.get((mc.upstream_project_id, mc.entity_name))
    extra_ports = (
        [lp for lp in cand_contract.logical_ports if lp.entity_name == mc.entity_name]
        if cand_contract is not None and cand_contract.project_id == mc.upstream_project_id
        else []
    )
    cand_ports = (
        _merged_hub_ports(cand_hc, extra_ports)
        if cand_hc is not None
        else sorted(extra_ports, key=lambda lp: lp.port_view_name)
    )
    avail_epoch: int | None = cand_hc.contract_epoch if cand_hc is not None else None
    avail_wave: int | None = None
    if cand_contract is not None and cand_contract.project_id == mc.upstream_project_id:
        avail_epoch = (
            cand_contract.contract_epoch
            if avail_epoch is None
            else max(avail_epoch, cand_contract.contract_epoch)
        )
        avail_wave = cand_contract.wave_number

    breaking: list[str] = []
    added_ports: list[str] = []
    removed_ports: list[str] = []
    changed_ports: list[str] = []
    advisory: str | None = None
    if avail_epoch is not None and (
        avail_epoch > mc.contract_epoch
        or (avail_wave is not None and avail_wave > mc.upstream_wave_number)
    ):
        if cand_hc is not None and mc.hub_contract is not None:
            if cand_hc.status == "SUPERSEDED":
                breaking.append(f"upstream epoch {cand_hc.contract_epoch} is SUPERSEDED")
            breaking.extend(_hub_breaking_reasons(mc.hub_contract, cand_hc))
        old_p = {lp.port_view_name: lp for lp in mc.logical_ports}
        new_p = {lp.port_view_name: lp for lp in cand_ports}
        added_ports = sorted(set(new_p) - set(old_p))
        removed_ports = sorted(set(old_p) - set(new_p))
        for rp in removed_ports:
            breaking.append(f"exported port '{rp}' was removed")
        for pname in sorted(set(old_p) & set(new_p)):
            if old_p[pname] != new_p[pname]:
                changed_ports.append(pname)
            breaking.extend(compare_port_compat(old_p[pname], new_p[pname]))
        advisory = "UPSTREAM_WAVE_AVAILABLE"

    return {
        "upstream_project_id": mc.upstream_project_id,
        "entity_name": mc.entity_name,
        "mount_role": mc.mount_role,
        "mounted_epoch": mc.contract_epoch,
        "mounted_wave_number": mc.upstream_wave_number,
        "available_epoch": avail_epoch,
        "available_wave_number": avail_wave,
        "advisory": advisory,
        "is_breaking": bool(breaking),
        "breaking_reasons": list(dict.fromkeys(breaking)),
        "added_ports": added_ports,
        "removed_ports": removed_ports,
        "changed_ports": changed_ports,
    }


def _resolve_comparison_sources(
    project_service: ProjectService,
    project_id: str,
    *,
    contract_file: Path | str | None,
    from_bundle: Path | str | None,
    registry_path: Path | str | None,
    workspace_root: Path | None,
    is_remote_request: bool,
    wave_id: str | None = None,
) -> tuple[
    EnterpriseConformancePack | None,
    list[MountedEntityContractSpec],
    PublishedDomainContract | None,
]:
    view = project_service.get_project_view(project_id)
    target_wave, _ = resolve_target_and_prior_wave(view, wave_id)
    snap_pack, mounts, _ = load_conformance_and_mounts(project_service, project_id, target_wave)
    cand_pack = snap_pack
    if registry_path is not None:
        cand_pack, _, _ = load_conformance_registry_pack(
            registry_path, workspace_root=workspace_root, is_remote_request=is_remote_request
        )
    cand_contract: PublishedDomainContract | None = None
    if contract_file is not None or from_bundle is not None:
        cand_contract = _load_published_contract_source(
            contract_file=contract_file,
            from_bundle=from_bundle,
            workspace_root=workspace_root,
            is_remote_request=is_remote_request,
        )
    return cand_pack, mounts, cand_contract


def diff_mounted_contracts(
    project_service: ProjectService,
    project_id: str,
    *,
    contract_file: Path | str | None = None,
    from_bundle: Path | str | None = None,
    registry_path: Path | str | None = None,
    entity_name: str | None = None,
    wave_id: str | None = None,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> list[dict[str, Any]]:
    """Diff mounted contracts against a contract file, bundle, registry, or active snapshot."""
    cand_pack, mounts, cand_contract = _resolve_comparison_sources(
        project_service,
        project_id,
        contract_file=contract_file,
        from_bundle=from_bundle,
        registry_path=registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        wave_id=wave_id,
    )
    cand_hubs = _candidate_hubs_map(cand_pack, cand_contract)
    return [
        _diff_single_mount(mc, cand_hubs, cand_contract)
        for mc in mounts
        if entity_name is None or mc.entity_name == entity_name
    ]


def list_mounted_contracts(
    project_service: ProjectService,
    project_id: str,
    *,
    wave_id: str | None = None,
    registry_path: Path | str | None = None,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> list[dict[str, Any]]:
    """List mounted contracts enriched with UPSTREAM_WAVE_AVAILABLE advisories."""
    cand_pack, mounts, _ = _resolve_comparison_sources(
        project_service,
        project_id,
        contract_file=None,
        from_bundle=None,
        registry_path=registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        wave_id=wave_id,
    )
    cand_hubs = _candidate_hubs_map(cand_pack, None)
    out: list[dict[str, Any]] = []
    for mc in mounts:
        diff = _diff_single_mount(mc, cand_hubs, None)
        entry = mc.model_dump(mode="json")
        entry["advisories"] = [diff["advisory"]] if diff["advisory"] else []
        entry["available_epoch"] = diff["available_epoch"]
        entry["is_breaking_upgrade"] = diff["is_breaking"]
        out.append(entry)
    return out


def upgrade_mounted_contract(
    project_service: ProjectService,
    project_id: str,
    *,
    entity_name: str | None = None,
    contract_file: Path | str | None = None,
    from_bundle: Path | str | None = None,
    registry_path: Path | str | None = None,
    wave_id: str | None = None,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> list[MountedEntityContractSpec]:
    """Upgrade pinned mounted contracts from a contract file, bundle, registry, or snapshot."""
    cand_pack, mounts, cand_contract = _resolve_comparison_sources(
        project_service,
        project_id,
        contract_file=contract_file,
        from_bundle=from_bundle,
        registry_path=registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        wave_id=wave_id,
    )
    cand_hubs = _candidate_hubs_map(cand_pack, cand_contract)
    targets = [mc for mc in mounts if entity_name is None or mc.entity_name == entity_name]
    if entity_name is not None and not targets:
        raise OpenDVError(
            f"Mounted contract '{entity_name}' not found in project '{project_id}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    upgraded: list[MountedEntityContractSpec] = []
    for mc in targets:
        if cand_contract is not None and cand_contract.project_id == mc.upstream_project_id:
            upgraded.extend(
                _published_to_mounts(cand_contract, mc.mount_role, entity_name=mc.entity_name)
            )
            continue
        hc = cand_hubs.get((mc.upstream_project_id, mc.entity_name))
        if hc is None:
            continue
        if hc.contract_epoch < mc.contract_epoch:
            raise epoch_conflict(
                f"Cannot downgrade mounted '{mc.entity_name}' from epoch "
                f"{mc.contract_epoch} to {hc.contract_epoch}.",
                entity_name=mc.entity_name,
            )
        merged_ports = _merged_hub_ports(hc)
        cand_sha = _hub_mount_digest(hc, merged_ports)
        if hc.contract_epoch == mc.contract_epoch:
            if cand_sha != mc.contract_sha256:
                raise epoch_conflict(
                    f"Mounted contract '{mc.upstream_project_id}:{mc.entity_name}' digest mismatch "
                    f"at epoch {mc.contract_epoch}.",
                    entity_name=mc.entity_name,
                )
            continue
        upgraded.append(
            mc.model_copy(
                update={
                    "contract_epoch": hc.contract_epoch,
                    "contract_sha256": cand_sha,
                    "hub_contract": hc,
                    "logical_ports": merged_ports,
                }
            )
        )
    return _persist_mounted_specs(
        project_service,
        project_id,
        upgraded,
        wave_id=wave_id,
        event_type="MOUNTED_CONTRACT_UPGRADED",
    )


__all__ = [
    "compute_explain_run_scope",
    "diff_mounted_contracts",
    "list_mounted_contracts",
    "mount_conformance_contract",
    "upgrade_mounted_contract",
]
