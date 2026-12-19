"""Path-containment, atomic JCS IO, Git SHA, and bundle contract helpers for conformance."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from pydantic import ValidationError

from opendv.models._security_guards import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
)
from opendv.models.conformance import (
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    PublishedDomainContract,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes, loads_jcs, sha256_jcs
from opendv.models.merkle import MerkleArtifactManifest
from opendv.models.project import WINDOWS_RESERVED_NAMES, BundleProjectSnapshot
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind
from opendv.models.vault_ir import hub_canonical_bk_cols
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.project.stores._sqlite_merkle_hydrate import reassemble_payload_from_leaves
from opendv.service.bundles._streaming_json_array import iter_json_array_elements
from opendv.service.bundles._streaming_jsonl import (
    MAX_JSON_NESTING_DEPTH,
    is_blob_shard_member,
    is_merkle_manifest_dict,
    parse_json_bounded,
    read_non_blob_json_entries,
)
from opendv.service.bundles._streaming_jsonl_verify import iter_verified_blob_rows
from opendv.service.bundles.zip_guard import (
    CHUNK_SIZE,
    MAX_JSON_OBJECT_BYTES,
    MAX_TOTAL_JSON_BYTES,
    open_verified_archive,
)
from opendv.service.os_platform import (
    anchor_workspace_path,
    replace_with_retry,
    validate_workspace_containment,
    validate_workspace_path_syntax,
)
from opendv.verifier._v5_lock_specs import extract_locked_hub_grain

if TYPE_CHECKING:
    from opendv.models.project_spi import ProjectView
    from opendv.project.core.service import ProjectService

MAX_CONTRACT_FILE_BYTES: Final[int] = 16 * 1024 * 1024
_GIT_SHA_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_SAFE_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def conf_error(detail: str, *, entity_name: str = "", field: str = "") -> OpenDVError:
    """Build a VERIFICATION_GATE_FAILED error tagged with conformance_contract_violation."""
    ctx: dict[str, str | int | bool | None] = {"reason": CONFORMANCE_CONTRACT_VIOLATION}
    if entity_name:
        ctx["entity_name"] = entity_name
    if field:
        ctx["field"] = field
    return OpenDVError(detail, error_code=ErrorCode.VERIFICATION_GATE_FAILED, context=ctx)


def epoch_conflict(detail: str, *, entity_name: str) -> OpenDVError:
    """Build a REVISION_CONFLICT error tagged with mounted_epoch_superseded."""
    return OpenDVError(
        detail,
        error_code=ErrorCode.REVISION_CONFLICT,
        context={"reason": MOUNTED_EPOCH_SUPERSEDED, "entity_name": entity_name},
    )


@contextmanager
def open_writable_wave_context(
    project_service: ProjectService,
    project_id: str,
    wave_id: str | None,
) -> Iterator[tuple[ProjectView, str | None]]:
    """Acquire registry+project locks, resolve target wave, and reject SEALED waves."""
    with project_service.registry_and_project_lock(project_id):
        view = project_service.get_project_view(project_id)
        eff_wave_id = wave_id if wave_id is not None else view.open_wave_id
        if eff_wave_id is not None:
            wv = next((w for w in view.waves if w.wave_id == eff_wave_id), None)
            if wv is not None and wv.status == "SEALED":
                raise OpenDVError(
                    f"Wave '{eff_wave_id}' is SEALED.",
                    error_code=ErrorCode.WAVE_SEALED,
                    context={"wave_id": eff_wave_id},
                )
        yield view, eff_wave_id


def validate_contract_filename_stem(name: str, label: str) -> str:
    """Reject empty, traversal, reserved, or trailing-dot/space contract identifiers."""
    if (
        not name
        or name != name.strip()
        or name.endswith(".")
        or not _SAFE_NAME_RE.fullmatch(name)
        or ".." in name
        or name.lower() in WINDOWS_RESERVED_NAMES
        or name.split(".", 1)[0].lower() in WINDOWS_RESERVED_NAMES
    ):
        raise OpenDVError(
            f"Invalid {label} name '{name}'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": label},
        )
    return name


def allowed_registry_roots(workspace_root: Path | None = None) -> tuple[Path, ...]:
    """Resolve OPENDV_WORKSPACE_ROOTS entries or fall back to workspace_root / cwd."""
    env_val = os.environ.get("OPENDV_WORKSPACE_ROOTS", "").strip()
    if env_val:
        roots = tuple(Path(item.strip()) for item in env_val.split(os.pathsep) if item.strip())
        if roots:
            return roots
    return (workspace_root,) if workspace_root is not None else (Path.cwd(),)


def resolve_confined_path(
    raw_path: Path | str,
    *,
    workspace_root: Path | None = None,
    is_remote_request: bool = False,
    must_exist: bool = False,
    expect_dir: bool = False,
    label: str = "registry_path",
) -> tuple[Path, tuple[Path, ...]]:
    """Validate path containment, syntax, and symlink safety against OPENDV_WORKSPACE_ROOTS."""
    if is_remote_request:
        raise OpenDVError(
            f"Server filesystem {label} is forbidden on remote requests.",
            error_code=ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN,
            context={"field": label},
        )
    raw = os.fspath(raw_path)
    stripped = validate_workspace_path_syntax(raw)
    if ".." in Path(stripped).parts:
        raise OpenDVError(
            f"Path traversal '..' rejected in {label} '{raw}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            context={"field": label},
        )
    roots = allowed_registry_roots(workspace_root)
    stop_roots = build_stop_roots(roots)
    cand_raw = anchor_workspace_path(stripped, workspace_root) if workspace_root else stripped
    cand = Path(cand_raw)
    if ".." in cand.parts:
        raise OpenDVError(
            f"Path traversal '..' rejected in {label} '{raw}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            context={"field": label},
        )
    # Check symlinks before realpath resolution so links escaping roots fail closed.
    reject_symlinks_on_path_and_ancestors(cand, stop_roots=stop_roots)
    resolved = validate_workspace_containment(
        cand, allowed_roots=roots, is_remote_request=is_remote_request
    )
    reject_symlinks_on_path_and_ancestors(resolved, stop_roots=stop_roots)
    if must_exist:
        if expect_dir and not resolved.is_dir():
            raise OpenDVError(
                f"Directory for {label} not found: '{raw}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                context={"field": label},
            )
        if not expect_dir and not resolved.is_file():
            raise OpenDVError(
                f"File for {label} not found: '{raw}'.",
                error_code=ErrorCode.RESOURCE_NOT_FOUND,
                context={"field": label},
            )
    return resolved, stop_roots


def compute_contract_sha256(payload: Mapping[str, Any]) -> str:
    """Compute RFC 8785 JCS SHA-256 over a contract mapping excluding contract_sha256."""
    filtered = {k: v for k, v in payload.items() if k != "contract_sha256"}
    return sha256_jcs(filtered)


def compute_registry_merkle_sha256(file_digests: Mapping[str, str]) -> str:
    """Compute dynamic directory Merkle digest from sorted relative contract paths."""
    return sha256_jcs(dict(sorted(file_digests.items())))


def write_canonical_jcs_file(
    target: Path,
    payload: Mapping[str, Any],
    *,
    stop_roots: Sequence[Path],
) -> str:
    """Atomically write exact RFC 8785 JCS bytes (Disk Byte == Digest Preimage) and return SHA."""
    reject_symlinks_on_path_and_ancestors(target.parent, stop_roots=stop_roots)
    target.parent.mkdir(parents=True, exist_ok=True)
    reject_symlinks_on_path_and_ancestors(target, stop_roots=stop_roots)
    try:
        raw_bytes = dumps_jcs_bytes(dict(payload))
    except CanonicalizationError as exc:
        raise conf_error(f"Contract payload is not JCS-canonicalizable: {exc}") from exc
    digest = hashlib.sha256(raw_bytes).hexdigest()
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(target.parent), prefix=".tmp-conf-", suffix=".jcs", delete=False
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(raw_bytes)
            tmp.flush()
            os.fsync(tmp.fileno())
        reject_symlinks_on_path_and_ancestors(target, stop_roots=stop_roots)
        replace_with_retry(Path(tmp_path), target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                os.unlink(tmp_path)
    return digest


def read_canonical_jcs_json(
    path: Path,
    *,
    stop_roots: Sequence[Path],
) -> tuple[dict[str, Any], str]:
    """Open file with O_NOFOLLOW, parse JCS JSON, and return (dict, sha256_jcs)."""
    reject_symlinks_on_path_and_ancestors(path, stop_roots=stop_roots)
    st = path.lstat()
    if st.st_size > MAX_CONTRACT_FILE_BYTES:
        raise OpenDVError(
            f"Conformance contract '{path.name}' exceeds {MAX_CONTRACT_FILE_BYTES} byte limit.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    fd = safe_open_no_follow(path, os.O_RDONLY, stop_roots=stop_roots)
    with os.fdopen(fd, "rb") as fh:
        raw = fh.read(MAX_CONTRACT_FILE_BYTES + 1)
    if len(raw) > MAX_CONTRACT_FILE_BYTES:
        raise OpenDVError(
            f"Conformance contract '{path.name}' exceeds {MAX_CONTRACT_FILE_BYTES} byte limit.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )
    try:
        parsed = loads_jcs(raw)
    except (CanonicalizationError, ValueError, UnicodeDecodeError) as exc:
        raise conf_error(f"Invalid JCS JSON in '{path.name}': {exc}", field=path.name) from exc
    if not isinstance(parsed, dict):
        raise conf_error(f"Contract '{path.name}' must be a JSON object.", field=path.name)
    try:
        canonical = dumps_jcs_bytes(parsed)
    except CanonicalizationError as exc:
        raise conf_error(
            f"Non-canonical contract JSON in '{path.name}': {exc}", field=path.name
        ) from exc
    if raw != canonical:
        raise conf_error(
            f"Non-canonical JCS bytes in '{path.name}' (Disk Byte != Digest Preimage).",
            field=path.name,
        )
    return parsed, hashlib.sha256(canonical).hexdigest()


def read_git_commit_sha(registry_dir: Path) -> str | None:
    """Return Git HEAD SHA for registry_dir if inside a Git repo, else None."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(registry_dir), "rev-parse", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip().lower()
    return sha if _GIT_SHA_RE.fullmatch(sha) else None


