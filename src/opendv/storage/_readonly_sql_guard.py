"""AST-hardened read-only SQL query validation guard for DuckDB storage queries.

Strictly Layer 2a: imports only opendv.models, sqlglot, and stdlib.
"""

from __future__ import annotations

from typing import NoReturn

import sqlglot
from sqlglot import TokenType, exp

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.storage.dialects import get_dialect_profile

_FORBIDDEN_SQL_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Set,
    exp.Pragma,
    exp.Attach,
    exp.Detach,
    exp.Copy,
    exp.Use,
    exp.Merge,
    exp.TruncateTable,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.LoadData,
    exp.Export,
    exp.Into,
    exp.Execute,
    exp.ExecuteSql,
    exp.Semicolon,
    exp.Describe,
    exp.Show,
)

_FORBIDDEN_SQL_FUNCTIONS: frozenset[str] = frozenset(
    {
        "glob",
        "duckdb_secrets",
        "copy",
        "attach",
        "detach",
        "getenv",
        "current_setting",
        "http_get",
        "http_post",
        "query",
        "query_table",
        "iceberg_scan",
        "delta_scan",
        "parquet_scan",
        "csv_scan",
        "sqlite_attach",
        "postgres_attach",
        "mysql_attach",
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_text",
        "read_blob",
    }
)

_FORBIDDEN_FUNC_PREFIXES: tuple[str, ...] = (
    "read_",
    "write_",
    "duckdb_",
    "pragma_",
    "sqlite_",
    "pg_",
    "postgres_",
    "mysql_",
    "iceberg_",
    "delta_",
    "s3_",
    "httpfs_",
)

_ALLOWED_SQL_FUNCTIONS: frozenset[str] = frozenset(
    {
        "abs",
        "any_value",
        "array",
        "array_agg",
        "avg",
        "case",
        "cast",
        "ceil",
        "ceiling",
        "coalesce",
        "concat",
        "concat_ws",
        "count",
        "count_if",
        "current_date",
        "date_diff",
        "datediff",
        "date_part",
        "date_trunc",
        "dense_rank",
        "distinct",
        "encode",
        "extract",
        "first",
        "first_value",
        "floor",
        "greatest",
        "group_concat",
        "hex",
        "if",
        "ifnull",
        "instr",
        "json_extract",
        "lag",
        "last",
        "last_value",
        "lead",
        "least",
        "left",
        "length",
        "list_agg",
        "lower",
        "lower_hex",
        "ltrim",
        "map",
        "max",
        "min",
        "nullif",
        "octet_length",
        "rank",
        "regexp_matches",
        "regexp_replace",
        "replace",
        "right",
        "round",
        "row_number",
        "rtrim",
        "sha2",
        "sha256",
        "split_part",
        "str_position",
        "strftime",
        "string_agg",
        "struct",
        "substr",
        "substring",
        "sum",
        "time_to_str",
        "timestamp_trunc",
        "to_map",
        "trim",
        "try_cast",
        "typeof",
        "unhex",
        "upper",
    }
)

_FILE_EXT_SUFFIXES: tuple[str, ...] = (
    ".parquet",
    ".csv",
    ".json",
    ".jsonl",
    ".ndjson",
    ".orc",
    ".avro",
    ".txt",
    ".ipc",
    ".feather",
    ".arrow",
    ".xml",
    ".yaml",
    ".yml",
    ".duckdb",
    ".sqlite",
    ".db",
    ".tsv",
    ".xlsx",
    ".gz",
    ".bz2",
    ".xz",
    ".zst",
    ".zip",
    ".tar",
)

_COMPRESSION_SUFFIXES: tuple[str, ...] = (".gz", ".bz2", ".xz", ".zst", ".zip")


def _has_file_extension(name: str) -> bool:
    cur = name.lower()
    if cur.endswith(_FILE_EXT_SUFFIXES):
        return True
    while True:
        stripped = False
        for cext in _COMPRESSION_SUFFIXES:
            if cur.endswith(cext):
                cur = cur[: -len(cext)]
                stripped = True
                if cur.endswith(_FILE_EXT_SUFFIXES):
                    return True
        if not stripped:
            return False


def _reject_sql(msg: str) -> NoReturn:
    raise OpenDVError(msg, error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)


