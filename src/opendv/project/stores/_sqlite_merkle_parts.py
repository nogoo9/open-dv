"""Pure decomposition and JCS verification helpers for Merkle artifact storage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any, Final

from pydantic import ValidationError

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import (
    CanonicalizationError,
    dumps_jcs,
    dumps_jcs_bytes,
    loads_jcs,
    sha256_jcs,
)
from opendv.models.merkle import MerkleArtifactManifest, MerkleEntityKind
from opendv.models.project_spi import ArtifactKind
from opendv.project.stores._sqlite_merkle_hydrate import (
    _EVO_EMPTY_COLS,
    _EVO_EMPTY_TYPES,
    _VAULT_IR_LIST_SPECS,
    LOGICAL_SHA_KEY,
    MANIFEST_SHA_KEY,
    ORDER_KEY,
    corrupt_error,
    reassemble_payload_from_leaves,
)

DECOMPOSABLE_KINDS: Final[frozenset[ArtifactKind]] = frozenset(
    {
        ArtifactKind.VAULT_IR,
        ArtifactKind.SOURCE_PROFILE,
        ArtifactKind.ONTOLOGY,
        ArtifactKind.CATALOG_DESCRIPTIONS,
        ArtifactKind.EVOLUTION_LOCK,
    }
)

_RESERVED_KEYS: Final[frozenset[str]] = frozenset({ORDER_KEY, LOGICAL_SHA_KEY, MANIFEST_SHA_KEY})


def is_merkle_manifest_dict(obj: Any) -> bool:
    """Return True if obj carries the Merkle artifact manifest envelope marker."""
    return isinstance(obj, Mapping) and obj.get("envelope_version") == "merkle_v1"


def compute_manifest_self_sha256(
    kind: ArtifactKind,
    header: Mapping[str, Any],
    sorted_leaves: Mapping[Any, Mapping[str, str]],
) -> str:
    """Compute canonical JCS SHA-256 over a manifest excluding `header['manifest_sha256']`."""
    hdr_no_self = {k: v for k, v in header.items() if k != MANIFEST_SHA_KEY}
    return sha256_jcs(
        {
            "envelope_version": "merkle_v1",
            "artifact_kind": str(kind),
            "header": hdr_no_self,
            "sorted_leaves": sorted_leaves,
        }
    )


def _invalid_arg(detail: str) -> OpenDVError:
    return OpenDVError(detail, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)


def decode_and_verify_blob(
    raw_bytes: Any, expected_sha: str, *, deep_verify: bool, revision_id: str | None = None
) -> dict[str, Any]:
    """Verify leaf SHA-256 (and optional canonical JCS round-trip) and decode to dict."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise corrupt_error(
            f"Blob '{expected_sha}' jcs_bytes is not binary.", revision_id=revision_id
        )
    data = bytes(raw_bytes)
    actual_sha = hashlib.sha256(data).hexdigest()
    if actual_sha != expected_sha:
        raise corrupt_error(
            f"Merkle leaf SHA-256 mismatch for '{expected_sha}': got '{actual_sha}'.",
            revision_id=revision_id,
        )
    try:
        parsed = loads_jcs(data)
        if deep_verify and dumps_jcs_bytes(parsed) != data:
            raise corrupt_error(
                f"Merkle leaf '{expected_sha}' is not canonical RFC 8785 JCS.",
                revision_id=revision_id,
            )
    except (
        json.JSONDecodeError,
        CanonicalizationError,
        OverflowError,
        UnicodeDecodeError,
        ValueError,
    ) as exc:
        raise corrupt_error(
            f"Merkle leaf JCS decode failed for '{expected_sha}': {exc}", revision_id=revision_id
        ) from exc
    if not isinstance(parsed, dict):
        raise corrupt_error(
            f"Merkle leaf '{expected_sha}' payload must be a JSON object.", revision_id=revision_id
        )
    return parsed


def _encode_rle(indices: list[int]) -> list[list[int]]:
    runs: list[list[int]] = []
    for idx in indices:
        if runs and runs[-1][0] == idx:
            runs[-1][1] += 1
        else:
            runs.append([idx, 1])
    return runs