def sign_logical_port(port: LogicalPortContractSpec) -> LogicalPortContractSpec:
    """Return copy of port with deterministic contract_sha256 populated."""
    digest = compute_contract_sha256(port.model_dump(mode="json"))
    return port.model_copy(update={"contract_sha256": digest})


def build_published_contract_from_ir(
    ir: CertifiedVaultIR,
    *,
    contract_epoch: int | None = None,
    target_schema_hint: str = "vault_core",
    glossary_terms: Mapping[str, GlossaryTermSpec] | None = None,
    hub_filter: str | None = None,
) -> PublishedDomainContract:
    """Derive a signed PublishedDomainContract snapshot from a CertifiedVaultIR."""
    eff_epoch = ir.wave_number if contract_epoch is None else contract_epoch
    mounted_hubs = {mc.entity_name for mc in ir.mounted_contracts}
    ports_by_entity: dict[str, list[LogicalPortContractSpec]] = {}
    signed_ports = [sign_logical_port(lp) for lp in ir.logical_ports]
    for lp in signed_ports:
        ports_by_entity.setdefault(lp.entity_name, []).append(lp)

    hub_specs: list[EnterpriseHubContractSpec] = []
    for hub in sorted(ir.hubs, key=lambda h: h.hub_name):
        if hub.is_planned_concept or hub.hub_name in mounted_hubs:
            continue
        if hub_filter is not None and hub.hub_name != hub_filter:
            continue
        if hub.hash_recipe is None:
            continue
        grain: LockedHubGrainSpec = extract_locked_hub_grain(hub, ir)
        if not grain.canonical_bk_tuple:
            bks = tuple(hub_canonical_bk_cols(hub))
            grain = grain.model_copy(update={"canonical_bk_tuple": bks})
        term = (glossary_terms or {}).get(hub.concept_uri or "") or GlossaryTermSpec(
            label=hub.hub_name.removeprefix("hub_").replace("_", " ").title(),
            definition=f"Enterprise Hub contract for {hub.hub_name}.",
            kind="entity",
        )
        hub_specs.append(
            EnterpriseHubContractSpec(
                hub_name=hub.hub_name,
                concept_uri=hub.concept_uri or f"urn:opendv:hub:{hub.hub_name}",
                glossary_term=term,
                contract_epoch=eff_epoch,
                grain_lock=grain,
                hash_recipe=hub.hash_recipe,
                witness_vectors=[],
                exported_ports=ports_by_entity.get(hub.hub_name, []),
                owner_project_id=ir.project_id,
                target_schema_hint=target_schema_hint,
                status="ACTIVE",
            )
        )
    draft = PublishedDomainContract(
        project_id=ir.project_id,
        wave_number=ir.wave_number,
        contract_epoch=eff_epoch,
        hub_contracts=hub_specs,
        logical_ports=signed_ports,
        contract_sha256="",
    )
    return draft.model_copy(
        update={"contract_sha256": compute_contract_sha256(draft.model_dump(mode="json"))}
    )


