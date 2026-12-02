"""Format parsers (CSV/TSV, XLSX, GFM Markdown) and identifier helpers for sidecar_dict."""

from __future__ import annotations

import csv
import io
import re
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import TableProfile
from opendv.sources._zip_xml_guard import get_xlsx_read_errors, open_validated_xlsx_workbook

SidecarOrigin = Literal["sidecar_csv", "sidecar_xlsx", "sidecar_md"]

_TABLE_HEADER_ALIASES: Final[frozenset[str]] = frozenset(
    {
        "table",
        "table_name",
        "tablename",
        "entity",
        "entity_name",
        "object",
        "object_name",
        "dataset",
    }
)
_COLUMN_HEADER_ALIASES: Final[frozenset[str]] = frozenset(
    {
        "column",
        "column_name",
        "columnname",
        "field",
        "field_name",
        "fieldname",
        "attribute",
        "attribute_name",
        "col",
        "col_name",
        "variable_name",
        "name_of_data_element",
    }
)
_DESC_HEADER_ALIASES: Final[frozenset[str]] = frozenset(
    {
        "description",
        "desc",
        "definition",
        "comment",
        "comments",
        "notes",
        "note",
        "label",
        "business_definition",
        "meaning",
    }
)
_COVER_SHEET_NAMES: Final[frozenset[str]] = frozenset(
    {
        "cover",
        "toc",
        "contents",
        "table_of_contents",
        "readme",
        "overview",
        "index",
        "notes",
        "legend",
    }
)
_GFM_SEP_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$"
)
_MD_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^\s{0,3}#{1,6}\s+(\S.*)$")
_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(```+|~~~+)")
_PIPE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\\)\|")
_XLSX_HEADER_SCAN_ROWS: Final[int] = 15


def strip_ident_quotes(text: str) -> str:
    """Strip surrounding SQL brackets/quotes from dot-separated identifier segments."""
    parts: list[str] = []
    for seg in text.strip().split("."):
        s = seg.strip()
        if len(s) >= 2 and (
            (s[0] == "[" and s[-1] == "]")
            or (s[0] == '"' and s[-1] == '"')
            or (s[0] == "`" and s[-1] == "`")
        ):
            s = s[1:-1].strip()
        if s:
            parts.append(s)
    return ".".join(parts) if parts else text.strip()


def norm_underscore(text: str) -> str:
    """Casefold and normalize non-alphanumeric runs to underscores."""
    stripped = strip_ident_quotes(text).casefold()
    return re.sub(r"[^a-z0-9]+", "_", stripped).strip("_")


def norm_squash(text: str) -> str:
    """Casefold and squash all non-alphanumeric characters."""
    stripped = strip_ident_quotes(text).casefold()
    return re.sub(r"[^a-z0-9]+", "", stripped)


def _match_header_role(cell_text: str) -> str | None:
    norm = norm_underscore(cell_text)
    if norm in _TABLE_HEADER_ALIASES:
        return "table"
    if norm in _COLUMN_HEADER_ALIASES:
        return "column"
    if norm in _DESC_HEADER_ALIASES:
        return "description"
    return None


def _map_header_indices(headers: Sequence[str]) -> dict[str, int] | None:
    roles: dict[str, int] = {}
    for idx, raw_h in enumerate(headers):
        role = _match_header_role(raw_h)
        if role and role not in roles:
            roles[role] = idx
    if "description" not in roles or ("column" not in roles and "table" not in roles):
        return None
    return roles


def _detect_csv_delimiter(text: str, filename: str) -> str:
    sample_lines = [ln for ln in text.splitlines()[:10] if ln.strip()]
    sample = "\n".join(sample_lines)
    if sample:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
            if dialect.delimiter in (",", "\t", ";"):
                return dialect.delimiter
        except csv.Error:
            pass
        first = sample_lines[0]
        counts = {delim: first.count(delim) for delim in ("\t", ";", ",")}
        best = max(counts, key=lambda d: counts[d])
        if counts[best] > 0:
            return best
    return "\t" if filename.lower().endswith(".tsv") else ","


def _collect_tabular_rows(
    raw_rows: Sequence[Sequence[str]],
    roles: dict[str, int],
    *,
    fallback_table: str,
    origin: SidecarOrigin,
    locator_prefix: str,
    warnings: list[str],
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    idx_tbl = roles.get("table")
    idx_col = roles.get("column")
    idx_desc = roles["description"]
    accumulated: dict[tuple[str, str | None], tuple[str, str, str, str | None]] = {}
    order: list[tuple[str, str | None]] = []

    for row_num, row in enumerate(raw_rows, start=1):
        desc_val = row[idx_desc].strip() if idx_desc < len(row) else ""
        if not desc_val:
            continue
        tbl_val = (
            row[idx_tbl].strip() if (idx_tbl is not None and idx_tbl < len(row)) else ""
        ) or fallback_table
        if not tbl_val:
            continue
        col_raw = row[idx_col].strip() if (idx_col is not None and idx_col < len(row)) else ""
        col_val: str | None = col_raw or None
        key = (norm_underscore(tbl_val), norm_underscore(col_val) if col_val else None)
        locator = f"{locator_prefix}:row={row_num}"
        if key in accumulated:
            prev_desc, prev_loc, first_tbl, first_col = accumulated[key]
            accumulated[key] = (f"{prev_desc} | {desc_val}", prev_loc, first_tbl, first_col)
            warnings.append(
                f"Duplicate sidecar entry for ({tbl_val}, {col_val or '<table_desc>'}) "
                f"in {locator_prefix}; concatenated descriptions."
            )
        else:
            accumulated[key] = (desc_val, locator, tbl_val, col_val)
            order.append(key)

    return [
        (accumulated[k][2], accumulated[k][3], accumulated[k][0], origin, accumulated[k][1])
        for k in order
    ]


def parse_csv_sidecar(
    raw_bytes: bytes,
    filename: str,
    warnings: list[str],
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse a UTF-8 CSV/TSV sidecar dictionary."""
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise OpenDVError(
            f"CSV sidecar '{filename}' must be UTF-8 encoded: {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err
    delim = _detect_csv_delimiter(text, filename)
    rows = [[str(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delim)]
    if not rows:
        return []
    roles = _map_header_indices(rows[0])
    if roles is None:
        warnings.append(f"No recognized dictionary headers in CSV sidecar '{filename}'.")
        return []
    return _collect_tabular_rows(
        rows[1:],
        roles,
        fallback_table=Path(filename).stem,
        origin="sidecar_csv",
        locator_prefix=filename,
        warnings=warnings,
    )


def parse_xlsx_sidecar(
    raw_bytes: bytes,
    filename: str,
    table_resolver: Any,
    warnings: list[str],
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse a single-pass XLSX sidecar dictionary with cover skip and merged-cell fill."""
    wb: Any = None
    records: list[tuple[str, str | None, str, SidecarOrigin, str]] = []
    try:
        wb = open_validated_xlsx_workbook(raw_bytes, filename=filename, read_only=False)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            sheet_matches_table: TableProfile | None = table_resolver(sheet_name)[0]
            if norm_underscore(sheet_name) in _COVER_SHEET_NAMES and sheet_matches_table is None:
                continue

            raw_cells: dict[tuple[int, int], Any] = getattr(ws, "_cells", {})
            rows_map: dict[int, dict[int, Any]] = {}
            populated_cols_set: set[int] = set()
            max_pop_col = 0
            for (r_idx, c_idx), cell in raw_cells.items():
                val = getattr(cell, "value", None)
                if val is not None:
                    rows_map.setdefault(r_idx, {})[c_idx] = val
                    populated_cols_set.add(c_idx)
                    if c_idx > max_pop_col:
                        max_pop_col = c_idx

            if not rows_map:
                continue

            populated_rows = sorted(rows_map)
            populated_cols = sorted(populated_cols_set)
            for mrange in ws.merged_cells.ranges:
                top_cell = raw_cells.get((mrange.min_row, mrange.min_col))
                top_val = getattr(top_cell, "value", None) if top_cell is not None else None
                if top_val is None:
                    continue
                col_end = min(mrange.max_col, max_pop_col)
                if col_end < mrange.min_col:
                    continue
                c_lo = bisect_left(populated_cols, mrange.min_col)
                c_hi = bisect_right(populated_cols, col_end)
                merge_cols = populated_cols[c_lo:c_hi]
                if not merge_cols:
                    continue
                for rr in populated_rows:
                    if rr < mrange.min_row:
                        continue
                    if rr > mrange.max_row:
                        break
                    row_dict = rows_map[rr]
                    for cc in merge_cols:
                        row_dict.setdefault(cc, top_val)

            header_row_idx: int | None = None
            roles: dict[str, int] | None = None
            selected_cols: list[int] = []
            for r_idx in populated_rows:
                if r_idx > _XLSX_HEADER_SCAN_ROWS:
                    break
                row_cols = rows_map[r_idx]
                sorted_cols = sorted(row_cols)
                row_vals = [str(row_cols[c_idx]).strip() for c_idx in sorted_cols]
                cand_roles = _map_header_indices(row_vals)
                if cand_roles is not None:
                    header_row_idx = r_idx
                    selected_cols = [sorted_cols[idx] for idx in range(len(sorted_cols))]
                    roles = cand_roles
                    break

            if header_row_idx is None or roles is None:
                continue

            data_rows: list[list[str]] = []
            for r_idx in populated_rows:
                if r_idx <= header_row_idx:
                    continue
                row_cols = rows_map[r_idx]
                vals = [
                    "" if (v := row_cols.get(c_idx)) is None else str(v)
                    for c_idx in selected_cols
                ]
                if any(cell.strip() for cell in vals):
                    data_rows.append(vals)

            records.extend(
                _collect_tabular_rows(
                    data_rows,
                    roles,
                    fallback_table=sheet_name,
                    origin="sidecar_xlsx",
                    locator_prefix=f"{filename}#{sheet_name}",
                    warnings=warnings,
                )
            )
        return records
    except OpenDVError:
        raise
    except get_xlsx_read_errors() as err:
        raise OpenDVError(
            f"Failed to read Excel sidecar '{filename}': {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err
    finally:
        if wb is not None:
            wb.close()


def _split_gfm_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    for part in _PIPE_SPLIT_RE.split(stripped):
        cell = part.replace("\\|", "|").strip()
        if len(cell) >= 2 and cell.startswith("`") and cell.endswith("`"):
            cell = cell[1:-1].strip()
        cells.append(cell)
    return cells


def parse_markdown_sidecar(
    raw_bytes: bytes,
    filename: str,
    warnings: list[str],
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse strict GFM pipe-tables outside fenced code blocks with heading fallback."""
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise OpenDVError(
            f"Markdown sidecar '{filename}' must be UTF-8 encoded: {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err

    lines = text.splitlines()
    records: list[tuple[str, str | None, str, SidecarOrigin, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    current_heading = ""
    i = 0
    table_idx = 0

    while i < len(lines):
        line = lines[i]
        fence_m = _FENCE_RE.match(line)
        if fence_m:
            marker = fence_m.group(1)
            if not in_fence:
                in_fence, fence_char, fence_len = True, marker[0], len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            i += 1
            continue
        if in_fence:
            i += 1
            continue

        head_m = _MD_HEADING_RE.match(line)
        if head_m:
            current_heading = head_m.group(1).rstrip().rstrip("#").strip()
            i += 1
            continue

        if "|" in line and i + 1 < len(lines) and _GFM_SEP_RE.match(lines[i + 1].strip()):
            roles = _map_header_indices(_split_gfm_row(line))
            sep_cells = _split_gfm_row(lines[i + 1])
            i += 2
            body_rows: list[list[str]] = []
            while i < len(lines):
                row_line = lines[i].strip()
                if (
                    not row_line
                    or "|" not in row_line
                    or _FENCE_RE.match(lines[i])
                    or _MD_HEADING_RE.match(lines[i])
                ):
                    break
                body_rows.append(_split_gfm_row(row_line))
                i += 1
            if roles is not None and len(sep_cells) >= 2:
                table_idx += 1
                records.extend(
                    _collect_tabular_rows(
                        body_rows,
                        roles,
                        fallback_table=current_heading or Path(filename).stem,
                        origin="sidecar_md",
                        locator_prefix=f"{filename}#tbl{table_idx}",
                        warnings=warnings,
                    )
                )
            continue
        i += 1

    return records


__all__ = [
    "SidecarOrigin",
    "norm_squash",
    "norm_underscore",
    "parse_csv_sidecar",
    "parse_markdown_sidecar",
    "parse_xlsx_sidecar",
    "strip_ident_quotes",
]
