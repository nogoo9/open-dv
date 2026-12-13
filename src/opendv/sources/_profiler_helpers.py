"""Helper routines for shape classification, local target_key_digests, and descriptions."""

from __future__ import annotations

import hashlib
import hmac
import itertools
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from opendv.models.grounding_ext import CatalogDescriptionBundle, SidecarMatchReport
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.json_hasher import sha256_jcs
from opendv.models.key_digests import MAX_DIGESTS_PER_KEY, normalize_salt
from opendv.models.modeling_preferences import SURROGATE_BK_RE, ColumnFormatShape
from opendv.models.sources import SourceKind, SourceProfile, TableProfile
from opendv.sources._extractors_files import (
    RawTableData,
    extract_local_target_key_values_for_source,
)
from opendv.sources.containment import canonicalize_key_value, digest_scalar, digest_tuple
from opendv.sources.descriptions import build_catalog_description_bundle
from opendv.sources.pii import RE_EMAIL, tokenize_pii_scalar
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

    raw_by_tbl = run_with_timeout_fn(
        timeout_seconds,
        extract_local_target_key_values_for_source,
        kind,
        uri_or_path,
        table_key_specs,
        max_keys=MAX_DIGESTS_PER_KEY,
        query_timeout_seconds=float(timeout_seconds),
    )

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


def compute_salt_bytes_digest(salt: bytes | str) -> str:
    """Return hex SHA-256 of salt bytes for internal parity verification."""
    return hmac.new(normalize_salt(salt), b"opendv", hashlib.sha256).hexdigest()[:16]


__all__ = [
    "ProfileWithMetadataResult",
    "_classify_format_shape",
    "_compute_surrogate_score",
    "build_combined_descriptions",
    "collect_local_target_key_digests",
]