def validate_readonly_query_sql(sql: str) -> None:
    """Enforce read-only SELECT/WITH AST allowlist and file/system-function denylist."""
    if not sql or not sql.strip():
        _reject_sql("SQL query cannot be empty.")

    try:
        tokens = sqlglot.tokenize(sql, read="duckdb")
    except Exception as exc:  # noqa: BLE001
        _reject_sql(f"SQL tokenization error: {exc}")

    tok_by_start: dict[int, TokenType] = {}
    prev_tok_type: TokenType | None = None
    for tok in tokens:
        tok_by_start[tok.start] = tok.token_type
        if tok.token_type == TokenType.SEMICOLON:
            _reject_sql("Semicolons and multi-statement SQL are forbidden in storage/query.")
        if tok.token_type == TokenType.STRING and prev_tok_type in (
            TokenType.FROM,
            TokenType.JOIN,
        ):
            _reject_sql("Direct file-path or literal table targets are forbidden.")
        prev_tok_type = tok.token_type

    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except Exception as exc:  # noqa: BLE001
        _reject_sql(f"SQL parse error: {exc}")

    valid_stmts = [s for s in statements if s is not None]
    if len(valid_stmts) != 1:
        _reject_sql("storage/query requires exactly one SELECT statement.")

    stmt = valid_stmts[0]
    if not isinstance(stmt, (exp.Select, exp.Union)):
        _reject_sql(f"Only SELECT queries are permitted (got {type(stmt).__name__}).")

    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_SQL_TYPES):
            _reject_sql(f"Forbidden SQL statement/clause: {type(node).__name__}.")
        if node.args.get("settings"):
            _reject_sql("Disallowed query SETTINGS clause in storage/query.")
        if node.args.get("locks"):
            _reject_sql("Row-locking SELECT clauses are forbidden.")
        if node.args.get("into"):
            _reject_sql("SELECT INTO clauses are forbidden.")
        if isinstance(node, exp.Table):
            if isinstance(node.this, (exp.Literal, exp.Paren)) or any(
                isinstance(part, exp.Identifier)
                and part.quoted
                and tok_by_start.get(part.meta.get("start", -1)) == TokenType.STRING
                for part in (node.this, node.args.get("db"), node.args.get("catalog"))
            ):
                _reject_sql("Direct file-path or literal table targets are forbidden.")
            tname = (node.name or "").lower()
            tcat = (node.catalog or "").lower()
            tdb = (node.db or "").lower()
            if any(
                ch in part for part in (tname, tdb, tcat) for ch in ("/", "\\", ":")
            ) or _has_file_extension(tname):
                _reject_sql(f"File-backed table reference '{node.name}' is forbidden.")
            if (
                tname in _FORBIDDEN_SQL_FUNCTIONS
                or tname in ("sqlite_master", "sqlite_temp_master")
                or tname.startswith(_FORBIDDEN_FUNC_PREFIXES)
                or tname.endswith("_scan")
                or tcat == "system"
                or tdb in ("pg_catalog", "sys", "system")
            ):
                _reject_sql(f"System or table-valued view '{node.name}' is forbidden.")
        if isinstance(node, (exp.Func, exp.Anonymous)) and not isinstance(
            node, (exp.Binary, exp.Unary, exp.Connector)
        ):
            # Check Anonymous BEFORE sql_name() (exp.Anonymous.sql_name() == 'ANONYMOUS')
            fname = (
                node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name().lower()
            )
            if (
                fname in _FORBIDDEN_SQL_FUNCTIONS
                or fname.startswith(_FORBIDDEN_FUNC_PREFIXES)
                or fname.endswith("_scan")
            ):
                _reject_sql(f"Forbidden SQL function '{fname}' in storage/query.")
            if fname not in _ALLOWED_SQL_FUNCTIONS:
                _reject_sql(f"SQL function '{fname}' is not in the read-only allowlist.")


_PACK_COMMON_EXTRA_FUNCS: frozenset[str] = frozenset({"repeat"})
_PACK_DIALECT_EXTRA_FUNCS: dict[str, frozenset[str]] = {
    "bigquery": frozenset({"to_hex"}),
    "redshift": frozenset({"to_hex", "from_hex"}),
    "snowflake": frozenset({"hex_encode", "to_binary"}),
    "postgres": frozenset({"decode"}),
    "tsql": frozenset({"convert"}),
    "clickhouse": frozenset({"parsedatetime64besteffort", "todatetime64"}),
}


def _int_literal_in_range(node: exp.Expr | None, lo: int, hi: int) -> bool:
    if not isinstance(node, exp.Literal) or node.is_string:
        return False
    raw = str(node.this)
    return raw.isdigit() and lo <= int(raw) <= hi


def _is_valid_clickhouse_settings(settings: object) -> bool:
    if not settings:
        return True
    if not isinstance(settings, list) or len(settings) != 1:
        return False
    item = settings[0]
    return (
        isinstance(item, exp.EQ)
        and isinstance(item.this, exp.Column)
        and not item.this.table
        and not item.this.db
        and not item.this.catalog
        and item.this.name.lower() == "max_execution_time"
        and _int_literal_in_range(item.expression, 1, 300)
    )


