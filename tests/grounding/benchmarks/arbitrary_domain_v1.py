"""Deterministic 4-domain zero-PII benchmark corpus & 250-table scale generator (Phase 7)."""

from __future__ import annotations

import csv
import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import openpyxl  # type: ignore[import-untyped]
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.sources._containment_helpers import canonicalize_key_value, digest_scalar, normalize_salt

DOMAIN_IDS: tuple[str, ...] = (
    "ecommerce_fulfillment",
    "healthcare_ehr",
    "manufacturing_erp",
    "saas_billing",
)


@dataclass(frozen=True, slots=True)
class ArbitraryDomainFixture:
    """Self-contained fixture paths and ground-truth oracles for one benchmark domain."""

    domain_id: str
    source_kind: str
    primary_db_path: Path
    zero_fk_db_path: Path
    zero_fk_sources: tuple[tuple[str, str, Path], ...]
    order_details_db_path: Path | None
    wave2_paths: tuple[Path, ...]
    cross_source_paths: dict[str, Path]
    sidecar_paths: tuple[Path, ...]
    glossary_yaml: str
    gold_fks: tuple[tuple[str, tuple[str, ...], str, tuple[str, ...]], ...]
    gold_self_hierarchies: tuple[tuple[str, str, str], ...]
    gold_surrogate_traps: tuple[tuple[str, str], ...]
    gold_ap12_tables: frozenset[str]
    gold_row_classifications: dict[tuple[str, str], str]
    gold_projection_roles: dict[str, str]
    opaque_column_gold: tuple[tuple[str, str, str], ...]
    gold_graph_a: dict[str, Any]


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _build_ecommerce_domain(out_dir: Path, seed: int) -> ArbitraryDomainFixture:
    _ = seed
    dom_dir = out_dir / "ecommerce_fulfillment"
    dom_dir.mkdir(parents=True, exist_ok=True)

    primary_db = dom_dir / "ecommerce_fulfillment.sqlite"
    zerofk_db = dom_dir / "ecommerce_fulfillment_zerofk.sqlite"
    od_db = dom_dir / "ecommerce_order_details.sqlite"
    sidecar_csv = dom_dir / "ecommerce_sidecar.csv"

    ddl_with_fk = """
    PRAGMA foreign_keys = ON;
    CREATE TABLE customers (
        tenant_id TEXT NOT NULL,
        customer_id TEXT NOT NULL,
        cust_name TEXT NOT NULL,
        tier_cd TEXT NOT NULL,
        PRIMARY KEY (tenant_id, customer_id)
    );
    CREATE TABLE products (
        tenant_id TEXT NOT NULL,
        product_id TEXT NOT NULL,
        sku_code TEXT NOT NULL,
        unit_price REAL NOT NULL,
        PRIMARY KEY (tenant_id, product_id)
    );
    CREATE TABLE bundles (
        bundle_id TEXT PRIMARY KEY,
        bundle_name TEXT NOT NULL
    );
    CREATE TABLE ref_order_status (
        status_code TEXT PRIMARY KEY,
        status_label TEXT NOT NULL,
        sort_ord INTEGER NOT NULL
    );
    CREATE TABLE employees (
        emp_id INTEGER PRIMARY KEY,
        supervisor_id INTEGER,
        emp_name TEXT NOT NULL,
        FOREIGN KEY (supervisor_id) REFERENCES employees(emp_id)
    );
    CREATE TABLE orders (
        tenant_id TEXT NOT NULL,
        order_id TEXT NOT NULL,
        customer_id TEXT NOT NULL,
        status_code TEXT NOT NULL,
        priority_level INTEGER NOT NULL,
        seq_num INTEGER NOT NULL,
        order_total REAL NOT NULL,
        PRIMARY KEY (tenant_id, order_id),
        FOREIGN KEY (tenant_id, customer_id) REFERENCES customers(tenant_id, customer_id),
        FOREIGN KEY (status_code) REFERENCES ref_order_status(status_code)
    );
    CREATE TABLE order_items (
        tenant_id TEXT NOT NULL,
        order_id TEXT NOT NULL,
        line_no INTEGER NOT NULL,
        qty INTEGER NOT NULL,
        unit_amt REAL NOT NULL,
        PRIMARY KEY (tenant_id, order_id, line_no),
        FOREIGN KEY (tenant_id, order_id) REFERENCES orders(tenant_id, order_id)
    );
    CREATE TABLE product_bundles (
        tenant_id TEXT NOT NULL,
        product_id TEXT NOT NULL,
        bundle_id TEXT NOT NULL,
        PRIMARY KEY (tenant_id, product_id, bundle_id),
        FOREIGN KEY (tenant_id, product_id) REFERENCES products(tenant_id, product_id),
        FOREIGN KEY (bundle_id) REFERENCES bundles(bundle_id)
    );
    """

    ddl_zerofk = """
    CREATE TABLE customers (
        tenant_id TEXT NOT NULL,
        customer_id TEXT NOT NULL,
        cust_name TEXT NOT NULL,
        tier_cd TEXT NOT NULL,
        PRIMARY KEY (tenant_id, customer_id)
    );
    CREATE TABLE products (
        tenant_id TEXT NOT NULL,
        product_id TEXT NOT NULL,
        sku_code TEXT NOT NULL,
        unit_price REAL NOT NULL,
        PRIMARY KEY (tenant_id, product_id)
    );
    CREATE TABLE bundles (
        bundle_id TEXT PRIMARY KEY,
        bundle_name TEXT NOT NULL
    );
    CREATE TABLE ref_order_status (
        status_code TEXT PRIMARY KEY,
        status_label TEXT NOT NULL,
        sort_ord INTEGER NOT NULL
    );
    CREATE TABLE employees (
        emp_id INTEGER PRIMARY KEY,
        supervisor_id INTEGER,
        emp_name TEXT NOT NULL
    );
    CREATE TABLE orders (
        tenant_id TEXT NOT NULL,
        order_id TEXT NOT NULL,
        customer_id TEXT NOT NULL,
        status_code TEXT NOT NULL,
        priority_level INTEGER NOT NULL,
        seq_num INTEGER NOT NULL,
        order_total REAL NOT NULL,
        PRIMARY KEY (tenant_id, order_id)
    );
    CREATE TABLE order_items (
        tenant_id TEXT NOT NULL,
        order_id TEXT NOT NULL,
        line_no INTEGER NOT NULL,
        qty INTEGER NOT NULL,
        unit_amt REAL NOT NULL,
        PRIMARY KEY (tenant_id, order_id, line_no)
    );
    CREATE TABLE product_bundles (
        tenant_id TEXT NOT NULL,
        product_id TEXT NOT NULL,
        bundle_id TEXT NOT NULL,
        PRIMARY KEY (tenant_id, product_id, bundle_id)
    );
    """

    customers_rows = [
        (f"TEN-{t}", f"CUST-{c:04d}", f"Customer {t}-{c}", "GOLD" if c % 2 == 0 else "STD")
        for t in (1, 2)
        for c in range(1, 21)
    ]
    products_rows = [
        (f"TEN-{t}", f"PROD-{p:04d}", f"SKU-{t}-{p:03d}", round(12.5 + p * 1.25, 2))
        for t in (1, 2)
        for p in range(1, 16)
    ]
    bundles_rows = [(f"BND-{b:03d}", f"Bundle Pack {b}") for b in range(1, 16)]
    status_rows = [("NEW", "New Order", 1), ("PAID", "Paid Order", 2), ("SHIP", "Shipped", 3)]
    statuses = ["NEW", "PAID", "SHIP"]
    emp_rows = [
        (i, None if i <= 6 else ((i - 1) % 6) + 1, f"Associate {i:03d}")
        for i in range(1, 201)
    ]
    orders_rows = [
        (
            f"TEN-{((i - 1) % 2) + 1}",
            f"ORD-{i:05d}",
            f"CUST-{((i - 1) % 20) + 1:04d}",
            statuses[i % 3],
            (i % 5) + 1,
            i,
            round(45.0 + i * 3.5, 2),
        )
        for i in range(1, 61)
    ]
    item_rows = [
        (
            f"TEN-{((i - 1) % 2) + 1}",
            f"ORD-{i:05d}",
            ln,
            ln + 1,
            round(19.95 * ln, 2),
        )
        for i in range(1, 61)
        for ln in (1, 2)
    ]
    pb_rows = [
        (
            f"TEN-{((i - 1) % 2) + 1}",
            f"PROD-{((i - 1) % 15) + 1:04d}",
            f"BND-{((i - 1) % 15) + 1:03d}",
        )
        for i in range(1, 31)
    ]

    for db_p, ddl in ((primary_db, ddl_with_fk), (zerofk_db, ddl_zerofk)):
        if db_p.exists():
            db_p.unlink()
        conn = sqlite3.connect(db_p)
        try:
            conn.executescript(ddl)
            conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?)", customers_rows)
            conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", products_rows)
            conn.executemany("INSERT INTO bundles VALUES (?, ?)", bundles_rows)
            conn.executemany("INSERT INTO ref_order_status VALUES (?, ?, ?)", status_rows)
            conn.executemany("INSERT INTO employees VALUES (?, ?, ?)", emp_rows)
            conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", orders_rows)
            conn.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", item_rows)
            conn.executemany("INSERT INTO product_bundles VALUES (?, ?, ?)", pb_rows)
            conn.commit()
        finally:
            conn.close()

    # [Order Details] space-named variant DB
    if od_db.exists():
        od_db.unlink()
    od_conn = sqlite3.connect(od_db)
    try:
        od_conn.executescript(
            """
            CREATE TABLE Orders (OrderID TEXT PRIMARY KEY, OrderStatus TEXT NOT NULL, OrderDate TEXT NOT NULL);
            CREATE TABLE Products (ProductID TEXT PRIMARY KEY, ProductName TEXT NOT NULL);
            CREATE TABLE [Order Details] (
                OrderID TEXT NOT NULL,
                ProductID TEXT NOT NULL,
                UnitPrice REAL NOT NULL,
                Quantity INTEGER NOT NULL,
                PRIMARY KEY (OrderID, ProductID)
            );
            """
        )
        od_conn.executemany(
            "INSERT INTO Orders VALUES (?, ?, ?)",
            [(f"ORD-{1000 + i}", "OPEN", f"2026-01-{(i % 28) + 1:02d}") for i in range(1, 15)],
        )
        od_conn.executemany(
            "INSERT INTO Products VALUES (?, ?)",
            [(f"PRD-{i:03d}", f"Item {i}") for i in range(1, 12)],
        )
        od_conn.executemany(
            "INSERT INTO [Order Details] VALUES (?, ?, ?, ?)",
            [(f"ORD-{1000 + i}", f"PRD-{((i - 1) % 11) + 1:03d}", 14.5 + i, 2 + (i % 4)) for i in range(1, 15)],
        )
        od_conn.commit()
    finally:
        od_conn.close()

    _write_csv(
        sidecar_csv,
        ["table_name", "column_name", "description"],
        [
            ["customers", "tenant_id", "Multi-tenant ecommerce organization partition identifier."],
            ["customers", "customer_id", "Unique customer account identifier within tenant."],
            ["customers", "cust_name", "Registered retail customer display name."],
            ["orders", "order_id", "Unique customer purchase order identifier within tenant."],
            ["orders", "order_total", "Gross monetary order total amount."],
            ["order_items", "line_no", "Sequential line item index within purchase order."],
            ["products", "sku_code", "Merchant catalog stock keeping unit code."],
            ["employees", "supervisor_id", "Direct reporting manager employee identifier."],
        ],
    )

    glossary_yaml = """version: 1
terms:
  customer:
    label: Customer
    definition: Retail customer organization or buyer placing ecommerce orders.
    aliases: [customers, cust_name]
    kind: entity
  customer_id:
    label: Customer ID
    definition: Unique customer account identifier within tenant.
    aliases: [customer_id]
    kind: identifier
    domain_entity: customer
    identifies: customer
    identifier_scope: enterprise_sor
  tenant_id:
    label: Tenant ID
    definition: Multi-tenant ecommerce organization partition identifier.
    aliases: [tenant_id]
    kind: identifier
  sales_order:
    label: Sales Order
    definition: Commercial ecommerce purchase order submitted by a customer.
    aliases: [orders, order]
    kind: event
  order_id:
    label: Order ID
    definition: Unique customer purchase order identifier.
    aliases: [order_id]
    kind: identifier
    domain_entity: sales_order
    identifies: sales_order
    identifier_scope: enterprise_sor
  product:
    label: Product
    definition: Merchandising product catalog item available for purchase.
    aliases: [products, sku_code]
    kind: entity
  product_id:
    label: Product ID
    definition: Unique catalog product identifier.
    aliases: [product_id]
    kind: identifier
    domain_entity: product
    identifies: product
    identifier_scope: enterprise_sor
  bundle:
    label: Bundle
    definition: Promotional merchandise bundle package grouping products.
    aliases: [bundles, bundle_id]
    kind: entity
  employee:
    label: Employee
    definition: Internal fulfillment and operations staff member.
    aliases: [employees, emp_id, emp_name]
    kind: entity
  order_status:
    label: Order Status
    definition: Lifecycle fulfillment status classification code for orders.
    aliases: [status_code, ref_order_status]
    kind: code
  order_total:
    label: Order Total
    definition: Monetary total amount of the sales order.
    aliases: [order_total, unit_price, unit_amt]
    kind: quantity_measure
    domain_entity: sales_order
"""

    return ArbitraryDomainFixture(
        domain_id="ecommerce_fulfillment",
        source_kind="sqlite",
        primary_db_path=primary_db,
        zero_fk_db_path=zerofk_db,
        zero_fk_sources=(("ecommerce_fulfillment", "sqlite", zerofk_db),),
        order_details_db_path=od_db,
        wave2_paths=(),
        cross_source_paths={},
        sidecar_paths=(sidecar_csv,),
        glossary_yaml=glossary_yaml,
        gold_fks=(
            ("orders", ("tenant_id", "customer_id"), "customers", ("tenant_id", "customer_id")),
            ("orders", ("status_code",), "ref_order_status", ("status_code",)),
            ("order_items", ("tenant_id", "order_id"), "orders", ("tenant_id", "order_id")),
            ("product_bundles", ("tenant_id", "product_id"), "products", ("tenant_id", "product_id")),
            ("product_bundles", ("bundle_id",), "bundles", ("bundle_id",)),
        ),
        gold_self_hierarchies=(("employees", "supervisor_id", "emp_id"),),
        gold_surrogate_traps=(("orders", "priority_level"), ("orders", "seq_num")),
        gold_ap12_tables=frozenset({"ref_order_status"}),
        gold_row_classifications={
            ("customers", "tenant_id"): "row6_bk",
            ("customers", "customer_id"): "row6_bk",
            ("customers", "cust_name"): "row9_attr",
            ("orders", "order_total"): "row9_attr",
            ("ref_order_status", "status_code"): "ap12_enum",
        },
        gold_projection_roles={
            "customers": "hub",
            "products": "hub",
            "bundles": "hub",
            "employees": "hub",
            "orders": "hub",
            "order_items": "mas",
            "product_bundles": "junction",
            "ref_order_status": "ap12",
        },
        opaque_column_gold=(),
        gold_graph_a={
            "concepts": {"Customer", "SalesOrder", "Product", "Bundle", "Employee"},
            "enums": {"RefOrderStatus"},
            "has_composite_bindings": True,
        },
    )


