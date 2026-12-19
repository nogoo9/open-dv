"""JSON proving-sample cache builders, JCS fingerprinting, and safe source_id validation."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from opendv.models._security_guards import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_containment,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import CachedTableSample, ProvingSampleCacheFile
from opendv.models.pii_tokenizer import compute_salt_digest
from opendv.models.sources import TableProfile

SAFE_SOURCE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


_SOURCE_ID_CHAR_MAP: Final[dict[str, str]] = {
    ch: ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"
}


def validate_source_id_slug(source_id: str) -> str:
    """Validate that source_id is a safe filename slug (no path traversal)."""
    if not isinstance(source_id, str) or not SAFE_SOURCE_ID_RE.fullmatch(source_id):
        raise OpenDVError(
            f"Invalid source_id slug '{source_id}': must match {SAFE_SOURCE_ID_RE.pattern}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    return "".join(_SOURCE_ID_CHAR_MAP[ch] for ch in source_id)


def compute_proving_table_fingerprint(table: TableProfile) -> str:
    """Compute canonical RFC 8785 JCS SHA-256 fingerprint for a profiled table schema."""
    col_tuples = sorted(
        (c.col_name, c.sql_type, c.nullable, bool(c.pii_tags), c.is_pk)
        for c in table.columns
    )
    return sha256_jcs((table.table_name, col_tuples))


_UINT64_MAX: Final[int] = 2**64 - 1


def _validate_target_key_digests(
    raw_digests: Mapping[str, Sequence[int]] | None,
) -> dict[str, list[int]]:
    if not raw_digests:
        return {}
    out: dict[str, list[int]] = {}
    for key, vals in raw_digests.items():
        clean_vals: list[int] = []
        for raw_val in vals:
            if isinstance(raw_val, bool):
                raise OpenDVError(
                    f"Invalid boolean target key digest for '{key}'",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            int_val = int(raw_val)
            if int_val < 0 or int_val > _UINT64_MAX:
                raise OpenDVError(
                    f"Target key digest {int_val} for '{key}' outside uint64 [0, 2^64-1]",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                )
            clean_vals.append(int_val)
        out[str(key)] = clean_vals
    return out


def build_proving_cache_file(
    source_id: str,
    project_id: str,
    tables: Sequence[TableProfile],
    rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    sample_flags: Mapping[str, bool],
    *,
    salt_key_id: str,
    salt_digest: str,
    cached_sample_rows_limit: int,
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
    capped_digest_keys_by_table: Mapping[str, Sequence[str]] | None = None,
) -> ProvingSampleCacheFile:
    """Build a ProvingSampleCacheFile DTO from profiled tables and PII-tokenized rows."""
    safe_source_id = validate_source_id_slug(source_id)
    if (
        isinstance(cached_sample_rows_limit, bool)
        or cached_sample_rows_limit < 1
        or cached_sample_rows_limit > 5000
    ):
        raise OpenDVError(
            f"cached_sample_rows_limit must be in [1, 5000], got {cached_sample_rows_limit}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    cached_tables: dict[str, CachedTableSample] = {}
    for tbl in tables:
        raw_rows = rows_by_table.get(tbl.table_id)
        if raw_rows is None:
            raw_rows = rows_by_table.get(tbl.table_name, ())
        bounded_rows = [dict(row) for row in raw_rows[:cached_sample_rows_limit]]
        is_complete = bool(
            sample_flags.get(
                tbl.table_id,
                tbl.row_count_est <= cached_sample_rows_limit
                and len(bounded_rows) == tbl.row_count_est,
            )
        )
        raw_digests = (
            target_key_digests_by_table.get(tbl.table_id)
            or target_key_digests_by_table.get(tbl.table_name)
            if target_key_digests_by_table is not None
            else None
        )
        raw_capped = (
            capped_digest_keys_by_table.get(tbl.table_id)
            or capped_digest_keys_by_table.get(tbl.table_name)
            if capped_digest_keys_by_table is not None
            else None
        )
        capped_keys = list(dict.fromkeys(str(k) for k in raw_capped)) if raw_capped else []
        cached_tables[tbl.table_id] = CachedTableSample(
            table_id=tbl.table_id,
            schema_fingerprint=compute_proving_table_fingerprint(tbl),
            salt_digest=salt_digest,
            rows=bounded_rows,
            row_count_est=tbl.row_count_est,
            is_complete_table=is_complete,
            cached_sample_rows_limit=cached_sample_rows_limit,
            target_key_digests=_validate_target_key_digests(raw_digests),
            capped_digest_keys=capped_keys,
        )

    return ProvingSampleCacheFile(
        source_id=safe_source_id,
        project_id=project_id,
        created_at_utc=datetime.now(UTC).isoformat(),
        salt_key_id=salt_key_id,
        salt_digest=salt_digest,
        cached_sample_rows_limit=cached_sample_rows_limit,
        tables=cached_tables,
    )


def is_cached_table_valid(
    cached: CachedTableSample,
    table: TableProfile,
    *,
    expected_salt_digest: str,
    expected_limit: int,
) -> bool:
    """Validate cached sample against schema fingerprint, salt digest, limit, and completeness."""
    if cached.table_id != table.table_id:
        return False
    if cached.salt_digest != expected_salt_digest:
        return False
    if cached.cached_sample_rows_limit != expected_limit:
        return False
    if cached.row_count_est != table.row_count_est:
        return False
    expected_complete = table.row_count_est <= expected_limit
    if cached.is_complete_table != expected_complete:
        return False
    return cached.schema_fingerprint == compute_proving_table_fingerprint(table)


def proving_table_sample_relpath(table_id: str) -> tuple[str, str]:
    """Return safe (source_slug, hashed_filename) for per-table proving sample storage."""
    if not isinstance(table_id, str) or not table_id.strip():
        raise OpenDVError(
            "table_id must be a non-empty string",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    source_part = table_id.split(":", 1)[0] if ":" in table_id else "default"
    safe_source = validate_source_id_slug(source_part)
    digest = hashlib.sha256(table_id.encode("utf-8")).hexdigest()[:32]
    return safe_source, f"{digest}.json"


def _default_atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_ps_", suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class LocalProvingRowStore:
    """Layer-2b ProvingRowStorePort storing per-table CachedTableSample JSON files safely."""

    def __init__(
        self,
        root_dir: Path,
        *,
        salt_hex: str | None = None,
        expected_limit: int | None = None,
        expected_project_id: str | None = None,
        expected_tables: Mapping[str, TableProfile] | None = None,
        write_text_fn: Callable[[Path, str], None] | None = None,
        ensure_dir_fn: Callable[[Path], None] | None = None,
    ) -> None:
        self._root_dir = root_dir
        self._salt_hex = salt_hex
        self._expected_salt_digest = compute_salt_digest(salt_hex) if salt_hex else None
        self._expected_limit = expected_limit
        self._expected_project_id = expected_project_id
        self._expected_tables = dict(expected_tables) if expected_tables else None
        self._write_text_fn = write_text_fn or _default_atomic_write_text
        self._ensure_dir_fn = ensure_dir_fn
        self._stop_roots = build_stop_roots([root_dir])

    def _safe_table_path(self, table_id: str) -> Path:
        safe_source, fname = proving_table_sample_relpath(table_id)
        tables_root = validate_containment(self._root_dir, self._root_dir / "tables")
        src_dir = validate_containment(tables_root, tables_root / safe_source)
        return validate_containment(src_dir, src_dir / fname)

    def _read_no_follow(self, path: Path) -> str:
        reject_symlinks_on_path_and_ancestors(path, stop_roots=self._stop_roots)
        fd = safe_open_no_follow(path, os.O_RDONLY, stop_roots=self._stop_roots)
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            return fh.read()

    def _validate_sample(self, table_id: str, sample: CachedTableSample) -> bool:
        if sample.table_id != table_id:
            return False
        if self._expected_salt_digest and sample.salt_digest != self._expected_salt_digest:
            return False
        if (
            self._expected_limit is not None
            and sample.cached_sample_rows_limit != self._expected_limit
        ):
            return False
        if self._expected_tables and table_id in self._expected_tables:
            tbl = self._expected_tables[table_id]
            exp_digest = self._expected_salt_digest or sample.salt_digest
            exp_lim = self._expected_limit or sample.cached_sample_rows_limit
            return is_cached_table_valid(
                sample, tbl, expected_salt_digest=exp_digest, expected_limit=exp_lim
            )
        return True

    def _load_sample(
        self,
        table_id: str,
        source_cache: dict[str, ProvingSampleCacheFile | None],
    ) -> CachedTableSample | None:
        try:
            tbl_path = self._safe_table_path(table_id)
        except OpenDVError:
            return None
        if tbl_path.is_file():
            try:
                sample = CachedTableSample.model_validate_json(self._read_no_follow(tbl_path))
                return sample if self._validate_sample(table_id, sample) else None
            except (OSError, ValidationError, ValueError, OpenDVError):
                return None

        source_part = table_id.split(":", 1)[0] if ":" in table_id else ""
        if not source_part:
            return None
        if source_part not in source_cache:
            source_cache[source_part] = None
            try:
                safe_src = validate_source_id_slug(source_part)
                src_path = validate_containment(self._root_dir, self._root_dir / f"{safe_src}.json")
                if src_path.is_file():
                    cache_obj = ProvingSampleCacheFile.model_validate_json(
                        self._read_no_follow(src_path)
                    )
                    if (
                        (
                            self._expected_project_id is None
                            or cache_obj.project_id == self._expected_project_id
                        )
                        and cache_obj.source_id == source_part
                        and (
                            not self._expected_salt_digest
                            or cache_obj.salt_digest == self._expected_salt_digest
                        )
                    ):
                        source_cache[source_part] = cache_obj
            except (OSError, ValidationError, ValueError, OpenDVError):
                source_cache[source_part] = None
        src_obj = source_cache.get(source_part)
        if src_obj is None:
            return None
        src_sample = src_obj.tables.get(table_id)
        if src_sample is None or not self._validate_sample(table_id, src_sample):
            return None
        return src_sample

    def write_table_rows(self, table_id: str, sample: CachedTableSample) -> None:
        """Persist one table's CachedTableSample lazily into the proving sample directory."""
        if sample.table_id != table_id:
            raise OpenDVError(
                f"CachedTableSample.table_id '{sample.table_id}' does not match '{table_id}'",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if self._expected_salt_digest and sample.salt_digest != self._expected_salt_digest:
            raise OpenDVError(
                f"Sample salt_digest mismatch for '{table_id}'",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        if (
            self._expected_limit is not None
            and sample.cached_sample_rows_limit != self._expected_limit
        ):
            raise OpenDVError(
                f"Sample limit {sample.cached_sample_rows_limit} "
                f"!= expected {self._expected_limit}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        target = self._safe_table_path(table_id)
        self._root_dir.mkdir(parents=True, exist_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if self._ensure_dir_fn is not None:
            self._ensure_dir_fn(self._root_dir)
            self._ensure_dir_fn(target.parent.parent)
            self._ensure_dir_fn(target.parent)
        elif os.name == "posix":
            # Owner-only RWX required for directory traversal.
            os.chmod(self._root_dir, stat.S_IRWXU)
            os.chmod(target.parent.parent, stat.S_IRWXU)
            os.chmod(target.parent, stat.S_IRWXU)
        reject_symlinks_on_path_and_ancestors(target, stop_roots=self._stop_roots)
        self._write_text_fn(target, sample.model_dump_json())

    def iter_table_rows(self, table_id: str) -> Iterator[Mapping[str, Any]]:
        """Yield cached PII-tokenized rows for table_id lazily."""
        sample = self._load_sample(table_id, {})
        if sample is None:
            return
        for row in sample.rows:
            yield dict(row)

    def load_tables_for_batch(
        self, table_ids: Sequence[str]
    ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool], str | None]:
        """Load cached rows, completeness flags, and optional salt_hex for a batch of tables."""
        rows_by_table: dict[str, list[dict[str, Any]]] = {}
        sample_flags: dict[str, bool] = {}
        source_cache: dict[str, ProvingSampleCacheFile | None] = {}
        for tid in table_ids:
            sample = self._load_sample(tid, source_cache)
            if sample is None:
                continue
            rows_by_table[tid] = [dict(r) for r in sample.rows]
            sample_flags[tid] = sample.is_complete_table
        return rows_by_table, sample_flags, self._salt_hex

    def load_sample_details_for_batch(
        self, table_ids: Sequence[str]
    ) -> tuple[
        dict[str, list[dict[str, Any]]],
        dict[str, bool],
        dict[str, dict[str, list[int]]],
        dict[str, list[str]],
    ]:
        """Load rows, completeness flags, target_key_digests, and capped_digest_keys for a batch."""
        rows_by_table: dict[str, list[dict[str, Any]]] = {}
        sample_flags: dict[str, bool] = {}
        digests_by_table: dict[str, dict[str, list[int]]] = {}
        capped_keys_by_table: dict[str, list[str]] = {}
        source_cache: dict[str, ProvingSampleCacheFile | None] = {}
        for tid in table_ids:
            sample = self._load_sample(tid, source_cache)
            if sample is None:
                continue
            rows_by_table[tid] = [dict(r) for r in sample.rows]
            sample_flags[tid] = sample.is_complete_table
            if sample.target_key_digests:
                digests_by_table[tid] = {k: list(v) for k, v in sample.target_key_digests.items()}
            if sample.capped_digest_keys:
                capped_keys_by_table[tid] = list(sample.capped_digest_keys)
        return rows_by_table, sample_flags, digests_by_table, capped_keys_by_table


__all__ = [
    "SAFE_SOURCE_ID_RE",
    "LocalProvingRowStore",
    "build_proving_cache_file",
    "compute_proving_table_fingerprint",
    "is_cached_table_valid",
    "proving_table_sample_relpath",
    "validate_source_id_slug",
]
