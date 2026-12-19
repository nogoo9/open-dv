"""Helper routines for shape classification, local target_key_digests, and descriptions."""

from __future__ import annotations

import collections
import hashlib
import hmac
import itertools
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from opendv.grounding.structured.profiler import compute_column_shape_stats
from opendv.models.grounding_ext import CatalogDescriptionBundle, SidecarMatchReport
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.json_hasher import sha256_jcs
from opendv.models.key_digests import MAX_DIGESTS_PER_KEY, normalize_salt
from opendv.models.modeling_preferences import (
    SURROGATE_BK_RE,
    ColumnFormatShape,
    ValueFreqItem,
)
from opendv.models.sources import ColumnProfile, SourceKind, SourceProfile, TableProfile
from opendv.sources._extractors_files import (
    RawColumnData,
    RawTableData,
    extract_local_target_key_values_for_source,
)
from opendv.sources.containment import canonicalize_key_value, digest_scalar, digest_tuple
from opendv.sources.descriptions import build_catalog_description_bundle
from opendv.sources.fast_rfd import MIN_RFD_SAMPLE_ROWS, discover_approximate_fds
from opendv.sources.pii import (
    MASKED_PII_TOKEN,
    RE_EMAIL,
    detect_pii_in_column_name,
    detect_pii_in_value,
    mask_cell_value,
    redact_pii_value_frequencies,
    tokenize_pii_scalar,
)
from opendv.sources.sidecar_dict import SidecarInput, parse_sidecar_dictionaries

_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_ISO_TS_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INT_RE: Final[re.Pattern[str]] = re.compile(r"^-?\d+$")
_DECIMAL_RE: Final[re.Pattern[str]] = re.compile(r"^-?\d+\.\d+$")
_NUM_RE: Final[re.Pattern[str]] = re.compile(r"^-?\d+(?:\.\d+)?$")
_CODE_UPPER_RE: Final[re.Pattern[str]] = re.compile(r"^(?=.*[A-Z])[A-Z0-9][A-Z0-9_/-]{0,31}$")
_FLOAT_SQL_BASES: Final[frozenset[str]] = frozenset(
    {"DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL", "NUMBER"}
)
_SEMANTIC_DELIMITERS: Final[tuple[str, ...]] = ("-", "_", "/", ".")
_LOCAL_KEY_KINDS: Final[frozenset[str]] = frozenset({"sqlite", "duckdb", "parquet", "csv"})
_MAX_GLOBAL_TARGET_DIGESTS: Final[int] = 1_000_000
_NON_BK_SHAPES: Final[frozenset[str]] = frozenset(
    {"ISO_DATE", "ISO_TIMESTAMP", "DECIMAL", "FREE_TEXT"}
)
_MAX_COL_SAMPLE_VALUES: Final[int] = 5


@dataclass(frozen=True)
class ProfileWithMetadataResult:
    """Result returned by `profile_source_with_metadata` including digests and descriptions."""

    profile: SourceProfile
    rows_by_table: dict[str, list[dict[str, Any]]]
    sample_flags: dict[str, bool]
    table_target_key_digests: dict[str, dict[str, list[int]]]
    catalog_description_bundle: CatalogDescriptionBundle | None = None
    sidecar_report: SidecarMatchReport | None = None
    containment_diagnostics: ContainmentDiagnostics | None = None
    table_capped_digest_keys: dict[str, list[str]] = field(default_factory=dict)


