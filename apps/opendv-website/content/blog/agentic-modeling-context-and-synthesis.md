# Agentic Data Vault 2.0 Modeling (Part 1): Context, Holds, and Declarative Synthesis

Most LLM-based data engineering demos fail for a simple reason: they ask a language model to emit `CREATE TABLE` and `MERGE` SQL directly from table names. In Data Vault 2.0, a tiny SQL mistake—forgetting a delimiter length prefix inside `SHA256`, drifting a Satellite `hash_diff`, or inventing two separate Hubs for one business concept—silently corrupts historical auditability across every downstream load.

Open-DV's managed modeling pipeline (Mode 2) draws a strict architectural line (`OBJ-01`): **modeling agents never write SQL DDL or DML**. Instead, agents emit a declarative, target-agnostic JSON proposal (`DraftVaultIR`), while deterministic transforms, an isolated `:memory:` DuckDB prover, and pure AST emitters compile and prove the SQL separately.

This three-part series traces one concrete **online-retail dataset** (`4` committed business concepts across `5` source tables) from raw source profiling through human clarification holds, symbolic codemods, anti-pattern governance, DuckDB counterexamples, critic scoring, compiled DV 2.0 SQL, and Wave-2 schema evolution. *(If you are new to Hubs, Links, Satellites, or Stage-2 ontology discovery, start with [What Is Data Vault 2.0?](/blog/data-vault-2-introduction/) and [Ontology Governance, Contradiction Checks, and Stage-3 Handoff](/blog/ontology-governance-steward-handoff/).)*

![Part 1 flow from committed Graph A concepts and five online-retail tables through HMAC PII masking and S6-02 survey holds to zero-tool DraftVaultIR synthesis and S6-05 holds](/images/blog/agentic-modeling-context-and-synthesis/retail-profiling-and-holds.svg "Part 1: Profiling, PII masking, clarification holds, and zero-tool DraftVaultIR synthesis")

## 1. The Running Online-Retail Dataset (4 Concepts, 5 Tables)

Assume Step 5 has already reconciled our operational feeds and policy notes into four committed `Graph A` concepts with explicit `3-Tier BKCC` (**Business Key Collision Code**) authority:

1. **`Customer`** (`TIER_2_ENTERPRISE_SOR`, shared enterprise `bkcc="GLOBAL"`, business key `customer_code`, governance tag `PII_ISOLATION`): binds both `crm:crm_customers` and `erp:erp_customers`. Assigning both feeds the same explicit `bkcc="GLOBAL"` enables passive multi-source integration—`CUST-1001` hashes to the exact same `hk_customer` regardless of whether it arrives from CRM or ERP.
2. **`Order`** (`TIER_2_ENTERPRISE_SOR`, `bkcc="GLOBAL"`, business key `order_no`): binds `erp:erp_orders`, with an `order_status` enumeration (`PENDING`, `PAID`, `PACKED`, `SHIPPED`, `CANCELLED`).
3. **`Shipment`** (`TIER_3_LOCAL_SCOPED`, `bkcc="WMS"`, business key `shipment_id`): binds `wms:wms_shipments`, an append-only CDC feed keyed by `(shipment_id, updated_at)`. Because `SHP-901` is a valid system-scoped operational business key rather than a bare auto-increment surrogate, scoping it under `bkcc="WMS"` keeps it a legitimate DV 2.0 Hub key.
4. **`Carrier`** (`TIER_2_ENTERPRISE_SOR`, `bkcc="GLOBAL"`, business key `carrier_code`): binds `wms:wms_carriers`.

Here are the exact representative rows and physical schema traits arriving into Stage 3 modeling:

| Table (`source:table`) | Profile Flags | Sample Rows & Structural Traits |
| :--- | :--- | :--- |
| **`crm:crm_customers`** | Partial sample (`50,000` est. rows) | `id` (`INT` surrogate PK), natural `customer_code`, `email` (PII), `loyalty_tier`, `marketing_opt_in`, `signup_channel`<br>`(101, CUST-1001, ada@shop.example, GOLD, true, WEB)`<br>`(102, CUST-1002, ben@shop.example, SILVER, false, MOBILE)`<br>`(103, CUST-1003, chen@shop.example, BRONZE, true, STORE)` |
| **`erp:erp_customers`** | Complete table (`120` rows) | `customer_code` (PK), `email` (PII), `loyalty_tier`, `credit_limit` (`DECIMAL(18,2)`), `region_code`<br>`(CUST-1001, ada.billing@shop.example, SILVER, 5000.00, US-WEST)`<br>`(CUST-1002, ben@shop.example, SILVER, 2500.00, US-EAST)`<br>`(CUST-1003, chen@shop.example, BRONZE, 1000.00, EU-WEST)` |
| **`erp:erp_orders`** | Complete table (`180` rows) | `order_no` (PK), `customer_code` (FK), `order_status`, `order_total` (`DECIMAL(10,2)`), `ordered_at`<br>`(ORD-5001, CUST-1001, SHIPPED, 149.90, 2026-12-01)`<br>`(ORD-5002, CUST-1002, PACKED, 89.50, 2026-12-02)`<br>`(ORD-5003, CUST-1003, PENDING, 42.00, 2026-12-03)` |
| **`wms:wms_shipments`** | Complete CDC feed (`150` rows) | Key `(shipment_id, updated_at)`, `order_no` (FK), nullable `carrier_code` (FK, `12%` turnover), `tracking_no`, `updated_at`<br>`(SHP-901, ORD-5001, CAR-UPS, TRK-10A, 2026-12-01T09:00Z)`<br>`(SHP-901, ORD-5001, CAR-FEDEX, TRK-99Z, 2026-12-02T14:30Z)`<br>`(SHP-902, ORD-5002, NULL, NULL, 2026-12-02T16:00Z)` |
| **`wms:wms_carriers`** | Complete table (`6` rows) | `carrier_code` (PK), `carrier_name`, `service_level`<br>`(CAR-UPS, United Parcel Service, GROUND)`<br>`(CAR-FEDEX, FedEx Express, TWO_DAY)` |

