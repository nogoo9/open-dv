"""Bounded concurrent table sampling, per-table checkpointing, & lazy ProvingRowStorePort."""

from __future__ import annotations

import concurrent.futures
import os
import stat
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import Field, ValidationError

from opendv.models._security_guards import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_containment,
)
from opendv.models.diagnostics import StrictModel
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_preferences import CachedTableSample, ProvingRowStorePort
from opendv.models.pii_tokenizer import tokenize_row_pii
from opendv.models.sources import TableProfile
from opendv.sources._extractors_catalog import SourceCatalogHeaders, extract_table_from_headers
from opendv.sources._extractors_files import RawColumnData, RawTableData
from opendv.sources.proving_cache import (
    compute_proving_table_fingerprint,
    proving_table_sample_relpath,
)

MAX_PROFILER_WORKERS: Final[int] = 8
_MAX_LRU_CACHED_TABLES: Final[int] = 128


class _TableProfileCheckpoint(StrictModel):
    """Per-table resumable profiling checkpoint persisted outside .opendv.zip."""

    source_id: str
    table_id: str
    source_mtime_ns: int | None = None
    source_size: int | None = None
    proving_sample_rows: int = Field(ge=1, le=5000)
    real_row_proving: bool
    salt_digest: str
    is_complete: bool
    table_profile: TableProfile
    table_comment: str | None = None
    col_comments: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class ConcurrentSamplingResult:
    """Aggregated lightweight output of bounded concurrent per-table sampling."""

    table_profiles: list[TableProfile]
    comment_shells: list[RawTableData]
    rows_by_table: dict[str, list[dict[str, Any]]]
    sample_flags: dict[str, bool]


class ProvingRowStoreMapping(Mapping[str, list[dict[str, Any]]]):
    """Bounded LRU Mapping adapter over ProvingRowStorePort for lazy containment scans."""

    def __init__(
        self,
        store: ProvingRowStorePort,
        table_ids: Sequence[str],
        *,
        max_cached_tables: int = _MAX_LRU_CACHED_TABLES,
    ) -> None:
        self._store = store
        self._table_ids = list(table_ids)
        self._known = frozenset(self._table_ids)
        self._max_cached = max(1, max_cached_tables)
        self._lru: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._table_ids)

    def __iter__(self) -> Iterator[str]:
        return iter(self._table_ids)

    def __contains__(self, key: object) -> bool:
        return key in self._known

    def __getitem__(self, key: str) -> list[dict[str, Any]]:
        if key not in self._known:
            raise KeyError(key)
        if key in self._lru:
            self._lru.move_to_end(key)
            return self._lru[key]
        rows_map, _flags, _salt = self._store.load_tables_for_batch([key])
        rows = rows_map.get(key, [])
        self._lru[key] = rows
        while len(self._lru) > self._max_cached:
            self._lru.popitem(last=False)
        return rows


def _checkpoint_path(checkpoint_dir: Path, table_id: str) -> Path:
    safe_source, fname = proving_table_sample_relpath(table_id)
    src_dir = validate_containment(checkpoint_dir, checkpoint_dir / safe_source)
    return validate_containment(src_dir, src_dir / fname)


def _try_load_checkpoint(
    checkpoint_dir: Path | None,
    *,
    source_id: str,
    table_id: str,
    source_mtime_ns: int | None,
    source_size: int | None,
    proving_sample_rows: int,
    real_row_proving: bool,
    salt_digest: str,
    proving_row_store: ProvingRowStorePort | None,
    store_lock: threading.Lock,
) -> _TableProfileCheckpoint | None:
    if checkpoint_dir is None:
        return None
    stop_roots = build_stop_roots([checkpoint_dir])
    try:
        path = _checkpoint_path(checkpoint_dir, table_id)
        if not path.is_file():
            return None
        reject_symlinks_on_path_and_ancestors(path, stop_roots=stop_roots)
        fd = safe_open_no_follow(path, os.O_RDONLY, stop_roots=stop_roots)
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            ckpt = _TableProfileCheckpoint.model_validate_json(fh.read())
    except (OSError, ValidationError, ValueError, OpenDVError):
        return None
    if (
        ckpt.source_id != source_id
        or ckpt.table_id != table_id
        or ckpt.source_mtime_ns != source_mtime_ns
        or ckpt.source_size != source_size
        or ckpt.proving_sample_rows != proving_sample_rows
        or ckpt.real_row_proving != real_row_proving
        or ckpt.salt_digest != salt_digest
    ):
        return None
    if real_row_proving and proving_row_store is not None:
        with store_lock:
            _, flags, _ = proving_row_store.load_tables_for_batch([table_id])
        if table_id not in flags:
            return None
    return ckpt