def _classify_format_shape(values: Sequence[str], sql_type: str) -> ColumnFormatShape:
    non_empty = [v.strip() for v in values if v and v.strip()]
    if not non_empty:
        return "MIXED"
    n = len(non_empty)
    min_match = math.ceil(0.8 * n)

    if sum(1 for v in non_empty if _UUID_RE.fullmatch(v)) >= min_match:
        return "UUID"
    if sum(1 for v in non_empty if _ISO_TS_RE.fullmatch(v)) >= min_match:
        return "ISO_TIMESTAMP"
    if sum(1 for v in non_empty if _ISO_DATE_RE.fullmatch(v)) >= min_match:
        return "ISO_DATE"
    if sum(1 for v in non_empty if RE_EMAIL.fullmatch(v)) >= min_match:
        return "EMAIL"
    if sum(1 for v in non_empty if _NUM_RE.fullmatch(v)) >= min_match:
        base_type = sql_type.strip().upper().split("(", 1)[0].strip()
        if any(_DECIMAL_RE.fullmatch(v) for v in non_empty) or base_type in _FLOAT_SQL_BASES:
            return "DECIMAL"
        if sum(1 for v in non_empty if _INT_RE.fullmatch(v)) >= min_match:
            return "INT_SEQ"
    if sum(1 for v in non_empty if _CODE_UPPER_RE.fullmatch(v)) >= min_match:
        return "CODE_UPPER"
    if sum(1 for v in non_empty if any(ch.isspace() for ch in v) or len(v) > 32) >= min_match:
        return "FREE_TEXT"
    return "MIXED"


def _compute_surrogate_score(
    col_name: str,
    format_shape: ColumnFormatShape,
    non_null_vals: Sequence[str],
) -> float:
    score = 0.0
    if SURROGATE_BK_RE.fullmatch(col_name.strip()):
        score += 0.50

    if format_shape == "UUID":
        score += 0.30
    elif format_shape == "INT_SEQ":
        ints = [int(v.strip()) for v in non_null_vals if _INT_RE.fullmatch(v.strip())]
        if len(ints) >= 2 and (
            all(a < b for a, b in itertools.pairwise(ints))
            or all(a > b for a, b in itertools.pairwise(ints))
        ):
            score += 0.30

    if non_null_vals and not any(
        delim in v for v in non_null_vals for delim in _SEMANTIC_DELIMITERS
    ):
        score += 0.20

    return round(min(1.0, score), 4)


def _hash_extracted_key_group(
    cols: Sequence[str],
    raw_tuples: Sequence[tuple[Any, ...]],
    col_map: Mapping[str, Any],
    *,
    salt: bytes | str,
    salt_bytes: bytes,
) -> list[int]:
    digests: set[int] = set()
    col_metas = [col_map[c] for c in cols if c in col_map]
    if len(col_metas) != len(cols):
        return []
    for raw_tup in raw_tuples:
        canon_parts: list[str] = []
        valid = True
        for idx, c_prof in enumerate(col_metas):
            raw_val = raw_tup[idx] if idx < len(raw_tup) else None
            if raw_val is not None and c_prof.pii_tags:
                raw_val = tokenize_pii_scalar(raw_val, salt=salt)
            canon = canonicalize_key_value(
                raw_val,
                sql_type=c_prof.sql_type,
                format_shape=c_prof.format_shape,
                is_pk=c_prof.is_pk,
            )
            if canon is None:
                valid = False
                break
            canon_parts.append(canon)
        if not valid:
            continue
        if len(canon_parts) == 1:
            digests.add(digest_scalar(canon_parts[0], salt_bytes=salt_bytes))
        else:
            digests.add(digest_tuple(canon_parts, salt_bytes=salt_bytes))
    return sorted(digests)


