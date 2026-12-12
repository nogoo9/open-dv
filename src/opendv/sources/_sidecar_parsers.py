"""Format parsers (CSV/TSV, XLSX, GFM Markdown) and identifier helpers for sidecar_dict."""

from __future__ import annotations

import csv
import io
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import TableProfile
from opendv.sources._zip_xml_guard import get_xlsx_read_errors, open_validated_xlsx_workbook

SidecarOrigin = Literal[
    "sidecar_csv",
    "sidecar_xlsx",
    "sidecar_md",
    "sidecar_sql",
    "sidecar_json",
    "sap_ddic",
]

_TABLE_HEADER_ALIASES: Final[frozenset[str]] = frozenset({
    "table", "table_name", "tablename", "entity", "entity_name", "object", "object_name",
    "dataset", "relname", "tabname", "view_name", "relation", "relation_name",
})
_COLUMN_HEADER_ALIASES: Final[frozenset[str]] = frozenset({
    "column", "column_name", "columnname", "field", "field_name", "fieldname", "attribute",
    "attribute_name", "col", "col_name", "variable_name", "name_of_data_element",
    "attname", "colname",
})
_DESC_HEADER_ALIASES: Final[frozenset[str]] = frozenset({
    "description", "desc", "definition", "comment", "comments", "notes", "note", "label",
    "business_definition", "meaning", "col_description", "obj_description", "pg_description",
    "column_comment", "table_comment", "remarks", "remark", "ddtext", "scrtext_l",
    "reptext", "documentation",
})
_COVER_SHEET_NAMES: Final[frozenset[str]] = frozenset({
    "cover", "toc", "contents", "table_of_contents", "readme", "overview",
    "index", "notes", "legend",
})
_GFM_SEP_RE: Final[re.Pattern[str]] = re.compile(
    r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$"
)
_MD_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^\s{0,3}#{1,6}\s+(\S.*)$")
_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(```+|~~~+)")
_PIPE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\\)\|")
_XLSX_HEADER_SCAN_ROWS: Final[int] = 15


def strip_ident_quotes(text: str) -> str:
    """Strip surrounding SQL brackets/quotes from dot-separated identifier segments."""
    parts = []
    for seg in text.strip().split("."):
        s = seg.strip()
        if len(s) >= 2 and s[0] + s[-1] in ("[]", '""', "``"):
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
    slines = [ln for ln in text.splitlines()[:10] if ln.strip()]
    if slines:
        try:
            d = csv.Sniffer().sniff("\n".join(slines), delimiters=",\t;")
            if d.delimiter in (",", "\t", ";"):
                return d.delimiter
        except csv.Error:
            pass
        best = max(("\t", ";", ","), key=slines[0].count)
        if slines[0].count(best) > 0:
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
    it, ic, idesc = roles.get("table"), roles.get("column"), roles["description"]
    acc: dict[tuple[str, str | None], tuple[str, str, str, str | None]] = {}
    for rnum, row in enumerate(raw_rows, start=1):
        desc = row[idesc].strip() if idesc < len(row) else ""
        tbl = (row[it].strip() if it is not None and it < len(row) else "") or fallback_table
        if not desc or not tbl:
            continue
        col = (row[ic].strip() if ic is not None and ic < len(row) else "") or None
        key = (norm_underscore(tbl), norm_underscore(col) if col else None)
        if key in acc:
            p_desc, p_loc, f_tbl, f_col = acc[key]
            acc[key] = (f"{p_desc} | {desc}", p_loc, f_tbl, f_col)
            warnings.append(
                f"Duplicate sidecar entry for ({tbl}, {col or '<table_desc>'}) "
                f"in {locator_prefix}; concatenated descriptions."
            )
        else:
            acc[key] = (desc, f"{locator_prefix}:row={rnum}", tbl, col)
    return [(v[2], v[3], v[0], origin, v[1]) for v in acc.values()]


def _decode_utf8_text(raw_bytes: bytes, filename: str, label: str) -> str:
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise OpenDVError(
            f"{label} sidecar '{filename}' must be UTF-8 encoded: {err}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        ) from err


def parse_csv_sidecar(
    raw_bytes: bytes,
    filename: str,
    warnings: list[str],
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse a UTF-8 CSV/TSV sidecar dictionary."""
    text = _decode_utf8_text(raw_bytes, filename, "CSV")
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

            rc: dict[tuple[int, int], Any] = getattr(ws, "_cells", {})
            rmap: dict[int, dict[int, Any]] = {}
            pcols_s: set[int] = set()
            max_c = 0
            for (ri, ci), cell in rc.items():
                if (val := getattr(cell, "value", None)) is not None:
                    rmap.setdefault(ri, {})[ci] = val
                    pcols_s.add(ci)
                    max_c = max(max_c, ci)
            if not rmap:
                continue
            prows, pcols = sorted(rmap), sorted(pcols_s)
            for mr in ws.merged_cells.ranges:
                tc = rc.get((mr.min_row, mr.min_col))
                tv = getattr(tc, "value", None) if tc is not None else None
                cend = min(mr.max_col, max_c)
                if tv is None or cend < mr.min_col:
                    continue
                lo, hi = bisect_left(pcols, mr.min_col), bisect_right(pcols, cend)
                if mc := pcols[lo:hi]:
                    for rr in prows:
                        if rr > mr.max_row:
                            break
                        if rr >= mr.min_row:
                            for cc in mc:
                                rmap[rr].setdefault(cc, tv)

            hrow, roles, scols = None, None, []
            for ri in prows:
                if ri > _XLSX_HEADER_SCAN_ROWS:
                    break
                cols_i = sorted(rmap[ri])
                if cand := _map_header_indices([str(rmap[ri][c]).strip() for c in cols_i]):
                    hrow, scols, roles = ri, cols_i, cand
                    break
            if hrow is None or roles is None:
                continue

            drows = []
            for ri in prows:
                if ri > hrow:
                    vals = ["" if rmap[ri].get(c) is None else str(rmap[ri][c]) for c in scols]
                    if any(c.strip() for c in vals):
                        drows.append(vals)
            records.extend(
                _collect_tabular_rows(
                    drows, roles, fallback_table=sheet_name, origin="sidecar_xlsx",
                    locator_prefix=f"{filename}#{sheet_name}", warnings=warnings,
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
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [
        c[1:-1].strip() if len(c) >= 2 and c[0] == "`" == c[-1] else c
        for c in (p.replace("\\|", "|").strip() for p in _PIPE_SPLIT_RE.split(s))
    ]


