# Agentic Data Vault 2.0 Modeling (Part 3): Critics, Hash Canonicalization, SQL & Evolution

By the end of [Part 2](/blog/agentic-modeling-symbolic-firewall/), deterministic fixpoint rewrites had normalized our online-retail blueprint (`sat_*_pii`, `ref_order_status`, `esat_shipment_carrier_wms`, `pit_customer`, `-2` optional Link keys), yet Attempt 1 halted cleanly inside DuckDB on one real data counterexample (`sat_shipment_wms` bitemporal grain collision) while carrying a stripped forged waiver.

Part 3 completes the lifecycle: converging the refinement loop to zero error energy, auditing business readiness with two-stage critics, compiling canonical cross-dialect hash SQL across four warehouse zones, and evolving Wave 1 into Wave 2 without breaking historical hash keys.

![Error-Energy Refinement, Semantic & Readiness Critics, and Wave-2 Additive Evolution](/images/blog/agentic-modeling-critics-and-evolution/cegar-horizon-and-wave2.svg "Part 3: Monotonic Counterexample-Guided Refinement (CEGAR), Semantic and Future-Readiness Critics, Evolution Locks, and additive Wave-2 schema evolution.")

## 1. Closed-Loop Refinement, Error Energy & Semantic Critics

Automated repair loops fail when agents oscillate endlessly between two bad schemas or waste expensive frontier-model calls debugging syntax typos. Open-DV governs the refinement loop with a **hierarchical error-energy scalar** alongside cycle detection and escalation bounds [\[1\]](#note-1-cegar-energy-and-v7-critic):

$$E(\text{IR}_k) = 100 \cdot (\text{structural/proof failures}) + 10 \cdot (\text{policy warnings}) + (\text{semantic critic gap})$$

Notice the lexicographic weighting (`100` vs. `10` vs. `1`):
1. **Structural Proofs Always Preempt LLM Critics:** Because Attempt 1 has `1` blocking grain failure on `sat_shipment_wms` (`E >= 100`), semantic LLM critics **never burn tokens** until deterministic proofs turn completely green. Instead, the concrete `updated_at` counterexample feeds directly back into synthesis.
2. **Attempt 2 Repair (`E -> 0`):** Updating `sat_shipment_wms` to bitemporal tracking along `updated_at` passes every synthetic and real-data DuckDB check cleanly, preserving exact business counts (separate from `-1`/`-2` Zero-Key and Ghost seed rows):
   - `hub_customer`, `hub_order`, `hub_carrier`, and **`2` `hub_shipment` records** (`SHP-901`, `SHP-902`)
   - **`3` bitemporal `sat_shipment_wms` records** (`2` timestamp versions for `SHP-901`, `1` for `SHP-902`)
   - **`3` Link & Effectivity timeline rows** (`SHP-901 + CAR-UPS`, `SHP-901 + CAR-FEDEX`, `SHP-902 + -2` sentinel)
3. **`M-MAD` Anti-Sycophancy Multi-Critic Panel:** Once deterministic gates hit zero (`0`), Open-DV replaces naive single-score LLM review with a blind, rubric-gated **`M-MAD` multi-critic panel**:
   - **Anchored `SemanticCriticSubscores` & Floor Gating:** Critics score independent axes (domain alignment, grain fidelity, privacy/PII hygiene, temporal soundness) rather than one vague grade; any axis dropping below `70` (or `85` on privacy) deterministically caps the headline score at `84`—blocking rubber-stamped passes.
   - **`V6b` Waiver Firewall (`0%` Trap Approval):** Sycophantic or forged waivers targeting protected invariants (`DV-STR-021`, `DV-AP-009`, unverified `ABSORBED_NATIVELY` claims) are rejected deterministically regardless of prose persuasion.
   - **Deterministic `> 80`-Entity 1-Hop Hub-Cluster Partitioning:** When enterprise catalogs exceed `80` core entities (`Hubs + Links + Satellites`), a deterministic partitioner splits the graph into disjoint owned entity clusters (`<= 75` owned entities per cluster) paired with read-only `1-hop` boundary Hubs, auditing every cluster so coverage stays `100%`.
   - **Blind `cross_provider_critics` Pairing:** Orthogonal provider families (e.g., Gemini synthesizing, Claude critiquing, or vice versa) run across anonymized payloads with model and harness identifiers scrubbed to `[REDACTED_MODEL]`. Because our earlier fixpoint rewrites already split PII and generated `pit_customer`, semantic checks clear immediately and total error energy converges to **`0`**.

## 2. Two-Pass Future-Readiness Critic & Rollback Safety

Passing today's data checks does not guarantee surviving next quarter's traffic or schema changes. Certified Wave 1 therefore passes through a two-pass **Horizon Critic** designed to flag brittle future assumptions across eight risk categories while guaranteeing non-regressive edits [\[2\]](#note-2-two-pass-horizon-critic-and-ratchet):

- **Pass 1 — Deterministic Safe Widening + Regression Ratchet:** A fast fragility scan checks narrow numeric columns (such as `erp_orders.order_total` at `DECIMAL(10,2)`) while intentionally sparing standard high-precision financial currencies (`erp_customers.credit_limit` at `DECIMAL(18,2)`). The critic recommends widening `order_total` to high-precision decimal, snapshots clean rollback checkpoints, applies the widening deterministically via fixpoint rewrites (zero extra synthesis tokens), and re-runs the DuckDB proof suite and Semantic Fidelity Critic as a **regression ratchet**.
- **Pass 2 — Architectural Horizon Trade-Off (`accept` / `steer` / `revert`):** Finally, the critic surfaces one high-impact architectural question to the steward:

> **Horizon Trade-Off:** Today each `wms_shipments` row belongs to one `erp_orders` header. Should future multi-warehouse split shipments allow multiple shipments per order via an `M:N` Link grain?
> - **Accept:** Lock the certified `1:N` baseline and proceed straight to SQL compilation.
> - **Steer:** Re-enter the refinement loop to remodel split-shipment grain.
> - **Revert:** Restore the exact pre-critic verified IR snapshot deterministically if steering degrades proofs.

Accepting freezes our verified `1:N` Wave-1 model for pure AST compilation.

## 3. Cross-Dialect Hash Canonicalization & 4-Zone SQL

![4-Zone SQL Architecture and Length-Prefixed Canonical Hashing Across 11 Warehouse Targets](/images/blog/agentic-modeling-critics-and-evolution/alg-a5-hash-and-zones-sql.svg "Part 3: Pure AST compilation from raw Bronze landing through length-prefixed Staging hashing, Raw Vault Hubs/Links/Satellites, Business Vault timelines, and Information Mart views.")

Only when error energy reaches `0` and Horizon checks finish does a pure AST compiler lower the certified blueprint across **11 warehouse targets** (major SQL engines—DuckDB, Databricks, Snowflake, Postgres, BigQuery, SQL Server/Fabric, Redshift, ClickHouse—plus Parquet, Iceberg, and dbt `automate_dv`) [\[3\]](#note-3-alg-a5-hashing-and-4-zone-sql).

Three subtle SQL guarantees differentiate machine-verified Data Vault SQL from fragile hand-written templates:

1. **Length-Prefixed Null-Safe Canonicalization (`len:val`) & Nested `StructType` RFC 8785 Hashing:** Concatenating raw business keys blindly (`'A' || 'B' || 'C'`) collides `'AB' + 'C'` with `'A' + 'BC'`. Instead, every non-null component is normalized (`UPPER(TRIM(...))` for keys) and prefixed with its UTF-8 byte length (`6:GLOBAL||8:ORD-5001`), while `NULL`s and `-1`/`-2` sentinels wrap the **entire `<len>:<val>` expression** into `-1:^^` or `-2:^^` (never accidentally emitting `'0:-1:^^'`). Nested `StructType` attributes lower natively across all 11 targets and canonicalize deterministically via **RFC 8785 JCS `Alg A.5` hashing** alongside declarative Zone-1 `LateralUnnestSpec`/`StructuredExtractSpec` projections.
2. **Effectivity Timeline Views, `Link-PIT`s, `hal_*` BOM Bridges & 11-Target `BusinessRuleSatSpec`s:** Insert-only Effectivity Satellites never overwrite historical rows. Business Vault interval views join back to the parent Link table to expose `effective_from`, `effective_to` (`LEAD()`), and `is_current` flags; `Link-PIT`s (`pit_lnk_*`) accelerate multi-satellite Links; cycle-safe recursive `hal_*` BOM Bridges traverse assemblies with `_visited_path` cycle prevention; and zero-SQL `BusinessRuleSatSpec` (`bv_sat_*`) calculations compile across all 11 targets under `EVAL-AST-01` bypass protection.
3. **Fan-Out-Free Information Marts Exclude PII:** Current-state mart views pick the latest `load_dts` per Satellite inside bounded `ROW_NUMBER() _rn = 1` CTEs, apply explicit survivorship order (`CRM` before `ERP`), and exclude dedicated `*_pii` Satellites by construction.

```sql
-- Zone 1: Hashed Staging View (conceptual Alg A.5 DuckDB view; production SQL adds _sentinel_eq_sql, duckdb_decimal_norm_sql(), and STRFTIME(..., '%Y-%m-%d') DATE32 normalization)
CREATE OR REPLACE VIEW staging.stg_erp_orders AS
SELECT
  src.order_no, src.customer_code, src.order_status, src.order_total, src.ordered_at,
  CAST(CURRENT_TIMESTAMP AS TIMESTAMPTZ) AS load_dts, 'erp' AS rec_src,
  CASE
    WHEN NULLIF(UPPER(TRIM(CAST(src.order_no AS VARCHAR))), '') = '-2' THEN UNHEX(REPEAT('ff', 32))
    WHEN NULLIF(UPPER(TRIM(CAST(src.order_no AS VARCHAR))), '') IS NULL
      OR NULLIF(UPPER(TRIM(CAST(src.order_no AS VARCHAR))), '') = '-1' THEN UNHEX(REPEAT('00', 32))
    ELSE UNHEX(SHA256('6:GLOBAL' || '||' || COALESCE(
      CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(CAST(src.order_no AS VARCHAR))), ''))) AS VARCHAR)
      || ':' || NULLIF(UPPER(TRIM(CAST(src.order_no AS VARCHAR))), ''), '-1:^^')))
  END AS hk_order,
  UNHEX(SHA256(
    COALESCE(CAST(OCTET_LENGTH(ENCODE(CAST(src.order_status AS VARCHAR))) AS VARCHAR)
      || ':' || CAST(src.order_status AS VARCHAR), '-1:^^') || '||' ||
    COALESCE(CAST(OCTET_LENGTH(ENCODE(CAST(src.order_total AS VARCHAR))) AS VARCHAR)
      || ':' || CAST(src.order_total AS VARCHAR), '-1:^^') || '||' ||
    COALESCE(CAST(OCTET_LENGTH(ENCODE(CAST(src.ordered_at AS VARCHAR))) AS VARCHAR)
      || ':' || CAST(src.ordered_at AS VARCHAR), '-1:^^')
  )) AS hash_diff
FROM bronze.bronze_erp_orders AS src;

-- Zone 3: Insert-Only Effectivity Interval View
CREATE OR REPLACE VIEW business_vault.vw_esat_shipment_carrier_wms_intervals AS
SELECT sat.hk_shipment_carrier, lnk.hk_shipment,
  COALESCE(sat.updated_at, sat.load_dts) AS effective_from,
  LEAD(COALESCE(sat.updated_at, sat.load_dts)) OVER (
    PARTITION BY lnk.hk_shipment ORDER BY COALESCE(sat.updated_at, sat.load_dts) ASC, sat.load_dts ASC
  ) AS effective_to,
  CASE WHEN LEAD(COALESCE(sat.updated_at, sat.load_dts)) OVER (
    PARTITION BY lnk.hk_shipment ORDER BY COALESCE(sat.updated_at, sat.load_dts) ASC, sat.load_dts ASC
  ) IS NULL THEN TRUE ELSE FALSE END AS is_current
FROM raw_vault.esat_shipment_carrier_wms AS sat
INNER JOIN raw_vault.lnk_shipment_carrier AS lnk ON lnk.hk_shipment_carrier = sat.hk_shipment_carrier
WHERE sat.hk_shipment_carrier <> UNHEX(REPEAT('00', 32))
  AND sat.hk_shipment_carrier <> UNHEX(REPEAT('ff', 32))
  AND lnk.hk_shipment <> UNHEX(REPEAT('00', 32)) AND lnk.hk_shipment <> UNHEX(REPEAT('ff', 32));

-- Zone 4: Latest-Row Survivorship Mart (PII satellites excluded; _rn = 1 prevents fan-out)
CREATE OR REPLACE VIEW information_mart.vw_customer_current AS
WITH cur_sat_customer_crm AS (
  SELECT hk_customer, loyalty_tier, marketing_opt_in, signup_channel,
    ROW_NUMBER() OVER (PARTITION BY hk_customer ORDER BY load_dts DESC) AS _rn
  FROM raw_vault.sat_customer_crm
  WHERE hk_customer <> UNHEX(REPEAT('00', 32)) AND hk_customer <> UNHEX(REPEAT('ff', 32))
), cur_sat_customer_erp AS (
  SELECT hk_customer, loyalty_tier, credit_limit, region_code,
    ROW_NUMBER() OVER (PARTITION BY hk_customer ORDER BY load_dts DESC) AS _rn
  FROM raw_vault.sat_customer_erp
  WHERE hk_customer <> UNHEX(REPEAT('00', 32)) AND hk_customer <> UNHEX(REPEAT('ff', 32))
)
SELECT hub_customer.hk_customer, hub_customer.customer_code,
  COALESCE(NULLIF(TRIM(sat_customer_crm.loyalty_tier), ''),
           NULLIF(TRIM(sat_customer_erp.loyalty_tier), '')) AS loyalty_tier,
  sat_customer_crm.marketing_opt_in, sat_customer_crm.signup_channel,
  sat_customer_erp.credit_limit, sat_customer_erp.region_code
FROM raw_vault.hub_customer AS hub_customer
LEFT JOIN cur_sat_customer_crm AS sat_customer_crm
  ON sat_customer_crm.hk_customer = hub_customer.hk_customer AND sat_customer_crm._rn = 1
LEFT JOIN cur_sat_customer_erp AS sat_customer_erp
  ON sat_customer_erp.hk_customer = hub_customer.hk_customer AND sat_customer_erp._rn = 1
WHERE hub_customer.hk_customer <> UNHEX(REPEAT('00', 32))
  AND hub_customer.hk_customer <> UNHEX(REPEAT('ff', 32));
```

Watch the narrated product walkthrough of Open-DV's Vault scorecard and verification flow below (click to load YouTube):

[youtube:tut-03-vault-scorecard]

## 4. Day-2 Wave-2 Schema Evolution Without Backfills

Two weeks after deploying Wave 1, `erp_orders` gains a new `fulfillment_channel` column (`ONLINE_WEB`, `BOPIS`). Simply altering `sat_order_erp` in place would shift every order's `hash_diff` digest and trigger expensive full-table backfills across historical data.

Because Wave 1 sealed a hardened **Evolution Lock** (`EvolutionLockSpec`) covering **ordered composite Hub/Link grains**, per-binding `KeyTier`/`BKCC` scopes, staging soft-null invariants, high-watermark columns, table-scoped source column types, and Satellite hash columns [\[4\]](#note-4-wave-2-evolution-locks-and-gate-v5):
1. **Companion Extension Isolation & `Alg A.9a` Lossless-Widening `DV-EVO-007` Guard (`EVO-06`):** New Wave-2 attributes route into a companion extension Satellite (`sat_order_erp_ext_v2`) sharing `(hk_order, load_dts)`, while staging disambiguates cleanly into separate hash-diff columns (`hash_diff__sat_order_erp` vs. `hash_diff__sat_order_erp_ext_v2`). Meanwhile, **`Alg A.9a` (`DV-EVO-007`)** verifies `is_lossless_type_widening` (for example allowing `INT32 -> INT64` or `DECIMAL(10,2) -> DECIMAL(18,2)`) and blocks silent precision shrinkage (`DECIMAL(18,2) -> DECIMAL(10,2)`) or BK reordering before any Wave-2 SQL compiles.
2. **Additive Bronze, Immutable Raw Vault:** Raw Bronze landing appends `fulfillment_channel`, while Gate `V5` enforces **zero destructive mutations** on sealed Hub grains, Link grains, column types, and `sat_order_erp` digests. Every Wave-1 hash key and historical digest remains bit-for-bit identical!

---

### Where to Go Next

- **Full Formal Spec:** Read the [Data Vault 2.0 Reference Guide](/blog/dv2-agent-reference-guide/) or the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/).
- **Anti-Pattern Catalog:** Inspect why every invariant holds in [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/).
- **Lock-In Constraints & Model Scoring:** Read [Lock-In Constraints, 6-Pillar Model Scoring & Horizon V8](/blog/vault-lock-in-constraints-and-scoring/) for anchored `V8` promotion and the opt-in Pre-Seal Brief.
- **Hands-On Tutorials:** Explore all 8 interactive walkthroughs (`7` Workbench tutorials + `1` Pure-CLI Co-Pilot guide) in [Workbench Tutorials](/tutorials/).

---

## Implementation Notes & Source References

> [!NOTE]
> Exact CEGAR energy constants, Horizon critic passes (`V8` / `S6-06`), `Alg A.5` SQL compiler modules, and Gate `V5` evolution rules on `main` are collected below.

#### Note 1: CEGAR Energy and V7 Critic
Implemented in [`src/opendv/models/policy.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/policy.py), [`src/opendv/modeling/critics.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/critics.py), [`_mmad_critics.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_mmad_critics.py), [`_waiver_rubric.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_waiver_rubric.py), and [`_critic_partitioner.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_critic_partitioner.py):
- Energy formula: $E(\text{IR}_k) = 100 \cdot \text{fail}_{V1..V6} + 10 \cdot \text{fail}_{V6b} + \max(0, \text{floor}_{V7} - \text{score}_{V7})$, bounded by `k_max = 4` / `v7_floor = 90` (`balanced`) or `k_max = 6` / `v7_floor = 95` (`strict`) with JCS-digest cycle halting.
- **`M-MAD` Panel & Clustering:** `apply_mmad_rubric_gate()` enforces `SemanticCriticSubscores` floors (`MMAD_MIN_AXIS_FLOOR = 70`, `MMAD_PRIVACY_AXIS_FLOOR = 85`, `MMAD_BREACH_SCORE_CAP = 84`); `resolve_effective_critic_harness()` + `anonymize_critic_payload()` drive blind `cross_provider_critics` pairing (`[REDACTED_MODEL]`); `_waiver_rubric.py` enforces `0%` trap waiver approval; and `_critic_partitioner.py` splits catalogs `> 80` core entities (`CLUSTER_REVIEW_ENTITY_TRIGGER = 80`, `MAX_CLUSTER_OWNED_ENTITIES = 75`) into `1-hop` Hub-clustered partitions with `100%` coverage.
- Waiver anti-forgery reset executes in [`engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/engine.py#L325-L330). Verified Attempt-2 business counts exclude `-1`/`-2` Zero-Key and `1900-01-01` Ghost seed rows.

#### Note 2: Two Pass Horizon Critic and Ratchet
Implemented in [`src/opendv/modeling/horizon.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/horizon.py), [`_horizon_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_horizon_helpers.py), [`_v8_anchor.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_anchor.py), [`_v8_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_helpers.py), and [`src/opendv/constraints/horizon_v8.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/horizon_v8.py) across `BRK-01..08` (`<= 1` auto-steer, `<= 2` `V8` LLM calls):
- **Pass 1 (`FRONTIER_CRITIC` -> Bucket A + DuckDB & `V7` ratchet):** `scan_fragility_surface()` in [`src/opendv/constraints/surface.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/surface.py) delegates numeric width detection to `is_narrow_numeric_type()` ([`src/opendv/constraints/type_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/type_rules.py), flagging `"INT32"` or `DecimalType.precision < 18`: catches `DECIMAL(10,2)` `order_total` -> `WIDEN_TYPE_TO_DECIMAL(38,10)` while sparing `DECIMAL(18,2)` `credit_limit`), snapshotting `pre_steer_fallback_ref`, `pre_steer_fallback_draft_ir`, and `pre_steer_fallback_certified_ir` while logging `steering_score_before` and `steering_score_after`. Once deterministic `V1–V6b` checks pass, `run_v8_outer_loop()` re-runs Gate `V7` (`evaluate_v7_and_v6b()`) on the steered IR, triggers the `hq-v8-regression` ratchet if semantic fidelity drops below `v7_floor`, propagates the updated `v7_verdict` back to `DVModelingResult`, and promotes verified anchored findings (`PromotedConstraintFinding`) into `Lock-In & Constraints`.
- **Pass 2 (`S6-06` Hold & Entity Ratification):** Records `HorizonAssumptionSpec(steward_decision="ACCEPT" | "STEER", entity_names=...)` (with conditional `skip_synthesis` in `engine.py` on `PROCEED` when prior IR clears gates, and rollback on hold `revert` actions), and supports post-build entity-scoped ratification via `POST /api/v1/projects/{project_id}/vault/horizon/ratify`. See [Lock-In Constraints & 6-Pillar Model Scoring](/blog/vault-lock-in-constraints-and-scoring/).

#### Note 3: Alg A5 Hashing and 4 Zone SQL
Implemented across [`src/opendv/storage/sql_compiler/`](https://github.com/nogoo9/open-dv/tree/main/src/opendv/storage/sql_compiler) (`ddl_builders.py`, `dialect_hashing.py`, `_scalar_exprs.py`, `_z1_extract_exprs.py`, `_z3_z4_ddl.py`, `_recursive_bridge_dml.py`, `_business_sat_compiler.py`) and [`src/opendv/storage/emitters/`](https://github.com/nogoo9/open-dv/tree/main/src/opendv/storage/emitters) across **11 targets** (`8` SQL dialects—`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`—plus `iceberg`, `parquet`, and `dbt` `automate_dv`). Uses `Alg A.5` (`COALESCE(<len>:<val>, '-1:^^')` wrapping the full token; RFC 8785 JCS `StructType` hashing across all 11 targets; `6:GLOBAL`; `hash_diff__<sat>` when staging feeds `>= 2` Satellites), `bronze.bronze_*` (`Z0`), `staging.stg_*` (`Z1` with declarative `LateralUnnestSpec`/`StructuredExtractSpec`), `raw_vault.*` (`Z2`), `business_vault.*` (`Z3` with `pit_lnk_*`, recursive `hal_*` BOMs, and `BusinessRuleSatSpec` `bv_sat_*` guarded by `EVAL-AST-01`), and `information_mart.*` (`Z4`).

#### Note 4: Wave 2 Evolution Locks and Gate V5
Sealing Wave 1 creates `EvolutionLockSpec` (`src/opendv/models/evolution_lock.py`, `companion_epoch = 1`) with `LockedHubGrainSpec`, `LockedLinkGrainSpec`, `LockedSatelliteSpec`, and `locked_source_columns` extracted in [`_v5_lock_specs.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v5_lock_specs.py). In Wave 2, `Alg A.9a` (`_l1_drift_and_bucket_a.py`) isolates `fulfillment_channel` into `sat_order_erp_ext_v2` (`sat_kind: "EXT"`, `extends_sat_name: "sat_order_erp"`, `companion_epoch: 2`) while enforcing `is_lossless_type_widening()` (`DV-EVO-007`, alongside companion epoch splits `EVO-06`), `WaveMigrator` alters only `Z0` `bronze.bronze_erp_orders`, and Gate `V5` ([`_v5_evolution.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v5_evolution.py)) enforces ordered composite grain, `KeyTier`/`BKCC`, soft-null, HWM, and type locks across `DV-EVO-001..004, 006..008`.
