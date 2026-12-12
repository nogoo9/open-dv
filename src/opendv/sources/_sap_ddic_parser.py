"""Zero-driver relational SAP DDIC sidecar parser (DD02T, DD03L, DD04T, DD07T, DD08L, DD05S).

Joins offline CSV/TSV/JSON/XLSX SAP Data Dictionary extracts to synthesize column labels,
fixed domain enum values, composite check-table FKs, and TableProfile PK/FK backfill.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import TableProfile
from opendv.sources._sidecar_parsers import (
    SidecarOrigin,
    _decode_utf8_text,
    _detect_csv_delimiter,
    _parse_json_dicts,
)
from opendv.sources._zip_xml_guard import (
    get_xlsx_read_errors,
    open_validated_xlsx_workbook,
    validate_xlsx_source,
)

SapSidecarInput = str | Path | tuple[str, bytes]

SAP_DDIC_TABLE_NAMES: Final[frozenset[str]] = frozenset(
    {"dd02t", "dd03l", "dd03m", "dd04t", "dd07t", "dd08l", "dd05s"}
)
_LANG_RANK: Final[dict[str, int]] = {"E": 0, "EN": 1, "D": 2, "DE": 3}
_RankKey = tuple[int, int, str, int]


@dataclass(frozen=True)
class SapForeignKeySpec:
    """Ordered composite or single-column check-table FK extracted from DD05S/DD08L/DD03L."""

    table_name: str
    left_cols: tuple[str, ...]
    check_table: str
    right_cols: tuple[str, ...]
    cardinality: str | None = None


@dataclass(frozen=True)
class SapDdicParseResult:
    """Combined records, domain enums, composite check-table FKs, and PK fields from SAP DDIC."""

    records: list[tuple[str, str | None, str, SidecarOrigin, str]]
    domain_enums: dict[tuple[str, str], dict[str, str]]
    foreign_keys: list[SapForeignKeySpec]
    key_fields: dict[str, list[str]]


def _u(row: dict[str, str], key: str) -> str:
    return row.get(key, "").strip().upper()


def _s(row: dict[str, str], key: str) -> str:
    return row.get(key, "").strip()


def _stem_matches_sap(name: str) -> str | None:
    stem = Path(name).stem.strip().lower()
    if stem in SAP_DDIC_TABLE_NAMES:
        return stem.upper()
    for t in SAP_DDIC_TABLE_NAMES:
        if stem.startswith((f"{t}_", f"{t}-")):
            return t.upper()
    return None


def _classify_sap_headers(cols: set[str], hint: str = "") -> str | None:
    if not cols:
        return None
    if {"tabname", "fieldname", "checktable", "checkfield", "forkey"} <= cols:
        return "DD05S"
    if {"tabname", "fieldname", "checktable"} <= cols and not ({"rollname", "forkey"} & cols):
        return "DD08L"
    if {"tabname", "fieldname"} <= cols and (
        {"rollname", "domname", "keyflag", "checktable", "position"} & cols
    ):
        return "DD03M" if {"ddtext", "scrtext_l", "reptext"} & cols else "DD03L"
    if {"tabname", "ddtext"} <= cols and not ({"fieldname", "rollname", "domvalue_l"} & cols):
        return "DD02T"
    if "rollname" in cols and "fieldname" not in cols and (
        {"ddtext", "scrtext_l", "scrtext_m", "reptext"} & cols
    ):
        return "DD04T"
    if {"domname", "domvalue_l", "ddtext"} <= cols:
        return "DD07T"
    return _stem_matches_sap(hint)


def _grid_to_dicts(hdrs: list[str], rows: list[list[str]]) -> list[dict[str, str]]:
    return [
        {hdrs[i]: (r[i] if i < len(r) else "") for i in range(len(hdrs)) if hdrs[i]}
        for r in rows
        if any(r)
    ]


def _iter_tables_from_bytes(
    filename: str, raw_bytes: bytes, ext: str
) -> list[tuple[str, list[dict[str, str]], str]]:
    out: list[tuple[str, list[dict[str, str]], str]] = []
    if ext in (".csv", ".tsv"):
        text = _decode_utf8_text(raw_bytes, filename, "SAP DDIC")
        delim = _detect_csv_delimiter(text, filename)
        raw_rows = [
            [str(c).strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)
        ]
        if raw_rows:
            hdrs = [h.upper() for h in raw_rows[0]]
            if tbl_kind := _classify_sap_headers({h.lower() for h in hdrs if h}, filename):
                out.append((tbl_kind, _grid_to_dicts(hdrs, raw_rows[1:]), filename))
        return out

    if ext in (".json", ".jsonl", ".ndjson"):
        try:
            dicts = _parse_json_dicts(raw_bytes, filename)
        except OpenDVError:
            return out
        hdrs_set = {str(k).strip().lower() for d in dicts for k in d}
        if tbl_kind := _classify_sap_headers(hdrs_set, filename):
            norm = [
                {
                    str(k).strip().upper(): ("" if v is None else str(v).strip())
                    for k, v in d.items()
                }
                for d in dicts
            ]
            out.append((tbl_kind, norm, filename))
        return out

    if ext in (".xlsx", ".xlsm"):
        wb: Any = None
        try:
            wb = open_validated_xlsx_workbook(raw_bytes, filename=filename, read_only=False)
            for sname in wb.sheetnames:
                vals = [
                    r
                    for row in wb[sname].iter_rows(values_only=True)
                    if any(r := ["" if v is None else str(v).strip() for v in row])
                ]
                for idx, row in enumerate(vals[:15]):
                    if tbl_kind := _classify_sap_headers({c.lower() for c in row if c}, sname):
                        hdrs = [h.upper() for h in vals[idx]]
                        out.append(
                            (tbl_kind, _grid_to_dicts(hdrs, vals[idx + 1 :]), f"{filename}#{sname}")
                        )
                        break
        except OpenDVError:
            raise
        except get_xlsx_read_errors() as err:
            raise OpenDVError(
                f"Failed to read SAP DDIC Excel file '{filename}': {err}",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            ) from err
        finally:
            if wb is not None:
                wb.close()
    return out


def is_sap_ddic_input(filename: str, raw_bytes: bytes, ext: str | None = None) -> bool:
    """Return True if filename stem or header signatures identify an SAP DDIC table dump."""
    if _stem_matches_sap(filename) is not None:
        return True
    eff_ext = (ext if ext is not None else Path(filename).suffix).lower()
    if eff_ext not in (".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xlsx", ".xlsm"):
        return False
    return bool(_iter_tables_from_bytes(filename, raw_bytes, eff_ext))


def _load_input(item: SapSidecarInput) -> tuple[str, bytes, str]:
    if isinstance(item, tuple):
        return item[0], bytes(item[1]), Path(item[0]).suffix.lower()
    raw_str = str(item).strip()
    if not raw_str:
        raise OpenDVError(
            "SAP DDIC sidecar path cannot be empty", error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT
        )
    path = Path(raw_str).resolve()
    if not path.is_file():
        raise OpenDVError(
            f"SAP DDIC sidecar file not found: {path}", error_code=ErrorCode.SOURCE_BINARY_ABSENT
        )
    ext = path.suffix.lower()
    payload = (
        validate_xlsx_source(path, filename=path.name)
        if ext in (".xlsx", ".xlsm")
        else path.read_bytes()
    )
    return path.name, payload, ext


def _lang_rank(row: dict[str, str], row_idx: int) -> _RankKey:
    as4 = _u(row, "AS4LOCAL")
    lang = _u(row, "DDLANGUAGE") or _u(row, "SPRAS")
    return (0 if (not as4 or as4 == "A") else 1, _LANG_RANK.get(lang, 99), lang, row_idx)


def _pos_key(val: str) -> tuple[int, str]:
    s = val.strip()
    return (int(s), s) if s.isdigit() else (999999, s)


def _normalize_inputs(
    inputs: Sequence[SapSidecarInput] | SapSidecarInput,
) -> list[SapSidecarInput]:
    if isinstance(inputs, (str, Path)):
        return [inputs]
    if (
        isinstance(inputs, tuple)
        and len(inputs) == 2
        and isinstance(inputs[0], str)
        and isinstance(inputs[1], (bytes, bytearray))
    ):
        return [(inputs[0], bytes(inputs[1]))]
    return list(cast(Sequence[SapSidecarInput], inputs))


def parse_sap_ddic_sidecars(
    inputs: Sequence[SapSidecarInput] | SapSidecarInput,
    warnings: list[str] | None = None,
) -> SapDdicParseResult:
    """Relationally join SAP DD02T/DD03L/DD04T/DD07T/DD08L/DD05S extracts into raw records."""
    warn_list = warnings if warnings is not None else []
    items = _normalize_inputs(inputs)

    by_kind: dict[str, list[tuple[dict[str, str], str, int]]] = defaultdict(list)
    for item in items:
        fname, payload, ext = _load_input(item)
        for tbl_kind, rows, loc in _iter_tables_from_bytes(fname, payload, ext):
            for idx, row in enumerate(rows, start=1):
                by_kind[tbl_kind].append((row, loc, idx))

    def _put_best(
        dest: dict[Any, Any], key: Any, row: dict[str, str], idx: int, payload: Any
    ) -> None:
        rk = _lang_rank(row, idx)
        if key not in dest or rk < dest[key][0]:
            dest[key] = (rk, *payload)

    dd02t: dict[str, tuple[_RankKey, str, str, int]] = {}
    for row, loc, idx in by_kind.get("DD02T", ()):
        if (tab := _u(row, "TABNAME")) and (txt := _s(row, "DDTEXT")):
            _put_best(dd02t, tab, row, idx, (txt, loc, idx))

    dd04t: dict[str, tuple[_RankKey, dict[str, str]]] = {}
    for row, _, idx in by_kind.get("DD04T", ()):
        if (roll := _u(row, "ROLLNAME")) and any(
            _s(row, k) for k in ("DDTEXT", "SCRTEXT_L", "SCRTEXT_M", "REPTEXT")
        ):
            _put_best(dd04t, roll, row, idx, (row,))

    dd07t_raw: dict[tuple[str, str], tuple[_RankKey, tuple[int, str], str]] = {}
    for row, _, idx in by_kind.get("DD07T", ()):
        if (dom := _u(row, "DOMNAME")) and (val := _s(row, "DOMVALUE_L")) and (
            txt := _s(row, "DDTEXT")
        ):
            _put_best(dd07t_raw, (dom, val), row, idx, (_pos_key(_s(row, "VALPOS")), txt))

    dom_buckets: dict[str, list[tuple[tuple[int, str], str, str]]] = defaultdict(list)
    for (dom, val), (_, vp, txt) in dd07t_raw.items():
        dom_buckets[dom].append((vp, val, txt))
    dd07t_dom = {
        dom: {val: txt for _, val, txt in sorted(items_7, key=lambda x: (x[0], x[1]))}
        for dom, items_7 in dom_buckets.items()
    }

    dd03_best: dict[tuple[str, str], tuple[_RankKey, dict[str, str], str, int]] = {}
    for tbl_k in ("DD03L", "DD03M"):
        for row, loc, idx in by_kind.get(tbl_k, ()):
            tab, fld = _u(row, "TABNAME"), _u(row, "FIELDNAME")
            if tab and fld and not fld.startswith("."):
                _put_best(dd03_best, (tab, fld), row, idx, (row, loc, idx))

    fields_by_tab: dict[str, list[tuple[tuple[int, str], int, str, dict[str, str], str]]] = (
        defaultdict(list)
    )
    for (tab, fld), (_, row, loc, idx) in dd03_best.items():
        fields_by_tab[tab].append((_pos_key(_s(row, "POSITION")), idx, fld, row, loc))

    key_fields: dict[str, list[str]] = {}
    for tab, flist in fields_by_tab.items():
        flist.sort(key=lambda item: (item[0], item[1], item[2]))
        if pks := [fld for _, _, fld, row, _ in flist if _u(row, "KEYFLAG") == "X"]:
            key_fields[tab] = pks

    dd08l: dict[tuple[str, str, str], tuple[_RankKey, str | None]] = {}
    for row, _, idx in by_kind.get("DD08L", ()):
        tab, fld, chk = _u(row, "TABNAME"), _u(row, "FIELDNAME"), _u(row, "CHECKTABLE")
        if tab and fld and chk and chk != "*":
            cl, cr = _u(row, "CARDLEFT"), _u(row, "CARD")
            card = f"{cl}:{cr}" if (cl and cr) else (cl or cr or None)
            _put_best(dd08l, (tab, fld, chk), row, idx, (card,))

    dd05s: dict[tuple[str, str, str], list[tuple[tuple[int, str], int, str, str]]] = defaultdict(
        list
    )
    for row, _, idx in by_kind.get("DD05S", ()):
        tab, fld, chk = _u(row, "TABNAME"), _u(row, "FIELDNAME"), _u(row, "CHECKTABLE")
        if tab and fld and chk and chk != "*":
            fk_col = _u(row, "FORKEY") or fld
            chk_col = _u(row, "CHECKFIELD") or fld
            dd05s[(tab, fld, chk)].append((_pos_key(_s(row, "PRIMPOS")), idx, fk_col, chk_col))

    foreign_keys: list[SapForeignKeySpec] = []
    fk_by_fld: dict[tuple[str, str], list[SapForeignKeySpec]] = defaultdict(list)
    seen_sigs: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()
    covered: set[tuple[str, str, str]] = set()

    def _add_fk(tab: str, fld: str, spec: SapForeignKeySpec) -> None:
        sig = (spec.table_name, spec.left_cols, spec.check_table, spec.right_cols)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            foreign_keys.append(spec)
        if spec not in fk_by_fld[(tab, fld)]:
            fk_by_fld[(tab, fld)].append(spec)
        covered.add((tab, fld, spec.check_table))

    for key in sorted(dd05s):
        items_5 = sorted(dd05s[key], key=lambda x: (x[0], x[1]))
        _add_fk(
            key[0],
            key[1],
            SapForeignKeySpec(
                key[0],
                tuple(x[2] for x in items_5),
                key[2],
                tuple(x[3] for x in items_5),
                dd08l[key][1] if key in dd08l else None,
            ),
        )

    for key in sorted(dd08l):
        if key not in covered:
            _add_fk(
                key[0],
                key[1],
                SapForeignKeySpec(key[0], (key[1],), key[2], (key[1],), dd08l[key][1]),
            )

    for tab in sorted(fields_by_tab):
        for _, _, fld, row, _ in fields_by_tab[tab]:
            chk = _u(row, "CHECKTABLE")
            if chk and chk != "*" and (tab, fld, chk) not in covered:
                _add_fk(tab, fld, SapForeignKeySpec(tab, (fld,), chk, (fld,)))

    records: list[tuple[str, str | None, str, SidecarOrigin, str]] = [
        (tab, None, dd02t[tab][1], "sap_ddic", f"{dd02t[tab][2]}:row={dd02t[tab][3]}")
        for tab in sorted(dd02t)
    ]
    domain_enums: dict[tuple[str, str], dict[str, str]] = {}

    for tab in sorted(fields_by_tab):
        for _, idx, fld, row, loc in fields_by_tab[tab]:
            roll, dom = _u(row, "ROLLNAME"), _u(row, "DOMNAME")
            src = dd04t[roll][1] if roll in dd04t else row
            scr_l, ddt = _s(src, "SCRTEXT_L"), _s(src, "DDTEXT")
            if scr_l and ddt:
                base = f"{scr_l}: {ddt}" if scr_l.casefold() != ddt.casefold() else ddt
            else:
                base = ddt or scr_l or _s(src, "SCRTEXT_M") or _s(src, "REPTEXT")
            base = base or _s(row, "DDTEXT") or roll or fld

            parts: list[str] = [base] if base else []
            if enum_map := (dd07t_dom.get(dom) or dd07t_dom.get(roll)):
                domain_enums[(tab, fld)] = dict(enum_map)
                pairs: list[str] = []
                cur_len = len(base) + 12
                for k_val, v_txt in list(enum_map.items())[:12]:
                    seg = f"{k_val}={v_txt}"
                    if pairs and cur_len + len(seg) + 2 > 440:
                        break
                    pairs.append(seg)
                    cur_len += len(seg) + 2
                if pairs:
                    parts.append(f"[Values: {', '.join(pairs)}]")

            for fk in fk_by_fld.get((tab, fld), ()):
                parts.append(f"[SAP FK -> {fk.check_table}({', '.join(fk.right_cols)})]")
            if desc := " ".join(parts).strip():
                records.append((tab, fld, desc, "sap_ddic", f"{loc}:row={idx}"))

    if not records and items:
        warn_list.append("No SAP DDIC descriptions synthesized from provided inputs.")
    return SapDdicParseResult(
        records=records, domain_enums=domain_enums, foreign_keys=foreign_keys, key_fields=key_fields
    )


def enrich_tables_with_sap_ddic(
    tables: Sequence[TableProfile],
    sap_result: SapDdicParseResult,
) -> list[TableProfile]:
    """Backfill missing is_pk/pk_ord (KEYFLAG='X') and single-column fk_ref on TableProfiles."""
    tbl_name_map = {t.table_name.rsplit(".", 1)[-1].strip().upper(): t.table_name for t in tables}
    single_fks = {
        (fk.table_name.upper(), fk.left_cols[0].upper()): (
            f"{tbl_name_map.get(fk.check_table.upper(), fk.check_table)}.{fk.right_cols[0]}"
        )
        for fk in sap_result.foreign_keys
        if len(fk.left_cols) == 1 and len(fk.right_cols) == 1
    }

    enriched: list[TableProfile] = []
    for tbl in tables:
        tkey = tbl.table_name.rsplit(".", 1)[-1].strip().upper()
        has_pks = any(c.is_pk for c in tbl.columns)
        pk_ord = {k.upper(): i for i, k in enumerate(sap_result.key_fields.get(tkey, ()), start=1)}
        new_cols, changed = [], False
        for col in tbl.columns:
            ckey = col.col_name.strip().upper()
            upd: dict[str, Any] = {}
            if not has_pks and ckey in pk_ord:
                upd["is_pk"], upd["pk_ord"] = True, pk_ord[ckey]
            if col.fk_ref is None and (tkey, ckey) in single_fks:
                upd["fk_ref"] = single_fks[(tkey, ckey)]
            if upd:
                changed = True
                new_cols.append(col.model_copy(update=upd))
            else:
                new_cols.append(col)
        enriched.append(tbl.model_copy(update={"columns": new_cols}) if changed else tbl)
    return enriched


__all__ = [
    "SAP_DDIC_TABLE_NAMES",
    "SapDdicParseResult",
    "SapForeignKeySpec",
    "SapSidecarInput",
    "enrich_tables_with_sap_ddic",
    "is_sap_ddic_input",
    "parse_sap_ddic_sidecars",
]
