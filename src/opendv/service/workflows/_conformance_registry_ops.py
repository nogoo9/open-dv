"""Conformance contract diffing, project proposal, and registry snapshot helpers (D16 split)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from opendv.models.conformance import (
    CrosswalkBindingSpec,
    DomainOwnershipContractSpec,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    PublishedDomainContract,
)
from opendv.models.errors import MOUNTED_EPOCH_SUPERSEDED, ErrorCode, OpenDVError
from opendv.models.events import AuditLogRecord
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.project.core.service import ProjectService
from opendv.service.workflows._conformance_registry_io import (
    build_published_contract_from_ir,
    open_writable_wave_context,
    read_canonical_jcs_json,
    read_git_commit_sha,
    resolve_confined_path,
    validate_contract_filename_stem,
    write_canonical_jcs_file,
)
from opendv.verifier._v25_conf_mounts import (
    compare_port_compat,
    grain_signature,
    shared_binding_bkcc_conflicts,
)

ConformanceContract = (
    EnterpriseHubContractSpec | EnterpriseCrosswalkContractSpec | DomainOwnershipContractSpec
)


def hub_breaking_reasons(
    old_hc: EnterpriseHubContractSpec,
    new_hc: EnterpriseHubContractSpec,
) -> list[str]:
    """Return breaking reasons between two versions of an EnterpriseHubContractSpec."""
    reasons: list[str] = []
    if grain_signature(old_hc.grain_lock, old_hc.hash_recipe) != grain_signature(
        new_hc.grain_lock, new_hc.hash_recipe
    ):
        reasons.append("Hub grain_lock or hash_recipe changed")
    reasons.extend(shared_binding_bkcc_conflicts(old_hc.grain_lock, new_hc.grain_lock))
    new_ports = {lp.port_view_name: lp for lp in new_hc.exported_ports}
    for old_p in old_hc.exported_ports:
        new_p = new_ports.get(old_p.port_view_name)
        if new_p is None:
            reasons.append(f"exported port '{old_p.port_view_name}' was removed")
        else:
            reasons.extend(compare_port_compat(old_p, new_p))
    return list(dict.fromkeys(reasons))


def diff_conformance_contracts(
    old_contract: ConformanceContract | PublishedDomainContract,
    new_contract: ConformanceContract | PublishedDomainContract,
) -> dict[str, Any]:
    """Compute structural breaking/non-breaking diff between two conformance contract versions."""
    if type(old_contract) is not type(new_contract):
        raise OpenDVError(
            "Cannot diff conformance contracts of different types.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    breaking: list[str] = []
    added_ports: list[str] = []
    removed_ports: list[str] = []
    changed_ports: list[str] = []
    status_change: str | None = None

    if isinstance(old_contract, EnterpriseHubContractSpec) and isinstance(
        new_contract, EnterpriseHubContractSpec
    ):
        breaking = hub_breaking_reasons(old_contract, new_contract)
        old_p = {p.port_view_name: p for p in old_contract.exported_ports}
        new_p = {p.port_view_name: p for p in new_contract.exported_ports}
        added_ports = sorted(set(new_p) - set(old_p))
        removed_ports = sorted(set(old_p) - set(new_p))
        changed_ports = sorted(
            name for name in set(old_p) & set(new_p) if old_p[name] != new_p[name]
        )
        if old_contract.status != new_contract.status:
            status_change = f"{old_contract.status}->{new_contract.status}"
    elif isinstance(old_contract, PublishedDomainContract) and isinstance(
        new_contract, PublishedDomainContract
    ):
        old_h = {h.hub_name: h for h in old_contract.hub_contracts}
        new_h = {h.hub_name: h for h in new_contract.hub_contracts}
        for hname in sorted(set(old_h) - set(new_h)):
            breaking.append(f"Hub '{hname}' was removed")
        for hname in sorted(set(old_h) & set(new_h)):
            breaking.extend(hub_breaking_reasons(old_h[hname], new_h[hname]))
        old_pm = {p.port_view_name: p for p in old_contract.logical_ports}
        new_pm = {p.port_view_name: p for p in new_contract.logical_ports}
        added_ports = sorted(set(new_pm) - set(old_pm))
        removed_ports = sorted(set(old_pm) - set(new_pm))
        for pname in sorted(set(old_pm) & set(new_pm)):
            if old_pm[pname] != new_pm[pname]:
                changed_ports.append(pname)
            breaking.extend(compare_port_compat(old_pm[pname], new_pm[pname]))
    elif isinstance(old_contract, EnterpriseCrosswalkContractSpec) and isinstance(
        new_contract, EnterpriseCrosswalkContractSpec
    ):
        if old_contract.left_hub != new_contract.left_hub:
            breaking.append(
                f"left_hub changed ({old_contract.left_hub} -> {new_contract.left_hub})"
            )
        if old_contract.right_hub != new_contract.right_hub:
            breaking.append(
                f"right_hub changed ({old_contract.right_hub} -> {new_contract.right_hub})"
            )
        if old_contract.status != new_contract.status:
            status_change = f"{old_contract.status}->{new_contract.status}"

    breaking = list(dict.fromkeys(breaking))
    return {
        "old_epoch": old_contract.contract_epoch,
        "new_epoch": new_contract.contract_epoch,
        "epoch_delta": new_contract.contract_epoch - old_contract.contract_epoch,
        "status_change": status_change,
        "is_breaking": bool(breaking),
        "breaking_reasons": breaking,
        "added_ports": added_ports,
        "removed_ports": removed_ports,
        "changed_ports": changed_ports,
    }


def _load_project_active_ir(project_service: ProjectService, project_id: str) -> CertifiedVaultIR:
    view = project_service.get_project_view(project_id)
    rev_id = view.active_vault_ir_rev_id
    if rev_id is None and view.latest_sealed_wave_id is not None:
        w = next((wv for wv in view.waves if wv.wave_id == view.latest_sealed_wave_id), None)
        rev_id = w.active_vault_ir_rev_id if w is not None else None
    if rev_id is None:
        raise OpenDVError(
            f"Project '{project_id}' has no active or sealed Vault IR to propose.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    env = project_service.get_artifact(project_id, revision_id=rev_id, include_payload=True)
    return CertifiedVaultIR.model_validate(env.payload)


def propose_conformance_from_project(
    project_service: ProjectService,
    registry_path: Path | str,
    project_id: str,
    *,
    hub_name: str | None = None,
    crosswalk_name: str | None = None,
    target_schema_hint: str = "vault_core",
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Write local one-file-per-contract proposals from a project's IR (never auto-pushes Git)."""
    from opendv.service.workflows._conformance_registry_svc import (
        load_conformance_registry_pack,
        publish_conformance_contract,
    )

    reg_dir, stop_roots = resolve_confined_path(
        registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        must_exist=False,
        expect_dir=True,
        label="registry_path",
    )
    safe_pid = validate_contract_filename_stem(project_id, "project_id")
    written: list[dict[str, Any]] = []
    with project_service.registry_and_project_lock(project_id):
        ir = _load_project_active_ir(project_service, project_id)
        if crosswalk_name is not None:
            lk = next(
                (
                    item
                    for item in ir.links
                    if item.link_name == crosswalk_name and item.link_kind == "SAME_AS"
                ),
                None,
            )
            if lk is None or len(lk.participants) < 2:
                raise OpenDVError(
                    f"Same-As link '{crosswalk_name}' not found in project '{project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            cw = EnterpriseCrosswalkContractSpec(
                sal_name=lk.link_name,
                left_hub=lk.participants[0].hub_name,
                right_hub=lk.participants[1].hub_name,
                contract_epoch=ir.wave_number,
                crosswalk_bindings=[
                    CrosswalkBindingSpec(
                        source_entity=lk.link_name,
                        left_key_cols=[lk.participants[0].fk_col_name],
                        right_key_cols=[lk.participants[1].fk_col_name],
                    )
                ],
                status="ACTIVE",
            )
            written.append(
                publish_conformance_contract(
                    reg_dir,
                    cw,
                    workspace_root=workspace_root,
                    is_remote_request=is_remote_request,
                )
            )
        else:
            pub = build_published_contract_from_ir(
                ir,
                contract_epoch=ir.wave_number,
                target_schema_hint=target_schema_hint,
                hub_filter=hub_name,
            )
            if hub_name is not None and not pub.hub_contracts:
                raise OpenDVError(
                    f"Owned Hub '{hub_name}' with HashRecipeSpec not found in '{project_id}'.",
                    error_code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            for hc in pub.hub_contracts:
                written.append(
                    publish_conformance_contract(
                        reg_dir,
                        hc,
                        workspace_root=workspace_root,
                        is_remote_request=is_remote_request,
                    )
                )
            new_tables = {s.source_table_id for s in ir.staging_views}
            new_hubs = {h.hub_name for h in pub.hub_contracts}
            dom_rel = f"domains/{safe_pid}.json"
            reg_root = os.path.normpath(os.path.abspath(str(reg_dir)))
            reg_prefix = reg_root if reg_root.endswith(os.sep) else reg_root + os.sep
            dom_str = os.path.normpath(os.path.join(reg_root, dom_rel))
            if not dom_str.startswith(reg_prefix):
                raise OpenDVError(
                    f"Domain contract path '{dom_rel}' escapes registry root.",
                    error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                )
            dom_path = Path(dom_str)
            existing_dom: DomainOwnershipContractSpec | None = None
            existing_dom_sha: str | None = None
            if dom_path.is_file():
                ex_raw, existing_dom_sha = read_canonical_jcs_json(dom_path, stop_roots=stop_roots)
                existing_dom = DomainOwnershipContractSpec.model_validate(ex_raw)
            if existing_dom is not None:
                merged_tables = sorted(set(existing_dom.owned_tables) | new_tables)
                merged_hubs = sorted(set(existing_dom.owned_hubs) | new_hubs)
                eff_epoch = max(existing_dom.contract_epoch, ir.wave_number)
            else:
                merged_tables = sorted(new_tables)
                merged_hubs = sorted(new_hubs)
                eff_epoch = ir.wave_number
            dom = DomainOwnershipContractSpec(
                project_id=project_id,
                owned_tables=merged_tables,
                owned_hubs=merged_hubs,
                contract_epoch=eff_epoch,
            )
            dom_payload = dom.model_dump(mode="json")
            dom_new_sha = sha256_jcs(dom_payload)
            if (
                existing_dom is not None
                and existing_dom.contract_epoch == eff_epoch
                and dom_new_sha != existing_dom_sha
            ):
                is_additive_superset = (
                    hub_name is not None
                    and dom.project_id == existing_dom.project_id
                    and set(existing_dom.owned_tables).issubset(dom.owned_tables)
                    and set(existing_dom.owned_hubs).issubset(dom.owned_hubs)
                )
                if not is_additive_superset:
                    raise OpenDVError(
                        f"Epoch {eff_epoch} already published for domain '{safe_pid}' "
                        "with a different contract digest.",
                        error_code=ErrorCode.REVISION_CONFLICT,
                        context={
                            "reason": MOUNTED_EPOCH_SUPERSEDED,
                            "entity_name": safe_pid,
                        },
                    )
                dom_sha = write_canonical_jcs_file(dom_path, dom_payload, stop_roots=stop_roots)
                _, reg_sha, _ = load_conformance_registry_pack(
                    reg_dir, workspace_root=workspace_root, is_remote_request=is_remote_request
                )
                written.append(
                    {
                        "contract_type": "domain",
                        "name": safe_pid,
                        "relpath": dom_rel,
                        "contract_epoch": dom.contract_epoch,
                        "contract_sha256": dom_sha,
                        "registry_sha256": reg_sha,
                        "git_commit_sha": read_git_commit_sha(reg_dir),
                    }
                )
            else:
                written.append(
                    publish_conformance_contract(
                        reg_dir,
                        dom,
                        workspace_root=workspace_root,
                        is_remote_request=is_remote_request,
                    )
                )
    return {"project_id": project_id, "proposals": written}


def snapshot_conformance_registry(
    project_service: ProjectService,
    project_id: str,
    registry_path: Path | str,
    *,
    wave_id: str | None = None,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Pin the current Git conformance registry directory as CONFORMANCE_SNAPSHOT in SQLite."""
    from opendv.service.workflows._conformance_registry_svc import load_conformance_registry_pack

    pack, reg_sha, _ = load_conformance_registry_pack(
        registry_path, workspace_root=workspace_root, is_remote_request=is_remote_request
    )
    payload = pack.model_dump(mode="json")
    with open_writable_wave_context(project_service, project_id, wave_id) as (view, eff_wave_id):
        prior_rev_id: str | None = None
        try:
            prior = project_service.get_artifact(
                project_id,
                kind=ArtifactKind.CONFORMANCE_SNAPSHOT,
                key="default",
                include_payload=False,
            )
            prior_rev_id = prior.revision_id
        except OpenDVError as exc:
            if exc.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
        rev_id = f"csnap-{reg_sha[:8]}-{uuid.uuid4().hex[:6]}"
        op = ArtifactWriteOp(
            revision_id=rev_id,
            kind=ArtifactKind.CONFORMANCE_SNAPSHOT,
            key="default",
            wave_id=eff_wave_id,
            parent_rev_id=prior_rev_id,
            content_sha256=sha256_jcs(payload),
            payload=payload,
            metadata=RevisionMetadata(actor="human", reason="conformance_registry_snapshot"),
            deactivate_prior_active=True,
        )
        project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[op],
                expected_revisions={f"{ArtifactKind.CONFORMANCE_SNAPSHOT}:default": prior_rev_id},
            ),
            audit_records=[
                AuditLogRecord(
                    event_type="CONFORMANCE_SNAPSHOT_PINNED",
                    actor="human",
                    step="step1",
                    summary=f"Pinned conformance snapshot {reg_sha[:12]}.",
                    details={"registry_sha256": reg_sha, "git_commit_sha": pack.git_commit_sha},
                )
            ],
        )
    return {
        "revision_id": rev_id,
        "registry_sha256": reg_sha,
        "git_commit_sha": pack.git_commit_sha,
    }


__all__ = [
    "ConformanceContract",
    "diff_conformance_contracts",
    "hub_breaking_reasons",
    "propose_conformance_from_project",
    "snapshot_conformance_registry",
]