def verify_published_contract_digest(contract: PublishedDomainContract) -> None:
    """Fail closed if contract_sha256 or any embedded/exported port digest is blank or wrong."""
    if not contract.contract_sha256.strip():
        raise conf_error(
            f"PublishedDomainContract missing contract_sha256 for '{contract.project_id}'.",
            entity_name=contract.project_id,
            field="contract_sha256",
        )
    expected = compute_contract_sha256(contract.model_dump(mode="json"))
    if contract.contract_sha256.strip().lower() != expected:
        raise conf_error(
            f"PublishedDomainContract digest mismatch for '{contract.project_id}': "
            f"expected {expected}, got {contract.contract_sha256}.",
            entity_name=contract.project_id,
            field="contract_sha256",
        )
    all_ports = [
        *contract.logical_ports,
        *(lp for hc in contract.hub_contracts for lp in hc.exported_ports),
    ]
    for lp in all_ports:
        if not lp.contract_sha256.strip():
            raise conf_error(
                f"LogicalPortContractSpec missing contract_sha256 for '{lp.port_view_name}'.",
                entity_name=lp.port_view_name,
                field="contract_sha256",
            )
        exp_p = compute_contract_sha256(lp.model_dump(mode="json"))
        if lp.contract_sha256.strip().lower() != exp_p:
            raise conf_error(
                f"LogicalPortContractSpec digest mismatch for '{lp.port_view_name}'.",
                entity_name=lp.port_view_name,
                field="contract_sha256",
            )


