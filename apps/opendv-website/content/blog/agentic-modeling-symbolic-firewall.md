# Agentic Data Vault 2.0 Modeling (Part 2): Fixpoint Rewrites, Anti-Patterns, and Proofs

In [Part 1](/blog/agentic-modeling-context-and-synthesis/), declarative synthesis produced Attempt 1 alongside steward rulings (`is_nullable: true` on optional shipments). Yet Attempt 1 still carried structural mistakes: it kept sensitive `email` columns inside a standard Satellite, drafted `order_status` as a standalone Hub, omitted effectivity tracking on `lnk_shipment_carrier`, marked `sat_shipment_wms` non-bitemporal, and forged approval flags on a waiver.

Rather than burning extra LLM turns lecturing a model over rules that deterministic algorithms can repair in milliseconds, the pipeline routes every draft through a **three-layer symbolic firewall**:
1. **Fixpoint Graph Rewrites** — normalize PII, enumerations, collision codes, effectivity tracking, and Point-in-Time bridges deterministically until convergence.
2. **Policy-Driven Anti-Pattern Audit** — enforce Data Vault structural rules consistently without prompt drift.
3. **Two-Track Analytical Proofs** — verify synthetic edge-case safety *and* execute real profiled rows inside isolated in-memory DuckDB connections.

![Deterministic Fixpoint Rewrites and Dual Zero Key Integrity on Optional Shipments](/images/blog/agentic-modeling-symbolic-firewall/l1-fixpoint-before-after.svg "Part 2: Deterministic fixpoint rewrite cascade, auto-generated Customer PIT bridge, and Dual Zero Key hashing on unshipped optional links.")

## 1. Deterministic Fixpoint Structural Rewrites

Before any proof SQL executes, a **fixed-point rewrite pass** runs a fixed rule sequence repeatedly (up to convergence) until the normalized model's canonical digest stops changing [\[1\]](#note-1-fixpoint-codemod-cascade):

| Rewrite Pass | Attempt-1 Input | Deterministic Transformation on Online-Retail | Conceptual Data Vault Rationale |
| :--- | :--- | :--- | :--- |
| **1. Wave-Drift Guard** | Wave-1 baseline | No-op in Wave 1; in Wave 2, routes added attributes into companion extension Satellites rather than mutating deployed tables. | Prevents rewriting historical hash digests across schema evolutions. |
| **2. Key Collision & Optionality** | `hub_customer` (`GLOBAL`), `SHP-902` (`carrier_code=NULL`) | Preserves explicit shared collision codes (`GLOBAL` / `WMS`) and keeps `hub_carrier` optional on `lnk_shipment_carrier`. | Avoids splitting `CUST-1001` across CRM/ERP and stops dropping unshipped orders. |
| **3. Lookup Demotion** | `hub_order_status` + connecting Link | Demotes low-cardinality `order_status` into a Zone-0 reference table, removes the unnecessary Link, and restores natural `order_status` into Order details. | Eliminates write-hotspot Hub bottlenecks caused by tiny code domains. |
| **4. Mutable Link Effectivity** | Bare `lnk_shipment_carrier` | Detects `12%` foreign-key churn (`SHP-901`: `CAR-UPS -> CAR-FEDEX`) + `updated_at`; attaches an Effectivity Satellite driven by shipment + interval views. | Tracks ownership changes strictly via append-only inserts instead of destructive updates. |
| **5. PII Isolation & YAGNI Guard** | `email` inside `sat_customer_crm` / `erp` | Splits `email` into dedicated PII Satellites (`sat_customer_crm_pii`, `sat_customer_erp_pii`), while keeping tiny 3-column general Satellites unsplit. | Isolates GDPR/retention deletes without over-fragmenting narrow tables. |

### The Dual Zero Key Pattern on Optional Shipments (`SHP-902`)

Optional relationships (`wms_shipments` where `carrier_code IS NULL` on `SHP-902`) create a classic Data Vault paradox: using an `unknown (-1)` sentinel conflates **missing data errors** with **valid unshipped business states**, while using `NULL` breaks inner/equi-joins in SQL warehouses.