def collect_local_target_key_digests(
    kind: SourceKind,
    uri_or_path: str,
    tables: Sequence[TableProfile],
    sample_flags: Mapping[str, bool],
    *,
    effective_salt: bytes | str,
    timeout_seconds: int,
    run_with_timeout_fn: Any,
    capped_keys_out: dict[str, list[str]] | None = None,
) -> tuple[dict[str, dict[str, list[int]]], set[str]]:
    """Compute bounded post-TableProfile local target_key_digests for incomplete tables."""
    if kind not in _LOCAL_KEY_KINDS:
        return {}, set()

    table_key_specs: dict[str, list[tuple[str, ...]]] = {}
    tbl_by_name: dict[str, TableProfile] = {}
    for tbl in tables:
        if sample_flags.get(tbl.table_id, True):
            continue
        pk_cols = [
            c.col_name
            for c in sorted(
                (c for c in tbl.columns if c.is_pk), key=lambda c: (c.pk_ord or 999, c.col_name)
            )
        ]
        groups: list[tuple[str, ...]] = []
        if pk_cols:
            groups.append(tuple(pk_cols))
        bk_col = tbl.best_non_surrogate_bk_candidate_col
        if bk_col and [bk_col] != pk_cols:
            groups.append((bk_col,))
        if groups:
            table_key_specs[tbl.table_name] = groups
            tbl_by_name[tbl.table_name] = tbl

    if not table_key_specs:
        return {}, set()

    spec_items = sorted(table_key_specs.items())
    raw_by_tbl: dict[str, dict[str, tuple[list[tuple[Any, ...]], bool]]] = {}
    chunk_size = 50
    for start in range(0, len(spec_items), chunk_size):
        chunk_specs = dict(spec_items[start : start + chunk_size])
        chunk_raw = run_with_timeout_fn(
            timeout_seconds,
            extract_local_target_key_values_for_source,
            kind,
            uri_or_path,
            chunk_specs,
            max_keys=MAX_DIGESTS_PER_KEY,
            query_timeout_seconds=float(timeout_seconds),
        )
        raw_by_tbl.update(chunk_raw)

    salt_bytes = normalize_salt(effective_salt)
    digests_by_table: dict[str, dict[str, list[int]]] = {}
    capped_table_ids: set[str] = set()
    global_budget = _MAX_GLOBAL_TARGET_DIGESTS

    for tbl_name in sorted(table_key_specs):
        tbl = tbl_by_name[tbl_name]
        col_map = {c.col_name: c for c in tbl.columns}
        tbl_raw = raw_by_tbl.get(tbl_name, {})
        tbl_digests: dict[str, list[int]] = {}
        for key_group in table_key_specs[tbl_name]:
            key_str = ",".join(key_group)
            raw_tuples, was_capped = tbl_raw.get(key_str, ([], False))
            if was_capped:
                capped_table_ids.add(tbl.table_id)
                if capped_keys_out is not None:
                    keys = capped_keys_out.setdefault(tbl.table_id, [])
                    if key_str not in keys:
                        keys.append(key_str)
            hashed = _hash_extracted_key_group(
                key_group,
                raw_tuples,
                col_map,
                salt=effective_salt,
                salt_bytes=salt_bytes,
            )
            if not hashed:
                continue
            if len(hashed) > global_budget:
                capped_table_ids.add(tbl.table_id)
                if capped_keys_out is not None:
                    keys = capped_keys_out.setdefault(tbl.table_id, [])
                    if key_str not in keys:
                        keys.append(key_str)
                if global_budget > 0:
                    tbl_digests[key_str] = hashed[:global_budget]
                    global_budget = 0
                break
            tbl_digests[key_str] = hashed
            global_budget -= len(hashed)
        if tbl_digests:
            digests_by_table[tbl.table_id] = tbl_digests

    return digests_by_table, capped_table_ids


def build_combined_descriptions(
    source_id: str,
    raw_tables: Sequence[RawTableData],
    clustered_tables: Sequence[TableProfile],
    *,
    include_catalog_comments: bool,
    sidecar_paths: Sequence[SidecarInput],
) -> tuple[CatalogDescriptionBundle | None, SidecarMatchReport | None]:
    """Build combined CatalogDescriptionBundle and optional SidecarMatchReport."""
    cat_bundle: CatalogDescriptionBundle | None = None
    if include_catalog_comments:
        cat_bundle = build_catalog_description_bundle(source_id, raw_tables)

    sidecar_bundle: CatalogDescriptionBundle | None = None
    sidecar_report: SidecarMatchReport | None = None
    if sidecar_paths:
        sidecar_bundle, sidecar_report = parse_sidecar_dictionaries(
            sidecar_paths, clustered_tables, source_id=source_id
        )

    if cat_bundle is not None and sidecar_bundle is not None:
        combined_entries = sorted(
            [*cat_bundle.entries, *sidecar_bundle.entries],
            key=lambda e: (e.table_id, e.column_name or "", e.origin, e.origin_locator),
        )
        bundle_sha = sha256_jcs(
            {
                "entries": [e.model_dump(mode="json") for e in combined_entries],
                "sidecar_report": sidecar_report.model_dump(mode="json")
                if sidecar_report
                else None,
            }
        )
        return (
            CatalogDescriptionBundle(
                schema_version=1,
                bundle_sha256=bundle_sha,
                entries=combined_entries,
                sidecar_report=sidecar_report,
            ),
            sidecar_report,
        )
    if sidecar_bundle is not None:
        return sidecar_bundle, sidecar_report
    return cat_bundle, None


