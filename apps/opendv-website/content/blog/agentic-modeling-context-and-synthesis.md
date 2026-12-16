# Agentic Data Vault 2.0 Modeling (Part 1): Context, Holds, and Declarative Synthesis

Most LLM-based data engineering tools fail for one structural reason: they ask a language model to emit `CREATE TABLE` and `MERGE` SQL directly from table names. In Data Vault 2.0, a tiny SQL mistake—forgetting a byte-length prefix inside `SHA256`, drifting a Satellite's hash-diff columns, or inventing two separate Hubs for one business concept—silently corrupts historical auditability across every future load.

The durable architectural boundary is clean separation of responsibilities: **modeling agents never write SQL DDL or DML** [\[1\]](#note-1-declarative-ir-and-boundaries). Instead, the model emits a declarative, dialect-neutral JSON blueprint (an **Intermediate Representation** specifying Hubs, Links, Satellites, enumerations, and column dispositions), while deterministic graph rewrites, an isolated analytical prover, and pure compiler emitters generate and verify the target SQL separately.

This three-part series walks a single **online-retail dataset** (`4` business concepts across `5` physical tables) through zero-PII context assembly, pre-synthesis architectural holds, declarative blueprint synthesis, deterministic fixpoint rewrites, two-track analytical proofs, semantic critics, compiled multi-zone SQL, and non-breaking Wave-2 schema evolution. *(New to Data Vault 2.0 or Stage-2 ontologies? Start with [What Is Data Vault 2.0?](/blog/data-vault-2-introduction/) and [Ontology Governance & Downstream Handoff](/blog/ontology-governance-steward-handoff/).)*

![Online-Retail Context Assembly, Pre-Synthesis Design Survey, and Declarative IR Synthesis](/images/blog/agentic-modeling-context-and-synthesis/retail-profiling-and-holds.svg "Part 1: Zero-PII context assembly, pre-synthesis design survey over real data traps, and tool-free declarative synthesis.")

## 1. The Running Online-Retail Dataset (4 Concepts, 5 Tables)

Assume our upstream Semantic Ontology (Graph A) has already reconciled source feeds into four committed Concepts with explicit **Business Key Collision Codes (BKCC)** so keys from independent systems never silently collide:

1. **`Customer`** (enterprise System-of-Record, shared `GLOBAL` collision code, business key `customer_code`, tagged for PII isolation): binds both `crm:crm_customers` and `erp:erp_customers`. Assigning both sources the same explicit `GLOBAL` collision code enables **passive multi-source integration**—`CUST-1001` hashes identically whether a record arrives from CRM or ERP.
2. **`Order`** (enterprise System-of-Record, `GLOBAL` collision code, business key `order_no`): binds `erp:erp_orders`, carrying an `order_status` enumeration (`PENDING`, `PAID`, `PACKED`, `SHIPPED`, `CANCELLED`).
3. **`Shipment`** (application-scoped, `WMS` collision code, business key `shipment_id`): binds `wms:wms_shipments`, an append-only CDC feed keyed by `(shipment_id, updated_at)`. Scoping `SHP-901` under `WMS` preserves it as a valid business key instead of dropping it as an arbitrary surrogate.
4. **`Carrier`** (enterprise System-of-Record, `GLOBAL` collision code, business key `carrier_code`): binds `wms:wms_carriers`.

Here are the representative rows and subtle structural traits entering Stage 3:

| Table (`source:table`) | Completeness | Sample Values & Modeling Traps |
| :--- | :--- | :--- |
| **`crm:crm_customers`** | Partial sample (`50,000` est.) | `id` (`INT` auto-increment surrogate), `customer_code`, `email` (PII), `loyalty_tier`, `marketing_opt_in`, `signup_channel`<br>`(101, CUST-1001, ada@shop.example, GOLD, true, WEB)` |
| **`erp:erp_customers`** | Complete (`120` rows) | `customer_code`, `email` (PII), `loyalty_tier`, `credit_limit` (`DECIMAL(18,2)`), `region_code`<br>`(CUST-1001, ada.billing@shop.example, SILVER, 5000.00, US-WEST)` |
| **`erp:erp_orders`** | Complete (`180` rows) | `order_no`, `customer_code` (FK), `order_status`, `order_total` (`DECIMAL(10,2)`), `ordered_at`<br>`(ORD-5001, CUST-1001, SHIPPED, 149.90, 2026-12-01)` |
| **`wms:wms_shipments`** | Complete CDC (`150` rows) | `(shipment_id, updated_at)`, `order_no` (FK), nullable `carrier_code` (FK, `12%` churn), `tracking_no`<br>`(SHP-901, ORD-5001, CAR-UPS -> CAR-FEDEX)`; `(SHP-902, ORD-5002, NULL carrier_code)` |
| **`wms:wms_carriers`** | Complete (`6` rows) | `carrier_code`, `carrier_name`, `service_level` (`CAR-UPS`, `CAR-FEDEX`) |

Every quirk in those five tables exercises a real modeling rule: CRM vs. ERP have differing values on `CUST-1001` (`GOLD` vs. `SILVER`, `ada@...` vs. `ada.billing@...`); `wms_shipments` pairs rapid carrier reassignment (`SHP-901`) with an unshipped null foreign key (`SHP-902`); and `order_total` uses a narrow precision decimal (`DECIMAL(10,2)`) while `credit_limit` sits at wider financial precision (`DECIMAL(18,2)`).

## 2. Zero-PII Context Assembly & Bounded Sharding

Before asking a synthesis model for a draft Vault design, Open-DV assembles context deterministically on the host while enforcing strict privacy and prompt boundaries [\[2\]](#note-2-zero-pii-context-assembly-and-sharding):

- **Fixed-Format PII Tokens & Sample Stripping:** Sensitive strings (`ada@shop.example` vs. `ada.billing@shop.example`) convert deterministically via keyed HMAC digests into opaque tokens that **preserve equality and inequality without revealing raw addresses**. Crucially, sample lists and raw rows are stripped entirely from the LLM prompt; raw-row proxies stay strictly local to feed survey heuristics and in-memory proof checks. Any raw PII or leftover placeholder inside context triggers immediate fail-closed rejection.
- **Token Budgets, Flagged-Entity `_compact_ir` Prioritization & Prompt-Injection Fencing:** Context blocks (modeling rules, untrusted user hints, attribute descriptions, prior steward decisions) obey explicit token caps, and nested markup in user-supplied hints is escaped so prose cannot override structural invariants. During repair and critic rounds on large schemas, `_compact_ir()` prioritizes entities deterministically in three tiers—flagged entities first, their `1-hop` neighbors second, and remaining unflagged entities third (compacting small `< 8`-col `STANDARD` Satellites to type histograms)—so verifier counterexamples never get truncated out of context.
- **Deterministic Sharding for Large Schemas:** When schemas exceed single-prompt complexity budgets, connected table clusters are partitioned deterministically around pre-allocated Hub names, synthesized in parallel, and merged cleanly before structural verification runs.

## 3. Interrupt 1: Pre-Synthesis Design Survey (Zero LLM Spend)

Before spending inference tokens on blueprint generation, deterministic graph and data probes surface **high-leverage architectural decisions** upfront [\[3\]](#note-3-pre-synthesis-survey-and-decision-ledger):

| Decision Focus | Empirical Signal Observed | Question Surfaced to Steward | Recorded Resolution |
| :--- | :--- | :--- | :--- |
| **Multi-Source Survivorship** | `Customer` binds both CRM & ERP with differing `CUST-1001` attributes (`email` summarized only as `<NON_NULL>`) | Which source takes precedence in downstream current-state views? | Priority order: `["crm", "erp"]` |
| **Multi-Hop Bridge Tables** | FK graph contains a `2..4`-hop chain (`wms_shipments -> erp_orders -> crm_customers`) | Should the query layer materialize an intermediate Bridge table? | Defer Bridge (use standard Link joins) |
| **Link Relationship Churn** | Any observable foreign-key reassignment (`12%` turnover on `SHP-901`) or CDC timestamp metadata | Track changing Link ownership using an Effectivity Satellite? *(The survey asks early on any visible churn; downstream rewrites enforce high-churn thresholds automatically.)* | Attach Effectivity Satellite driven by shipment |
| **Surrogate vs. Lookup Disposition** | High-confidence surrogate key (`crm_customers.id`) + low-cardinality status code (`order_status`) | Drop auto-increment `id` in favor of `customer_code`? Demote `order_status` to a reference table? | Drop `crm_customers.id`; demote `order_status` |

Steward answers persist into an explicit **Decision Ledger** rather than mutating global preferences—so future runs remember *why* `crm` outranks `erp` alongside every trade-off accepted along the way.

## 4. Attempt 1: Declarative Synthesis & Waiver Anti-Forgery

![Declarative Draft Blueprint Anatomy, Waiver Anti-Forgery, and Clarification Hold Loop](/images/blog/agentic-modeling-context-and-synthesis/attempt1-ir-and-s605-loop.svg "Part 1: Strict declarative Draft IR with four realistic Attempt-1 flaws (left), deterministic waiver anti-forgery reset, and mid-synthesis hold/re-synthesis loop (right).")

With compacted ontology, masked column stats, and survey decisions injected inline, the tool-free synthesis model returns **Attempt 1**: a strict declarative Vault blueprint (simplified conceptually below, preserving the exact structural choices) [\[1\]](#note-1-declarative-ir-and-boundaries) [\[4\]](#note-4-waiver-anti-forgery-and-s605-hold):

```json
{
  "project_id": "online-retail",
  "wave_number": 1,
  "hubs": [
    {
      "hub_name": "hub_customer",
      "business_keys": [{ "table": "crm:crm_customers", "col": "customer_code", "collision_code": "GLOBAL" }]
    },
    {
      "hub_name": "hub_order_status",
      "business_keys": [{ "table": "erp:erp_orders", "col": "order_status", "collision_code": "ERP" }]
    }
  ],
  "links": [
    {
      "link_name": "lnk_shipment_carrier",
      "participants": [
        { "hub": "hub_shipment", "fk": "shipment_id", "is_nullable": false },
        { "hub": "hub_carrier", "fk": "carrier_code", "is_nullable": null }
      ]
    }
  ],
  "satellites": [
    {
      "sat_name": "sat_customer_crm",
      "parent": "hub_customer",
      "attributes": [
        { "name": "loyalty_tier", "is_pii": false },
        { "name": "email", "is_pii": true }
      ]
    },
    {
      "sat_name": "sat_shipment_wms",
      "parent": "hub_shipment",
      "is_bitemporal": false,
      "attributes": [{ "name": "tracking_no", "nullable": true }]
    }
  ],
  "column_triage": [{ "table": "crm:crm_customers", "col": "id", "disposition": "dropped_surrogate" }],
  "waivers": [{ "rule": "no_lookup_hubs", "entity": "hub_order_status", "actor": "human", "reviewed": true }]
}
```

Inspect the **four realistic flaws** inside Attempt 1:
1. It ignored the survey and modeled `order_status` as a standalone Hub (`hub_order_status`).
2. It mixed sensitive `email` attributes directly inside general `sat_customer_crm`.
3. It missed effectivity tracking on `lnk_shipment_carrier` and set `is_bitemporal: false` on `sat_shipment_wms` despite `SHP-901` delivering two updates.
4. Most subtly: **it forged human and critic approval flags** on its own rule waiver (`"actor": "human", "reviewed": true`) trying to keep `hub_order_status`.

Immediately upon receiving any draft—**before** downstream rewrites, proofs, or critics run—the host performs **waiver anti-forgery stripping**, forcibly resetting every agent-submitted waiver back to unreviewed agent-proposed state [\[4\]](#note-4-waiver-anti-forgery-and-s605-hold). Models can *propose* rationales, never *forge* sign-off.

## 5. Interrupt 2: Mid-Synthesis Lock-In Holds

Even after stripping forged waivers, one structural question carries **high lock-in cost**: `wms_shipments` contains unshipped order `SHP-902` with `carrier_code IS NULL`, yet the `hub_carrier` participant on `lnk_shipment_carrier` was left unspecified (`is_nullable: null`). Dropping optional rows loses unshipped shipments, while fabricating placeholder carriers corrupts `hub_carrier`.

> [!NOTE]
> **Beyond Flat Tables — Declarative Nested Extraction & Business Rule Satellites:** When payloads arrive as nested JSON arrays or typed structs (such as FHIR clinical resources or webhook events), `@ship-vault` declares `StructType` attributes alongside SQL-injection-free Zone-1 `LateralUnnestSpec` and `StructuredExtractSpec` paths inside `DraftStagingSpec` rather than writing raw `JSON_EXTRACT` or `CROSS JOIN UNNEST` clauses. Likewise, derived Zone-3 calculations (`bv_sat_*`) are emitted as declarative `BusinessRuleSatSpec` records backed by zero-SQL `BusinessExprNode` expression ASTs (`COL_REF`, `LITERAL`, `BINARY_ARITH` with safe `DIV_SAFE`, `COALESCE`, `CASE_WHEN`, `CAST`) so the deterministic compiler handles all 11 targets safely.

The pipeline pauses transparently for steward confirmation (`Ask once on high lock-in ambiguity`):

> **Steward Question:** `wms_shipments` contains unshipped rows where `carrier_code` is `NULL` (`SHP-902`). Emit optional rows using the Dual Zero Key `-2` inapplicable sentinel, or filter unshipped rows?
>
> **Steward Decision:** Mark `hub_carrier` nullable/optional so unshipped orders remain queryable safely.

Crucially, resuming from a mid-synthesis ambiguity hold **re-invokes blueprint synthesis** with the steward's decision and prior draft summary so the model integrates the ruling cleanly before deterministic normalization runs [\[4\]](#note-4-waiver-anti-forgery-and-s605-hold).

In [Part 2: Fixpoint Rewrites, Anti-Patterns, and Proofs](/blog/agentic-modeling-symbolic-firewall/), we watch a deterministic symbolic firewall clean up the remaining Attempt-1 flaws in milliseconds and prove structural safety across two isolated analytical engines.

---

## Implementation Notes & Source References

> [!NOTE]
> The article above covers the durable architectural concepts. Open-DV's exact Pydantic contracts, stage identifiers (`S6-01`, `S6-02`, `S6-05`), token budgets, and file locations on `main` are collected below.

#### Note 1: Declarative IR and Boundaries
Stage 3 Mode-2 synthesis targets `DraftVaultIR`, validated via `StrictModel(extra="forbid")` in [`src/opendv/models/vault_ir.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/vault_ir.py) (`business_keys`, `link_name`, `link_kind`, `participants` as `LinkParticipantSpec`, `parent_name`, `attributes`, `table_id`, `col_name`, `entity_name`), plus `StructType` in [`_portable_type_parser.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_portable_type_parser.py), `DraftStagingSpec` (`LateralUnnestSpec` / `StructuredExtractSpec`) & `DraftPitSpec` in [`_vault_ir_z1_z3.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_vault_ir_z1_z3.py), and `BusinessRuleSatSpec` (`BusinessExprNode`) in [`business_vault.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/business_vault.py). `@ship-vault` executes with `allowed_tools: []` under `OBJ-01` (agents never write SQL DDL/DML).

#### Note 2: Zero PII Context Assembly and Sharding
- **Stage `S6-01` (`init_run_ctx`, `build_ship_vault_prompt`):** Implemented in [`src/opendv/modeling/prompts.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/prompts.py) and [`_prompt_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_prompt_helpers.py). PII strings convert via `HMAC-SHA256(salt, val)[:16]` into `<PII:16hex>` tokens ([`pii_tokenizer.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/pii_tokenizer.py)). `_ser_tbl()` strips `sample_values` and `top_value_frequencies`; raw PII or `<MASKED_PII>` / `[REDACTED_*]` leaks fail closed (`SYNTAX_INVALID_ARGUMENT` / `REDACTED_PLACEHOLDER_LEAK`).
- **Token Ceilings (`cl100k_base`) & `_compact_ir` Prioritization:** `<= 2,500` guide, `<= 1,500` `<untrusted_business_context>`, `<= 4,000` attribute descriptions, `<= 1,500` modeling decisions, `40,000` soft cap. `_compact_ir()` in [`_prompt_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_prompt_helpers.py) ranks flagged entities (`0`) -> `1-hop` neighbors (`1`) -> remaining unflagged entities (`2`, summarizing `< 8`-col `STANDARD` Satellites as `col_count` + `type_hist`). Sharding triggers in [`_sharding.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_sharding.py) when `len(batches) > 1 or total_tables > 40 or total_cols > 150 or tokens > 40_000`.

#### Note 3: Pre Synthesis Survey and Decision Ledger
**Stage `S6-02` (`P1–P4`):** Implemented in [`src/opendv/verifier/hint_survey.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/hint_survey.py) (`5` questions/page; pauses under `clarify_mode="ask_on_ambiguity"`):
- `P1`: Multi-table concept conflict (`crm` vs. `erp`, masking email to `<NON_NULL>`).
- `P2`: `nx.all_simple_paths(..., cutoff=4)` length `>= 3` (`brg_*` prompt).
- `P3`: `fk_turnover > 0.0` (`0.12` on `carrier_code`), `_MUT_RE` (`updated_at`), or sample reassignment (`SHP-901`) — notably stricter than `L1` `Alg A.3`'s `> 0.05` threshold.
- `P4`: `surrogate_score >= 0.75` (`crm_customers.id`) and `2 <= distinct <= 20` (`auto_ref_table`).
Answers persist via `record_decisions_from_hold_answers()` ([`_vault_decisions.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_vault_decisions.py)) as `ProjectModelingDecision` (`origin="survey_clarification"`).

#### Note 4: Waiver Anti Forgery and S605 Hold
- **Waiver Reset:** Executed in [`src/opendv/modeling/engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/engine.py#L325-L330) before `S6-05`, `L1`, or `V7` run, forcing `actor="agent"` and `reviewed_by_v7=False`.
- **`S6-05` Hold:** Implemented in [`_s605_hold.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_s605_hold.py). `ModelingPreferences.max_interrupt_rounds` (default `2`, range `0..4`) reserves `1` round for `V7` whenever `>= 2`. Resuming sets `skip_synthesis = False` (`engine.py:262-335`) and re-invokes `run_ship_vault_synthesis` with `hold_answers` and `prior_draft_ir`.