def extract_published_contract_from_bundle(
    bundle_path: Path,
    *,
    stop_roots: Sequence[Path] = (),
) -> PublishedDomainContract:
    """Extract a verified PublishedDomainContract from a streaming .opendv.zip archive."""
    with open_verified_archive(bundle_path, stop_roots=stop_roots) as (verified, zf):
        if "artifacts/published_contract.json" in verified.json_entry_names:
            entries = read_non_blob_json_entries(
                zf,
                ("artifacts/published_contract.json",),
                max_entry_bytes=MAX_JSON_OBJECT_BYTES,
                max_total_bytes=MAX_TOTAL_JSON_BYTES,
                chunk_size=CHUNK_SIZE,
            )
            raw_c = parse_json_bounded(
                entries["artifacts/published_contract.json"],
                max_bytes=MAX_JSON_OBJECT_BYTES,
                max_depth=MAX_JSON_NESTING_DEPTH,
                label="artifacts/published_contract.json",
            )
            try:
                contract = PublishedDomainContract.model_validate(raw_c)
            except ValidationError as exc:
                raise conf_error(f"Invalid published_contract.json in bundle: {exc}") from exc
            verify_published_contract_digest(contract)
            return contract

        meta = read_non_blob_json_entries(
            zf,
            ("project.json",) if "project.json" in verified.json_entry_names else (),
            max_entry_bytes=MAX_JSON_OBJECT_BYTES,
            max_total_bytes=MAX_TOTAL_JSON_BYTES,
            chunk_size=CHUNK_SIZE,
        )
        if "project.json" not in meta:
            raise conf_error("Bundle is missing required project.json.")
        snapshot = BundleProjectSnapshot.model_validate(
            parse_json_bounded(
                meta["project.json"],
                max_bytes=MAX_JSON_OBJECT_BYTES,
                max_depth=MAX_JSON_NESTING_DEPTH,
                label="project.json",
            )
        )
        if "artifacts/vault_ir.json" not in verified.json_entry_names:
            raise conf_error(
                f"Bundle for '{snapshot.project_id}' contains no vault_ir or published_contract."
            )
        best_env: ArtifactEnvelope | None = None
        best_score: tuple[int, str] = (-1, "")
        for raw_elem in iter_json_array_elements(
            zf,
            "artifacts/vault_ir.json",
            max_element_bytes=MAX_JSON_OBJECT_BYTES,
            max_depth=MAX_JSON_NESTING_DEPTH,
            chunk_size=CHUNK_SIZE,
        ):
            obj = parse_json_bounded(
                raw_elem,
                max_bytes=MAX_JSON_OBJECT_BYTES,
                max_depth=MAX_JSON_NESTING_DEPTH,
                label="artifacts/vault_ir.json",
            )
            env = ArtifactEnvelope.model_validate(obj)
            if env.kind != ArtifactKind.VAULT_IR or env.payload is None:
                continue
            score = (
                2
                if env.revision_id == snapshot.active_vault_ir_rev_id
                else (1 if env.is_active else 0),
                env.created_at,
            )
            if score > best_score:
                best_score = score
                best_env = env
        if best_env is None or best_env.payload is None:
            raise conf_error(f"Bundle for '{snapshot.project_id}' has no usable Vault IR.")

        payload = best_env.payload
        if is_merkle_manifest_dict(payload):
            manifest = MerkleArtifactManifest.model_validate(payload)
            needed_keys = {
                (str(ekind), sha)
                for ekind, mapping in manifest.sorted_leaves.items()
                for sha in mapping.values()
            }
            leaf_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            shard_names = [n for n in verified.blob_entry_names if is_blob_shard_member(n)]
            if needed_keys and shard_names:

                def _capture_leaf(
                    sha: str, ekind: str, _ekey: str, jcs_json: dict[str, Any]
                ) -> None:
                    key = (ekind, sha)
                    if key in needed_keys:
                        leaf_by_key[key] = jcs_json

                for _ in iter_verified_blob_rows(
                    zf, shard_names, verified.verified_blob_kinds, on_leaf=_capture_leaf
                ):
                    pass
            fetched: dict[Any, dict[str, dict[str, Any]]] = {}
            for ekind, mapping in manifest.sorted_leaves.items():
                bucket: dict[str, dict[str, Any]] = {}
                for ekey, sha in mapping.items():
                    key = (str(ekind), sha)
                    if key not in leaf_by_key:
                        raise conf_error(
                            f"Bundle missing Merkle leaf '{sha}' for '{ekind}:{ekey}'."
                        )
                    bucket[ekey] = leaf_by_key[key]
                fetched[ekind] = bucket
            payload = reassemble_payload_from_leaves(
                manifest, fetched, revision_id=best_env.revision_id
            )
        ir = CertifiedVaultIR.model_validate(payload)
        return build_published_contract_from_ir(ir)


__all__ = [
    "MAX_CONTRACT_FILE_BYTES",
    "allowed_registry_roots",
    "build_published_contract_from_ir",
    "compute_contract_sha256",
    "compute_registry_merkle_sha256",
    "conf_error",
    "epoch_conflict",
    "extract_published_contract_from_bundle",
    "open_writable_wave_context",
    "read_canonical_jcs_json",
    "read_git_commit_sha",
    "resolve_confined_path",
    "sign_logical_port",
    "validate_contract_filename_stem",
    "verify_published_contract_digest",
    "write_canonical_jcs_file",
]
