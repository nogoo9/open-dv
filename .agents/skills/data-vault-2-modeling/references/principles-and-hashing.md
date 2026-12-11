# Data Vault 2.0 Principles, 3-Tier BKCC, Sentinels & Deterministic Hashing

This reference defines the foundational invariants, key-authority rules, sentinel contracts, deterministic byte-length-prefixed hashing pipeline, and 5-Zone (`Z0–Z4`) rule boundaries required for multi-source, multi-wave Data Vault 2.0 architectures.

---

## 1. 3-Tier Business Key Authority & `BKCC` Protocol

Every Hub business key carries a **Business Key Collision Code (`bkcc`)** included in both the Hub's uniqueness constraint `UNIQUE(bkcc, bk_1..n)` and its hash key (`hk_<entity>`). Choosing the right `BKCC` prevents silent key collisions while enabling zero-ETL passive integration where keyspaces genuinely align.

| Key Tier | Authoritative Domain Examples | `bkcc` Rule | Cross-Source Integration Behavior |
| :--- | :--- | :--- | :--- |
| **`TIER_1_GLOBAL_STANDARD`** | ISO country/currency codes, `lei` / `lei_code`, `isin`, `cusip`, `sedol`, `mic`, `figi`, `iban`, `swift_bic`, `bic`, `cik`, UUIDv4, VIN | Mandatory **`'GLOBAL'`**; suppress dynamic `bkcc_col` (`DV-COL-013`). | **Automatic Passive Integration:** Any two sources emitting the same standard identifier hash deterministically to the same `hk_<entity>`. |
| **`TIER_2_ENTERPRISE_SOR`** | Enterprise MDM customer code (`customer_code`), global order number (`order_no`), governed corporate registry IDs | Explicit shared enterprise literal (e.g., `'GLOBAL'` or `'ENTERPRISE'`) or `bkcc_col`; defaults to `'GLOBAL'` when shared across systems. | **Passive Integration When Keyspace Matches:** Systems governed by the same enterprise sequence share `bkcc='GLOBAL'`; distinct enterprise SOR namespaces use distinct `bkcc` strings. |
| **`TIER_3_LOCAL_SCOPED`** | Source-local sequences (`wms_shipments.shipment_id`), legacy single-table integer `id`s, uncoordinated CRM/ERP IDs | Mandatory **non-empty source-scoped `bkcc_value`** (e.g., `'WMS'`, `'CRM'`) or per-row `bkcc_col` such as `tenant_id` (`DV-COL-012`); never `'GLOBAL'`. | **Namespace Isolation:** Prevents `SysA` ID `10042` from silently merging with `SysB` ID `10042`. Cross-source equivalence is resolved explicitly in `Z3` via `sal_*`. |

> **Critical Rule (`KEY-04` / `AP-09`):** Never hash technical metadata (`rec_src`, `load_dts`, `batch_id`) into `hk_hub` or `hk_lnk`. Only `bkcc` (semantic namespace) and the business key(s) participate in identity hashing.

---

## 2. Passive Integration vs. Active Integration (`sal_*`)

### 2.1 Passive Integration (Shared Canonical Hub + Shared `BKCC`)
Use **passive integration** when two or more sources represent the same Core Business Concept and share a verified, non-colliding keyspace of compatible arity:
- Both sources load into **one canonical Hub** (`hub_customer`) with identical `key_tier` and shared `bkcc` (e.g., `'GLOBAL'`).
- Source records converge automatically on identical `hk_customer` digests (even if casing or whitespace differs, because business keys normalize via `TRIM` + `UPPER`).
- Each source attaches its own strictly single-source Satellite(s) (`sat_customer_crm`, `sat_customer_erp`, `sat_customer_crm_pii`, `sat_customer_erp_pii`), avoiding `Z3` crosswalks.
- Define explicit `survivorship_priority` (e.g., `["erp", "crm"]`) on the Hub to resolve overlapping attribute values cleanly in `Z4`.

### 2.2 Active Integration (`sal_*` Crosswalk in Zone `Z3`)
Use **active integration** when sources represent the same concept but carry **colliding local keyspaces**, **different key arities** (e.g., composite key vs. single ID), or **cross-tier synonyms** (`TIER_1` `lei_code` vs. `TIER_2` `cik` vs. `TIER_3` `crm_id`):
- Keep keys isolated via source-scoped `bkcc` values (or separate companion Hubs).
- Reconcile equivalent identities via a **Same-As Link (`sal_<concept>`)** in Zone `Z3` (`business_vault`) backed by an optional `esat_sal_<concept>` (`Z3`) if synonym mappings evolve over time.
- **Strict Directional Ordering (`DV-STR-015` / `KEY-05`):**
  1. Exactly **2** participants with distinct non-empty `role_name` and distinct `fk_col_name` (e.g., `MASTER` -> `hk_<concept>_master`, `DUPLICATE` -> `hk_<concept>_duplicate`).
  2. Never place `DUPLICATE`/`ALIAS` before `MASTER`/`PRIMARY`, and never create reflexive self-loops (same Hub + same source columns).
  3. Order **higher-authority tier first** (`TIER_1_GLOBAL_STANDARD` before `TIER_2_ENTERPRISE_SOR` before `TIER_3_LOCAL_SCOPED`).
