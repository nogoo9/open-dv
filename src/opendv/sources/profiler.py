"""Bounded-timeout threadpool profiler with schema fingerprints, metrics, & PII tokenization."""

from __future__ import annotations

import concurrent.futures
import hashlib
import secrets
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_preferences import (
    PkContainmentOverlap,
    ProvingRowStorePort,
)
from opendv.models.pii_tokenizer import compute_salt_digest
from opendv.models.sources import (
    SourceKind,
    SourceProfile,
    TablePreviewPage,
    TableProfile,
)
from opendv.sources._profiler_batch import (
    sample_tables_concurrently,
    update_proving_store_digests,
)
from opendv.sources._profiler_helpers import (
    ProfileWithMetadataResult,
    build_combined_descriptions,
    collect_local_target_key_digests,
)
from opendv.sources._profiler_helpers import (
    _build_column_profile as _build_column_profile,
)
from opendv.sources._profiler_helpers import (
    _classify_format_shape as _classify_format_shape,
)
from opendv.sources._profiler_helpers import (
    _compute_surrogate_score as _compute_surrogate_score,
)
from opendv.sources._profiler_helpers import (
    _to_table_profile as _to_table_profile,
)
from opendv.sources.adapters import (
    RawTableData,
    extract_structured_source,
    fetch_catalog_headers,
)
from opendv.sources.clustering import cluster_tables
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics
from opendv.sources.pii import mask_cell_value
from opendv.sources.sidecar_dict import SidecarInput

MAX_SAMPLE_VALUES: int = 5
SHAPE_SAMPLE_LIMIT: int = 200
_MAX_PROVING_SAMPLE_ROWS: int = 5000


def _compute_schema_fingerprint(tables: Sequence[TableProfile]) -> str:
    h = hashlib.sha256()
    for tbl in sorted(tables, key=lambda t: t.table_name):
        h.update(f"T:{tbl.table_name}:{tbl.row_count_est}\n".encode())
        for col in tbl.columns:
            h.update(
                f"C:{col.col_name}:{col.sql_type}:{col.nullable}:{col.is_pk}:"
                f"{col.pk_ord}:{col.fk_ref}:{','.join(sorted(col.pii_tags))}\n".encode()
            )
    return h.hexdigest()


def _assign_clusters(
    tables: list[TableProfile],
    *,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
) -> list[TableProfile]:
    if not tables:
        return tables
    clustering = cluster_tables(tables, containment_overlaps=containment_overlaps)
    return [
        tbl.model_copy(update={"cluster_id": clustering.table_to_cluster.get(tbl.table_id)})
        for tbl in tables
    ]