def _build_healthcare_domain(out_dir: Path, seed: int) -> ArbitraryDomainFixture:
    _ = seed
    dom_dir = out_dir / "healthcare_ehr"
    dom_dir.mkdir(parents=True, exist_ok=True)
    primary_db = dom_dir / "healthcare_ehr.duckdb"
    zerofk_db = dom_dir / "healthcare_ehr_zerofk.duckdb"
    sidecar_xlsx = dom_dir / "healthcare_sidecar.xlsx"

    for db_p in (primary_db, zerofk_db):
        if db_p.exists():
            db_p.unlink()

    def _populate(db_path: Path, *, with_fks: bool) -> None:
        conn = duckdb.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE patients (
                    patient_id VARCHAR PRIMARY KEY,
                    birth_year INTEGER NOT NULL,
                    sex_cd VARCHAR NOT NULL
                );
                CREATE TABLE providers (
                    provider_id INTEGER PRIMARY KEY,
                    supervisor_provider_id INTEGER,
                    specialty_cd VARCHAR NOT NULL
                );
                CREATE TABLE diagnoses (
                    icd_code VARCHAR NOT NULL,
                    icd_version INTEGER NOT NULL,
                    short_desc VARCHAR NOT NULL,
                    PRIMARY KEY (icd_code, icd_version)
                );
                CREATE TABLE ref_encounter_status (
                    status_code VARCHAR PRIMARY KEY,
                    status_label VARCHAR NOT NULL
                );
                """
            )
            if with_fks:
                conn.execute(
                    """
                    CREATE TABLE encounters (
                        encounter_id VARCHAR PRIMARY KEY,
                        patient_id VARCHAR NOT NULL REFERENCES patients(patient_id),
                        provider_id INTEGER NOT NULL REFERENCES providers(provider_id),
                        status_cd VARCHAR NOT NULL REFERENCES ref_encounter_status(status_code),
                        f_042 INTEGER NOT NULL,
                        enc_wt DOUBLE NOT NULL
                    );
                    CREATE TABLE encounter_diagnoses (
                        encounter_id VARCHAR NOT NULL REFERENCES encounters(encounter_id),
                        icd_code VARCHAR NOT NULL,
                        icd_version INTEGER NOT NULL,
                        dx_cd VARCHAR NOT NULL,
                        PRIMARY KEY (encounter_id, icd_code, icd_version),
                        FOREIGN KEY (icd_code, icd_version) REFERENCES diagnoses(icd_code, icd_version)
                    );
                    """
                )
            else:
                conn.execute(
                    """
                    CREATE TABLE encounters (
                        encounter_id VARCHAR PRIMARY KEY,
                        patient_id VARCHAR NOT NULL,
                        provider_id INTEGER NOT NULL,
                        status_cd VARCHAR NOT NULL,
                        f_042 INTEGER NOT NULL,
                        enc_wt DOUBLE NOT NULL
                    );
                    CREATE TABLE encounter_diagnoses (
                        encounter_id VARCHAR NOT NULL,
                        icd_code VARCHAR NOT NULL,
                        icd_version INTEGER NOT NULL,
                        dx_cd VARCHAR NOT NULL,
                        PRIMARY KEY (encounter_id, icd_code, icd_version)
                    );
                    """
                )
            conn.execute(
                "COMMENT ON TABLE encounters IS 'Clinical inpatient and outpatient encounter events';"
            )
            conn.execute(
                "COMMENT ON COLUMN encounters.patient_id IS 'Patient medical record reference identifier';"
            )
            conn.executemany(
                "INSERT INTO patients VALUES (?, ?, ?)",
                [(f"PAT-{i:04d}", 1960 + (i % 10), "F" if i % 2 == 0 else "M") for i in range(1, 31)],
            )
            conn.executemany(
                "INSERT INTO providers VALUES (?, ?, ?)",
                [
                    (i, None if i <= 6 else ((i - 1) % 6) + 1, "CARD" if i % 2 == 0 else "IM")
                    for i in range(1, 61)
                ],
            )
            conn.executemany(
                "INSERT INTO diagnoses VALUES (?, ?, ?)",
                [(f"I{10 + i}", 10, f"Condition {i}") for i in range(1, 21)],
            )
            conn.executemany(
                "INSERT INTO ref_encounter_status VALUES (?, ?)",
                [("OPEN", "Open Visit"), ("DISC", "Discharged"), ("CANC", "Cancelled")],
            )
            st_vals = ["OPEN", "DISC", "CANC"]
            conn.executemany(
                "INSERT INTO encounters VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        f"ENC-{i:05d}",
                        f"PAT-{((i - 1) % 30) + 1:04d}",
                        ((i - 1) % 20) + 1,
                        st_vals[i % 3],
                        115 + (i % 25),
                        65.0 + (i % 30),
                    )
                    for i in range(1, 61)
                ],
            )
            conn.executemany(
                "INSERT INTO encounter_diagnoses VALUES (?, ?, ?, ?)",
                [
                    (
                        f"ENC-{i:05d}",
                        f"I{10 + ((i - 1) % 20) + 1}",
                        10,
                        f"DX-{((i - 1) % 20) + 1}",
                    )
                    for i in range(1, 61)
                ],
            )
        finally:
            conn.close()

    _populate(primary_db, with_fks=True)
    _populate(zerofk_db, with_fks=False)

    # Multi-sheet .xlsx sidecar with Cover sheet, merged header, offset row 3, schema.table & DF boilerplate
    wb = openpyxl.Workbook()
    cover = wb.active
    cover.title = "Cover"
    cover.append(["Clinical EHR Data Dictionary", "v1.0"])
    cover.append(["Prepared for arbitrary domain grounding"])
    ws = wb.create_sheet("Data Dictionary")
    ws.append(["Enterprise Clinical EHR Warehouse Metadata"])
    ws.append(["Synchronized nightly from source catalog"])
    ws.append(["Table", "Column", "Description"])
    boiler = "Enterprise hospital clinical warehouse column synchronized nightly."
    rows = [
        ("main.patients", "patient_id", f"{boiler} Unique synthetic patient medical record identifier."),
        ("main.patients", "birth_year", f"{boiler} Patient calendar birth year."),
        ("main.patients", "sex_cd", f"{boiler} Administrative biological sex classification code."),
        ("main.providers", "provider_id", f"{boiler} Attending clinician provider identifier."),
        ("main.providers", "supervisor_provider_id", f"{boiler} Supervising department chief clinician identifier."),
        ("main.providers", "specialty_cd", f"{boiler} Clinical medical specialty classification code."),
        ("main.diagnoses", "icd_code", f"{boiler} International classification of diseases diagnosis code."),
        ("main.diagnoses", "icd_version", f"{boiler} ICD coding revision version number."),
        ("main.diagnoses", "short_desc", f"{boiler} Short clinical diagnosis summary text."),
        ("main.encounters", "encounter_id", f"{boiler} Unique hospital clinical encounter identifier."),
        ("main.encounters", "patient_id", f"{boiler} Reference to patient medical record."),
        ("main.encounters", "provider_id", f"{boiler} Reference to attending clinician provider."),
        ("main.encounters", "status_cd", f"{boiler} Encounter admission discharge status code."),
        ("main.encounters", "f_042", f"{boiler} Systolic arterial blood pressure measurement in millimeters of mercury."),
        ("main.encounters", "enc_wt", f"{boiler} Recorded patient body weight mass in kilograms during encounter."),
        ("main.encounter_diagnoses", "dx_cd", f"{boiler} Primary clinical diagnosis classification code assigned to encounter."),
    ]
    start_row = 4
    for idx, (tbl_n, col_n, desc) in enumerate(rows):
        ws.append([tbl_n, col_n, desc])
    # Merge first two cells in column A for patients to exercise openpyxl merged-cell fill!
    ws.merge_cells(start_row=start_row, start_column=1, end_row=start_row + 2, end_column=1)
    wb.save(sidecar_xlsx)
    wb.close()

    glossary_yaml = """version: 1