- Note: Do not create a `sal_*` table when only a single source/key exists without a verified synonym crosswalk.

---

## 3. Dual Zero Keys (`-1` vs. `-2`) vs. Satellite Ghost Records

Data Vault 2.0 eliminates outer-join overhead in analytical queries while keeping referential integrity intact by distinguishing **missing/unknown Hub & Link keys (`-1`)**, **optional/inapplicable/error Link FKs (`-2`)**, and **missing temporal Satellite history (Ghost Records)**.

| Contract | Target Layer / Tables | Hash Key / PK Value | Business Key / Payload Representation | `load_dts` | Purpose & Operational Semantics |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Zero Key `-1` (Unknown / Mandatory Missing)** | `Z2` Hubs & Links (`hub_*`, `lnk_*`, `t_lnk_*`, `hal_*`) | `0x00..00` (`REPEAT('0', 64)`, 32 zero bytes) | `bkcc='GLOBAL'` *(or system seed)*, string BK `'UNKNOWN'`, numeric `-1`, `rec_src='SYSTEM_SEED'` | `'1900-01-01T00:00:00Z'` | Substituted when a **mandatory** foreign business key is `NULL`/blank, equals `'-1'`, or matches an `unknown_predicate`. |
| **Zero Key `-2` (Inapplicable / Optional / Error)** | `Z2` Hubs & Links (`hub_*`, `lnk_*`, `t_lnk_*`, `hal_*`) | `0xFF..FF` (`REPEAT('f', 64)`, 32 `0xFF` bytes) | `bkcc='GLOBAL'` *(or system seed)*, string `'ERROR'`, numeric `-2`, `rec_src='SYSTEM_SEED'` | `'1900-01-01T00:00:00Z'` | Substituted when an **optional** Link FK is `NULL`/inapplicable (`is_nullable=True`, `BRK-02b`), equals `'-2'`, or matches an `error_predicate`. |
| **Satellite Ghost Record** | `Z2`/`Z3` Satellites (`sat_*`, `mas_*`, `esat_*`, `sat_*_pii`, `sat_*_ext_vN`) | `parent_hk = 0x00..00` (`hash_diff = 0x00..00`) | Strings `'UNKNOWN'`, numbers `-1`, dates `'1900-01-01'`, booleans `FALSE`, nullable attrs `NULL`, `rec_src='SYSTEM_SEED'` | `'1900-01-01T00:00:00Z'` *(plus `applied_dts = 1900-01-01` if bitemporal)* | Seeded once per Satellite so `Z3 pit_*` tables point absent slices to `(0x00..00, 1900-01-01T00:00:00Z)`, enabling pure **`INNER` equi-joins**. |

### Partial-NULL Optional Link Semantics (`BRK-02b`)
In an $N$-way Link (`N >= 2`) where participant $A$ is mandatory and participant $B$ is optional (`is_nullable=True`) and `NULL` on a source row:
1. Participant $B$'s foreign hash key column `hk_<hub_b>` receives **`0xFF..FF`** (`-2` Inapplicable).
2. In the Link's `LINK_HK` pre-hash, participant $B$'s `bkcc` and BK slot(s) encode as `'-2:^^||-2:^^'` (one `'-2:^^'` for `bkcc` plus one per source BK column), while participant $A$ encodes normally (`<len>:<bkcc>||<len>:<bk_a>`).
3. Consequently, **`hk_lnk` stays non-zero**—preserving unique relationship identity without dropping the row or forcing premature binary Link splits. Only if *every* non-degenerate participant in the row is a sentinel (`-1` or `-2`) does `hk_lnk` collapse to `0xFF..FF` (all-error or `is_optional_inapplicable`) or `0x00..00` (`-1`).
4. In `Z3` (`vw_<esat>_intervals`, `pit_*`) and `Z4` (`vw_<hub>_current`), always filter out `0x00..00` and `0xFF..FF` root rows (`DV-DYN-014`).

---

## 4. Deterministic Length-Prefixed Hashing (`Algorithm A.5`)

