# Lock-In Constraints, 6-Pillar Model Scoring & Horizon V8: Evaluating Data Vault 2.0 Before Wave Seal

Synthesizing a verified Data Vault 2.0 schema is only half of the pre-release review. Even after automated syntax and DuckDB probes turn green today, data platform leads and business teams still have to answer two practical questions before locking Wave 1:

1. **What parts of this design will be painful to change later—and what is already safe?** If we onboard a new CRM acquisition, ingest multi-line order updates, or receive late financial restatements next quarter, which early choices force a breaking rebuild (`IRREVERSIBLE_REKEY`), versus which extensions Data Vault absorbs cleanly (`EVO-01..08`)?
2. **How healthy is this Vault model overall, even if we aren't Data Vault specialists?** How do you stop a 60-table warehouse from masking serious structural flaws inside raw issue counts, or stop partial evidence from masquerading as an `A`?

Earlier versions of Open-DV surfaced a flat "fragility" checklist. Mixing irreversible key choices with harmless extensions and raw lint counts made it hard for teams—especially non-modelers—to tell real architectural risk apart from routine best-practice notes. Open-DV replaces that flat list with two standalone Layer-2 components—[**Lock-In Constraints (`src/opendv/constraints/`)**](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/engine.py) and [**6-Pillar Model Quality Scoring (`src/opendv/scoring/`)**](https://github.com/nogoo9/open-dv/blob/main/src/opendv/scoring/engine.py)—paired with **Horizon V8 anchor promotion** [\[1\]](#note-1-constraints-engine-and-evo-catalog).

![Lock-In Constraints Engine vs 6-Pillar Model Quality Scoring Architecture](/images/blog/vault-lock-in-constraints-and-scoring/constraints-vs-scoring-architecture.svg "Separating irreversible architectural lock-in findings and EVO-01..08 safe evolution guarantees from scale-invariant 6-pillar scoring, blocker caps, and Bucket-A simulation.")

> **Advisory by design:** Both **Lock-In & Constraints** and **Model Quality Score** are advisory lenses rather than deployment blockers—they never halt wave sealing or force over-engineering on small datasets. Proactive defaults—`L1` auto-attaching Zone-3 `esat_sal_*` for `CON-LNK-004`, Stage-3A `L0` synthesis / Bucket-A widening guidance for `CON-TYP-001`, and Stage-2 `CON-HUB-002` external-key prompts—prevent avoidable slips upstream, while hard invariants continue to live in Symbolic Gates `V1–V6b` and Gate `V5`. *(See [Multi-Stage Reasoning End-to-End](/blog/end-to-end-reasoning-across-stages/), [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/), and [Agentic Modeling Part 3](/blog/agentic-modeling-critics-and-evolution/).)*

---

## 1. Separating Irreversible Lock-In From Safe Evolution (`src/opendv/constraints/`)

Data Vault 2.0 is designed so most future additions—extra attributes, new feeds, new reporting views—stay non-destructive forever. Only a narrow set of structural choices (especially **Hub business keys** and **Link event grains**) freeze downstream lineage once production data loads. Treating every warning identically hides that difference [\[1\]](#note-1-constraints-engine-and-evo-catalog).

### `RISK` vs. `COMMITMENT` & The Four Blast Radius Tiers

The constraints engine evaluates `CertifiedVaultIR` (`Graph C`) alongside optional `SourceProfile` (`Graph B`) and `GraphAOntology` (`Graph A`) contracts across **`13` deterministic rules** (`CON-HUB-*`, `CON-LNK-*`, `CON-SAT-*`, `CON-TYP-*`) spanning four domains:

- **`RISK` findings:** Future migration or query liabilities where an expected business evolution breaks downstream SQL, collides keys, or forces a structural split. Each risk records the plain-English **`breaking_business_shape`** ("what real-world change triggers it"), operational `impact`, and a concrete `recommended_action`.
- **`COMMITMENT` inventory:** Neutral architectural choices already baked into Wave 1 (for example, committing to a standard binary Link grain, a single-active Satellite, or a fixed lookup code table) surfaced transparently without alarm badges so teams know what guarantees Wave 1 carries downstream.

Every finding maps to one of **four ordered `BlastRadiusTier` severities** ranked by *what it costs to change your mind after Wave 1 seals*:

| Blast Radius Tier | Cost to Undo After Wave Seal | Rules Mapped | What Non-Modelers Should Take Away |
| :--- | :--- | :--- | :--- |
| **`IRREVERSIBLE_REKEY`** | Breaking rebuild: changing key inputs shifts existing `SHA256` hash keys across child Links & Satellites | `CON-HUB-001`, `CON-HUB-003` | **"Check this first."** If a Hub key is wrong later, you cannot patch it in place without re-hashing historical tables. |
| **`NEW_STRUCTURE_REQUIRED`** | Freeze the old table and build + union a new Link or Multi-Active table | `CON-LNK-001`, `CON-LNK-002`, `CON-SAT-001` | **"Works on Day 1, breaks when cardinality changes."** Safe today, but adding multiple values/roles later forces a second table. |
| **`DOWNSTREAM_QUERY_DEBT`** | Raw history stays intact, but analysts pay slow joins or rewrite BI views | `CON-HUB-002`, `CON-LNK-003`, `CON-LNK-004`, `CON-SAT-004` | **"Safe history, heavier SQL later."** You won't lose data, though reporting queries get slower or trickier without PIT/crosswalk helpers. |
| **`ADDITIVE_MITIGABLE`** | Absorbed cheaply by Data Vault 2.0 extensions (`sat_*_ext`, widening, bitemporal columns) | `CON-SAT-002`, `CON-SAT-003`, `CON-TYP-001`, `CON-TYP-002` | **"Easy to defer unless volume demands it now."** Fixing it later adds new columns/tables without touching existing keys. |

![Four Blast Radius Tiers Illustrated with Everyday Day-1 vs Day-2 Scenarios](/images/blog/vault-lock-in-constraints-and-scoring/lock-in-examples-illustrated.svg "Day 1 (looks fine) versus Day 2 (business changes) examples across all four Blast Radius Tiers and all 13 CON-* lock-in rules.")

### Every Lock-In Explained in Plain English (Day 1 vs. Day 2)

You do not need to speak Data Vault fluently to judge these constraints. Ask one simple question for each: **"What changes in our business over the next 12 months that could hit this assumption?"**

#### Domain 1 · Identity & Business Keys (`HUB_IDENTITY_KEYS`)
- **`CON-HUB-001` — Unscoped or Colliding Customer/Entity ID (`IRREVERSIBLE_REKEY`, `HIGH`):**
  *Day 1:* Your CRM database assigns internal auto-increment numbers (`customer.id = 100` is Alice). Today there is only one system, so every row looks unique.
  *Day 2:* Your company acquires a regional partner whose ERP also uses `customer.id = 100` (Bob). Without a source namespace tag (`BKCC` such as `'CRM'` vs. `'ERP'`) or a true external ID, Alice and Bob hash to the **same `hub_customer` key** and silently overwrite each other's timelines. Because every Link and Satellite hangs off `hk_customer`, fixing this later requires re-hashing the entire downstream graph.
- **`CON-HUB-002` — True Business Identifier Hidden Inside a Description Table (`DOWNSTREAM_QUERY_DEBT`, `MEDIUM`):**
  *Day 1:* Company `LEI` or product `ISIN` codes sit as ordinary descriptive columns inside `sat_issuer` because Wave 1 only joins on an internal numeric ID.
  *Day 2:* A regulatory or partner feed arrives keyed only by `LEI` (`549300...`). Because `LEI` lives inside a historical Satellite rather than its own Hub (or Same-As crosswalk), linking feeds requires expensive string lookups or adding a retroactive Hub/Link bridge.
- **`CON-HUB-003` — Line Number or Status Code Promoted as an Independent Hub (`IRREVERSIBLE_REKEY`, `HIGH`):**
  *Day 1:* Someone models `order_line_no` (`1, 2, 3`) or `order_status` (`'OPEN'`, `'CLOSED'`) as `hub_line_no` / `hub_status`.
  *Day 2:* Every order in the enterprise shares line `'1'` or status `'OPEN'`, piling millions of unrelated records onto a giant hotspot "super-hub" instead of storing line numbers as child keys (`mas_*`) or lookups as a small Zone-0 `ref_*` table.

#### Domain 2 · Relationships & Link Grain (`LINK_GRAIN_RELATIONSHIPS`)
- **`CON-LNK-001` — Rigid Transaction / Multi-Way Link Grain (`NEW_STRUCTURE_REQUIRED`, `HIGH`):**
  *Day 1:* Your relationship ties `(Customer + Order + Promotion)` together at the order header level (`lnk_cust_order_promo`).
  *Day 2:* Marketing launches item-level promo codes where **one order carries two different promotions across items**. Because a Link's hash key freezes its exact participant Hubs (`Wave Seal`), you cannot alter `lnk_cust_order_promo` in place—you have to freeze it and introduce a new Link at the order-line grain. *(Can appear as `COMMITMENT` when an intentional N-ary Link choice is acknowledged cleanly.)*
- **`CON-LNK-002` — Mutable State Stored on an Append-Only Transactional Link (`NEW_STRUCTURE_REQUIRED`, `HIGH`):**
  *Day 1:* Account ownership (`Advisor -> Client`) looks like a one-time onboarding event, so it is built as a lightweight Transactional Link (`t_lnk_*`), which bans attaching Satellites (`DV-STR-009`).
  *Day 2:* Clients switch advisors quarterly. Because `t_lnk_*` cannot track active vs. ended intervals (`esat_*`), queries cannot tell who owned the account last Tuesday without building a replacement standard Link + Effectivity Satellite.
- **`CON-LNK-003` — Nullable / Optional Link Participant (`DOWNSTREAM_QUERY_DEBT`, `MEDIUM`):**
  *Day 1:* `wms_shipments` includes `carrier_id`, which is `NULL` while an order sits unshipped in the warehouse.
  *Day 2:* Open-DV maps missing optional participants safely to the Error/Optional sentinel (`-2:^^`, `0xff..ff`) rather than dropping rows—**but** downstream BI reports joining `lnk_shipment_carrier` must remember to handle `-2` (`Unknown/Unassigned`) instead of assuming every shipment has a real `hub_carrier` name.
- **`CON-LNK-004` — Same-As Crosswalk Without Provenance or Dates (`DOWNSTREAM_QUERY_DEBT`, `MEDIUM`):**
  *Day 1:* `sal_customer` merges duplicate CRM and Billing accounts (`hk_master`, `hk_duplicate`).
  *Day 2:* Auditors ask *"who merged these two accounts, and on what date were they considered the same customer?"* Without an attached Satellite (`sat_*` or `esat_*` on the `sal_*`), the Link shows *that* they matched, not *when* or *why*.

#### Domain 3 · Descriptive History & Satellites (`SATELLITE_GRANULARITY_HISTORY`)
- **`CON-SAT-001` — Single-Row Assumption Breaks on Repeating Lists (`NEW_STRUCTURE_REQUIRED`, `HIGH`):**
  *Day 1:* `sat_company_esg` tracks one carbon score per company per batch (`(hk_company, load_dts)`).
  *Day 2:* Risk teams subscribe to **both MSCI and Sustainalytics**. Two scores for the same company arrive in the same nightly batch, hitting a primary-key collision because a standard Satellite allows only one row per `(hk, load_dts)` until replaced by a Multi-Active Satellite (`mas_*` keyed by `provider_code`). *(Also emitted as `COMMITMENT` to note single-active Satellites cleanly.)*
- **`CON-SAT-002` — "Fat" or Mixed-Velocity Satellite (`ADDITIVE_MITIGABLE`, `MEDIUM`):**
  *Day 1:* One wide `sat_customer` stores static fields (`birth_date`, `legal_name`, `address`) in the same row as a rapidly changing metric (`days_since_last_login` or `balance_today`).
  *Day 2:* Every time `days_since_last_login` changes overnight, the warehouse must append a full new copy of the entire 35-column row—inflating storage and scan times, though fixable later by routing new/fast columns into companion `sat_*_ext` tables (`EVO-06`).
- **`CON-SAT-003` — Ingestion Time Only, Missing Business Effective Date (`ADDITIVE_MITIGABLE`, `MEDIUM`):**
  *Day 1:* `sat_fund_nav` records only `load_dts` (when our ETL pipeline ran tonight).
  *Day 2:* Accounting issues a restatement on Nov 20 fixing the **Oct 20** portfolio valuation (`as_of_date = Oct 20`, `applied_dts = Nov 20`). Without bitemporal tracking (`applied_dts_col`), reports cannot distinguish a late correction from a genuine Nov 20 price move—mitigable later via companion bitemporal/effectivity tables.
- **`CON-SAT-004` — Multi-Satellite Query Fan-Out Missing a PIT Lookup (`DOWNSTREAM_QUERY_DEBT`, `MEDIUM`):**
  *Day 1:* Customer attributes live cleanly across 4 separate Satellites (`crm`, `billing`, `support`, `loyalty`).
  *Day 2:* Every BI dashboard must run 4 chained `LEFT OUTER JOIN`s with window functions to assemble a single current customer profile, hurting dashboard speed until a pre-computed Point-in-Time (`pit_customer`) accelerator is added in Zone Z3 (`EVO-07`).

#### Domain 4 · Data Types & Fixed Reference Codes (`HASHING_SENTINELS_TYPES`)
- **`CON-TYP-001` — Narrow Numbers Risk Overflow (`ADDITIVE_MITIGABLE`, `LOW`):**
  *Day 1:* `order_id_int` (`INT32`) or `order_total` (`DECIMAL(10,2)`, capped at ~`$99.9M`) handles retail orders effortlessly.
  *Day 2:* Enterprise B2B contracts cross `$100M` or daily IoT rows pass `2.14B`. Lossless widening (`INT64` / `DECIMAL(38,10)`) handles growth cleanly if caught before strict precision locks solidify.
- **`CON-TYP-002` — Closed Reference Code List (`ADDITIVE_MITIGABLE`, `INFO` `COMMITMENT`):**
  *Day 1:* A Zone-0 `ref_order_status` lookup locks a small closed set of status codes (such as `'NEW'`, `'PAID'`, `'CANCELLED'`).
  *Day 2:* Surfaced purely as a neutral inventory commitment—if workflow states expand rapidly later, downstream BI filters should expect new code values rather than hard-coding 3 enum strings forever.

### Making Safe Evolution Explicit (`EVO-01..08`)

Equally important as flagging lock-in risks is proving what **will not break**. Every constraints report attaches `evo_guarantees` across the live `EVO-01..08` catalog—mapping specific deployed Hubs, Satellites, PITs, and Mart views directly onto their non-destructive growth paths (`EVO-01` appending new source Satellites, `EVO-02` linking new feeds via `sal_*`, `EVO-03` insert-only history versioning, `EVO-04` adding net-new Hubs/Links, `EVO-05` PII isolation in `sat_*_pii`, `EVO-06` companion `sat_*_ext_v2` epochs, `EVO-07` rebuilding Z3 PIT/Bridge indexes, `EVO-08` additive Z4 mart refresh). Seeing `EVO-02` bound to `hub_issuer` reassures a team that onboarding European LEIs in Wave 2 will never invalidate Wave-1 US CUSIPs.

---

## 2. Scale-Invariant 6-Pillar Model Quality Scoring (`src/opendv/scoring/`)

A naive defect counter breaks immediately as schemas grow: a 5-table prototype with `3` high-severity flaws looks healthier than a 120-table enterprise warehouse with `6` minor cleanup warnings. Open-DV's scoring engine measures structural health across **six weighted pillars** [\[2\]](#note-2-six-pillar-math-coverage-and-simulation):

$$\text{Score}_{\text{overall}} = \frac{\sum_{p \in \text{Active}} w_p \cdot S_p}{\sum_{p \in \text{Active}} w_p}, \qquad S_{\text{entity}, p} = \max\Big(0,\ 100 - \sum_{d \in \text{ActiveDedup}(e, p)} \text{weight}(\text{sev}(d))\Big)$$

Two mathematical properties keep scores fair across both 5-table pilots and 100+ entity enterprise vaults:

1. **Root-Cause Deduplication Within `(entity, defect_family)`:** If both `V6b` and the deterministic constraints scanner flag the same `FAT_OR_MIXED_VELOCITY_SAT` smell on `sat_customer_crm`, the engine merges them into one deduction carrying the highest severity instead of double-counting overlapping linters. Deductions follow fixed weights: **`Blocker = -25`**, **`High = -15`**, **`Medium = -8`**, **`Low = -3`**, **`Info = 0`**.
2. **Scale-Invariant Entity Aggregation:** Each of Pillars 1–5 evaluates **only entities whose `DvEntityRole` it owns**, computing a bounded entity mean so adding clean entities stabilizes coverage without hiding localized weak spots (which stay sorted worst-first in entity drilldowns).

| Pillar | Weight | Owned Roles / Scope | What It Protects in Plain English |
| :--- | :---: | :--- | :--- |
| **1. Structural Purity** | **25%** | All Z2–Z4 & Z0 `ref` roles | Clean separation of business IDs (Hubs), relationships (Links), and descriptions (Satellites) so joins stay predictable |
| **2. Evolution** | **25%** | `hub`, `link`, `t_link`, `sal`, `sat`, `sat_ext` | Durable keys and non-breaking patterns that let future feeds plug in without rebuilding history |
| **3. Auditability** | **15%** | `sat`, `sat_ext`, `sat_ai`, `mas`, `esat`, `sat_pii`, `ref` | Full historical lineage, `rec_src` tags, and load timestamps for compliance audits and reproducing past figures |
| **4. Volatility & Privacy** | **15%** | `sat`, `sat_ext`, `mas`, `sat_pii` | Separating fast-changing metrics and sensitive PII (`sat_*_pii`) from slow core records to control churn & GDPR/CCPA masking |
| **5. Temporal & Query** | **10%** | `hub`, `link`, `sat`, `esat`, `pit`, `bridge`, `mart_view` | Accurate point-in-time ("as-of") history and PIT query acceleration without heavy join fan-outs |
| **6. Verification** | **10%** | Vault-wide composite (`70%` symbolic + `20%` V6 DuckDB + `10%` V8 Horizon) | Proof that the generated SQL runs cleanly on real/synthetic data rather than looking clean only on paper |

### Calibration Guardrails, Transparent Governance & `PatchSimulator`

- **Blocker Score Cap (`BLOCKER_CAP = 74.0`):** Any **unwaived** `BLOCKER` across Symbolic Gates `V1–V6` deterministically caps `overall_score` at **`74.0`**, preventing a `Grade A` or `B` headline score while a hard invariant fails.
- **Weighted `InputCoverage` Grade Gating:** Coverage weights five evidence streams—`profiles` (`30%`), `ontology` (`30%`), `symbolic_verifier` (`25%`), `v6_prover` (`10%`), and `v8_horizon` (`5%`). Grades map `A >= 90`, `B >= 80`, `C >= 70`, `D >= 60`, `F < 60`, dropping to **`PROVISIONAL_*`** below `80%` (`A` caps to `PROVISIONAL_B`) and **`INCOMPLETE`** below `50%` so partial `--ir`-only runs never masquerade as full DuckDB-proven builds.
- **`WAIVED` vs. Entity-Scoped `ACCEPTED` + `Compare Raw` & `PatchSimulator`:** Steward-justified waivers (`WAIVED`) and Horizon-accepted trade-offs (`ACCEPTED`) remove active deductions while showing explicit governance pills—and toggling **Compare Raw** exposes `raw_score_before_waivers` at any time. Reports also group fixes into `remediation_clusters` by `recoverable_points`, while **`PatchSimulator`** (`opendv score simulate`) clones `DraftVaultIR` in memory, runs Bucket-A codemods through `L1` and `V1–V6b`, and proves the exact before/after score gain safely.

---

## 3. Anchored Horizon V8 Promotion & Optional Pre-Seal Summary

Deterministic Python rules catch schema shapes and SQL proofs cleanly, while **`@dv-horizon-critic` (`V8`)** adds bounded domain foresight when unstructured policy notes hint at upcoming changes [\[3\]](#note-3-horizon-v8-anchor-validation-ratification-surfaces):

1. **Fail-Closed Anchor Validation (`_v8_anchor.py`):** Rather than letting an LLM invent ungrounded warnings, every `PromotedConstraintFinding` promoted from Horizon `V8` into Stage-3 Constraints must resolve against a real Vault IR `finding_id`/`entity_name`, an exact verified PDF/Markdown quote (`doc_id`, `page_number`, `>= 8` non-whitespace sanitized chars), or an existing `GraphAOntology` concept, relationship, or enumeration URI (`horizon.py` also tracks `steering_score_before` -> `steering_score_after` telemetry on Bucket-A auto-steers).
2. **Digest-Matched Freshness & Entity Ratification:** Both analysis reports embed `V8HorizonSummary` pinned to `ir_sha256` (`AVAILABLE` vs. `STALE` after upstream edits), and stewards can ratify an entity-scoped Horizon trade-off (`POST /api/v1/projects/{project_id}/vault/horizon/ratify` -> `ACCEPTED (entity_scoped)`) directly from **Lock-In & Constraints**.
3. **Optional Pre-Seal Brief Convenience Summary:** If stakeholders want a short plain-English executive readout summarizing the score, top risks, and open trade-offs before sealing a wave, Open-DV also offers an **strictly opt-in** button (**Generate Pre-Seal Brief** / `opendv score brief`). It runs behind the same fail-closed PII egress firewall (`detect_pii_in_value`) and caches per IR/ontology/horizon digest in `.runtime/runtime.sqlite` (`RUNTIME_USER_VERSION = 5`) so repeated opens cost zero extra model calls.

---

## 4. Four Consistent Surfaces: Workbench, Dual-Mode CLI, MCP & Skills

Every analysis capability runs through the same Layer-2 / Layer-4 codepaths across all four interfaces:

- **Stage 3 Web Workbench:** Dedicated **Model Score** and **Lock-In & Constraints** tabs replace the old Fragility view, adding plain-English hover tooltips (`?`) and expandable *"How is Model Quality Score calculated & why does it matter?"* and per-pillar *"Why this matters & how it's scored"* explainers so non-modelers can read every score without memorizing Data Vault jargon.
- **Dual-Mode CLI (`opendv constraints` & `opendv score`):** Works statelessly from standalone `CertifiedVaultIR` JSON (`--ir`) or against managed projects (`--project`):

```bash
# Inspect constraint rules & scoring weights offline
uv run opendv constraints spec
uv run opendv score spec

# Analyze any standalone Vault IR JSON (zero .opendv/ workspace required)
uv run opendv --json constraints analyze --ir ./certified_vault_ir.json --kind RISK
uv run opendv --json score evaluate --ir ./certified_vault_ir.json --min-score 80

# Simulate Bucket-A fixes in memory before modifying project state
uv run opendv score simulate --draft-ir ./draft_ir.json --patches ./patches.json
```

- **`stdio` MCP Profile & Bundled Skills:** Coding assistants connect via `uv run opendv mcp serve --profile analysis` exposing `vault_constraints`, `vault_score`, `vault_simulate`, and `vault_brief` (inside Open-DV's `44`-tool MCP surface), paired with the `opendv-constraints` and `opendv-scoring` bundled Agent Skills.

Explore the full architecture in [Open-DV Architecture](/blog/architecture/), upstream anti-pattern gates in [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/), or the complete spec in the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/).

---

## Implementation Notes & Source References

> [!NOTE]
> Exact Layer-1/Layer-2 module paths, SQLite v5 cache schema, REST routes, and `V8` anchor boundaries on `main` are mapped below.

#### Note 1: Constraints Engine and EVO Catalog
- **Models & Engine:** Layer-1 DTOs live in [`src/opendv/models/constraints.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/constraints.py) (`ConstraintFinding`, `EvoGuaranteeItem`, `V8HorizonSummary`, `ConstraintsReport`) and [`src/opendv/models/diagnostics.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/diagnostics.py) (`BlastRadiusTier`, `PromotedConstraintFinding`). All 13 deterministic rules (`CON-HUB-001..003`, `CON-LNK-001..004`, `CON-SAT-001..004`, `CON-TYP-001..002`) reside in [`src/opendv/constraints/_catalog.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/_catalog.py), [`engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/engine.py), [`hub_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/hub_rules.py), [`link_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/link_rules.py), [`sat_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/sat_rules.py), [`type_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/type_rules.py) (`is_narrow_numeric_type()` checking `INT32` or `DecimalType.precision < 18`), [`evo_guarantees.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/evo_guarantees.py) (`EVO-01..08`), [`horizon_v8.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/horizon_v8.py), and [`surface.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/surface.py) (`scan_fragility_surface()`).
- Zero peer-import isolation (`constraints` imports only `models`, `stdlib`, and Pydantic) is enforced in CI by [`tests/architecture/test_import_contracts.py`](https://github.com/nogoo9/open-dv/blob/main/tests/architecture/test_import_contracts.py).

#### Note 2: Six Pillar Math, Coverage and Simulation
- **Scoring Modules:** Implemented in [`src/opendv/models/scoring.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/scoring.py) and [`src/opendv/scoring/`](https://github.com/nogoo9/open-dv/tree/main/src/opendv/scoring) (`_role_maps.py`, `pillars.py`, `verification_pillar.py`, `calibration.py`, `remediation.py`, `engine.py`): `PILLAR_WEIGHTS` (`0.25 / 0.25 / 0.15 / 0.15 / 0.10 / 0.10`), `SEVERITY_WEIGHTS` (`25 / 15 / 8 / 3 / 0`), `BLOCKER_CAP = 74.0`, `COVERAGE_WEIGHTS` (`0.30 / 0.30 / 0.25 / 0.10 / 0.05`), `_FULL_COVERAGE_MIN = 0.80`, and `_PROVISIONAL_COVERAGE_MIN = 0.50`.
- **In-Memory What-If Simulator:** [`src/opendv/modeling/patch_simulator.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/patch_simulator.py) runs shared `verify_bucket_a_codemods()` from [`horizon.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/horizon.py) against a deep-copied `DraftVaultIR`.

#### Note 3: Horizon V8 Anchor Validation, Ratification & Surfaces
- **V8 Anchors & Ratification:** [`src/opendv/modeling/_v8_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_helpers.py) manages V8 sub-budgets; [`_v8_anchor.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_anchor.py) validates sanitized quote (`>= 8` non-ws chars), IR, and ontology anchors before promoting `PromotedConstraintFinding`; [`horizon.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/horizon.py) logs `steering_score_before` / `steering_score_after`; and [`src/opendv/service/workflows/_vault_revisions.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_vault_revisions.py) implements `ratify_horizon_assumption()` (`POST /api/v1/projects/{project_id}/vault/horizon/ratify`).
- **Optional Brief, SQLite Cache & UI:** [`src/opendv/service/_pre_seal_brief.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/_pre_seal_brief.py), [`runtime_sqlite.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/project/stores/runtime_sqlite.py) (`pre_seal_brief_cache`), and React views in [`VaultScoreTab.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultScoreTab.tsx), [`VaultScoreGuide.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultScoreGuide.tsx), [`VaultConstraintsTab.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultConstraintsTab.tsx), and [`VaultHorizonAdvisoriesPanel.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultHorizonAdvisoriesPanel.tsx).
