---
name: data-vault-2-modeling
description: >-
  Vendor-neutral Data Vault 2.0 architectural reasoning and modeling skill for
  designing, reviewing, and evolving audit-proof vaults across any SQL warehouse
  or dbt stack (Snowflake, Databricks, DuckDB, Postgres, BigQuery). Covers
  conceptual-before-physical Hub/Link/Satellite decomposition, 3-Tier BKCC,
  passive vs. active integration (sal_*), Dual Zero Keys (-1/-2) and Ghost
  Records, deterministic length-prefixed hashing, bitemporal CDC vs. MAS,
  Effectivity Satellites, PII isolation, additive Wave-2+ evolution, and
  antipattern detection. Pairs optionally with opendv-modeling when open-dv is
  installed.
---

# Data Vault 2.0 Reasoning & Modeling

Use this skill to design, critique, or evolve a **Data Vault 2.0 (DV 2.0)** model from source schemas, sample rows, or domain specifications—independent of any specific SQL dialect, ETL framework, or orchestrator. Always model **conceptually before physically**: lock business concepts, natural key authorities, and lifecycles before writing DDL, dbt models, or intermediate representations.

## When to Use This Skill

- **Greenfield DV 2.0 Design:** Converting OLTP tables, SaaS exports, or CDC streams into Hubs, Links, Satellites, Reference tables, PITs, and Bridges.
- **Model Critique & Antipattern Audit:** Reviewing an existing Hub/Link/Satellite topology for source-silo Hubs, surrogate traps, hash-diff churn, or broken PIT/Bridge joins.
- **Evolution & Wave-2+ Changes:** Adding columns, widening narrow types, aliasing renames, or retiring columns without mutating deployed keys or rewriting history.
- **Ambiguity Triage:** Resolving multi-source key integration, optional foreign keys, sequential CDC vs. multi-active rows, or lookup demotions with structured domain-steward questions.

---

## 1. Non-Negotiable DV 2.0 Principles

1. **Strict Three-Way Separation (`INV-05`):**
   - **Hubs (`hub_*`)** store business identity *only*: `hk_<entity>`, `bkcc`, natural `VARCHAR` business key column(s), `load_dts`, `rec_src`. Zero descriptive columns, zero FKs, zero end-dates.
   - **Links (`lnk_*`, `t_lnk_*`, `sal_*`, `hal_*`)** model $M:N$ intersections of $\ge 2$ Hub keys (plus optional inline `degenerate_keys` on transactional/line-item grains). Direct Hub-to-Hub FKs (`DV-STR-001`) and Link-to-Link FKs (`DV-STR-003`) are forbidden.
   - **Satellites (`sat_*`, `mas_*`, `esat_*`, `sat_*_pii`, `sat_*_ext_vN`)** store context/history attached to **exactly one** parent Hub or Link (`DV-STR-005`) and **exactly one** source feed (`DV-STR-012`). Satellite-to-Satellite chains (`DV-STR-006`) are forbidden.

2. **Insert-Only Raw Vault & Virtual Timelines (`INV-01`, `INV-02`, `INV-06`):**
   - Raw Vault tables are strictly `INSERT`-only: `UPDATE`, `DELETE`, `DROP COLUMN`, and physical `load_end_dts` / `is_current` columns are forbidden (`EVAL-AST-01`, `DV-COL-011`).
   - Derive validity intervals virtually via `LEAD(load_dts)` or `pit_*` tables; suppress no-op reloads via `hash_diff` anti-joins (`NOT EXISTS` against current latest row).
   - Never back-date ingestion `load_dts` to a business timestamp (`TMP-02`); track business time via a separate `applied_dts` column on bitemporal Satellites or Effectivity Satellites.