def _decompose_keyed_list(
    header: dict[str, Any],
    order_map: dict[str, Any],
    leaves: dict[MerkleEntityKind, dict[str, dict[str, Any]]],
    field: str,
    ekind: MerkleEntityKind,
    key_field: str,
) -> None:
    if field not in header:
        return
    raw = header[field]
    if not isinstance(raw, list):
        raise _invalid_arg(f"Field '{field}' must be a list.")
    if not raw or all(isinstance(it, str) for it in raw):
        return
    keys: list[str] = []
    for it in raw:
        if not isinstance(it, dict) or not isinstance(it.get(key_field), str) or not it[key_field]:
            raise _invalid_arg(f"Items in '{field}' must be objects with non-empty '{key_field}'.")
        keys.append(str(it[key_field]))
    if len(set(keys)) != len(keys):
        raise _invalid_arg(f"Duplicate '{key_field}' keys found in '{field}'.")
    sorted_keys = sorted(keys)
    leaves[ekind] = {str(it[key_field]): it for it in raw}
    if keys != sorted_keys:
        idx_by_key = {k: i for i, k in enumerate(sorted_keys)}
        order_map[field] = [idx_by_key[k] for k in keys]
    del header[field]


def _bucket_by_table(
    header: dict[str, Any],
    order_map: dict[str, Any],
    leaves: dict[MerkleEntityKind, dict[str, dict[str, Any]]],
    field: str,
    ekind: MerkleEntityKind,
    table_key: str,
    wrap: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
) -> None:
    if field not in header:
        return
    raw = header[field]
    if not isinstance(raw, list):
        raise _invalid_arg(f"Field '{field}' must be a list.")
    if not raw:
        return
    grouped: dict[str, list[dict[str, Any]]] = {}
    seq_tids: list[str] = []
    for it in raw:
        if not isinstance(it, dict) or not isinstance(it.get(table_key), str) or not it[table_key]:
            raise _invalid_arg(f"Items in '{field}' must be objects with non-empty '{table_key}'.")
        tid = str(it[table_key])
        seq_tids.append(tid)
        grouped.setdefault(tid, []).append(it)
    sorted_tids = sorted(grouped)
    leaves[ekind] = {tid: wrap(tid, grouped[tid]) for tid in sorted_tids}
    canonical_tids = [tid for tid in sorted_tids for _ in grouped[tid]]
    if seq_tids != canonical_tids:
        tid_idx = {tid: i for i, tid in enumerate(sorted_tids)}
        order_map[field] = _encode_rle([tid_idx[tid] for tid in seq_tids])
    del header[field]


