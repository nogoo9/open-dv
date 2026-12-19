"""Structured extraction dispatcher & Databricks UC extractor for opendv.sources."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.sources import SourceKind
from opendv.sources._extractors_files import (
    RawColumnData,
    RawTableData,
    extract_duckdb_or_tabular_file,
    extract_sqlite,
    extract_xlsx,
    filter_table_names,
)
from opendv.sources._extractors_uc import (
    DatabricksUcHeaders,
    execute_uc_query,
    extract_databricks_uc_single_table,
)

_SYSTEM_SCHEMAS: frozenset[str] = frozenset({"information_schema", "sys", "system"})


class DatabricksConnFactory(Protocol):
    """Callable contract for Databricks SQL connection factories."""

    def __call__(
        self,
        *,
        host: str,
        http_path: str,
        access_token: str | None = None,
        secret_refs: Sequence[str] = (),
        options: Mapping[str, Any] | None = None,
    ) -> Any: ...


def _fetch_uc_column_tags(
    cur: Any,
    *,
    catalog: str,
    schema: str,
    default_table: str | None,
    deadline: float | None,
) -> dict[str, set[str]]:
    pii_by_tbl: dict[str, set[str]] = defaultdict(set)
    try:
        tag_rows = execute_uc_query(
            cur,
            f"SELECT table_name, column_name, tag_name, tag_value "
            f"FROM `{catalog}`.information_schema.column_tags "
            f"WHERE catalog_name = '{catalog}' AND schema_name = '{schema}'",
            deadline=deadline,
            fetch_mode="all",
        )
        for row in tag_rows or ():
            if len(row) >= 4:
                t_tbl, c_n, t_n, t_v = str(row[0]), str(row[1]), str(row[2]), str(row[3])
            elif len(row) == 3 and default_table is not None:
                t_tbl, c_n, t_n, t_v = default_table, str(row[0]), str(row[1]), str(row[2])
            else:
                continue
            if t_n.lower() == "pii" and t_v.lower() == "true":
                pii_by_tbl[t_tbl].add(c_n)
    except OpenDVError:
        raise
    except Exception as exc:  # noqa: BLE001
        _ = exc
    return pii_by_tbl


def _fetch_uc_constraints(
    cur: Any,
    *,
    catalog: str,
    schema: str,
    deadline: float | None,
) -> tuple[
    dict[str, dict[str, int]],
    dict[str, dict[str, str]],
    dict[str, list[tuple[tuple[str, ...], str, tuple[str, ...]]]],
]:
    pk_ords_by_tbl: dict[str, dict[str, int]] = defaultdict(dict)
    fk_by_tbl_col: dict[str, dict[str, str]] = defaultdict(dict)
    comp_fks_by_tbl: dict[str, list[tuple[tuple[str, ...], str, tuple[str, ...]]]] = defaultdict(
        list
    )
    try:
        rows = execute_uc_query(
            cur,
            f"SELECT tc.table_name, tc.constraint_name, tc.constraint_type, "
            f"kcu.column_name, kcu.ordinal_position, r_kcu.table_name, r_kcu.column_name "
            f"FROM `{catalog}`.information_schema.table_constraints tc "
            f"JOIN `{catalog}`.information_schema.key_column_usage kcu "
            f"ON tc.constraint_catalog = kcu.constraint_catalog "
            f"AND tc.constraint_schema = kcu.constraint_schema "
            f"AND tc.constraint_name = kcu.constraint_name "
            f"AND tc.table_name = kcu.table_name "
            f"LEFT JOIN `{catalog}`.information_schema.referential_constraints rc "
            f"ON tc.constraint_catalog = rc.constraint_catalog "
            f"AND tc.constraint_schema = rc.constraint_schema "
            f"AND tc.constraint_name = rc.constraint_name "
            f"LEFT JOIN `{catalog}`.information_schema.key_column_usage r_kcu "
            f"ON rc.unique_constraint_catalog = r_kcu.constraint_catalog "
            f"AND rc.unique_constraint_schema = r_kcu.constraint_schema "
            f"AND rc.unique_constraint_name = r_kcu.constraint_name "
            f"AND kcu.ordinal_position = r_kcu.ordinal_position "
            f"WHERE tc.table_catalog = '{catalog}' AND tc.table_schema = '{schema}' "
            f"AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY') "
            f"ORDER BY tc.table_name, tc.constraint_name, kcu.ordinal_position",
            deadline=deadline,
            fetch_mode="all",
        )
        fk_groups: dict[tuple[str, str], list[tuple[int, str, str, str]]] = defaultdict(list)
        pk_groups: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
        for row in rows or ():
            if len(row) < 4:
                continue
            t_name = str(row[0])
            c_name = str(row[1])
            c_type = str(row[2] or "").upper()
            col_name = str(row[3])
            ord_pos = int(row[4]) if len(row) > 4 and row[4] is not None else 0
            if c_type == "PRIMARY KEY":
                pk_groups[(t_name, c_name)].append((ord_pos, col_name))
            elif c_type == "FOREIGN KEY" and len(row) >= 6 and row[5]:
                ref_tbl = str(row[5])
                ref_col = str(row[6]) if len(row) > 6 and row[6] else col_name
                fk_groups[(t_name, c_name)].append((ord_pos, col_name, ref_tbl, ref_col))

        for (t_name, _), pk_items in pk_groups.items():
            ordered = sorted(pk_items, key=lambda item: (item[0] or 999, item[1]))
            for idx, (ord_pos, col_name) in enumerate(ordered, start=1):
                pk_ords_by_tbl[t_name][col_name] = ord_pos if ord_pos > 0 else idx

        for (t_name, _), fk_items in fk_groups.items():
            ordered_fk = sorted(fk_items, key=lambda item: (item[0] or 999, item[1]))
            for _, col_name, ref_tbl, ref_col in ordered_fk:
                fk_by_tbl_col[t_name][col_name] = f"{ref_tbl}.{ref_col}"
            if len(ordered_fk) >= 2:
                comp_fks_by_tbl[t_name].append(
                    (
                        tuple(item[1] for item in ordered_fk),
                        ordered_fk[0][2],
                        tuple(item[3] for item in ordered_fk),
                    )
                )
    except OpenDVError:
        raise
    except Exception as exc:  # noqa: BLE001
        _ = exc
    return pk_ords_by_tbl, fk_by_tbl_col, comp_fks_by_tbl


def fetch_databricks_uc_headers(
    *,
    uri_or_path: str = "",
    options: Mapping[str, Any],
    access_token: str | None = None,
    secret_refs: Sequence[str],
    selected_tables: Sequence[str] | None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    validate_ident_fn: Callable[[str], str],
    open_conn_fn: DatabricksConnFactory,
    timeout_seconds: float | None = 30.0,
) -> DatabricksUcHeaders:
    """Fetch bulk Unity Catalog table, column, tag, and constraint metadata."""
    injected_conn = options.get("_connection")
    catalog = validate_ident_fn(str(options.get("catalog", "")))
    schema = validate_ident_fn(str(options.get("schema") or "default"))
    if schema.lower() in _SYSTEM_SCHEMAS:
        raise OpenDVError(
            f"System schema '{schema}' cannot be profiled",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    raw_timeout = options.get(
        "query_timeout_seconds",
        options.get("profile_timeout_seconds", timeout_seconds),
    )
    deadline: float | None = None
    if raw_timeout is not None:
        deadline = time.monotonic() + max(0.001, float(raw_timeout))

    raw_opt = options.get("host")
    opt_host = raw_opt.strip() if isinstance(raw_opt, str) else ""
    host = opt_host or uri_or_path.strip()
    raw_http_path = options.get("http_path")
    http_path = raw_http_path if isinstance(raw_http_path, str) else str(raw_http_path or "")
    conn = (
        injected_conn
        if injected_conn is not None
        else open_conn_fn(
            host=host,
            http_path=http_path,
            access_token=access_token,
            secret_refs=secret_refs,
            options={k: v for k, v in options.items() if k != "_connection"},
        )
    )
    cur = conn.cursor()
    tbl_rows = execute_uc_query(
        cur,
        f"SELECT table_name, comment FROM `{catalog}`.information_schema.tables "
        f"WHERE table_catalog = '{catalog}' AND table_schema = '{schema}' ORDER BY table_name",
        deadline=deadline,
        fetch_mode="all",
    )
    tbl_comments: dict[str, str | None] = {}
    candidate_names: list[str] = []
    for row in tbl_rows or ():
        t_name = str(row[0])
        if t_name.startswith("_"):
            continue
        candidate_names.append(t_name)
        t_comm = str(row[1]).strip() if len(row) >= 2 and row[1] is not None else ""
        tbl_comments[t_name] = t_comm or None

    tbl_names = filter_table_names(
        candidate_names,
        selected_tables,
        select_patterns=select_patterns,
        exclude_patterns=exclude_patterns,
    )
    if not tbl_names:
        return DatabricksUcHeaders(
            conn=conn,
            catalog=catalog,
            schema=schema,
            deadline=deadline,
            table_names=[],
            tbl_comments=tbl_comments,
            cols_by_tbl={},
            pii_by_tbl={},
            pk_ords_by_tbl={},
            fk_by_tbl_col={},
            comp_fks_by_tbl={},
            is_injected_conn=injected_conn is not None,
        )

    default_tbl = tbl_names[0] if len(tbl_names) == 1 else None
    all_col_rows = execute_uc_query(
        cur,
        f"SELECT table_name, column_name, data_type, is_nullable, comment "
        f"FROM `{catalog}`.information_schema.columns "
        f"WHERE table_catalog = '{catalog}' AND table_schema = '{schema}' "
        f"ORDER BY table_name, ordinal_position",
        deadline=deadline,
        fetch_mode="all",
    )
    cols_by_tbl: dict[str, list[tuple[str, str, bool, str | None]]] = defaultdict(list)
    for c_def in all_col_rows or ():
        if len(c_def) >= 5:
            t_n, c_n, dt, nul, comm = c_def[0], c_def[1], c_def[2], c_def[3], c_def[4]
        elif len(c_def) == 4:
            t_n, c_n, dt, nul, comm = c_def[0], c_def[1], c_def[2], c_def[3], None
        elif len(c_def) == 3 and default_tbl is not None:
            t_n, c_n, dt, nul, comm = default_tbl, c_def[0], c_def[1], c_def[2], None
        else:
            continue
        c_comm = str(comm).strip() if comm is not None else ""
        cols_by_tbl[str(t_n)].append(
            (
                validate_ident_fn(str(c_n)),
                str(dt or "STRING").upper(),
                str(nul).upper() in ("YES", "TRUE", "1"),
                c_comm or None,
            )
        )

    pii_by_tbl = _fetch_uc_column_tags(
        cur, catalog=catalog, schema=schema, default_table=default_tbl, deadline=deadline
    )
    pk_ords_by_tbl, fk_by_tbl_col, comp_fks_by_tbl = _fetch_uc_constraints(
        cur, catalog=catalog, schema=schema, deadline=deadline
    )
    return DatabricksUcHeaders(
        conn=conn,
        catalog=catalog,
        schema=schema,
        deadline=deadline,
        table_names=tbl_names,
        tbl_comments=tbl_comments,
        cols_by_tbl=cols_by_tbl,
        pii_by_tbl=pii_by_tbl,
        pk_ords_by_tbl=pk_ords_by_tbl,
        fk_by_tbl_col=fk_by_tbl_col,
        comp_fks_by_tbl=comp_fks_by_tbl,
        is_injected_conn=injected_conn is not None,
    )


def extract_databricks_uc(
    *,
    uri_or_path: str = "",
    options: Mapping[str, Any],
    access_token: str | None = None,
    secret_refs: Sequence[str],
    selected_tables: Sequence[str] | None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    sample_limit: int,
    preview_offset: int,
    preview_limit: int,
    validate_ident_fn: Callable[[str], str],
    open_conn_fn: DatabricksConnFactory,
    timeout_seconds: float | None = 30.0,
    shape_sample_limit: int = 200,
) -> list[RawTableData]:
    headers = fetch_databricks_uc_headers(
        uri_or_path=uri_or_path,
        options=options,
        access_token=access_token,
        secret_refs=secret_refs,
        selected_tables=selected_tables,
        select_patterns=select_patterns,
        exclude_patterns=exclude_patterns,
        validate_ident_fn=validate_ident_fn,
        open_conn_fn=open_conn_fn,
        timeout_seconds=timeout_seconds,
    )
    if not headers.table_names:
        return []
    cur = headers.conn.cursor()
    return [
        extract_databricks_uc_single_table(
            headers,
            tbl,
            cur=cur,
            sample_limit=sample_limit,
            preview_offset=preview_offset,
            preview_limit=preview_limit,
            shape_sample_limit=shape_sample_limit,
            validate_ident_fn=validate_ident_fn,
        )
        for tbl in headers.table_names
    ]


def dispatch_structured_extract(
    kind: SourceKind,
    uri_or_path: str,
    *,
    options: Mapping[str, Any] | None = None,
    access_token: str | None = None,
    secret_refs: Sequence[str] = (),
    selected_tables: Sequence[str] | None = None,
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    sample_limit: int = 5,
    preview_offset: int = 0,
    preview_limit: int = 50,
    validate_ident_fn: Callable[[str], str],
    open_conn_fn: DatabricksConnFactory,
    shape_sample_limit: int = 200,
) -> list[RawTableData]:
    if kind == "sqlite":
        return extract_sqlite(
            uri_or_path,
            selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            sample_limit=sample_limit,
            preview_offset=preview_offset,
            preview_limit=preview_limit,
            shape_sample_limit=shape_sample_limit,
        )
    if kind in ("duckdb", "parquet", "csv"):
        return extract_duckdb_or_tabular_file(
            kind,
            uri_or_path,
            selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            sample_limit=sample_limit,
            preview_offset=preview_offset,
            preview_limit=preview_limit,
            shape_sample_limit=shape_sample_limit,
        )
    if kind == "xlsx":
        return extract_xlsx(
            uri_or_path,
            selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            sample_limit=sample_limit,
            preview_offset=preview_offset,
            preview_limit=preview_limit,
            shape_sample_limit=shape_sample_limit,
        )
    if kind == "databricks_uc":
        return extract_databricks_uc(
            uri_or_path=uri_or_path,
            options=options or {},
            access_token=access_token,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            sample_limit=sample_limit,
            preview_offset=preview_offset,
            preview_limit=preview_limit,
            validate_ident_fn=validate_ident_fn,
            open_conn_fn=open_conn_fn,
            shape_sample_limit=shape_sample_limit,
        )
    raise OpenDVError(
        f"Source kind '{kind}' is not a structured tabular adapter",
        error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
    )


__all__ = [
    "DatabricksConnFactory",
    "DatabricksUcHeaders",
    "RawColumnData",
    "RawTableData",
    "dispatch_structured_extract",
    "extract_databricks_uc",
    "extract_databricks_uc_single_table",
    "fetch_databricks_uc_headers",
]
