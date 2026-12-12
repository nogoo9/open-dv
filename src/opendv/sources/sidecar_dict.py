"""Tabular sidecar data dictionary matching, sanitization, and multi-file merging."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from opendv.grounding.kernel.pii_core import sanitize_untrusted_text_with_count
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    RawDescriptionEntry,
    SidecarMatchReport,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.sources import TableProfile
from opendv.sources._sap_ddic_parser import is_sap_ddic_input, parse_sap_ddic_sidecars
from opendv.sources._sidecar_parsers import (
    SidecarOrigin,
    norm_squash,
    norm_underscore,
    parse_csv_sidecar,
    parse_json_sidecar,
    parse_markdown_sidecar,
    parse_sql_comment_sidecar,
    parse_xlsx_sidecar,
    strip_ident_quotes,
)
from opendv.sources._zip_xml_guard import validate_xlsx_source

SidecarInput = str | Path | tuple[str, bytes]
_MAX_DIAGNOSTIC_SAMPLES: Final[int] = 100


class _TableLookup:
    def __init__(self, tables: Sequence[TableProfile]) -> None:
        self.t1_exact: dict[str, list[TableProfile]] = defaultdict(list)
        self.t2_unqualified: dict[str, list[TableProfile]] = defaultdict(list)
        self.t3_underscore: dict[str, list[TableProfile]] = defaultdict(list)
        self.t4_squash: dict[str, list[TableProfile]] = defaultdict(list)
        self.col_indexes: dict[str, dict[str, str]] = {}

        for tbl in tables:
            tname_clean = strip_ident_quotes(tbl.table_name)
            unqual = tname_clean.rsplit(".", 1)[-1]
            for key in {tbl.table_id.casefold(), tbl.table_name.casefold(), tname_clean.casefold()}:
                self._add_unique(self.t1_exact[key], tbl)
            self._add_unique(self.t2_unqualified[unqual.casefold()], tbl)
            self._add_unique(
                self.t3_underscore[norm_underscore(tname_clean.replace(".", "_"))], tbl
            )
            self._add_unique(self.t3_underscore[norm_underscore(unqual)], tbl)
            self._add_unique(self.t4_squash[norm_squash(unqual)], tbl)

            col_map: dict[str, str] = {}
            for col in tbl.columns:
                col_map.setdefault(col.col_name, col.col_name)
                col_map.setdefault(col.col_name.casefold(), col.col_name)
                col_map.setdefault(strip_ident_quotes(col.col_name).casefold(), col.col_name)
                col_map.setdefault(norm_underscore(col.col_name), col.col_name)
            self.col_indexes[tbl.table_id] = col_map

    @staticmethod
    def _add_unique(bucket: list[TableProfile], tbl: TableProfile) -> None:
        if all(existing.table_id != tbl.table_id for existing in bucket):
            bucket.append(tbl)

    def resolve_table(self, raw_table: str) -> tuple[TableProfile | None, str]:
        cleaned = strip_ident_quotes(raw_table)
        unqual = cleaned.rsplit(".", 1)[-1]
        checks = (
            self.t1_exact.get(raw_table.strip().casefold(), ()),
            self.t1_exact.get(cleaned.casefold(), ()),
            self.t3_underscore.get(norm_underscore(cleaned.replace(".", "_")), ()),
            self.t2_unqualified.get(unqual.casefold(), ()),
            self.t3_underscore.get(norm_underscore(unqual), ()),
            self.t4_squash.get(norm_squash(unqual), ()),
        )
        for matches in checks:
            if len(matches) == 1:
                return matches[0], "matched"
            if len(matches) > 1:
                return None, "ambiguous"
        return None, "unmatched"

    def resolve_column(self, table: TableProfile, raw_col: str) -> str | None:
        col_map = self.col_indexes.get(table.table_id, {})
        for key in (
            raw_col.strip(),
            raw_col.strip().casefold(),
            strip_ident_quotes(raw_col).casefold(),
            norm_underscore(raw_col),
        ):
            if key in col_map:
                return col_map[key]
        return None


def _load_sidecar_input(item: SidecarInput) -> tuple[str, bytes, str]:
    if isinstance(item, tuple):
        filename, payload = item
        return filename, bytes(payload), Path(filename).suffix.lower()
    raw_str = str(item).strip()
    if not raw_str:
        raise OpenDVError(
            "Sidecar path cannot be empty",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    path = Path(raw_str).resolve()
    if not path.is_file():
        raise OpenDVError(
            f"Sidecar file not found: {path}",
            error_code=ErrorCode.SOURCE_BINARY_ABSENT,
        )
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        return path.name, validate_xlsx_source(path, filename=path.name), ext
    return path.name, path.read_bytes(), ext


def parse_sidecar_dictionaries(
    sources_or_bytes: Sequence[SidecarInput] | SidecarInput,
    tables: Sequence[TableProfile],
    *,
    source_id: str | None = None,
) -> tuple[CatalogDescriptionBundle, SidecarMatchReport]:
    """Parse CSV/XLSX/GFM-Markdown sidecar dictionaries against profiled tables."""
    if isinstance(sources_or_bytes, (str, Path)) or (
        isinstance(sources_or_bytes, tuple)
        and len(sources_or_bytes) == 2
        and isinstance(sources_or_bytes[0], str)
        and isinstance(sources_or_bytes[1], (bytes, bytearray))
    ):
        items: list[SidecarInput] = [sources_or_bytes]
    else:
        items = list(sources_or_bytes)

    lookup = _TableLookup(tables)
    warnings: list[str] = []
    unmatched_samples: list[str] = []
    ambiguous_samples: list[str] = []
    unmatched_total = 0
    ambiguous_total = 0
    merged: dict[tuple[str, str | None], RawDescriptionEntry] = {}

    loaded: list[tuple[str, bytes, str]] = []
    sap_items: list[tuple[str, bytes]] = []
    sap_indices: set[int] = set()
    first_sap_idx: int | None = None
    for idx, item in enumerate(items):
        filename, raw_bytes, ext = _load_sidecar_input(item)
        if ext not in (
            ".csv",
            ".tsv",
            ".xlsx",
            ".xlsm",
            ".md",
            ".markdown",
            ".json",
            ".jsonl",
            ".ndjson",
            ".sql",
        ):
            raise OpenDVError(
                f"Unsupported sidecar dictionary extension '{ext}' for '{filename}'",
                error_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            )
        loaded.append((filename, raw_bytes, ext))
        if ext in (".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xlsx", ".xlsm") and (
            is_sap_ddic_input(filename, raw_bytes, ext)
        ):
            sap_items.append((filename, raw_bytes))
            sap_indices.add(idx)
            if first_sap_idx is None:
                first_sap_idx = idx

    sap_records: list[tuple[str, str | None, str, SidecarOrigin, str]] = (
        parse_sap_ddic_sidecars(sap_items, warnings=warnings).records if sap_items else []
    )

    batches: list[list[tuple[str, str | None, str, SidecarOrigin, str]]] = []
    for idx, (filename, raw_bytes, ext) in enumerate(loaded):
        if idx in sap_indices:
            if idx == first_sap_idx and sap_records:
                batches.append(sap_records)
            continue
        if ext in (".csv", ".tsv"):
            batches.append(parse_csv_sidecar(raw_bytes, filename, warnings))
        elif ext in (".xlsx", ".xlsm"):
            batches.append(parse_xlsx_sidecar(raw_bytes, filename, lookup.resolve_table, warnings))
        elif ext in (".md", ".markdown"):
            batches.append(parse_markdown_sidecar(raw_bytes, filename, warnings))
        elif ext in (".json", ".jsonl", ".ndjson"):
            batches.append(parse_json_sidecar(raw_bytes, filename, warnings))
        elif ext == ".sql":
            batches.append(parse_sql_comment_sidecar(raw_bytes, filename, warnings))

    for parsed in batches:
        for raw_tbl, raw_col, raw_desc, origin, locator in parsed:
            tbl, status = lookup.resolve_table(raw_tbl)
            if status == "ambiguous":
                ambiguous_total += 1
                if len(ambiguous_samples) < _MAX_DIAGNOSTIC_SAMPLES:
                    ambiguous_samples.append(f"{raw_tbl} ({locator})")
                continue
            if tbl is None:
                unmatched_total += 1
                if len(unmatched_samples) < _MAX_DIAGNOSTIC_SAMPLES:
                    label = f"{raw_tbl}.{raw_col}" if raw_col else raw_tbl
                    unmatched_samples.append(f"{label} ({locator})")
                continue

            matched_col: str | None = None
            if raw_col is not None:
                matched_col = lookup.resolve_column(tbl, raw_col)
                if matched_col is None:
                    unmatched_total += 1
                    if len(unmatched_samples) < _MAX_DIAGNOSTIC_SAMPLES:
                        unmatched_samples.append(f"{raw_tbl}.{raw_col} ({locator})")
                    continue

            max_len = 512 if matched_col is not None else 1024
            cleaned, stripped = sanitize_untrusted_text_with_count(
                raw_desc,
                col_name=matched_col,
                max_len=max_len,
                context=f"Sidecar {locator}",
            )
            if not cleaned:
                continue

            entry_src = (
                tbl.table_id.split(":", 1)[0] if ":" in tbl.table_id else (source_id or "sidecar")
            )
            merged[(tbl.table_id, matched_col)] = RawDescriptionEntry(
                source_id=entry_src,
                table_id=tbl.table_id,
                column_name=matched_col,
                raw_text=cleaned,
                origin=origin,
                origin_locator=locator,
                pii_spans_stripped=stripped,
            )

    entries = sorted(
        merged.values(),
        key=lambda e: (e.table_id, e.column_name or "", e.origin, e.origin_locator),
    )
    matched_table_ids = {e.table_id for e in entries}
    matched_col_keys = {(e.table_id, e.column_name) for e in entries if e.column_name is not None}
    total_cols = sum(len(t.columns) for t in tables)
    coverage_pct = (
        round(min(100.0, 100.0 * len(matched_col_keys) / total_cols), 2) if total_cols > 0 else 0.0
    )

    report = SidecarMatchReport(
        matched_tables=len(matched_table_ids),
        matched_columns=len(matched_col_keys),
        unmatched_total=unmatched_total,
        ambiguous_total=ambiguous_total,
        unmatched_sidecar_entries=unmatched_samples[:_MAX_DIAGNOSTIC_SAMPLES],
        ambiguous_table_matches=ambiguous_samples[:_MAX_DIAGNOSTIC_SAMPLES],
        parse_warnings=warnings[:_MAX_DIAGNOSTIC_SAMPLES],
        coverage_pct=coverage_pct,
    )
    bundle_sha = sha256_jcs(
        {
            "entries": [e.model_dump(mode="json") for e in entries],
            "sidecar_report": report.model_dump(mode="json"),
        }
    )
    bundle = CatalogDescriptionBundle(
        schema_version=1,
        bundle_sha256=bundle_sha,
        entries=entries,
        sidecar_report=report,
    )
    return bundle, report


__all__ = ["SidecarInput", "parse_sidecar_dictionaries"]