terms:
  patient:
    label: Patient
    definition: Clinical patient receiving medical care during healthcare encounters.
    aliases: [patients, patient_id]
    kind: entity
  provider:
    label: Healthcare Provider
    definition: Licensed clinician or physician delivering clinical care.
    aliases: [providers, provider_id]
    kind: entity
  encounter:
    label: Clinical Encounter
    definition: Inpatient or outpatient hospital visit encounter.
    aliases: [encounters, encounter_id]
    kind: event
  diagnosis:
    label: Clinical Diagnosis
    definition: ICD coded clinical medical diagnosis entry.
    aliases: [diagnoses, icd_code, dx_cd]
    kind: code
  icd_version:
    label: ICD Version
    definition: ICD coding revision version number.
    aliases: [icd_version]
    kind: code
    domain_entity: diagnosis
  systolic_blood_pressure:
    label: Systolic Blood Pressure
    definition: Systolic arterial blood pressure measurement in millimeters of mercury.
    aliases: [systolic_bp, blood_pressure_mmhg]
    kind: quantity_measure
    domain_entity: encounter
  patient_body_weight:
    label: Patient Body Weight
    definition: Recorded patient body weight mass in kilograms during encounter.
    aliases: [body_weight_kg, weight_kg]
    kind: quantity_measure
    domain_entity: encounter
  encounter_status:
    label: Encounter Status
    definition: Clinical encounter workflow status classification code.
    aliases: [status_cd, ref_encounter_status]
    kind: code
  patient_birth_year:
    label: Patient Birth Year
    definition: Patient calendar birth year demographic attribute.
    aliases: [birth_year]
    kind: attribute
    domain_entity: patient