def _run_with_timeout(timeout_seconds: int, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    if timeout_seconds < 1:
        raise OpenDVError(
            f"profile_timeout_seconds must be >= 1, got {timeout_seconds}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(fn, *args, **kwargs)
    try:
        return future.result(timeout=float(timeout_seconds))
    except concurrent.futures.TimeoutError as err:
        future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
        raise OpenDVError(
            f"Source profiling exceeded timeout of {timeout_seconds}s",
            error_code=ErrorCode.INTERNAL_SERVER_ERROR,
        ) from err
    finally:
        pool.shutdown(wait=False)


def profile_source(
    source_id: str,
    kind: SourceKind,
    uri_or_path: str,
    *,
    options: Mapping[str, Any] | None = None,
    secret_refs: Sequence[str] = (),
    selected_tables: Sequence[str] | None = None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    profile_timeout_seconds: int = 30,
    access_token: str | None = None,
) -> SourceProfile:
    """Profile a structured source using bulk metadata headers & bounded concurrent cursors."""
    headers = _run_with_timeout(
        profile_timeout_seconds,
        fetch_catalog_headers,
        kind,
        uri_or_path,
        options=options,
        secret_refs=secret_refs,
        selected_tables=selected_tables,
        select_patterns=select_patterns,
        exclude_patterns=exclude_patterns,
        access_token=access_token,
        timeout_seconds=float(profile_timeout_seconds),
    )
    try:
        preview_limit = SHAPE_SAMPLE_LIMIT if kind != "databricks_uc" else MAX_SAMPLE_VALUES
        sampled = sample_tables_concurrently(
            headers,
            source_id=source_id,
            sample_limit=MAX_SAMPLE_VALUES,
            preview_limit=preview_limit,
            shape_sample_limit=SHAPE_SAMPLE_LIMIT,
            proving_sample_rows=1,
            real_row_proving=False,
            effective_salt=b"opendv-inspect",
            salt_digest="inspect",
            timeout_seconds=profile_timeout_seconds,
            to_table_profile_fn=_to_table_profile,
            use_preview_slice_for_stats=True,
        )
    finally:
        headers.close()
    table_profiles = _assign_clusters(sampled.table_profiles)
    fingerprint = _compute_schema_fingerprint(table_profiles)
    return SourceProfile(
        source_id=source_id,
        schema_fingerprint=fingerprint,
        table_count=len(table_profiles),
        tables=table_profiles,
    )


def profile_source_with_metadata(
    source_id: str,
    kind: SourceKind,
    uri_or_path: str,
    *,
    options: Mapping[str, Any] | None = None,
    secret_refs: Sequence[str] = (),
    selected_tables: Sequence[str] | None = None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    profile_timeout_seconds: int = 30,
    proving_sample_rows: int = 200,
    real_row_proving: bool = True,
    pii_salt: bytes | str | None = None,
    access_token: str | None = None,
    sidecar_paths: Sequence[SidecarInput] = (),
    include_catalog_comments: bool = False,
    proving_row_store: ProvingRowStorePort | None = None,
    checkpoint_dir: Path | None = None,
    checkpoint_write_text_fn: Callable[[Path, str], None] | None = None,
    checkpoint_ensure_dir_fn: Callable[[Path], None] | None = None,
) -> ProfileWithMetadataResult:
    """Profile a source with proving samples, local target_key_digests, and descriptions."""
    if (
        isinstance(proving_sample_rows, bool)
        or proving_sample_rows < 1
        or proving_sample_rows > _MAX_PROVING_SAMPLE_ROWS
    ):
        raise OpenDVError(
            f"proving_sample_rows must be in [1, {_MAX_PROVING_SAMPLE_ROWS}], "
            f"got {proving_sample_rows}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    effective_salt: bytes | str = pii_salt if pii_salt is not None else secrets.token_bytes(32)
    salt_digest = compute_salt_digest(effective_salt)
    headers = _run_with_timeout(
        profile_timeout_seconds,
        fetch_catalog_headers,
        kind,
        uri_or_path,
        options=options,
        secret_refs=secret_refs,
        selected_tables=selected_tables,
        select_patterns=select_patterns,
        exclude_patterns=exclude_patterns,
        access_token=access_token,
        timeout_seconds=float(profile_timeout_seconds),
    )
    try:
        if not real_row_proving:
            sampled_off = sample_tables_concurrently(
                headers,
                source_id=source_id,
                sample_limit=MAX_SAMPLE_VALUES,
                preview_limit=SHAPE_SAMPLE_LIMIT if kind != "databricks_uc" else MAX_SAMPLE_VALUES,
                shape_sample_limit=SHAPE_SAMPLE_LIMIT,
                proving_sample_rows=proving_sample_rows,
                real_row_proving=False,
                effective_salt=effective_salt,
                salt_digest=salt_digest,
                timeout_seconds=profile_timeout_seconds,
                to_table_profile_fn=_to_table_profile,
                checkpoint_dir=checkpoint_dir,
                checkpoint_write_text_fn=checkpoint_write_text_fn,
                checkpoint_ensure_dir_fn=checkpoint_ensure_dir_fn,
                use_preview_slice_for_stats=True,
            )
            clustered_off = _assign_clusters(sampled_off.table_profiles)
            prof_off = SourceProfile(
                source_id=source_id,
                schema_fingerprint=_compute_schema_fingerprint(clustered_off),
                table_count=len(clustered_off),
                tables=clustered_off,
            )
            cat_bundle_off, sc_rep_off = build_combined_descriptions(
                source_id,
                sampled_off.comment_shells,
                clustered_off,
                include_catalog_comments=include_catalog_comments,
                sidecar_paths=sidecar_paths,
            )
            return ProfileWithMetadataResult(
                profile=prof_off,
                rows_by_table={},
                sample_flags={},
                table_target_key_digests={},
                table_capped_digest_keys={},
                catalog_description_bundle=cat_bundle_off,
                sidecar_report=sc_rep_off,
                containment_diagnostics=None,
            )

        sampled = sample_tables_concurrently(
            headers,
            source_id=source_id,
            sample_limit=MAX_SAMPLE_VALUES,
            preview_limit=proving_sample_rows + 1,
            shape_sample_limit=SHAPE_SAMPLE_LIMIT,
            proving_sample_rows=proving_sample_rows,
            real_row_proving=True,
            effective_salt=effective_salt,
            salt_digest=salt_digest,
            timeout_seconds=profile_timeout_seconds,
            to_table_profile_fn=_to_table_profile,
            proving_row_store=proving_row_store,
            checkpoint_dir=checkpoint_dir,
            checkpoint_write_text_fn=checkpoint_write_text_fn,
            checkpoint_ensure_dir_fn=checkpoint_ensure_dir_fn,
            use_preview_slice_for_stats=False,
        )
    finally:
        headers.close()

    table_profiles = sampled.table_profiles
    rows_by_table = sampled.rows_by_table
    sample_flags = sampled.sample_flags

    fingerprint = _compute_schema_fingerprint(table_profiles)
    capped_digest_keys: dict[str, list[str]] = {}
    target_digests, capped_table_ids = collect_local_target_key_digests(
        kind,
        uri_or_path,
        table_profiles,
        sample_flags,
        effective_salt=effective_salt,
        timeout_seconds=profile_timeout_seconds,
        run_with_timeout_fn=_run_with_timeout,
        capped_keys_out=capped_digest_keys,
    )
    if proving_row_store is not None:
        update_proving_store_digests(
            proving_row_store,
            table_profiles,
            target_digests,
            capped_digest_keys,
            salt_digest=salt_digest,
            proving_sample_rows=proving_sample_rows,
        )

    containment_diag = None
    overlaps: list[PkContainmentOverlap] = []
    if len(table_profiles) >= 1:
        pre_profile = SourceProfile(
            source_id=source_id,
            schema_fingerprint=fingerprint,
            table_count=len(table_profiles),
            tables=table_profiles,
        )
        overlaps, containment_diag = compute_pk_containment_overlaps_with_diagnostics(
            [pre_profile],
            None if proving_row_store is not None else rows_by_table,
            table_sample_flags=sample_flags,
            target_key_digests_by_table=target_digests,
            digest_salt=effective_salt,
            capped_target_tables=capped_table_ids,
            proving_row_store=proving_row_store,
        )

    clustered_tables = _assign_clusters(table_profiles, containment_overlaps=overlaps)
    profile = SourceProfile(
        source_id=source_id,
        schema_fingerprint=fingerprint,
        table_count=len(clustered_tables),
        tables=clustered_tables,
        pk_containment_overlaps=overlaps,
    )

    cat_bundle, sidecar_report = build_combined_descriptions(
        source_id,
        sampled.comment_shells,
        clustered_tables,
        include_catalog_comments=include_catalog_comments,
        sidecar_paths=sidecar_paths,
    )
    return ProfileWithMetadataResult(
        profile=profile,
        rows_by_table=rows_by_table,
        sample_flags=sample_flags,
        table_target_key_digests=target_digests,
        table_capped_digest_keys=capped_digest_keys,
        catalog_description_bundle=cat_bundle,
        sidecar_report=sidecar_report,
        containment_diagnostics=containment_diag,
    )


def profile_source_with_samples(
    source_id: str,
    kind: SourceKind,
    uri_or_path: str,
    *,
    options: Mapping[str, Any] | None = None,
    secret_refs: Sequence[str] = (),
    selected_tables: Sequence[str] | None = None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    profile_timeout_seconds: int = 30,
    proving_sample_rows: int = 200,
    real_row_proving: bool = True,
    pii_salt: bytes | str | None = None,
    access_token: str | None = None,
    proving_row_store: ProvingRowStorePort | None = None,
    checkpoint_dir: Path | None = None,
    checkpoint_write_text_fn: Callable[[Path, str], None] | None = None,
    checkpoint_ensure_dir_fn: Callable[[Path], None] | None = None,
) -> tuple[SourceProfile, dict[str, list[dict[str, Any]]], dict[str, bool]]:
    """Profile a structured source and return bounded PII-tokenized proving sample rows."""
    res = profile_source_with_metadata(
        source_id,
        kind,
        uri_or_path,
        options=options,
        secret_refs=secret_refs,
        selected_tables=selected_tables,
        select_patterns=select_patterns,
        exclude_patterns=exclude_patterns,
        profile_timeout_seconds=profile_timeout_seconds,
        proving_sample_rows=proving_sample_rows,
        real_row_proving=real_row_proving,
        pii_salt=pii_salt,
        access_token=access_token,
        proving_row_store=proving_row_store,
        checkpoint_dir=checkpoint_dir,
        checkpoint_write_text_fn=checkpoint_write_text_fn,
        checkpoint_ensure_dir_fn=checkpoint_ensure_dir_fn,
    )
    return res.profile, res.rows_by_table, res.sample_flags


def preview_table(
    source_id: str,
    kind: SourceKind,
    uri_or_path: str,
    table_name: str,
    *,
    options: Mapping[str, Any] | None = None,
    secret_refs: Sequence[str] = (),
    offset: int = 0,
    limit: int = 50,
    profile_timeout_seconds: int = 30,
    access_token: str | None = None,
) -> TablePreviewPage:
    """Fetch a paged, PII-masked row preview for a single profiled table."""
    if offset < 0 or limit < 1:
        raise OpenDVError(
            f"Invalid pagination parameters offset={offset}, limit={limit}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    raw_tables: list[RawTableData] = _run_with_timeout(
        profile_timeout_seconds,
        extract_structured_source,
        kind,
        uri_or_path,
        options=options,
        secret_refs=secret_refs,
        selected_tables=[table_name],
        access_token=access_token,
        sample_limit=MAX_SAMPLE_VALUES,
        preview_offset=offset,
        preview_limit=limit,
        shape_sample_limit=0,
    )
    if not raw_tables:
        raise OpenDVError(
            f"Table '{table_name}' not found in source '{source_id}'",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    raw = raw_tables[0]
    table_profile = _to_table_profile(source_id, raw, include_shape_stats=False)
    col_names = [c.col_name for c in table_profile.columns]
    col_tags = [c.pii_tags for c in table_profile.columns]

    masked_rows: list[list[str | None]] = []
    for row in raw.preview_rows:
        masked_row = [
            mask_cell_value(cell, col_name=col_names[idx], column_pii_tags=col_tags[idx])
            for idx, cell in enumerate(row[: len(col_names)])
        ]
        masked_rows.append(masked_row)

    return TablePreviewPage(
        table_id=table_profile.table_id,
        source_id=source_id,
        columns=col_names,
        rows=masked_rows,
        total_rows=raw.row_count_est,
    )


__all__ = [
    "MAX_SAMPLE_VALUES",
    "SHAPE_SAMPLE_LIMIT",
    "ProfileWithMetadataResult",
    "preview_table",
    "profile_source",
    "profile_source_with_metadata",
    "profile_source_with_samples",
]