3. **Deterministic Collision-Free Hashing (`Alg A.5`):**
   - Prefix every token with its exact UTF-8 byte length (`<byte_len>:<value>`, using `OCTET_LENGTH`, never `CHAR_LENGTH` `DV-AST-002`) before `SHA-256` to prevent boundary collisions (`("AB","C")` vs. `("A","BC")`).
   - Encode null/sentinel tokens deterministically (`-1:^^` for `NULL`/unknown business keys and `NULL` Satellite payload fields; `-2:^^` for optional/inapplicable or error Link slots).
   - **Key hashes (`hk_*`):** Include `bkcc` + business key column(s) in declared role order after `UPPER(TRIM(...))`. Never hash `rec_src` or `load_dts` into `hk_*`.
   - **Payload hashes (`hash_diff`):** Include descriptive payload columns in **ASCII-alphabetical** order with case preserved, normalized numerics (e.g., `149.90` $\to$ `149.9`), and metadata columns (`hk_*`, `load_dts`, `rec_src`, `hash_diff`, `applied_dts`) excluded.

4. **Dual Zero Keys (`-1` / `-2`) vs. Satellite Ghost Records:**
   - **Hub & Link Zero Keys** solve missing parent pointers: `-1` (`0x00..00`, 64 hex zeros) marks missing mandatory/unknown keys; `-2` (`0xFF..FF`, 64 hex `f`s) marks optional, inapplicable, or corrupt values so Link joins remain lossless without relaxing inner-join integrity.
   - **Satellite Ghost Records** (`(0x00..00, 1900-01-01T00:00:00Z)` with null payloads, `rec_src='SYSTEM_SEED'`) solve radial outer-join proliferation so `pit_*` and `Z4` mart views execute purely as `INNER` equi-joins.

5. **5-Zone Architecture Boundaries (`Z0–Z4`):**

| Zone | Canonical Role | Allowed Objects | Strictly Forbidden |
| :--- | :--- | :--- | :--- |
| **`Z0` (`bronze`)** | Raw landing + static code lookup | Raw source copies, `ref_*` dictionaries | Mutating history, business-key unification |
| **`Z1` (`staging`)** | 1:1 per-source alignment & hashing | `CAST`, `TRIM`/`UPPER`, `hk_*` & `hash_diff`, rename aliases, `CAST(NULL)` | Cross-table `JOIN`s, business filters, `CASE..WHEN` soft logic |
| **`Z2` (`raw_vault`)** | Auditable insert-only system of record | `hub_*`, `lnk_*`, `t_lnk_*`, `hal_*`, `sat_*`, `mas_*`, `esat_*`, `sat_*_pii`, `sat_*_ext_vN` | `UPDATE`/`DELETE`, `load_end_dts`, multi-source Satellites |
| **`Z3` (`business_vault`)** | Sparse business rules & query engines | `sal_*`, `vw_<esat>_intervals`, `pit_*`, `brg_*`, `bsat_*` | Mirroring `Z2` 1:1, replacing `Z2`, leaking `-1`/`-2` zeros |
| **`Z4` (`information_mart`)** | Disposable consumption layer | `vw_<hub>_current`, star/flat views & marts | Unprotected `*_pii` exposure, storing sole history |

6. **100% Column Accounting & Additive Evolution (`EVO-01..08`):**
   - Every physical source column must be explicitly accounted for: Business Key, Foreign Key, Payload, PII, Degenerate/Child Key, Business-Effective Timestamp, Dropped Surrogate, or Ignored Ingestion Metadata.
   - Across schema waves, deployed Hub BKs, Link participant slots, and existing Satellite `hash_diff` recipes are **locked**: route new attributes to `sat_*_ext_vN`, project dropped columns as `CAST(NULL)` in `Z1`, and alias verified renames in `Z1`.

---

## 2. Step-by-Step DV 2.0 Modeling Reasoning Loop

Run this 6-step loop on every source table, multi-source catalog, or incremental evolution wave:

### Step 1: Audit & Triage Every Source Column (100% Coverage)
- Inspect column semantics, null rates, uniqueness, and sample values before proposing entities.
- Classify each column into one exact role: **Business Key**, **Foreign Key**, **Descriptive Payload**, **Regulated PII**, **Degenerate / Child Dependent Key (`cdk`)**, **Business-Effective Timestamp (`applied_dts` / `event_dts`)**, **System Surrogate (`id`)**, or **Technical Audit Churn** (`updated_at`, `batch_id`, `etag`, `row_hash`).
- Exclude pure ingestion-churn columns from standard Satellite `hash_diff` (`DV-AP-011`) unless the column genuinely establishes a bitemporal business-validity timeline.
- *Exit Check:* Zero unmapped source columns remain.

### Step 2: Identify Core Business Concepts & Assign 3-Tier `BKCC`
- Name Hubs after **shared business concepts** (`hub_customer`, `hub_order`), never source tables (`hub_crm_customers` $\to$ `DV-AP-001` silo failure).
- Reject integer surrogate PKs (`id`, `*_sk`) whenever a natural key exists (`best_non_surrogate_bk_uniqueness >= 0.99`, `DV-AP-003`).
- Assign each Business Key to one **3-Tier Authority Tier** and `bkcc` (`references/principles-and-hashing.md`):
  - `TIER_1_GLOBAL_STANDARD` (ISO currency, LEI, ISIN, UUIDv4) $\to$ `bkcc='GLOBAL'` (passive integration across sources).
  - `TIER_2_ENTERPRISE_SOR` (enterprise `customer_code`, `order_no`) $\to$ shared enterprise `bkcc` (such as `'GLOBAL'`) when systems share the identical namespace; otherwise source-scoped `bkcc`.
  - `TIER_3_LOCAL_SCOPED` (application-local `shipment_id`, legacy key when no natural key exists) $\to$ explicit source `bkcc` (e.g., `'WMS'`), **never** `'GLOBAL'`.
- If two systems represent the same concept with incompatible tiers, colliding local IDs, or different key arity, keep separate `bkcc` values on the Hub and resolve them in `Z3` with a directional Same-As Link (`sal_*`: `MASTER` / higher tier first).
- *Exit Check:* Each concept maps cleanly to passive integration or a directional `Z3 sal_*`, with explicit `survivorship_priority` if multi-source.

### Step 3: Classify Relationships, Events, Nullability & Lifecycles
- Represent every cross-Hub FK or $M:N$ intersection as a Link; place intra-event sub-keys (like `line_no`) into `degenerate_keys` on the Link instead of fabricating a child Hub (`AP-15`).
- Pick **`t_lnk_*`** *only* for strictly immutable, non-revisable events (zero Satellites allowed under `DV-STR-009`; place immutable measures inline on `t_lnk_*`).
- Pick **`lnk_*`** for mutable or long-lived associations. When memberships or assignments change over time (`fk_turnover > 0` or effective dates), attach a single-source `Z2 esat_*` declaring a strict subset **driving key** (`driving_keys` $\subsetneq$ Link Hub FKs) and expose closed intervals in `Z3 vw_<esat>_intervals`.
- For nullable optional FKs (`carrier_code IS NULL`), preserve the optional role on the Link with `is_nullable=True`, route `NULL` FK values to the `-2` Error/Inapplicable Hub key (`0xFF..FF`), and keep `hk_lnk` non-zero (`BRK-02b`). Only split genuine sparse optional dimensions off `>= 5`-Hub mega-links into companion binary Links (`DV-AP-002`).
- *Exit Check:* Every Link has $\ge 2$ Hub roles (including `hal_*` / `sal_*`), zero chained Link-to-Link edges, and clear mutability semantics.