def _is_allowed_pack_preamble(stmt: exp.Expr, dialect: str) -> bool:
    """Match strictly the per-dialect read-only cost/timeout session preamble AST."""
    if dialect == "snowflake":
        if not (
            isinstance(stmt, exp.Alter)
            and str(stmt.args.get("kind") or "").upper() == "SESSION"
            and not stmt.args.get("exists")
        ):
            return False
        actions = stmt.args.get("actions") or []
        if len(actions) != 1 or not isinstance(actions[0], exp.AlterSession):
            return False
        alt = actions[0]
        exprs = alt.expressions or []
        if (
            alt.args.get("unset")
            or len(exprs) != 1
            or not isinstance(exprs[0], exp.SetItem)
            or exprs[0].args.get("kind") is not None
            or exprs[0].args.get("global")
        ):
            return False
        eq = exprs[0].this
        return (
            isinstance(eq, exp.EQ)
            and isinstance(eq.this, exp.Var)
            and str(eq.this.this).upper() == "STATEMENT_TIMEOUT_IN_SECONDS"
            and _int_literal_in_range(eq.expression, 1, 300)
        )

    if not (
        isinstance(stmt, exp.Set)
        and not stmt.args.get("unset")
        and not stmt.args.get("tag")
        and len(stmt.expressions) == 1
        and isinstance(stmt.expressions[0], exp.SetItem)
        and stmt.expressions[0].args.get("kind") is None
        and not stmt.expressions[0].args.get("global")
    ):
        return False
    eq = stmt.expressions[0].this
    if not isinstance(eq, exp.EQ):
        return False

    if dialect == "bigquery":
        lhs = eq.this
        return (
            isinstance(lhs, exp.Parameter)
            and isinstance(lhs.this, exp.Parameter)
            and isinstance(lhs.this.this, exp.Var)
            and str(lhs.this.this.this).lower() == "maximum_bytes_billed"
            and _int_literal_in_range(eq.expression, 1, 1_073_741_824)
        )
    if dialect in ("postgres", "redshift"):
        rhs = eq.expression
        if not (
            isinstance(eq.this, exp.Column)
            and not eq.this.table
            and not eq.this.db
            and eq.this.name.lower() == "statement_timeout"
            and isinstance(rhs, exp.Literal)
            and rhs.is_string
        ):
            return False
        val = str(rhs.this)
        return val.endswith("s") and val[:-1].isdigit() and 1 <= int(val[:-1]) <= 300
    if dialect == "databricks":
        lhs = eq.this
        return (
            isinstance(lhs, exp.Column)
            and lhs.catalog.lower() == "spark"
            and lhs.db.lower() == "sql"
            and lhs.table.lower() == "execution"
            and lhs.name.lower() == "timeout"
            and _int_literal_in_range(eq.expression, 1, 300)
        )
    if dialect == "tsql":
        return (
            isinstance(eq.this, exp.Column)
            and not eq.this.table
            and not eq.this.db
            and eq.this.name.upper() == "LOCK_TIMEOUT"
            and _int_literal_in_range(eq.expression, 1, 300_000)
        )
    return False


