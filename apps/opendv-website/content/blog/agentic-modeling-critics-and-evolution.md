# Agentic Data Vault 2.0 Modeling (Part 3): Critics, Horizon Steering, SQL, and Wave 2

By the end of [Part 2](/blog/agentic-modeling-symbolic-firewall/), Open-DV's `L1` codemods had fixed `@ship-vault`'s structural mistakes (`sat_*_pii`, `ref_order_status`, `esat_shipment_carrier_wms`, `-2` optional Link keys), yet Attempt 1 still stopped in `:memory:` DuckDB on one real data failure (`DV-DYN-004` on `sat_shipment_wms`) alongside a forged `reviewed_by_v7: true` waiver claim.

Part 3 completes the Mode-2 journey: watching CEGAR energy converge cleanly to `0`, running `V7` Semantic and two-pass `V8` Horizon critics (`S6-06`), inspecting the compiled SQL emitted across 11 warehouse targets, and extending the sealed Wave-1 Vault into Wave 2 with zero historical hash rewrites.

![Part 3 two-lane flow showing inner CEGAR energy convergence and V7/V8 Horizon steering above Wave-1 seal, Wave-2 Alg A.9a extension, and 11-target SQL compilation](/images/blog/agentic-modeling-critics-and-evolution/cegar-horizon-and-wave2.svg "Part 3: CEGAR energy convergence, V7/V8 critics, compiled SQL, and Wave-2 evolution")

## 1. Inner CEGAR Energy, Waiver Anti-Forgery, & `V7` Semantic Critic

Open-DV tracks verification progress with a scalar energy function (`E(IR_k) = 100 * v1_v6_fail + 10 * v6b_fail`, plus any semantic penalty once deterministic checks pass):