def build_column_profile(
    raw: RawColumnData,
    *,
    observed_values: Sequence[str] | None = None,
    row_count_est: int | None = None,
    include_shape_stats: bool = True,
) -> ColumnProfile:
    """Build a PII-masked ColumnProfile from extracted RawColumnData."""
    non_null_samples = [v for v in raw.raw_samples if v is not None]
    shape_pool = raw.shape_samples if raw.shape_samples else raw.raw_samples
    stat_vals = (
        list(observed_values)
        if observed_values
        else ([v for v in raw.shape_samples if v is not None] or non_null_samples)
    )
    tags: list[str] = list(raw.explicit_pii_tags)
    tags.extend(detect_pii_in_column_name(raw.col_name))
    for val in dict.fromkeys((*non_null_samples, *stat_vals)):
        tags.extend(detect_pii_in_value(val, col_name=raw.col_name))

    dedup_tags = sorted(set(tags))
    capped = raw.raw_samples[:_MAX_COL_SAMPLE_VALUES]
    if dedup_tags:
        masked_samples: list[str | None] = [
            None if v is None else MASKED_PII_TOKEN for v in capped
        ]
    else:
        masked_samples = [
            mask_cell_value(v, col_name=raw.col_name, column_pii_tags=dedup_tags)
            for v in capped
        ]

    format_shape = _classify_format_shape(stat_vals, raw.sql_type)
    surrogate_score = _compute_surrogate_score(raw.col_name, format_shape, stat_vals)

    top_freqs: list[ValueFreqItem] = []
    if raw.distinct_count_est <= 20 and stat_vals:
        counts = collections.Counter(stat_vals)
        ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        raw_items = [ValueFreqItem(value=v, count=c) for v, c in ordered]
        top_freqs = redact_pii_value_frequencies(
            raw_items,
            is_pii_col=bool(dedup_tags),
            col_name=raw.col_name,
        )
    shape_stats = (
        compute_column_shape_stats(
            shape_pool,
            col_name=raw.col_name,
            sql_type=raw.sql_type,
            pii_tags=dedup_tags,
            row_count_est=row_count_est,
            distinct_count_est=raw.distinct_count_est,
            null_ratio=raw.null_ratio,
        )
        if include_shape_stats
        else None
    )

    return ColumnProfile(
        col_name=raw.col_name,
        sql_type=raw.sql_type,
        nullable=raw.nullable,
        is_pk=raw.is_pk,
        pk_ord=raw.pk_ord,
        fk_ref=raw.fk_ref,
        null_ratio=raw.null_ratio,
        distinct_count_est=raw.distinct_count_est,
        pii_tags=dedup_tags,
        sample_values=masked_samples,
        format_shape=format_shape,
        surrogate_score=surrogate_score,
        top_value_frequencies=top_freqs,
        shape_stats=shape_stats,
    )


