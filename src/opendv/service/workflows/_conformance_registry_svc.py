"""Git-versioned one-file-per-contract Enterprise Conformance Registry service (Layer 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opendv.models._security_guards import reject_symlinks_on_path_and_ancestors
from opendv.models.conformance import (
    DomainOwnershipContractSpec,
    EnterpriseConformancePack,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
)
from opendv.models.errors import OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.service.workflows._conformance_registry_io import (
    compute_registry_merkle_sha256,
    conf_error,
    epoch_conflict,
    read_canonical_jcs_json,
    read_git_commit_sha,
    resolve_confined_path,
    validate_contract_filename_stem,
    write_canonical_jcs_file,
)
from opendv.service.workflows._conformance_registry_ops import (
    ConformanceContract,
    diff_conformance_contracts,
    hub_breaking_reasons,
    propose_conformance_from_project,
    snapshot_conformance_registry,
)
from opendv.storage.prover._witness_prover import (
    prove_hash_recipe_witness_vectors,
    scrub_prover_exception,
)

REGISTRY_SUBDIRS: tuple[str, str, str] = ("hubs", "crosswalks", "domains")
_hub_breaking_reasons = hub_breaking_reasons


def _contract_relpath(contract: ConformanceContract) -> tuple[str, str, str]:
    if isinstance(contract, EnterpriseHubContractSpec):
        name = validate_contract_filename_stem(contract.hub_name, "hub_name")
        return "hub", name, f"hubs/{name}.json"
    if isinstance(contract, EnterpriseCrosswalkContractSpec):
        name = validate_contract_filename_stem(contract.sal_name, "sal_name")
        return "crosswalk", name, f"crosswalks/{name}.json"
    name = validate_contract_filename_stem(contract.project_id, "project_id")
    return "domain", name, f"domains/{name}.json"


def init_conformance_registry(
    registry_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Initialize a conflict-free one-file-per-contract conformance registry directory."""
    reg_dir, stop_roots = resolve_confined_path(
        registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        must_exist=False,
        expect_dir=True,
        label="registry_path",
    )
    reg_dir.mkdir(parents=True, exist_ok=True)
    for sub in REGISTRY_SUBDIRS:
        sub_path = reg_dir / sub
        reject_symlinks_on_path_and_ancestors(sub_path, stop_roots=stop_roots)
        sub_path.mkdir(parents=True, exist_ok=True)
    return {
        "registry_path": str(reg_dir),
        "directories": list(REGISTRY_SUBDIRS),
        "git_commit_sha": read_git_commit_sha(reg_dir),
        "registry_sha256": compute_registry_merkle_sha256({}),
        "initialized": True,
    }


def _load_subdir_contracts[T](
    reg_dir: Path,
    subdir: str,
    model_cls: type[T],
    name_attr: str,
    stop_roots: tuple[Path, ...],
    file_digests: dict[str, str],
) -> list[T]:
    sub_path = reg_dir / subdir
    reject_symlinks_on_path_and_ancestors(sub_path, stop_roots=stop_roots)
    if not sub_path.is_dir():
        return []
    out: list[T] = []
    for path in sorted(sub_path.glob("*.json")):
        raw, digest = read_canonical_jcs_json(path, stop_roots=stop_roots)
        try:
            spec = model_cls.model_validate(raw)  # type: ignore[attr-defined]
        except ValidationError as exc:
            raise conf_error(
                f"Invalid contract '{subdir}/{path.name}': {exc}", field=path.name
            ) from exc
        actual_name = str(getattr(spec, name_attr))
        if actual_name != path.stem:
            raise conf_error(
                f"Contract filename '{subdir}/{path.name}' disagrees with "
                f"{name_attr}='{actual_name}'.",
                entity_name=actual_name,
                field=name_attr,
            )
        file_digests[f"{subdir}/{path.name}"] = digest
        out.append(spec)
    return out


