"""Catalog description extraction (UC, DuckDB, SQLite DDL `--`, Parquet KV) & bundle builder."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from opendv.grounding.kernel.pii_core import sanitize_untrusted_text_with_count
from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.json_hasher import sha256_jcs

if TYPE_CHECKING:
    from opendv.sources._extractors_files import RawTableData

_TABLE_COMMENT_KEYS: Final[tuple[str, ...]] = (
    "comment",
    "description",
    "table_comment",
    "table.comment",
    "doc",
)
_FIELD_COMMENT_KEYS: Final[tuple[str, ...]] = (
    "comment",
    "description",
    "doc",
    "summary",
    "label",
    "parquet.field.comment",
    "hive.comment",
)
_IGNORED_PARQUET_META_KEYS: Final[frozenset[str]] = frozenset(
    {"arrow:schema", "pandas", "huggingface", "iceberg.schema"}
)
_SQLITE_TABLE_CONSTRAINT_KEYWORDS: Final[frozenset[str]] = frozenset(
    {"CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN"}
)


def _unquote_sql_ident(token: str) -> str:
    s = token.strip()
    if len(s) >= 2:
        if s[0] == "[" and s[-1] == "]":
            return s[1:-1]
        if s[0] == '"' and s[-1] == '"':
            return s[1:-1].replace('""', '"')
        if s[0] == "`" and s[-1] == "`":
            return s[1:-1].replace("``", "`")
    return s


def _tokenize_sqlite_ddl(ddl_sql: str) -> list[tuple[str, str, int]]:
    """Pure-stdlib quote- and comment-aware lexer for SQLite DDL."""
    tokens: list[tuple[str, str, int]] = []
    n = len(ddl_sql)
    i = 0
    line = 1
    while i < n:
        ch = ddl_sql[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and ddl_sql[i + 1] == "-":
            start = i + 2
            nl = ddl_sql.find("\n", start)
            end = n if nl == -1 else nl
            text = ddl_sql[start:end].strip()
            if text:
                tokens.append(("COMMENT", text, line))
            i = end
            continue
        if ch == "/" and i + 1 < n and ddl_sql[i + 1] == "*":
            end = ddl_sql.find("*/", i + 2)
            if end == -1:
                line += ddl_sql[i:].count("\n")
                break
            line += ddl_sql[i : end + 2].count("\n")
            i = end + 2
            continue
        if ch == "'":
            j = i + 1
            while j < n:
                if ddl_sql[j] == "\n":
                    line += 1
                if ddl_sql[j] == "'":
                    if j + 1 < n and ddl_sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            tokens.append(("STR", ddl_sql[i:j], line))
            i = j
            continue
        if ch in ('"', "`"):
            quote = ch
            j = i + 1
            while j < n:
                if ddl_sql[j] == "\n":
                    line += 1
                if ddl_sql[j] == quote:
                    if j + 1 < n and ddl_sql[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            tokens.append(("IDENT", ddl_sql[i:j], line))
            i = j
            continue
        if ch == "[":
            end = ddl_sql.find("]", i + 1)
            j = n if end == -1 else end + 1
            line += ddl_sql[i:j].count("\n")
            tokens.append(("IDENT", ddl_sql[i:j], line))
            i = j
            continue
        if ch in ("(", ")", ",", ";"):
            tokens.append(("PUNCT", ch, line))
            i += 1
            continue
        if ch.isalnum() or ch in ("_", "$"):
            j = i + 1
            while j < n and (ddl_sql[j].isalnum() or ddl_sql[j] in ("_", "$")):
                j += 1
            tokens.append(("WORD", ddl_sql[i:j], line))
            i = j
            continue
        i += 1
    return tokens


def extract_sqlite_ddl_comments(
    ddl_sql: str,
    table_name: str,
    col_names: Sequence[str],
) -> tuple[str | None, dict[str, str]]:
    """Extract table-level and per-column `--` trailing comments from SQLite DDL."""
    _ = table_name
    if not ddl_sql or "--" not in ddl_sql:
        return None, {}

    exact_cols = set(col_names)
    fold_cols: dict[str, str] = {}
    for cn in col_names:
        fold_cols.setdefault(cn.casefold(), cn)

    tokens = _tokenize_sqlite_ddl(ddl_sql)
    header_comments: list[str] = []
    clauses: list[tuple[list[tuple[str, str, int]], list[str]]] = []
    cur_tokens: list[tuple[str, str, int]] = []
    cur_comments: list[str] = []

    depth = 0
    open_paren_line: int | None = None
    last_comma_line: int | None = None
    last_closed_clause_idx: int | None = None

    for kind, val, ln in tokens:
        if kind == "PUNCT" and val == "(":
            depth += 1
            if depth == 1:
                open_paren_line = ln
            else:
                cur_tokens.append((kind, val, ln))
            continue
        if kind == "PUNCT" and val == ")":
            if depth == 1:
                if cur_tokens or cur_comments:
                    clauses.append((cur_tokens, cur_comments))
                    cur_tokens, cur_comments = [], []
                depth = 0
                last_closed_clause_idx = None
                last_comma_line = None
            elif depth > 1:
                depth -= 1
                cur_tokens.append((kind, val, ln))
            continue
        if depth == 0:
            if kind == "COMMENT":
                header_comments.append(val)
            continue
        if depth == 1 and kind == "PUNCT" and val == ",":
            clauses.append((cur_tokens, cur_comments))
            last_closed_clause_idx = len(clauses) - 1
            last_comma_line = ln
            cur_tokens, cur_comments = [], []
            continue
        if kind == "COMMENT":
            if (
                depth == 1
                and open_paren_line is not None
                and ln == open_paren_line
                and not cur_tokens
            ):
                header_comments.append(val)
            elif (
                depth == 1
                and last_comma_line is not None
                and ln == last_comma_line
                and not cur_tokens
                and last_closed_clause_idx is not None
            ):
                clauses[last_closed_clause_idx][1].append(val)
            else:
                cur_comments.append(val)
            continue
        cur_tokens.append((kind, val, ln))

    table_comment = " ".join(header_comments).strip() or None
    col_comments: dict[str, str] = {}
    for c_toks, c_comms in clauses:
        if not c_toks or not c_comms:
            continue
        first_kind, first_val, _ = c_toks[0]
        if first_kind not in ("WORD", "IDENT"):
            continue
        if first_kind == "WORD" and first_val.upper() in _SQLITE_TABLE_CONSTRAINT_KEYWORDS:
            continue
        ident = _unquote_sql_ident(first_val)
        matched = ident if ident in exact_cols else fold_cols.get(ident.casefold())
        if matched is None:
            continue
        joined = " ".join(c_comms).strip()
        if joined:
            existing = col_comments.get(matched)
            col_comments[matched] = f"{existing} {joined}" if existing else joined
    return table_comment, col_comments


def extract_duckdb_comments(
    conn: Any,
) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """Extract non-internal table, view, and column comments from a DuckDB connection."""
    import duckdb

    table_comments: dict[str, str] = {}
    col_comments: dict[tuple[str, str], str] = {}
    for sql in (
        "SELECT table_name, comment FROM duckdb_tables() "
        "WHERE schema_name = 'main' AND NOT internal AND comment IS NOT NULL",
        "SELECT view_name, comment FROM duckdb_views() "
        "WHERE schema_name = 'main' AND NOT internal AND comment IS NOT NULL",
    ):
        try:
            for tbl_name, comment in conn.execute(sql).fetchall():
                text = str(comment or "").strip()
                if text:
                    table_comments[str(tbl_name)] = text
        except duckdb.Error:
            continue

    try:
        rows = conn.execute(
            "SELECT table_name, column_name, comment FROM duckdb_columns() "
            "WHERE schema_name = 'main' AND NOT internal AND comment IS NOT NULL"
        ).fetchall()
        for tbl_name, col_name, comment in rows:
            text = str(comment or "").strip()
            if text:
                col_comments[(str(tbl_name), str(col_name))] = text
    except duckdb.Error:
        pass
    return table_comments, col_comments


def _decode_meta_map(raw_meta: Any) -> dict[str, str]:
    if not raw_meta:
        return {}
    out: dict[str, str] = {}
    for raw_k, raw_v in raw_meta.items():
        key = raw_k.decode("utf-8", errors="replace") if isinstance(raw_k, bytes) else str(raw_k)
        low = key.strip().lower()
        if low in _IGNORED_PARQUET_META_KEYS or low.startswith("delta."):
            continue
        val = raw_v.decode("utf-8", errors="replace") if isinstance(raw_v, bytes) else str(raw_v)
        out[key] = val
    return out


def _pick_comment(meta_map: dict[str, str], keys: tuple[str, ...]) -> str | None:
    lower_lookup = {k.strip().lower(): v for k, v in meta_map.items()}
    for key in keys:
        val = lower_lookup.get(key)
        if val is not None and val.strip():
            return val.strip()
    return None


def extract_parquet_comments(
    path: Path,
    col_names: Sequence[str],
) -> tuple[str | None, dict[str, str]]:
    """Extract Arrow/Spark KV table and column comments from a Parquet file."""
    import pyarrow.lib as pa_lib
    import pyarrow.parquet as pq

    try:
        schema = pq.ParquetFile(path).schema_arrow
    except (OSError, pa_lib.ArrowInvalid, pa_lib.ArrowException, ValueError):
        return None, {}

    raw_schema_meta = schema.metadata or {}
    schema_meta = _decode_meta_map(raw_schema_meta)
    table_comment = _pick_comment(schema_meta, _TABLE_COMMENT_KEYS)

    exact_cols = set(col_names)
    fold_cols: dict[str, str] = {}
    for cn in col_names:
        fold_cols.setdefault(cn.casefold(), cn)

    col_comments: dict[str, str] = {}
    spark_raw = schema_meta.get("org.apache.spark.sql.parquet.row.metadata")
    if spark_raw:
        try:
            spark_obj = json.loads(spark_raw)
        except ValueError:
            spark_obj = None
        if isinstance(spark_obj, dict):
            for fld in spark_obj.get("fields", ()):
                if not isinstance(fld, dict):
                    continue
                fname = str(fld.get("name") or "")
                matched = fname if fname in exact_cols else fold_cols.get(fname.casefold())
                if matched is None:
                    continue
                fmeta = fld.get("metadata")
                if isinstance(fmeta, dict):
                    txt = _pick_comment(
                        {str(k): str(v) for k, v in fmeta.items()}, ("comment", "description")
                    )
                    if txt:
                        col_comments[matched] = txt

    for field in schema:
        fname = str(field.name)
        matched = fname if fname in exact_cols else fold_cols.get(fname.casefold())
        if matched is None:
            continue
        fmeta_map = _decode_meta_map(field.metadata)
        txt = _pick_comment(fmeta_map, _FIELD_COMMENT_KEYS)
        if txt:
            col_comments[matched] = txt

    return table_comment, col_comments


def build_catalog_description_bundle(
    source_id: str,
    raw_tables: Sequence[RawTableData],
) -> CatalogDescriptionBundle:
    """Sanitize extracted catalog comments into a deterministic CatalogDescriptionBundle."""
    entries: list[RawDescriptionEntry] = []
    for rt in raw_tables:
        table_id = f"{source_id}:{rt.table_name}"
        if rt.table_comment:
            cleaned, stripped = sanitize_untrusted_text_with_count(
                rt.table_comment,
                col_name=None,
                max_len=1024,
                context=f"Catalog table {rt.table_name}",
            )
            if cleaned:
                entries.append(
                    RawDescriptionEntry(
                        source_id=source_id,
                        table_id=table_id,
                        column_name=None,
                        raw_text=cleaned,
                        origin="catalog_comment",
                        origin_locator=f"catalog:{rt.table_name}",
                        pii_spans_stripped=stripped,
                    )
                )
        for rc in rt.columns:
            if not rc.col_comment:
                continue
            cleaned, stripped = sanitize_untrusted_text_with_count(
                rc.col_comment,
                col_name=rc.col_name,
                max_len=512,
                context=f"Catalog column {rt.table_name}.{rc.col_name}",
            )
            if cleaned:
                entries.append(
                    RawDescriptionEntry(
                        source_id=source_id,
                        table_id=table_id,
                        column_name=rc.col_name,
                        raw_text=cleaned,
                        origin="catalog_comment",
                        origin_locator=f"catalog:{rt.table_name}.{rc.col_name}",
                        pii_spans_stripped=stripped,
                    )
                )

    entries.sort(key=lambda e: (e.table_id, e.column_name or "", e.origin, e.origin_locator))
    bundle_sha = sha256_jcs([e.model_dump(mode="json") for e in entries])
    return CatalogDescriptionBundle(
        schema_version=1,
        bundle_sha256=bundle_sha,
        entries=entries,
        sidecar_report=None,
    )


__all__ = [
    "build_catalog_description_bundle",
    "extract_duckdb_comments",
    "extract_parquet_comments",
    "extract_sqlite_ddl_comments",
]