def to_table_profile(
    source_id: str,
    raw: RawTableData,
    *,
    row_slice: Sequence[Sequence[str | None]] | None = None,
    rfd_rows: Sequence[Sequence[str | None]] | None = None,
    include_shape_stats: bool = True,
) -> TableProfile:
    """Convert RawTableData and sample slices into a TableProfile."""
    rows_for_stats = row_slice if row_slice is not None else raw.preview_rows
    rfd_sample_rows = rfd_rows if rfd_rows is not None else rows_for_stats
    cols: list[ColumnProfile] = []
    for idx, raw_col in enumerate(raw.columns):
        col_vals = [
            cell
            for r in rows_for_stats
            if idx < len(r) and (cell := r[idx]) is not None
        ]
        cols.append(
            build_column_profile(
                raw_col,
                observed_values=col_vals,
                row_count_est=raw.row_count_est,
                include_shape_stats=include_shape_stats,
            )
        )

    pk_cols = [c for c in sorted(cols, key=lambda c: c.pk_ord or 999) if c.is_pk]
    pk_ratio: float | None = None
    if pk_cols and raw.row_count_est > 0:
        if len(pk_cols) == 1:
            pk_ratio = round(min(1.0, pk_cols[0].distinct_count_est / raw.row_count_est), 6)
        elif rows_for_stats:
            pk_indices = [idx for idx, c in enumerate(cols) if c.is_pk]
            distinct_tuples = len(
                {
                    tuple(r[i] if i < len(r) else None for i in pk_indices)
                    for r in rows_for_stats
                }
            )
            pk_ratio = round(min(1.0, distinct_tuples / len(rows_for_stats)), 6)
        else:
            pk_ratio = round(
                min(1.0, max(c.distinct_count_est for c in pk_cols) / raw.row_count_est), 6
            )

    is_composite_pk = len(pk_cols) > 1
    best_bk_col: str | None = None
    best_bk_ratio: float | None = None
    if raw.row_count_est > 0:
        candidates: list[tuple[tuple[float, int, int, int, int, float, int], ColumnProfile]] = []
        for idx, c in enumerate(cols):
            if c.distinct_count_est <= 0:
                continue
            is_surrogate = (
                bool(SURROGATE_BK_RE.fullmatch(c.col_name.strip())) or c.surrogate_score >= 0.75
            )
            if is_surrogate and not (is_composite_pk and c.is_pk):
                continue
            u_ratio = min(1.0, c.distinct_count_est / raw.row_count_est)
            rank_key = (
                u_ratio,
                1 if c.null_ratio == 0.0 else 0,
                1 if not c.pii_tags else 0,
                1 if c.format_shape not in _NON_BK_SHAPES else 0,
                1 if c.is_pk else 0,
                -c.surrogate_score,
                -idx,
            )
            candidates.append((rank_key, c))
        if candidates:
            best_key, best_col = max(candidates, key=lambda item: item[0])
            best_bk_col = best_col.col_name
            best_bk_ratio = round(best_key[0], 6)
    table_id = f"{source_id}:{raw.table_name}"
    approx_fds = (
        discover_approximate_fds(cols, rfd_sample_rows, table_id=table_id)
        if include_shape_stats and len(rfd_sample_rows) >= MIN_RFD_SAMPLE_ROWS
        else []
    )
    return TableProfile(
        table_id=table_id,
        table_name=raw.table_name,
        row_count_est=raw.row_count_est,
        columns=cols,
        pk_uniqueness_ratio=pk_ratio,
        best_non_surrogate_bk_candidate_col=best_bk_col,
        best_non_surrogate_bk_uniqueness_ratio=best_bk_ratio,
        approx_fd_clusters=approx_fds,
    )


_build_column_profile = build_column_profile
_to_table_profile = to_table_profile


def compute_salt_bytes_digest(salt: bytes | str) -> str:
    """Return hex SHA-256 of salt bytes for internal parity verification."""
    return hmac.new(normalize_salt(salt), b"opendv", hashlib.sha256).hexdigest()[:16]


__all__ = [
    "ProfileWithMetadataResult",
    "_classify_format_shape",
    "_compute_surrogate_score",
    "build_column_profile",
    "build_combined_descriptions",
    "collect_local_target_key_digests",
    "to_table_profile",
]