"""

    return ArbitraryDomainFixture(
        domain_id="healthcare_ehr",
        source_kind="duckdb",
        primary_db_path=primary_db,
        zero_fk_db_path=zerofk_db,
        zero_fk_sources=(("healthcare_ehr", "duckdb", zerofk_db),),
        order_details_db_path=None,
        wave2_paths=(),
        cross_source_paths={},
        sidecar_paths=(sidecar_xlsx,),
        glossary_yaml=glossary_yaml,
        gold_fks=(
            ("encounters", ("patient_id",), "patients", ("patient_id",)),
            ("encounters", ("provider_id",), "providers", ("provider_id",)),
            ("encounters", ("status_cd",), "ref_encounter_status", ("status_code",)),
            ("encounter_diagnoses", ("encounter_id",), "encounters", ("encounter_id",)),
            ("encounter_diagnoses", ("icd_code", "icd_version"), "diagnoses", ("icd_code", "icd_version")),
        ),
        gold_self_hierarchies=(("providers", "supervisor_provider_id", "provider_id"),),
        gold_surrogate_traps=(),
        gold_ap12_tables=frozenset({"ref_encounter_status"}),
        gold_row_classifications={
            ("patients", "patient_id"): "row6_bk",
            ("patients", "birth_year"): "row9_attr",
            ("encounters", "f_042"): "row9_attr",
            ("ref_encounter_status", "status_code"): "ap12_enum",
        },
        gold_projection_roles={
            "patients": "hub",
            "providers": "hub",
            "diagnoses": "hub",
            "encounters": "hub",
            "encounter_diagnoses": "junction",
            "ref_encounter_status": "ap12",
        },
        opaque_column_gold=(
            ("encounters", "f_042", "systolic_blood_pressure"),
            ("encounters", "enc_wt", "patient_body_weight"),
            ("encounter_diagnoses", "dx_cd", "diagnosis"),
        ),
        gold_graph_a={
            "concepts": {"Patient", "HealthcareProvider", "ClinicalEncounter", "ClinicalDiagnosis"},
            "enums": {"RefEncounterStatus"},
            "has_composite_bindings": True,
        },
    )


def _write_parquet_with_meta(
    path: Path,
    table_desc: str,
    columns: list[tuple[str, pa.DataType, list[Any], dict[str, str]]],
) -> None:
    fields: list[pa.Field] = []
    arrays: list[pa.Array] = []
    for col_name, dtype, values, meta in columns:
        f_meta = {k.encode("utf-8"): v.encode("utf-8") for k, v in meta.items()}
        fields.append(pa.field(col_name, dtype, metadata=f_meta))
        arrays.append(pa.array(values, type=dtype))
    schema = pa.schema(fields, metadata={b"description": table_desc.encode("utf-8")})
    tbl = pa.Table.from_arrays(arrays, schema=schema)
    pq.write_table(tbl, str(path))


def _build_manufacturing_domain(out_dir: Path, seed: int) -> ArbitraryDomainFixture:
    _ = seed
    dom_dir = out_dir / "manufacturing_erp"
    dom_dir.mkdir(parents=True, exist_ok=True)
    pq_dir = dom_dir / "parquet"
    pq_dir.mkdir(parents=True, exist_ok=True)
    sidecar_md = dom_dir / "manufacturing_sidecar.md"

    _write_parquet_with_meta(
        pq_dir / "plants.parquet",
        "Manufacturing plant sites",
        [
            ("plant_id", pa.string(), [f"PLT-{i:02d}" for i in range(1, 21)], {"is_pk": "true", "description": "Plant facility primary identifier"}),
            ("plant_name", pa.string(), [f"Plant Site {i}" for i in range(1, 21)], {"description": "Facility location name"}),
        ],
    )
    _write_parquet_with_meta(
        pq_dir / "inspectors.parquet",
        "Quality control inspectors",
        [
            ("inspector_id", pa.int64(), list(range(1, 31)), {"is_pk": "true", "description": "Quality inspector employee ID"}),
            ("badge_no", pa.string(), [f"INSP-{i:03d}" for i in range(1, 31)], {"description": "Badge code"}),
        ],
    )
    _write_parquet_with_meta(
        pq_dir / "ref_uom.parquet",
        "Unit of measure lookup",
        [
            ("uom_code", pa.string(), ["EA", "KG", "M", "L"], {"is_pk": "true", "description": "Unit of measure code"}),
            ("uom_label", pa.string(), ["Each", "Kilogram", "Meter", "Liter"], {"description": "Unit display label"}),
        ],
    )
    _write_parquet_with_meta(
        pq_dir / "materials.parquet",
        "Bill of materials part catalog",
        [
            ("material_id", pa.string(), [f"MAT-{i:04d}" for i in range(1, 41)], {"is_pk": "true", "description": "Material catalog key"}),
            ("matnr", pa.string(), [f"SAP-MAT-{i:04d}" for i in range(1, 41)], {"description": "SAP material master number SKU identifier"}),
            ("werks", pa.string(), [f"PLT-{((i - 1) % 20) + 1:02d}" for i in range(1, 41)], {"description": "Manufacturing plant facility site code"}),
            ("uom_cd", pa.string(), [["EA", "KG", "M", "L"][i % 4] for i in range(1, 41)], {"description": "Base unit of measure code"}),
        ],
    )
    _write_parquet_with_meta(
        pq_dir / "bom_components.parquet",
        "Recursive bill of materials hierarchy",
        [
            ("comp_id", pa.int64(), list(range(1001, 1081)), {"is_pk": "true", "description": "BOM component identifier"}),
            ("parent_comp_id", pa.int64(), [None if i <= 5 else 1000 + ((i - 1) % 5) + 1 for i in range(1, 81)], {"description": "Parent assembly component identifier"}),
            ("material_id", pa.string(), [f"MAT-{((i - 1) % 40) + 1:04d}" for i in range(1, 81)], {"description": "Component material reference"}),
        ],
    )
    insp_fk: list[int | None] = [((i % 10) + 21) if i % 7 == 0 else None for i in range(1, 221)]
    _write_parquet_with_meta(
        pq_dir / "work_orders.parquet",
        "Shop floor production work orders",
        [
            ("wo_id", pa.string(), [f"WO-{i:05d}" for i in range(1, 221)], {"is_pk": "true", "description": "Production work order ID"}),
            ("material_id", pa.string(), [f"MAT-{((i - 1) % 40) + 1:04d}" for i in range(1, 221)], {"description": "Target produced material ID"}),
            ("inspector_id", pa.int64(), insp_fk, {"description": "Assigned quality control inspector identifier"}),
            ("bwart", pa.string(), ["101" if i % 2 == 0 else "261" for i in range(1, 221)], {"description": "Goods inventory movement type code"}),
            ("menge", pa.float64(), [round(10.25 + (i % 50) * 0.35, 2) for i in range(1, 221)], {"description": "Production order output quantity produced"}),
        ],
    )

    sidecar_md.write_text(
        "\n".join(
            [
                "# Manufacturing ERP Sidecar Dictionary",
                "",
                "| table_name | column_name | description |",
                "|---|---|---|",
                "| materials | matnr | SAP material master number SKU identifier for manufactured parts |",
                "| materials | werks | Manufacturing plant facility code linking to plant site |",
                "| work_orders | bwart | Goods inventory movement type code in ERP |",
                "| work_orders | menge | Production order output quantity produced in base units |",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    glossary_yaml = """version: 1
