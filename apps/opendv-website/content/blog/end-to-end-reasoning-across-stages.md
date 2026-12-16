# How Multi-Stage Reasoning Builds a Robust Data Vault 2.0 Model: From Raw Sources to Wave Seal

Ask an LLM to turn raw SQL tables directly into an enterprise data warehouse in a single pass and it will cut corners in predictable ways: it will leak raw PII into prompts, promote sparse external IDs into broken primary registries, guess ambiguous grain choices silently, or introduce subtle `SHA256` delimiter bugs that corrupt historical lineage.

Open-DV takes the opposite approach. Instead of one monolith prompt or one giant lint pass, it separates **six specialized reasoning layers across four workflow stages**—placing each check, default, proof, and human decision at the **earliest stage that holds the required evidence** without prematurely locking uncertain business choices [\[1\]](#note-1-architecture-and-layers).

*Use the interactive **Multi-Stage Reasoning Explorer** above to click through all six layers on our running dataset, or read the end-to-end architectural walkthrough below.*

![Multi-Stage Reasoning Pipeline Across Stages 1 to 4](/images/blog/end-to-end-reasoning-across-stages/multi-stage-reasoning-pipeline.svg "Six reasoning layers across Open-DV Stages 1–4: Empirical profiling & PII fence, Neuro-Symbolic Ontology grounding, L0 synthesis + deterministic L1 defaults, Symbolic & DuckDB CEGAR proofs, M-MAD critics + Lock-In scoring, and Pure AST dialect compilation.")

---

## 1. The Mental Model, Core Primitives & Running Dataset

Open-DV matches each engineering concern to **four distinct reasoning modes**, rather than forcing an LLM or a rigid linter to do everything:

1. **Deterministic & Empirical Math** runs whenever data distributions or graph rules can measure or enforce the exact right answer with zero guesswork (PII masking, compiler-style schema normalization, pure AST SQL emission).
2. **Neuro-Symbolic LLMs** propose domain meanings, business relationships, and target-neutral JSON schema blueprints (`DraftVaultIR`) where plain statistics lack business context (`Stage 2`, `L0`).
3. **Symbolic Firewalls & In-Memory Provers (`V1–V6b`)** falsify objectively broken designs right now by checking structural invariants and executing generated SQL inside an isolated `:memory:` DuckDB sandbox.
4. **Human-in-the-Loop & Advisory Engines** surface ownership questions (`Captain Hold`, `S6-05`) and future-evolution trade-offs (`CON-*`, `6-Pillar Model Score`, `Horizon V8`) without forcing over-engineering on Day 1.

### Core Primitives at a Glance

If you think in standard relational databases and event pipelines, five Data Vault 2.0 building blocks map directly onto familiar patterns:

| Data Vault Concept | Engineering Equivalent | What It Stores |
| :--- | :--- | :--- |
| **Hub (`hub_*`)** | Immutable canonical entity registry | Unique business keys paired with a deterministic `SHA256` hash key (`hk_*`)—zero descriptive attributes |
| **Link (`lnk_*`, `sal_*`)** | Immutable many-to-many join / event table | Connections between Hubs; a **Same-As Link (`sal_*`)** acts as an identity crosswalk unifying duplicate keys across systems |
| **Satellite (`sat_*`, `esat_*`, `mas_*`, `sat_*_pii`)** | Append-only versioned changelog (`INSERT`-only) | Descriptive history per Hub or Link (`sat_*_pii` isolates sensitive fields, `esat_*` tracks active/ended intervals, `mas_*` handles multi-row lists per parent) |
| **Zones `Z0–Z4`** | Five-stage storage pipeline | Raw Bronze (`Z0`) → hash staging views (`Z1`) → insert-only Raw Vault (`Z2`) → business rules, crosswalks & query accelerators (`Z3`) → reporting marts (`Z4`) |
| **Wave Seal** | Immutable schema API freeze (`EvolutionLockSpec`) | Locks deployed v1 keys and hash-diff columns so v2+ schema changes arrive append-only (`sat_*_ext_v2`) without ever rewriting historical tables |

### Running Dataset (Four Realistic Edge Cases)

To trace how every layer works together, follow **four inputs** from raw source tables through Wave-1 production seal:

- **`crm_accounts`:** `cust_id` (`INT`, PK), `lei_code` (20-character ISO Legal Entity Identifier, populated on `78%` of corporate rows), `email` (customer contact), and `esg_score` (currently 1 sustainability score per customer per load).
- **`erp_customers`:** `erp_acct_no` (`VARCHAR`, PK), `cust_ref` (foreign key mapping back to CRM), `credit_limit` (`INTEGER` / `INT32`), and `account_status` (`'ACTIVE'`, `'HOLD'`, `'CLOSED'`).
- **`partner_orders`:** `order_id`, `erp_acct_no`, `partner_id` (`42% NULL` for direct orders), and `updated_at`.
- **`Risk_Policy_2026.pdf` (§4.2):** Notes that institutional clients require auditability on account merges and retrospective quarter-end restatements.

---

## 2. Stage 1 · Empirical Profiling & Fail-Closed PII Fence

- **Question answered:** *What shapes, keys, relationships, and sensitive fields actually exist in the raw data—before any LLM sees it?*
- **How it works (`src/opendv/sources/`, `grounding/structured/profiler.py`, `pii_core.py`):** Open-DV inspects raw tables locally with deterministic statistics and pattern detectors (`FR-INT-02`) [\[1\]](#note-1-architecture-and-layers). It computes column statistics (`ColumnShapeStats` for null ratios, cardinality, uniqueness, and auto-increment surrogate scores), discovers candidate functional dependencies and inclusion keys (`FastRFD` / `AIND`), detects compound foreign-key overlaps across tables (`arity 2..4`), runs `29` structural format validators across `6` `DomainPack`s (`LEI`, `ISIN`, `CUSIP`, `IBAN`, `SSN`, `VIN`), and scrubs sensitive values behind `<MASKED_PII>` with zero outbound network egress.
- **On our running dataset:**
  - `crm_accounts.email` is tagged `is_pii=True` and replaced locally with `<MASKED_PII>` before any prompt is assembled.
  - `crm_accounts.lei_code` matches the ISO 17442 `LEI` validator and records `78%` non-null coverage.
  - `partner_orders.partner_id` records `null_ratio = 0.42`.

> **Why Stage 1 — and not later?**
> - **Must happen before LLMs:** Privacy boundaries must close before the first outbound prompt—detecting PII later in Stage 3 would already have leaked raw customer emails to external providers.
> - **Deliberately does not finalize business keys:** Row statistics alone cannot tell whether a `78%`-populated `lei_code` is meant to be an enterprise integration key or just an optional footnote.

---

## 3. Stage 2 · Calibrated Business Meaning & Steward Holds

- **Question answered:** *What real-world business concepts and identifiers do these columns and policy documents represent?*
- **How it works (`src/opendv/grounding/`, `ontology-first-mate`):** Calibrated 5-channel scoring and Split Conformal prediction (`τ`) match profiled columns (`Graph B`) and exact PDF spans (`doc_id`, `page_number`, `char_start..char_end`) against domain vocabularies (`FIBO` or a project glossary) to build an explicit business ontology (`Graph A`) [\[2\]](#note-2-ontology-and-l1-defaults). All updates pass through `36` typed `OntologyDelta` operations under optimistic compare-and-swap (`SHA-256`) concurrency control, while ontology checks (`ONT-AP-001..006`) and competency coverage (`CQ2Onto`) block duplicated or unmapped concepts.
- **Handling `CON-HUB-002` (standard external identifiers sitting alongside internal IDs):** `table-cluster-scout` and `ontology-first-mate` scan for non-PK global identifiers (`LEI`, `ISIN`, `CUSIP`, `IBAN`, `SKU`, etc.) co-located with an internal key (`cust_id`). Rather than silently burying `lei_code` inside a plain attribute table or blindly forcing it into a primary key, the agent marks it or pauses via `Captain Hold` (`ask_domain_clarification`) to confirm: *"Will downstream regulatory feeds join directly on `lei_code`?"*
- **On our running dataset:** `lei_code` is surfaced for explicit steward confirmation before vault design starts, and §4.2 of `Risk_Policy_2026.pdf` attaches verifiable document span citations to the Customer concept.

> **Why Stage 2 — and not Stage 3?**
> - **Too rigid if automated later:** Auto-promoting a `78%`-populated `LEI` into the primary `hub_customer` key inside compiler pass `L1` would cause primary-key/uniqueness collisions for the `22%` of rows without an `LEI`.
> - **Too costly if delayed past Wave Seal:** Deciding downstream key alignment during Stage 2 shapes Wave 1 cleanly from Day 1 instead of forcing a retroactive identity crosswalk (`sal_*`) after seal. *(See [Ontology From Structured Tables](/blog/ontology-from-structured-tables/) for conformal scoring internals.)*

---

## 4. Stage 3A · Zero-SQL Blueprint Synthesis (`L0`) & Deterministic Fixpoint (`L1`)

- **Question answered:** *What should the target warehouse topology look like—and which structural guarantees can a compiler normalize automatically without wasting LLM tokens?*
- **How it works (`src/opendv/modeling/engine.py`, `verifier/l1_codemods.py`):** This stage splits cleanly into two halves [\[2\]](#note-2-ontology-and-l1-defaults):
  1. **Declarative JSON Synthesis (`L0` / `@ship-vault`):** Proposes Hubs, Links, Satellites, and `100%` column disposition tracking (`column_triage`) in dialect-free JSON (`DraftVaultIR`, invariant `OBJ-01`—**never raw SQL DDL/DML**). When high-impact structural choices conflict (such as merging CRM and ERP into one shared Hub versus keeping companion Hubs bridged by `sal_customer`), `S6-05` pauses for a steward ruling, while defaulting unlocked non-provenance numerics to wide overflow-safe types (`INT64` / `Decimal(18+, scale)` per `CON-TYP-001`).
  2. **Deterministic Compiler Passes (`L1`, `3` bounded passes: `A.9a → A.4 → A.2 → A.3 → A.1`):** Normalizes mechanical invariants deterministically at zero LLM cost: protects sealed Wave 1 schemas by routing net-new Wave-2+ columns to extension tables (`sat_*_ext_v2` via `Alg A.9a`), standardizes business-key collision codes (`BKCC`) and directional `(MASTER, DUPLICATE)` crosswalk participants (`Alg A.4`), extracts tiny static code lists (`account_status`) into Zone-0 reference tables (`ref_*` via `Alg A.2`), isolates PII columns into `sat_*_pii`, **automatically attaches Zone-3 audit/effectivity timelines (`esat_sal_*`) onto any bare `SAME_AS` crosswalk (`CON-LNK-004` via `Alg A.3`)**, and offers opt-in numeric widening (`widen_unlocked_narrow_numerics()`) while exempting locked Wave 2+ tables, multi-active composite keys (`MAS` CDKs), and strict provenance schemas (`AI_PROVENANCE_SATELLITE` `DECIMAL(5,4)`).
- **On our running dataset:**
  - `sal_customer` automatically receives `esat_sal_customer` in Zone `Z3` (`applied_dts_col='updated_at'`), giving auditors a timestamped history of every cross-system account merge.
  - `credit_limit` defaults to `INT64` during `L0` synthesis (and explicit `INT32` columns can be widened safely via opt-in `L1` or Bucket-A `WIDEN_TYPE_TO_DECIMAL`), while `AI_PROVENANCE_SATELLITE` (`DECIMAL(5,4)`) and locked Wave-1 columns stay untouched.
  - `crm_accounts.email` is routed to `sat_customer_crm_pii`, keeping it strictly out of Zone-4 reporting views.

> **Why Stage 3A — and why handle `CON-LNK-004` and `CON-TYP-001` differently inside `L1`?**
> - **Crosswalk audits (`CON-LNK-004`) belong unconditionally in `L1`:** Same-As Links do not exist yet in Stage 2, and attaching a Zone-3 `esat_sal_*` timeline has zero downside and removes an entire class of compliance blind spots automatically.
> - **Numeric widening (`CON-TYP-001`) must respect explicit schema contracts:** Blindly rewriting every `INT32` or `DECIMAL(<18)` inside `L1` would corrupt strict contracts such as `confidence_score DECIMAL(5,4)` (`Gate V4`) and locked Wave-1 schemas (`Gate V5`), so it belongs as an `L0` synthesis default plus an explicit opt-in / `PatchSimulator` repair.

---

## 5. Stage 3B · Symbolic Firewall (`V1–V6b`) & In-Memory DuckDB Prover

- **Question answered:** *Does this warehouse design break any Data Vault laws or fail on real rows right now?*
- **How it works (`src/opendv/verifier/`, `storage/_eval_runtime.py`):** Every normalized blueprint enters a closed-loop Counterexample-Guided Abstraction Refinement (**CEGAR**) loop governed by a hierarchical error energy [\[3\]](#note-3-cegar-critics-and-emitters):

$$E = 100 \cdot (V_1 + V_{1b} + V_2 + V_3 + V_4 + V_5 + V_6) + 10 \cdot V_{6b} + V_{7\text{gap}}$$

  - **Static & Ontology Gates (`V1–V5`, `V1b`):** Verify zero attributes on Hubs (`INV-05`), single-source Satellites, a single connected Hub-Link graph across sources, full ontology coverage (`V1b`), verified PDF span citations (`Rules U1–U4`), and backwards-compatible Wave evolution (`V5`).
  - **`:memory:` DuckDB Prover (`V6`):** Compiles temporary Z0–Z4 SQL and executes it directly against masked `SourceProfile` rows to catch primary-key grain duplicates, unmapped foreign keys (`DV-DYN-007`), same-batch bitemporal collisions, non-idempotent reloads (`Δrows ≠ 0`), and broken competency queries (`CQ2SQL`).
  - **Anti-Pattern Gatekeeper (`V6b`: `ONT-AP-001..006`, `DV-AP-001..012`):** Hard-blocks active modeling bugs such as isolated source-prefixed Hubs (`DV-AP-001`), bloated multi-way Links (`DV-AP-002`), lookup codes promoted as Hubs (`DV-AP-004`), fat mixed-velocity Satellites (`DV-AP-005`), and PII leaks (`DV-AP-009`).

  Whenever `E > 0`, structured `ProblemDetails` counterexamples feed straight back to `L0` for targeted automated repair.
- **On our running dataset:** If `L0` accidentally split CRM and ERP customers into `hub_crm_cust` and `hub_erp_cust` without a `sal_customer` bridge, `DV-AP-001` blocks certification (`+10` energy) and forces consolidation or linking before the pipeline can proceed.

> **Why Stage 3B blockers — and not advisory warnings?**
> - Every rule in `V1–V6b` detects a bug that corrupts queries or security **on Day 1** (duplicate primary keys in DuckDB, isolated source silos, unisolated PII). Demoting these to Stage-3C warnings would allow broken production pipelines. *(See [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/) and [Agentic Modeling Part 2](/blog/agentic-modeling-symbolic-firewall/).)*

---

## 6. Stage 3C · Critics (`V7/V8`), Lock-In Constraints (`CON-*`) & 6-Pillar Model Score

- **Question answered:** *Now that the model is valid today, what future business changes could make parts of this design expensive to undo later?*
- **How it works (`src/opendv/constraints/`, `scoring/`, `modeling/critics.py`):** Once structural error energy reaches zero (`E_struct == 0`), Open-DV shifts from enforcement to **transparency, governance, and Day-2 risk awareness** [\[3\]](#note-3-cegar-critics-and-emitters):
  - **Semantic & Waiver Audit (`V7` `M-MAD` Critic):** Adversarial reviewer checks semantic coherence and rejects weak or fabricated waivers.
  - **Lock-In Constraints (`13` `CON-*` rules across `4` Blast Radius Tiers) & Safe Growth (`EVO-01..08`):** Separates genuine migration liabilities (`RISK`) from neutral design choices (`COMMITMENT`), ranking findings from `IRREVERSIBLE_REKEY` (hash-key rebuilds) down to `ADDITIVE_MITIGABLE` (cheap column/table extensions).
  - **6-Pillar Model Quality Score:** Computes a `0–100` score across `Structural Purity`, `Evolution`, `Auditability`, `Volatility & Privacy`, `Temporal & Query`, and `Verification`, deduplicating shared root causes with `V6b` so defects are never double-counted, capping unwaived blockers (`74.0`), grading `InputCoverage`, and running in-memory what-if simulations (`PatchSimulator`).
  - **Horizon `V8` + Pre-Seal Brief:** Promotes quote-anchored risks (`_v8_anchor.py`)—such as `Risk_Policy_2026.pdf` §4.2 signaling quarter-end restatements on `esg_score` (`CON-SAT-003` bitemporal support)—so stakeholders can ratify or fix them intentionally before sealing.
- **Why three valid patterns deliberately stay advisory here:**
  - **`CON-LNK-003` (`partner_id NULL` mapped to `-2` sentinel):** Optional relationships reflect reality (42% of orders have no partner). Mapping `NULL` to `-2` preserves row counts safely while reminding BI teams how to filter sentinel keys.
  - **`CON-SAT-001` (`esg_score` single-row history today):** Auto-converting every normal 1:1 table into a composite-key multi-active `mas_*` table "just in case" creates unnecessary query complexity. Keeping it advisory flags the trade-off if a second ESG data vendor is added later.
  - **`CON-TYP-002` (`ref_account_status` closed enum):** Pure `INFO` inventory showing which static lookup lists are active.

> **Why Stage 3C advisory — and not Stage 3B blockers?**
> - When a schema is completely valid today and the best choice hinges on upcoming business plans (e.g., onboarding a second ESG provider next quarter), hard blockers or defensive rewrites create over-engineered warehouses. *(Read [Lock-In Constraints & 6-Pillar Model Scoring](/blog/vault-lock-in-constraints-and-scoring/) for everyday Day-1 vs. Day-2 illustrations of all 13 `CON-*` rules.)*

---

## 7. Stage 4 · Pure AST Dialect Compilation & Wave Seal

- **Question answered:** *How do we turn the approved design into fast, consistent, audit-proof SQL across any target warehouse?*
- **How it works (`src/opendv/storage/dialects.py`, `sql_ast_verifier.py`, `verifier/_v5_evolution.py`):** Deterministic AST emitters compile the verified `CertifiedVaultIR` into `11` dialects (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt`):
  - Enforces byte-length-prefixed `SHA256` keys (`Algorithm A.5`, null sentinels `'-1:^^'` / `'-2:^^'`) uniformly in every SQL flavor.
  - Runs the `EVAL-AST-01` firewall over generated SQL (forbidding `UPDATE`/`DELETE`/`DROP` on Raw Vault tables and Zone-1 Staging bypasses).
  - **Wave Seal** freezes Hub business keys, Link participants, Satellite `hash_diff` columns, and Iceberg `field_id`s inside `EvolutionLockSpec`, feeding straight back into Stage 3A (`Alg A.9a`) when Wave 2 sources arrive later.

> **Why Stage 4 — and never inside Stage 2 or Stage 3 prompts?**
> - Every engine handles string encoding, type casting, and view replacement differently. Generating physical SQL only after full logical verification prevents hash-delimiter hallucinations, avoids vendor lock-in, and guarantees exact parity across all `11` targets.

---

## 8. The Stage-Placement Cheat Sheet

![Stage Placement Decision Matrix: Why Here and Not Elsewhere](/images/blog/end-to-end-reasoning-across-stages/stage-placement-decision-matrix.svg "Decision matrix across 7 concrete dataset signals showing the exact stage each check owns, what breaks if pushed earlier/stricter, and what breaks if deferred too late.")

| Signal / Concern | Owned Stage | Reasoning Mode | Action / Enforcement | What Breaks If Too Early / Strict | What Breaks If Too Late / Weak |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`email` PII & high-entropy strings** | Stage 1 → Stage 3A (`sat_*_pii`) → Stage 3B (`DV-AP-009`) | Empirical mask + `L1` split + `V6b` gate | Hard fail-closed | *(Must close before first LLM prompt)* | Raw PII leaks to LLM providers & reporting marts |
| **`lei_code` alongside `cust_id` (`CON-HUB-002`)** | Stage 2 (`Ontology`) | Scout/Mate hint + `Captain Hold` | Steward confirmation | Sparse `78%` key corrupts auto-promoted Hub | Retroactive crosswalk (`sal_*`) join debt post-seal |
| **`sal_customer` without Satellite (`CON-LNK-004`)** | Stage 3A (`L1 Alg A.3`) | Deterministic compiler default | Auto-attached (`Z3` `esat_sal_*`) | Crosswalk links do not exist yet in Stage 2 | Un-auditable cross-system merges after seal |
| **`credit_limit INT32` (`CON-TYP-001`)** | Stage 3A (`L0` guide + Bucket-A) | `L0` wide default + opt-in `L1` / `WIDEN_TYPE_TO_DECIMAL` | `L0` guidance + Stage 3C `PatchSimulator` | Blind `L1` rewrite breaks `V4` (`DECIMAL(5,4)`) & locked waves | Numeric overflow above `2.14B` / `$99.9M` |
| **`hub_crm_cust` + `hub_erp_cust` silos (`DV-AP-001`)** | Stage 3B (`V6b` + DuckDB) | Symbolic + DuckDB CEGAR loop | Hard blocker (`E += 10`) | Isolated Stage-1 scans lack cross-table bridge view | Siloed duplicate entity tables ship to prod |
| **`partner_id NULL` (`CON-LNK-003`) & `esg_score` (`CON-SAT-001`)** | Stage 3C (`Constraints + Brief`) | Deterministic advisory + Horizon `V8` | Advisory only (`RISK` / `COMMITMENT`) | Forces `mas_*` bloat & bans valid optional FKs | Unplanned structural rebuilds when cardinality shifts |
| **`SHA256` & `Z0–Z4` SQL (`11` targets)** | Stage 4 (`AST Emitters` + `Wave Seal`) | Pure AST compiler + `EVAL-AST-01` | Hard AST firewall | SQL/hash bugs & warehouse lock-in | Uncompiled JSON blueprint with zero runtime parity |

By assigning each problem to the right tool—empirical profiling before prompts, calibrated LLMs plus humans for business meaning, compilers for mechanical defaults, DuckDB for live falsification, and advisory scoring for Day-2 trade-offs—every stage reinforces the next without over-constraining valid designs.

---

## Implementation Notes & Source References

> [!NOTE]
> Exact repository modules implementing the six layers and three modeling defaults described above are linked below.

#### Note 1: Architecture and Layers
- **5-Layer Downward DAG:** [`AGENTS.md`](https://github.com/nogoo9/open-dv/blob/main/AGENTS.md) and [`src/opendv/sources/containment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/sources/containment.py), [`src/opendv/grounding/structured/profiler.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/profiler.py), and [`src/opendv/grounding/kernel/pii_core.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/kernel/pii_core.py) isolate empirical profiling and PII redaction in Layer 2 before any agent call runs.

#### Note 2: Ontology and L1 Defaults
- **Stage 2 External Key Hints (`CON-HUB-002`):** [`src/opendv/agents/packs/table-cluster-scout/SKILL.md`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/agents/packs/table-cluster-scout/SKILL.md) and [`src/opendv/agents/packs/ontology-first-mate/SKILL.md`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/agents/packs/ontology-first-mate/SKILL.md).
- **Stage 3A Deterministic `L1` Defaults (`CON-LNK-004` & `CON-TYP-001`):** `widen_unlocked_narrow_numerics()` and `build_sal_esat_specs()` in [`src/opendv/verifier/_l1_alg_a1.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_alg_a1.py), `apply_alg_a3_esat_and_mas()` (`auto_sal_esat=True`) in [`src/opendv/verifier/_l1_rules_alg.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_l1_rules_alg.py), and orchestration in [`src/opendv/verifier/l1_codemods.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/l1_codemods.py).

#### Note 3: CEGAR, Critics and Emitters
- **CEGAR Firewall & Emitters (`Stage 3B` & `Stage 4`):** [`src/opendv/modeling/engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/engine.py), [`src/opendv/verifier/v6b_antipatterns.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/v6b_antipatterns.py), [`src/opendv/storage/_eval_runtime.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/_eval_runtime.py), and [`src/opendv/storage/dialects.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/dialects.py).
- **Advisory Constraints & 6-Pillar Score (`Stage 3C`):** [`src/opendv/constraints/engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/engine.py), [`src/opendv/scoring/engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/scoring/engine.py), and [`src/opendv/modeling/_v8_anchor.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_anchor.py).
