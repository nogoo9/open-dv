"""Layer-2 content-addressed Merkle JCS persistence, diffing, GC, and cursor pagination."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from typing import Any, Final, cast

from pydantic import ValidationError

from opendv.models.errors import PAYLOAD_INLINE_LIMIT_EXCEEDED, ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, dumps_jcs_bytes, loads_jcs, sha256_jcs
from opendv.models.merkle import MerkleArtifactManifest, MerkleEntityKind, ScopedVaultSlice
from opendv.models.project_spi import ArtifactKind
from opendv.project.stores._sqlite_merkle_blobs import (
    decode_artifact_cursor,
    encode_artifact_cursor,
    get_entity_blob_for_db,
    list_artifacts_page,
    put_entity_blob_for_db,
)
from opendv.project.stores._sqlite_merkle_parts import (
    DECOMPOSABLE_KINDS,
    LOGICAL_SHA_KEY,
    MANIFEST_SHA_KEY,
    compute_manifest_self_sha256,
    corrupt_error,
    decode_and_verify_blob,
    is_merkle_manifest_dict,
    reassemble_payload_from_leaves,
    split_payload_to_leaves,
    verify_entity_blobs_stream,
    verify_merkle_manifest_lookup,
)

MAX_MERKLE_LEAF_BYTES: Final[int] = 262_144
MAX_MERKLE_MANIFEST_BYTES: Final[int] = 4 * 1024 * 1024
_SQLITE_IN_CHUNK: Final[int] = 900


def write_entity_lookup(
    conn: sqlite3.Connection, revision_id: str, manifest: MerkleArtifactManifest
) -> None:
    """Insert `entity_lookup` index rows for a persisted Merkle artifact revision."""
    rows = [
        (revision_id, ekind, ekey, esha)
        for ekind in sorted(manifest.sorted_leaves)
        for ekey, esha in sorted(manifest.sorted_leaves[ekind].items())
    ]
    if rows:
        conn.executemany(
            "INSERT INTO entity_lookup (revision_id, entity_kind, entity_key, entity_sha256) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )


def deconstruct_to_merkle(
    conn: sqlite3.Connection,
    revision_id: str,
    kind: ArtifactKind,
    payload: dict[str, Any],
    *,
    write_lookup: bool = True,
    logical_content_sha256: str | None = None,
) -> tuple[MerkleArtifactManifest, str, str]:
    """Decompose a supported artifact payload into canonical JCS `entity_blobs` rows."""
    if is_merkle_manifest_dict(payload):
        manifest = MerkleArtifactManifest.model_validate(payload)
        if manifest.artifact_kind != kind:
            raise OpenDVError(
                f"Merkle manifest artifact_kind '{manifest.artifact_kind}' != '{kind}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        header = dict(manifest.header)
        computed_self = compute_manifest_self_sha256(kind, header, manifest.sorted_leaves)
        if MANIFEST_SHA_KEY in header and header[MANIFEST_SHA_KEY] != computed_self:
            raise OpenDVError(
                f"Merkle manifest self-digest mismatch for '{revision_id}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if (
            logical_content_sha256 is not None
            and LOGICAL_SHA_KEY in header
            and header[LOGICAL_SHA_KEY] != logical_content_sha256.lower()
        ):
            raise OpenDVError(
                f"Merkle manifest logical_content_sha256 mismatch for '{revision_id}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if logical_content_sha256 is not None and LOGICAL_SHA_KEY not in header:
            header[LOGICAL_SHA_KEY] = logical_content_sha256.lower()
            computed_self = compute_manifest_self_sha256(kind, header, manifest.sorted_leaves)
        header[MANIFEST_SHA_KEY] = computed_self
        manifest = manifest.model_copy(update={"header": header})
        manifest_sha = computed_self
    else:
        logical_sha = (logical_content_sha256 or sha256_jcs(payload)).lower()
        header, leaf_payloads = split_payload_to_leaves(kind, payload)
        sorted_leaves: dict[MerkleEntityKind, dict[str, str]] = {}
        blob_rows: list[tuple[str, str, str, bytes]] = []
        for ekind in sorted(leaf_payloads):
            key_to_sha: dict[str, str] = {}
            for ekey in sorted(leaf_payloads[ekind]):
                raw_bytes = dumps_jcs_bytes(leaf_payloads[ekind][ekey])
                if len(raw_bytes) > MAX_MERKLE_LEAF_BYTES:
                    raise OpenDVError(
                        f"Merkle leaf '{ekind}:{ekey}' size {len(raw_bytes)} exceeds "
                        f"{MAX_MERKLE_LEAF_BYTES} bytes.",
                        error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                        context={
                            "reason": PAYLOAD_INLINE_LIMIT_EXCEEDED,
                            "entity_kind": ekind,
                            "entity_key": ekey,
                        },
                    )
                sha = hashlib.sha256(raw_bytes).hexdigest()
                key_to_sha[ekey] = sha
                blob_rows.append((sha, ekind, ekey, raw_bytes))
            sorted_leaves[ekind] = key_to_sha
        if blob_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO entity_blobs "
                "(entity_sha256, entity_kind, entity_key, jcs_bytes) VALUES (?, ?, ?, ?)",
                blob_rows,
            )
        header[LOGICAL_SHA_KEY] = logical_sha
        manifest_sha = compute_manifest_self_sha256(kind, header, sorted_leaves)
        header[MANIFEST_SHA_KEY] = manifest_sha
        manifest = MerkleArtifactManifest(
            envelope_version="merkle_v1",
            artifact_kind=kind,
            header=header,
            sorted_leaves=sorted_leaves,
        )

    manifest_bytes = dumps_jcs_bytes(manifest.model_dump(mode="json"))
    if len(manifest_bytes) > MAX_MERKLE_MANIFEST_BYTES:
        raise OpenDVError(
            f"Merkle manifest size {len(manifest_bytes)} exceeds "
            f"{MAX_MERKLE_MANIFEST_BYTES} bytes.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
            context={"reason": PAYLOAD_INLINE_LIMIT_EXCEEDED},
        )
    if write_lookup:
        write_entity_lookup(conn, revision_id, manifest)
    return manifest, manifest_bytes.decode("utf-8"), manifest_sha


def hydrate_from_merkle(
    conn: sqlite3.Connection,
    revision_id: str,
    manifest_or_raw: MerkleArtifactManifest | dict[str, Any] | str,
    *,
    deep_verify: bool = False,
) -> dict[str, Any]:
    """Reassemble a full artifact payload from its Merkle manifest and `entity_blobs`."""
    try:
        raw = loads_jcs(manifest_or_raw) if isinstance(manifest_or_raw, str) else manifest_or_raw
        manifest = (
            raw
            if isinstance(raw, MerkleArtifactManifest)
            else MerkleArtifactManifest.model_validate(raw)
        )
    except (json.JSONDecodeError, CanonicalizationError, ValidationError, ValueError) as exc:
        raise corrupt_error(
            f"Corrupt Merkle manifest for '{revision_id}': {exc}", revision_id=revision_id
        ) from exc

    expected: dict[tuple[str, str], str] = {
        (ekind, ekey): esha
        for ekind, mapping in manifest.sorted_leaves.items()
        for ekey, esha in mapping.items()
    }
    fetched: dict[MerkleEntityKind, dict[str, dict[str, Any]]] = {}
    decoded_cache: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str]] = set()
    if expected:
        cur = conn.execute(
            "SELECT l.entity_kind, l.entity_key, l.entity_sha256, b.jcs_bytes "
            "FROM entity_lookup l JOIN entity_blobs b ON b.entity_sha256 = l.entity_sha256 "
            "WHERE l.revision_id = ?",
            (revision_id,),
        )
        for row in cur:
            ekind_str, ekey, esha = (
                str(row["entity_kind"]),
                str(row["entity_key"]),
                str(row["entity_sha256"]),
            )
            exp_sha = expected.get((ekind_str, ekey))
            if exp_sha is None:
                raise corrupt_error(
                    f"Orphan entity_lookup row for '{revision_id}' ({ekind_str}:{ekey}).",
                    revision_id=revision_id,
                )
            if esha != exp_sha:
                raise corrupt_error(
                    f"entity_lookup SHA mismatch for '{revision_id}' ({ekind_str}:{ekey}).",
                    revision_id=revision_id,
                )
            seen.add((ekind_str, ekey))
            decoded = decoded_cache.get(esha)
            if decoded is None:
                decoded = decode_and_verify_blob(
                    row["jcs_bytes"], esha, deep_verify=deep_verify, revision_id=revision_id
                )
                decoded_cache[esha] = decoded
            fetched.setdefault(cast(MerkleEntityKind, ekind_str), {})[ekey] = decoded
        if seen != set(expected):
            missing = sorted(set(expected) - seen)[:5]
            raise corrupt_error(
                f"Missing Merkle leaf blobs for '{revision_id}': {missing}.",
                revision_id=revision_id,
            )
    return reassemble_payload_from_leaves(manifest, fetched, revision_id=revision_id)


def hydrate_scoped_slice(
    conn: sqlite3.Connection,
    project_id: str,
    revision_id: str,
    entity_keys_by_kind: Mapping[MerkleEntityKind, Sequence[str]],
    *,
    deep_verify: bool = False,
) -> ScopedVaultSlice:
    """Hydrate strictly the requested entity keys for `revision_id` without full reassembly."""
    rev_row = conn.execute(
        "SELECT content_sha256, "
        "json_extract(payload_json, '$.header.manifest_sha256') AS manifest_sha "
        "FROM artifacts WHERE revision_id = ?",
        (revision_id,),
    ).fetchone()
    if rev_row is None:
        raise OpenDVError(
            f"Artifact revision '{revision_id}' not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    normalized_keys: dict[MerkleEntityKind, list[str]] = {
        ekind: sorted(set(keys)) for ekind, keys in sorted(entity_keys_by_kind.items()) if keys
    }
    entities: dict[MerkleEntityKind, dict[str, dict[str, Any]]] = {}
    decoded_cache: dict[str, dict[str, Any]] = {}
    for ekind, keys in normalized_keys.items():
        for offset in range(0, len(keys), _SQLITE_IN_CHUNK):
            chunk = keys[offset : offset + _SQLITE_IN_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT l.entity_key, l.entity_sha256, b.jcs_bytes "
                "FROM entity_lookup l JOIN entity_blobs b ON b.entity_sha256 = l.entity_sha256 "
                f"WHERE l.revision_id = ? AND l.entity_kind = ? "
                f"AND l.entity_key IN ({placeholders})",
                [revision_id, ekind, *chunk],
            ).fetchall()
            for row in rows:
                esha = str(row["entity_sha256"])
                decoded = decoded_cache.get(esha)
                if decoded is None:
                    decoded = decode_and_verify_blob(
                        row["jcs_bytes"], esha, deep_verify=deep_verify, revision_id=revision_id
                    )
                    decoded_cache[esha] = decoded
                entities.setdefault(ekind, {})[str(row["entity_key"])] = decoded
    return ScopedVaultSlice(
        project_id=project_id,
        revision_id=revision_id,
        entity_keys_by_kind=normalized_keys,
        entities=entities,
        manifest_sha256=str(rev_row["manifest_sha"] or rev_row["content_sha256"]),
    )


ENTITY_DIFF_EXCEPT_SQL: Final[str] = (
    "SELECT entity_kind, entity_key, entity_sha256 FROM entity_lookup WHERE revision_id = ? "
    "EXCEPT "
    "SELECT entity_kind, entity_key, entity_sha256 FROM entity_lookup WHERE revision_id = ?"
)


def diff_revisions_except(
    conn: sqlite3.Connection,
    base_revision_id: str,
    target_revision_id: str,
) -> dict[str, list[tuple[str, str, str | None, str | None]]]:
    """Compute entity-level revision diffs using SQL `EXCEPT` over `entity_lookup`."""
    only_base = {
        (str(r[0]), str(r[1])): str(r[2])
        for r in conn.execute(ENTITY_DIFF_EXCEPT_SQL, (base_revision_id, target_revision_id))
    }
    only_target = {
        (str(r[0]), str(r[1])): str(r[2])
        for r in conn.execute(ENTITY_DIFF_EXCEPT_SQL, (target_revision_id, base_revision_id))
    }
    added: list[tuple[str, str, str | None, str | None]] = []
    removed: list[tuple[str, str, str | None, str | None]] = []
    modified: list[tuple[str, str, str | None, str | None]] = []
    for key in sorted(set(only_base) | set(only_target)):
        b_sha, t_sha = only_base.get(key), only_target.get(key)
        if b_sha is None:
            added.append((key[0], key[1], None, t_sha))
        elif t_sha is None:
            removed.append((key[0], key[1], b_sha, None))
        else:
            modified.append((key[0], key[1], b_sha, t_sha))
    return {"added": added, "removed": removed, "modified": modified}


def gc_unpinned_blobs(
    conn: sqlite3.Connection, *, pinned_extra_sha256s: Iterable[str] = ()
) -> int:
    """Reap unpinned inactive Merkle revisions and unreferenced `entity_blobs` rows."""
    extra = sorted({s for s in pinned_extra_sha256s if s})
    conn.execute("DROP TABLE IF EXISTS temp._gc_extra_roots")
    conn.execute("CREATE TEMP TABLE _gc_extra_roots (sha TEXT PRIMARY KEY NOT NULL)")
    try:
        if extra:
            conn.executemany(
                "INSERT OR IGNORE INTO temp._gc_extra_roots (sha) VALUES (?)",
                [(s,) for s in extra],
            )
        conn.execute(
            """
            DELETE FROM artifacts
            WHERE is_active = 0
              AND revision_id IN (SELECT DISTINCT revision_id FROM entity_lookup)
              AND revision_id NOT IN (SELECT revision_id FROM wave_pinned_revisions)
              AND content_sha256 NOT IN (SELECT sha FROM temp._gc_extra_roots)
              AND COALESCE(json_extract(payload_json, '$.header.manifest_sha256'), '')
                  NOT IN (SELECT sha FROM temp._gc_extra_roots)
              AND revision_id NOT IN (
                  SELECT active_ontology_rev_id FROM projects
                      WHERE active_ontology_rev_id IS NOT NULL
                  UNION SELECT active_vault_ir_rev_id FROM projects
                      WHERE active_vault_ir_rev_id IS NOT NULL
                  UNION SELECT ontology_rev_id FROM waves WHERE ontology_rev_id IS NOT NULL
                  UNION SELECT active_vault_ir_rev_id FROM waves
                      WHERE active_vault_ir_rev_id IS NOT NULL
                  UNION SELECT evolution_lock_rev_id FROM waves
                      WHERE evolution_lock_rev_id IS NOT NULL
                  UNION SELECT active_profile_rev_id FROM sources
                      WHERE active_profile_rev_id IS NOT NULL
                  UNION SELECT active_doc_map_rev_id FROM sources
                      WHERE active_doc_map_rev_id IS NOT NULL
              )
            """
        )
        cur = conn.execute(
            "DELETE FROM entity_blobs "
            "WHERE entity_sha256 NOT IN (SELECT entity_sha256 FROM entity_lookup) "
            "AND entity_sha256 NOT IN (SELECT sha FROM temp._gc_extra_roots)"
        )
        return int(cur.rowcount if cur.rowcount is not None and cur.rowcount > 0 else 0)
    finally:
        with suppress(sqlite3.Error):
            conn.execute("DROP TABLE IF EXISTS temp._gc_extra_roots")


__all__ = [
    "DECOMPOSABLE_KINDS",
    "ENTITY_DIFF_EXCEPT_SQL",
    "MAX_MERKLE_LEAF_BYTES",
    "MAX_MERKLE_MANIFEST_BYTES",
    "decode_artifact_cursor",
    "deconstruct_to_merkle",
    "diff_revisions_except",
    "encode_artifact_cursor",
    "gc_unpinned_blobs",
    "get_entity_blob_for_db",
    "hydrate_from_merkle",
    "hydrate_scoped_slice",
    "is_merkle_manifest_dict",
    "list_artifacts_page",
    "put_entity_blob_for_db",
    "verify_entity_blobs_stream",
    "verify_merkle_manifest_lookup",
    "write_entity_lookup",
]