Open-DV resolves this with the **Dual Zero Key pattern** (`-1` for Missing/Unknown, `-2` for Optional/Inapplicable) [\[2\]](#note-2-dual-zero-key-and-pit-generation):
1. **Parent Hub Foreign Key (`hk_carrier`):** When an optional participant key is `NULL`, the carrier Hub foreign key short-circuits deterministically directly to the all-`0xff` inapplicable sentinel—never inserting fake rows into `hub_carrier`.
2. **Link Hash Key (`hk_shipment_carrier`):** The Link hash key still hashes the raw canonicalized `(collision_code, key)` tokens across every slot, encoding the missing optional carrier leg as explicit `-2` sentinel tokens:

$$h_{\text{link}} = \operatorname{SHA256}\!\left(\text{"3:WMS||7:SHP-902||-2:\textasciicircum\textasciicircum||-2:\textasciicircum\textasciicircum"}\right)$$

Because `SHP-902` provides a real shipment key, `hk_shipment_carrier` computes a unique non-zero, non-`ff` primary key—keeping unshipped order `ORD-5002` safely joined and auditable.

### Auto-Generated Point-in-Time Bridges

Once fixed-point normalization stabilizes into `4` Hubs, `3` Links, `7` Satellites (`2` PII + `5` Standard), `1` Effectivity Satellite, and `1` Reference Table, a builder pass scans multi-satellite Hubs and **automatically synthesizes `pit_customer`** (`hub_customer` spans 4 Satellites across CRM and ERP), eliminating join fan-out overhead without waiting on a manual critic warning [\[2\]](#note-2-dual-zero-key-and-pit-generation).

## 2. Policy-Driven Anti-Pattern Auditing

![Policy-Driven Anti-Pattern Audit and Two-Track In-Memory Analytical Proofs](/images/blog/agentic-modeling-symbolic-firewall/two-track-duckdb-proof.svg "Part 2: Policy governance, read/insert AST checks, and dual isolated analytical proofs combining synthetic traps with real profiled rows.")

Next, a deterministic auditor evaluates Data Vault anti-patterns across configurable governance policies (`balanced` default vs. strict enforcement) [\[3\]](#note-3-anti-pattern-policy-modes):

- **Surrogate vs. Scoped Key Hygiene:** Confirms auto-increment `crm_customers.id` stays dropped while application-scoped `shipment_id` remains valid under explicit `WMS` scoping.
- **Hash-Diff Column Purity & Churn:** Verifies technical load timestamps, hash keys, and driving timestamps stay excluded from payload hash-diffs so every reload doesn't trigger spurious `> 95%` duplicate inserts (`updated_at` on `wms_shipments` serves explicitly as an effectivity timestamp, while `signup_channel` stays safely versioned).
- **Policy Enforcement:** Critical integrity failures always block progression; softer architectural best practices surface either as advisory signals requiring human/critic review (`balanced`) or hard blockers (`strict`). *(See the full catalog in [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/).)*

## 3. Two-Track In-Memory Analytical Proofs

Static JSON rules cannot prove how compiled `INSERT INTO` and `LEFT JOIN` queries behave on tricky edge cases. After a static SQL AST check confirms the compiled plan contains zero destructive mutations (`UPDATE`, `DELETE`, `DROP`, `SELECT *`), Open-DV spins up **two strictly isolated in-memory DuckDB sandboxes** [\[4\]](#note-4-two-track-duckdb-proving):

1. **Track 1 — Synthetic Structural Edge Proofs:** Executes generated DDL/DML across synthetic test batches designed to break naive SQL: optional `NULL` Link edges asserting Dual Zero Key invariants verbatim, duplicate reload idempotency checks, UTF-8 / delimiter collision probes, and `+31`-day bitemporal restatements + PIT rebuilds.

```sql
SELECT COUNT(*) FROM raw_vault.lnk_shipment_carrier
WHERE hk_shipment_carrier <> UNHEX(REPEAT('00', 32))
  AND hk_shipment_carrier <> UNHEX(REPEAT('ff', 32))
  AND hk_carrier = UNHEX(REPEAT('ff', 32));
```

2. **Track 2 — Real-Data Execution Proof (Zero PII Exposure):** Maps deterministic `<PII:16hex>` tokens into type-valid synthetic scalars inside local memory so actual source row shapes run against compiled SQL without exposing customer emails:
   - **Catches the `SHP-901` Grain Collision:** Because Attempt 1 set `sat_shipment_wms` to `is_bitemporal: false`, loading both `2026-12-01` (`TRK-10A`) and `2026-12-02` (`TRK-99Z`) rows for `SHP-901` hits a primary-key / grain violation (`2` distinct hash-diffs under one load timestamp!). An automated remediator inspects candidate timestamp columns and emits a precise counterexample: **`updated_at` tracks sequential bitemporal supersession (`is_bitemporal: true`)**.
   - **Protects Partial Samples from False Orphan Alarms:** Out of `6` Link-to-Hub edges, `5` complete edges verify cleanly (including optional `SHP-902`), while `crm_customers` (profiled earlier as a partial `50,000`-row sample) is safely flagged as `SKIPPED_PARTIAL_SAMPLE` rather than raising false missing-parent failures.

Attempt 1 now stops cleanly with **one actionable proof counterexample** on `sat_shipment_wms`. In [Part 3: Critics, Hash Canonicalization, SQL & Evolution](/blog/agentic-modeling-critics-and-evolution/), the refinement loop resolves that grain failure, runs semantic critics, compiles deterministic multi-zone SQL, and evolves safely into Wave 2.

---

## Implementation Notes & Source References

> [!NOTE]
> Exact `L1` algorithm numbers, `BRK-02b` symbols, `V6b` / `V6` DuckDB probe settings, and module paths on `main` are collected below.

#### Note 1: Fixpoint Codemod Cascade
Implemented in `run_l1_codemods()` ([`src/opendv/verifier/l1_codemods.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/l1_codemods.py)) with `max_passes = 3` (early exit on invariant `sha256_jcs(working)`) in strict order `Alg A.9a -> Alg A.4 -> Alg A.2 -> Alg A.3 -> Alg A.1`:
- **`Alg A.9a`:** Wave-2 `sat_*_ext_v2` routing & `Z1` column padding.
- **`Alg A.4` ([`_l1_drift_and_bucket_a.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_drift_and_bucket_a.py)):** Preserves explicit `bkcc_value`s (`GLOBAL` / `WMS`).
- **`Alg A.2` ([`_l1_alg_a2.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_alg_a2.py)):** Demotes hubs at `distinct <= 20` under `auto_ref_table` (standalone default `50`) via `compile_l1_options_from_preferences()`.
- **`Alg A.3` ([`_l1_rules_alg.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_rules_alg.py)):** Triggers `Z2 esat_*` (`driving_keys=["hk_shipment"]`, `applied_dts_col="updated_at"`, `load_mode="APPEND_WITH_EFFECTIVITY"`) + `Z3 vw_*_intervals` at `fk_turnover > 0.05` (`esat_turnover_threshold`).
- **`Alg A.1` ([`_l1_alg_a1.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_alg_a1.py)):** Unconditional `sat_kind="PII"` extraction; velocity split requires `>= 10` general cols, `>= 2.0` `log10` span (`100x`), and `>= 50 MiB/day`.

#### Note 2: Dual Zero Key and PIT Generation
- **`BRK-02b` Dual Zero Key:** Compiled in [`dialect_hashing.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/sql_compiler/dialect_hashing.py) and [`_ir_kernel_links.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/sql_compiler/_ir_kernel_links.py). Optional Hub FKs short-circuit via `CASE WHEN (<norm>) IS NULL THEN UNHEX(REPEAT('ff', 32))`, while Link HKs hash `"3:WMS||7:SHP-902||-2:^^||-2:^^"`.
- **Auto PIT (`pit_customer`):** `build_z3_z4_specs()` in [`_l1_z3_builders.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_z3_builders.py) emits `Z3 business_vault.pit_<hub>` automatically when any Hub accumulates `>= 2` non-MAS Satellites (clearing `DV-AP-012` post-`L1`). Promotion produces `CertifiedVaultIR` in [`vault_ir_certified.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/vault_ir_certified.py).

#### Note 3: Anti Pattern Policy Modes
Gate `V6b` ([`src/opendv/verifier/v6b_antipatterns.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/v6b_antipatterns.py), [`policy.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/policy.py)) audits **`17` rules** (`ONT-AP-001..005`, static `DV-AP-001..010, 012`, Batch-3 `DV-AP-011`) plus `DV-COL-008` across `symbolic_only`, `fast`, `balanced` (`5` hard-blockers: `DV-AP-001, 003, 009, 010, 011`; `k_max=4`, `v7_floor=90`), and `strict` (`17` hard-blockers; `k_max=6`, `v7_floor=95`). See [Data Vault 2.0 Reference Guide](/blog/dv2-agent-reference-guide/).

#### Note 4: Two Track DuckDB Proving
`SqlAstVerifier` (`Alg A.6`) + `DuckDBProver` ([`src/opendv/storage/prover/duckdb_prover.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/duckdb_prover.py), [`edge_batches.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/edge_batches.py), [`_real_data_prover.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_real_data_prover.py)):
- Sandbox limits: `:memory:`, `memory_limit="512MB"`, `threads=2`, `enable_external_access=False`, `lock_configuration=True`, `30.0s` total timeout (`15.0s`/pass).
- **Track 1 (`schema_proof`):** `4` batches covering `15` `DV-DYN` checks (`DV-DYN-002`, `012`, `015`, `DV-AP-011`).
- **Track 2 (`real_data_proof`):** `project_pii_token_for_type` maps `<PII:16hex>` cleanly; catches `DV-DYN-004` on `sat_shipment_wms` via `suggest_sat_004_remediation()` (ranking `applied_dts_col="updated_at"` priority `0`), and guards incomplete samples in `DV-DYN-007` (`SKIPPED_PARTIAL_SAMPLE`).