Naive string concatenation (`a || '||' || b`) and uncoalesced `CONCAT_WS('||', a, b)` silently corrupt Raw Vaults via boundary-shift collisions (`('ANNE||O','BRIEN') == ('ANNE','O||BRIEN')`) and `NULL`-skipping positional shifts (`('VAL_X',NULL,'VAL_Y') == ('VAL_X','VAL_Y',NULL)`). Implement this exact **6-stage injective canonicalization pipeline** across Python and SQL emitters:

1. **Stage 1 — Deterministic Column Ordering:**
   - **Hub `hk_<hub>`:** Ordered as `(bkcc, bk_1, ..., bk_n)` in declared key order.
   - **Link `hk_<lnk>`:** Ordered by declared participant sequence `(bkcc_p1, bk_p1_1..n, bkcc_p2, bk_p2_1..n, ...)` followed by declared `degenerate_keys`. Never re-sort Link participants alphabetically (preserves directional `sal_*` and `hal_*` semantics).
   - **Satellite `hash_diff`:** Strictly **ASCII-alphabetical** over all Satellite payload attributes plus `child_dependent_keys` (for `mas_*`). Never include `load_dts`, `rec_src`, `hash_diff`, `hk_*`, or `applied_dts_col` (`DV-COL-008`).
2. **Stage 2 — Canonical Type Formatting:**
   - `DATE32` $\to$ `'YYYY-MM-DD'`.
   - `TIMESTAMP_UTC_US` $\to$ UTC ISO-8601 `'YYYY-MM-DDTHH:MM:SS.ffffffZ'`.
   - `BOOLEAN` $\to$ lowercase `'true'` / `'false'`.
   - `DECIMAL` / `NUMERIC` $\to$ finite normalized plain decimal without trailing fractional zeros (`5000.00` $\to$ `'5000'`, `149.90` $\to$ `'149.9'`, `0.00` $\to$ `'0'`); reject `NaN`/`Inf` floats (`DV-AP-003`).
   - `JSON` / `ARRAY` / `MAP` $\to$ compact sorted-key UTF-8 JSON (`separators=(',', ':')`).
   - `BYTES` / `FIXED_BINARY` $\to$ lowercase hex (`hash_diff`) or uppercase hex (`bk`).
3. **Stage 3 — Whitespace & Newline Normalization:** Normalize `\r\n` and `\r` to `\n`, apply `TRIM`, and convert empty strings `''` to `NULL` (`NULLIF(TRIM(val), '')`).
4. **Stage 4 — Asymmetric Case Normalization:**
   - **Business keys & `bkcc` (`HUB_HK`, `LINK_HK` non-degenerate):** `UPPER(...)` so `'  cust-1001 '` and `'CUST-1001'` passively integrate.
   - **Satellite payloads (`SAT_HASH_DIFF`) & Link `degenerate_keys`:** **Preserve exact case** so `'mcdonald'` $\to$ `'McDonald'` records a real change.
5. **Stage 5 — UTF-8 Byte-Length Prefixing:** Encode each non-null normalized string $s$ as `<utf8_byte_len>:<s>` (e.g., `9:CUST-1001`; and for multi-byte UTF-8 such as `'Nordisk Suverän Fond'`, `CHAR_LENGTH = 20` but `OCTET_LENGTH = 21` because `ä` is 2 UTF-8 bytes, yielding `21:Nordisk Suverän Fond`). Always use UTF-8 **byte length (`OCTET_LENGTH`)**, never character length (`CHAR_LENGTH` $\to$ `DV-AST-002`).
6. **Stage 6 — Explicit Positional Null Tokens & SHA-256:**
   - Substitute every `NULL` / unknown slot with `'-1:^^'` and every optional-inapplicable/error Link slot with `'-2:^^'` (degenerate Link keys coalesce `NULL` to `'UNKNOWN'` $\to$ `'7:UNKNOWN'`).
   - Join tokens with `'||'` and digest UTF-8 bytes with **`SHA-256`** (`BINARY(32)` / lowercase 64-char hex).
   - Short-circuit Hub/Link keys to Dual Zero Key (`0x00..00` or `0xFF..FF`) when all non-degenerate BK slots are blank/sentinel.

---

## 5. Insert-Only Raw Vault History (`INV-01..06` & `TMP-01..04`)