1. **Waiver Anti-Forgery Stripping (Immediate Post-Synthesis):** Before `L1` or `V7` ever trusts an agent-written entry in `justifications`, Open-DV forcibly resets `"reviewed_by_v7": false` on any uncertified proposal. `@ship-vault` can *propose* a rationale, never grant its own sign-off.
2. **Attempt 1 -> Attempt 2 (`E(IR_1) >= 100 -> E(IR_2) = 0`):** Because `v1_v6_fail = 1` (`DV-DYN-004` on `sat_shipment_wms`), Attempt 1 halts with `E(IR_1) >= 100` and feeds a structured `RemediationHint` counterexample back to `@ship-vault`. Note that `V7` does **not** burn LLM tokens while deterministic `V1–V6` blockers exist—it waits until `v1_v6_fail == 0`.
3. **Attempt 2 Repair & Row Counts:** `@ship-vault` updates `sat_shipment_wms` to `is_bitemporal: true, applied_dts_col: "updated_at"` (keeping `SHP-901`'s sequential tracking history distinct on `(hk_shipment, load_dts, applied_dts)`). Across our single CDC batch, DuckDB verifies exact DV 2.0 row counts cleanly:
   - `hub_shipment`: `2` distinct keys (`SHP-901`, `SHP-902`)
   - `sat_shipment_wms`: `3` bitemporal rows (`2` timestamps for `SHP-901`, `1` for `SHP-902`)
   - `lnk_shipment_carrier`: `3` unique `(hk_shipment, hk_carrier)` pairs (`SHP-901`+`CAR-UPS`, `SHP-901`+`CAR-FEDEX`, `SHP-902`+`-2` sentinel)
   - `esat_shipment_carrier_wms`: `3` effectivity timeline rows driven by `hk_shipment`
4. **`V7` Semantic Critic (`v1_v6_fail == 0`):** Now that all `V1–V6` invariants pass cleanly, `V7` audits semantic fidelity and reviews `DV-AP-012` (`hub_customer`'s 4 Satellites, choosing `pit_customer` vs. governed advisory under `balanced` where the floor is `>= 90` vs. `>= 95` under `strict`). With `E(IR_2) = 0`, the inner loop certifies the structural baseline! *(See the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/) for canonical-digest cycle halting and live operator controls like `pause`, `accept-best`, and `revert`.)*

## 2. Two-Pass `V8` Frontier Horizon Critic & `S6-06` Interrupt

Certified Wave 1 next passes through `V8` (**Frontier Horizon Critic**), which stress-tests future-proofing against eight breakage classes (`BRK-01..08`, filtering out patterns already handled natively by `sat_*_pii`, `sat_*_ext`, or `sal_*`) across a deterministic two-pass sequence capped at `<= 1` auto-steer:

- **Pass 1 — Zero-LLM Bucket A Fix (`WIDEN_TYPE_TO_DECIMAL`):** `V8` flags `erp_orders.order_total` (`DECIMAL(10,2)`) as vulnerable to future multi-billion enterprise totals (`erp_customers.credit_limit` at `DECIMAL(18,2)` is already exempt above Open-DV's narrow-decimal threshold). Before modifying anything, `V8` snapshots a rollback checkpoint (`pre_steer_fallback`), widens `order_total` automatically to `DECIMAL(38,10)`, and runs a DuckDB regression ratchet to prove zero regressions.
- **Pass 2 — Interrupt 3 (`S6-06` `BRK-02` Bucket B Hold):** `V8` then surfaces one forward-looking architectural question for human decision:

> **Steward Hold (`S6-06` · `BRK-02` Horizon Question):** Today each `wms_shipments` row links to one `erp_orders` header. Should future multi-warehouse split shipments allow multiple `hub_shipment` records per `hub_order` via an `M:N` Link grain?
>
> - **`accept`:** Accept current `1:N` Link structure (`lnk_shipment_order`) with zero re-synthesis.
> - **`steer`:** Inject a new `HorizonAssumptionSpec` pinning multi-warehouse split-shipment multiplicity and re-synthesize once cleanly.
> - **`revert`:** Zero-LLM rollback restoring `pre_steer_fallback` verbatim if a steer degrades metrics.

Selecting `accept` preserves our certified model immediately without touching a single certified key.

## 3. Compiled DV 2.0 SQL Across 11 Targets

Only after `E(IR) = 0` and `V8` clears does Open-DV lower the zero-SQL `VaultSchemaIR v2.0` deterministically into SQL/dbt across **11 warehouse targets** (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt`). Notice there is zero LLM text generation in this step—every column prefix, byte-length hash (`Alg A.5`), and zone schema (`staging`, `raw_vault`, `business_vault`, `information_mart`) comes from deterministic AST emitters:

```sql
-- Z1: Hashed Staging View (Alg A.5 UTF-8 byte-length-prefixed SHA256; disambiguated hash_diff__sat_order_erp)
CREATE OR REPLACE VIEW staging.stg_erp_orders AS
SELECT
  order_no, customer_code, order_status, CAST(order_total AS DECIMAL(38, 10)) AS order_total, ordered_at,
  'GLOBAL' AS bkcc, CURRENT_TIMESTAMP AS load_dts, 'erp:erp_orders' AS rec_src,
  UNHEX(SHA256(CONCAT(
    CAST(OCTET_LENGTH(ENCODE('GLOBAL')) AS VARCHAR), ':', 'GLOBAL', '||',
    CAST(OCTET_LENGTH(ENCODE(TRIM(CAST(order_no AS VARCHAR)))) AS VARCHAR), ':', COALESCE(TRIM(CAST(order_no AS VARCHAR)), '-1:^^')
  ))) AS hk_order,
  UNHEX(SHA256(CONCAT(
    CAST(OCTET_LENGTH(ENCODE(COALESCE(CAST(order_status AS VARCHAR), ''))) AS VARCHAR), ':', COALESCE(CAST(order_status AS VARCHAR), '-1:^^'), '||',
    CAST(OCTET_LENGTH(ENCODE(COALESCE(CAST(order_total AS VARCHAR), ''))) AS VARCHAR), ':', COALESCE(CAST(order_total AS VARCHAR), '-1:^^')
  ))) AS hash_diff__sat_order_erp
FROM raw.erp_orders;

-- Z2 & Z3: Insert-Only Effectivity Interval View (no UPDATE locks)
CREATE OR REPLACE VIEW business_vault.vw_esat_shipment_carrier_wms_intervals AS
SELECT hk_shipment_carrier, hk_shipment, load_dts AS effective_from, applied_dts,
  LEAD(applied_dts) OVER (PARTITION BY hk_shipment ORDER BY applied_dts, load_dts) AS effective_to
FROM raw_vault.esat_shipment_carrier_wms;

-- Z4: Information Mart Survivorship (COALESCE ["crm", "erp"]; sat_*_pii excluded)
CREATE OR REPLACE VIEW information_mart.vw_customer_current AS
SELECT h.hk_customer, h.bkcc, h.customer_code,
  COALESCE(crm.loyalty_tier, erp.loyalty_tier) AS loyalty_tier,
  crm.marketing_opt_in, crm.signup_channel, erp.credit_limit, erp.region_code
FROM raw_vault.hub_customer h
LEFT JOIN raw_vault.sat_customer_crm crm ON crm.hk_customer = h.hk_customer
LEFT JOIN raw_vault.sat_customer_erp erp ON erp.hk_customer = h.hk_customer;
```

Watch the narrated UI walkthrough of the Vault scorecard in action below (poster loads locally with zero third-party network requests until played):

[youtube:tut-03-vault-scorecard]

## 4. Day-2 Wave-2 Evolution (`EvolutionLockSpec` + `Alg A.9a` + Gate `V5`)

Shipping Wave 1 seals an immutable `EvolutionLockSpec` freezing all Wave-1 Hubs, Links (`hk_order`, `hk_shipment_carrier`, etc.), and historical `hash_diff` attribute lists.

Two weeks later (Wave 2), `erp_orders` adds a new upstream column: `fulfillment_channel` (`ONLINE_WEB`, `BOPIS`). Without Open-DV's evolution guardrails, mutating `sat_order_erp` in place would alter `hash_diff__sat_order_erp` for every historical row (`ORD-5001..5003`) and trigger an expensive table-lock reload.

Instead:
1. **`Alg A.9a` routes only the new column** into a companion extension Satellite: `sat_order_erp_ext_v2` (`extends_sat_name: "sat_order_erp"`, `companion_epoch: 2`), sharing `hk_order` + `load_dts`.
2. **Gate `V5` (`EVO-01..08`) proves backwards compatibility:** every Wave-1 Hub, Link, and `sat_order_erp` digest stays bit-for-bit identical, zero `ALTER TABLE` or `DROP COLUMN` statements emit, and queries seamlessly left-join `sat_order_erp_ext_v2`.

---

### Where to Go Next

- **Full Formal Spec:** Read the [Data Vault 2.0 Reference Guide](/blog/dv2-agent-reference-guide/) (`INV-01..06`, `EVO-01..08`, `AP-01..15`, and `Algorithms A.1–A.9b`) or the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/).
- **Hands-On Tutorials:** Explore all 7 interactive product walkthroughs in [Workbench Tutorials](/tutorials/).