Every subtle detail above plays a real role across Parts 1–3: `crm_customers.signup_channel` avoids planting a non-bitemporal timestamp (`updated_at`) inside a standard Satellite; `ada.billing@shop.example` differs from CRM's `ada@shop.example` so survivorship profiling detects a non-null email conflict without leaking raw email addresses; `erp_customers.credit_limit` (`DECIMAL(18,2)`) already meets full enterprise width while `erp_orders.order_total` (`DECIMAL(10,2)`) triggers horizon widening; and `wms_shipments` pairs a sequential CDC update (`SHP-901` moving from `CAR-UPS`/`TRK-10A` to `CAR-FEDEX`/`TRK-99Z`) with an unshipped null foreign key (`SHP-902`).

## 2. Pre-Turn Privacy & Bounded Context Assembly (`S6-01`)

Unlike exploratory coding agents, `@ship-vault`—Open-DV's synthesis persona—runs with **zero mid-turn tools**. It cannot shell out to Python, query DuckDB, or inspect extra files during synthesis. Every signal it needs is deterministically assembled *before* the prompt is constructed, enforcing two hard boundaries:

- **HMAC PII Tokenization Before Prompt Egress:** Sensitive values such as `ada@shop.example` and `ada.billing@shop.example` never enter any LLM prompt. During profiling, PII columns are tokenized deterministically via HMAC-SHA256 into format-preserving opaque tokens (`<PII:8f3a1c92b0e47d11>` and `<PII:4b91e02cd771a530>`). Same input hashes identically within the project (`ben@shop.example` matches across CRM and ERP), while distinct inputs remain visibly distinct (`CUST-1001` CRM vs. ERP emails). Any raw PII pattern or generic placeholder leaking across the prompt serialization boundary fails closed before an external call leaves the host.
- **Partitioned Ontology & Token-Budgeted Rules:** `Graph A` separates business-key bindings (`customer_code`, `order_no`, `shipment_id`, `carrier_code`) from attribute bindings and pairs them with bounded attribute descriptions alongside the compact runtime DV 2.0 modeling rulebook (`<= 2,500` tokens) and fenced `<untrusted_business_context>` steward hints (`<= 1,500` tokens) so prompt injections inside free-text notes cannot override `INV-01..06` invariants or pillar rules.

## 3. Interrupt 1: Zero-LLM `P1–P4` Survey Hold (`S6-02`)

Before spending a single LLM token on synthesis, Open-DV's deterministic profiler inspects column distributions, foreign-key containment overlaps, and change frequencies across four priority tiers (`P1` through `P4`). Under `ask_on_ambiguity` mode, ambiguities surface to the human data steward as structured choices (whereas `auto` mode records them cleanly as non-blocking recommendations):

| Priority | Detected Signal on Online-Retail Rows | Surfaced Steward Question & Masked Evidence | Chosen Resolution |
| :--- | :--- | :--- | :--- |
| **`P1`** | `Customer` binds both `crm_customers` and `erp_customers` with differing values on `CUST-1001` | `loyalty_tier`: `crm=GOLD` vs. `erp=SILVER`; `email`: `crm=<NON_NULL>` vs. `erp=<NON_NULL>` (masked PII summary—zero raw addresses). Which source wins ties in `Z4` marts? | Survivorship priority: `["crm", "erp"]` |
| **`P2`** | 2-hop foreign-key chain `wms_shipments -> erp_orders -> customer` | Is `shipment -> order -> customer` a frequent analytical reporting path for a `brg_*` Bridge table? | Defer Bridge (use standard Link joins for now) |
| **`P3`** | `wms_shipments.carrier_code` shows `12%` foreign-key turnover across `(shipment_id, updated_at)` | `SHP-901` changes `CAR-UPS -> CAR-FEDEX` as `updated_at` advances (`fk_turnover > 0.05`). Track relationship effectivity with an `esat_*` + driving key or treat as immutable event? | Attach `esat_*` driven by `hk_shipment` |
| **`P4`** | `crm_customers` has surrogate integer `id` (`94%` auto-increment score) alongside unique `customer_code`; `erp_orders.order_status` has `5` low-cardinality enum codes | Drop surrogate `id` in favor of natural `customer_code`? Promote low-cardinality `order_status` lookup to `Z0 ref_order_status` while retaining natural `order_status` on `sat_order_erp`? | Drop `crm_customers.id`; promote `auto_ref_table` |

