"""Download and curate a referentially intact CC0 Olist Brazilian E-Commerce demo slice.

Fetches official raw CSVs from https://github.com/olist/work-at-olist-data into
`.dev/video-cache/olist-raw/` (cached across runs), selects ~180 real orders guaranteed
to include:
  - >= 15 repeat customers (multiple `customer_id` rows per `customer_unique_id`)
  - >= 20 split-payment orders (`payment_sequential > 1`, true Multi-Active Satellite rows)
  - >= 20 multi-line orders (`order_item_id > 1`)
  - >= 5 canceled/in-transit orders with NULL `order_delivered_customer_date`
  - All 71 static `product_category_name_translation` reference lookup rows
and writes clean CSVs + `marketplace_data_notes.md` into `.dev/odv-olist-demo/data/`.
"""

from __future__ import annotations

import csv
import pathlib
import urllib.request
from collections import Counter

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RAW_CACHE_DIR = REPO_ROOT / ".dev" / "video-cache" / "olist-raw"
OUT_DATA_DIR = REPO_ROOT / ".dev" / "odv-olist-demo" / "data"

BASE_URL = "https://raw.githubusercontent.com/olist/work-at-olist-data/master/datasets"
RAW_FILES: dict[str, str] = {
    "olist_customers_dataset.csv": "olist_customers.csv",
    "olist_orders_dataset.csv": "olist_orders.csv",
    "olist_order_items_dataset.csv": "olist_order_items.csv",
    "olist_order_payments_dataset.csv": "olist_order_payments.csv",
    "olist_products_dataset.csv": "olist_products.csv",
    "olist_sellers_dataset.csv": "olist_sellers.csv",
    "product_category_name_translation.csv": "product_category_name_translation.csv",
}

GOVERNANCE_NOTES = """# Marketplace Data Governance & Modeler Notes (Olist E-Commerce)

**Domain:** Brazilian multi-seller online marketplace (CC0 public dataset, curated real slice)

## Key Identity & Grain Rules
- **Customer Identity Trap:** `olist_customers.customer_id` is **generated fresh on every checkout
  order** — it is NOT the durable person/customer key. `customer_unique_id` is the true natural
  business key identifying a returning customer across orders.
- **Order Line Items (`olist_order_items`):** Composite grain `(order_id, order_item_id)`. One
  order can contain multiple line items referencing different products and sellers.
- **Split Payments (`olist_order_payments`):** One order may be paid concurrently with multiple
  payment methods (e.g., voucher + credit card), distinguished by `payment_sequential`
  (`1, 2, ...`). Model concurrent payment lines carefully so voucher and card records never
  overwrite each other.
- **Order Lifecycle (`olist_orders`):** `order_status` tracks lifecycle state (`delivered`,
  `shipped`, `canceled`, `invoiced`, etc.). Canceled or in-transit orders legitimately have
  blank/null `order_delivered_customer_date` and `order_approved_at` values.

## Static Reference Lookups
- **`product_category_name_translation`:** Static dictionary (71 rows) mapping Portuguese
  `product_category_name` codes to English names (`product_category_name_english`). Treat this as
  a reference lookup rather than a Core Entity (`Hub`). Keep `product_category_name` on the Product
  satellite so historical changes stay auditable.

## Privacy & Analytics Care
- Customer location attributes (`customer_zip_code_prefix`, `customer_city`, `customer_state`)
  tied to `customer_unique_id` should be treated with privacy care and excluded from unguarded
  default reporting views where appropriate.
- Downstream BI teams primarily ask for: returning-customer retention, order fulfillment lead
  times, split-payment mix (credit card vs. voucher vs. boleto), and English-labeled product
  category revenue by seller state.
"""