terms:
  plant:
    label: Manufacturing Plant
    definition: Physical manufacturing plant facility site.
    aliases: [plants, plant_id]
    kind: entity
  material_sku:
    label: Material Master SKU
    definition: SAP material master number SKU identifier for manufactured parts.
    aliases: [materials, material_id]
    kind: identifier
    domain_entity: material
  material:
    label: Material Part
    definition: Manufactured or raw industrial part in bill of materials.
    aliases: [materials, material_id]
    kind: entity
  bom_component:
    label: BOM Component
    definition: Recursive bill of materials component item.
    aliases: [bom_components, comp_id]
    kind: entity
  work_order:
    label: Production Work Order
    definition: Shop floor production work order manufacturing materials.
    aliases: [work_orders, wo_id]
    kind: event
  work_order_id:
    label: Work Order ID
    definition: Production work order unique identifier.
    aliases: [wo_id]
    kind: identifier
    domain_entity: work_order
    identifies: work_order
    identifier_scope: enterprise_sor
  inspector:
    label: Quality Inspector
    definition: Quality control inspector reviewing production work orders.
    aliases: [inspectors, inspector_id]
    kind: entity
  goods_movement_type:
    label: Goods Movement Type
    definition: Goods inventory movement type code in ERP.
    aliases: [movement_type]
    kind: code
  production_quantity:
    label: Production Quantity
    definition: Production order output quantity produced in base units.
    aliases: [output_qty]
    kind: quantity_measure
    domain_entity: work_order
  unit_of_measure:
    label: Unit of Measure
    definition: Standard unit of measure code for quantities.
    aliases: [ref_uom, uom_cd, uom_code]
    kind: code