### Step 4: Group & Specialize Satellites (`sat_`, `mas_`, `sat_*_pii`)
- Bind every Satellite to **one parent** (`DV-STR-005`) and **one source** (`DV-STR-012`); never blend multiple sources into one Raw Vault Satellite.
- Isolate regulated PII (`email`, `ssn`, `iban`, phone, tax ID, street address) unconditionally into **`sat_*_pii`** (`Alg A.1`) and exclude it from default `Z4` consumption views (`DV-AP-009`).
- Check potential `(parent_hk, load_dts)` collisions before choosing Satellite subtype:
  - Sequential historical updates differentiated by a business timestamp (`updated_at`, `status_ts`) $\to$ **bitemporal `sat_*`** (`is_bitemporal=True`, `applied_dts_col`), **not** `mas_*`.
  - Multiple concurrently valid sibling rows at the same load/effective timestamp $\to$ **`mas_*`** with explicit non-null **Child Dependent Key(s)** (`child_dependent_keys`, `DV-STR-008`).
- Apply the **YAGNI Velocity Guard** before splitting non-PII Satellites by update rate: split *only* when all three thresholds hold—`>= 10` descriptive columns, `>= 100x` rate spread, and `>= 50 MiB/day` write amplification (`DV-AP-005`/`006`).
- *Exit Check:* One source per Satellite, PII isolated, CDC timestamps distinguished from concurrent CDKs, no micro-satellite bloat.

### Step 5: Demote Static Lookups (`Z0 ref_*`) & Design `Z3`–`Z4`
- Demote low-cardinality code/status/tier dictionaries ($\le 20\text{–}50$ codes) to **`Z0 ref_*`**, remove redundant code Hubs/Links (`Alg A.2`, `DV-AP-004`), and **retain the natural code column inside the owning Satellite's `hash_diff`** so state transitions remain historically tracked.
- Materialize **`Z3 pit_*`** once a Hub accumulates $\ge 2$ non-MAS Satellites (required at $\ge 3$ Satellites under `DV-AP-012`), **`Z3 brg_*`** for recurring 2–4 hop analytical chains, and **`Z4 vw_<hub>_current`** using explicit `survivorship_priority` `COALESCE` across unified non-PII, non-MAS Satellites (`DV-STR-017`).
- *Exit Check:* Analytical views read via `pit_*` / `brg_*` with `-1`/`-2` root rows excluded (`DV-DYN-014`) and `sat_*_pii` protected.

### Step 6: Stress-Test Against Antipatterns, Wave-2 Locks & Real Data
- Audit for structural blockers (`DV-STR-*`, `DV-AP-001..012`), exclude pure churn timestamps from standard `hash_diff` (`DV-AP-011`), widen volatile `DECIMAL` columns proactively to `DECIMAL(38,10)`, and route Wave-2 additions exclusively to `sat_*_ext_vN`.
- Test against concrete sample rows: verify Hub/Link BK uniqueness, zero orphan FKs, Ghost/Zero key joins, `hash_diff` suppression of unchanged reloads, and idempotent replay ($\Delta\text{rows} = 0$).
- **Ask the Domain Steward** (never guess silently on):
  - `P1` Cross-source Hub integration (`GLOBAL` vs. `sal_*`) and conflicting-attribute `survivorship_priority`.
  - `P2` Materialized multi-hop reporting grains (`brg_*`, 2–4 Link hops).
  - `P3` Mutable relationship lifecycles (`lnk_*` + `esat_*` + driving key) vs. immutable events (`t_lnk_*`).
  - `P4` Surrogate PK promotion (`DV-AP-003`) and code-table demotion (`auto_ref_table` vs. `keep_in_satellite`).
- *Exit Check:* Sample-row checks pass and unresolved steward choices are explicitly surfaced (`references/scenarios-and-options.md`).

---

## 3. Entity Classification Decision Tree

