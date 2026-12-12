"""Pure-JSON runtime Reference Pack v2 installation, lookup, and resolution (Layer-4)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from opendv.grounding.providers.pack.loader import (
    BUNDLED_REFERENCE_PACK_FILES,
    BUNDLED_REFERENCE_PACK_IDS,
    MAX_DISK_SIZE_BYTES,
    ReferencePackLoader,
    get_bundled_reference_pack_digests,
    get_reference_pack_loader,
    resolve_bundled_pack_path,
)
from opendv.models._project_staging import validate_reference_pack_id
from opendv.models.errors import ErrorCode, OpenDVError, ReferenceOntologyCorruptError
from opendv.models.grounding import FiboSyncResp
from opendv.models.json_hasher import dumps_jcs_bytes
from opendv.service.bundles.zip_guard import validate_containment
from opendv.service.fibo_pack_ops import (
    _HEX64_RE,
    _read_bounded_no_follow,
    _read_packs_index,
    _sanitize_tag,
    _validate_local_file_path,
)
from opendv.service.os_platform import (
    atomic_write_bytes,
    atomic_write_text,
    resolve_user_state_dir,
    set_owner_only_permissions,
)

_CANONICAL_BUNDLED_FILENAMES: Final[frozenset[str]] = frozenset(
    {"fibo-core-pack.json", *BUNDLED_REFERENCE_PACK_FILES.values()}
)
_FILENAME_DIGEST_RE: Final[re.Pattern[str]] = re.compile(r"^.+?-([0-9a-f]{8})\.json$")


def _require_clean_pack_id(pack_id: str | None) -> str:
    try:
        clean_id = validate_reference_pack_id(pack_id)
    except ValueError as exc:
        raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc
    if not clean_id:
        raise OpenDVError(
            "Reference pack_id cannot be empty.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return clean_id


def resolve_reference_packs_dir(
    pack_id: str,
    state_dir: Path | str | None = None,
) -> Path:
    """Resolve and secure <OS_USER_STATE>/opendv/packs/<pack_id>/ with owner-only ACLs."""
    clean_id = _require_clean_pack_id(pack_id)
    packs_dir = (resolve_user_state_dir(state_dir) / "packs" / clean_id).resolve()
    packs_dir.mkdir(parents=True, exist_ok=True)
    set_owner_only_permissions(packs_dir)
    return packs_dir


def _update_packs_index(
    packs_dir: Path,
    *,
    safe_tag: str,
    pack_id: str,
    dest_path: Path,
    sha256: str,
    version: str,
) -> None:
    index_data = _read_packs_index(packs_dir)
    packs_map = dict(index_data.get("packs", {}))
    packs_map[safe_tag] = {
        "installed_at": datetime.now(UTC).isoformat(),
        "pack_id": pack_id,
        "pack_path": str(dest_path),
        "sha256": sha256,
        "upstream_tag": safe_tag,
        "version": version,
    }
    payload = json.dumps({"active_tag": safe_tag, "packs": packs_map}, indent=2, sort_keys=True)
    atomic_write_text(packs_dir / "packs_index.json", payload, owner_only=True)


def install_reference_pack(
    pack_file: Path | str,
    *,
    pack_id: str | None = None,
    tag: str | None = None,
    state_dir: Path | str | None = None,
) -> FiboSyncResp:
    """Verify Pack v2 JCS integrity and install under <OS_USER_STATE>/opendv/packs/<pack_id>/."""
    cand_path = _validate_local_file_path(pack_file)
    raw_bytes = _read_bounded_no_follow(cand_path, max_bytes=MAX_DISK_SIZE_BYTES)
    computed_sha = hashlib.sha256(raw_bytes).hexdigest()
    sha8 = computed_sha[:8]

    fname_match = _FILENAME_DIGEST_RE.match(cand_path.name)
    if (
        fname_match is not None
        and cand_path.name not in _CANONICAL_BUNDLED_FILENAMES
        and fname_match.group(1) != sha8
    ):
        raise ReferenceOntologyCorruptError(
            f"Pack filename digest '{fname_match.group(1)}' does not match SHA-256 '{sha8}'."
        )

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReferenceOntologyCorruptError(f"Invalid reference pack JSON: {exc}") from exc

    if dumps_jcs_bytes(parsed) != raw_bytes:
        raise ReferenceOntologyCorruptError(
            "Reference Pack v2 bytes are not canonical RFC 8785 JCS "
            "(zero trailing newline required)."
        )

    loader = ReferencePackLoader.from_bytes(
        raw_bytes,
        expected_sha256=computed_sha,
        verify_integrity=True,
        allow_empty_properties=True,
    )
    try:
        eff_pack_id = validate_reference_pack_id(loader.pack_id)
    except ValueError as exc:
        raise ReferenceOntologyCorruptError(
            f"Invalid reference pack metadata pack_id '{loader.pack_id}': {exc}"
        ) from exc
    if not eff_pack_id:
        raise ReferenceOntologyCorruptError("Reference pack metadata pack_id cannot be empty.")

    if pack_id is not None:
        expected_id = _require_clean_pack_id(pack_id)
        if expected_id != eff_pack_id:
            raise OpenDVError(
                f"Reference pack metadata pack_id '{eff_pack_id}' does not match "
                f"expected '{expected_id}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )

    meta = loader.get_pack_metadata()
    raw_tag = tag if (tag is not None and tag.strip()) else str(
        meta.get("upstream_tag") or loader.version
    )
    safe_tag = _sanitize_tag(raw_tag)

    packs_dir = resolve_reference_packs_dir(eff_pack_id, state_dir)
    dest_path = (packs_dir / f"{eff_pack_id}-{safe_tag}-{sha8}.json").resolve()
    validate_containment(packs_dir, dest_path)
    atomic_write_bytes(dest_path, raw_bytes, owner_only=True)
    _update_packs_index(
        packs_dir,
        safe_tag=safe_tag,
        pack_id=eff_pack_id,
        dest_path=dest_path,
        sha256=computed_sha,
        version=loader.version,
    )
    return FiboSyncResp(
        installed_pack_path=str(dest_path), pack_sha256=computed_sha, upstream_tag=safe_tag
    )


def _load_verified_installed_entry(
    packs_dir: Path,
    clean_id: str,
    selected_tag: str,
    entry: Any,
) -> tuple[Path, ReferencePackLoader]:
    if not isinstance(entry, dict):
        raise ReferenceOntologyCorruptError(f"Malformed packs_index entry for '{selected_tag}'.")
    expected_sha = str(entry.get("sha256", "")).strip().lower()
    raw_pack_path = entry.get("pack_path")
    if not _HEX64_RE.fullmatch(expected_sha) or not isinstance(raw_pack_path, str):
        raise ReferenceOntologyCorruptError(
            f"Malformed sha256 or pack_path in packs_index.json for '{selected_tag}'."
        )
    cand_path = _validate_local_file_path(raw_pack_path)
    validate_containment(packs_dir, cand_path)
    raw_bytes = _read_bounded_no_follow(
        cand_path,
        max_bytes=MAX_DISK_SIZE_BYTES,
        stop_roots=(packs_dir,),
    )
    loader = ReferencePackLoader.from_bytes(
        raw_bytes,
        expected_sha256=expected_sha,
        verify_integrity=True,
        allow_empty_properties=True,
    )
    if loader.pack_id != clean_id:
        raise ReferenceOntologyCorruptError(
            f"Installed pack '{cand_path.name}' declares pack_id '{loader.pack_id}' "
            f"instead of '{clean_id}'."
        )
    return cand_path, loader


def load_installed_reference_pack(
    pack_id: str,
    *,
    tag: str | None = None,
    state_dir: Path | str | None = None,
) -> tuple[Path, ReferencePackLoader]:
    """Load and SHA-256-verify an installed Pack v2 for pack_id."""
    clean_id = _require_clean_pack_id(pack_id)
    packs_dir = resolve_reference_packs_dir(clean_id, state_dir)
    index_data = _read_packs_index(packs_dir)
    packs_map = index_data.get("packs", {})
    selected_tag = _sanitize_tag(tag) if tag is not None else index_data.get("active_tag")
    if not isinstance(selected_tag, str) or selected_tag not in packs_map:
        raise OpenDVError(
            f"Installed reference pack '{clean_id}' not found for tag "
            f"'{selected_tag or 'active'}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return _load_verified_installed_entry(
        packs_dir, clean_id, selected_tag, packs_map[selected_tag]
    )


def list_available_reference_packs(
    *,
    state_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """List bundled and locally installed Reference Packs with metadata summaries."""
    summaries: list[dict[str, Any]] = []
    digests = get_bundled_reference_pack_digests()
    for pid in BUNDLED_REFERENCE_PACK_IDS:
        sha = digests.get(pid)
        if sha is None:
            continue
        try:
            b_path = resolve_bundled_pack_path(pid)
            path_str: str | None = str(b_path)
        except OpenDVError:
            path_str = None
        summaries.append(
            {
                "pack_id": pid,
                "source": "bundled",
                "sha256": sha,
                "pack_path": path_str,
            }
        )

    packs_root = resolve_user_state_dir(state_dir) / "packs"
    if packs_root.is_dir():
        for child in sorted(packs_root.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or os.path.islink(child):
                continue
            index_file = child / "packs_index.json"
            if not os.path.lexists(index_file):
                continue
            index_data = _read_packs_index(child)
            packs_map = index_data.get("packs", {})
            active_tag = index_data.get("active_tag")
            active_entry = (
                packs_map.get(active_tag)
                if isinstance(active_tag, str) and isinstance(packs_map, dict)
                else None
            )
            active_d = active_entry if isinstance(active_entry, dict) else {}
            summaries.append(
                {
                    "pack_id": child.name,
                    "source": "installed",
                    "active_tag": active_tag,
                    "tags": sorted(packs_map) if isinstance(packs_map, dict) else [],
                    "sha256": active_d.get("sha256"),
                    "version": active_d.get("version"),
                    "pack_path": active_d.get("pack_path"),
                }
            )
    return summaries


def resolve_reference_pack_loader(
    pack_id: str,
    *,
    pack_path: Path | str | None = None,
    pack_bytes: bytes | None = None,
    state_dir: Path | str | None = None,
) -> ReferencePackLoader:
    """Resolve explicit bytes/path, installed pack in state_dir, or bundled pack loader."""
    if pack_path is not None and pack_bytes is not None:
        raise OpenDVError(
            "Specify at most one of pack_path or pack_bytes.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if pack_bytes is not None:
        return ReferencePackLoader.from_bytes(
            pack_bytes,
            verify_integrity=True,
            allow_empty_properties=True,
        )
    if pack_path is not None:
        cand = _validate_local_file_path(pack_path)
        _read_bounded_no_follow(cand, max_bytes=MAX_DISK_SIZE_BYTES)
        return ReferencePackLoader(
            pack_path=cand,
            verify_integrity=True,
            allow_empty_properties=True,
        )

    clean_id = _require_clean_pack_id(pack_id)
    installed_dir = resolve_user_state_dir(state_dir) / "packs" / clean_id
    if os.path.lexists(installed_dir / "packs_index.json"):
        idx = _read_packs_index(installed_dir)
        if idx.get("active_tag"):
            _, loader = load_installed_reference_pack(clean_id, state_dir=state_dir)
            return loader

    if clean_id in BUNDLED_REFERENCE_PACK_IDS:
        return get_reference_pack_loader(
            pack_id=clean_id,
            verify_integrity=True,
            allow_empty_properties=(clean_id != "fibo-core"),
        )

    raise OpenDVError(
        f"Reference pack '{clean_id}' is neither installed nor bundled.",
        error_code=ErrorCode.RESOURCE_NOT_FOUND,
    )


__all__ = [
    "install_reference_pack",
    "list_available_reference_packs",
    "load_installed_reference_pack",
    "resolve_reference_pack_loader",
    "resolve_reference_packs_dir",
]