"""

    pq_sources = tuple(
        (f"mfg_{name}", "parquet", pq_dir / f"{name}.parquet")
        for name in ("plants", "inspectors", "ref_uom", "materials", "bom_components", "work_orders")
    )

    return ArbitraryDomainFixture(
        domain_id="manufacturing_erp",
        source_kind="parquet",
        primary_db_path=pq_dir,
        zero_fk_db_path=pq_dir,
        zero_fk_sources=pq_sources,
        order_details_db_path=None,
        wave2_paths=(),
        cross_source_paths={},
        sidecar_paths=(sidecar_md,),
        glossary_yaml=glossary_yaml,
        gold_fks=(
            ("materials", ("werks",), "plants", ("plant_id",)),
            ("materials", ("uom_cd",), "ref_uom", ("uom_code",)),
            ("bom_components", ("material_id",), "materials", ("material_id",)),
            ("work_orders", ("material_id",), "materials", ("material_id",)),
            ("work_orders", ("inspector_id",), "inspectors", ("inspector_id",)),
        ),
        gold_self_hierarchies=(("bom_components", "parent_comp_id", "comp_id"),),
        gold_surrogate_traps=(),
        gold_ap12_tables=frozenset({"ref_uom"}),
        gold_row_classifications={
            ("plants", "plant_id"): "row6_bk",
            ("work_orders", "menge"): "row9_attr",
            ("ref_uom", "uom_code"): "ap12_enum",
        },
        gold_projection_roles={
            "plants": "hub",
            "inspectors": "hub",
            "materials": "hub",
            "bom_components": "hub",
            "work_orders": "hub",
            "ref_uom": "ap12",
        },
        opaque_column_gold=(
            ("materials", "matnr", "material_sku"),
            ("materials", "werks", "plant"),
            ("work_orders", "bwart", "goods_movement_type"),
            ("work_orders", "menge", "production_quantity"),
        ),
        gold_graph_a={
            "concepts": {"ManufacturingPlant", "MaterialPart", "ProductionWorkOrder", "QualityInspector"},
            "enums": {"RefUom"},
            "has_composite_bindings": False,
        },
    )


def _build_saas_domain(out_dir: Path, seed: int) -> ArbitraryDomainFixture:
    _ = seed
    dom_dir = out_dir / "saas_billing"
    dom_dir.mkdir(parents=True, exist_ok=True)
    primary_db = dom_dir / "saas_billing.sqlite"
    zerofk_db = dom_dir / "saas_billing_zerofk.sqlite"
    sidecar_csv = dom_dir / "saas_sidecar.csv"
    erp_pq = dom_dir / "erp_orders.parquet"
    crm_csv = dom_dir / "crm_customers.csv"
    w2_contacts = dom_dir / "crm_contacts.csv"
    w2_alt_map = dom_dir / "alt_account_map.csv"

    ddl_fk = """
    PRAGMA foreign_keys = ON;
    CREATE TABLE ref_plan_tier (
        tier_code TEXT PRIMARY KEY,
        tier_label TEXT NOT NULL
    );
    CREATE TABLE accounts (
        account_id TEXT PRIMARY KEY,
        org_name TEXT NOT NULL,
        tier_code TEXT NOT NULL,
        FOREIGN KEY (tier_code) REFERENCES ref_plan_tier(tier_code)
    );
    CREATE TABLE account_owner (
        owner_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL,
        role_code TEXT NOT NULL,
        FOREIGN KEY (account_id) REFERENCES accounts(account_id)
    );
    CREATE TABLE subscriptions (
        sub_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL,
        plan_code TEXT NOT NULL,
        mrr_amt REAL NOT NULL,
        ccy_code TEXT NOT NULL,
        FOREIGN KEY (account_id) REFERENCES accounts(account_id),
        FOREIGN KEY (plan_code) REFERENCES ref_plan_tier(tier_code)
    );
    """
    ddl_nofk = """
    CREATE TABLE ref_plan_tier (
        tier_code TEXT PRIMARY KEY,
        tier_label TEXT NOT NULL
    );
    CREATE TABLE accounts (
        account_id TEXT PRIMARY KEY,
        org_name TEXT NOT NULL,
        tier_code TEXT NOT NULL
    );
    CREATE TABLE account_owner (
        owner_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL,
        role_code TEXT NOT NULL
    );
    CREATE TABLE subscriptions (
        sub_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL,
        plan_code TEXT NOT NULL,
        mrr_amt REAL NOT NULL,
        ccy_code TEXT NOT NULL
    );
    """
    tier_rows = [("FREE", "Free"), ("PRO", "Professional"), ("ENT", "Enterprise")]
    tiers = ["FREE", "PRO", "ENT"]
    acct_rows = [(f"ACC-{i:04d}", f"Org {i}", tiers[i % 3]) for i in range(1, 25)]
    owner_rows = [(f"OWN-{i:04d}", f"ACC-{i:04d}", "CSM") for i in range(1, 25)]
    sub_rows = [
        (f"SUB-{i:04d}", f"ACC-{((i - 1) % 24) + 1:04d}", tiers[i % 3], 99.0 + i * 10.0, "USD")
        for i in range(1, 41)
    ]

    for db_p, ddl in ((primary_db, ddl_fk), (zerofk_db, ddl_nofk)):
        if db_p.exists():
            db_p.unlink()
        conn = sqlite3.connect(db_p)
        try:
            conn.executescript(ddl)
            conn.executemany("INSERT INTO ref_plan_tier VALUES (?, ?)", tier_rows)
            conn.executemany("INSERT INTO accounts VALUES (?, ?, ?)", acct_rows)
            conn.executemany("INSERT INTO account_owner VALUES (?, ?, ?)", owner_rows)
            conn.executemany("INSERT INTO subscriptions VALUES (?, ?, ?, ?, ?)", sub_rows)
            conn.commit()
        finally:
            conn.close()

    _write_csv(
        sidecar_csv,
        ["table_name", "column_name", "description"],
        [
            ["accounts", "account_id", "SaaS customer tenant organization account ID."],
            ["account_owner", "owner_id", "Account owner party role assigned to manage account."],
            ["subscriptions", "mrr_amt", "Monthly recurring subscription revenue amount."],
            ["subscriptions", "ccy_code", "ISO 4217 billing currency code."],
        ],
    )
    _write_csv(
        crm_csv,
        ["crm_cust_id", "account_id", "segment_cd"],
        [[f"CRM-{i:04d}", f"ACC-{i:04d}", "MID" if i % 2 == 0 else "ENT"] for i in range(1, 25)],
    )
    _write_parquet_with_meta(
        erp_pq,
        "Cross-source ERP billing invoices",
        [
            ("erp_order_id", pa.string(), [f"EORD-{i:04d}" for i in range(1, 25)], {"is_pk": "true"}),
            ("account_id", pa.string(), [f"ACC-{i:04d}" for i in range(1, 25)], {}),
            ("invoice_amt", pa.float64(), [150.0 + i for i in range(1, 25)], {}),
        ],
    )
    _write_csv(
        w2_contacts,
        ["contact_id", "account_id", "role_title"],
        [[f"CNT-{i:04d}", f"ACC-{i:04d}", "Billing Admin"] for i in range(1, 15)],
    )
    _write_csv(
        w2_alt_map,
        ["legacy_acct_ref", "account_id", "region_tag"],
        [[f"LEG-{i:04d}", f"ACC-{i:04d}", "US-EAST"] for i in range(1, 15)],
    )

    glossary_yaml = """version: 1