| Rule ID | Guarantee | Operational Requirement |
| :--- | :--- | :--- |
| **`INV-01`** | **Insert-Only Raw Vault** | `hub_*`, `lnk_*`, `t_lnk_*`, `hal_*`, `sat_*`, `mas_*`, `esat_*` accept `INSERT` (or `MERGE ... WHEN NOT MATCHED THEN INSERT` / `ON CONFLICT DO NOTHING`) only. `UPDATE`, `DELETE`, `TRUNCATE`, `DROP COLUMN`, `INSERT OVERWRITE` are forbidden (`EVAL-AST-01`). |
| **`INV-02`** | **Virtual End-Dating** | Raw Satellites never store mutable `load_end_dts`, `end_dts`, `is_current`, or `is_current_flag` (`DV-COL-011`). Project `[eff_start, eff_end)` virtually via `LEAD(load_dts) OVER (PARTITION BY hk_parent ORDER BY load_dts ASC)`. |
| **`INV-03`** | **Hub Grain Immutability** | Deployed Hub `(bkcc, bk_1..n)` signatures are permanently locked (`DV-EVO-003`). |
| **`INV-04`** | **Link Grain Immutability** | Deployed Link Hub participant lists, role order, and degenerate keys are permanently locked (`DV-EVO-003`). |
| **`INV-05`** | **3-Way Separation** | Hubs hold zero descriptive attributes or FKs; standard Links hold zero mutable payloads; Satellites attach to exactly 1 parent Hub or Link. |
| **`INV-06`** | **Idempotent Delta Suppression** | Standard/MAS Satellite loads suppress duplicate consecutive states via intra-batch `LAG(hash_diff)` + target latest `hash_diff` anti-join (`DV-DYN-008`, `DV-DYN-012` replay $\Delta\text{rows} = 0$). |
| **`TMP-01..04`** | **Multi-Timeline Separation** | Keep `load_dts` (arrival time, never back-dated), `applied_dts` (business effective/change timestamp, never equal to `load_dts`), and `event_dts` (immutable event time) distinct. Bitemporal Satellites key on `(hk_parent, load_dts, applied_dts)` and reconstruct as of `(as_of_valid, as_of_known)`. Early-arriving Links/Sats must stub missing parent Hubs (`TMP-03`). |

---

## 6. 5-Zone (`Z0–Z4`) Rule Placement

Maintain a strict one-way dependency flow (`Z0 -> Z1 -> Z2 -> Z3 -> Z4`) with zero backward references (`DV-STR-014`):

| Zone | Physical Schema | Permitted Artifacts | Permitted Rules & Transformations | Strictly Forbidden |
| :---: | :--- | :--- | :--- | :--- |
| **`Z0`** | `bronze` | Landed raw tables (`bronze_*`), static code lookups (`ref_*`) | Byte-faithful source ingestion; static code-to-label lookup dictionaries (`ref_*`). | Historizing `ref_*` as Hubs; mutating raw landed history. |
| **`Z1`** | `staging` | Transient views (`stg_*`) | **Hard Business Rules Only:** type casts, `TRIM`/`UPPER`, `Alg A.5` `_hk` & `hash_diff`, `load_dts`/`rec_src`/`bkcc`, `-1`/`-2` Zero Keys, `EVO-02` `CAST(NULL)` tombstones, `EVO-03` rename aliases. | Cross-table `JOIN`s, `WHERE` business filters, `GROUP BY`, `HAVING`, `CASE..WHEN` soft remapping, `UNION` (`DV-AP-010`). |
| **`Z2`** | `raw_vault` | `hub_*`, `lnk_*`, `t_lnk_*`, `hal_*`, `sat_*`, `mas_*`, `esat_*`, `sat_*_pii`, `sat_*_ext_vN`, `ai_provenance` | Strictly append-only source system of record (`INSERT`-only); single-source Satellites; raw `esat_*` arrival logs; `t_lnk_*` inline event measures. | `UPDATE`/`DELETE`, multi-source Satellites (`DV-STR-012`), synthetic `effective_from`/`effective_to` columns inside `Z2` `esat_*`, raw blobs/vectors (`BLOB_OR_VEC_IN_RAW_SAT`). |
| **`Z3`** | `business_vault` | `sal_*`, `esat_sal_*`, `vw_<esat>_intervals`, `pit_*`, `brg_*`, `bsat_*` | **Soft Business Rules & Accelerators:** cross-source entity resolution (`sal_*`), `LEAD()` driving-key interval views (`vw_<esat>_intervals`), snapshot spines (`pit_*`), 2–4 hop bridges (`brg_*`), derived calculations (`bsat_*`). | Mirroring `Z2` Satellites 1:1 (`DV-AP-010`); leaking `0x00..00` / `0xFF..FF` zero-key rows into KPI outputs (`DV-DYN-014`). |
| **`Z4`** | `information_mart` | `vw_<hub>_current`, `dim_*`, `fct_*` | Disposable/rebuildable views using `survivorship_priority` `COALESCE` across unified non-`PII`, non-`MAS` Satellites (`DV-STR-017`) and Ghost-safe `INNER` joins. | Exposing `sat_*_pii` in public current views; joining `mas_*` directly at 1:1 Hub grain without aggregation/ranking; acting as a system of record. |