def parse_markdown_sidecar(
    raw_bytes: bytes,
    filename: str,
    warnings: list[str],
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse strict GFM pipe-tables outside fenced code blocks with heading fallback."""
    lines = _decode_utf8_text(raw_bytes, filename, "Markdown").splitlines()
    records: list[tuple[str, str | None, str, SidecarOrigin, str]] = []
    in_fence, f_ch, f_len, heading, i, t_idx = False, "", 0, "", 0, 0
    while i < len(lines):
        ln = lines[i]
        if fm := _FENCE_RE.match(ln):
            mk = fm.group(1)
            if not in_fence:
                in_fence, f_ch, f_len = True, mk[0], len(mk)
            elif mk[0] == f_ch and len(mk) >= f_len:
                in_fence = False
        elif not in_fence:
            if hm := _MD_HEADING_RE.match(ln):
                heading = hm.group(1).rstrip().rstrip("#").strip()
            elif "|" in ln and i + 1 < len(lines) and _GFM_SEP_RE.match(lines[i + 1].strip()):
                roles, sep = _map_header_indices(_split_gfm_row(ln)), _split_gfm_row(lines[i + 1])
                i += 2
                body: list[list[str]] = []
                while i < len(lines) and (rl := lines[i].strip()) and "|" in rl and not (
                    _FENCE_RE.match(lines[i]) or _MD_HEADING_RE.match(lines[i])
                ):
                    body.append(_split_gfm_row(rl))
                    i += 1
                if roles is not None and len(sep) >= 2:
                    t_idx += 1
                    records.extend(
                        _collect_tabular_rows(
                            body, roles, fallback_table=heading or Path(filename).stem,
                            origin="sidecar_md", locator_prefix=f"{filename}#tbl{t_idx}",
                            warnings=warnings,
                        )
                    )
                continue
        i += 1
    return records


def _extract_json_records(p: Any) -> list[dict[str, Any]]:
    if isinstance(p, list):
        return [r for r in p if isinstance(r, dict)]
    if not isinstance(p, dict):
        return []
    if isinstance(res := p.get("results"), list):
        return [
            x for it in res if isinstance(it, dict)
            for x in (it["items"] if isinstance(it.get("items"), list) else [it])
            if isinstance(x, dict)
        ]
    for k in ("items", "rows", "columns"):
        if isinstance(sub := p.get(k), list):
            return [r for r in sub if isinstance(r, dict)]
    return [p]


def _parse_json_dicts(raw_bytes: bytes, fn: str) -> list[dict[str, Any]]:
    text = _decode_utf8_text(raw_bytes, fn, "JSON").strip()
    if not text:
        return []
    if not fn.lower().endswith((".jsonl", ".ndjson")):
        try:
            return _extract_json_records(json.loads(text))
        except json.JSONDecodeError as err:
            if "\n" not in text:
                raise OpenDVError(
                    f"Invalid JSON sidecar '{fn}': {err}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ) from err
    dicts: list[dict[str, Any]] = []
    for lno, ln in enumerate(text.splitlines(), start=1):
        if s := ln.strip():
            try:
                dicts.extend(_extract_json_records(json.loads(s)))
            except json.JSONDecodeError as err:
                raise OpenDVError(
                    f"Invalid JSON at line {lno} in '{fn}': {err}",
                    error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                ) from err
    return dicts


def parse_json_sidecar(
    raw_bytes: bytes, filename: str, warnings: list[str]
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse .json or .jsonl catalog exports (Snowflake, Oracle SQLcl, Postgres JSON)."""
    if not (dicts := _parse_json_dicts(raw_bytes, filename)):
        return []
    hdrs = list(dict.fromkeys(str(k) for d in dicts for k in d))
    if (roles := _map_header_indices(hdrs)) is None:
        warnings.append(f"No recognized dictionary keys in JSON sidecar '{filename}'.")
        return []
    rows = [["" if (v := d.get(h)) is None else str(v) for h in hdrs] for d in dicts]
    return _collect_tabular_rows(
        rows, roles, fallback_table=Path(filename).stem,
        origin="sidecar_json", locator_prefix=filename, warnings=warnings,
    )


_SQL_TOK_RE: Final[re.Pattern[str]] = re.compile(
    r"--[^\n]*|/\*[\s\S]*?\*/|\$([A-Za-z_]\w*|)\$(?P<sd>[\s\S]*?)\$\1\$"
    r"|[qQ]'\[(?P<sq1>[\s\S]*?)\]'|[qQ]'\{(?P<sq2>[\s\S]*?)\}'"
    r"|[qQ]'\((?P<sq3>[\s\S]*?)\)'|[qQ]'<(?P<sq4>[\s\S]*?)>'"
    r"|[qQ]'([^\s\[{(<])(?P<sq5>[\s\S]*?)\7'|[eE]'(?P<se>(?:\\.|''|[^'\\])*)'"
    r"|[nN]?'(?P<ss>(?:''|[^'])*)'|\"(?P<idq>(?:\"\"|[^\"])*)\""
    r"|`(?P<ibt>(?:``|[^`])*)`|\[(?P<ibr>[^\]]*)\]"
    r"|(?P<wd>[A-Za-z_][A-Za-z0-9_$#]*)|(?P<dt>\.)|(?P<sm>;)|(?P<ot>\S)"
)
_E_ESC_RE: Final[re.Pattern[str]] = re.compile(r"\\(.)")
_E_ESC_MAP: Final[dict[str, str]] = {"n": "\n", "t": "\t", "r": "\r"}
_SQL_KW: Final[frozenset[str]] = frozenset({
    "COMMENT", "ON", "TABLE", "VIEW", "MATERIALIZED", "COLUMN", "IS", "NULL"
})


def parse_sql_comment_sidecar(
    raw_bytes: bytes, filename: str, warnings: list[str]
) -> list[tuple[str, str | None, str, SidecarOrigin, str]]:
    """Parse .sql COMMENT ON TABLE/VIEW/MATERIALIZED VIEW/COLUMN scripts safely."""
    out: list[tuple[str, str | None, str, SidecarOrigin, str]] = []
    stmts: list[list[tuple[str, str]]] = [[]]
    for m in _SQL_TOK_RE.finditer(_decode_utf8_text(raw_bytes, filename, "SQL")):
        if (grp := m.lastgroup) is None:
            continue
        if grp == "sm":
            if stmts[-1]:
                stmts.append([])
            continue
        val = m.group(grp)
        if grp == "ss":
            tok = ("S", val.replace("''", "'"))
        elif grp == "se":
            tok = ("S", _E_ESC_RE.sub(lambda e: _E_ESC_MAP.get(e[1], e[1]), val).replace("''", "'"))
        elif grp.startswith("s"):
            tok = ("S", val)
        elif grp in ("idq", "ibt", "ibr"):
            tok = ("I", val.replace('""', '"') if grp == "idq" else val.replace("``", "`"))
        elif grp == "wd":
            u = val.upper()
            tok = ("W", u if u in _SQL_KW else val)
        else:
            tok = ("." if grp == "dt" else "O", val)
        stmts[-1].append(tok)

    for idx, st in enumerate(stmts, start=1):
        if len(st) < 6 or st[:2] != [("W", "COMMENT"), ("W", "ON")]:
            continue
        ow = st[2][1] if st[2][0] == "W" else ""
        if ow in ("TABLE", "VIEW", "COLUMN"):
            is_col, pos = (ow == "COLUMN"), 3
        elif ow == "MATERIALIZED" and st[3] == ("W", "VIEW"):
            is_col, pos = False, 4
        else:
            continue
        parts: list[str] = []
        while pos < len(st) and st[pos][0] in ("W", "I"):
            parts.append(st[pos][1].strip())
            has_dot = pos + 1 < len(st) and st[pos + 1][0] == "."
            pos += 2 if has_dot else 1
            if not has_dot:
                break
        if not parts or pos + 2 != len(st) or st[pos] != ("W", "IS"):
            continue
        vt = st[pos + 1]
        if vt == ("W", "NULL") or vt[0] != "S" or not (desc := vt[1].strip()):
            continue
        if is_col and len(parts) < 2:
            warnings.append(f"Unqualified column target in {filename}:stmt={idx}.")
            continue
        rt, rc = (".".join(parts[:-1]), parts[-1]) if is_col else (".".join(parts), None)
        out.append((rt, rc, desc, "sidecar_sql", f"{filename}:stmt={idx}"))
    return out


__all__ = [
    "SidecarOrigin",
    "norm_squash",
    "norm_underscore",
    "parse_csv_sidecar",
    "parse_json_sidecar",
    "parse_markdown_sidecar",
    "parse_sql_comment_sidecar",
    "parse_xlsx_sidecar",
    "strip_ident_quotes",
]
