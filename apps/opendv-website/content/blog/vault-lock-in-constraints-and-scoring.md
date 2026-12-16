# Lock-In Constraints, 6-Pillar Model Scoring & Horizon V8: Evaluating Data Vault 2.0 Before Wave Seal

Synthesizing a verified Data Vault 2.0 schema is only half of the pre-release review. Once automated gates clear today's batches and compile target SQL cleanly, data platform leads and business stewards still have to answer two harder questions before freezing Wave 1:

1. **Where are we locking ourselves in permanently?** If we ingest EU legal entities, multi-line order details, or daily telemetry next quarter, which Hub business keys or Link grains would force a breaking rebuild (`IRREVERSIBLE_REKEY`), versus which extensions Data Vault absorbs cleanly without mutating historical tables (`EVO-01..08`)?
2. **How healthy is this Vault model across real operational trade-offs—not just pass/fail syntax?** And how do you prevent a large 60-entity warehouse from hiding critical defects inside raw issue counts, or stop partial evidence (missing profiles or unrun DuckDB proofs) from pretending to score an `A`?

Earlier versions of Open-DV surfaced a flat "fragility" checklist. In practice, mixing irreversible lock-in tradeoffs with additive evolution notes, raw warning counts, and LLM prose inside one list blurred what was genuinely risky versus what simply needed a point-in-time (`pit_*`) view or an accepted business trade-off. Open-DV splits that workflow cleanly into two standalone Layer-2 components—[**Lock-In Constraints (`src/opendv/constraints/`)**](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/engine.py) and [**6-Pillar Model Quality Scoring (`src/opendv/scoring/`)**](https://github.com/nogoo9/open-dv/blob/main/src/opendv/scoring/engine.py)—paired with **Tier-A anchored Horizon V8 promotion** and an **opt-in Tier-B Pre-Seal Executive Brief** [\[1\]](#note-1-constraints-engine-and-evo-catalog).

![Lock-In Constraints Engine vs 6-Pillar Model Quality Scoring Architecture](/images/blog/vault-lock-in-constraints-and-scoring/constraints-vs-scoring-architecture.svg "Separating irreversible architectural lock-in findings and EVO-01..08 safe evolution guarantees from scale-invariant 6-pillar scoring, blocker caps, and Bucket-A simulation.")

> **Advisory by design:** Both **Lock-In & Constraints** and **Model Quality Score** are advisory lenses rather than deployment blockers—they never halt wave sealing or force over-engineering on small datasets. Hard invariants continue to live in Symbolic Gates `V1–V6b` and Gate `V5`. *(For how those enforcement gates work, see [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/) and [Agentic Modeling Part 3](/blog/agentic-modeling-critics-and-evolution/).)*

---

## 1. Separating Irreversible Lock-In From Safe Evolution (`src/opendv/constraints/`)

Data Vault 2.0 is built specifically so some schema changes stay cheap forever while a small set of core structural choices become expensive to unwind once data loads. Treating every warning identically hides the real blast radius [\[1\]](#note-1-constraints-engine-and-evo-catalog).

### `RISK` Findings vs. `COMMITMENT` Inventory & Blast Radius Tiers

Rather than issuing generic "fragility alerts," the constraints engine evaluates `CertifiedVaultIR` (`Graph C`) alongside optional `SourceProfile` (`Graph B`) and `GraphAOntology` (`Graph A`) contracts across four deterministic domains—`HUB_IDENTITY_KEYS`, `LINK_GRAIN_RELATIONSHIPS`, `SATELLITE_GRANULARITY_HISTORY`, and `HASHING_SENTINELS_TYPES`—and separates every finding into two distinct kinds:

- **`RISK` (`CON-001`..`CON-009`):** Real structural friction or future migration liability where an upstream change breaks queries, splits identities, or forces a migration. Each risk records the concrete `breaking_business_shape`, operational `impact`, linked `V6b` diagnostics, and a `recommended_action`.
- **`COMMITMENT` (`INV-*`):** Neutral architectural choices already locked into the Vault (for example, committing to a composite Link grain or standard single-active Satellite) surfaced cleanly so stewards know what Wave 1 guarantees downstream without false-alarm badges.

Every finding is tagged with one of **four ordered `BlastRadiusTier` severities** describing *how expensive recovery would be after sealing Wave 1*:

| Blast Radius Tier | Cost to Undo After Wave Seal | Typical Vault Trigger | Example in Practice |
| :--- | :--- | :--- | :--- |
| **`IRREVERSIBLE_REKEY`** | Breaking rebuild: changing key inputs shifts existing `SHA256` hash keys across all child tables | Surrogate, mutable, or unscoped Hub BK (`CON-001`, `CON-002`) | `hub_customer` keyed by internal auto-increment `id` without `BKCC` or natural key crosswalk |
| **`NEW_STRUCTURE_REQUIRED`** | Additive table split + backfill routing into a sibling structure | Missing `mas_*` CDK (`CON-004`), mutable `esat_*` gap (`CON-005`), rigid N-ary / nullable Link | `sat_order_erp` storing multi-valued `order_line_no` / `status` updates without a child dependent key |
| **`DOWNSTREAM_QUERY_DEBT`** | Consumers pay join fan-out or rewrite downstream views later | `>= 3` non-MAS Satellites without `pit_*` (`CON-006`), mixed column churn (`CON-007`), wide Z0–Z4 fan-out | Analytical mart joining 4 separate `sat_*` tables via chained outer joins instead of `pit_customer` |
| **`ADDITIVE_MITIGABLE`** | Absorbed cheaply by Data Vault 2.0 additive evolution | Safe precision widening (`CON-008` `INT32` / narrow `DECIMAL`) or planned extension points | `erp_orders.order_total` starting at `DECIMAL(10,2)` flagged for lossless widening |

### Making Safe Evolution Explicit (`EVO-01..08`)

Equally important as surfacing risks is confirming what *will not* break. Every constraints report computes `evo_guarantees` across the live `EVO-01..08` catalog—mapping specific deployed Hubs, Satellites, PITs, and Mart views onto the exact additive extension path they already support (`EVO-01` attaching new source Satellites, `EVO-02` linking alternate keys via `sal_*`, `EVO-05` isolating PII in `sat_*_pii`, `EVO-06` companion extension epochs `sat_*_ext_v2`, `EVO-07` rebuilding PIT/Bridge indices, `EVO-08` additive Z4 mart projection). If a team sees `EVO-02` mapped cleanly onto `hub_issuer`, they stop worrying that adding European LEIs later will invalidate Wave-1 US CUSIPs.

---

## 2. Scale-Invariant 6-Pillar Model Quality Scoring (`src/opendv/scoring/`)

A naive defect counter breaks immediately as schemas grow: a 5-table prototype with `3` high-severity flaws looks healthier than a 120-table enterprise warehouse with `6` minor cleanup warnings. Open-DV's scoring engine measures structural health across **six weighted pillars** [\[2\]](#note-2-six-pillar-math-coverage-and-simulation):

$$\text{Score}_{\text{overall}} = \frac{\sum_{p \in \text{Active}} w_p \cdot S_p}{\sum_{p \in \text{Active}} w_p}, \qquad S_{\text{entity}, p} = \max\Big(0,\ 100 - \sum_{d \in \text{ActiveDedup}(e, p)} \text{weight}(\text{sev}(d))\Big)$$

Two mathematical properties keep scores fair across both 5-table pilots and 100+ entity enterprise vaults:

1. **Root-Cause Deduplication Within `(entity, defect_family)`:** If both `V6b` and the deterministic constraints scanner flag the same `FAT_OR_MIXED_VELOCITY_SAT` smell on `sat_customer_crm`, the engine merges them into one deduction carrying the highest severity instead of double-counting overlapping linters. Deductions follow fixed weights: **`Blocker = -25`**, **`High = -15`**, **`Medium = -8`**, **`Low = -3`**, **`Info = 0`**.
2. **Scale-Invariant Entity Aggregation:** Each of Pillars 1–5 evaluates **only entities whose `DvEntityRole` it owns** (`Hub`, `Link`, `Satellite`, `PIT`, `Bridge`, `Ref`, or `Mart`), computing a bounded entity mean so adding clean entities improves coverage stability without masking localized failures (which stay sorted worst-first in entity drilldowns).

| Pillar | Weight | Owned Roles / Scope | What It Protects for Non-Modelers & Platform Teams |
| :--- | :---: | :--- | :--- |
| **1. Structural Purity** | **25%** | All Z2–Z4 & Z0 `ref` roles | Clean separation of business IDs (Hubs), relationships (Links), and descriptions (Satellites) so joins stay predictable |
| **2. Evolution** | **25%** | `hub`, `link`, `t_link`, `sal`, `sat`, `sat_ext` | Durable keys and non-breaking patterns that let future feeds plug in without rebuilding history |
| **3. Auditability** | **15%** | `sat`, `sat_ext`, `sat_ai`, `mas`, `esat`, `sat_pii`, `ref` | Full historical lineage, `rec_src` tags, and load timestamps for compliance audits and reproducing past figures |
| **4. Volatility & Privacy** | **15%** | `sat`, `sat_ext`, `mas`, `sat_pii` | Separating fast-changing metrics and sensitive PII fields (`sat_*_pii`) from slow core records to control churn & GDPR/CCPA masking |
| **5. Temporal & Query** | **10%** | `hub`, `link`, `sat`, `esat`, `pit`, `bridge`, `mart_view` | Accurate point-in-time ("as-of") history and PIT query acceleration without heavy join fan-outs |
| **6. Verification** | **10%** | Vault-wide composite (`70%` symbolic + `20%` V6 DuckDB + `10%` V8 Horizon) | Proof that the generated SQL runs cleanly on real/synthetic data rather than looking clean only on paper |

### Calibration Guardrails, Transparent Governance & `PatchSimulator`

Raw weighted averages can still mislead if an unwaived structural blocker lurks inside a large schema, or if three verification inputs never ran. The calibration layer enforces three strict safeguards:

- **Blocker Score Cap (`BLOCKER_CAP = 74.0`):** Any **unwaived** `BLOCKER` across Symbolic Gates `V1–V6` deterministically caps `overall_score` at **`74.0`** (preventing a `Grade A` or `B` headline score when a hard invariant is violated).
- **Weighted `InputCoverage` Grade Gating:** Coverage weights five evidence streams—`profiles` (`30%`), `ontology` (`30%`), `symbolic_verifier` (`25%`), `v6_prover` (`10%`), and `v8_horizon` (`5%`). Grades map `A >= 90`, `B >= 80`, `C >= 70`, `D >= 60`, `F < 60`, but drop to **`PROVISIONAL_*`** whenever `coverage < 80%` (capping `A` down to `PROVISIONAL_B`) and **`INCOMPLETE`** below `50%` so partial `--ir`-only evaluations are never confused with full DuckDB-proven runs.
- **`WAIVED` vs. Entity-Scoped `ACCEPTED` + `Compare Raw`:** Steward-justified waivers (`WAIVED`) and Horizon-accepted trade-offs (`ACCEPTED`) remove active deductions while incrementing explicit governance badges—and toggling **Compare Raw** exposes `raw_score_before_waivers` at all times so teams see how much score came from underlying design vs. accepted exceptions. Every report also clusters related fixes by `root_target` (`remediation_clusters`) with exact `recoverable_points`, and **`PatchSimulator`** (`opendv score simulate`) clones `DraftVaultIR` in memory, applies candidate Bucket-A codemods through `L1` and `V1–V6b`, and proves the exact before/after score delta before touching project state.

---

## 3. Where LLMs Add Signal Without Breaking Determinism (Horizon V8 & Pre-Seal Brief)

Deterministic Python rules excel at structural topology, data types, and arithmetic scoring. Where an LLM genuinely helps—and where naive implementations fail—is **domain foresight** ("do business notes mention multi-currency split shipments later?") and **translating technical diagnostics into plain-English executive summaries** for non-modelers. Open-DV isolates LLM involvement into two strictly bounded tiers [\[3\]](#note-3-horizon-v8-anchor-validation-and-ratification) [\[4\]](#note-4-opt-in-pre-seal-brief-firewall-and-sqlite-v5-cache):

![Horizon V8 Anchored Promotion and Cached Opt-In Pre-Seal Brief](/images/blog/vault-lock-in-constraints-and-scoring/horizon-v8-and-preseal-brief.svg "Tier-A Horizon V8 semantic promotion validated against IR, citation, and ontology anchors before surfacing in Constraints, paired with Tier-B opt-in Pre-Seal Brief behind PII egress checks and a 32-row SQLite v5 LRU cache.")

### Tier A: Horizon `V8` Anchored Promotion & Entity-Scoped Ratification

In [Part 3 of Agentic Modeling](/blog/agentic-modeling-critics-and-evolution/), `@dv-horizon-critic` (`V8`) focused on deterministic safe widening (`Bucket A`) and interactive holds (`Bucket B`). Open-DV extends `V8` so semantic risks discovered in unstructured policy documents can also **promote cleanly into Stage-3 Constraints**, without allowing hallucinated ghost findings:

1. **Reverse-Trimmed Sub-Budgets & Untrusted Prompt Wrapping:** `horizon.py` allocates bounded prompt budgets (`32k` critic context with `<= 14k` tokens for verbatim quotes), wraps document excerpts inside `<untrusted_document_evidence>` tags, and trims lower-priority sections from the back so the deterministic `VaultIR` and constraints surface are never clipped.
2. **Fail-Closed Anchor Validation (`_v8_anchor.py`):** Every `PromotedConstraintFinding` emitted by `@dv-horizon-critic` must resolve cleanly against at least one real local anchor—an IR `finding_id`/`entity_name`, an exact verified PDF/Markdown quote (`doc_id`, `page_number`, `>= 8` non-whitespace sanitized characters), or an existing `GraphAOntology` concept, relationship, or enumeration URI. Unanchored claims are dropped deterministically (with `promoted_rejected_count` recorded visibly on the verdict), and Bucket-A auto-steers record `steering_score_before` -> `steering_score_after` telemetry from the 6-pillar scorer.
3. **Digest-Matched Freshness & Entity-Scoped Ratification:** Constraints and Score reports embed a `V8HorizonSummary` pinned to the exact Vault IR digest (`AVAILABLE`, `STALE`, `NOT_RUN`, `EXPIRED_RUNTIME`, or `LOCKED_SEALED`) so rebuilding the schema never displays stale AI advice. In **Lock-In & Constraints**, stewards can click **Ratify Accepted Trade-Off** (`POST /api/v1/projects/{project_id}/vault/horizon/ratify`) to persist an entity-scoped `HorizonAssumptionSpec` (`entity_names`, `brk_code`, `notes`)—transitioning matching findings transparently to `ACCEPTED (entity_scoped)`.

### Tier B: Opt-In Plain-English Pre-Seal Executive Brief (`dv-preseal-brief`)

Instead of calling an LLM automatically on every page load or burning tokens when deterministic numbers are enough, Open-DV keeps executive narration **100% opt-in**:

- **Strict Egress Privacy Firewall:** `_pre_seal_brief.py` builds a compact `24k`-token / `90s`-budgeted payload combining the Model Score, top Lock-In Constraints, Horizon summary, and compacted `Graph A` ontology—and runs `detect_pii_in_value(exempt_high_entropy=True)` + `ensure_no_redacted_placeholder()` *before* `anonymize_critic_payload()` so raw PII or malformed redactions fail closed (`400`) before touching any provider SDK.
- **SQLite v5 32-Row LRU Cache vs. Stateless Bypass:** In managed `--project` mode, briefs cache inside `.runtime/runtime.sqlite` (`pre_seal_brief_cache`, `RUNTIME_USER_VERSION = 5`) keyed over `(project_id, wave_id, ir_sha256, ont_sha256, horizon_sha256, provider, model_id, prompt_version)` (`cache_status`: `"miss"` -> `"hit"`). In stateless `--ir` CLI mode, briefs run with `cache_status: "bypass"`, verifying workspace overrides cleanly before honoring custom model settings.

---

## 4. Four Consistent Surfaces: Workbench, Dual-Mode CLI, MCP & Skills

Every analysis capability runs through the identical Layer-2 / Layer-4 codepaths across all four Open-DV interfaces:

- **Stage 3 Web Workbench:** Two dedicated tabs—**Model Score** (`Overall / 100`, Grade, Input Coverage pills, opt-in **Pre-Seal Executive Brief**, 6-pillar breakdown, worst-first Entity table linking directly into `?tab=model&focus_entity=...`, and Root-Cause Remediation Clusters) and **Lock-In & Constraints** (`Risks` vs. `Commitments`, blast radius filters, `EVO-01..08` guarantees table, anchored `V8` AI Advisories, and **Ratify Accepted Trade-Off**)—now include **plain-English hover tooltips (`?`) and expandable explainers** (`VaultScoreHowItWorks` and per-pillar *"Why this matters & how it's scored"*) so non-modelers immediately understand what every number means without leaving the screen.
- **Dual-Mode CLI (`opendv constraints` & `opendv score`):** Works both statelessly from any `CertifiedVaultIR` JSON (`--ir`) and against managed projects (`--project`):

```bash
# Inspect constraint rule catalog & scoring rubric offline
uv run opendv constraints spec
uv run opendv score spec

# Analyze any standalone Vault IR JSON (zero .opendv/ workspace required)
uv run opendv --json constraints analyze --ir ./certified_vault_ir.json --kind RISK
uv run opendv --json score evaluate --ir ./certified_vault_ir.json --min-score 80

# Simulate Bucket-A fixes in memory, or generate an opt-in Pre-Seal Brief
uv run opendv score simulate --draft-ir ./draft_ir.json --patches ./patches.json
uv run opendv score brief --project my-vault-proj
```

- **`stdio` MCP Profile & Agent Skills:** Coding assistants connect via `uv run opendv mcp serve --profile analysis` exposing `vault_constraints`, `vault_score`, `vault_simulate`, and `vault_brief` (within Open-DV's `44`-tool unified MCP server), paired with two dedicated bundled Agent Skills—`opendv-constraints` and `opendv-scoring`—accessible via `opendv skills list` and `opendv skills export`.

Explore the formal component specs in [Open-DV Architecture](/blog/architecture/), trace the upstream multi-layer anti-pattern rules in [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/), or read the complete specification in the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/).

---

## Implementation Notes & Source References

> [!NOTE]
> Exact Layer-1/Layer-2 module paths, SQLite v5 cache schema, REST routes, and `V8` / Brief worker boundaries on `main` are mapped below.

#### Note 1: Constraints Engine and EVO Catalog
- **Models & Engine:** Layer-1 DTOs live in [`src/opendv/models/constraints.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/constraints.py) (`ConstraintFinding`, `EvoGuaranteeItem`, `V8HorizonSummary`, `ConstraintsReport`) and [`src/opendv/models/diagnostics.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/diagnostics.py) (`BlastRadiusTier`, `PromotedConstraintFinding`). Deterministic evaluation spans [`src/opendv/constraints/engine.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/engine.py), [`_catalog.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/_catalog.py), [`hub_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/hub_rules.py), [`link_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/link_rules.py), [`sat_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/sat_rules.py), [`type_rules.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/type_rules.py) (`is_narrow_numeric_type()` checking `INT32` or `DecimalType.precision < 18`), [`evo_guarantees.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/evo_guarantees.py) (`EVO-01..08`), [`horizon_v8.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/horizon_v8.py), and [`surface.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/constraints/surface.py) (`scan_fragility_surface()`).
- Zero peer-import isolation (`constraints` imports only `models`, `stdlib`, and Pydantic) is enforced in CI by [`tests/architecture/test_import_contracts.py`](https://github.com/nogoo9/open-dv/blob/main/tests/architecture/test_import_contracts.py).

#### Note 2: Six Pillar Math, Coverage and Simulation
- **Scoring Modules:** Implemented in [`src/opendv/models/scoring.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/scoring.py) and [`src/opendv/scoring/`](https://github.com/nogoo9/open-dv/tree/main/src/opendv/scoring) (`_role_maps.py`, `pillars.py`, `verification_pillar.py`, `calibration.py`, `remediation.py`, `engine.py`): `PILLAR_WEIGHTS` (`0.25 / 0.25 / 0.15 / 0.15 / 0.10 / 0.10`), `SEVERITY_WEIGHTS` (`25 / 15 / 8 / 3 / 0`), `BLOCKER_CAP = 74.0`, `COVERAGE_WEIGHTS` (`0.30 / 0.30 / 0.25 / 0.10 / 0.05` across `profiles`, `ontology`, `symbolic_verifier`, `v6_prover`, `v8_horizon`), `_FULL_COVERAGE_MIN = 0.80`, and `_PROVISIONAL_COVERAGE_MIN = 0.50`.
- **In-Memory What-If Simulator:** [`src/opendv/modeling/patch_simulator.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/patch_simulator.py) runs shared `verify_bucket_a_codemods()` from [`horizon.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/horizon.py) against a deep-copied `DraftVaultIR` to calculate `score_before`, `score_after`, `delta_overall`, and regression checks without mutating workspace state.

#### Note 3: Horizon V8 Anchor Validation and Ratification
- **V8 Context, Anchors & Ratification:** [`src/opendv/modeling/_v8_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_helpers.py) manages V8 sub-budgets and reverse trimming; [`_v8_anchor.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_v8_anchor.py) validates sanitized quotes (`>= 8` non-whitespace chars), IR findings, and ontology URIs before promoting items into `V8HorizonSummary.promoted_constraints`; [`horizon.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/horizon.py) records `HorizonOutcome.steering_score_before` and `steering_score_after`; and [`src/opendv/service/workflows/_vault_revisions.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_vault_revisions.py) implements `ratify_horizon_assumption()` behind `400` / `409 WAVE_SEALED` / `409 PROJECT_JOB_ACTIVE` guards (`POST /api/v1/projects/{project_id}/vault/horizon/ratify`).

#### Note 4: Opt In Pre Seal Brief Firewall and SQLite v5 Cache
- **Pack & Orchestration:** [`src/opendv/agents/packs/dv-preseal-brief/SKILL.md`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/agents/packs/dv-preseal-brief/SKILL.md) defines the `STANDARD_WORKER` Step-6 brief prompt (`PRESEAL_BRIEF_BUDGET` `24k` tokens / `90s` in [`agents/ports.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/agents/ports.py)); [`src/opendv/service/_pre_seal_brief.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/_pre_seal_brief.py) orchestrates lock snapshots, per-loop `asyncio.Semaphore(2)`, PII egress checks before `anonymize_critic_payload()`, and stateless `--ir` workspace override trust checks + OS keyring secret resolution (`POST /api/v1/projects/{project_id}/vault/score/brief`).
- **SQLite Cache & UI:** [`src/opendv/project/stores/_sqlite_ddl.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/project/stores/_sqlite_ddl.py) (`RUNTIME_USER_VERSION = 5`) and [`runtime_sqlite.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/project/stores/runtime_sqlite.py) maintain the 32-row LRU `pre_seal_brief_cache` table; React Workbench views live in [`web/src/components/VaultScoreTab.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultScoreTab.tsx), [`VaultScoreGuide.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultScoreGuide.tsx), [`VaultPreSealBriefPanel.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultPreSealBriefPanel.tsx), [`VaultConstraintsTab.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultConstraintsTab.tsx), and [`VaultHorizonAdvisoriesPanel.tsx`](https://github.com/nogoo9/open-dv/blob/main/web/src/components/VaultHorizonAdvisoriesPanel.tsx).
