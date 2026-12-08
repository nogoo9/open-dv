"""Unit, security, and connector tests for pii_core sanitization, zip guard, descriptions, and sidecars."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import openpyxl  # type: ignore[import-untyped]
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from opendv.grounding.kernel.pii_core import (
    ensure_no_redacted_placeholder,
    has_redacted_placeholder,
    sanitize_untrusted_text,
    sanitize_untrusted_text_with_count,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.sources._extractors import extract_databricks_uc
from opendv.sources._extractors_files import (
    extract_duckdb_or_tabular_file,
    extract_local_target_key_values,
    extract_sqlite,
)
from opendv.sources._zip_xml_guard import validate_xlsx_source
from opendv.sources.profiler import profile_source, profile_source_with_metadata
from opendv.sources.sidecar_dict import parse_sidecar_dictionaries


def test_sanitize_untrusted_text_entities_tags_sql_and_truncation_order() -> None:
    """Entities, zero-width/bidi controls, HTML tags, SQL < >, & pre-truncation placeholder stripping."""
    # HTML entity + zero-width obfuscated email and inline-tag split SSN
    obfuscated = (
        "Owner: jane&#64;example.com; zero\u200bwidth\u202e "
        "SSN 123-<span>45</span>-6789 and &#x3C;REDACTED_PII&#x3E;"
    )
    cleaned, count = sanitize_untrusted_text_with_count(obfuscated, max_len=200)
    assert "jane@example.com" not in cleaned
    assert "123-45-6789" not in cleaned
    assert "\u200b" not in cleaned
    assert "\u202e" not in cleaned
    assert "REDACTED" not in cleaned
    assert count >= 3
    assert not has_redacted_placeholder(cleaned)
    ensure_no_redacted_placeholder(cleaned, context="Test")

    # Block tags become spaces while preserving SQL comparison operators
    sql_note = (
        "<p>Net</p><br><b>Total</b> when amount < 100 and score > 0 and x<>y and a<b and c>d "
        "and x<p and y>0 and val<br and z>1 and a<tr and b>c"
    )
    sql_clean = sanitize_untrusted_text(sql_note, max_len=512)
    assert "Net Total" in sql_clean
    assert "amount < 100 and score > 0" in sql_clean
    assert "x<>y" in sql_clean
    assert "a<b and c>d" in sql_clean
    assert "x<p and y>0" in sql_clean
    assert "val<br and z>1" in sql_clean
    assert "a<tr and b>c" in sql_clean

    # Extended SQL keywords (WHEN/THEN/ELSE/WHERE/AS/CASE/SELECT/FROM) preserved verbatim
    for sql_expr in (
        "CASE WHEN x<a THEN y>0",
        "SELECT * FROM t WHERE x<a ELSE y>0",
        "x<a AS b>0",
        "x<a WHERE b>0",
        "x<p WHEN y>0",
    ):
        assert sanitize_untrusted_text(sql_expr, max_len=512) == sql_expr

    # Linear-time safety on 20,000 unclosed <REDACTED_ tokens
    import time

    t0 = time.perf_counter()
    unclosed_red = "<REDACTED_" * 20_000
    red_clean = sanitize_untrusted_text(unclosed_red)
    assert time.perf_counter() - t0 < 0.5
    assert len(red_clean) == len(unclosed_red)

    # Inline HTML tags with boolean attributes & quoted '>' inside attributes must not leak SSNs
    attr_obfuscated = (
        'Bool SSN 123-<span hidden>45</span>-6789 and '
        'Quoted SSN 987-<span title="a>b">65</span>-4321'
    )
    attr_clean, attr_count = sanitize_untrusted_text_with_count(attr_obfuscated, max_len=512)
    assert "123-45-6789" not in attr_clean
    assert "987-65-4321" not in attr_clean
    assert "<span" not in attr_clean
    assert attr_count >= 2

    # Placeholder near truncation boundary (char 510) must be stripped BEFORE truncation (no '[REDA' leak)
    boundary = ("A" * 508) + " [REDACTED_LONG_MARKER] tail"
    trunc = sanitize_untrusted_text(boundary, max_len=512)
    assert len(trunc) <= 512
    assert "[REDA" not in trunc
    assert "REDACTED" not in trunc


def _build_minimal_xlsx_bytes(
    overrides: dict[str, bytes] | None = None,
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "orders"
    ws.append(["table", "column", "description"])
    ws.append(["orders", "order_id", "Primary order identifier"])
    wb.save(buf)
    wb.close()
    if not overrides:
        return buf.getvalue()

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out, "w", compression=compression
    ) as zout:
        for item in zin.infolist():
            if item.filename in overrides:
                continue
            zout.writestr(item, zin.read(item.filename))
        for fname, payload in overrides.items():
            zout.writestr(fname, payload)
    return out.getvalue()


def test_zip_xml_guard_rejects_oversize_bomb_traversal_xxe_and_dimension(tmp_path: Path) -> None:
    """_zip_xml_guard rejects >10 MiB, zip-bombs, traversal, UTF-8/UTF-16 XXE, and >50k cells."""
    # 1. > 10 MiB compressed archive
    oversize_bytes = b"0" * (10 * 1024 * 1024 + 1)
    with pytest.raises(OpenDVError) as exc_sz:
        validate_xlsx_source(oversize_bytes, filename="huge.xlsx")
    assert exc_sz.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. > 100:1 compression ratio bomb
    bomb_payload = b"A" * (512 * 1024)
    bomb_xlsx = _build_minimal_xlsx_bytes({"xl/sharedStrings.xml": bomb_payload})
    with pytest.raises(OpenDVError) as exc_bomb:
        validate_xlsx_source(bomb_xlsx, filename="bomb.xlsx")
    assert exc_bomb.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 3. Path traversal member
    trav_buf = io.BytesIO()
    with zipfile.ZipFile(trav_buf, "w") as zf:
        zf.writestr("../evil.xml", "<x/>")
    with pytest.raises(OpenDVError) as exc_trav:
        validate_xlsx_source(trav_buf.getvalue(), filename="trav.xlsx")
    assert exc_trav.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 4. UTF-8 and UTF-16LE/BE XXE payloads
    xxe_utf8 = _build_minimal_xlsx_bytes(
        {"xl/workbook.xml": b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><workbook/>'}
    )
    with pytest.raises(OpenDVError) as exc_xxe8:
        validate_xlsx_source(xxe_utf8, filename="xxe8.xlsx")
    assert exc_xxe8.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    xxe_utf16_str = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE foo [<!ENTITY x "1">]><workbook/>'
    for enc in ("utf-16", "utf-16-le", "utf-16-be"):
        xxe_utf16 = _build_minimal_xlsx_bytes({"xl/workbook.xml": xxe_utf16_str.encode(enc)})
        with pytest.raises(OpenDVError) as exc_xxe16:
            validate_xlsx_source(xxe_utf16, filename=f"xxe_{enc}.xlsx")
        assert exc_xxe16.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 5. <dimension ref="A1:XFD1048576"/> and spoofed <dimension ref="A1:A1"/> with >50k <c> cells
    huge_dim = _build_minimal_xlsx_bytes(
        {"xl/worksheets/sheet1.xml": b'<worksheet><dimension ref="A1:XFD1048576"/><sheetData/></worksheet>'}
    )
    huge_dim_path = tmp_path / "huge_dim.xlsx"
    huge_dim_path.write_bytes(huge_dim)
    with pytest.raises(OpenDVError) as exc_dim:
        profile_source("src_huge_dim", "xlsx", str(huge_dim_path))
    assert exc_dim.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    spoofed_cells = (
        b'<worksheet><dimension ref="A1:A1"/><sheetData>'
        + (b'<c r="A1"/>' * 50_005)
        + b"</sheetData></worksheet>"
    )
    spoof_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_build_minimal_xlsx_bytes()), "r") as zin, zipfile.ZipFile(
        spoof_buf, "w"
    ) as zout:
        for item in zin.infolist():
            if item.filename == "xl/worksheets/sheet1.xml":
                zout.writestr(item.filename, spoofed_cells, compress_type=zipfile.ZIP_STORED)
            else:
                zout.writestr(item, zin.read(item.filename))
    with pytest.raises(OpenDVError) as exc_cells:
        validate_xlsx_source(spoof_buf.getvalue(), filename="spoof_cells.xlsx")
    assert exc_cells.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED


def test_databricks_uc_3_bulk_queries_duckdb_sqlite_parquet_comments_and_fingerprint_invariance(
    tmp_path: Path,
) -> None:
    """UC 3 bulk queries, DuckDB FKs/comments, SQLite `--` lexer, Parquet KV comments, & fingerprint invariance."""
    # 1. Databricks UC 3 bulk queries (tables, columns+tags, constraints including composite FK)
    executed: list[str] = []

    class _BulkCur:
        def __init__(self) -> None:
            self._rows: list[tuple[Any, ...]] = []

        def execute(self, sql: str) -> None:
            executed.append(sql)
            if "information_schema.tables" in sql:
                self._rows = [("customers", "Customer master table"), ("orders", "Sales orders")]
            elif "information_schema.columns" in sql:
                self._rows = [
                    ("customers", "tenant_id", "INT", "NO", "Tenant key"),
                    ("customers", "customer_id", "INT", "NO", "Customer PK"),
                    ("orders", "order_id", "INT", "NO", "Order PK"),
                    ("orders", "tenant_id", "INT", "NO", None),
                    ("orders", "customer_id", "INT", "NO", "Customer ref alice@example.com"),
                ]
            elif "information_schema.column_tags" in sql:
                self._rows = []
            elif "information_schema.table_constraints" in sql:
                self._rows = [
                    ("customers", "pk_cust", "PRIMARY KEY", "tenant_id", 1, None, None),
                    ("customers", "pk_cust", "PRIMARY KEY", "customer_id", 2, None, None),
                    ("orders", "fk_ord_cust", "FOREIGN KEY", "tenant_id", 1, "customers", "tenant_id"),
                    ("orders", "fk_ord_cust", "FOREIGN KEY", "customer_id", 2, "customers", "customer_id"),
                ]
            elif sql.startswith("SELECT count(*) FROM"):
                self._rows = [(2,)]
            elif sql.startswith("SELECT * FROM"):
                self._rows = [(1, 10)]
            else:
                self._rows = [(0, 2, 0, 2, 0, 2)]

        def fetchall(self) -> list[tuple[Any, ...]]:
            return self._rows

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._rows[0] if self._rows else None

    class _BulkConn:
        def __init__(self) -> None:
            self.cur = _BulkCur()

        def cursor(self) -> _BulkCur:
            return self.cur

    uc_tables = extract_databricks_uc(
        options={"catalog": "cat", "schema": "sch", "_connection": _BulkConn()},
        secret_refs=(),
        selected_tables=None,
        sample_limit=5,
        preview_offset=0,
        preview_limit=5,
        validate_ident_fn=lambda s: s,
        open_conn_fn=lambda **_kw: None,
    )
    assert len([s for s in executed if "information_schema.columns" in s]) == 1
    assert len([s for s in executed if "information_schema.table_constraints" in s]) == 1
    orders_uc = next(t for t in uc_tables if t.table_name == "orders")
    assert orders_uc.table_comment == "Sales orders"
    assert orders_uc.composite_fks == [(("tenant_id", "customer_id"), "customers", ("tenant_id", "customer_id"))]

    # 2. DuckDB comments + composite FK via duckdb_constraints()
    ddb_path = tmp_path / "catalog.duckdb"
    dconn = duckdb.connect(str(ddb_path))
    try:
        dconn.execute("CREATE TABLE parent (a INT, b INT, PRIMARY KEY (a, b))")
        dconn.execute(
            "CREATE TABLE child (id INT PRIMARY KEY, pa INT, pb INT, "
            "FOREIGN KEY (pa, pb) REFERENCES parent(a, b))"
        )
        dconn.execute("COMMENT ON TABLE child IS 'Child transactions table'")
        dconn.execute("COMMENT ON COLUMN child.pa IS 'Composite part A'")
        dconn.execute("INSERT INTO parent VALUES (1, 10), (2, 20)")
        dconn.execute("INSERT INTO child VALUES (100, 1, 10), (101, 2, 20)")
    finally:
        dconn.close()

    ddb_raw = extract_duckdb_or_tabular_file(
        "duckdb", str(ddb_path), None, sample_limit=5, preview_offset=0, preview_limit=5
    )
    child_raw = next(t for t in ddb_raw if t.table_name == "child")
    assert child_raw.table_comment == "Child transactions table"
    assert child_raw.composite_fks == [(("pa", "pb"), "parent", ("a", "b"))]
    pa_col = next(c for c in child_raw.columns if c.col_name == "pa")
    assert pa_col.fk_ref == "parent.a"
    assert pa_col.col_comment == "Composite part A"

    # 3. SQLite DDL `--` quote-aware lexer & composite FK
    sq_path = tmp_path / "comments.sqlite"
    sq_plain_path = tmp_path / "plain.sqlite"
    ddl_with_comments = (
        'CREATE TABLE "Order Details" ( -- Line items per order\n'
        "  order_id INTEGER NOT NULL, -- FK to orders\n"
        "  line_no INTEGER NOT NULL, -- Line sequence\n"
        "  note TEXT DEFAULT 'A--B', -- Free text note with jane@example.com\n"
        '  "col -- 1" TEXT, -- Quoted column with dashes\n'
        "  PRIMARY KEY (order_id, line_no)\n"
        ")"
    )
    ddl_plain = (
        'CREATE TABLE "Order Details" (\n'
        "  order_id INTEGER NOT NULL,\n"
        "  line_no INTEGER NOT NULL,\n"
        "  note TEXT DEFAULT 'A--B',\n"
        '  "col -- 1" TEXT,\n'
        "  PRIMARY KEY (order_id, line_no)\n"
        ")"
    )
    for p, ddl in ((sq_path, ddl_with_comments), (sq_plain_path, ddl_plain)):
        sc = sqlite3.connect(str(p))
        try:
            sc.execute(ddl)
            sc.execute('INSERT INTO "Order Details" VALUES (1, 1, \'ok\', \'x\')')
            sc.commit()
        finally:
            sc.close()

    sq_raw = extract_sqlite(str(sq_path), None, sample_limit=5, preview_offset=0, preview_limit=5)
    assert sq_raw[0].table_comment == "Line items per order"
    sq_cols = {c.col_name: c for c in sq_raw[0].columns}
    assert sq_cols["note"].col_comment == "Free text note with jane@example.com"
    assert sq_cols["col -- 1"].col_comment == "Quoted column with dashes"

    # Schema fingerprint stays byte-identical with vs without comments
    res_plain = profile_source_with_metadata("src_sq", "sqlite", str(sq_plain_path), include_catalog_comments=False)
    res_comm = profile_source_with_metadata("src_sq", "sqlite", str(sq_path), include_catalog_comments=True)
    assert res_plain.profile.schema_fingerprint == res_comm.profile.schema_fingerprint
    assert res_comm.catalog_description_bundle is not None
    note_entry = next(e for e in res_comm.catalog_description_bundle.entries if e.column_name == "note")
    assert "jane@example.com" not in note_entry.raw_text
    assert note_entry.pii_spans_stripped == 1

    # 4. Parquet Arrow + Spark KV comments (ignoring ARROW:schema/pandas)
    pq_path = tmp_path / "metrics.parquet"
    f_a = pa.field("acct_id", pa.string(), metadata={"comment": "Account identifier"})
    f_b = pa.field("amt", pa.int64())
    spark_meta = json.dumps({"fields": [{"name": "amt", "metadata": {"description": "Gross amount"}}]})
    schema = pa.schema(
        [f_a, f_b],
        metadata={
            "comment": "Account metrics parquet",
            "pandas": '{"ignore": true}',
            "org.apache.spark.sql.parquet.row.metadata": spark_meta,
        },
    )
    pq.write_table(pa.table({"acct_id": ["A1"], "amt": [10]}, schema=schema), pq_path)
    pq_raw = extract_duckdb_or_tabular_file(
        "parquet", str(pq_path), None, sample_limit=5, preview_offset=0, preview_limit=5
    )
    assert pq_raw[0].table_comment == "Account metrics parquet"
    pq_cols = {c.col_name: c for c in pq_raw[0].columns}
    assert pq_cols["acct_id"].col_comment == "Account identifier"
    assert pq_cols["amt"].col_comment == "Gross amount"


def test_extract_local_target_key_values_bounded_10k_cap(tmp_path: Path) -> None:
    """extract_local_target_key_values enforces max_keys=10,000 and sets was_capped=True at 10,001+."""
    sq_path = tmp_path / "large_keys.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE big_codes (k1 INT NOT NULL, k2 TEXT NOT NULL, PRIMARY KEY (k1, k2))")
        sc.executemany(
            "INSERT INTO big_codes VALUES (?, ?)",
            [(i, f"C{i}") for i in range(10_005)],
        )
        sc.commit()
    finally:
        sc.close()

    res = extract_local_target_key_values(
        "sqlite", str(sq_path), "big_codes", [("k1", "k2"), ("k1",)], max_keys=10_000
    )
    vals, capped = res["k1,k2"]
    assert capped is True
    assert len(vals) == 10_000


def test_sidecar_dict_csv_xlsx_markdown_normalization_ambiguity_and_merge(tmp_path: Path) -> None:
    """sidecar_dict handles CSV/XLSX/MD, schema/space/case normalization, ambiguity, PII, & multi-file merge."""
    sq_path = tmp_path / "nw.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute(
            'CREATE TABLE "Order Details" (order_id INT PRIMARY KEY, unit_price REAL, contact_email TEXT)'
        )
        sc.execute("CREATE TABLE \"Sales.SalesOrderDetail\" (detail_id INT PRIMARY KEY, qty INT)")
        sc.execute("CREATE TABLE \"Purchasing.SalesOrderDetail\" (detail_id INT PRIMARY KEY, qty INT)")
        sc.execute('INSERT INTO "Order Details" VALUES (1, 10.5, \'a@b.com\')')
        sc.execute('INSERT INTO "Sales.SalesOrderDetail" VALUES (1, 2)')
        sc.execute('INSERT INTO "Purchasing.SalesOrderDetail" VALUES (1, 3)')
        sc.commit()
    finally:
        sc.close()

    prof = profile_source("nw", "sqlite", str(sq_path))

    # 1. CSV with UTF-8 BOM, ';' delimiter, and duplicate concatenation
    csv_bytes = (
        "\ufefftable;column;description\n"
        "[Order Details];unit_price;Line unit price\n"
        "order_details;unit_price;before tax\n"
        "Sales.SalesOrderDetail;qty;Sales order quantity\n"
        "SalesOrderDetail;qty;Ambiguous unprefixed table\n"
        "MissingTable;foo;Unmatched entry\n"
    ).encode("utf-8")

    # 2. XLSX with Cover sheet, header at row 4, vertical merged table cells, & sheet fallback
    wb = openpyxl.Workbook()
    cover = wb.active
    cover.title = "Cover"
    cover.append(["Documentation Overview"])
    sheet = wb.create_sheet("Order Details")
    sheet.append(["Title"])
    sheet.append([])
    sheet.append(["Table", "Column", "Description"])
    sheet.append(["Order Details", "contact_email", "Contact alice@example.com for order"])
    sheet.append([None, "order_id", "Merged parent order identifier"])
    sheet.merge_cells("A4:A5")
    xbuf = io.BytesIO()
    wb.save(xbuf)
    wb.close()

    # 3. Markdown with fenced code block ignored, heading fallback, escaped pipe, & later override
    md_bytes = (
        b"# Order Details\n\n"
        b"```markdown\n"
        b"| column | description |\n"
        b"| --- | --- |\n"
        b"| unit_price | Ignored inside code fence |\n"
        b"```\n\n"
        b"| `column` | `description` |\n"
        b"| :--- | :--- |\n"
        b"| `unit_price` | Overridden \\| net unit price |\n"
    )

    bundle, report = parse_sidecar_dictionaries(
        [("dict.csv", csv_bytes), ("dict.xlsx", xbuf.getvalue()), ("dict.md", md_bytes)],
        prof.tables,
    )
    assert report.ambiguous_total == 1
    assert report.unmatched_total == 1
    assert any("Duplicate sidecar entry" in w for w in report.parse_warnings)
    assert report.matched_columns == 4
    assert report.coverage_pct > 0.0

    by_key = {(e.table_id, e.column_name): e for e in bundle.entries}
    # Later Markdown sidecar overwrote earlier CSV for unit_price, unescaping \|
    assert by_key[("nw:Order Details", "unit_price")].raw_text == "Overridden | net unit price"
    # Merged XLSX cell propagated "Order Details" to order_id and stripped PII on contact_email
    assert by_key[("nw:Order Details", "order_id")].raw_text == "Merged parent order identifier"
    email_entry = by_key[("nw:Order Details", "contact_email")]
    assert "alice@example.com" not in email_entry.raw_text
    assert email_entry.pii_spans_stripped == 1
    # Schema-qualified Sales.SalesOrderDetail matched unambiguously
    assert by_key[("nw:Sales.SalesOrderDetail", "qty")].raw_text == "Sales order quantity"


def test_zip_xml_guard_utf16_utf32_sheet_and_sparse_cell_amplification(tmp_path: Path) -> None:
    """UTF-16/UTF-32 worksheet guard bypass and sparse cell max_row*max_column amplification."""
    import time

    # 1. UTF-16 (BOM & BOM-less) and UTF-32LE <dimension> and >50k <c> cells must all reject
    huge_dim_xml = '<worksheet><dimension ref="A1:XFD1048576"/><sheetData/></worksheet>'
    for enc in ("utf-16", "utf-16-le", "utf-16-be", "utf-32-le"):
        xlsx_dim = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": huge_dim_xml.encode(enc)})
        with pytest.raises(OpenDVError) as exc_d:
            validate_xlsx_source(xlsx_dim, filename=f"dim_{enc}.xlsx")
        assert exc_d.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    spoof_50k_xml = (
        '<worksheet><dimension ref="A1:A1"/><sheetData>'
        + ('<c r="A1"/>' * 50_005)
        + "</sheetData></worksheet>"
    )
    for enc in ("utf-16-le", "utf-16-be", "utf-32-le"):
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(_build_minimal_xlsx_bytes()), "r") as zin, zipfile.ZipFile(
            buf, "w"
        ) as zout:
            for item in zin.infolist():
                if item.filename == "xl/worksheets/sheet1.xml":
                    zout.writestr(
                        item.filename,
                        spoof_50k_xml.encode(enc),
                        compress_type=zipfile.ZIP_STORED,
                    )
                else:
                    zout.writestr(item, zin.read(item.filename))
        with pytest.raises(OpenDVError) as exc_c:
            validate_xlsx_source(buf.getvalue(), filename=f"cells_{enc}.xlsx")
        assert exc_c.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. Spoofed <dimension ref="A1:A1"/> with sparse <c r="XFD1048576"/> / <c r="AZ20000"/> rejected
    for coord in ("XFD1048576", "AZ20000"):
        sparse_xml = (
            f'<worksheet><dimension ref="A1:A1"/><sheetData>'
            f'<row r="1"><c r="A1"><v>1</v></c></row>'
            f'<row r="20000"><c r="{coord}"><v>1</v></c></row>'
            f"</sheetData></worksheet>"
        ).encode()
        sparse_xlsx = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": sparse_xml})
        with pytest.raises(OpenDVError) as exc_sp:
            validate_xlsx_source(sparse_xlsx, filename=f"sparse_{coord}.xlsx")
        assert exc_sp.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 3. Valid sparse sheet within safe grid bounds (e.g. Z5000 = 130k grid cells) parses in < 100ms
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "orders"
    ws.append(["table", "column", "description"])
    ws.append(["orders", "order_id", "Primary order ID"])
    ws.cell(row=5000, column=26, value="trailing note")
    sbuf = io.BytesIO()
    wb.save(sbuf)
    wb.close()
    # Patch <dimension> to A1:C2 so dimension check mimics sparse codebook with stray cell
    patched = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(sbuf.getvalue()), "r") as zin, zipfile.ZipFile(
        patched, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b'ref="A1:Z5000"', b'ref="A1:C2"')
            zout.writestr(item.filename, data)

    sq_path = tmp_path / "sparse_ok.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY)")
        sc.execute("INSERT INTO orders VALUES (1)")
        sc.commit()
    finally:
        sc.close()
    prof = profile_source("sp", "sqlite", str(sq_path))

    t0 = time.perf_counter()
    bundle, report = parse_sidecar_dictionaries([("sparse.xlsx", patched.getvalue())], prof.tables)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 500.0
    assert report.matched_columns == 1
    assert bundle.entries[0].raw_text == "Primary order ID"


def test_zip_xml_guard_merge_cell_quoted_gt_and_linear_redos(tmp_path: Path) -> None:
    """<mergeCell> bounds, quoted '>' attribute bypasses, and O(N) unclosed-tag regex safety."""
    import time

    from opendv.sources._zip_xml_guard import (
        _CELL_COORD_RE,
        _DIMENSION_REF_RE,
        _MERGE_CELL_REF_RE,
    )

    # 1. Unbounded <mergeCell ref="A2:XFD1048576"/> must reject before openpyxl read_only=False
    merge_bomb = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet><dimension ref="A1:D3"/><sheetData>'
                b'<row r="1"><c r="A1"><v>1</v></c></row>'
                b'</sheetData><mergeCells count="1"><mergeCell ref="A2:XFD1048576"/></mergeCells></worksheet>'
            )
        }
    )
    with pytest.raises(OpenDVError) as exc_mc:
        validate_xlsx_source(merge_bomb, filename="merge_bomb.xlsx")
    assert exc_mc.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. Quoted '>' inside preceding XML attributes must not bypass dimension, cell, or mergeCell guards
    quoted_payloads = {
        "quoted_gt_cell.xlsx": (
            b'<worksheet><dimension ref="A1:A1"/><sheetData>'
            b'<row r="1"><c t="inlineStr" foo="a>b" r="XFD1048576"><is><t>boom</t></is></c></row>'
            b"</sheetData></worksheet>"
        ),
        "quoted_gt_dim.xlsx": (
            b'<worksheet><dimension foo="a>b" ref="A1:XFD1048576"/><sheetData/></worksheet>'
        ),
        "quoted_gt_merge.xlsx": (
            b'<worksheet><dimension ref="A1:D3"/><sheetData/>'
            b'<mergeCells><mergeCell foo="a>b" ref="A2:XFD1048576"/></mergeCells></worksheet>'
        ),
    }
    for fname, xml_payload in quoted_payloads.items():
        bomb = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": xml_payload})
        with pytest.raises(OpenDVError) as exc_q:
            validate_xlsx_source(bomb, filename=fname)
        assert exc_q.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 3. Linear O(N) safety on 20,000 unclosed <dimension / <c / <mergeCell tokens (< 0.5s)
    t0 = time.perf_counter()
    assert _DIMENSION_REF_RE.findall("<dimension " * 20_000) == []
    assert _CELL_COORD_RE.findall("<c " * 20_000) == []
    assert _MERGE_CELL_REF_RE.findall("<mergeCell " * 20_000) == []
    assert (time.perf_counter() - t0) < 0.5

    # 4. Wide horizontal merged cell within grid limit only populates existing columns quickly
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "orders"
    ws.append(["table", "column", "description"])
    ws.append(["orders", "order_id", "Primary order ID"])
    ws.merge_cells("C2:Z2")
    wide_buf = io.BytesIO()
    wb.save(wide_buf)
    wb.close()

    sq_path = tmp_path / "wide_merge.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY)")
        sc.execute("INSERT INTO orders VALUES (1)")
        sc.commit()
    finally:
        sc.close()
    prof = profile_source("wm", "sqlite", str(sq_path))
    bundle, report = parse_sidecar_dictionaries([("wide.xlsx", wide_buf.getvalue())], prof.tables)
    assert report.matched_columns == 1
    assert bundle.entries[0].raw_text == "Primary order ID"


def test_zip_xml_guard_rejects_prefixed_worksheet_at_nonstandard_ooxml_path() -> None:
    """NCName namespace-prefixed worksheet tags at standard/custom paths trigger sheet guards."""
    import time

    from opendv.sources._zip_xml_guard import (
        _CELL_COORD_RE,
        _CELL_TAG_RE,
        _DIMENSION_REF_RE,
        _MERGE_CELL_REF_RE,
        _SHEET_HINT_RE,
    )

    base_xlsx = _build_minimal_xlsx_bytes()

    def _retarget_sheet_to_custom(custom_xml: bytes) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(base_xlsx), "r") as zin, zipfile.ZipFile(
            out, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                if item.filename == "xl/worksheets/sheet1.xml":
                    continue
                data = zin.read(item.filename)
                if item.filename == "xl/_rels/workbook.xml.rels":
                    data = data.replace(b"worksheets/sheet1.xml", b"custom/s1.xml")
                elif item.filename == "[Content_Types].xml":
                    data = data.replace(b"/xl/worksheets/sheet1.xml", b"/xl/custom/s1.xml")
                zout.writestr(item.filename, data)
            zout.writestr("xl/custom/s1.xml", custom_xml)
        return out.getvalue()

    for pfx in ("x", "x-1", "ns-1", "ns.1"):
        ns = f'xmlns:{pfx}="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        dim_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:XFD1048576"/>'
            f"<{pfx}:sheetData/>"
            f"</{pfx}:worksheet>"
        ).encode()
        cell_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:C1"/>'
            f"<{pfx}:sheetData>"
            f'<{pfx}:row r="1"><{pfx}:c r="XFD1048576"><{pfx}:is><{pfx}:t>boom</{pfx}:t></{pfx}:is></{pfx}:c></{pfx}:row>'
            f"</{pfx}:sheetData>"
            f"</{pfx}:worksheet>"
        ).encode()
        merge_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:C3"/>'
            f"<{pfx}:sheetData/>"
            f'<{pfx}:mergeCells count="1"><{pfx}:mergeCell ref="A2:XFD20"/></{pfx}:mergeCells>'
            f"</{pfx}:worksheet>"
        ).encode()
        for label, payload in (("dim", dim_payload), ("cell", cell_payload), ("merge", merge_payload)):
            std_bytes = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": payload})
            with pytest.raises(OpenDVError) as exc_std:
                validate_xlsx_source(std_bytes, filename=f"{pfx}_{label}_std.xlsx")
            assert exc_std.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

            with pytest.raises(OpenDVError) as exc_custom:
                validate_xlsx_source(_retarget_sheet_to_custom(payload), filename=f"{pfx}_{label}_custom.xlsx")
            assert exc_custom.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

        safe_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:B2"/>'
            f'<{pfx}:sheetData><{pfx}:row r="1"><{pfx}:c r="A1"><{pfx}:v>1</{pfx}:v></{pfx}:c></{pfx}:row></{pfx}:sheetData>'
            f"</{pfx}:worksheet>"
        ).encode()
        validate_xlsx_source(_retarget_sheet_to_custom(safe_payload), filename=f"{pfx}_safe.xlsx")

    # ChartML <c:chartSpace> must not match _SHEET_HINT_RE as <c> and passes cleanly
    chart_xml = (
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        "<c:chart><c:plotArea/></c:chart>"
        "</c:chartSpace>"
    )
    assert _SHEET_HINT_RE.search(chart_xml) is None
    with_chart = _build_minimal_xlsx_bytes({"xl/charts/chart1.xml": chart_xml.encode()})
    validate_xlsx_source(with_chart, filename="with_chart.xlsx")

    # Linear-time ReDoS safety on 20,000 NCName prefix tokens (< 0.1s)
    t0 = time.perf_counter()
    for malicious in ("<x-1:" * 20_000, "<ns.1:" * 20_000):
        for pat in (_SHEET_HINT_RE, _DIMENSION_REF_RE, _CELL_TAG_RE, _CELL_COORD_RE, _MERGE_CELL_REF_RE):
            assert pat.search(malicious) is None
    assert (time.perf_counter() - t0) < 0.1


def test_zip_xml_guard_rejects_uppercase_cells_and_non_c_row_children() -> None:
    """Uppercase <C/>, <ns-1:C r='XFD1048576'>, and >50k non-<c> <row> children are blocked."""
    upper_50k = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<sheetData><row r="1">' + (b"<C/>" * 50_001) + b"</row></sheetData></worksheet>"
            )
        },
        compression=zipfile.ZIP_STORED,
    )
    with pytest.raises(OpenDVError) as exc_upper_count:
        validate_xlsx_source(upper_50k, filename="upper_50k.xlsx")
    assert exc_upper_count.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    upper_coord = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<ns-1:worksheet xmlns:ns-1="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<ns-1:sheetData><ns-1:row r="1">'
                b'<ns-1:C r="XFD1048576" t="inlineStr"><ns-1:is><ns-1:t>boom</ns-1:t></ns-1:is></ns-1:C>'
                b"</ns-1:row></ns-1:sheetData></ns-1:worksheet>"
            )
        }
    )
    with pytest.raises(OpenDVError) as exc_upper_coord:
        validate_xlsx_source(upper_coord, filename="upper_coord.xlsx")
    assert exc_upper_coord.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    non_c_50k = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<sheetData><row r="1">' + (b"<x/>" * 50_001) + b"</row></sheetData></worksheet>"
            )
        },
        compression=zipfile.ZIP_STORED,
    )
    with pytest.raises(OpenDVError) as exc_non_c:
        validate_xlsx_source(non_c_50k, filename="non_c_50k.xlsx")
    assert exc_non_c.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    non_c_coord = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<ns-1:worksheet xmlns:ns-1="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<ns-1:sheetData><ns-1:row r="1">'
                b'<ns-1:x r="XFD1048576"/>'
                b"</ns-1:row></ns-1:sheetData></ns-1:worksheet>"
            )
        }
    )
    with pytest.raises(OpenDVError) as exc_non_c_coord:
        validate_xlsx_source(non_c_coord, filename="non_c_coord.xlsx")
    assert exc_non_c_coord.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    safe_upper = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<dimension ref="A1:B2"/>'
                b'<sheetData><row r="1"><C r="A1"><v>1</v></C></row></sheetData></worksheet>'
            )
        }
    )
    validate_xlsx_source(safe_upper, filename="safe_upper.xlsx")


def test_sidecar_unmatched_column_and_blank_sanitized_description(tmp_path: Path) -> None:
    """Missing column on a matched table increments unmatched_total; empty cleaned text is skipped."""
    sq_path = tmp_path / "orders.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY, amount REAL)")
        sc.execute("INSERT INTO orders VALUES (1, 10.5)")
        sc.commit()
    finally:
        sc.close()
    prof = profile_source("ord", "sqlite", str(sq_path))

    csv_bytes = (
        b"table_name,column_name,description\n"
        b"orders,order_id,Primary identifier for customer order\n"
        b"orders,nonexistent_col,Column absent from profiled table\n"
        b'orders,amount,"<b>   </b>"\n'
    )
    bundle, report = parse_sidecar_dictionaries([("dict.csv", csv_bytes)], prof.tables)
    assert report.matched_columns == 1
    assert report.unmatched_total == 1
    assert any("orders.nonexistent_col" in s for s in report.unmatched_sidecar_entries)
    assert [(e.column_name, e.raw_text) for e in bundle.entries] == [
        ("order_id", "Primary identifier for customer order")
    ]