def download_raw_files() -> None:
    RAW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for src_name in RAW_FILES:
        dst = RAW_CACHE_DIR / src_name
        if dst.exists() and dst.stat().st_size > 0:
            print(f"cached: {src_name} ({dst.stat().st_size:,} bytes)")
            continue
        url = f"{BASE_URL}/{src_name}"
        print(f"downloading: {url}")
        req = urllib.request.Request(url, headers={"User-Agent": "open-dv-tutorial-prep/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            dst.write_bytes(resp.read())
        print(f"saved: {src_name} ({dst.stat().st_size:,} bytes)")


def read_csv_rows(path: pathlib.Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    return fields, rows


def write_csv_rows(
    path: pathlib.Path, fields: list[str], rows: list[dict[str, str]]
) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def curate_slice() -> None:
    OUT_DATA_DIR.mkdir(parents=True, exist_ok=True)

    cust_fields, cust_rows = read_csv_rows(RAW_CACHE_DIR / "olist_customers_dataset.csv")
    ord_fields, ord_rows = read_csv_rows(RAW_CACHE_DIR / "olist_orders_dataset.csv")
    item_fields, item_rows = read_csv_rows(RAW_CACHE_DIR / "olist_order_items_dataset.csv")
    pay_fields, pay_rows = read_csv_rows(RAW_CACHE_DIR / "olist_order_payments_dataset.csv")
    prod_fields, prod_rows = read_csv_rows(RAW_CACHE_DIR / "olist_products_dataset.csv")
    sell_fields, sell_rows = read_csv_rows(RAW_CACHE_DIR / "olist_sellers_dataset.csv")
    cat_fields, cat_rows = read_csv_rows(
        RAW_CACHE_DIR / "product_category_name_translation.csv"
    )

    # Index helper maps
    order_by_id = {r["order_id"]: r for r in ord_rows}
    order_by_cust_id = {r["customer_id"]: r["order_id"] for r in ord_rows}
    items_by_order: dict[str, list[dict[str, str]]] = {}
    for r in item_rows:
        items_by_order.setdefault(r["order_id"], []).append(r)
    pays_by_order: dict[str, list[dict[str, str]]] = {}
    for r in pay_rows:
        pays_by_order.setdefault(r["order_id"], []).append(r)
    cust_by_id = {r["customer_id"]: r for r in cust_rows}
    prod_by_id = {r["product_id"]: r for r in prod_rows}
    sell_by_id = {r["seller_id"]: r for r in sell_rows}

    # Only pick orders that exist in orders, customers, items, and payments (zero orphans)
    def is_complete(oid: str) -> bool:
        ord_r = order_by_id.get(oid)
        if not ord_r:
            return False
        cid = ord_r["customer_id"]
        if cid not in cust_by_id or oid not in items_by_order or oid not in pays_by_order:
            return False
        for it in items_by_order[oid]:
            if it["product_id"] not in prod_by_id or it["seller_id"] not in sell_by_id:
                return False
        return True

    selected_order_ids: list[str] = []
    seen_oids: set[str] = set()

    def add_order(oid: str) -> bool:
        if oid in seen_oids or not is_complete(oid):
            return False
        seen_oids.add(oid)
        selected_order_ids.append(oid)
        return True

    # 1. Repeat customers (multiple customer_id rows sharing one customer_unique_id)
    uniq_to_cids: dict[str, list[str]] = {}
    for r in cust_rows:
        uniq_to_cids.setdefault(r["customer_unique_id"], []).append(r["customer_id"])

    repeat_cust_added = 0
    for _uniq, cids in uniq_to_cids.items():
        if len(cids) < 2:
            continue
        valid_oids = [
            order_by_cust_id[cid]
            for cid in cids
            if cid in order_by_cust_id and is_complete(order_by_cust_id[cid])
        ]
        if len(valid_oids) >= 2:
            for oid in valid_oids[:3]:
                add_order(oid)
            repeat_cust_added += 1
            if repeat_cust_added >= 20:
                break

    # 2. Split-payment orders (payment_sequential > 1)
    split_pay_added = 0
    for oid, prows in pays_by_order.items():
        if any(int(r["payment_sequential"]) > 1 for r in prows) and add_order(oid):
            split_pay_added += 1
            if split_pay_added >= 30:
                break

    # 3. Multi-line item orders (order_item_id > 1)
    multi_item_added = 0
    for oid, irows in items_by_order.items():
        if any(int(r["order_item_id"]) > 1 for r in irows) and add_order(oid):
            multi_item_added += 1
            if multi_item_added >= 30:
                break

    # 4. Canceled / in-transit orders with NULL order_delivered_customer_date
    null_deliv_added = 0
    for r in ord_rows:
        if (
            not r["order_delivered_customer_date"].strip()
            and r["order_status"] in ("canceled", "shipped", "invoiced", "processing")
            and add_order(r["order_id"])
        ):
            null_deliv_added += 1
            if null_deliv_added >= 15:
                break

    # 5. Fill up to 180 total orders with normal delivered orders
    for r in ord_rows:
        if len(selected_order_ids) >= 180:
            break
        if r["order_status"] == "delivered":
            add_order(r["order_id"])

    # Gather exact referentially intact subsets
    sel_orders = [order_by_id[oid] for oid in selected_order_ids]
    sel_cids = {r["customer_id"] for r in sel_orders}
    sel_customers = [cust_by_id[cid] for cid in sorted(sel_cids)]
    sel_items = [it for oid in selected_order_ids for it in items_by_order[oid]]
    sel_pays = [py for oid in selected_order_ids for py in pays_by_order[oid]]
    sel_pids = {it["product_id"] for it in sel_items}
    sel_sids = {it["seller_id"] for it in sel_items}
    sel_products = [prod_by_id[pid] for pid in sorted(sel_pids)]
    sel_sellers = [sell_by_id[sid] for sid in sorted(sel_sids)]

    # Write clean CSVs
    write_csv_rows(OUT_DATA_DIR / "olist_customers.csv", cust_fields, sel_customers)
    write_csv_rows(OUT_DATA_DIR / "olist_orders.csv", ord_fields, sel_orders)
    write_csv_rows(OUT_DATA_DIR / "olist_order_items.csv", item_fields, sel_items)
    write_csv_rows(OUT_DATA_DIR / "olist_order_payments.csv", pay_fields, sel_pays)
    write_csv_rows(OUT_DATA_DIR / "olist_products.csv", prod_fields, sel_products)
    write_csv_rows(OUT_DATA_DIR / "olist_sellers.csv", sell_fields, sel_sellers)
    write_csv_rows(
        OUT_DATA_DIR / "product_category_name_translation.csv", cat_fields, cat_rows
    )
    (OUT_DATA_DIR / "marketplace_data_notes.md").write_text(
        GOVERNANCE_NOTES, encoding="utf-8"
    )

    # Strict referential & quality assertions
    uniq_counts = Counter(r["customer_unique_id"] for r in sel_customers)
    n_repeat = sum(1 for c in uniq_counts.values() if c >= 2)
    n_split = sum(
        1
        for oid in selected_order_ids
        if any(int(r["payment_sequential"]) > 1 for r in pays_by_order[oid])
    )
    n_multi = sum(
        1
        for oid in selected_order_ids
        if any(int(r["order_item_id"]) > 1 for r in items_by_order[oid])
    )
    n_null_deliv = sum(1 for r in sel_orders if not r["order_delivered_customer_date"].strip())

    assert {r["customer_id"] for r in sel_orders} <= sel_cids
    assert {r["order_id"] for r in sel_items} <= seen_oids
    assert {r["order_id"] for r in sel_pays} <= seen_oids
    assert {r["product_id"] for r in sel_items} <= sel_pids
    assert {r["seller_id"] for r in sel_items} <= sel_sids
    assert n_repeat >= 15, f"Expected >=15 repeat customer_unique_id, got {n_repeat}"
    assert n_split >= 20, f"Expected >=20 split-payment orders, got {n_split}"
    assert n_multi >= 20, f"Expected >=20 multi-item orders, got {n_multi}"
    assert n_null_deliv >= 5, f"Expected >=5 null delivered timestamps, got {n_null_deliv}"

    print("\n=== Curated Olist Demo Dataset Summary ===")
    print(f"  out_dir: {OUT_DATA_DIR}")
    print(
        f"  olist_customers.csv: {len(sel_customers)} rows ({n_repeat} repeat customer_unique_id)"
    )
    print(f"  olist_orders.csv: {len(sel_orders)} rows ({n_null_deliv} null delivered date)")
    print(f"  olist_order_items.csv: {len(sel_items)} rows ({n_multi} multi-item orders)")
    print(f"  olist_order_payments.csv: {len(sel_pays)} rows ({n_split} split-payment orders)")
    print(f"  olist_products.csv: {len(sel_products)} rows")
    print(f"  olist_sellers.csv: {len(sel_sellers)} rows")
    print(f"  product_category_name_translation.csv: {len(cat_rows)} rows")
    print("  marketplace_data_notes.md: written")
    print("  Referential integrity: OK (0 orphan FKs)")


if __name__ == "__main__":
    download_raw_files()
    curate_slice()