terms:
  account:
    label: Account
    definition: SaaS customer organization account entity.
    aliases: [accounts, account_id, org_name]
    kind: entity
  account_owner:
    label: Account Owner
    definition: Account owner party role assigned to manage customer account.
    aliases: [account_owner, owner_id]
    kind: party_role
    played_by: account
    role: OwnerRole
  subscription:
    label: Subscription
    definition: Recurring SaaS billing subscription agreement.
    aliases: [subscriptions, sub_id]
    kind: agreement
  plan_tier:
    label: Plan Tier
    definition: Commercial SaaS subscription tier classification code.
    aliases: [ref_plan_tier, tier_code, plan_code]
    kind: code
  mrr_amount:
    label: Monthly Recurring Revenue
    definition: Monthly recurring subscription revenue amount.
    aliases: [mrr_amt]
    kind: quantity_measure
    domain_entity: subscription
"""

    return ArbitraryDomainFixture(
        domain_id="saas_billing",
        source_kind="sqlite",
        primary_db_path=primary_db,
        zero_fk_db_path=zerofk_db,
        zero_fk_sources=(("saas_billing", "sqlite", zerofk_db),),
        order_details_db_path=None,
        wave2_paths=(w2_contacts, w2_alt_map),
        cross_source_paths={"erp_orders": erp_pq, "crm_customers": crm_csv},
        sidecar_paths=(sidecar_csv,),
        glossary_yaml=glossary_yaml,
        gold_fks=(
            ("accounts", ("tier_code",), "ref_plan_tier", ("tier_code",)),
            ("account_owner", ("account_id",), "accounts", ("account_id",)),
            ("subscriptions", ("account_id",), "accounts", ("account_id",)),
            ("subscriptions", ("plan_code",), "ref_plan_tier", ("tier_code",)),
        ),
        gold_self_hierarchies=(),
        gold_surrogate_traps=(),
        gold_ap12_tables=frozenset({"ref_plan_tier"}),
        gold_row_classifications={
            ("accounts", "account_id"): "row6_bk",
            ("subscriptions", "mrr_amt"): "row9_attr",
            ("ref_plan_tier", "tier_code"): "ap12_enum",
        },
        gold_projection_roles={
            "accounts": "hub",
            "account_owner": "party_role",
            "subscriptions": "hub",
            "ref_plan_tier": "ap12",
        },
        opaque_column_gold=(),
        gold_graph_a={
            "concepts": {"Account", "Subscription"},
            "enums": {"RefPlanTier"},
            "has_composite_bindings": False,
        },
    )


def generate_domain_corpus(
    domain_id: str,
    out_dir: Path,
    *,
    seed: int = 20261128,
) -> ArbitraryDomainFixture:
    """Deterministically generate one zero-PII benchmark domain corpus into out_dir."""
    builders = {
        "ecommerce_fulfillment": _build_ecommerce_domain,
        "healthcare_ehr": _build_healthcare_domain,
        "manufacturing_erp": _build_manufacturing_domain,
        "saas_billing": _build_saas_domain,
    }
    if domain_id not in builders:
        raise ValueError(f"Unknown arbitrary benchmark domain_id: {domain_id!r}")
    return builders[domain_id](Path(out_dir), seed)


def generate_all_domains(
    base_dir: Path,
    *,
    seed: int = 20261128,
) -> dict[str, ArbitraryDomainFixture]:
    """Generate all 4 benchmark domains into base_dir."""
    return {d: generate_domain_corpus(d, base_dir, seed=seed) for d in DOMAIN_IDS}


def generate_scale_250_catalog(
    out_dir: Path | None = None,
    *,
    table_count: int = 250,
    cols_per_table: int = 20,
    salt: str = "scale-250-salt",
) -> tuple[
    list[SourceProfile],
    dict[str, list[dict[str, Any]]],
    dict[str, bool],
    dict[str, dict[str, list[int]]],
    dict[str, CatalogDescriptionBundle],
    str,
]:
    """Generate a deterministic 250-table, 5,000-column multi-domain scale catalog in memory."""
    _ = out_dir
    salt_bytes = normalize_salt(salt)
    tables: list[TableProfile] = []
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    sample_flags: dict[str, bool] = {}
    digests_by_table: dict[str, dict[str, list[int]]] = {}
    desc_entries: list[RawDescriptionEntry] = []

    parent_count = max(10, table_count // 5)
    boiler = "Enterprise multi-domain warehouse column synchronized nightly."
    shared_attr_names = [f"metric_attr_{a:02d}" for a in range(cols_per_table - 4)]

    for t_idx in range(table_count):
        tid = f"scale:tbl_{t_idx:03d}"
        tname = f"tbl_{t_idx:03d}"
        is_parent = t_idx < parent_count
        is_composite = (t_idx % 5) == 0
        parent_idx = t_idx % parent_count
        cols: list[ColumnProfile] = []

        if is_composite:
            cols.append(
                ColumnProfile(
                    col_name="tenant_id",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=True,
                    pk_ord=1,
                    null_ratio=0.0,
                    distinct_count_est=5,
                    sample_values=["T1", "T2", "T3", "T4", "T5"],
                )
            )
            cols.append(
                ColumnProfile(
                    col_name=f"pk_{t_idx:03d}_id",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=True,
                    pk_ord=2,
                    null_ratio=0.0,
                    distinct_count_est=25,
                    sample_values=[f"K-{t_idx:03d}-{r:02d}" for r in range(1, 6)],
                )
            )
        else:
            cols.append(
                ColumnProfile(
                    col_name=f"pk_{t_idx:03d}_id",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=True,
                    pk_ord=1,
                    null_ratio=0.0,
                    distinct_count_est=25,
                    sample_values=[f"K-{t_idx:03d}-{r:02d}" for r in range(1, 6)],
                )
            )
            cols.append(
                ColumnProfile(
                    col_name="region_code",
                    sql_type="VARCHAR",
                    nullable=False,
                    is_pk=False,
                    null_ratio=0.0,
                    distinct_count_est=4,
                    sample_values=["NA", "EU", "APAC", "LATAM"],
                )
            )

        fk_col_name = f"pk_{parent_idx:03d}_id" if not is_parent else "category_code"
        fk_samples = (
            [f"K-{parent_idx:03d}-{r:02d}" for r in range(1, 6)]
            if not is_parent
            else ["CAT_A", "CAT_B", "CAT_C"]
        )
        cols.append(
            ColumnProfile(
                col_name=fk_col_name,
                sql_type="VARCHAR",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=10 if not is_parent else 3,
                sample_values=fk_samples,
            )
        )
        cols.append(
            ColumnProfile(
                col_name="record_status",
                sql_type="VARCHAR",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=3,
                sample_values=["ACTIVE", "HOLD", "CLOSED"],
            )
        )
        # Keep 50% repeated column signatures across tables (shared_attr_names)
        for a_idx, aname in enumerate(shared_attr_names):
            cname = aname if (t_idx % 2 == 0 or a_idx < len(shared_attr_names) // 2) else f"ext_{t_idx:03d}_{a_idx:02d}"
            cols.append(
                ColumnProfile(
                    col_name=cname,
                    sql_type="DOUBLE" if a_idx % 2 == 0 else "VARCHAR",
                    nullable=True,
                    is_pk=False,
                    null_ratio=0.05,
                    distinct_count_est=7,
                    sample_values=["1.5", "3.0"] if a_idx % 2 == 0 else [f"VAL_{a_idx}_{r}" for r in range(1, 6)],
                )
            )
        cols = cols[:cols_per_table]

        t_rows: list[dict[str, Any]] = []
        for r in range(1, 21):
            row: dict[str, Any] = {}
            for c in cols:
                if c.col_name == "tenant_id":
                    row[c.col_name] = f"T{((r - 1) % 5) + 1}"
                elif c.col_name == f"pk_{t_idx:03d}_id":
                    row[c.col_name] = f"K-{t_idx:03d}-{r:02d}"
                elif c.col_name == f"pk_{parent_idx:03d}_id":
                    row[c.col_name] = f"K-{parent_idx:03d}-{((r - 1) % 10) + 1:02d}"
                elif c.col_name == "region_code":
                    row[c.col_name] = ["NA", "EU", "APAC", "LATAM"][r % 4]
                elif c.col_name == "category_code":
                    row[c.col_name] = ["CAT_A", "CAT_B", "CAT_C"][r % 3]
                elif c.col_name == "record_status":
                    row[c.col_name] = ["ACTIVE", "HOLD", "CLOSED"][r % 3]
                elif c.sql_type == "DOUBLE":
                    row[c.col_name] = float((r % 7) + 1) * 1.5
                else:
                    row[c.col_name] = f"V_{r % 7}"
            t_rows.append(row)

        tables.append(
            TableProfile(
                table_id=tid,
                table_name=tname,
                cluster_id=f"cluster_{t_idx // 25:02d}",
                row_count_est=20,
                columns=cols,
            )
        )
        rows_by_table[tid] = t_rows
        sample_flags[tid] = True
        pk_cols = [c for c in cols if c.is_pk]
        dig_map: dict[str, list[int]] = {}
        for pkc in pk_cols:
            vals: list[int] = []
            for row in t_rows:
                canon = canonicalize_key_value(
                    row[pkc.col_name],
                    sql_type=pkc.sql_type,
                    format_shape=pkc.format_shape,
                    is_pk=True,
                )
                if canon is not None:
                    vals.append(digest_scalar(canon, salt_bytes=salt_bytes))
            dig_map[pkc.col_name] = vals
        digests_by_table[tid] = dig_map

        if t_idx < 30:
            desc_entries.append(
                RawDescriptionEntry(
                    source_id="scale",
                    table_id=tid,
                    column_name=cols[2].col_name,
                    raw_text=f"{boiler} Business reference key for entity {parent_idx:03d}.",
                    origin="catalog_comment",
                    origin_locator=f"{tname}.{cols[2].col_name}",
                    pii_spans_stripped=0,
                )
            )

    fp = hashlib.sha256(f"scale:{table_count}:{cols_per_table}".encode()).hexdigest()
    profile = SourceProfile(
        source_id="scale",
        schema_fingerprint=fp,
        table_count=len(tables),
        tables=tables,
    )
    bundle_sha = hashlib.sha256(f"bundle:{table_count}".encode()).hexdigest()
    cat_bundle = CatalogDescriptionBundle(bundle_sha256=bundle_sha, entries=desc_entries)
    glossary_yaml = """version: 1
terms:
  warehouse_entity:
    label: Warehouse Entity
    definition: Core enterprise entity tracked across warehouse tables.
    aliases: [tbl_000, tbl_001, pk_000_id]
    kind: entity
  region_code:
    label: Region Code
    definition: Geographic operating region classification code.
    aliases: [region_code]
    kind: code
  record_status:
    label: Record Status
    definition: Lifecycle status code for warehouse records.
    aliases: [record_status]
    kind: code
  metric_value:
    label: Metric Measure
    definition: Quantitative operational warehouse metric attribute.
    aliases: [metric_attr_00, metric_attr_01]
    kind: quantity_measure
"""
    return (
        [profile],
        rows_by_table,
        sample_flags,
        digests_by_table,
        {"scale": cat_bundle},
        glossary_yaml,
    )


__all__ = [
    "DOMAIN_IDS",
    "ArbitraryDomainFixture",
    "generate_all_domains",
    "generate_domain_corpus",
    "generate_scale_250_catalog",
]