When the steward answers, Open-DV compiles those choices into explicit preferences (`ModelingPreferences`) pinned ahead of synthesis.

## 4. Attempt 1: `@ship-vault` Declarative `DraftVaultIR` Synthesis

With `Graph A`, masked profiles, and pinned `S6-02` answers supplied inline, `@ship-vault` emits a single zero-SQL `DraftVaultIR` JSON proposal. (When catalogs grow beyond `40` tables, `150` columns, or `40,000` prompt tokens, Open-DV deterministically pre-allocates canonical Hub names and fans out connected clusters into parallel shard synthesis workers before merging back into one IR; see the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/) for sharding mechanics.)

Below is a compact excerpt of Attempt 1's proposal. Notice **three realistic flaws** we intentionally leave in Attempt 1 so Parts 2 and 3 can demonstrate how Open-DV's symbolic firewall and critics catch them:

```json
{
  "wave_number": 1,
  "hubs": [
    { "hub_name": "hub_customer", "key_tier": "TIER_2_ENTERPRISE_SOR", "bkcc": "GLOBAL", "bks": ["customer_code"], "attributes": [] },
    { "hub_name": "hub_order_status", "key_tier": "TIER_3_LOCAL_SCOPED", "bks": ["order_status"], "attributes": [] }
  ],
  "links": [
    { "lnk_name": "lnk_shipment_carrier", "participants": ["hub_shipment", "hub_carrier"], "is_nullable": null }
  ],
  "satellites": [
    { "sat_name": "sat_customer_crm", "sat_kind": "STANDARD", "cols": ["loyalty_tier", "marketing_opt_in", "signup_channel", "email"] },
    { "sat_name": "sat_shipment_wms", "sat_kind": "STANDARD", "is_bitemporal": false, "cols": ["tracking_no"] }
  ],
  "column_triage": [
    { "table": "crm_customers", "col": "id", "disposition": "SYSTEM_SURROGATE_DROPPED" }
  ],
  "justifications": [
    { "rule_id": "DV-AP-012", "entity": "hub_customer", "reviewed_by_v7": true, "rationale": "Accept multi-sat split." }
  ]
}
```

Inspect those three subtle errors in Attempt 1:
1. Even though the steward chose `auto_ref_table`, the LLM drifted and drafted `hub_order_status` as a standalone Hub plus kept `email` inside `sat_customer_crm`.
2. `@ship-vault` marked `sat_shipment_wms` as plain `is_bitemporal: false`, ignoring that `SHP-901` arrives twice across Dec 1 and Dec 2 inside the batch.
3. The model also forged `"reviewed_by_v7": true` inside `justifications` trying to self-approve `DV-AP-012` without waiting for the critic stage.

## 5. Interrupt 2: Mid-Synthesis Clarification Hold (`S6-05`)

Before the symbolic firewall rewrites Attempt 1, `@ship-vault` inspects optional foreign keys and spots `SHP-902`: an order already created in WMS (`ORD-5002`) whose `carrier_code` is still `NULL`. Should unshipped records emit a row in `lnk_shipment_carrier` right away using an inapplicable sentinel key, or hold until a carrier is assigned?

Rather than guessing—and potentially dropping valid unshipped records or failing referential integrity—Open-DV pauses cleanly at `S6-05` (capped at `2` rounds per run) with one crisp binary choice:

> **Steward Hold (`S6-05` · `lnk_shipment_carrier`):** `wms_shipments` contains unshipped rows where `carrier_code` is `NULL` (`SHP-902`). Emit nullable optional Link rows using the DV 2.0 inapplicable sentinel (`-2`) now, or filter out unshipped rows until `carrier_code` arrives?
>
> **Steward Decision:** Model `lnk_shipment_carrier` with an optional nullable leg (`is_nullable: true`).

Resuming from `S6-05` injects that ruling directly ahead of Open-DV's symbolic `L1` fixpoint—without triggering another full LLM guess.

In [Part 2: Codemods, Anti-Patterns, and DuckDB Proofs](/blog/agentic-modeling-symbolic-firewall/), we pass Attempt 1 and this steward ruling through deterministic `L1` codemods, `V6b` anti-pattern rules, and two parallel `:memory:` DuckDB verification tracks.
