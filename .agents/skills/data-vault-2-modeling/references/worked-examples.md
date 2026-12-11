# Worked End-to-End Online-Retail Walkthroughs

Every walkthrough below traces concrete source rows through canonical `Algorithm A.5` length-prefixed pre-hashing, exact `SHA-256` digests, and resulting `Z0–Z4` Vault rows. The dataset is anchored directly in the 5-table online-retail validation fixture documented in [GitHub Issue #265](https://github.com/nogoo9/open-dv/issues/265), extended with explicit `order_status_ref` demotion and Wave-2 additive `loyalty_tier` / `fulfillment_channel` scenarios.

---

## 1. Source Dataset & Committed Concepts

### Source Tables & Sample Rows (`load_dts = 2026-12-03T00:00:00Z`)

1. **`crm:crm_customers`** (`id` INT PK `surrogate_score=0.94`, `customer_code` `best_non_surrogate_bk` uniqueness `1.0`, `email` PII, `loyalty_tier`, `marketing_opt_in`, `signup_channel`; sampled `is_complete_table=False`, `row_count_est=50000`):
   - `(101, 'CUST-1001', 'ada@shop.example', 'GOLD', true, 'WEB')`
   - `(102, 'CUST-1002', 'ben@shop.example', 'SILVER', false, 'MOBILE')`
   - `(103, 'CUST-1003', 'chen@shop.example', 'BRONZE', true, 'STORE')`
   *(Note: Issue #265 deliberately uses `signup_channel` rather than technical `updated_at` in the sound CRM fixture so non-bitemporal `sat_customer_crm` avoids `DV-AP-011` churn—see §3 below.)*
2. **`erp:erp_customers`** (`customer_code` PK, `email` PII, `loyalty_tier`, `credit_limit DECIMAL(18,2)`, `region_code`; `is_complete_table=True`, `row_count_est=120`):
   - `('CUST-1001', 'ada.billing@shop.example', 'SILVER', 5000.00, 'US-WEST')`
   - `('CUST-1002', 'ben@shop.example', 'SILVER', 2500.00, 'US-EAST')`
   - `('CUST-1003', 'chen@shop.example', 'BRONZE', 1000.00, 'EU-WEST')`
3. **`erp:erp_orders`** (`order_no` PK, `customer_code` FK $\to$ `erp_customers`, `order_status` [5 codes: `PENDING`, `PAID`, `PACKED`, `SHIPPED`, `CANCELLED`], `order_total DECIMAL(10,2)`, `ordered_at`; `is_complete_table=True`, `row_count_est=180`; Wave 2 adds `fulfillment_channel` [`ONLINE_WEB`, `BOPIS`]):
   - `('ORD-5001', 'CUST-1001', 'SHIPPED', 149.90, '2026-12-01')`
   - `('ORD-5002', 'CUST-1002', 'PACKED', 89.50, '2026-12-02')`
   - `('ORD-5003', 'CUST-1003', 'PENDING', 42.00, '2026-12-03')`
4. **`wms:wms_shipments`** *(append-only CDC feed keyed by `(shipment_id, updated_at)`)* (`shipment_id` `TIER_3_LOCAL_SCOPED` `bkcc='WMS'`, `order_no` FK $\to$ `erp_orders`, `carrier_code` nullable FK $\to$ `wms_carriers` with `fk_turnover=0.12`, `tracking_no`, `updated_at`; `is_complete_table=True`, `row_count_est=150`):
   - `('SHP-901', 'ORD-5001', 'CAR-UPS', 'TRK-10A', '2026-12-01T09:00:00Z')`
   - `('SHP-901', 'ORD-5001', 'CAR-FEDEX', 'TRK-99Z', '2026-12-02T14:30:00Z')`
   - `('SHP-902', 'ORD-5002', NULL, NULL, '2026-12-02T16:00:00Z')`
5. **`wms:wms_carriers`** (`carrier_code` PK, `carrier_name`, `service_level`; `is_complete_table=True`, `row_count_est=6`) + **`order_status_ref`** (5 static lookup codes `PENDING..CANCELLED` modeled via `erp_orders.order_status` / lookup table):
   - `('CAR-UPS', 'United Parcel Service', 'GROUND')`
   - `('CAR-FEDEX', 'FedEx Express', 'TWO_DAY')`

### Target 5-Zone Vault Summary (Wave 1)
- **`Z0` (`bronze` + `ref_*`):** `bronze_*` + `ref_order_status(order_status, order_status_label)` (`5` codes).
- **`Z2` (`raw_vault`):** `4` Hubs (`hub_customer`, `hub_order`, `hub_shipment`, `hub_carrier`), `3` Links (`lnk_order_customer`, `lnk_shipment_order`, `lnk_shipment_carrier`), `7` Satellites (`sat_customer_crm`, `sat_customer_crm_pii`, `sat_customer_erp`, `sat_customer_erp_pii`, `sat_order_erp`, `sat_shipment_wms`, `sat_carrier_wms`), `1` `Z2` ESAT (`esat_shipment_carrier_wms`).
- **`Z3` (`business_vault`):** `vw_esat_shipment_carrier_wms_intervals`, `pit_customer` (`4` Satellites on `hub_customer`), optional `brg_shipment_order_customer` (`shipment -> order -> customer`).
- **`Z4` (`information_mart`):** `vw_customer_current` (`erp > crm` survivorship, excluding `sat_*_pii`).

---

## 2. Walkthrough A — `CUST-1001` Passive Integration (`bkcc='GLOBAL'`) & `crm_customers.id` Surrogate Trap (`DV-AP-003`)

### Broken Design (Why `crm_customers.id` Fails)
- **Mistake:** Selecting PK `crm_customers.id = 101` (`surrogate_score = 0.94`) as `hub_customer`'s BK under `bkcc = 'CRM'`.
- **Pre-hash & Hash:** `3:CRM||3:101` $\to$ `ea98a49934a39af66fc4782d7929ffde0fc8cbca461157e5b449dba6669c59a0`.
- **Failure Modes:**
  1. `erp_customers` uses `customer_code = 'CUST-1001'` (`6:GLOBAL||9:CUST-1001` $\to$ `7112472d...`), so `ada@shop.example` and `ada.billing@shop.example` **never converge** in `hub_customer`.
  2. `DV-AP-003` blocks the draft because `crm_customers` exposes a viable natural key (`best_non_surrogate_bk_candidate_col = 'customer_code'`, uniqueness `1.0 >= 0.99`).

### Fixed Design (Passive Integration + PII Split + Survivorship)
1. **Column Triage:** Triage `crm_customers.id` as `SYSTEM_SURROGATE_DROPPED`. Bind both `crm_customers.customer_code` and `erp_customers.customer_code` to canonical `hub_customer` with `key_tier = "TIER_2_ENTERPRISE_SOR"` and `bkcc_value = "GLOBAL"`.
2. **Passive Convergence (`TRIM` + `UPPER`):** Even if CRM sent `'  cust-1001 '` and ERP sent `'CUST-1001'`, Stage 3–4 normalizes both to `6:GLOBAL||9:CUST-1001`:
   - **`hk_customer` (`SHA-256`):** `7112472dd9456076bea7793baf5beb78170376ddf5ce4bef4302c71734335135`
   - **`hub_customer` Row:** `(7112472d..., 'GLOBAL', 'CUST-1001', '2026-12-03T00:00:00Z', 'crm')` *(single Hub row shared across CRM and ERP!)*.
3. **Single-Source + Unconditional PII Satellite Split (`Alg A.1`):**
   - `sat_customer_crm` (`STANDARD`, `<10` cols so YAGNI keeps `loyalty_tier`, `marketing_opt_in`, `signup_channel` together):
     - Sorted `hash_diff` input: `4:GOLD||4:true||3:WEB` $\to$ `dcf11356292c0d73ce491dfef4850a4d871ccb6a1e1af4f4beb3ec4cb09b3d9a`.
   - `sat_customer_crm_pii` (`PII`, isolated unconditionally):
     - `hash_diff` input: `16:ada@shop.example` $\to$ `469d67bd07f291329c092058e247c6e86b21bb7621bc7112b47515dd4eb99dc1`.
   - `sat_customer_erp` (`STANDARD`):
     - Sorted `hash_diff` input (`credit_limit` normalized `5000.00 -> 5000`, `loyalty_tier`, `region_code`): `4:5000||6:SILVER||7:US-WEST` $\to$ `f9eaf9b6a681767de4a0def0c525f6bd8c40288857124ffaf6c6938c5c2bbb95`.
   - `sat_customer_erp_pii` (`PII`):
     - `hash_diff` input: `24:ada.billing@shop.example` $\to$ `e540b3ad43b19d344b941b642c991ca9100bdaa3e1cccc01d2b8a849c8943dfe`.
4. **`Z4` Survivorship Resolution (`vw_customer_current`):**
   - Notice `CUST-1001` has `loyalty_tier = 'GOLD'` in CRM and `'SILVER'` in ERP.
   - `P1` survey flags both `loyalty_tier` and masked `email: crm=<NON_NULL> vs erp=<NON_NULL>` (zero raw email exposure).
   - Setting `survivorship_priority = ["erp", "crm"]` compiles `COALESCE(NULLIF(TRIM(sat_customer_erp.loyalty_tier), ''), NULLIF(TRIM(sat_customer_crm.loyalty_tier), ''))` $\to$ **`'SILVER'`** in `Z4 vw_customer_current`, while `sat_*_pii` is excluded from `Z4`.

---

## 3. Walkthrough B — `updated_at` Inside Non-Bitemporal `sat_customer_crm` (`DV-AP-011`)

- **Broken Draft:** A table `crm_customers` includes a technical extract/update timestamp `updated_at`, and the modeler puts `updated_at` inside non-bitemporal `sat_customer_crm`'s `attributes` / `SAT_HASH_DIFF` recipe.
- **What Breaks (`DV-AP-011`):** In DuckDB Batch-3 (`detect_batch3_churn`), `updated_at` advances by `+1 hour` while `loyalty_tier`, `marketing_opt_in`, and `signup_channel` stay identical. Every `hash_diff` changes, inserting `3/3` (**100% > 95%**) spurious rows $\to$ `DV-AP-011` fails (`BLOCKER`/`ERROR` under `balanced` & `strict`).
- **Fixed Design:**
  - If `updated_at` is purely an ETL/audit timestamp on a standard snapshot table, triage it as `SYSTEM_METADATA` (never place it in `hash_diff`), leaving pure business attributes (`loyalty_tier`, `marketing_opt_in`, `signup_channel`).
  - Conversely, if `updated_at` is the business-change timestamp of an append-only CDC feed (`wms_shipments` below), promote the Satellite to **bitemporal** (`is_bitemporal=True, applied_dts_col="updated_at"`), which automatically excludes `updated_at` from `hash_diff` (`_v2_v3_checks.py` & `_l1_promote.py`) and adds it to the Satellite PK!

---

## 4. Walkthrough C — `SHP-901` Bitemporal CDC vs. `mas_*` & `esat_shipment_carrier_wms`

### Source Rows (`wms_shipments`, `load_dts = 2026-12-03T00:00:00Z`)
| `shipment_id` | `order_no` | `carrier_code` | `tracking_no` | `updated_at` |
| :--- | :--- | :--- | :--- | :--- |
| `SHP-901` | `ORD-5001` | `CAR-UPS` | `TRK-10A` | `2026-12-01T09:00:00Z` |
| `SHP-901` | `ORD-5001` | `CAR-FEDEX` | `TRK-99Z` | `2026-12-02T14:30:00Z` |

1. **Valid `TIER_3_LOCAL_SCOPED` Hub Key (`hub_shipment`):** `wms_shipments` has no enterprise natural key, so `shipment_id` is modeled under `key_tier="TIER_3_LOCAL_SCOPED"`, `bkcc_value="WMS"`:
   - `3:WMS||7:SHP-901` $\to$ `hk_shipment = af82f63924eea1f039e64d15a65f2f7d32f17dccaed1d75cf21d363099ed78af` (`DV-AP-003` does **not** block valid `TIER_3` keys).
2. **Attempt 1 (Broken Non-Bitemporal `sat_shipment_wms`):**
   - `is_bitemporal=False` gives PK `(hk_shipment, load_dts)`. Both CDC rows arrive in the same `2026-12-03` batch with distinct `hash_diff` digests (`7:TRK-10A` $\to$ `3b06018b...` vs. `7:TRK-99Z` $\to$ `3f92de13...`), failing **`DV-DYN-004`** (`COUNT(DISTINCT hash_diff) = 2 > 1`).
   - *Why `MAS` is the WRONG fix here (Issue #265 Gap 2):* Currently, `find_candidate_cdk()` skips `_TEMPORAL_COL_RE` (`updated_at`) and emits `"Promote sat_shipment_wms to sat_kind='MAS' with child_dependent_keys=['tracking_no']"`. Making `tracking_no` a `CDK` would treat `TRK-10A` and `TRK-99Z` as *simultaneously active tracking numbers forever*, breaking current-state queries!
3. **Attempt 2 (Fixed Bitemporal CDC `sat_shipment_wms`):**
   - Set `is_bitemporal=True, applied_dts_col="updated_at"` (PK `(hk_shipment, load_dts, updated_at)`).
   - Resulting `Z2 sat_shipment_wms` rows (both retained cleanly, `hash_diff` excludes `updated_at`):
     - `(af82f639..., 2026-12-03T00:00:00Z, 2026-12-01T09:00:00Z, 3b06018bd4b5b710b276506bd60cf46292d2a24cf9c7ffb088cc3faa0e4935bc, 'TRK-10A', 'wms')`
     - `(af82f639..., 2026-12-03T00:00:00Z, 2026-12-02T14:30:00Z, 3f92de137ffdca7e1043e35bcb9382d286922f9bfeac387a9ba30bb9749000ce, 'TRK-99Z', 'wms')`
   - **Contrast with true `MAS`:** Use `mas_customer_phone` (`child_dependent_keys=['phone_type']`) *only* when `CUST-1001` simultaneously holds `'HOME'` and `'WORK'` phones at the *same* timestamp.
4. **Effectivity Satellite (`Z2 esat_shipment_carrier_wms` + `Z3 vw_esat_shipment_carrier_wms_intervals`):**
   - `lnk_shipment_carrier` captures both links:
     - `SHP-901 + CAR-UPS`: `3:WMS||7:SHP-901||6:GLOBAL||7:CAR-UPS` $\to$ `hk_shipment_carrier = 1efeeebab7a4c281dd0f2ea125fb677442fe871b3bacbefd74773c418268dfa9`
     - `SHP-901 + CAR-FEDEX`: `3:WMS||7:SHP-901||6:GLOBAL||9:CAR-FEDEX` $\to$ `hk_shipment_carrier = ab238f3dc65b8baccf7e2cc0bc2525f6494539e53d28d1e753f981ecbf8f1556`
   - `Z2 esat_shipment_carrier_wms` (`driving_keys=['hk_shipment']`, `is_bitemporal=True`, `applied_dts_col='updated_at'`) records both arrival rows in `Z2` without synthetic `effective_from`/`to` columns.
   - `Z3 business_vault.vw_esat_shipment_carrier_wms_intervals` partitions `LEAD(updated_at) OVER (PARTITION BY lnk.hk_shipment ORDER BY updated_at ASC, sat.load_dts ASC)`:
     - `1efeeeba...` (`CAR-UPS`): `effective_from=2026-12-01T09:00:00Z`, `effective_to=2026-12-02T14:30:00Z`, **`is_current=FALSE`**
     - `ab238f3d...` (`CAR-FEDEX`): `effective_from=2026-12-02T14:30:00Z`, `effective_to=NULL`, **`is_current=TRUE`**

---

## 5. Walkthrough D — `SHP-902` Nullable `carrier_code` (`-2` Sentinel + `BRK-02b`)

- **Source Row:** `('SHP-902', 'ORD-5002', NULL, NULL, '2026-12-02T16:00:00Z')` (shipment created before carrier assignment).
- **Participant Spec (`lnk_shipment_carrier`):** `SHIPMENT` (`is_nullable=False`, `bkcc='WMS'`), `CARRIER` (`is_nullable=True`, `bkcc='GLOBAL'`).
- **Exact `Z1` Hashing (`Alg A.5` + `BRK-02b`):**
  - `hk_shipment`: `3:WMS||7:SHP-902` $\to$ `dc9fa622ef3ac6181c656ce0e029c2790b8ca1423f52285632396cba7ef14790`
  - `hk_carrier`: Optional participant is `NULL` (`is_nullable=True`) $\to$ short-circuits to **`-2` Inapplicable Zero Key `ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff`** (`0xFF..FF`), seeded in `hub_carrier`.
  - `hk_shipment_carrier`: `SHIPMENT` is valid (`3:WMS||7:SHP-902`) and `CARRIER` encodes its `(bkcc, col)` slots as `'-2:^^||-2:^^'`:
    - **Pre-hash:** `3:WMS||7:SHP-902||-2:^^||-2:^^`
    - **`hk_shipment_carrier` (`SHA-256`):** `4cf1a1ebd98385361f1ba3994f58ad471f2f55f35142553a86b0699fbb0832b5` (**non-zero!**)
  - `sat_shipment_wms` (`tracking_no = NULL`): `hash_diff` pre-hash `'-1:^^'` $\to$ `ee5d60b1ddcd895a36f37c44f122107e8a452ddb993b9803600f3d5a16e6896b`.
- **Result:** `SHP-902` loads cleanly into `lnk_shipment_carrier` with `(4cf1a1eb..., dc9fa622..., ffff...ffff)`, passing `DV-DYN-003` (`BRK-02b`) and `DV-DYN-007` RI checks with zero dropped rows and zero premature Link splitting.

---

## 6. Walkthrough E — `order_status_ref` Demotion (`Alg A.2`), Natural Code Retention & Wave-1 Narrow Decimal

1. **Demotion & Natural Code Retention (`Alg A.2`):**
   - *Broken draft:* Modeling `order_status` (`5` codes: `PENDING`, `PAID`, `PACKED`, `SHIPPED`, `CANCELLED`) or a lookup table `order_status_ref` as `hub_order_status` + `lnk_order_order_status` triggers `DV-AP-004` / `ONT-AP-002` hotspot warnings.
   - *Fixed (`low_cardinality_strategy="auto_ref_table"`):* `Alg A.2` demotes `hub_order_status` $\to$ `Z0 ref_order_status(order_status, order_status_label)`, dissolves `lnk_order_order_status`, and **retains the natural `order_status` column inside `sat_order_erp`** and its `hash_diff`.
   - Resulting `sat_order_erp` row for `ORD-5001` (`56c78869...`):
     - Pre-hash (`order_status`, `order_total`, `ordered_at` sorted alphabetically): `7:SHIPPED||5:149.9||10:2026-12-01`
     - `hash_diff`: `2be0c77f8815a37c7b763f36fc5b85721cd50a477da790d69b4d6bf5568e4938`
     - Consumers join `sat_order_erp.order_status = ref_order_status.order_status` cleanly, and status transitions (`PAID -> PACKED -> SHIPPED`) trigger real `hash_diff` deltas.
2. **Proactive Type Hardening (`V8` Bucket A):**
   - `erp_orders.order_total` is `DECIMAL(10,2)` (flagged by `V8` narrow-decimal check; `erp_customers.credit_limit` `DECIMAL(18,2)` is exempt). Widening `order_total` to `DECIMAL(38,10)` in Wave 1 leaves `149.90` $\to$ `5:149.9` unchanged in `Alg A.5` while eliminating future overflow migrations.

---

## 7. Walkthrough F — Wave-2 Additive Evolution (`sat_*_ext_v2`) & Boundary Proofs

### Wave-2 Additive Extensions (`EvolutionLockSpec` Active)
Once Wave 1 certifies, `EvolutionLockSpec` locks all Hub BKs (`hub_customer`, `hub_order`, `hub_shipment`, `hub_carrier`), Link grains, and Wave-1 Satellite `hash_diff` vectors. Adding new attributes in Wave 2 **never alters existing `Z2` Satellites**:
- **Example 1 (`erp_orders` adds `fulfillment_channel` in Wave 2 per Issue #265):**
  - Keep `sat_order_erp` (`2be0c77f...`) untouched (`DV-EVO-004`/`006`).
  - Route `fulfillment_channel` (`'ONLINE_WEB'`, `'BOPIS'`) to **`sat_order_erp_ext_v2`** (`sat_kind="EXT"`, `extends_sat_name="sat_order_erp"`, `companion_epoch=2`, `nullable=True`):
    - `ORD-5001`: `10:ONLINE_WEB` $\to$ `hash_diff = aad7dd4c8061479fdf447a724d36fbedd54f37328aa5c5477d8e295e837b3c04`.
- **Example 2 (Wave-2 additive `loyalty_tier` arriving on a sealed Wave-1 `sat_customer_crm`):**
  - Suppose Wave 1 `sat_customer_crm` locked `['marketing_opt_in', 'signup_channel']` (`4:true||3:WEB` $\to$ `7fa3eaacbae621659501ec6dd7fe135243cd63431fdf418a11f05117eb85b4b3`).
  - When Wave 2 introduces `loyalty_tier`, `Alg A.9a` preserves `sat_customer_crm` (`7fa3eaac...` unchanged) and creates **`sat_customer_crm_ext_v2`** (`sat_kind="EXT"`, `extends_sat_name="sat_customer_crm"`, `companion_epoch=2`):
    - `CUST-1001` (`'GOLD'`): `4:GOLD` $\to$ `hash_diff = 57a574455bfeb71b93ac31ce3ed62318984b3ae8a895d6dfcd209b8cc6513180`.
  - Both `sat_customer_crm` and `sat_customer_crm_ext_v2` align cleanly inside `Z3 pit_customer` via Ghost Records (`0x00..00`, `1900-01-01T00:00:00Z`) and coalesce into `Z4 vw_customer_current`.

### `Algorithm A.5` Anti-Collision & Null-Position Proofs
- **Delimiter boundary shift:** `('ANNE||O', 'BRIEN')` $\to$ `6:GLOBAL||7:ANNE||O||5:BRIEN` (`8ada36e6040d273d8aacff882bd07d0c221ff8615e7a741c7c69fb8b05af4f23`) $\ne$ `('ANNE', 'O||BRIEN')` $\to$ `6:GLOBAL||4:ANNE||8:O||BRIEN` (`aa4bdd068e59b840d8195dd6aab1331a16387882e3dd74371769c7369468d424`).
- **`NULL` positional shift (`CONCAT_WS` bug):** `('VAL_X', NULL, 'VAL_Y')` $\to$ `5:VAL_X||-1:^^||5:VAL_Y` (`a58e23e8b0f2ee8f43b76df48fc1c0a921682021ea391a99409b74c49c180c9e`) $\ne$ `('VAL_X', 'VAL_Y', NULL)` $\to$ `5:VAL_X||5:VAL_Y||-1:^^` (`a8b1220f06cccf9a0f16f01d083bdb0989d4878336e831940d3fd927735ce58f`).
