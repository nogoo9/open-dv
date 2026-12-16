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

### Auto-Generated Hub-PITs, Link-PITs & Cycle-Safe `hal_*` BOM Bridges

Once fixed-point normalization stabilizes into `4` Hubs, `3` Links, `7` Satellites (`2` PII + `5` Standard), `1` Effectivity Satellite, and `1` Reference Table, a builder pass scans multi-satellite Hubs and Links and synthesizes Zone-3 query accelerators automatically [\[2\]](#note-2-dual-zero-key-and-pit-generation):
- **Hub-PITs (`pit_customer`) & Link-PITs (`pit_lnk_*`):** Whenever a Hub (`hub_customer`) or Link (`DraftPitSpec(root_entity_kind="LINK")`) accumulates `>= 2` non-MAS Satellites, Open-DV generates a Ghost-seeded PIT spine (`pit_customer`, `pit_lnk_*`) so multi-satellite joins stay equijoin-fast without manual critic intervention.
- **Cycle-Safe Bounded Recursive `hal_*` BOM Bridges:** For self-referencing hierarchical associations (such as manufacturing Bill-of-Materials assemblies), hierarchical Links (`hal_*`) lower into dialect-safe `WITH RECURSIVE` (or T-SQL `WITH`) Bridge queries tracking `_visited_path` delimiters and bounded by `max_recursion_depth`—terminating cleanly even on dirty cyclic source rows.

## 2. Policy-Driven Anti-Pattern Auditing

![Policy-Driven Anti-Pattern Audit and Two-Track In-Memory Analytical Proofs](/images/blog/agentic-modeling-symbolic-firewall/two-track-duckdb-proof.svg "Part 2: Policy governance, read/insert AST checks, and dual isolated analytical proofs combining synthetic traps with real profiled rows.")

Next, deterministic verifiers audit both upstream ontology fidelity and Data Vault anti-patterns across configurable governance policies (`balanced` default vs. strict enforcement) [\[3\]](#note-3-anti-pattern-policy-modes):

- **Forward Ontology Alignment `Gate V1b` (`DV-STR-018..023`):** Running inside `gate="V1"`, `Gate V1b` checks the certified Data Vault directly against the committed `GraphAOntology` contract—blocking dropped Concepts (`DV-STR-018`), missing Relationships or link attributes (`DV-STR-019`), missing Enumeration reference tables (`DV-STR-020`), `KeyTierEnum`/`BKCC` downgrades (`DV-STR-022`), unrealized `temporal_role` bindings or resurrected `user_excluded` columns (`DV-STR-023`), and **non-waivable PII isolation (`DV-STR-021`)** whenever `is_pii` or inherited `PII_ISOLATION` fields appear in Hubs, Links, or non-`PII` Satellites. Upstream `ONT-AP-006` (`CQ2Onto`) ensures competency questions remain structurally connected.
- **Zone-0/Zone-1 Bypass Guard (`EVAL-AST-01`):** Inside `SqlAstVerifier`, `EVAL-AST-01` inspects every compiled `CREATE`/`INSERT`/`MERGE` AST to guarantee Zone-3 Business Vault tables (`bv_sat_*`, `pit_*`, `brg_*`) and Zone-4 Information Marts read strictly from Zone-2/Zone-3 tables—never bypassing Raw Vault to read `bronze.*` or `staging.*` directly.
- **Surrogate vs. Scoped Key Hygiene:** Confirms auto-increment `crm_customers.id` stays dropped while application-scoped `shipment_id` remains valid under explicit `WMS` scoping.
- **Hash-Diff Column Purity & Churn:** Verifies technical load timestamps, hash keys, and driving timestamps stay excluded from payload hash-diffs so every reload doesn't trigger spurious `> 95%` duplicate inserts (`updated_at` on `wms_shipments` serves explicitly as an effectivity timestamp, while `signup_channel` stays safely versioned).
- **Policy Enforcement:** Critical integrity failures always block progression; softer architectural best practices surface either as advisory signals requiring human/critic review (`balanced`) or hard blockers (`strict`). *(See the full catalog in [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/).)*

## 3. Two-Track In-Memory Analytical Proofs

Static JSON rules cannot prove how compiled `INSERT INTO` and `LEFT JOIN` queries behave on tricky edge cases. After `SqlAstVerifier` (`Alg A.6` + `EVAL-AST-01`) confirms the compiled plan contains zero destructive mutations (`UPDATE`, `DELETE`, `DROP`, `SELECT *`) and zero Zone-0/Zone-1 bypasses, Open-DV spins up **strictly isolated in-memory DuckDB sandboxes** (`DuckDbProverAdapter`) across complementary proof tracks [\[4\]](#note-4-two-track-duckdb-proving):

1. **Track 1 — Synthetic Structural, Dirty-Bronze & Bitemporal Edge Proofs:** Executes generated DDL/DML across synthetic test batches designed to break naive SQL: optional `NULL` Link edges asserting Dual Zero Key invariants verbatim, duplicate reload idempotency checks (`DV-DYN-012`), dirty-Bronze BK canonicalization and UTF-8 / delimiter collision probes (`DV-DYN-002`), and Batch-4 forward, **`-15d` retroactive late-arrival**, and **same-`applied_dts` restatement** proofs + PIT rebuilds (`DV-DYN-008`, `DV-DYN-015`).

```sql
SELECT COUNT(*) FROM raw_vault.lnk_shipment_carrier
WHERE hk_shipment_carrier <> UNHEX(REPEAT('00', 32))
  AND hk_shipment_carrier <> UNHEX(REPEAT('ff', 32))
  AND hk_carrier = UNHEX(REPEAT('ff', 32));
```

2. **Track 2 — Real-Data Execution, Pass-1 Seeding & Salted Digest RI (Zero PII Exposure):** Maps deterministic `<PII:16hex>` tokens into type-valid synthetic scalars inside local memory so actual source row shapes run against compiled SQL without exposing customer emails:
   - **Catches the `SHP-901` Grain Collision & Composite `MAS` `CDK`s:** Because Attempt 1 set `sat_shipment_wms` to `is_bitemporal: false`, loading both `2026-12-01` (`TRK-10A`) and `2026-12-02` (`TRK-99Z`) rows for `SHP-901` hits a primary-key / grain violation (`2` distinct hash-diffs under one load timestamp!). An automated remediator inspects candidate timestamp columns and emits a precise counterexample: **`updated_at` tracks sequential bitemporal supersession (`is_bitemporal: true`)**—and for non-temporal repeating line items, `find_candidate_cdk()` discovers `1..3`-column composite `MAS` `CDK` hints.
   - **Pass-1 Cross-Keyspace Seeding & `> 5,000`-Row Salted Digest RI:** When `crm_customers` arrives as an incomplete `50,000`-row sample, `DuckDbProverAdapter` performs **Pass-1 cross-keyspace Hub seeding** across sibling edges and checks `> 5,000`-row incomplete parent Hubs using bounded **salted uint64 `target_key_digests` Referential Integrity** (`_digest_ri_prover.py`)—proving zero orphan foreign keys without shipping raw parent rows or raising false incomplete-sample alarms.
3. **Track 3 — `CQ2SQL` Competency Proofs & Metamorphic Invariants (`MR-1..MR-3`):** Compiles declared `CompetencyQuestionSpec` questions directly into read-only DuckDB queries (`CQ2SQL`) verifying fan-out-free and PII-free execution, while metamorphic probes verify **row-chunking invariance (`MR-1`)**, **idempotent append replay (`MR-2`)**, and **attribute-order permutation hash invariance (`MR-3`)**.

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
- **`BRK-02b` Dual Zero Key:** Compiled in [`dialect_hashing.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/sql_compiler/dialect_hashing.py) and [`_ir_kernel_links.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_ir_kernel_links.py). Optional Hub FKs short-circuit via `CASE WHEN (<norm>) IS NULL THEN UNHEX(REPEAT('ff', 32))`, while Link HKs hash `"3:WMS||7:SHP-902||-2:^^||-2:^^"`.
- **Auto Hub-PITs (`pit_customer`), Link-PITs (`pit_lnk_*`) & Recursive `hal_*` BOM Bridges:** `build_z3_z4_specs()` in [`_l1_z3_builders.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_z3_builders.py) emits `Z3 business_vault.pit_<hub>` and Link-PITs (`DraftPitSpec(root_entity_kind="LINK")` -> `pit_lnk_*`) automatically whenever a Hub or Link accumulates `>= 2` non-MAS Satellites (clearing `DV-AP-012` post-`L1`). Cycle-safe bounded recursive `hal_*` BOM Bridges compile in [`_recursive_bridge_dml.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/sql_compiler/_recursive_bridge_dml.py) with `_visited_path` and `max_recursion_depth` validation in [`_v1_bridge_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v1_bridge_rules.py). Promotion produces `CertifiedVaultIR` in [`vault_ir_certified.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/vault_ir_certified.py).

#### Note 3: Anti Pattern Policy Modes
- **Forward Alignment `Gate V1b` (`DV-STR-018..023`):** [`_v1b_ontology_alignment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v1b_ontology_alignment.py) and [`_v1b_tier_temporal.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v1b_tier_temporal.py) emit under `gate="V1"`, enforcing Concept-to-Hub (`018`), Rel-to-Link (`019`), Enum-to-Ref (`020`), **non-waivable PII isolation (`021`)**, KeyTier/BKCC (`022`), and `temporal_role`/`user_excluded` (`023`), alongside `ONT-AP-006` (`CQ2Onto` in [`_cq_ontology_coverage.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_cq_ontology_coverage.py)).
- **`EVAL-AST-01` & Gate `V6b`:** [`_ast_bv_and_zone_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/_ast_bv_and_zone_rules.py) blocks Zone-0/Zone-1 bypasses inside `SqlAstVerifier`. Gate `V6b` ([`src/opendv/verifier/v6b_antipatterns.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/v6b_antipatterns.py), [`policy.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/policy.py)) audits **`18` rules** (`ONT-AP-001..006`, static `DV-AP-001..010, 012`, Batch-3 `DV-AP-011`) across `symbolic_only`, `fast`, `balanced` (`5` hard-blockers: `DV-AP-001, 003, 009, 010, 011`; `k_max=4`, `v7_floor=90`), and `strict` (`k_max=6`, `v7_floor=95`), while `DV-COL-008` is enforced earlier in Gate `V2` ([`_v2_v3_checks.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v2_v3_checks.py)). See [Data Vault 2.0 Reference Guide](/blog/dv2-agent-reference-guide/).

#### Note 4: Two Track DuckDB Proving
`SqlAstVerifier` (`Alg A.6` + `EVAL-AST-01`) + `DuckDbProverAdapter` ([`duckdb_prover.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/duckdb_prover.py), [`_digest_ri_prover.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_digest_ri_prover.py), [`_bitemporal_probes.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_bitemporal_probes.py), [`_dirty_probes.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_dirty_probes.py), [`_cq_sql_prover.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_cq_sql_prover.py), [`_metamorphic_probes.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_metamorphic_probes.py)):
- Sandbox limits: `:memory:`, `memory_limit="512MB"`, `threads=2`, `enable_external_access=False`, `lock_configuration=True`, `30.0s` total timeout (`15.0s`/pass).
- **Track 1 (`schema_proof`):** Covers `15` `DV-DYN` checks including Batch-4 forward, `-15d` retroactive, and same-`applied_dts` restatements (`DV-DYN-008`, `DV-DYN-015`) plus dirty-Bronze BK canonicalization parity (`probe_dirty_bronze_canonicalization_parity`).
- **Track 2 (`real_data_proof`):** Runs Pass-1 cross-keyspace Hub seeding (`seed_pass1_hub_rows_from_edges`), salted uint64 `target_key_digests` RI (`> 5,000`-row parent Hubs), `DV-DYN-004` remediation (`updated_at` priority + `find_candidate_cdk()` composite `MAS` `CDK`s in [`_dyn_sat_hints.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/prover/_dyn_sat_hints.py)), and `SKIPPED_PARTIAL_SAMPLE` guards.
- **Track 3 (`CQ2SQL` & `MR-1..MR-3`):** Executes `CompetencyQuestionSpec` queries (`fanout_free`, `pii_free`) and verifies `MR-1` row-chunk, `MR-2` idempotent replay, and `MR-3` field-permutation hash invariance.
