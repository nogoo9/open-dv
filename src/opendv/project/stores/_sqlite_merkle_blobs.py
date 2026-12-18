"""Entity-blob IO and cursor pagination helpers split from `_sqlite_merkle.py` (D16)."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Final

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import (
    CanonicalizationError,
    _parse_jcs_constant,
    _parse_jcs_float,
    _parse_jcs_int,
    dumps_jcs_bytes,
    loads_jcs,
)
from opendv.models.project_spi import ArtifactEnvelope, ArtifactKind, ArtifactPage
from opendv.project.stores._sqlite_ddl import (
    check_db_symlinks,
    open_sqlite_conn,
    run_ro_query,
    rw_transaction,
)
from opendv.project.stores._sqlite_merkle_parts import (
    LOGICAL_SHA_KEY,
    MANIFEST_SHA_KEY,
    corrupt_error,
    decode_and_verify_blob,
    is_merkle_manifest_dict,
    verify_merkle_manifest_lookup,
)

_INTERNAL_RUNTIME_BLOB_KINDS: Final[tuple[str, str]] = (
    "runtime_draft_ir",
    "runtime_certified_ir",
)
_BLOB_QUERY_CHUNK: Final[int] = 900
_BLOB_INSERT_BATCH: Final[int] = 256


def encode_artifact_cursor(seq_id: int, revision_id: str) -> str:
    """Encode `(seq_id, revision_id)` as an opaque base64url cursor."""
    return base64.urlsafe_b64encode(f"{seq_id}:{revision_id}".encode()).decode("ascii")


def decode_artifact_cursor(cursor: str) -> tuple[int, str]:
    """Decode and validate an opaque base64url artifact cursor."""
    try:
        raw_cur = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        seq_str, rev_id = raw_cur.split(":", 1)
        seq_id = int(seq_str)
    except (ValueError, UnicodeDecodeError) as exc:
        raise OpenDVError(
            f"Malformed artifact pagination cursor: {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from exc
    if seq_id < 1 or not rev_id:
        raise OpenDVError(
            "Invalid artifact pagination cursor bounds.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return seq_id, rev_id


def list_artifacts_page(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    kind: ArtifactKind | None = None,
    wave_id: str | None = None,
    run_id: str | None = None,
    is_active_only: bool = False,
    cursor: str | None = None,
    limit: int = 50,
    include_payload: bool = False,
    include_manifest: bool = False,
    row_to_envelope: Callable[..., ArtifactEnvelope],
) -> ArtifactPage:
    """Query a cursor-paginated slice of artifacts (offloaded from `_sqlite_queries.py` for D16)."""
    proj_row = conn.execute(
        "SELECT deleting_at FROM projects WHERE project_id = ?", (project_id,)
    ).fetchone()
    if proj_row is None or proj_row["deleting_at"] is not None:
        raise OpenDVError(
            f"Project '{project_id}' not found.", error_code=ErrorCode.RESOURCE_NOT_FOUND
        )
    if limit < 1 or limit > 200:
        raise OpenDVError(
            f"limit must be between 1 and 200, got {limit}.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    clauses: list[str] = []
    params: list[Any] = []
    for col, val in (
        ("kind", str(kind) if kind is not None else None),
        ("wave_id", wave_id),
        ("run_id", run_id),
    ):
        if val is not None:
            clauses.append(f"{col} = ?")
            params.append(val)
    if is_active_only:
        clauses.append("is_active = 1")
    base_where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total_row = conn.execute(f"SELECT COUNT(*) FROM artifacts {base_where}", params).fetchone()
    total_count = int(total_row[0]) if total_row is not None else 0
    page_clauses, page_params = list(clauses), list(params)
    if cursor is not None:
        page_clauses.append("seq_id > ?")
        page_params.append(decode_artifact_cursor(cursor)[0])
    page_where = f"WHERE {' AND '.join(page_clauses)}" if page_clauses else ""
    rows = conn.execute(
        f"SELECT * FROM artifacts {page_where} ORDER BY seq_id ASC LIMIT ?",
        [*page_params, limit + 1],
    ).fetchall()
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [
        row_to_envelope(
            r,
            include_payload=include_payload,
            include_manifest=include_manifest,
            conn=conn,
        )
        for r in page_rows
    ]
    next_cursor = (
        encode_artifact_cursor(int(page_rows[-1]["seq_id"]), str(page_rows[-1]["revision_id"]))
        if has_more and page_rows
        else None
    )
    return ArtifactPage(items=items, next_cursor=next_cursor, total_count=total_count)


def put_entity_blob_for_db(
    project_store: Any,
    project_id: str,
    entity_sha256: str,
    entity_kind: str,
    entity_key: str,
    jcs_bytes: bytes,
    *,
    skip_canonical_reparse: bool = False,
) -> None:
    """Persist a verified canonical JCS blob into `project.sqlite` `entity_blobs`."""
    if skip_canonical_reparse:
        actual_sha = hashlib.sha256(jcs_bytes).hexdigest()
        if actual_sha != entity_sha256:
            raise corrupt_error(
                f"Merkle leaf SHA-256 mismatch for '{entity_sha256}': got '{actual_sha}'."
            )
    else:
        decode_and_verify_blob(jcs_bytes, entity_sha256, deep_verify=True)
    db_path = project_store.project_db_path(project_id)
    if not db_path.is_file():
        raise OpenDVError(
            f"Project '{project_id}' not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    with rw_transaction(
        db_path, stop_roots=project_store.stop_roots, project_id=project_id
    ) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO entity_blobs "
            "(entity_sha256, entity_kind, entity_key, jcs_bytes) VALUES (?, ?, ?, ?)",
            (entity_sha256, entity_kind, entity_key, jcs_bytes),
        )


def get_entity_blob_for_db(
    project_store: Any,
    project_id: str,
    entity_sha256: str,
    *,
    deep_verify: bool = False,
) -> dict[str, Any] | None:
    """Load and SHA-256 verify a JSON object blob from `project.sqlite` `entity_blobs`."""
    db_path = project_store.project_db_path(project_id)
    if not db_path.is_file():
        return None
    raw = run_ro_query(
        db_path,
        lambda c: (
            r["jcs_bytes"]
            if (
                r := c.execute(
                    "SELECT jcs_bytes FROM entity_blobs WHERE entity_sha256 = ?",
                    (entity_sha256,),
                ).fetchone()
            )
            is not None
            else None
        ),
        stop_roots=project_store.stop_roots,
        recovery_lock_path=project_store.project_lock_path(project_id),
        project_id=project_id,
    )
    if raw is None:
        return None
    return decode_and_verify_blob(raw, entity_sha256, deep_verify=deep_verify)


def iter_entity_blobs_for_revisions(
    project_store: Any,
    project_id: str,
    revision_ids: Iterable[str],
) -> Iterator[tuple[str, str, str, bytes]]:
    """Stream deduplicated `entity_blobs` owned by `revision_ids`, skipping runtime IR blobs."""
    revs = sorted({str(r) for r in revision_ids if r})
    if not revs:
        return
    db_path = project_store.project_db_path(project_id)
    if not db_path.is_file():
        raise OpenDVError(
            f"Project '{project_id}' not found.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    check_db_symlinks(db_path, project_store.stop_roots)
    conn = open_sqlite_conn(db_path, read_only=True, ensure_wal=False)
    try:
        single_chunk = len(revs) <= _BLOB_QUERY_CHUNK
        seen_raw: set[bytes] | None = None if single_chunk else set()
        for offset in range(0, len(revs), _BLOB_QUERY_CHUNK):
            chunk = revs[offset : offset + _BLOB_QUERY_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            cur = conn.execute(
                "SELECT DISTINCT b.entity_sha256, b.entity_kind, b.entity_key, b.jcs_bytes "
                "FROM entity_lookup l JOIN entity_blobs b ON b.entity_sha256 = l.entity_sha256 "
                f"WHERE l.revision_id IN ({placeholders}) "
                "AND b.entity_kind NOT IN (?, ?) "
                "ORDER BY b.entity_kind ASC, b.entity_sha256 ASC",
                [*chunk, *_INTERNAL_RUNTIME_BLOB_KINDS],
            )
            for row in cur:
                sha = str(row["entity_sha256"])
                if seen_raw is not None:
                    raw_sha = bytes.fromhex(sha)
                    if raw_sha in seen_raw:
                        continue
                    seen_raw.add(raw_sha)
                yield sha, str(row["entity_kind"]), str(row["entity_key"]), bytes(row["jcs_bytes"])
    finally:
        conn.close()


def insert_entity_blobs_stream(
    conn: sqlite3.Connection,
    entity_blobs: Iterable[tuple[str, str, str, bytes]],
) -> int:
    """Stream verified canonical JCS blobs into staging `entity_blobs` in bounded batches."""
    batch: list[tuple[str, str, str, bytes]] = []
    inserted = 0
    sql = (
        "INSERT OR IGNORE INTO entity_blobs "
        "(entity_sha256, entity_kind, entity_key, jcs_bytes) VALUES (?, ?, ?, ?)"
    )
    for sha, ekind, ekey, raw_bytes in entity_blobs:
        if ekind in _INTERNAL_RUNTIME_BLOB_KINDS:
            raise OpenDVError(
                f"Internal runtime blob kind '{ekind}' is forbidden in bundle import.",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != sha:
            raise OpenDVError(
                f"Merkle blob SHA-256 mismatch for '{sha}': got '{actual_sha}'.",
                error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
            )
        batch.append((sha, ekind, ekey, raw_bytes))
        inserted += 1
        if len(batch) >= _BLOB_INSERT_BATCH:
            conn.executemany(sql, batch)
            batch.clear()
    if batch:
        conn.executemany(sql, batch)
    return inserted


def _no_dup_object_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON object key '{k}'")
        out[k] = v
    return out


def _verify_canonical_manifest_raw(
    kind: ArtifactKind, expected_logical_sha: str, raw_str: str, expected_leaves_json: str
) -> bool:
    """Fast-path RFC 8785 verification for canonical ASCII `merkle_v1` manifests."""
    prefix = f'{{"artifact_kind":"{kind}","envelope_version":"merkle_v1","header":'
    if not raw_str.isascii() or not raw_str.startswith(prefix) or not raw_str.endswith("}"):
        return False
    sl_marker = ',"sorted_leaves":'
    sl_idx = raw_str.find(sl_marker, len(prefix))
    if sl_idx <= len(prefix):
        return False
    if raw_str[sl_idx + len(sl_marker) : -1] != expected_leaves_json:
        return False
    header_raw = raw_str[len(prefix) : sl_idx]
    if header_raw.count('"manifest_sha256":"') != 1:
        return False
    try:
        header_obj = json.loads(
            header_raw,
            parse_int=_parse_jcs_int,
            parse_float=_parse_jcs_float,
            parse_constant=_parse_jcs_constant,
            object_pairs_hook=_no_dup_object_hook,
        )
    except (json.JSONDecodeError, CanonicalizationError, ValueError):
        return False
    if not isinstance(header_obj, dict):
        return False
    try:
        if dumps_jcs_bytes(header_obj).decode("utf-8") != header_raw:
            return False
    except (CanonicalizationError, ValueError):
        return False
    if header_obj.get(LOGICAL_SHA_KEY) != expected_logical_sha:
        return False
    rec_self = header_obj.get(MANIFEST_SHA_KEY)
    if not isinstance(rec_self, str) or len(rec_self) != 64:
        return False
    key_tok = '"manifest_sha256":"'
    k_idx = raw_str.find(key_tok, len(prefix), sl_idx)
    if k_idx < 0:
        return False
    end_q = k_idx + len(key_tok) + 64
    if raw_str[end_q : end_q + 1] != '"':
        return False
    if raw_str[k_idx - 1] == ",":
        stripped = raw_str[: k_idx - 1] + raw_str[end_q + 1 :]
    elif raw_str[end_q + 1 : end_q + 2] == ",":
        stripped = raw_str[:k_idx] + raw_str[end_q + 2 :]
    else:
        stripped = raw_str[:k_idx] + raw_str[end_q + 1 :]
    return hashlib.sha256(stripped.encode("utf-8")).hexdigest() == rec_self


def verify_merkle_fast_batch(
    conn: sqlite3.Connection,
    candidates: list[tuple[str, ArtifactKind, str, str]],
    all_merkle_rev_ids: set[str],
    all_artifact_rev_ids: set[str] | None = None,
) -> tuple[list[str], bool]:
    """Verify canonical Merkle manifests, `entity_lookup` bijection, and `entity_blobs` in batch."""
    errors: list[str] = []
    fk_failed = False
    prev_rf = conn.row_factory
    conn.row_factory = None
    try:
        jgo_by_rev: dict[str, str] = dict(
            conn.execute(
                "SELECT revision_id, json_group_object(entity_kind, json(ek_json)) "
                "FROM ("
                "  SELECT revision_id, entity_kind, "
                "         json_group_object(entity_key, entity_sha256) AS ek_json "
                "  FROM entity_lookup GROUP BY revision_id, entity_kind"
                ") GROUP BY revision_id"
            ).fetchall()
        )
        for lrev in jgo_by_rev:
            if all_artifact_rev_ids is not None and lrev not in all_artifact_rev_ids:
                fk_failed = True
                errors.append(
                    f"PRAGMA foreign_key_check table=entity_lookup rev={lrev} target=artifacts"
                )
            if lrev not in all_merkle_rev_ids:
                errors.append(f"entity_lookup references non-merkle revision '{lrev}'")
        blob_shas: set[str] = set()
        all_blob_pk_shas: set[str] = set()
        for sha_val, raw_bytes in conn.execute(
            "SELECT entity_sha256, jcs_bytes FROM entity_blobs"
        ):
            sha = str(sha_val)
            all_blob_pk_shas.add(sha)
            if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
                errors.append(f"Blob '{sha}' jcs_bytes is not binary.")
                continue
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            if actual_sha != sha:
                errors.append(f"Merkle leaf SHA-256 mismatch for '{sha}': got '{actual_sha}'.")
                continue
            if len(raw_bytes) < 2 or raw_bytes[0] != 0x7B or raw_bytes[-1] != 0x7D:
                errors.append(f"Merkle leaf '{sha}' payload must be a JSON object.")
                continue
            blob_shas.add(sha)
        for (ref_sha,) in conn.execute("SELECT DISTINCT entity_sha256 FROM entity_lookup"):
            ref_s = str(ref_sha)
            if ref_s not in all_blob_pk_shas:
                fk_failed = True
            if ref_s not in blob_shas:
                errors.append(f"entity_lookup references missing blob '{ref_s}'.")
    finally:
        conn.row_factory = prev_rf

    for rev_id, kind, expected_logical_sha, raw_str in candidates:
        if _verify_canonical_manifest_raw(
            kind, expected_logical_sha, raw_str, jgo_by_rev.get(rev_id, "{}")
        ):
            continue
        try:
            parsed = loads_jcs(raw_str)
            if not is_merkle_manifest_dict(parsed):
                errors.append(f"Artifact '{rev_id}' is not a valid Merkle manifest.")
                continue
            errors.extend(
                verify_merkle_manifest_lookup(
                    conn, rev_id, kind, parsed, expected_logical_sha=expected_logical_sha
                )
            )
        except (json.JSONDecodeError, CanonicalizationError, OverflowError, ValueError) as exc:
            errors.append(f"JCS verification failed for '{rev_id}': {exc}")
    return errors, fk_failed


__all__ = [
    "decode_artifact_cursor",
    "encode_artifact_cursor",
    "get_entity_blob_for_db",
    "insert_entity_blobs_stream",
    "iter_entity_blobs_for_revisions",
    "list_artifacts_page",
    "put_entity_blob_for_db",
    "verify_merkle_fast_batch",
]