def _save_checkpoint(
    checkpoint_dir: Path | None,
    ckpt: _TableProfileCheckpoint,
    *,
    write_text_fn: Callable[[Path, str], None] | None = None,
    ensure_dir_fn: Callable[[Path], None] | None = None,
) -> None:
    if checkpoint_dir is None:
        return
    stop_roots = build_stop_roots([checkpoint_dir])
    path = _checkpoint_path(checkpoint_dir, ckpt.table_id)
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    if ensure_dir_fn is not None:
        ensure_dir_fn(checkpoint_dir)
        ensure_dir_fn(path.parent)
    elif os.name == "posix":
        # Owner-only RWX required for directory traversal.
        os.chmod(checkpoint_dir, stat.S_IRWXU)
        os.chmod(path.parent, stat.S_IRWXU)
    reject_symlinks_on_path_and_ancestors(path, stop_roots=stop_roots)
    payload = ckpt.model_dump_json()
    if write_text_fn is not None:
        write_text_fn(path, payload)
        return
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_ckpt_", suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _make_comment_shell(
    table_name: str,
    table_comment: str | None,
    col_comments: Mapping[str, str],
) -> RawTableData:
    return RawTableData(
        table_name=table_name,
        row_count_est=0,
        columns=[
            RawColumnData(
                col_name=col_name,
                sql_type="VARCHAR",
                nullable=True,
                is_pk=False,
                pk_ord=None,
                fk_ref=None,
                null_ratio=0.0,
                distinct_count_est=0,
                raw_samples=[],
                col_comment=comment,
            )
            for col_name, comment in col_comments.items()
        ],
        preview_rows=[],
        table_comment=table_comment,
    )


def update_proving_store_digests(
    proving_row_store: ProvingRowStorePort,
    table_profiles: Sequence[TableProfile],
    target_digests: Mapping[str, Mapping[str, list[int]]],
    capped_digest_keys: Mapping[str, list[str]],
    *,
    salt_digest: str,
    proving_sample_rows: int,
) -> None:
    """Persist computed target_key_digests onto CachedTableSample entries in proving_row_store."""
    target_ids = sorted(set(target_digests) | set(capped_digest_keys))
    if not target_ids:
        return
    tbl_by_id = {t.table_id: t for t in table_profiles}
    for offset in range(0, len(target_ids), 64):
        batch_ids = target_ids[offset : offset + 64]
        rows_map, flags_map, _ = proving_row_store.load_tables_for_batch(batch_ids)
        for tid in batch_ids:
            tbl = tbl_by_id.get(tid)
            if tbl is None or tid not in flags_map:
                continue
            sample = CachedTableSample(
                table_id=tid,
                schema_fingerprint=compute_proving_table_fingerprint(tbl),
                salt_digest=salt_digest,
                rows=rows_map.get(tid, []),
                row_count_est=tbl.row_count_est,
                is_complete_table=flags_map[tid],
                cached_sample_rows_limit=proving_sample_rows,
                target_key_digests={k: list(v) for k, v in target_digests.get(tid, {}).items()},
                capped_digest_keys=list(capped_digest_keys.get(tid, [])),
            )
            proving_row_store.write_table_rows(tid, sample)


