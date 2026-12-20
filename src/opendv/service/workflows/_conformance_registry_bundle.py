"""Git HEAD SHA, published-contract signing, and streaming bundle extraction helpers."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from opendv.models.conformance import (
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    PublishedDomainContract,
)
from opendv.models.errors import CONFORMANCE_CONTRACT_VIOLATION, ErrorCode, OpenDVError
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.merkle import MerkleArtifactManifest
from opendv.models.project import BundleProjectSnapshot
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
from opendv.verifier._v5_lock_specs import extract_locked_hub_grain

_GIT_SHA_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


def _conf_error(detail: str, *, entity_name: str = "", field: str = "") -> OpenDVError:
    ctx: dict[str, str | int | bool | None] = {"reason": CONFORMANCE_CONTRACT_VIOLATION}
    if entity_name:
        ctx["entity_name"] = entity_name
    if field:
        ctx["field"] = field
    return OpenDVError(detail, error_code=ErrorCode.VERIFICATION_GATE_FAILED, context=ctx)


def _contract_sha(payload: Mapping[str, Any]) -> str:
    return sha256_jcs({k: v for k, v in payload.items() if k != "contract_sha256"})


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
    digest = _contract_sha(port.model_dump(mode="json"))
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
        update={"contract_sha256": _contract_sha(draft.model_dump(mode="json"))}
    )


def verify_published_contract_digest(contract: PublishedDomainContract) -> None:
    """Fail closed if contract_sha256 or any embedded/exported port digest is blank or wrong."""
    if not contract.contract_sha256.strip():
        raise _conf_error(
            f"PublishedDomainContract missing contract_sha256 for '{contract.project_id}'.",
            entity_name=contract.project_id,
            field="contract_sha256",
        )
    expected = _contract_sha(contract.model_dump(mode="json"))
    if contract.contract_sha256.strip().lower() != expected:
        raise _conf_error(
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
            raise _conf_error(
                f"LogicalPortContractSpec missing contract_sha256 for '{lp.port_view_name}'.",
                entity_name=lp.port_view_name,
                field="contract_sha256",
            )
        exp_p = _contract_sha(lp.model_dump(mode="json"))
        if lp.contract_sha256.strip().lower() != exp_p:
            raise _conf_error(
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
                raise _conf_error(f"Invalid published_contract.json in bundle: {exc}") from exc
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
            raise _conf_error("Bundle is missing required project.json.")
        snapshot = BundleProjectSnapshot.model_validate(
            parse_json_bounded(
                meta["project.json"],
                max_bytes=MAX_JSON_OBJECT_BYTES,
                max_depth=MAX_JSON_NESTING_DEPTH,
                label="project.json",
            )
        )
        if "artifacts/vault_ir.json" not in verified.json_entry_names:
            raise _conf_error(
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
            raise _conf_error(f"Bundle for '{snapshot.project_id}' has no usable Vault IR.")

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
                        raise _conf_error(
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
    "build_published_contract_from_ir",
    "extract_published_contract_from_bundle",
    "read_git_commit_sha",
    "sign_logical_port",
    "verify_published_contract_digest",
]