def _load_pack_with_dir(
    registry_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> tuple[Path, EnterpriseConformancePack, str, dict[str, str]]:
    """Dynamically load and validate all per-contract JCS files, returning resolved dir."""
    reg_dir, stop_roots = resolve_confined_path(
        registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        must_exist=True,
        expect_dir=True,
        label="registry_path",
    )
    file_digests: dict[str, str] = {}
    hubs = _load_subdir_contracts(
        reg_dir, "hubs", EnterpriseHubContractSpec, "hub_name", stop_roots, file_digests
    )
    crosswalks = _load_subdir_contracts(
        reg_dir,
        "crosswalks",
        EnterpriseCrosswalkContractSpec,
        "sal_name",
        stop_roots,
        file_digests,
    )
    domains = _load_subdir_contracts(
        reg_dir, "domains", DomainOwnershipContractSpec, "project_id", stop_roots, file_digests
    )
    pack = EnterpriseConformancePack(
        git_commit_sha=read_git_commit_sha(reg_dir),
        hubs=hubs,
        crosswalks=crosswalks,
        domains=domains,
    )
    return reg_dir, pack, compute_registry_merkle_sha256(file_digests), file_digests


def load_conformance_registry_pack(
    registry_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> tuple[EnterpriseConformancePack, str, dict[str, str]]:
    """Dynamically load and validate all per-contract JCS files into EnterpriseConformancePack."""
    _reg_dir, pack, reg_sha, file_digests = _load_pack_with_dir(
        registry_path, workspace_root=workspace_root, is_remote_request=is_remote_request
    )
    return pack, reg_sha, file_digests


def list_conformance_contracts(
    registry_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Return all contracts and dynamic Merkle digest from a conformance registry directory."""
    reg_dir, pack, reg_sha, file_digests = _load_pack_with_dir(
        registry_path, workspace_root=workspace_root, is_remote_request=is_remote_request
    )
    return {
        "registry_path": str(reg_dir),
        "git_commit_sha": pack.git_commit_sha,
        "registry_sha256": reg_sha,
        "hubs": [h.model_dump(mode="json") for h in pack.hubs],
        "crosswalks": [c.model_dump(mode="json") for c in pack.crosswalks],
        "domains": [d.model_dump(mode="json") for d in pack.domains],
        "file_digests": file_digests,
    }


def get_conformance_registry_status(
    registry_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Return compact counts, Git HEAD SHA, and dynamic Merkle digest for a registry."""
    reg_dir, pack, reg_sha, file_digests = _load_pack_with_dir(
        registry_path, workspace_root=workspace_root, is_remote_request=is_remote_request
    )
    return {
        "registry_path": str(reg_dir),
        "git_commit_sha": pack.git_commit_sha,
        "registry_sha256": reg_sha,
        "hub_count": len(pack.hubs),
        "crosswalk_count": len(pack.crosswalks),
        "domain_count": len(pack.domains),
        "hub_names": [h.hub_name for h in pack.hubs],
        "crosswalk_names": [c.sal_name for c in pack.crosswalks],
        "domain_ids": [d.project_id for d in pack.domains],
        "file_digests": file_digests,
    }


def verify_conformance_registry(
    registry_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Verify JCS schemas, witness vectors offline in DuckDB, and Hub ownership invariants."""
    reg_dir, pack, reg_sha, file_digests = _load_pack_with_dir(
        registry_path, workspace_root=workspace_root, is_remote_request=is_remote_request
    )
    active_owner_by_hub: dict[str, str] = {}
    witness_checks_passed = 0
    for hc in pack.hubs:
        if hc.status == "ACTIVE":
            prev_owner = active_owner_by_hub.get(hc.hub_name)
            if prev_owner is not None and prev_owner != hc.owner_project_id:
                raise conf_error(
                    f"Conflicting ACTIVE owners for Hub '{hc.hub_name}': "
                    f"{prev_owner} vs {hc.owner_project_id}.",
                    entity_name=hc.hub_name,
                )
            active_owner_by_hub[hc.hub_name] = hc.owner_project_id
        if hc.witness_vectors:
            try:
                ok, ces = prove_hash_recipe_witness_vectors(
                    hc.hash_recipe,
                    hc.witness_vectors,
                    key_tier=hc.grain_lock.key_tier,
                    col_types=hc.grain_lock.bk_types,
                    entity_name=hc.hub_name,
                    scrub_fn=scrub_prover_exception,
                )
            except OpenDVError:
                raise
            except Exception as exc:
                raise conf_error(
                    f"Witness vector check failed for '{hc.hub_name}': "
                    f"{scrub_prover_exception(str(exc))}",
                    entity_name=hc.hub_name,
                    field="witness_vectors",
                ) from exc
            if not ok:
                raise conf_error(
                    f"Witness vector Algorithm A.5 mismatch on '{hc.hub_name}': {ces[:2]}",
                    entity_name=hc.hub_name,
                    field="witness_vectors",
                )
            witness_checks_passed += len(hc.witness_vectors)
    return {
        "valid": True,
        "registry_path": str(reg_dir),
        "git_commit_sha": pack.git_commit_sha,
        "registry_sha256": reg_sha,
        "file_count": len(file_digests),
        "witness_checks_passed": witness_checks_passed,
        "errors": [],
    }


def publish_conformance_contract(
    registry_path: Path | str,
    contract: ConformanceContract,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
) -> dict[str, Any]:
    """Validate and atomically publish one canonical JCS contract file into the registry."""
    validated: ConformanceContract = type(contract).model_validate(contract.model_dump())
    ctype, name, relpath = _contract_relpath(validated)
    reg_dir, stop_roots = resolve_confined_path(
        registry_path,
        workspace_root=workspace_root,
        is_remote_request=is_remote_request,
        must_exist=False,
        expect_dir=True,
        label="registry_path",
    )
    reg_dir.mkdir(parents=True, exist_ok=True)
    target = reg_dir / relpath
    payload = validated.model_dump(mode="json")
    new_sha = sha256_jcs(payload)

    if target.is_file():
        existing_raw, existing_sha = read_canonical_jcs_json(target, stop_roots=stop_roots)
        existing = type(validated).model_validate(existing_raw)
        if validated.contract_epoch < existing.contract_epoch:
            raise epoch_conflict(
                f"Cannot publish '{name}' at epoch {validated.contract_epoch} "
                f"(< existing {existing.contract_epoch}).",
                entity_name=name,
            )
        if validated.contract_epoch == existing.contract_epoch:
            if new_sha != existing_sha:
                raise epoch_conflict(
                    f"Epoch {validated.contract_epoch} already published for '{name}' "
                    "with a different contract digest.",
                    entity_name=name,
                )
        elif (
            isinstance(validated, EnterpriseHubContractSpec)
            and isinstance(existing, EnterpriseHubContractSpec)
            and validated.status == "ACTIVE"
            and (reasons := hub_breaking_reasons(existing, validated))
        ):
            raise conf_error(
                f"Breaking change on ACTIVE Hub contract '{name}': " + "; ".join(reasons),
                entity_name=name,
            )

    if isinstance(validated, EnterpriseHubContractSpec) and validated.witness_vectors:
        ok, ces = prove_hash_recipe_witness_vectors(
            validated.hash_recipe,
            validated.witness_vectors,
            key_tier=validated.grain_lock.key_tier,
            col_types=validated.grain_lock.bk_types,
            entity_name=validated.hub_name,
            scrub_fn=scrub_prover_exception,
        )
        if not ok:
            raise conf_error(
                f"Witness vector Algorithm A.5 mismatch on '{name}': {ces[:2]}",
                entity_name=name,
                field="witness_vectors",
            )

    written_sha = write_canonical_jcs_file(target, payload, stop_roots=stop_roots)
    _, reg_sha, _ = load_conformance_registry_pack(
        reg_dir, workspace_root=workspace_root, is_remote_request=is_remote_request
    )
    return {
        "contract_type": ctype,
        "name": name,
        "relpath": relpath,
        "contract_epoch": validated.contract_epoch,
        "contract_sha256": written_sha,
        "registry_sha256": reg_sha,
        "git_commit_sha": read_git_commit_sha(reg_dir),
    }


__all__ = [
    "REGISTRY_SUBDIRS",
    "ConformanceContract",
    "diff_conformance_contracts",
    "get_conformance_registry_status",
    "init_conformance_registry",
    "list_conformance_contracts",
    "load_conformance_registry_pack",
    "propose_conformance_from_project",
    "publish_conformance_contract",
    "snapshot_conformance_registry",
    "verify_conformance_registry",
]