def sample_tables_concurrently(
    headers: SourceCatalogHeaders,
    *,
    source_id: str,
    sample_limit: int,
    preview_limit: int,
    shape_sample_limit: int,
    proving_sample_rows: int,
    real_row_proving: bool,
    effective_salt: bytes | str,
    salt_digest: str,
    timeout_seconds: int,
    to_table_profile_fn: Callable[..., TableProfile],
    proving_row_store: ProvingRowStorePort | None = None,
    checkpoint_dir: Path | None = None,
    checkpoint_write_text_fn: Callable[[Path, str], None] | None = None,
    checkpoint_ensure_dir_fn: Callable[[Path], None] | None = None,
    use_preview_slice_for_stats: bool = False,
) -> ConcurrentSamplingResult:
    """Profile filtered catalog tables using <= 8 cursors, lazy row store, and checkpoints."""
    store_lock = threading.Lock()
    results_by_name: dict[str, tuple[TableProfile, RawTableData, list[dict[str, Any]], bool]] = {}
    pending_names: list[str] = []

    for tbl_name in headers.table_names:
        tid = f"{source_id}:{tbl_name}"
        ckpt = _try_load_checkpoint(
            checkpoint_dir,
            source_id=source_id,
            table_id=tid,
            source_mtime_ns=headers.source_mtime_ns,
            source_size=headers.source_size,
            proving_sample_rows=proving_sample_rows,
            real_row_proving=real_row_proving,
            salt_digest=salt_digest,
            proving_row_store=proving_row_store,
            store_lock=store_lock,
        )
        if ckpt is not None:
            in_mem_rows: list[dict[str, Any]] = []
            if real_row_proving and proving_row_store is None:
                # Without a row store, we must sample rows in memory.
                pending_names.append(tbl_name)
                continue
            shell = _make_comment_shell(tbl_name, ckpt.table_comment, ckpt.col_comments)
            results_by_name[tbl_name] = (ckpt.table_profile, shell, in_mem_rows, ckpt.is_complete)
        else:
            pending_names.append(tbl_name)

    def _process_table(
        tbl_name: str,
    ) -> tuple[TableProfile, RawTableData, list[dict[str, Any]], bool] | None:
        raw = extract_table_from_headers(
            headers,
            tbl_name,
            sample_limit=sample_limit,
            preview_offset=0,
            preview_limit=preview_limit,
            shape_sample_limit=shape_sample_limit,
        )
        if raw is None:
            return None
        sliced_rows = (
            raw.preview_rows[:sample_limit]
            if use_preview_slice_for_stats
            else raw.preview_rows[:proving_sample_rows]
        )
        rfd_rows = raw.preview_rows if use_preview_slice_for_stats else sliced_rows
        tbl_prof = to_table_profile_fn(
            source_id,
            raw,
            row_slice=sliced_rows,
            rfd_rows=rfd_rows,
            include_shape_stats=True,
        )
        is_complete = len(raw.preview_rows) <= proving_sample_rows
        tokenized_rows: list[dict[str, Any]] = []
        if real_row_proving:
            col_names = [c.col_name for c in tbl_prof.columns]
            pii_cols = {c.col_name for c in tbl_prof.columns if c.pii_tags}
            tokenized_rows = [
                tokenize_row_pii(
                    {
                        col_names[idx]: (row[idx] if idx < len(row) else None)
                        for idx in range(len(col_names))
                    },
                    pii_columns=pii_cols,
                    salt=effective_salt,
                )
                for row in raw.preview_rows[:proving_sample_rows]
            ]
            if proving_row_store is not None:
                sample = CachedTableSample(
                    table_id=tbl_prof.table_id,
                    schema_fingerprint=compute_proving_table_fingerprint(tbl_prof),
                    salt_digest=salt_digest,
                    rows=tokenized_rows,
                    row_count_est=tbl_prof.row_count_est,
                    is_complete_table=is_complete,
                    cached_sample_rows_limit=proving_sample_rows,
                )
                with store_lock:
                    proving_row_store.write_table_rows(tbl_prof.table_id, sample)
                tokenized_rows = []

        col_comments = {c.col_name: c.col_comment for c in raw.columns if c.col_comment}
        shell = _make_comment_shell(raw.table_name, raw.table_comment, col_comments)
        if checkpoint_dir is not None:
            ckpt_obj = _TableProfileCheckpoint(
                source_id=source_id,
                table_id=tbl_prof.table_id,
                source_mtime_ns=headers.source_mtime_ns,
                source_size=headers.source_size,
                proving_sample_rows=proving_sample_rows,
                real_row_proving=real_row_proving,
                salt_digest=salt_digest,
                is_complete=is_complete,
                table_profile=tbl_prof,
                table_comment=raw.table_comment,
                col_comments=col_comments,
            )
            _save_checkpoint(
                checkpoint_dir,
                ckpt_obj,
                write_text_fn=checkpoint_write_text_fn,
                ensure_dir_fn=checkpoint_ensure_dir_fn,
            )
        return tbl_prof, shell, tokenized_rows, is_complete

    if pending_names:
        max_workers = (
            min(MAX_PROFILER_WORKERS, len(pending_names))
            if headers.supports_concurrent_cursors
            else 1
        )
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
        futures = {pool.submit(_process_table, name): name for name in pending_names}
        try:
            for fut, tbl_name in futures.items():
                try:
                    res = fut.result(timeout=float(timeout_seconds))
                except concurrent.futures.TimeoutError as err:
                    for pending_fut in futures:
                        pending_fut.cancel()
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise OpenDVError(
                        f"Source profiling exceeded timeout of {timeout_seconds}s",
                        error_code=ErrorCode.INTERNAL_SERVER_ERROR,
                    ) from err
                if res is not None:
                    results_by_name[tbl_name] = res
        finally:
            pool.shutdown(wait=False)

    table_profiles: list[TableProfile] = []
    comment_shells: list[RawTableData] = []
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    sample_flags: dict[str, bool] = {}

    for tbl_name in headers.table_names:
        entry = results_by_name.get(tbl_name)
        if entry is None:
            continue
        tbl_prof, shell, tok_rows, is_complete = entry
        table_profiles.append(tbl_prof)
        comment_shells.append(shell)
        if real_row_proving:
            sample_flags[tbl_prof.table_id] = is_complete
            if proving_row_store is None:
                rows_by_table[tbl_prof.table_id] = tok_rows

    return ConcurrentSamplingResult(
        table_profiles=table_profiles,
        comment_shells=comment_shells,
        rows_by_table=rows_by_table,
        sample_flags=sample_flags,
    )


__all__ = [
    "MAX_PROFILER_WORKERS",
    "ConcurrentSamplingResult",
    "ProvingRowStoreMapping",
    "sample_tables_concurrently",
    "update_proving_store_digests",
]