def _wrap_catalog_slice(tid: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    col_descs: dict[str, str] = {}
    seen: dict[str, int] = {}
    for local_idx, it in enumerate(items):
        col = it.get("column_name")
        base = (
            f"{col if col is not None else '__table__'}"
            f"::{it.get('origin', '')}::{it.get('origin_locator', '')}"
        )
        occ = seen.get(base, 0)
        seen[base] = occ + 1
        slot = base if occ == 0 else f"{base}#{occ}"
        col_descs[f"{local_idx}:{slot}"] = dumps_jcs(it)
    return {"table_id": tid, "column_descriptions": col_descs}


def _check_str_dict(
    obj: Any, val_type: type[Any], field: str, *, allow_bool: bool = True
) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise _invalid_arg(f"Field '{field}' must be an object.")
    for k, v in obj.items():
        if (
            not isinstance(k, str)
            or not isinstance(v, val_type)
            or (not allow_bool and isinstance(v, bool))
        ):
            raise _invalid_arg(f"Invalid entry for '{field}[{k!r}]'.")
    return obj


def _split_evolution_lock(
    header: dict[str, Any],
    order_map: dict[str, Any],
    leaves: dict[MerkleEntityKind, dict[str, dict[str, Any]]],
) -> None:
    lsc_d = (
        _check_str_dict(header["locked_source_columns"], list, "locked_source_columns")
        if "locked_source_columns" in header
        else {}
    )
    lsct_d = (
        _check_str_dict(header["locked_source_column_types"], dict, "locked_source_column_types")
        if "locked_source_column_types" in header
        else {}
    )
    hwms_d = (
        _check_str_dict(
            header["iceberg_high_water_marks"], int, "iceberg_high_water_marks", allow_bool=False
        )
        if "iceberg_high_water_marks" in header
        else {}
    )
    col_keys = sorted(set(lsc_d) | set(lsct_d) | set(hwms_d))
    if col_keys:
        bucket: dict[str, dict[str, Any]] = {}
        empty_cols: list[int] = []
        empty_types: list[int] = []
        for idx, tid in enumerate(col_keys):
            cols_val = lsc_d.get(tid, [])
            types_val = lsct_d.get(tid, {})
            if tid in lsc_d and not cols_val:
                empty_cols.append(idx)
            if tid in lsct_d and not types_val:
                empty_types.append(idx)
            bucket[tid] = {
                "table_id": tid,
                "locked_columns": cols_val,
                "locked_types": types_val,
                "iceberg_high_water_marks": {tid: hwms_d[tid]} if tid in hwms_d else {},
            }
        leaves["evolution_column_slice"] = bucket
        for key, d in (
            ("locked_source_columns", lsc_d),
            ("locked_source_column_types", lsct_d),
            ("iceberg_high_water_marks", hwms_d),
        ):
            if d:
                del header[key]
        if empty_cols:
            order_map[_EVO_EMPTY_COLS] = empty_cols
        if empty_types:
            order_map[_EVO_EMPTY_TYPES] = empty_types
    if "locked_sat_specs" in header:
        sat_d = _check_str_dict(header["locked_sat_specs"], dict, "locked_sat_specs")
        if sat_d:
            leaves["evolution_sat_slice"] = {
                k: {"sat_name": k, "locked_sat_spec": sat_d[k]} for k in sorted(sat_d)
            }
            del header["locked_sat_specs"]
    if "physical_aliases" in header:
        alias_d = _check_str_dict(header["physical_aliases"], str, "physical_aliases")
        if alias_d:
            leaves["evolution_alias_slice"] = {
                k: {"alias_key": k, "physical_alias": alias_d[k]} for k in sorted(alias_d)
            }
            del header["physical_aliases"]


def split_payload_to_leaves(
    kind: ArtifactKind, payload: dict[str, Any]
) -> tuple[dict[str, Any], dict[MerkleEntityKind, dict[str, dict[str, Any]]]]:
    """Decompose a supported artifact payload into header metadata and keyed leaf dicts."""
    collided = sorted(_RESERVED_KEYS & set(payload))
    if collided:
        raise _invalid_arg(f"Reserved Merkle header key(s) forbidden in payload: {collided}.")
    header = dict(payload)
    order_map: dict[str, Any] = {}
    leaves: dict[MerkleEntityKind, dict[str, dict[str, Any]]] = {}

    if kind == ArtifactKind.VAULT_IR:
        for field, ekind, key_field in _VAULT_IR_LIST_SPECS:
            _decompose_keyed_list(header, order_map, leaves, field, ekind, key_field)
        _bucket_by_table(
            header, order_map, leaves, "column_triage", "column_triage_slice", "table_id",
            lambda tid, items: {"table_id": tid, "entries": items},
        )
    elif kind == ArtifactKind.SOURCE_PROFILE:
        _decompose_keyed_list(header, order_map, leaves, "tables", "table_profile", "table_id")
        _bucket_by_table(
            header, order_map, leaves, "pk_containment_overlaps", "table_overlap_slice",
            "left_table_id", lambda tid, items: {"table_id": tid, "overlaps": items},
        )
    elif kind == ArtifactKind.ONTOLOGY and "concepts" in header:
        raw_concepts = header["concepts"]
        if not isinstance(raw_concepts, list):
            raise _invalid_arg("Field 'concepts' must be a list.")
        # Bare string lists are permitted only for legacy storage-layer test stubs
        if raw_concepts and not all(isinstance(c, str) for c in raw_concepts):
            seen_uris: set[str] = set()
            new_concepts: list[dict[str, Any]] = []
            for c in raw_concepts:
                if not isinstance(c, dict) or not isinstance(c.get("concept_uri"), str):
                    raise _invalid_arg("Ontology concepts must be objects with 'concept_uri'.")
                uri = str(c["concept_uri"])
                if uri in seen_uris:
                    raise _invalid_arg(f"Duplicate concept_uri '{uri}' in ontology.")
                seen_uris.add(uri)
                tb = c.get("table_bindings", [])
                if not isinstance(tb, list):
                    raise _invalid_arg(f"Concept '{uri}' table_bindings must be a list.")
                if tb:
                    leaves.setdefault("concept_binding_slice", {})[uri] = {
                        "concept_id": uri, "bindings": tb,
                    }
                    new_concepts.append({**c, "table_bindings": []})
                else:
                    new_concepts.append(c)
            header["concepts"] = new_concepts
    elif kind == ArtifactKind.CATALOG_DESCRIPTIONS:
        _bucket_by_table(
            header, order_map, leaves, "entries", "catalog_description_slice",
            "table_id", _wrap_catalog_slice,
        )
    elif kind == ArtifactKind.EVOLUTION_LOCK:
        _split_evolution_lock(header, order_map, leaves)

    if order_map:
        header[ORDER_KEY] = order_map
    return header, leaves


def verify_merkle_manifest_lookup(
    conn: sqlite3.Connection,
    revision_id: str,
    kind: ArtifactKind,
    parsed_manifest: dict[str, Any],
    *,
    expected_logical_sha: str | None = None,
) -> list[str]:
    """Validate Merkle manifest schema, self-digest, logical SHA, and `entity_lookup` bijection."""
    try:
        manifest = MerkleArtifactManifest.model_validate(parsed_manifest)
    except ValidationError as exc:
        return [f"Merkle manifest schema invalid for '{revision_id}': {exc}"]
    if manifest.artifact_kind != kind:
        return [
            f"Merkle manifest kind mismatch for '{revision_id}': "
            f"expected {kind}, got {manifest.artifact_kind}"
        ]
    errors: list[str] = []
    recorded_self = manifest.header.get(MANIFEST_SHA_KEY)
    computed_self = compute_manifest_self_sha256(
        manifest.artifact_kind, manifest.header, manifest.sorted_leaves
    )
    if not isinstance(recorded_self, str) or recorded_self != computed_self:
        errors.append(
            f"JCS SHA-256 mismatch for Merkle manifest '{revision_id}': "
            f"expected {recorded_self!r}, got {computed_self}"
        )
    if expected_logical_sha is not None:
        recorded_logical = manifest.header.get(LOGICAL_SHA_KEY)
        if not isinstance(recorded_logical, str) or recorded_logical != expected_logical_sha:
            errors.append(
                f"Logical content_sha256 mismatch for '{revision_id}': "
                f"manifest={recorded_logical!r}, row={expected_logical_sha!r}"
            )
    expected = {
        (str(ekind), str(ekey)): str(esha)
        for ekind, mapping in manifest.sorted_leaves.items()
        for ekey, esha in mapping.items()
    }
    seen: set[tuple[str, str]] = set()
    for row in conn.execute(
        "SELECT entity_kind, entity_key, entity_sha256 FROM entity_lookup WHERE revision_id = ?",
        (revision_id,),
    ):
        pair = (str(row["entity_kind"]), str(row["entity_key"]))
        actual_sha = str(row["entity_sha256"])
        if pair not in expected:
            errors.append(f"Orphan entity_lookup row for '{revision_id}': {pair[0]}:{pair[1]}")
            continue
        seen.add(pair)
        if actual_sha != expected[pair]:
            errors.append(
                f"entity_lookup SHA-256 mismatch for '{revision_id}' {pair[0]}:{pair[1]}: "
                f"expected {expected[pair]}, got {actual_sha}"
            )
    missing = set(expected) - seen
    if missing:
        errors.append(f"Missing entity_lookup rows for '{revision_id}': {sorted(missing)[:5]}")
    return errors


def verify_entity_blobs_stream(
    conn: sqlite3.Connection, *, deep_verify: bool = False
) -> list[str]:
    """Verify every `entity_blobs` row in one streaming cursor pass."""
    errors: list[str] = []
    for row in conn.execute(
        "SELECT entity_sha256, entity_kind, entity_key, jcs_bytes FROM entity_blobs"
    ):
        try:
            decode_and_verify_blob(
                row["jcs_bytes"], str(row["entity_sha256"]), deep_verify=deep_verify
            )
        except OpenDVError as exc:
            errors.append(exc.detail)
    return errors


__all__ = [
    "DECOMPOSABLE_KINDS",
    "LOGICAL_SHA_KEY",
    "MANIFEST_SHA_KEY",
    "ORDER_KEY",
    "compute_manifest_self_sha256",
    "corrupt_error",
    "decode_and_verify_blob",
    "is_merkle_manifest_dict",
    "reassemble_payload_from_leaves",
    "split_payload_to_leaves",
    "verify_entity_blobs_stream",
    "verify_merkle_manifest_lookup",
]