```text
Inspect Source Element / Table / Attribute Group
├── Static/low-cardinality code dictionary (<=50 codes: order_status, currency)?
│   └── YES ─▶ Z0 ref_<domain> (join by natural code; retain code col in parent sat_* hash_diff)
└── NO
    ├── Core business concept with stable natural or scoped BK?
    │   └── YES ─▶ Z2 hub_<concept> (hk_, bkcc, bk_1..n, load_dts, rec_src)
    │       ├── Same non-colliding keyspace? ─▶ Shared bkcc ('GLOBAL') = Passive Integration
    │       └── Source-local or colliding BKs? ─▶ Source bkcc + Z3 sal_<concept> (MASTER -> DUPLICATE)
    ├── Association, FK, hierarchy, or event across >= 2 Hub roles?
    │   └── YES
    │       ├── Recursive parent-child hierarchy on 1 Hub ─▶ Z2 hal_<concept> (hk_parent, hk_child)
    │       ├── Alias/duplicate merge on 1 Hub ─▶ Z3 sal_<concept> (hk_master, hk_duplicate)
    │       ├── Immutable atomic event (never updates) ─▶ Z2 t_lnk_<event> (inline measures, 0 Sats)
    │       └── Mutable/stateful relationship ─▶ Z2 lnk_<rel> (nullable optional FK maps to -2 0xFF..FF)
    │           └── Relationship turns over over time? ─▶ Z2 esat_<lnk>_<src> (driving_keys)
    │                                                  + Z3 vw_<esat>_intervals
    ├── Descriptive context or lifecycle tracking on 1 Hub or 1 Link (1 source feed)?
    │   └── YES
    │       ├── Regulated PII (email, SSN, IBAN, phone) ─▶ Z2 sat_<parent>_<src>_pii (exclude from Z4)
    │       ├── New columns on sealed Wave-1 Satellite ─▶ Z2 sat_<base>_ext_vN (keep v1 hash_diff)
    │       ├── Concurrent multi-active rows at same timestamp ─▶ Z2 mas_<parent>_<ctx> (+ non-null cdk)
    │       ├── Sequential CDC versions with business timestamp ─▶ Z2 sat_<parent>_<src> (+ applied_dts)
    │       └── Standard single-active descriptors ─▶ Z2 sat_<parent>_<src> (YAGNI velocity guard)
    └── Cross-entity analytical performance structure (after Z2)?
        ├── Multi-Satellite radial snapshot alignment ─▶ Z3 pit_<hub> (Ghost Record equi-join)
        └── Recurring 2-4 hop Link traversal ─▶ Z3 brg_<chain> (connected, edge-acyclic except hal_*)
```

### Entity Prefix Quick-Reference (All 13 Types)

| Prefix | Zone | Grain / Key Identity | Parent / Children Constraints |
| :--- | :--- | :--- | :--- |
| `ref_<domain>` | `Z0` | Natural code (`code`) | No Hub/Link wrapper; code stays in owning `sat_*` |
| `hub_<concept>` | `Z2` | `hk_<concept>` from `(bkcc, bk_*)` | Zero FKs, zero descriptors; has `sat_*` / Link children |
| `lnk_<rel>` | `Z2` | `hk_lnk_<rel>` from participant Hub `hk_*` + `degenerate_keys` | $\ge 2$ Hub FKs (`-2` allowed if nullable); `sat_*` / `esat_*` optional |
| `t_lnk_<event>` | `Z2` | `hk_t_lnk_<event>` from Hub `hk_*` + `degenerate_keys` | $\ge 2$ Hub FKs; **zero Satellites** (`DV-STR-009`), measures inline |
| `sal_<concept>` | `Z3` | `hk_sal_<concept>` (`hk_master`, `hk_duplicate`) | Both FKs target same Hub (`Z3` disambiguation; no direct self-join) |
| `hal_<concept>` | `Z2` | `hk_hal_<concept>` (`hk_parent`, `hk_child`) | Both FKs target same Hub (tree/graph parent-child edges) |
| `sat_<p>_<src>` | `Z2` | `(parent_hk, load_dts)` (+ `applied_dts` if bitemporal) | 1 parent (`hub_`/`lnk_`) + 1 source; Ghost seed required |
| `mas_<p>_<ctx>` | `Z2` | `(parent_hk, load_dts, cdk_*)` | Concurrent rows at same timestamp; requires non-null `cdk` |
| `esat_<l>_<src>` | `Z2` | `(hk_lnk, load_dts)` | Attached to 1 `lnk_*` with strict subset `driving_keys`; powers `Z3` view |
| `sat_*_pii` | `Z2` | `(parent_hk, load_dts)` | Holds regulated PII only (`Alg A.1`); excluded from default `Z4` views |
| `sat_*_ext_vN` | `Z2` | `(parent_hk, load_dts)` | Wave-2+ additive attributes (`N >= 2`); keeps v1 `hash_diff` sealed |
| `pit_<hub>` | `Z3` | `(hk_<hub>, snapshot_dts)` | Joins Hub + $\ge 2$ non-MAS Satellites via Ghost Record `INNER` join |
| `brg_<chain>` | `Z3` | Chain of traversed Hub/Link keys (+ `snapshot_dts`) | Pre-joins 2–4 Link hops for fast `Z4` mart consumption |