def _validate_select_ast(
    stmt: exp.Expr,
    tok_by_start: dict[int, TokenType],
    *,
    allowed_funcs: frozenset[str],
    allow_clickhouse_settings: bool = False,
) -> None:
    if not isinstance(stmt, (exp.Select, exp.Union)):
        _reject_sql(f"Only SELECT queries are permitted (got {type(stmt).__name__}).")
    for node in stmt.walk():
        if node.comments:
            _reject_sql("SQL comments are forbidden in read-only query packs.")
        if isinstance(node, _FORBIDDEN_SQL_TYPES):
            _reject_sql(f"Forbidden SQL statement/clause: {type(node).__name__}.")
        if node.args.get("locks"):
            _reject_sql("Row-locking SELECT clauses are forbidden.")
        if node.args.get("into"):
            _reject_sql("SELECT INTO clauses are forbidden.")
        if node.args.get("settings") and not (
            allow_clickhouse_settings
            and _is_valid_clickhouse_settings(node.args.get("settings"))
        ):
            _reject_sql("Disallowed query SETTINGS clause in read-only SQL pack.")
        if isinstance(node, exp.Table):
            if isinstance(node.this, (exp.Literal, exp.Paren)) or any(
                isinstance(part, exp.Identifier)
                and part.quoted
                and tok_by_start.get(part.meta.get("start", -1)) == TokenType.STRING
                for part in (node.this, node.args.get("db"), node.args.get("catalog"))
            ):
                _reject_sql("Direct file-path or literal table targets are forbidden.")
            tname = (node.name or "").lower()
            tcat = (node.catalog or "").lower()
            tdb = (node.db or "").lower()
            if any(
                ch in part for part in (tname, tdb, tcat) for ch in ("/", "\\", ":")
            ) or _has_file_extension(tname):
                _reject_sql(f"File-backed table reference '{node.name}' is forbidden.")
            if (
                tname in _FORBIDDEN_SQL_FUNCTIONS
                or tname in ("sqlite_master", "sqlite_temp_master")
                or tname.startswith(_FORBIDDEN_FUNC_PREFIXES)
                or tname.endswith("_scan")
                or tcat == "system"
                or tdb in ("pg_catalog", "sys", "system")
            ):
                _reject_sql(f"System or table-valued view '{node.name}' is forbidden.")
        if isinstance(node, (exp.Func, exp.Anonymous)) and not isinstance(
            node, (exp.Binary, exp.Unary, exp.Connector)
        ):
            # Check Anonymous BEFORE sql_name() (exp.Anonymous.sql_name() == 'ANONYMOUS')
            fname = (
                node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name().lower()
            )
            if (
                fname in _FORBIDDEN_SQL_FUNCTIONS
                or fname.startswith(_FORBIDDEN_FUNC_PREFIXES)
                or fname.endswith("_scan")
            ):
                _reject_sql(f"Forbidden SQL function '{fname}' in storage/query.")
            if fname not in allowed_funcs:
                _reject_sql(f"SQL function '{fname}' is not in the read-only allowlist.")


def parse_and_validate_readonly_query_pack(
    sql: str, *, dialect: str = "duckdb"
) -> list[exp.Expr]:
    """Parse and validate a read-only pack, returning SELECT/Union ASTs without preamble."""
    if not sql or not sql.strip():
        _reject_sql("SQL query pack cannot be empty.")
    try:
        profile = get_dialect_profile(dialect)
    except ValueError as exc:
        _reject_sql(str(exc))
    if profile.sqlglot_dialect is None:
        _reject_sql(f"Target '{dialect}' is not a SQL dialect for query pack validation.")
    sg_dialect = profile.sqlglot_dialect

    try:
        tokens = sqlglot.tokenize(sql, read=sg_dialect)
    except Exception as exc:  # noqa: BLE001
        _reject_sql(f"SQL tokenization error: {exc}")

    tok_by_start: dict[int, TokenType] = {}
    prev_tok_type: TokenType | None = None
    for tok in tokens:
        tok_by_start[tok.start] = tok.token_type
        if tok.comments:
            _reject_sql("SQL comments are forbidden in read-only query packs.")
        if tok.token_type == TokenType.STRING and prev_tok_type in (
            TokenType.FROM,
            TokenType.JOIN,
        ):
            _reject_sql("Direct file-path or literal table targets are forbidden.")
        prev_tok_type = tok.token_type

    try:
        statements = sqlglot.parse(sql, read=sg_dialect)
    except Exception as exc:  # noqa: BLE001
        _reject_sql(f"SQL parse error: {exc}")

    valid_stmts = [s for s in statements if s is not None]
    if not valid_stmts:
        _reject_sql("SQL query pack contains no statements.")

    allowed_funcs = (
        _ALLOWED_SQL_FUNCTIONS
        | _PACK_COMMON_EXTRA_FUNCS
        | _PACK_DIALECT_EXTRA_FUNCS.get(sg_dialect, frozenset())
    )
    start_idx = 1 if _is_allowed_pack_preamble(valid_stmts[0], sg_dialect) else 0
    if start_idx >= len(valid_stmts):
        _reject_sql("SQL query pack must contain at least one SELECT statement.")

    select_stmts = valid_stmts[start_idx:]
    for stmt in select_stmts:
        _validate_select_ast(
            stmt,
            tok_by_start,
            allowed_funcs=allowed_funcs,
            allow_clickhouse_settings=(sg_dialect == "clickhouse"),
        )
    return select_stmts


def validate_readonly_query_pack(sql: str, *, dialect: str = "duckdb") -> None:
    """Validate a multi-statement read-only verification pack with exact per-dialect preambles."""
    parse_and_validate_readonly_query_pack(sql, dialect=dialect)


__all__ = [
    "parse_and_validate_readonly_query_pack",
    "validate_readonly_query_pack",
    "validate_readonly_query_sql",
]