---

## 4. Pre-Finalize Quick Audit Checklist & Red Flags

Verify every answer below before emitting DDL, dbt models, or IR:

| Check | Red Flag (Stop & Fix) | Corrective Action |
| :--- | :--- | :--- |
| Concept-first Hubs | `hub_crm_customer` / `hub_erp_customer` without bridge (`DV-AP-001`) | Unify under shared `bkcc='GLOBAL'` or isolate `bkcc` + `Z3 sal_customer` |
| Natural vs. Surrogate BKs | Auto-increment `id` used while `customer_code` exists (`DV-AP-003`) | Triage `id` as `SYSTEM_SURROGATE_DROPPED`; promote natural BK |
| Static Lookups | Status/tier code promoted to Hub (`DV-AP-004`, `ONT-AP-002`) | Demote to `Z0 ref_*` (`Alg A.2`); retain natural code in `sat_*` `hash_diff` |
| Mutable vs. Event Links | `fk_turnover > 0` on `t_lnk_*`, or `lnk_*` missing `esat_*` (`DV-AP-007`/`008`) | Use `lnk_*` + `Z2 esat_*` (`driving_keys`); reserve `t_lnk_*` for zero-Sat events (`DV-STR-009`) |
| Optional Link FKs | Nullable FK (`carrier_code IS NULL`) dropped or forced to split prematurely | Set `is_nullable=True` (`-2` `0xFF..FF` FK + non-zero `hk_lnk`, `BRK-02b`) unless $\ge 5$-Hub mega-link |
| Bitemporal vs. `MAS` | Mutable `tracking_no` picked as `mas_` CDK on sequential CDC (`DV-DYN-004`) | Use `is_bitemporal=True, applied_dts_col='updated_at'` on `sat_*` |
| Churn-Free `hash_diff` | Technical `updated_at` / `batch_id` inside non-bitemporal `hash_diff` (`DV-AP-011`) | Triage tech clock as `SYSTEM_METADATA` (excluded from `hash_diff`) |
| PII & End-Date Hygiene | `email` inside `sat_customer` or physical `load_end_dts` (`DV-AP-009`/`COL-011`) | Move PII to `sat_*_pii`; compute intervals virtually via `LEAD(load_dts)` |
| `Z3`/`Z4` Readiness | $\ge 3$ Satellites without `pit_*` (`DV-AP-012`), or `0x00`/`0xFF` leaked (`DV-DYN-014`) | Add `Z3 pit_*` (Ghost equi-join) and filter zero roots out of `Z3`/`Z4` views |
| Wave-2+ Stability | `ADD`/`DROP COLUMN` or edited `hash_diff` on deployed Wave-1 `sat_*` (`DV-EVO-004`/`006`) | Route additions to `sat_*_ext_vN`; stage drops as `CAST(NULL)` in `Z1` |

---

## 5. Reference Index (Progressive Disclosure)

Load only the reference file needed for your active reasoning step:

| Reference | Load When You Need To... |
| :--- | :--- |
| [`references/principles-and-hashing.md`](references/principles-and-hashing.md) | Choose `TIER_1..3` `bkcc`, decide passive vs. `sal_*` integration, construct Dual Zero Keys (`-1`/`-2`) vs. Ghost Records, implement UTF-8 byte-length-prefixed `SHA-256` hashing (`Alg A.5`), or enforce `Z0–Z4` and `INV-01..06`. |
| [`references/scenarios-and-options.md`](references/scenarios-and-options.md) | Resolve modeling decision forks `(a)–(h)`: multi-source BKCC, bitemporal CDC vs. `mas_*`, surrogate traps, `ref_*` demotion, nullable `-2` FKs vs. splitting, `esat_*` vs. `t_lnk_*`, PII + YAGNI thresholds, and Wave-2 `ext_vN` evolution, with steward questions. |
| [`references/antipattern-catalog.md`](references/antipattern-catalog.md) | Audit a schema against `ONT-AP-001..005`, `DV-AP-001..012`, `DV-STR/COL/EVO/DYN-*`, and inspect deterministic signals plus **Enforced** vs. **Planned / GitHub Issue #265** status in `open-dv`. |
| [`references/worked-examples.md`](references/worked-examples.md) | Trace source-row $\to$ pre-hash $\to$ `SHA-256` $\to$ Vault-row walkthroughs on the 5-table online-retail dataset (`CUST-1001`, `crm_customers.id` surrogate trap, `updated_at` churn, `SHP-901` bitemporal CDC vs. `mas_*`, `SHP-902` `-2` `BRK-02b`, `order_status` demotion, Wave-2 `ext_v2`). |

---

## 6. Pairing with `opendv-modeling` (When `open-dv` Is Installed)

When working inside an `open-dv` repository, pair this vendor-neutral reasoning skill with `opendv-modeling` (and `opendv-grounding` for ontology grounding):

1. **Reason First (`data-vault-2-modeling`):** Decompose concepts, pick 3-Tier `bkcc`, classify CDC vs. `mas_*` and `t_lnk_*` vs. `lnk_*` + `esat_*`, isolate PII, and prepare steward clarifications.
2. **Fetch Live Contracts & Profile (`opendv --json model spec` / `profile`):** Place the global `--json` flag *before* `model`, retrieve live JSON Schemas (`--part all`), pull focused rules or skill docs on demand (`--part skill`, `--topic DV-DYN-004`, or MCP `opendv://skills/data-vault-2-modeling`), and pass `--max-questions 0` to `model profile` when auditing so `P4-SURR` questions are never hidden behind pagination (`hint_survey.py`, Issue `#265` Gap 1). Use `opendv skills export` to install bundled skills into any workspace from the Python wheel.
3. **Bind Preferences & Author IR:** Map steward choices directly into `ModelingPreferences` (`multi_source_hub_strategy`, `surrogate_key_strategy`, `low_cardinality_strategy`, `esat_on_mutable_links`, `link_cardinality_strategy`) and construct `DraftVaultIR` JSON.
4. **Certify Without Hand-Written SQL (`opendv --json model verify` / `run`):** Let `L1` codemods (`Alg A.1–A.9b`), static gates `V1–V5`, `:memory:` DuckDB proving `V6`, and `V6b` certify the vault (`CERTIFIED_FAST` / `CERTIFIED`)—with `RemediationHint.skill_ref` linking back to exact rule guidance—before Step-7 deterministic emitters compile dialect SQL (`11` warehouse targets).

---

## How to Present Results to the User

- **Verdict first, plain English default:** Open with a 1-line design verdict (`Ready` / `Needs Your Decision` / `Blocked — Fix Required`) and describe structures in plain English with DV2 names in parentheses (e.g., **Core Entity (`hub_customer`)**); switch to DV2 shorthand once the user uses it.
- **Cap tables & rank risks:** Show 5–8 rows per table (`+N more` to expand) and sort findings by *Hard to Undo Later* before *Safe to Defer*, explaining business impact in one line.
- **Close with Next Steps:** End with 1–3 numbered options (marking one **(Recommended)**). For a guided end-to-end Open-DV walkthrough, hand off to `opendv-copilot`.
