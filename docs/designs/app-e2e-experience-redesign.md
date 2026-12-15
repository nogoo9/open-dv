# Open-DV App E2E Experience Redesign

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-12-04

--------------------------------------------------------------------------------

## Overview

Open-DV V2 provides a backend engine (`src/opendv/`) covering structured and unstructured source ingestion, **FIBO** (Financial Industry Business Ontology) Pack v2 and arbitrary-domain ontology grounding, 3-Loop **CEGAR** (Counterexample-Guided Abstraction Refinement) Data Vault 2.0 synthesis, deterministic `:memory:` DuckDB verification, `V8` Horizon Critique, multi-wave `OPEN -> SEALED` state management, and deterministic 11-target SQL/dbt/Iceberg/Parquet compilation.

This design specifies a redesign of the local Web Workbench (`web/`) paired with nine additive backend visibility endpoints (with full `opendv` CLI parity), optional pagination on Stage 1 source indexing, and targeted fixes to existing endpoints. It enables software and data engineers who know SQL, tables, and data pipelines—without formal Data Vault 2.0 training—to trace lineage, inspect rule outcomes, and evolve schemas across release waves.

Existing core synthesis, grounding, parsing, durable `ProjectStore`, and 11-target emitter pipelines remain unchanged. Backend additions are limited to Layer-1 visibility DTOs (`models/`), Layer-2 read-only scoped DDL & `:memory:` sample-proving helpers (`storage/`) plus volatile `.runtime/runtime.sqlite` cache tables (`project/`), Layer-4 service read models and explainers (`service/`), and Layer-5 REST/CLI adapters (`api/`, `cli/`). The external public GitHub Pages marketing site (`apps/opendv-website/`) is tracked separately in Track 2, while an offline built-in `/guide` (Introduction and Technical Whitepaper, single-sourced from `docs/guide/`) is included in Track 1.

--------------------------------------------------------------------------------

## The Problem

A software or data engineer using the current `:8420` Web Workbench hits six structural usability barriers that block comprehension, trust, and ongoing maintenance:

1. **Fragmented 7-Step Funnel and Detached Inspection:** A single modeling task is split across seven sequential pages (`Step 1` through `Step 7`) plus a detached `DV Schema Explorer` topbar tab. Tightly coupled tasks—attaching a source and previewing its columns, running ontology discovery and editing concepts, synthesizing a vault and inspecting its entities—force constant tab-hopping.
2. **Broken Day-1 Onboarding and Hidden Capabilities:** `Step 1` hardcodes financial namespace presets and `domain_mode="fibo"`, hiding already-built backend support for custom glossaries (`glossary`), non-financial cold start (`arbitrary`), catalog comments, and sidecar data dictionaries. AI harness setup lives only inside `/settings`, so new users do not know what to configure until Step 4 fails with `422 AGENT_NOT_CONFIGURED`. Hand-written business context is split across two disconnected inputs (`domain_note` in Step 2 vs. `business_context_hints` in project settings): while `settings_svc.py` already enforces the `1,500`-token ceiling on `business_context_hints`, it omits eager PII/redaction validation (which fails later in Step 6), and Step 4 ontology discovery ignores `business_context_hints`.
3. **Opaque AI Runs and Missing Phase-A Glossary Controls:** During discovery and vault synthesis, the UI exposes raw JSON event frames (`AgentIoDrawer`, `ArchitectObservatory`) and internal phrases (*"Brokered evidence scouts, Clarification Holds, and 4-path grounding"*). Engineers cannot see what the agent is reading, why it paused, or what happens next. In `arbitrary` mode, there is no HTTP `GET` endpoint to load a staged draft glossary or its SHA-256 hash, and `Step4Discovery` fails to render an inline draft-glossary editor when Step 4 pauses on `question_id="glossary_approval"`.
4. **No Clear Explanation of Data Vault 2.0 Output or Quality:** When 3 ordinary source tables expand into 18 Data Vault tables (`stg_*`, `hub_*`, `lnk_*`, `sat_*`, `sat_*_pii`, `sal_*`, `pit_*`, `vw_*`), engineers cannot trace a source column through its business concept to its resulting entities, see why the split occurred, or see which `vw_*` views to query in BI/SQL. Additionally, `POST /vault/verify` strips passing checks and runs a 30-second synchronous DuckDB pass, hiding which rules passed, were waived, or were skipped—and `DV Schema Explorer` dumps raw JSON for physical intermediate representation (**IR**) and evolution locks.
5. **Unclear Future-Proofing and Missing Pre-Export Sample Proof:** Engineers cannot answer *"what future data shape will break this model?"* without running a frontier-LLM `V8` critique (`~15k–40k` tokens, open-wave only, stored only in volatile `.runtime/runtime.sqlite`). Nor can they inspect how sample rows flow into Hubs, Links, Satellites, masked PII tables, Dual Zero Keys (`-1`/`-2`), and Ghost records (`1900-01-01`) without first leaving Step 6 to compile and materialize full unmasked tables on disk in Step 7.
6. **Poor Day-2 Maintenance Experience and Stale-State Blindness:** Returning to an existing or sealed project lands back on `Step 1` alongside the "Initialize New Project" form. Users lack a clear view of Wave (Schema Release) locks, source drift, or how to onboard new tables and concept updates into Wave 2. Client-side staleness tracking (`activeStep6OntologyRevId`) also resets to `null` on browser refresh, silently displaying Wave-1 vault views as if they reflected uncommitted Wave-2 edits.

--------------------------------------------------------------------------------

## Goals

1. **Coherent Workspace Navigation & Day-2 Hub:** Replace the 7-step horizontal wizard and detached `DV Schema Explorer` tab with a Projects Landing (`/`), Day-2 Project Hub (`/projects/:id`), 4 lifecycle stages (`Setup & Data`, `Business Concepts`, `Vault Model & Proof`, `Compile & Export`), built-in `/guide`, and deterministic legacy redirects from `/projects/:id/step/1..7`, `/projects/:id/explorer`, and `/step/*`. Simplify the topbar to **Brand + Project Switcher | `Workspace` · `Runs` · `Guide` | `AI Ready` pill · `Export / Import` · `Settings` icon**.
2. **Self-Explanatory Day-1 Onboarding:**
   - Surface an inline AI engine check (status, keyring binding, CLI login command, live test, and offline capability note) inside Stage 1 while isolating machine-global preferences in `/settings?tab=provider|secrets|mcp`.
   - Expose all 3 domain modes (`fibo`, `glossary`, `arbitrary`) with plain-English labels alongside `include_catalog_comments` and `sidecar_paths`.
   - Unify Stage 1 short-form context into a single `business_context_hints` input validated eagerly (`<= 1,500` tokens + PII check) and propagated to both Stage 2 discovery and Stage 3 synthesis (retiring inline `domain_note` in favor of uploaded `.md`/`.txt`/`.pdf`/`.docx` attachments).
3. **Transparent Run Progress & Complete Concept Governance:** Provide a deterministic, zero-LLM live milestone narration feed during Stage 2 and Stage 3 runs (never evicted by high-frequency token deltas, with 1-click drilldown to `(run_id, seq)` in `Runs`), support full Phase-A `arbitrary` glossary review (`GET /ontology/glossary` + `approve/reject/confirm` via `POST .../ontology/glossary/{approve,reject,confirm}`, with async Phase-B resume on approve), frame every Hold/Waiver decision around explicit consequences, and replace dual `OCC`/`draftChannel` staging with one visible **"N unsaved edits — Validate & Save"** bar (making per-concept YAML inspection read-only).
4. **Unified Source-to-Vault Lineage & Plain-English Comprehension:** Deliver server-computed 3-hop `Source -> Business Concept -> DV 2.0 Entity` (table or view) lineage (`GET /vault/lineage` + `opendv vault lineage`) rendered as a focused neighborhood canvas (`<= 60` visible nodes per layout pass) paired with a WCAG-accessible tabular view, highlighting **Ready-to-Query Views (`vw_*`)** first and extending existing [`GuidedUxTranslator`](../../src/opendv/service/guided_translator.py) (`_guided_cards.py` / `_guided_errors.py`) explanations referencing the user's own tables and columns.
5. **Three Concrete Verification & Future-Proofing Proofs in Stage 3 (`Vault Model & Proof`):**
   - **Rule & Anti-Pattern Scorecard (`GET /vault/scorecard` + `opendv vault scorecard`):** Evaluates symbolic checks (`V1–V5` structural/evolution gates and `V6b`: `ONT-AP-001..005`, `DV-AP-001..010, 012`) deterministically against durable `CertifiedVaultIR` + `GraphAOntology` + live `VAULT_WAIVER` records (`project.sqlite`), pairs them with persisted `V6` DuckDB dynamic checks (`DV-DYN-001..015` and Batch-3 `hash_diff` churn probe `DV-AP-011`) from wave-matched `runtime.sqlite` state (`SKIPPED` with a 1-click **Re-Verify (`V6`)** CTA when absent after `.opendv.zip` import), and never fabricates passes or triggers 30s DuckDB passes on page load.
   - **Two-Tier Constraint & Limit Fragility Analysis (`GET /vault/fragility` + `opendv vault fragility`):** Tier A (default, zero LLM tokens, synchronous over active metadata, open and sealed waves, survives `.opendv.zip`) logically infers **Constraint -> Limit -> Business-Specific Breaking Data Shape -> Impact -> Fix** strictly anchored to `CertifiedVaultIR` + `GraphAOntology` + `SourceProfile` + `scan_fragility_surface()` + `EvolutionLockSpec` alongside `EVO-01..08` zero-refactor guarantees; Tier B keeps `V8` Horizon Critic strictly opt-in behind a budget-labeled button on open waves.
   - **Bounded, Cached, PII-Masked Sample-Row Proof (`POST /vault/sample-proof` + `opendv vault sample-proof`):** Reuses shared `DuckDbProverAdapter` helpers in `:memory:` DuckDB (`<= 20` tables in a dependency-closed neighborhood, `<= 15` rows/table, cached in volatile `runtime.sqlite` via `SqliteRuntimeStore`) to trace source rows into staging hashes, Hubs, Links, Satellites, `<MASKED_PII>` PII satellites and views, inline-annotated Zero/Ghost rows, and `vw_*` views with paired `REAL_SAMPLE` (`"Real Sample Rows"`) vs. `SYNTHETIC_EDGE` (`"Synthetic Schema Preview (attach local sources to prove real rows)"`) badges.
6. **Reload-Safe Freshness & Day-2 Multi-Wave Continuity:** Compute and return server-side `FreshnessEnvelope` metadata (derived from canonical `build_input_provenance()`) on `VaultStatusResp` and visibility read models so hard refreshes never hide stale proofs or sealed-wave IR fallbacks. When an open wave becomes stale, display the previous scorecard and cached sample-row proof read-only under a persistent stale banner with a 1-click **"Rebuild Vault"** button, and present sealed waves as **Schema Releases** with clear Wave N+1 branching CTAs.
7. **10k-Table Scale, Architecture & Accessibility Preservation:** Paginate Stage 1 (`GET /evidence/tables/index`), Stage 2 (`GET /ontology/concepts` across committed concepts and `?layer=staged` candidates), and Stage 3 (`GET /vault/{entities,lineage,scorecard,fragility}`) server-side (`limit <= 200`, default `50`) via stateless `json.loads` summary projection; remove eager full `getOntologyBundle()` / `getVaultIr()` downloads from shell hydration; keep scoped single-entity DDL under Layer-2 `storage/sql_compiler/entity_ddl.py`; and preserve strict 5-layer DAG imports, `< 5,000`-token module caps (`D16`), native `<dialog>.showModal()` (retiring `window.confirm`), WCAG 2.1 AA, and `< 768px` single-column stacking with zero horizontal overflow (`D26`).
8. **Built-in Open-DV Introduction & Technical Whitepaper (`/guide`):** Provide an offline, zero-API-data-endpoint `/guide?tab=intro|whitepaper` reader reachable from Projects Landing (`/`), the topbar **Guide** button, and contextual stage links, backed by build-time JSON compiled from single-sourced Markdown (`docs/guide/introduction.md`, `docs/guide/technical-whitepaper.md`) shared with Track 2 (`apps/opendv-website/`), sticky ToC navigation, and inline WCAG-AA SVG architecture diagrams.

--------------------------------------------------------------------------------

## Non-Goals

1. **Rewriting Core Pipeline Logic:** Core synthesis (`modeling/`), grounding (`grounding/`), parsing (`parsing/`), durable `ProjectStore` (`project.sqlite` / `ArtifactKind`), and 11-target exporter (`storage/emitters/`) pipelines are not rewritten. Additions are bounded to Layer-1 DTOs, Layer-2 `entity_ddl.py` & `sample_proof.py` helpers, volatile `runtime.sqlite` cache tables (`RuntimeCoordinationStore`), Layer-4 service read models, and Layer-5 routes/CLI parity.
2. **External Public Marketing Site (`apps/opendv-website/`):** Deferred to Track 2 (the in-app `/guide` Introduction and Technical Whitepaper is included in Track 1 and shares `docs/guide/{introduction,technical-whitepaper}.md` as single-sourced prose for Track 2).
3. **Preserving Legacy 7-Step UI Layouts:** The product is pre-launch; only client-side URL redirects from `/projects/:id/step/1..7`, `/projects/:id/explorer`, and `/step/*` are retained, not the 7-step stepper UI.
4. **LLM-Generated Narration, Ungrounded Speculative Breakages, or Unmasked Stage-3 PII:** Never call an LLM solely to narrate deterministic runs or checks; never emit Tier-A fragility claims without an explicit IR/Graph A constraint anchor; never return raw unmasked PII in Stage 3 sample-row proofs or error strings.
5. **Custom Synthetic Schema Sandbox Editor:** Users do not hand-author arbitrary future schemas inside a sandbox; structural fragility is inferred from the current IR/Graph A/locks, and real new schemas are tested through Wave N+1 ingestion.
6. **20 Static AI-Rendered PNG Mockups:** Visual design alignment uses a clickable HTML/CSS prototype built with `DESIGN.md` tokens (kept in external conversation scratch space during drafting, with optional screenshots captured after approval).

--------------------------------------------------------------------------------

## Open Questions

None currently open. (Stage 1 context unification, volatile `runtime.sqlite` sample-proof caching, stale-wave read-only behavior, full 10k-table pagination scope, and keeping built-in `/guide` in Track 1 are resolved and integrated below.)

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### CUJ 1: Day-1 Bootstrap in a Non-Financial Domain (Arbitrary Cold Start + Inline AI Setup)

*   **Given**: A software engineer launches Open-DV locally (`http://127.0.0.1:8420`) with no prior projects and no API key configured yet. They have a local SQLite database (`ecommerce.db`), a product spec PDF, and two paragraphs of hand-written business rules.
*   **When**:
    1. They create a new project and land on Stage 1 (`Setup & Data`).
    2. The inline **AI Engine Check** shows `Needs API Key` (while noting offline profiling/scorecard/export work without a key); they select `Claude API`, paste their key into OS Keyring inline, click **Test Connection**, and see status change to `Connected` and collapse to an `AI Ready` badge.
    3. They pick **"Infer from my tables only"** (`arbitrary`), paste their short business context (seeing a live `1,500`-token counter and passing eager PII validation), attach `ecommerce.db` (enabling catalog comments) and the spec PDF, preview paginated tables/pages inline, and approve document scan scope.
    4. They advance to Stage 2 (`Business Concepts`) and start discovery; the live milestone narrator shows factual progress until discovery pauses at Phase-A draft glossary review (`HOLD_CHECKPOINTED`, `question_id="glossary_approval"`).
    5. They review and edit two domain terms in the loaded draft glossary (`GET /ontology/glossary`), approve it with `If-Match` / `expected_draft_sha256`, watch Phase B finish, review concepts/keys (plus `Extracted Evidence`), and click **"Validate & Save"** on the persistent unsaved-edits bar.
*   **Then**: The project commits `GraphAOntology` (`rev_id` recorded) without leaving Stages 1–2 for `/settings` or inspecting raw JSON; Phase-A glossary holds resolve smoothly; and Stage 3 (`Vault Model & Proof`) unlocks with a clear next-step action.

### CUJ 2: Day-1 Financial Domain Bootstrap with FIBO Pack v2 & Clarification Hold

*   **Given**: A data engineer creates a project for an asset-management warehouse using `oms.duckdb` and a trade-settlement DOCX, selecting **"Finance standard (FIBO)"** (`fibo`) in Stage 1 with an already-ready `Antigravity CLI` (`agy`) AI harness.
*   **When**:
    1. They run Stage 2 (`Business Concepts`) discovery; the milestone narrator reports structured FIBO grounding progress (`"Matched 34 of 38 columns against FIBO; 2 ambiguous keys need your decision"`).
    2. Discovery pauses on a clarification hold for `portfolio_code` vs. `internal_acct_id`.
    3. The Hold card shows: (a) what was found with sample values, (b) why the business key choice matters in DV 2.0, (c) what happens if they pick Option A vs. Option B (explaining that the key stays editable during open Wave 1 and freezes permanently upon Stage 4 Release Seal), and (d) what runs next.
    4. They pick `portfolio_code`, resume discovery, inspect the FIBO-grounded concepts, and commit the ontology snapshot.
*   **Then**: The committed ontology records verified FIBO bindings and the steward's key decision, and every narrated milestone links directly to its exact `(run_id, seq)` entry in `Runs` for optional raw trace inspection.

### CUJ 3: Inspecting, Verifying & Stress-Testing the Generated Data Vault 2.0 Model

*   **Given**: A project has a committed `GraphAOntology` and finishes Stage 3 (`Vault Model & Proof`) synthesis (`Balanced` policy) turning 4 source tables into 18 DV 2.0 objects (`hub_*`, `lnk_*`, `sat_*`, `sat_*_pii`, `vw_*`).
*   **When**:
    1. The engineer opens Stage 3's **Model, Zones & Lineage** lens (`GET /vault/entities` + `GET /vault/lineage`): Ready-to-Query views (`vw_*`) are highlighted first, and clicking `orders.customer_email` spotlights its 3-hop path (`orders.customer_email -> Customer -> sat_customer_pii & vw_customer_current`) with a contextual drawer explaining *why* PII was split out and how to `SELECT` from `vw_customer_current`.
    2. They open the **Rule Scorecard** lens (`GET /vault/scorecard`) and inspect every implemented rule (`V1–V5`, `V6` `DV-DYN-001..015`, `V6b` `ONT-AP-001..005` and `DV-AP-001..012`) with explicit `PASS`, `WAIVED`, `ADVISORY`, `FAIL`, and `SKIPPED` counts—loaded from persisted verifier state and live durable rule evaluation without re-running DuckDB.
    3. They open the **Constraint & Limit Fragility** lens (`GET /vault/fragility`): Tier A synchronously lists schema/ontology-anchored breakages in business terms (e.g., *"Single-active `sat_client_profile` breaks if one `Client` holds two active addresses simultaneously -> convert to `mas_*`"*) alongside guaranteed zero-refactor absorptions (`EVO-01..08`). They optionally click **Run Deep Domain Review (`V8`)** (seeing token budget upfront) to surface domain-semantic blind spots.
    4. They open the **Sample-Row Proof** lens (`POST /vault/sample-proof`), click row #2 of `oms.trades`, and see the exact derived rows in `hub_trade`, `lnk_trade_portfolio`, `sat_trade_details`, `<MASKED_PII>` in `sat_client_pii` and `vw_*`, annotated `-1`/`-2` Zero Keys and `1900-01-01` Ghost rows, and the reconstructed `vw_trade_current` output—executed once in bounded `:memory:` DuckDB and cached in volatile `runtime.sqlite` for that IR digest.
*   **Then**: Without prior DV 2.0 training or leaving Stage 3, the engineer verifies that the generated schema works on masked sample rows, understands every check and limit, and knows which views to query.

### CUJ 4: Compiling Target SQL, Materializing Local DuckDB & Sealing Schema Release 1

*   **Given**: Stage 3 verification passes with zero unwaived blockers on `wave-1`.
*   **When**:
    1. The engineer advances to Stage 4 (`Compile & Export`), selects `Snowflake` (or `dbt (automate_dv)` with a target `dbt_sql_dialect` passed directly on `StorageCompileReq`) from the grouped target catalog (*Cloud Warehouses* / *Local & Analytical DBs* / *Lakehouse Formats* / *dbt Project*), inspects the compiled DDL/DML tabs, and downloads the SQL bundle.
    2. They optionally click **Load into Local DuckDB** to run ad-hoc read-only SQL queries locally, then export a portable `.opendv.zip` bundle.
    3. They click **Seal Schema Release v1 (`wave-1`)**; a native `<dialog>` explains in plain English that sealing freezes deployed Hub keys and column locks so future waves generate additive-only migrations, and confirms irreversibility.
*   **Then**: `wave-1` transitions to `SEALED` with persisted `EvolutionLockSpec`, and no `window.confirm` browser alert is used.

### CUJ 5: Day-2 Evolution — Onboarding New Sources & Expanding Business Concepts in Wave 2

*   **Given**: Two weeks later, the engineer reopens the sealed `wave-1` project at `http://127.0.0.1:8420/projects/<id>` to onboard a new `crm_accounts.csv` feed and expand the `Client` business concept.
*   **When**:
    1. Instead of landing on a "Create New Project" form, they land on the **Day-2 Project Hub**, seeing `Schema Release v1 (Sealed)`, active locks, freshness across all 4 stages, and direct action cards (**Add Data Sources**, **Update Business Concepts**, **Inspect Model & Proof**, **Export SQL**).
    2. They click **Add Data Sources**, attach `crm_accounts.csv`, and see `wave-2 (Draft)` open automatically before any mutation executes (avoiding `409 WAVE_SEALED` errors), while `wave-1` sources show `Locked in Release v1` badges with plain-English tooltips.
    3. They run incremental Stage 2 discovery and update the `Client` concept, re-synthesize in Stage 3 (verifying Wave 1 Hub keys stayed locked and new attributes landed in an additive `sat_client_ext_v2` extension satellite), and export `03_migration.sql` in Stage 4.
*   **Then**: Wave 2 ships additive-only migration DDL with zero breaking changes to Wave 1 tables.

### CUJ 6: Reload Staleness, Imported Bundle & CLI Parity Verification

*   **Given**: An engineer either (a) edits a concept on an open wave and refreshes the browser (`F5`), or (b) imports a teammate's `.opendv.zip` (`core_project_state`) bundle that omits volatile runtime caches and proving samples, or (c) runs headless checks from a terminal/coding agent.
*   **When**:
    1. After browser refresh (or server restart) on an edited open wave, the UI reads server-computed `FreshnessEnvelope.is_stale` and `stale_reasons` from `VaultStatusResp` and displays the previous scorecard and cached `runtime.sqlite` sample-row proof read-only (`STALE_CACHE_MISS` badge if uncached prior to edit) under a persistent stale-model banner with a 1-click **Rebuild Vault** button.
    2. On an imported `.opendv.zip` bundle, Stage 3's **Rule Scorecard** computes deterministic symbolic checks (`V1–V5`, `V6b`) and live `VAULT_WAIVER` records directly from durable `project.sqlite` while marking runtime-only `V6` (`DV-DYN-001..015`) as `SKIPPED` (`RUNTIME_VERIFICATION_NOT_IN_BUNDLE`) with a 1-click **Re-Verify (`V6`)** CTA; **Constraint & Limit Fragility** (Tier A) renders directly from `project.sqlite`; and **Sample-Row Proof** explicitly badges `SYNTHETIC_EDGE` (`"Synthetic Schema Preview (attach local sources to prove real rows)"`) rather than failing without explanation or presenting synthetic rows as real.
    3. From the terminal, the engineer runs `opendv vault scorecard`, `opendv vault fragility`, `opendv vault lineage`, `opendv vault sample-proof`, and `opendv ontology glossary --action show` for the same project.
*   **Then**: Web Workbench and CLI return identical deterministic results, freshness flags, and privacy protections (`<MASKED_PII>`).

--------------------------------------------------------------------------------

## Reference Legend & Terminology Glossary

This concise glossary defines domain, rule, and workflow identifiers used throughout the architecture and implementation plan:

*   **Dual-Graph Architecture:** Strictly separates business intent (**Graph A**: `GraphAOntology` concepts, canonical business keys, relationships, source/document citations) from physical warehouse topology (**Graph B**: `VaultSchemaIR v2.0` / `CertifiedVaultIR` containing zones `Z0–Z4`, hash keys, satellite splits, and PII isolation).
*   **5 Warehouse Zones (`Z0–Z4`):**
    *   `Z0 (Raw Source & Refs)`: Source connectors (`bronze_*`) and shared lookup reference tables (`ref_*`).
    *   `Z1 (Staging & Hash Prep)`: Deterministic hash-key (`*_hk`) and attribute `hash_diff` views (`stg_*`).
    *   `Z2 (Immutable History Vault)`: Hubs (`hub_*` for unique business keys with optional **BKCC** — Business Key Collision Code), Links (`lnk_*` for M:N/transaction associations, `sal_*` Same-As Links for cross-source key resolution), Satellites (`sat_*` append-only descriptive history, `mas_*` Multi-Active Satellites with `child_dependent_keys` for concurrent attributes, `esat_*` Effectivity Satellites tracking relationship validity, and isolated `sat_*_pii` PII Satellites), plus `-1`/`-2` Dual Zero Keys and `1900-01-01` Ghost records for equi-join integrity.
    *   `Z3 (Business & Speed Layer)`: Point-In-Time (`pit_*`) and Bridge tables with optional bitemporal (`applied_dts_col`) tracking.
    *   `Z4 (Ready-to-Query Views)`: Analyst-ready SQL marts (`vw_*`) joining Hubs, Links, and current Satellites (masked or excluding `sat_*_pii` for non-privileged views).
*   **Verification Engine (`3-Loop CEGAR`, Gates `V1–V8`):** Loop 1 runs deterministic structural/DAG/naming checks (`V1–V3`: `DV-STR-*`, `DV-COL-*`), unstructured citation provenance (`V4`: `DV-UNST-APPROVED`), evolution locks (`V5`: `DV-EVO-*`), symbolic anti-pattern lints (`V6b`: `ONT-AP-001..005`, `DV-AP-001..010, 012`), and dynamic `:memory:` DuckDB execution (`V6`: `DV-DYN-001..015` plus Batch-3 technical-column `hash_diff` churn probe `DV-AP-011`). Loop 2 applies bounded AI repair/clarification over counterexamples. Loop 3 invokes semantic critic `V7` and opt-in `V8` Domain Horizon Critic.
*   **Zero-Refactor Evolution Guarantees (`EVO-01..08`):** `EVO-01` additive columns (`sat_*_ext_vN`), `EVO-02` dropped columns (`CAST(NULL)` / freeze `v1`), `EVO-03` source renames (staging alias preserves `hash_diff`), `EVO-04` type widening (`VARCHAR`/`DECIMAL`), `EVO-05` incompatible types (versioned satellite `sat_*_v2`), `EVO-06` split rate-of-change (`_static`/`_volatile`), `EVO-07` PII isolation (`sat_*_pii`), and `EVO-08` split/merged source integration (`bkcc` + `sal_*`).
*   **Grounding Paths & Pre-Commit Staging (`StagedCandidateSpec`):** Phase-A extracts domain terms into draft YAML (via `POST .../ontology/construct`), and Phase-B brokered discovery matches columns/documents along `PATH_A1` (*High Confidence*: direct FIBO/glossary match), `PATH_A2` (*Needs Review*: semantic/LLM-reranked match), `PATH_B1` (*Custom Concept*: new concept inferred from schema/docs), and `PATH_B2` (*Quarantined*: conflicting/low-confidence binding blocked from auto-commit).
*   **Build Policies & `ModelingPreferences`:** Stage 3 offers `Balanced` (checks + bounded AI repair), `Checks Only` (`symbolic_only`, 1 turn + `V1–V6`), `Quick` (`fast`, minimal horizon budget), and `Strict` (`FRONTIER_CRITIC`, empty `disabled_v6b_blocks`). `ModelingPreferences` controls `multi_source_hub_strategy`, `low_cardinality_strategy`, `link_cardinality_strategy`, `esat_on_mutable_links`, `surrogate_key_strategy`, `clarify_mode`, `max_survey_questions`, and `disabled_v6b_blocks`; `real_row_proving` and `proving_sample_rows` (`1..5000`) govern `V6` DuckDB proving, separate from Sample-Row Proof's `max_rows_per_table <= 15`.
*   **11 Export Targets (`STATIC_11_TARGETS`) & `DbtSqlDialect`:** *Cloud Warehouses*: `snowflake`, `bigquery`, `databricks_uc`, `redshift`, `sqlserver_fabric`; *Local & Analytical DBs*: `duckdb_local`, `postgres`, `clickhouse`; *Lakehouse Formats*: `iceberg`, `parquet`; *dbt Project*: `dbt` (`"dbt (automate_dv)"`) supporting 8 `DbtSqlDialect` values (`duckdb`, `databricks`, `snowflake`, `postgres`, `bigquery`, `tsql`, `redshift`, `clickhouse`).
*   **Workspace Concepts & States:** AI harness (`agy`, `claude-cli`, `claude`, `gemini` CLI/SDK runner); `.opendv.zip` `core_project_state` (durable `project.sqlite` + ontology + Vault IR, excluding local binary DBs and proving caches) vs. `full_demo` (bundles sample source snapshots); `sidecar_paths` (YAML/CSV/Markdown data dictionaries); `approved_scan_pages` (explicit user opt-in for scanned PDF image pages before vision/OCR token spend); `proving_samples/*.json` (HMAC-tokenized Stage 1 row samples generated during profiling, cached under `.runtime/`); `certification_status` (`CERTIFIED_FAST`, `CERTIFIED`, or `None` when uncertified/invalidated — displayed as `UNCERTIFIED` in `GuidedReadinessBrief.certification_label`); `Accept Best` (saves best partial `UNCERTIFIED_DRAFT` IR); `EvolutionLockSpec` (immutable Hub key & column lock spec persisted on `SEAL`); and `DirtyFlags` (Zustand slice tracking unsaved Stage 1–3 edits to prompt native `<dialog>` confirmation before navigation).

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. System Architecture, 10k-Table Scale & 5-Layer DAG Alignment

All backend additions follow `open-dv`'s AST-enforced 5-layer downward import DAG (`tests/architecture/test_import_contracts.py`), [`AGENTS.md`](../../AGENTS.md) §5, and `< 5,000` `cl100k_base` token ceiling (`tests/architecture/test_module_token_budget.py`). The closed `36`-`ErrorCode` catalog remains unchanged.

To scale to **10,000+ tables and 2,840+ business concepts** without browser freezes or Web-vs-CLI cold-start divergence:
*   Paginated catalog/visibility endpoints enforce **server-side search, cluster/zone filtering, offset pagination (`limit <= 200`, default `50`), and entity-scoped detail fetches**.
*   List/facet read models (`workflows/_visibility_{ontology,vault}.py`) project summaries directly via stateless `json.loads` dict traversal over committed `project.sqlite` JSON payloads—validating *only* the `<= 50` returned summary DTOs rather than running `CertifiedVaultIR.model_validate()` across 100k+ nested `IRField`s or maintaining a fast-drifting process-local LRU cache.
*   The browser never downloads monolithic `CertifiedVaultIR`, `GraphAOntology`, or full-warehouse DDL blobs (`hydrateProjectShell()` and `refreshStep6PostFinish()` no longer eagerly invoke `getOntologyBundle()` or `getVaultIr()`).
*   Stage 1 (`GET /evidence/tables/index`) and Stage 2 (`Extracted Evidence` via `GET /ontology/concepts?layer=staged`) use the same server-side search + pagination contract.

```mermaid
flowchart TB
    subgraph L5["Layer 5: Transport, CLI & Web"]
        WEB["React 19 Web Workbench<br/>web/src/{pages,components,store}/ + assets/guide/*.json"]
        API["FastAPI Routers & SPA Mount<br/>_routes_visibility.py · _routes_sources.py · routes_workflows.py · server.py · _security.py · sse.py"]
        CLI["Unified opendv CLI<br/>_commands_visibility.py · _commands_glossary_cli.py · export_contracts.py"]
    end

    subgraph L4["Layer 4: Service Orchestration & Read Models"]
        SVC["OpenDVService + _AppServiceVisibilityMixin<br/>workflows/_visibility_{freshness,ontology,vault,proof}.py · _vault_views.py"]
        BCH["settings_svc.py · _discovery_run*.py · _vault_waivers.py · _guided_cards.py · _glossary_store.py"]
    end

    subgraph L3["Layer 3: Modeling & Prompt Safety"]
        MOD["modeling/_prompt_helpers.py (scan_fragility_surface)<br/>modeling/prompts.py · token_utils.py"]
    end

    subgraph L2["Layer 2: Scoped Compilers, Prover & Durable Store"]
        CMP["storage/sql_compiler/entity_ddl.py (Scoped single-entity DDL/DML)"]
        PRV["storage/prover/sample_proof.py (Extends DuckDbProverAdapter, <=20 tables, 128MB, 10s)"]
        VER["verifier/* (run_v1_to_v6_gates prover=None)"]
        PRJ["project.core.{service,waves} (build_input_provenance) & SqliteRuntimeStore"]
    end

    subgraph L1["Layer 1: StrictModel DTOs"]
        DTO["models/wire_dtos_visibility.py · wire_dtos_vault.py"]
    end

    WEB --> API
    CLI --> SVC
    API --> SVC
    SVC --> BCH
    SVC --> MOD
    SVC --> CMP
    SVC --> PRV
    SVC --> VER
    SVC --> PRJ
    MOD --> PRJ
    CMP --> DTO
    PRV --> DTO
    SVC --> DTO
```

### 2. Shared Server-Side Contracts (`models/wire_dtos_visibility.py` & `FreshnessEnvelope`)

#### Canonical `FreshnessEnvelope` (`build_input_provenance` Projection)
Derived inside `workflows/_visibility_freshness.py` by comparing `waves.build_input_provenance()` against `active_ir_env.input_provenance` (plus `open_wave.certification_status`) so UI staleness and Stage 4 `verify_seal_provenance()` (`S6-07`) never diverge:

*   **Exact Fields (`StrictModel`, `extra="forbid"`):** `project_id: str`, `wave_id: str`, `wave_status: Literal["OPEN", "SEALED"]`, `ontology_rev_id: str | None`, `vault_ir_rev_id: str | None`, `vault_ir_sha256: str | None`, `sources_fingerprint: str`, `unmodeled_source_ids: list[str]`, `last_certified_at: str | None`, `is_stale: bool`, `stale_reasons: list[str]`, `elapsed_ms: int`.
*   **Behavior on Sealed Fallback:** When an open Wave `N+1` has not yet run Stage 3 synthesis (`active_vault_ir_rev_id` is `None` while `latest_sealed_wave_id` exists), `FreshnessEnvelope` reports `wave_id` and `wave_status="OPEN"` for the target Wave `N+1`, sets `is_stale=True`, `stale_reasons=["OPEN_WAVE_UNMODELED_FALLBACK"]`, and populates `vault_ir_rev_id` / `vault_ir_sha256` from Wave `N`'s sealed IR for read-only display until rebuilt.
*   **Nested Placement on `VaultStatusResp`:** `wire_dtos_vault.VaultStatusResp` adds `freshness: FreshnessEnvelope | None = None`.

#### Layer-1 Visibility DTO Contracts (`wire_dtos_visibility.py`)

| DTO (`StrictModel`, `extra="forbid"`) | Key Fields & Constraints |
| :--- | :--- |
| **`PageMeta`** | `total: int`, `limit: int = Field(50, ge=1, le=200)`, `offset: int = Field(0, ge=0)`, `has_more: bool`, `facets: dict[str, dict[str, int]]`. |
| **`TableIndexPageResp`** | `page: PageMeta`, `items: list[TableIndexEntry]` (reusing `models.sources.TableIndexEntry`). |
| **`OntologyGlossaryResp`** | `freshness: FreshnessEnvelope`, `status: Literal["ACTIVE", "DRAFT_PENDING", "EMPTY"]`, `provenance: Literal["local_steward_pinned", "imported_unverified", "none"]`, `active_yaml: str \| None`, `active_sha256: str \| None`, `draft_yaml: str \| None`, `draft_sha256: str \| None`. |
| **`OntologyConceptSummary`** *(avoids `wire_dtos_discovery.ConceptSummary` collision)* | `concept_uri: str`, `concept_name: str`, `cluster: str`, `layer: Literal["committed", "staged"]`, `grounding_source: Literal["fibo", "glossary", "inferred", "mixed"]`, `source_origin: Literal["structured", "unstructured", "mixed"]`, `confidence_tier: Literal["HIGH_CONFIDENCE", "NEEDS_REVIEW", "CUSTOM_CONCEPT", "QUARANTINED"] \| None`, `key_tier: str`, `bkcc: str \| None`, `attr_count: int`, `rel_count: int`, `binding_count: int`, `is_locked: bool`. |
| **`OntologyConceptsPageResp`** | `freshness: FreshnessEnvelope`, `page: PageMeta`, `items: list[OntologyConceptSummary]`. |
| **`OntologyConceptDetailResp`** | `freshness: FreshnessEnvelope`, `summary: OntologyConceptSummary`, `description: str`, `synonyms: list[str]`, `attributes: list[ConceptAttrSpec]`, `relationships: list[ConceptRelSpec]`, `table_bindings: list[TableBindingSpec]`, `document_citations: list[DocumentCitationRef]`, `neighbor_uris: list[str]`, `scoped_yaml: str`. |
| **`VaultEntitySummary`** | `entity_name: str`, `zone: Literal["Z0", "Z1", "Z2", "Z3", "Z4"]`, `dv_role: Literal["bronze", "ref", "staging", "hub", "link", "t_link", "sal", "sat", "sat_ext", "sat_ai", "mas", "esat", "sat_pii", "pit", "bridge", "mart_view"]`, `parent_or_hub: str \| None`, `col_count: int`, `is_pii: bool`, `is_planned_concept: bool`, `wave_tag: str \| None`, `plain_summary: str`. |
| **`VaultEntitiesPageResp`** | `freshness: FreshnessEnvelope`, `page: PageMeta`, `items: list[VaultEntitySummary]`. |
| **`VaultEntityDetailResp`** | `freshness: FreshnessEnvelope`, `summary: VaultEntitySummary`, `why_plain_english: str`, `query_hint_sql: str`, `columns: list[EntityColumnSpec]`, `neighbor_entities: list[str]`, `dialect: DbtSqlDialect`, `scoped_ddl: str`, `scoped_dml: str`, `scoped_ir_json: dict[str, Any]`. |
| **`VaultLineageResp`** | `freshness: FreshnessEnvelope`, `page: PageMeta`, `focus_entity: str \| None`, `nodes: list[LineageNodeSpec]` (`<= 60`), `edges: list[LineageEdgeSpec]`, `rows: list[LineageRowSpec]`, `unmapped_count: int`, `omitted_count: int`, `unmapped_columns: list[str]` (`<= 200` preview), `omitted_columns: list[str]` (`<= 200` preview), `planned_concepts: list[str]`. |
| **`VaultScorecardResp`** | `freshness: FreshnessEnvelope`, `page: PageMeta`, `checks: list[ScorecardCheckRow]`, `summary_counts: dict[str, int]`. |
| **`VaultFragilityResp`** | `freshness: FreshnessEnvelope`, `page: PageMeta`, `items: list[ConstraintFragilityItem]`, `safe_absorptions: list[EvoGuaranteeItem]` (`EVO-01..08`), `tier_b_v8_status: Literal["AVAILABLE", "NOT_RUN", "EXPIRED_RUNTIME", "LOCKED_SEALED"]`, `v8_run_id: str \| None`, `v8_verdict: HorizonCriticVerdict \| None`. |
| **`SampleProofReq`** | `wave_id: str \| None = None`, `scope_type: Literal["entity", "cluster"] = "entity"`, `focus_entity: str \| None = None`, `cluster: str \| None = None`, `max_rows_per_table: int = Field(15, ge=1, le=15)`, `max_tables: int = Field(20, ge=1, le=20)`, `sample_data_mode: Literal["synthetic", "real_masked"] = "real_masked"`. Model validator defaults `focus_entity` to the first alphabetical `Z4`/`hub_*` entity when `scope_type == "entity"` and `focus_entity is None`, and requires non-empty `cluster` (`400 SYNTAX_INVALID_ARGUMENT`) when `scope_type == "cluster"`. |
| **`SampleProofResp`** | `freshness: FreshnessEnvelope`, `cache_status: Literal["HIT", "COMPUTED", "STALE_CACHE_MISS"]`, `data_badge: Literal["REAL_SAMPLE", "SYNTHETIC_EDGE"]`, `badge_label: str`, `trace_id: str`, `included_tables: list[str]`, `truncated_neighbors: list[str]`, `tables: list[SampleProofTableTrace]`, `row_links: list[SampleRowLineageLink]`, `elapsed_ms: int`. |

#### Nested Sub-DTO Schemas (`wire_dtos_visibility.py`)

| Sub-DTO (`StrictModel`, `extra="forbid"`) | Fields & Types |
| :--- | :--- |
| **`ConceptAttrSpec`** | `name: str`, `logical_type: str`, `sql_type_hint: str \| None = None`, `nullable: bool = True`, `is_business_key: bool = False`, `is_pii: bool = False`. |
| **`ConceptRelSpec`** | `relationship_uri: str`, `relationship_name: str`, `source_concept_uri: str`, `target_concept_uri: str`, `cardinality: str`, `target_link: str`, `direction: Literal["outgoing", "incoming"]`. |
| **`TableBindingSpec`** | `source_id: str`, `table_id: str`, `col_name: str`, `match_confidence: Literal["exact_column", "table_level_inferred"] = "exact_column"`. |
| **`EntityColumnSpec`** | `col_name: str`, `sql_type: str`, `role: str`, `nullable: bool = True`, `is_pii: bool = False`, `source_cols: list[str] = Field(default_factory=list)`. |
| **`LineageNodeSpec`** | `node_id: str`, `label: str`, `layer: Literal["source", "concept", "Z0", "Z1", "Z2", "Z3", "Z4"]`, `dv_role: str \| None = None`, `is_focus: bool = False`. |
| **`LineageEdgeSpec`** | `edge_id: str`, `source_node_id: str`, `target_node_id: str`, `match_confidence: Literal["exact_column", "table_level_inferred"]`. |
| **`LineageRowSpec`** | `source_id: str`, `table_id: str`, `source_col: str`, `concept_uri: str \| None = None`, `concept_name: str \| None = None`, `dv_entity: str \| None = None`, `dv_zone: Literal["Z0", "Z1", "Z2", "Z3", "Z4"] \| None = None`, `dv_col: str \| None = None`, `match_confidence: Literal["exact_column", "table_level_inferred"]`. |
| **`ScorecardCheckRow`** | `gate: Literal["V1", "V2", "V3", "V4", "V5", "V6", "V6b"]`, `rule_id: str`, `title: str`, `severity: Literal["BLOCKER", "WARNING", "INFO"]`, `status: Literal["PASS", "FAIL", "WAIVED", "ADVISORY", "SKIPPED", "DISABLED_BY_USER", "NOT_APPLICABLE"]`, `source_layer: Literal["project_sqlite", "runtime_sqlite"]`, `waivable: bool`, `waiver_id: str \| None = None`, `entity_refs: list[str] = Field(default_factory=list)`, `plain_reason: str`. |
| **`ConstraintFragilityItem`** | `item_id: str`, `category: Literal["HUB_KEY_TIER", "SINGLE_ACTIVE_SAT", "CARDINALITY_LOCK", "LINK_ARITY", "NUMERIC_PRECISION", "BITEMPORAL_GAP", "DEMOTED_NATURAL_KEY", "CLOSED_ENUM"]`, `entity_name: str`, `constraint_anchor: str`, `limit_summary: str`, `breaking_business_shape: str`, `impact: str`, `recommended_fix: str`. |
| **`EvoGuaranteeItem`** | `evo_id: Literal["EVO-01", "EVO-02", "EVO-03", "EVO-04", "EVO-05", "EVO-06", "EVO-07", "EVO-08"]`, `title: str`, `mechanism: str`, `applies_to_entities: list[str] = Field(default_factory=list)`. |
| **`SampleProofTableTrace`** | `entity_name: str`, `zone: Literal["Z0", "Z1", "Z2", "Z3", "Z4"]`, `columns: list[str]`, `rows: list[dict[str, Any]]`, `masked_cols: list[str] = Field(default_factory=list)`, `row_annotations: dict[int, Literal["NORMAL", "ZERO_KEY_UNKNOWN", "ZERO_KEY_MISSING", "GHOST_RECORD"]] = Field(default_factory=dict)`. |
| **`SampleRowLineageLink`** | `source_entity: str`, `source_row_idx: int`, `target_entity: str`, `target_row_indices: list[int]`, `via_key: str`. |

### 3. Paginated & Entity-Scoped Backend Endpoints + CLI Parity

Nine additive endpoints live under `/api/v1/projects/{project_id}/...` in `src/opendv/api/_routes_visibility.py` (exported into `schemas/v2/openapi.json` and `web/src/api/types.generated.ts`), paired with `8` new CLI paths + `glossary --action show` registered in `src/opendv/cli/export_contracts.py`:

| REST Endpoint | CLI Command & Exact Flags | Query / Body Parameters | Response / Error Codes / Guardrails |
| :--- | :--- | :--- | :--- |
| `GET .../ontology/glossary` | `opendv ontology glossary --action show --project <id>` | `--project <id>` | `OntologyGlossaryResp` (`404 RESOURCE_NOT_FOUND` on unknown project). |
| `GET .../ontology/concepts` | `opendv ontology concepts list --project <id> [--layer] [--q] [--cluster] [--source-origin] [--grounding] [--tier] [--locked] [--limit 50] [--offset 0]` | `?layer=committed\|staged&q=&cluster=&source_origin=structured\|unstructured\|mixed&grounding=fibo\|glossary\|inferred\|mixed&tier=&locked=true\|false&limit=50&offset=0` | `OntologyConceptsPageResp`: stateless `json.loads` projection across committed concepts and `StagedCandidateSpec` inbox (`400 SYNTAX_INVALID_ARGUMENT` on `limit > 200`). |
| `GET .../ontology/concepts/{concept_uri:path}` | `opendv ontology concepts show <concept_uri> --project <id>` | `concept_uri` positional arg + `--project <id>` | `OntologyConceptDetailResp` (`404 RESOURCE_NOT_FOUND` on unknown URI). |
| `GET .../vault/entities` | `opendv vault entities list --project <id> [--zone] [--role] [--cluster] [--q] [--wave-only] [--limit 50] [--offset 0]` | `?zone=Z0..Z4&role=&cluster=&q=&wave_only=true\|false&limit=50&offset=0` | `VaultEntitiesPageResp`: stateless `json.loads` projection + zone/role facets (`404 RESOURCE_NOT_FOUND` if no IR exists). |
| `GET .../vault/entities/{entity_name}` | `opendv vault entities show <entity_name> --project <id> [--dialect duckdb]` | `?dialect=duckdb\|snowflake\|bigquery\|databricks\|postgres\|redshift\|tsql\|clickhouse` | `VaultEntityDetailResp`: calls `entity_ddl.py` (with `locks: EvolutionLockSpec \| None`, `planned_exclusion_sets(ir)`, `is_pit_bridge_excluded`, and `dml=""` for `Z0`/`Z1`/`Z4` views); `400` on invalid dialect, `404` on unknown entity. |
| `GET .../vault/lineage` | `opendv vault lineage --project <id> [--focus-entity] [--q] [--zone] [--cluster] [--limit 50] [--offset 0]` | `?focus_entity=&q=&zone=&cluster=&limit=50&offset=0` | `VaultLineageResp`: 3-hop `Source/Doc -> Concept -> DV Entity` slice via `(source_id, table_id, col_name)` (`match_confidence: "exact_column" \| "table_level_inferred"`), `<= 60` nodes, `unmapped_columns`/`omitted_columns` capped at `<= 200` preview (`focus_entity` defaults to first alphabetical `Z4` `vw_*` mart, else first Hub). |
| `GET .../vault/scorecard` | `opendv vault scorecard --project <id> [--status] [--gate] [--q] [--limit 50] [--offset 0]` | `?status=&gate=V1..V6b&q=&limit=50&offset=0` | `VaultScorecardResp`: live symbolic `V1–V5` + `V6b` (`ONT-AP-001..005`, `DV-AP-001..010, 012`) evaluation (`prover=None`, `VerifierContext.policy=view.settings_snapshot.cegar_policy`, skipping proving-sample/MinHash I/O) + `VAULT_WAIVER` overlay + wave-matched `runtime.sqlite` (`cegar_result` or `wave_verify_receipts`) for `V6` (`DV-DYN-001..015` + `DV-AP-011`, marked `SKIPPED` when absent after import). |
| `GET .../vault/fragility` | `opendv vault fragility --project <id> [--category] [--entity] [--q] [--limit 50] [--offset 0]` | `?category=&entity=&q=&limit=50&offset=0` | `VaultFragilityResp`: Tier A from `scan_fragility_surface()` + `EVO-01..08` + `tier_b_v8_status` + `v8_run_id` + `v8_verdict` from wave-matched `runtime.sqlite`. Zero LLM calls. |
| `POST .../vault/sample-proof` | `opendv vault sample-proof --project <id> [--wave] [--scope-type entity] [--focus-entity] [--cluster] [--max-rows 15] [--max-tables 20] [--mode real_masked\|synthetic]` | Body: `SampleProofReq` | Offloaded via `asyncio.to_thread` inside service-instance `asyncio.Semaphore(2)`; reuses `DuckDbProverAdapter` (`open_duckdb_conn`) + `edge_batches._synthesize_rows_for_table`/`decollide_masked_pii` on dependency-closed `<= 20`-table slice (`planned_exclusion_sets` excluded); auto-falls back `real_masked -> SYNTHETIC_EDGE` if `proving_samples` absent; post-masks lineage-propagated `Z0–Z4` PII (`vw_*` included) to `<MASKED_PII>`; caches in volatile `.runtime/runtime.sqlite` (`sample_proof_cache`) by canonical JCS SHA-256 of `(wave_id, vault_ir_sha256, scope_type, sorted_scope_ids, sample_data_mode, max_rows_per_table, max_tables, scoped_proving_samples_digest)`. On stale waves returns cached result read-only (`STALE_CACHE_MISS` if uncached). |

#### Stage 1 Pagination & Targeted Fixes to Existing Endpoints
1. **`GET /api/v1/projects/{id}/evidence/tables/index` (`_routes_sources.py`, `_source_docs.py`):** Update `response_model=list[TableIndexEntry] | TableIndexPageResp` with optional `?q=&source_id=&limit=&offset=`; returns `list[TableIndexEntry]` when `limit is None and offset is None and q is None and source_id is None`, else `TableIndexPageResp` via stateless `json.loads` slice avoiding per-page `cluster_tables()` recomputation over 10k tables. For unified Stage 1 Workbench browsing across tables and documents, `GET /api/v1/projects/{id}/evidence/catalog` returns server-paginated `CatalogPageResp` rows alongside async `/stage1/{upload,ocr,jobs,jobs/events}` queue control (see [`stage1-upload-ocr-queue-and-catalog.md`](stage1-upload-ocr-queue-and-catalog.md)).
2. **`PATCH /api/v1/projects/{id}/settings` (`settings_svc.py` + `_discovery_run*.py`):** Call `validate_business_context_hints(snap.business_context_hints)` in `settings_svc.py:271` and construct explicit `ErrorRemediation` (`400 SYNTAX_INVALID_ARGUMENT` for `> 1,500` tokens, `422 REDACTED_PLACEHOLDER_LEAK` for PII); pass `view.settings_snapshot.business_context_hints` via `token_utils.format_untrusted_business_context()` inside `_discovery_run_ctx.format_step4_prompt()` (`_discovery_run.py:547-557` kept safely under `< 5,000` `D16` tokens).
3. **`GET /api/v1/projects/{id}/vault/status` (`_vault_views.py`):** Nest `freshness: FreshnessEnvelope | None = None`, and scope `step6_runs` to `eff_wave` by matching `load_cegar_result(...).wave_number == eff_wave.wave_number` (with checkpoint/lease fallback only for active `OPEN` runs).
4. **`POST /api/v1/projects/{id}/vault/verify` (`_vault_waivers.py:verify_vault_for_wave`):** Persist wave-scoped verification receipt into `.runtime/runtime.sqlite` (`wave_verify_receipts`) so clicking **Re-Verify (`V6`)** after `.opendv.zip` import updates `GET /vault/scorecard`.
5. **`POST /api/v1/projects/{id}/vault/waivers` (`_vault_waivers.py:284-295`):** Set `reject_stale_ir=True` on `submit_vault_waiver_op` so waivers cannot mutate an out-of-date open wave.
6. **`POST /api/v1/projects/{id}/storage/compile`:** Stage 4 passes `dbt_sql_dialect` directly on `StorageCompileReq` (`wire_dtos_vault.py:207`) instead of mutating settings right before Release Seal.
7. **`SseStreamAdapter` (`src/opendv/api/sse.py`):** Wrap pre-stream (`lines 64-65`) and polling (`lines 78-93`) synchronous `service.get_project`/`get_run_logs`/`get_run` calls in `asyncio.to_thread`.
8. **SPA Mount & CSP (`src/opendv/api/server.py`, `_security.py`):** Register `"/guide"`, `"/guide/{rest:path}"`, `"/step"`, and `"/step/{rest:path}"` in `_mount_conditional_spa`, and add a tight `Content-Security-Policy` header (`default-src 'self'; script-src 'self'; worker-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'`) for HTML responses.

### 4. Tier-A Constraint Fragility, `cluster` / `source_origin`, `GuidedUxTranslator` Reuse & `V8` State Machine

*   **Tier-A Fragility Inference (`_visibility_vault.py` calling `modeling.prompts.scan_fragility_surface`):** Calls `scan_fragility_surface()` from Layer 3 (`src/opendv/modeling/_prompt_helpers.py:52`) + `CertifiedVaultIR` + `GraphAOntology` + `SourceProfile` + `EvolutionLockSpec` (projecting a virtual lock on unsealed Wave 1) to emit structured `ConstraintFragilityItem`s across `HUB_KEY_TIER`, `SINGLE_ACTIVE_SAT`, `CARDINALITY_LOCK`/`LINK_ARITY`, `NUMERIC_PRECISION` (`INT32` & narrow `Decimal(p <= 19, != 18)` excluding standard 18-digit ledger scale), `BITEMPORAL_GAP`, `DEMOTED_NATURAL_KEY` (`ISIN`/`LEI`/`CIK`), and `CLOSED_ENUM`, paired with all eight `EVO-01..08` safe-absorption entries.
*   **Deterministic `cluster`, `source_origin` & Lineage Buckets (`_visibility_ontology.py`, `_visibility_vault.py`):**
    *   `cluster` derives deterministically from the concept's `domain_pack_module` / namespace prefix, else the shared source table/schema prefix, else `"Core Domain"`.
    *   `source_origin` derives from attached bindings: `"structured"` (table bindings only), `"unstructured"` (`DocumentCitationRef` spans only), or `"mixed"` (both).
    *   In `VaultLineageResp`, `unmapped_columns` lists profiled source columns bound to neither Graph A nor Graph B; `omitted_columns` lists columns marked `OMITTED_INTENTIONALLY` in IR column triage; and `planned_concepts` lists Graph A concepts with `is_planned_concept=True` / no physical Z2 table yet.
*   **Shared Plain-English Explainer (`src/opendv/service/{guided_translator.py, _guided_cards.py, _guided_errors.py}`):** Stage 3 entity *"Why & Overview"* copy and run milestone text extend `GuidedUxTranslator` (`guided_translator.py`), `build_entities_and_explainers` (`_guided_cards.py`), and `GUIDED_MILESTONES` / `FORBIDDEN_GUIDED_JARGON` (`_guided_errors.py`) rather than introducing a duplicate translator.
*   **Tier-B `V8` Status & Trigger:** `tier_b_v8_status` reports `"LOCKED_SEALED"` (target wave `SEALED`), `"AVAILABLE"` (wave-matched `v8_verdict` present in `runtime.sqlite`), `"NOT_RUN"` (open wave with active/completed `step6` `run_id` and no `V8` verdict yet), or `"EXPIRED_RUNTIME"` (imported bundle / `.runtime/` reset lacking `runtime.sqlite` `run_id`). Clicking **Run Deep Domain Review (`V8`)** in Stage 3 when `tier_b_v8_status == "NOT_RUN"` dispatches `POST /api/v1/projects/{id}/runs/{v8_run_id}/controls` with `RunControlReq(action="horizon-review")` (`vault_svc.py:303` updated to accept both `"CERTIFIED_FAST"` and `"CERTIFIED"` on open waves); when `"EXPIRED_RUNTIME"`, the button is disabled with a **"Rebuild Vault in Stage 3 to enable V8"** cue.

### 5. Frontend Workspace Architecture, Scale Navigation & Build-Time `/guide` (`web/src/`)

#### Two-Tier Navigation Grammar & Canonical Routes
```text
Tier 1 (54px Topbar):
  [Brand: Open-DV] [Project Switcher] | [Workspace] [Runs] [Guide] ··· [AI Ready pill] [Export / Import] [Settings ⚙]

Tier 2 (44px Stage Rail inside Workspace; hidden on / and /guide):
  [Hub]  ·  [1. Setup & Data]  ->  [2. Business Concepts]  ->  [3. Vault Model & Proof]  ->  [4. Compile & Export]
```

*   **`/` (`ProjectsLandingPage.tsx`):** Searchable local project directory (`.opendv/projects/`), native `<dialog>` **+ New Project** and **Delete**, inline **Import `.opendv.zip`** preview, and `"New to Open-DV? Read Introduction"` / `"Technical Whitepaper"` links to `/guide`.
*   **`/projects/:id` (`ProjectHubPage.tsx`):** Auto-forwards empty brand-new projects to `/setup`; shows Release status, 4-stage freshness strip, locked keys, and Wave N+1 evolution CTAs for existing/sealed projects.
*   **`/projects/:id/setup` (`SetupDataPage.tsx` — Stage 1):**
    *   *AI & Domain:* Collapsible inline `HarnessReadinessCard`, 3 descriptive domain mode cards (`fibo`, `glossary`, `arbitrary`), single `business_context_hints` editor with live `1,500`-token counter & eager `400`/`422` PII remediation feedback.
    *   *Catalog & Previews:* Paginated 10k-table/doc list (`GET /evidence/tables/index?limit=50`, `include_catalog_comments`, `sidecar_paths`, inline `approved_scan_pages` consent via `Step3bScanView`/`SourceRecoveryDialogs`) paired with a unified right pane switching between column-filtered table preview and `DocumentMap` preview (`outline`, `PageTextView.masked_text`, `PageMapSpec.table_headers`).
*   **`/projects/:id/concepts?tab=explorer|evidence|holds` (`BusinessConceptsPage.tsx` — Stage 2, with `?tab=graph` deep-linking into Explorer's graph inspector tab):**
    *   *Chrome:* Live `MilestoneNarratorBar` with Active-Run Controls & explicit-unit Budget Meter (`POST /api/v1/projects/{project_id}/ontology/runs/{rid}/controls`), `(run_id, seq)` deep-links to `Runs`, **"N unsaved edits — Validate & Save"** bar, and **Ask FIBO** drawer (`domain_mode == "fibo"`).
    *   *Tabs (flat `role="tablist"`):* (1) **`Ontology Explorer`** (`GET /ontology/concepts?layer=all`, cluster rail, `Source Origin` + grounding + lock filters, `50`/page pagination, 5-tab Concept Detail Inspector with `Overview`, `Bindings & Citations` embedding shared `EvidencePreviewPane` via existing `POST /api/v1/projects/{project_id}/ontology/citations/resolve` + `GET .../evidence/documents/{doc_id}/pages`, **`Focused Concept Graph`** `<= 60`-node `BipartiteGraphCanvas` 1-hop slice, read-only `YAML Slice`, and `Edit`); (2) **`Extracted Evidence`** (`?layer=staged`, pre-commit `StagedCandidateSpec` inbox filtered by `Source Origin` and UI Confidence Tier, sharing `EvidencePreviewPane` with Accept/Edit/Dismiss into `pendingOps`); (3) **`Draft Glossary & Holds`** (`GET /ontology/glossary` + `Step4HoldPanels.DraftGlossaryPanel` binding `If-Match`/`expected_draft_sha256` to `POST /ontology/glossary/{approve,reject,confirm}`).
*   **`/projects/:id/vault?tab=model|scorecard|fragility|proof` (`VaultModelPage.tsx` — Stage 3):**
    *   *Blocking Header:* Build Policy selector (`Balanced`, `Checks Only`, `Quick`, `Strict`), `ModelingStrategyDialog` trigger (`ModelingPreferences` 7 strategies + `real_row_proving` / `proving_sample_rows` for `V6`), `MilestoneNarratorBar`, open Holds/Waivers, and stale-wave banner (disabling inline Waive and showing previous proof read-only) + 1-click **Rebuild Vault**.
    *   *Tabs (flat `role="tablist"`):* (1) **`Model, Zones & Lineage`** (`Z0–Z4` Zone Filter Strip highlighting `Z4` `vw_*` views, **`Current Wave Changes Only (+W00N)`** pill `?wave_only=true`, search + role + cluster pagination, Zone Catalog Table `⇄` `<= 60`-node Zone Flow Graph, and 4-tab Entity Inspector Drawer calling `GET /vault/entities/{name}`); (2) **`Rule Scorecard`** (`GET /vault/scorecard` + inline `<dialog>` **Waive Rule** via `POST /vault/waivers` when `!is_stale`); (3) **`Constraint & Limit Fragility`** (`GET /vault/fragility` + `EVO-01..08` + opt-in `V8` button); (4) **`Sample-Row Proof`** (`POST /vault/sample-proof` with entity/cluster scope, `-1`/`-2` & Ghost annotations, and `<MASKED_PII>`).
*   **`/projects/:id/export` (`CompileExportPage.tsx` — Stage 4):** Grouped `STATIC_11_TARGETS` selector, conditional 8-value `dbt_sql_dialect` selector passed directly on `StorageCompileReq` (no settings mutation), searchable per-file DDL preview (`TargetDdlPanel`), explicit **Load into Local DuckDB** & SQL runner, native `<dialog>` Release Seal (`WaveSealBar`), and `.opendv.zip` `ExportImportModal`.
*   **`Runs`, `Settings` & Legacy Redirects:** `/projects/:id/runs/:rid?` (`RunExplorerPage` embedding `AgentIoDrawer`) and `/settings?tab=provider|secrets|mcp` (`SettingsHub`) sync seamlessly via slide-over drawers when opened in-app or direct route load. `web/src/store/selectors.ts` redirects `/projects/:id/step/1..3` -> `/setup`, `/projects/:id/step/4..5` -> `/concepts`, `/projects/:id/step/6` -> `/vault?tab=model`, `/projects/:id/step/7` -> `/export`, `/projects/:id/explorer` -> `/vault?tab=model`, and `/step/1..7` / `/explorer` -> active or most recent project (or `/` if empty), preserving `run_id`/`tab` query parameters.
*   **`/guide?tab=intro|whitepaper` (`GuidePage.tsx`):** Compiled at build time (`bun run build`) by `web/src/build-static.ts` from canonical Markdown (`docs/guide/introduction.md`, `docs/guide/technical-whitepaper.md` — created in Phase 2) using a zero-dependency AST block compiler into sanitized JSON section/ToC blocks under `src/opendv/api/static/assets/guide/{intro,whitepaper}.json` served by FastAPI `/assets/{asset_path:path}`. Lazy-loaded via `React.lazy`, preserving unsaved workspace state with `"← Back to Workspace"`, enforcing URL allowlisting (`https:`, `http:`, `/`, `#` only, zero `dangerouslySetInnerHTML`), and embedding WCAG-AA inline SVG diagrams (`GuideDiagrams.tsx`).

#### Interactive Design Prototype
The clickable HTML/CSS prototype built on `DESIGN.md` tokens lives in external conversation scratch space (`scratch/mockups/open-dv-workspace-prototype.html`, served locally on `127.0.0.1:8425` during review) and validates Projects Landing (`/`), Stage 1–4 workflows at 10,420-table / 2,840-concept scale, both structured and unstructured extraction previews, `Z0–Z4` exploration + scoped DDL/IR, Modeling Strategy dialog, and `/guide`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Incremental Patch of the Existing 7-Step Wizard and Detached `DV Schema Explorer`
*   **Pros:** Minimal route and test churn; keeps existing `/step/1..7` and `/explorer` page shells in place.
*   **Cons:** Preserves horizontal wizard fragmentation, sends returning Day-2 engineers back to `Step 1`'s project creation screen, keeps `Graph A` ontology exploration disconnected from `Z0–Z4` Data Vault inspection, and forces scorecard, fragility, and sample-proof views into nested sub-tabs inside `Step 6`.
*   **Reason for Rejection:** Patching the 7-step funnel does not resolve the structural navigation and comprehension barriers reported by non-DV-2.0 engineers.

### Alternative B: Pure Frontend Redesign (Adding Only `GET /ontology/glossary`)
*   **Pros:** Lowest Python, `schemas/v2/`, and CLI parity footprint; avoids new backend read-model DTOs.
*   **Cons:** `POST /vault/verify` strips passing checks and runs a 30-second synchronous DuckDB prove, leaving React unable to distinguish `PASS` from `SKIPPED` or `DISABLED_BY_USER` without fabricating checkmarks; CLI/MCP users get no scorecard, fragility, lineage, or concept/entity inspection parity; Stage 3 cannot show PII-safe sample-row proofs before Step 7 materialization.
*   **Reason for Rejection:** Violates honest deterministic reporting (`REQ-FAIL-01`), fails reload-safe staleness detection, and breaks CLI/Web parity.

### Alternative C: Keep Unpaginated `GET /ontology` & `GET /vault/ir` With Client-Side Virtualization Only
*   **Pros:** Reduces backend pagination endpoints and omits `entity_ddl.py`.
*   **Cons:** At 10,000+ tables and 2,840+ concepts, transferring and JSON-parsing full `CertifiedVaultIR`, `GraphAOntology`, full-table indexes (`GET /evidence/tables/index`), and monolithic target DDL stalls the browser tab and exceeds interactive inspection latency budgets.
*   **Reason for Rejection:** Track 1 must scale cleanly across Stages 1–4 for 10,000+ tables with entity-scoped DDL/IR and paginated catalog APIs.

### Alternative D: Reuse Stage 4 On-Disk `duckdb_local` Instead of Stage 3 `:memory:` Sample-Row Proof
*   **Pros:** Eliminates a `:memory:` sample-trace helper by reusing `POST /storage/migrate` and `POST /storage/query`.
*   **Cons:** Forces engineers to leave Stage 3, compile full warehouse DDL, and load raw unmasked source tables onto disk before inspecting how rows flow into Hubs, Links, and Satellites; `local_runner.py` returns unmasked `sat_*_pii` rows.
*   **Reason for Rejection:** Breaks Stage 3 verify-before-export confidence and introduces raw PII exposure risk.

### Alternative E: Runtime Browser Markdown Parsing + Bespoke File-Locked `sample_proofs/` Cache Directory
*   **Pros:** Copies raw `.md` files without a build-time parser step; keeps sample proofs outside `runtime.sqlite`.
*   **Cons:** Runtime Markdown parsing in React adds ReDoS/XSS surface and ToC divergence across Track 1/Track 2; a custom `.runtime/.../sample_proofs/` directory reinvents cross-process locking/corruption recovery already handled transactionally by `SqliteRuntimeStore` (`.runtime/runtime.sqlite`).
*   **Reason for Rejection:** Build-time Markdown JSON compilation eliminates browser parsing risk, and `SqliteRuntimeStore` reuses existing volatile `.runtime/` storage cleanly.

### Alternative F: Keep Both `business_context_hints` and an Inline `domain_note` Composer in Stage 1
*   **Pros:** Allows authoring multi-page Markdown notes directly in the browser without creating a local `.md` file.
*   **Cons:** Preserves two competing free-text inputs in Stage 1 where `domain_note` enters via parsed chunks while `business_context_hints` steers modeling prompts directly.
*   **Reason for Rejection:** Unified Stage 1 around one eagerly validated `business_context_hints` box (`<= 1,500` tokens, propagated to Stages 2 and 3) with longer reference prose uploaded as document attachments.

### Alternative G: Free-Form Canvas-Only IDE or 20 Static PNG Mockups
*   **Pros:** Direct unconstrained canvas editing for experts; static PNGs embed inside Markdown without a local server.
*   **Cons:** Canvas-only UX disorients generalist engineers and weakens governance gates; static PNGs garble dense SQL/scorecard tables and cannot test multi-screen 10k-scale navigation.
*   **Reason for Rejection:** Does not match the target persona or iterative prototype validation needs.

--------------------------------------------------------------------------------

## Risks & Limits

1. **Bounded `:memory:` Proving & Dense-Hub Truncation:** Interactive Sample-Row Proof is capped at `<= 20` dependency-closed tables and `<= 15` rows/table (`128MB`, `10s`); dense Hubs connected to `> 20` neighborhood objects prune downstream satellites/marts first (`truncated_neighbors` badge), and tiny masked slices cannot reveal full-dataset long-tail skew (handled by Stage 3/CLI full `V6` proving).
2. **Imported `.opendv.zip` (`core_project_state`) Verification Boundaries:** Because `.opendv.zip` excludes volatile `.runtime/runtime.sqlite` and local `proving_samples/`, `GET /vault/scorecard` reports `V1–V5` and `V6b` deterministically from `project.sqlite` while marking `V6` (`DV-DYN-001..015`) as `SKIPPED` until `Re-Verify (V6)` runs locally, and `POST /vault/sample-proof` defaults to `SYNTHETIC_EDGE` preview until sources are re-attached.
3. **Stateless JSON Scan Ceiling at 10k+ Tables:** Bypassing Pydantic validation via `json.loads` on list endpoints relies on write-time `SqliteProjectStore` schema validation and keeps CLI + Web fast at 10k tables; workspaces scaling beyond 50k–100k tables will eventually benefit from an FTS5 projection index (*Future Improvements*).
4. **Windows Local Server & Event-Loop Latency:** Wrapping DuckDB proving and `SseStreamAdapter` sqlite/jsonl reads in `asyncio.to_thread` avoids FastAPI event-loop stalls under concurrent tab clicks, while keeping all volatile proof caching inside WAL-mode `.runtime/runtime.sqlite`.
5. **`/guide` Offline XSS & CSP Boundary:** Compiling `docs/guide/*.md` at build time into JSON blocks rendered by React without `dangerouslySetInnerHTML`, paired with strict URL-scheme allowlisting and FastAPI CSP headers, blocks HTML/script injection even if Markdown assets are modified locally.

--------------------------------------------------------------------------------

## Non-Functional Requirements

### Security & Privacy (`FR-INT-02`, `D18`)
*   **Loopback Boundary (`D18`):** All API routes (including the 9 visibility endpoints and updated source/vault/status routes) inherit FastAPI's loopback-only binding (`127.0.0.1:8420`, exit code `40` on non-loopback without explicit `--allow-remote-unauthenticated`) plus CSP headers from `_security.py`.
*   **Fail-Closed PII Containment:** `POST /vault/sample-proof` reads strictly from HMAC-tokenized `proving_samples/*.json` (never raw unmasked source files), pre-casts all `c.pii_tags | IRField.is_pii | detect_pii_in_column_name` columns via `project_pii_token_for_type()`, post-masks all traced `Z0–Z4` outputs (`vw_*` included) to `<MASKED_PII>`, and routes DuckDB exceptions through `scrub_prover_exception()`. `PATCH /projects/{id}/settings` runs `validate_business_context_hints()` eagerly (`400 SYNTAX_INVALID_ARGUMENT` / `422 REDACTED_PLACEHOLDER_LEAK`).
*   **Prompt Injection Fencing & DuckDB Sandbox:** `business_context_hints` is strictly wrapped inside `<untrusted_business_context>` fences (`<= 1,500` tokens). `:memory:` DuckDB enforces `enable_external_access=False`, `lock_configuration=True`, and single-entity/cluster scoping (`<= 20` tables).

### Performance, Memory & Token Economics
*   **10k-Table Responsiveness:** Paginated endpoints (`GET /evidence/tables/index`, `GET /ontology/concepts`, `GET /vault/{entities,lineage,scorecard,fragility}`) default to `limit=50` (hard max `200`), use stateless `json.loads` projection on committed JSON payloads (`O(N)` string scan, validating only the `<= 50` returned summaries), and cap ELKjs graph slices at `<= 60` visible nodes.
*   **Bounded Proving & Cache Determinism:** `POST /vault/sample-proof` enforces `memory_limit="128MB"`, `threads=2`, `timeout_seconds=10.0`, `max_tables <= 20`, `max_rows_per_table <= 15`, off-loop execution (`asyncio.to_thread` + app-state concurrency semaphore of `2`), and `SqliteRuntimeStore` caching keyed by full scope/digest tuple.
*   **Zero Extra LLM Spend:** Live milestone narration, Rule Scorecard (`V1–V5`/`V6b`), 3-hop Lineage, Tier-A Constraint Fragility, and Sample-Row Proof invoke **zero** LLM calls. Tier-B `V8` Horizon Critic (`~15k–40k` tokens) remains strictly opt-in behind a budget-labeled button on open waves.

### Accessibility, Architecture & Module Ceilings
*   **WCAG 2.1 AA & Responsive (`D26`):** Preserve `DESIGN.md` AA contrast pairings (`#141413`/`#faf9f5`, `#8f442d`/`#a9583e`), flat `role="tablist"`, native `<dialog>.showModal()` (retiring all `window.confirm` calls including `WaveSealBar`), coalesced `aria-live` narration, tabular WCAG fallback for every graph view, and `< 768px` single-column stacking with zero horizontal overflow.
*   **5-Layer DAG & Token Cap (`REQ-CORE-01`, `D16`):** Every `.py` module in `src/opendv/` and `.ts`/`.tsx` module in `web/src/` must pass `tests/architecture/test_import_contracts.py` and stay under `< 5,000` `cl100k_base` tokens (`tests/architecture/test_module_token_budget.py`, authoring target `<= 3,500` tokens).

### Rollout & Rollback
*   **Three-Phase Safe Rollout:** Phase 1 ships additive backend read models, `entity_ddl.py`, `sample_proof.py`, `server.py` SPA routes, CLI parity, and eager PII checks without modifying any `web/` UI routes. Phase 2 cuts over `web/` atomically alongside retired-component test-import updates (`steps1_4.test.ts`, `guided_ui.test.ts`, `phase3_export_seal.test.ts`). Phase 3 finalizes backend/CLI/E2E/doc-sync gates.
*   **Zero Data-Migration Risk:** Durable `project.sqlite` schema (`ArtifactKind` enum) and `.opendv.zip` v2 bundle format remain unchanged; cached sample proofs in `.runtime/runtime.sqlite` are volatile and safe to clear on rollback.

--------------------------------------------------------------------------------

## Additional Resources

*   [`docs/designs/platform-workflow-vision.md`](platform-workflow-vision.md) — Standalone vs. project-backed platform premise and `OPEN -> SEALED -> Wave N+1` lifecycle.
*   [`docs/designs/v2-clean-sheet-architecture.md`](v2-clean-sheet-architecture.md) — 5-layer DAG, `StrictModel` parity, `36`-`ErrorCode` catalog, and 3-Loop CEGAR specification.
*   [`docs/designs/v2-workbench-ui-design.md`](v2-workbench-ui-design.md) & [`DESIGN.md`](../../DESIGN.md) — Canonical warm cream/coral WCAG 2.1 AA token system and `Z0–Z4` zone grammar.
*   [`docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md`](arbitrary-domain-grounding-and-glossary-bootstrap.md) — Phase-A glossary bootstrap/approval protocol and catalog description extraction.

## Future Improvements

*   **Track 2 — GitHub Pages Product Page & Technical Whitepaper (`apps/opendv-website/`):** Dedicated follow-on design doc reusing `docs/guide/{introduction,technical-whitepaper}.md` for the public marketing site and walkthroughs.
*   **Push-Based SSE Wakeups:** Replace `SseStreamAdapter`'s 50ms sqlite/jsonl polling loop with an in-process `asyncio.Event` wakeup per `run_id`.
*   **Optional `GET /runs/{rid}/logs?event_types=` Filter:** Allow browser reconnect backfill to pull milestone events directly without transferring high-frequency `THOUGHT_DELTA` history.
*   **Full-Text SQLite FTS5 Search Index for 100k+ Table Warehouses:** If future workspaces exceed 50k–100k tables where stateless `json.loads` substring scans become measurable, project searchable concept/entity metadata into a disposable `.runtime/` SQLite FTS5 index.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

The implementation executes in three sequential phases: **Phase 1** (additive Layer-1/2/4/5 backend, prover, CLI, contracts, zero UI breaks), **Phase 2** (React 19 cutover, build-time `/guide` assets, atomic retired-test import migration), and **Phase 3** (backend/CLI/prover/E2E suites, architecture & doc-sync gates).

Every created or modified `.py` file under `src/opendv/` and `.ts`/`.tsx` file under `web/src/` must remain strictly below `5,000` `cl100k_base` tokens (`D16`, authoring target `<= 3,500` tokens) and obey the 5-layer DAG (`REQ-CORE-01`: Layer 1 `models` -> Layer 2 `project`/`grounding`/`parsing`/`sources`/`verifier`/`storage` -> Layer 3 `agents`/`modeling` -> Layer 4 `service` -> Layer 5 `api`/`cli`).

### Target Files to Create/Modify

#### Phase 1 — Backend, Prover, CLI & Contracts (Ordered Bottom-Up)

1. [`src/opendv/models/wire_dtos_visibility.py`](../../src/opendv/models/wire_dtos_visibility.py) (Create)
   * **Type / Scope:** Layer 1 Pydantic `StrictModel` DTOs (`extra="forbid"`).
   * **Proposed Changes:** Define all visibility response/request DTOs (`FreshnessEnvelope`, `PageMeta`, `TableIndexPageResp`, `OntologyGlossaryResp`, `OntologyConceptSummary`, `OntologyConceptsPageResp`, `OntologyConceptDetailResp`, `VaultEntitySummary`, `VaultEntitiesPageResp`, `VaultEntityDetailResp`, `VaultLineageResp`, `VaultScorecardResp`, `VaultFragilityResp`, `SampleProofReq`, `SampleProofResp`) plus all 12 nested sub-DTOs (`ConceptAttrSpec`, `ConceptRelSpec`, `TableBindingSpec`, `EntityColumnSpec`, `LineageNodeSpec`, `LineageEdgeSpec`, `LineageRowSpec`, `ScorecardCheckRow`, `ConstraintFragilityItem`, `EvoGuaranteeItem`, `SampleProofTableTrace`, `SampleRowLineageLink`) from Section 2, reusing the closed `36-ErrorCode` catalog.

2. [`src/opendv/models/wire_dtos_vault.py`](../../src/opendv/models/wire_dtos_vault.py) (Modify)
   * **Type / Scope:** Layer 1 Wire DTOs.
   * **Proposed Changes:** Import `FreshnessEnvelope` and add `freshness: FreshnessEnvelope | None = None` to `VaultStatusResp`.

3. [`src/opendv/project/spi.py`](../../src/opendv/project/spi.py), [`src/opendv/project/stores/_sqlite_ddl.py`](../../src/opendv/project/stores/_sqlite_ddl.py) & [`src/opendv/project/stores/runtime_sqlite.py`](../../src/opendv/project/stores/runtime_sqlite.py) (Modify)
   * **Type / Scope:** Layer 2 Volatile `RuntimeCoordinationStore` / `.runtime/runtime.sqlite` Only (`ProjectStore` / `project.sqlite` / `ArtifactKind` remain untouched).
   * **Proposed Changes:** Add `sample_proof_cache (project_id, cache_key, wave_id, vault_ir_sha256, payload_json, updated_at, PRIMARY KEY (project_id, cache_key))` and `wave_verify_receipts (project_id, wave_id, ir_sha256, report_json, verified_at, PRIMARY KEY (project_id, wave_id, ir_sha256))` tables in `_sqlite_ddl.py` (`RUNTIME_DDL`) with idempotent `user_version` `1 -> 2` migration inside `ensure_wal_schema()`, implement `get_sample_proof` / `upsert_sample_proof` / `get_verify_receipt` / `upsert_verify_receipt` on `RuntimeCoordinationStore` (`spi.py`) and `SqliteRuntimeStore` (`runtime_sqlite.py`), and include both tables in `purge_project_runtime_state()` (`runtime_sqlite.py:466`).

4. [`src/opendv/storage/sql_compiler/dml_builders.py`](../../src/opendv/storage/sql_compiler/dml_builders.py) (Modify) & [`src/opendv/storage/sql_compiler/entity_ddl.py`](../../src/opendv/storage/sql_compiler/entity_ddl.py) (Create)
   * **Type / Scope:** Layer 2 Single-Entity Scoped SQL Compiler Helper.
   * **Proposed Changes:** Re-export `build_sat_ghost_dml` (`_dml_common.py`) and `build_sat_load_dml` (`_sat_dml.py`) in `dml_builders.py`, and implement `compile_entity_scoped_sql(ir: CertifiedVaultIR, entity_name: str, *, dialect: DbtSqlDialect, locks: EvolutionLockSpec | None = None) -> EntityScopedSql` in `entity_ddl.py` using `get_dialect_profile(dialect)`, `assign_physical_aliases(ir, profile.target_id, locks=locks)`, `resolve_staging_hd_col_map(ir, max_ident_bytes=profile.max_ident_bytes)`, `planned_exclusion_sets(ir)`, and `is_pit_bridge_excluded(...)` (returning `scoped_dml=""` for DDL-only `Z0` Bronze/`Z1` Staging/`Z4` Marts and an annotated SQL comment stub for planned/excluded entities).

5. [`src/opendv/storage/prover/duckdb_prover.py`](../../src/opendv/storage/prover/duckdb_prover.py) (Modify) & [`src/opendv/storage/prover/sample_proof.py`](../../src/opendv/storage/prover/sample_proof.py) (Create)
   * **Type / Scope:** Layer 2 Bounded `:memory:` DuckDB Sample Prover Helper (accepts Layer-1 DTOs/dicts only; zero `project`/`sources`/`modeling`/`service` imports).
   * **Proposed Changes:** Extract module-level `open_duckdb_conn(memory_limit, threads)` in `duckdb_prover.py` and implement `run_entity_sample_proof(...)` in `sample_proof.py` compiling ONLY the `<= 20`-table dependency-closed neighborhood (`planned_exclusion_sets(ir)` excluded), reusing `open_duckdb_conn`, `scrub_prover_exception`, `_real_data_prover.project_pii_token_for_type`, and `edge_batches.{_synthesize_rows_for_table, decollide_masked_pii}` (`SYNTHETIC_EDGE` fallback when proving samples absent). Execute `Z0 -> Z1 -> Z2 -> Z3 -> Z4`, post-mask lineage-propagated PII + `IRField.is_pii` + `detect_pii_in_column_name` + `PII_TOKEN_RE`/`detect_pii_in_value` across every zone (`vw_*` included) to `<MASKED_PII>`, and write zero rows to `project.sqlite`.

6. [`src/opendv/service/settings_svc.py`](../../src/opendv/service/settings_svc.py) (Modify)
   * **Type / Scope:** Layer 4 Settings Governance Service.
   * **Proposed Changes:** Replace lines `271–279` in `_validate_snapshot_governance()` with `validate_business_context_hints(snap.business_context_hints)` wrapped to attach explicit `ErrorRemediation` (`400 SYNTAX_INVALID_ARGUMENT` >1500 tokens; `422 REDACTED_PLACEHOLDER_LEAK` PII).

7. [`src/opendv/service/workflows/_discovery_run_ctx.py`](../../src/opendv/service/workflows/_discovery_run_ctx.py) & [`src/opendv/service/workflows/_discovery_run.py`](../../src/opendv/service/workflows/_discovery_run.py) (Modify)
   * **Type / Scope:** Layer 4 Step 4 Coordinator Prompt Assembly (`_discovery_run.py` currently `4,934` `cl100k_base` tokens — keep strictly `< 5,000` by resolving `business_context_hints` via `_discovery_run_ctx.py` or extracting helper if needed).
   * **Proposed Changes:** Add `business_context_hints: str | None = None` to `format_step4_prompt()`, import `format_untrusted_business_context` from `opendv.modeling.token_utils`, and propagate `view.settings_snapshot.business_context_hints` from `_discovery_run.py:547-557` (`_execute_turn`). (Existing `_vault_requests.py:206-210, 353` already defaults Stage 3 hints.)

8. [`src/opendv/service/workflows/_vault_waivers.py`](../../src/opendv/service/workflows/_vault_waivers.py) & [`src/opendv/service/workflows/vault_svc.py`](../../src/opendv/service/workflows/vault_svc.py) (Modify)
   * **Type / Scope:** Layer 4 Waiver, Re-Verify & V8 Control Service.
   * **Proposed Changes:** Set `reject_stale_ir=True` on `submit_vault_waiver_op()` (`_vault_waivers.py:284-295`); persist wave-scoped `wave_verify_receipts` inside `verify_vault_for_wave()` (`_vault_waivers.py:89-128`); and allow `horizon-review` control for `prior_res.status in ("CERTIFIED_FAST", "CERTIFIED")` on open waves in `vault_svc.py:303`.

9. [`src/opendv/service/guided_translator.py`](../../src/opendv/service/guided_translator.py), [`src/opendv/service/_guided_cards.py`](../../src/opendv/service/_guided_cards.py) & [`src/opendv/service/_guided_errors.py`](../../src/opendv/service/_guided_errors.py) (Modify)
   * **Type / Scope:** Layer 4 Shared Plain-English Translator (`GuidedUxTranslator`).
   * **Proposed Changes:** Extend `GuidedUxTranslator` (`guided_translator.py`), `build_entities_and_explainers` (`_guided_cards.py`), and `GUIDED_MILESTONES` (`_guided_errors.py`) with `why_plain_english`/`query_hint_sql` explainers and structured Stage 2/3 milestones checked against `FORBIDDEN_GUIDED_JARGON`.

10. [`src/opendv/service/workflows/_visibility_freshness.py`](../../src/opendv/service/workflows/_visibility_freshness.py) (Create)
    * **Type / Scope:** Layer 4 Freshness & Stateless JSON Projection Helper.
    * **Proposed Changes:** Implement `compute_freshness_envelope()` comparing `waves.build_input_provenance()` against `active_ir_env.input_provenance` (+ `open_wave.certification_status`, preserving open wave ID/status during Wave `N+1` sealed fallback), plus stateless `json.loads` dict readers across committed ontology/IR/source payloads for Web and cold CLI speed at 10k-table scale.

11. [`src/opendv/service/workflows/_source_docs.py`](../../src/opendv/service/workflows/_source_docs.py), [`src/opendv/service/workflows/discovery_svc.py`](../../src/opendv/service/workflows/discovery_svc.py) & [`src/opendv/service/workflows/_visibility_ontology.py`](../../src/opendv/service/workflows/_visibility_ontology.py) (Create / Modify)
    * **Type / Scope:** Layer 4 Paginated Source Table Index & Ontology Visibility Read Models.
    * **Proposed Changes:** Add optional `q`, `source_id`, `limit`, `offset` filtering to `list_tables_index` (`_source_docs.py`, `discovery_svc.py`) returning `TableIndexPageResp` when paginated via stateless `json.loads` index scan without recomputing `cluster_tables()` per page; implement `get_ontology_glossary()`, `list_ontology_concepts()` (`layer="committed" | "staged"`, deterministic `cluster` / `source_origin` / `PATH_A1..B2` -> UI confidence tier), and `get_ontology_concept_detail()` in `_visibility_ontology.py`.

12. [`src/opendv/service/workflows/_visibility_vault.py`](../../src/opendv/service/workflows/_visibility_vault.py) (Create)
    * **Type / Scope:** Layer 4 Vault Visibility Read Models.
    * **Proposed Changes:** Implement `list_vault_entities()` (including `"sat_ext"` / `"sat_ai"` `dv_role`s and `planned_exclusion_sets(ir)` marking), `get_vault_entity_detail()` (`entity_ddl.compile_entity_scoped_sql` + `locks` + `guided_translator`), `get_vault_lineage()` (3-hop slice `<= 60` nodes, omitted `focus_entity` default, `<= 200` capped `unmapped_columns`/`omitted_columns` + counts), `get_vault_scorecard()` (static `_V1_V5_RULE_CATALOG` + lightweight `VerifierContext` with `policy=view.settings_snapshot.cegar_policy` skipping proving-sample/MinHash I/O + `run_v1_to_v6_gates(..., prover=None, include_v6b=True)` for `V1–V5` & `ONT-AP-001..005`, `DV-AP-001..010, 012`, plus wave-matched `cegar_result` / `wave_verify_receipts` for `V6` `DV-DYN-001..015` + Batch-3 `DV-AP-011` returning `SKIPPED` when absent after import), and `get_vault_fragility()` (Tier A calling `opendv.modeling.prompts.scan_fragility_surface` + `EVO-01..08` + `tier_b_v8_status` + `v8_run_id` + wave-matched `v8_verdict`).

13. [`src/opendv/service/workflows/_visibility_proof.py`](../../src/opendv/service/workflows/_visibility_proof.py) (Create)
    * **Type / Scope:** Layer 4 Proof Orchestration & Volatile `runtime.sqlite` Cache.
    * **Proposed Changes:** Implement `async def run_sample_proof(...)` with a dependency-closed `<= 20`-table Hub+Links+Satellites slice (`planned_exclusion_sets(ir)` excluded, recording `truncated_neighbors`), `asyncio.to_thread` offload under a service-instance `asyncio.Semaphore(2)` shared across FastAPI and CLI, `scoped_proving_samples_digest` (`"none"` when `SYNTHETIC_EDGE` / no samples, else `sha256_jcs` of scoped sample rows), caching via `runtime_store.get_sample_proof` / `upsert_sample_proof` keyed by `(wave_id, vault_ir_sha256, scope_type, sorted_scope_ids, sample_data_mode, max_rows_per_table, max_tables, scoped_proving_samples_digest)`, returning read-only cache (`STALE_CACHE_MISS` if uncached) on stale waves.

14. [`src/opendv/service/workflows/_vault_views.py`](../../src/opendv/service/workflows/_vault_views.py) (Modify)
    * **Type / Scope:** Layer 4 Vault Status Projection.
    * **Proposed Changes:** Populate `VaultStatusResp.freshness` using `compute_freshness_envelope()`, and match `step6_runs` to `eff_wave` via `cegar_result.wave_number == eff_wave.wave_number` (falling back to latest active run checkpoint only for `OPEN` waves).

15. [`src/opendv/service/_app_service_visibility.py`](../../src/opendv/service/_app_service_visibility.py) (Create) & [`src/opendv/service/app_service.py`](../../src/opendv/service/app_service.py) (Modify)
    * **Type / Scope:** Layer 4 Thin Service Mixin & Facade (`app_service.py` is currently `4,994` `cl100k_base` tokens — extract `_app_service_visibility.py` AND move glossary/source helper boilerplate out of `app_service.py` so it stays comfortably `< 4,700` tokens while preserving `test_adapter_thinness.py`).
    * **Proposed Changes:** Add thin delegation methods for the 9 visibility routes, async `run_sample_proof` semaphore holder, and paginated `list_tables_index` passthrough.

16. [`src/opendv/api/_routes_visibility.py`](../../src/opendv/api/_routes_visibility.py) (Create), [`src/opendv/api/_routes_sources.py`](../../src/opendv/api/_routes_sources.py), [`src/opendv/api/routes_workflows.py`](../../src/opendv/api/routes_workflows.py), [`src/opendv/api/server.py`](../../src/opendv/api/server.py), [`src/opendv/api/_security.py`](../../src/opendv/api/_security.py) & [`src/opendv/api/sse.py`](../../src/opendv/api/sse.py) (Modify)
    * **Type / Scope:** Layer 5 FastAPI Routers, SPA Mount, Security & SSE.
    * **Proposed Changes:** Mount 9 visibility routes under `/api/v1/projects/{project_id}/...` (`sample-proof` route `async def`); update `_routes_sources.py:120-125` `response_model=list[TableIndexEntry] | TableIndexPageResp`; register `"/guide"`, `"/guide/{rest:path}"`, `"/step"`, and `"/step/{rest:path}"` (plus `".md"` MIME entry if served; `".json"` already exists) in `server.py`; emit full HTML CSP header (`worker-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'`) in `_security.py` (check `< 5,000` tokens); and wrap pre-stream (`lines 64-65`) + polling (`lines 78-93`) synchronous calls in `asyncio.to_thread` inside `sse.py`.

17. [`src/opendv/cli/_client_visibility.py`](../../src/opendv/cli/_client_visibility.py) (Create) & [`src/opendv/cli/_client.py`](../../src/opendv/cli/_client.py) (Modify)
    * **Type / Scope:** Layer 5 Dual-Mode CLI Client.
    * **Proposed Changes:** Add in-process (`asyncio.run` for async `run_sample_proof`) and HTTP (`--api-url`) client methods for all 9 visibility endpoints and paginated `evidence/tables/index`.

18. [`src/opendv/cli/_commands_glossary_cli.py`](../../src/opendv/cli/_commands_glossary_cli.py) (Modify)
    * **Type / Scope:** Layer 5 CLI Command (`ontology glossary`).
    * **Proposed Changes:** Extend `_MODE2_GLOSSARY_ACTIONS` with `"show"` for `opendv ontology glossary --action show --project <id>`, handling `action == "show"` **before** `_validate_non_blank(expected_sha256, ...)` (`line 274`) so `--expected-sha256` is not required on read.

19. [`src/opendv/cli/_commands_visibility.py`](../../src/opendv/cli/_commands_visibility.py) (Create), [`src/opendv/cli/commands_workflows.py`](../../src/opendv/cli/commands_workflows.py) & [`src/opendv/cli/export_contracts.py`](../../src/opendv/cli/export_contracts.py) (Modify)
    * **Type / Scope:** Layer 5 Typer Subcommands & Contract Mapper (keep implementations in `_commands_visibility.py` so `commands_workflows.py` stays `< 5,000` tokens).
    * **Proposed Changes:** Register 8 new CLI subcommand paths (`ontology concepts list`, `ontology concepts show`, `vault entities list`, `vault entities show`, `vault lineage`, `vault scorecard`, `vault fragility`, `vault sample-proof`) with exact Section 3 flags, `--json` `CliEnvelope` + plain-text formatters, and register all 8 HTTP mappings in `_CLI_HTTP_ROUTES` inside `export_contracts.py` (keeping `< 5,000` tokens).

20. [`schemas/v2/openapi.json`](../../schemas/v2/openapi.json), [`schemas/v2/cli-spec.json`](../../schemas/v2/cli-spec.json), [`docs/16-cli-reference.md`](../16-cli-reference.md) & [`web/src/api/types.generated.ts`](../../web/src/api/types.generated.ts) (Modify)
    * **Type / Scope:** Generated Contract & Reference Artifacts.
    * **Proposed Changes:** Regenerate zero-drift OpenAPI, CLI spec, CLI reference Markdown, and TypeScript client types after Phase 1.

#### Phase 2 — Frontend Cutover, Build-Time `/guide` & Atomic Test Migration (`web/`)

21. [`web/src/api/openapi.ts`](../../web/src/api/openapi.ts) & [`web/src/api/client.ts`](../../web/src/api/client.ts) (Modify)
    * **Type / Scope:** Frontend Typed API Client.
    * **Proposed Changes:** Re-export generated visibility + glossary DTOs (`GlossaryApproveReq`, `GlossaryRejectReq`, `GlossaryConfirmReq`, `GlossaryApproveResp`, `TableIndexPageResp`), add `API_ROUTES` entries + `api.listTablesIndexPage`, 9 visibility wrappers, and glossary methods (`getOntologyGlossary`, `bootstrapGlossary`, `approveGlossary` sending `If-Match`, `rejectGlossary`, `confirmGlossary`) while preserving `api.listTablesIndex` signature.

22. [`web/src/store/visibilitySelectors.ts`](../../web/src/store/visibilitySelectors.ts) & [`web/src/store/visibilitySlice.ts`](../../web/src/store/visibilitySlice.ts) (Create) + [`web/src/store/selectors.ts`](../../web/src/store/selectors.ts), [`web/src/store/runActions.ts`](../../web/src/store/runActions.ts) & [`web/src/store/projectStore.ts`](../../web/src/store/projectStore.ts) (Modify)
    * **Type / Scope:** Zustand Store, SSE Narration State & URL Routing (`selectors.ts` currently `4,679` tokens and `projectStore.ts` `4,708` tokens — keep new visibility/pagination/freshness state in `visibilitySlice.ts` & `visibilitySelectors.ts` so every module stays `< 5,000` tokens).
    * **Proposed Changes:** Parse `/`, `/guide`, `/projects/:id`, `/projects/:id/{setup,concepts,vault,export}`, `/projects/:id/runs/:rid?`, and `/settings?tab=provider|secrets|mcp`; preserve unsaved state across `/guide`; redirect `/projects/:id/step/1..7`, `/projects/:id/explorer`, and `/step/*` (updating `buildSwitcherTargetUrl` fallback at `selectors.ts:191` from `/step/1`); remove monolithic `getOntologyBundle()` / `getVaultIr()` calls from `hydrateProjectShell()`, `routeNeedsIr()`, and `refreshStep6PostFinish()`; separate structured milestone array from `THOUGHT_DELTA`/`TEXT_DELTA` `SSE_RING_MAX` in `runActions.ts`; and enforce one active SSE stream per tab.

23. [`web/src/App.tsx`](../../web/src/App.tsx) (Modify)
    * **Type / Scope:** Top-Level Workbench Shell (`4,593` tokens currently — net-reduced as 8 legacy page imports are removed).
    * **Proposed Changes:** Wire Projects Landing (`/`), lazy-loaded `/guide` route, Project Hub + 4-stage Header, Project Switcher dropdown, topbar **Guide** button, inline `AI Ready` badge, slide-over `Runs` (embedding `AgentIoDrawer`) / `Settings` drawers synced with URL, `Export / Import` modal, and native `<dialog>.showModal()` unsaved-changes confirmation.

24. [`web/src/pages/ProjectsLandingPage.tsx`](../../web/src/pages/ProjectsLandingPage.tsx) (Create)
    * **Type / Scope:** Projects Directory (`/`).
    * **Proposed Changes:** Local project list (`GET /projects`), Create Project dialog, Starter Pack loader, `.opendv.zip` Import preview, and `"New to Open-DV? Read Introduction"` / `"Technical Whitepaper"` links.

25. [`web/src/pages/ProjectHubPage.tsx`](../../web/src/pages/ProjectHubPage.tsx) (Create)
    * **Type / Scope:** Day-2 Project Hub (`/projects/:id`).
    * **Proposed Changes:** Auto-forward empty new projects to `/setup`; show Release status, 4-stage freshness strip, locked keys, and Wave N+1 evolution CTAs.

26. [`web/src/pages/SetupDataPage.tsx`](../../web/src/pages/SetupDataPage.tsx) (Create) & [`web/src/components/HarnessReadinessCard.tsx`](../../web/src/components/HarnessReadinessCard.tsx), [`web/src/components/Step3bScanView.tsx`](../../web/src/components/Step3bScanView.tsx), [`web/src/components/SourceRecoveryDialogs.tsx`](../../web/src/components/SourceRecoveryDialogs.tsx) (Modify)
    * **Type / Scope:** Stage 1 Page & Inline Onboarding/Document Adapters.
    * **Proposed Changes:** Compose `HarnessReadinessCard` (adding `collapsible?: boolean; onSettingsSaved?: () => void`), 3 domain modes, single `business_context_hints` box (`400`/`422` remediation display), paginated 10k-table/doc catalog (`api.listTablesIndexPage`), unified table/doc right preview pane, and clean inline prop interfaces on `Step3bScanViewProps` (`inline?: boolean; docMap?: DocumentMap; ...`) and `SourceRecoveryDialogsProps` (removing un-selected `useProjectStore()` destructuring).

27. [`web/src/pages/BusinessConceptsPage.tsx`](../../web/src/pages/BusinessConceptsPage.tsx) (Create)
    * **Type / Scope:** Stage 2 Page (`/projects/:id/concepts?tab=explorer|evidence|holds`, plus `?tab=graph` deep-link).
    * **Proposed Changes:** Compose `MilestoneNarratorBar` (`POST /ontology/runs/{rid}/controls`), **Ask FIBO** trigger (`AskFiboDrawer`), `"N unsaved edits — Validate & Save"` bar (retiring dual `draftChannel` commits), and 3 flat tabs (`OntologyExplorerTab` embedding `FocusedConceptGraphPanel`, `ExtractedEvidenceTab`, and `Step4HoldPanels.DraftGlossaryPanel` binding `If-Match`/`expected_draft_sha256` to `POST /ontology/glossary/{approve,reject,confirm}`).

28. [`web/src/pages/VaultModelPage.tsx`](../../web/src/pages/VaultModelPage.tsx) (Create)
    * **Type / Scope:** Stage 3 Page (`/projects/:id/vault?tab=model|scorecard|fragility|proof`).
    * **Proposed Changes:** Display stale-wave banner + 1-click **Rebuild Vault** CTA (`is_stale`), `ModelingStrategyDialog`, Build Policy selector (`Balanced`, `Checks Only`, `Quick`, `Strict`), `MilestoneNarratorBar`, and 4 flat proof lenses (`VaultZoneExplorerTab`, `VaultScorecardTab`, `VaultFragilityTab`, `SampleRowProofTab`).

29. [`web/src/pages/CompileExportPage.tsx`](../../web/src/pages/CompileExportPage.tsx) (Create) & [`web/src/components/TargetDdlPanel.tsx`](../../web/src/components/TargetDdlPanel.tsx), [`web/src/components/WaveSealBar.tsx`](../../web/src/components/WaveSealBar.tsx) (Modify)
    * **Type / Scope:** Stage 4 Page & Export Components.
    * **Proposed Changes:** Render grouped `STATIC_11_TARGETS`, pass all 8 `DbtSqlDialect` values via `StorageCompileReq`, add per-file DDL search in `TargetDdlPanel.tsx`, update `WaveSealBarProps` & replace `WaveSealBar.tsx:31` `window.confirm` with native `<dialog>.showModal()`, and import pure helpers from [`web/src/pages/step7Helpers.ts`](../../web/src/pages/step7Helpers.ts).

30. [`web/src/components/EvidencePreviewPane.tsx`](../../web/src/components/EvidencePreviewPane.tsx), [`web/src/components/ExtractedEvidenceTab.tsx`](../../web/src/components/ExtractedEvidenceTab.tsx), [`web/src/components/OntologyExplorerTab.tsx`](../../web/src/components/OntologyExplorerTab.tsx) (Create)
    * **Type / Scope:** Stage 2 Extraction Review & Catalog Components.
    * **Proposed Changes:** Shared `EvidencePreviewPane` calling `POST /api/v1/projects/{id}/ontology/citations/resolve` + `GET .../evidence/documents/{doc_id}/pages`; `ExtractedEvidenceTab` (`?layer=staged` paginated queue); and `OntologyExplorerTab` (cluster rail, `Source Origin` + grounding + lock filters, `50`/page pagination, 5-tab Concept Detail Inspector including `Focused Concept Graph` and read-only YAML slice via `YamlCodeEditor`).

31. [`web/src/components/VaultZoneExplorerTab.tsx`](../../web/src/components/VaultZoneExplorerTab.tsx), [`web/src/components/VaultScorecardTab.tsx`](../../web/src/components/VaultScorecardTab.tsx), `web/src/components/VaultFragilityTab.tsx` (superseded by [`VaultScoreTab.tsx`](../../web/src/components/VaultScoreTab.tsx) & [`VaultConstraintsTab.tsx`](../../web/src/components/VaultConstraintsTab.tsx)), [`web/src/components/SampleRowProofTab.tsx`](../../web/src/components/SampleRowProofTab.tsx) (Create)
    * **Type / Scope:** Stage 3 Proof Lens Components.
    * **Proposed Changes:** `Z0–Z4` zone filter chips + `+W00N` wave-delta toggle + per-entity Detail/DDL/IR inspector + `<= 60`-node 3-hop lineage toggle; Rule Scorecard (`V1–V6b` + `V6` `DV-DYN-001..015` / `DV-AP-011`) with inline **Waive Rule** (`!is_stale`) & **Re-Verify (`V6`)** CTA; Tier-A Constraint Fragility + opt-in Tier-B `V8` trigger (`POST /runs/{v8_run_id}/controls` `"horizon-review"` when `NOT_RUN`, rebuild cue when `EXPIRED_RUNTIME`); and Sample-Row Proof trace viewer.

32. [`web/src/components/ModelingStrategyDialog.tsx`](../../web/src/components/ModelingStrategyDialog.tsx) & [`web/src/components/MilestoneNarratorBar.tsx`](../../web/src/components/MilestoneNarratorBar.tsx) (Create)
    * **Type / Scope:** Modeling Strategy & Live Run Chrome Components.
    * **Proposed Changes:** Native `<dialog>` for `ModelingPreferences` (`7` strategies + strict `disabled_v6b_blocks` lock) plus `real_row_proving`/`proving_sample_rows` (`V6`); compact `MilestoneNarratorBar` with Active-Run Controls & explicit-unit Budget Meter linked to `Runs`.

33. [`docs/guide/introduction.md`](../guide/introduction.md) & [`docs/guide/technical-whitepaper.md`](../guide/technical-whitepaper.md) (Create)
    * **Type / Scope:** Canonical Offline Guide & Whitepaper Markdown (Shared Source for Track 1 & Track 2).
    * **Proposed Changes:** Author plain-English Introduction and full Technical Whitepaper outside `web/src/` so `< 5,000`-token TypeScript budgets remain intact and Track 2 (`apps/opendv-website/`) reuses identical prose.

34. [`web/src/build-static.ts`](../../web/src/build-static.ts) (Modify) & [`web/src/pages/GuidePage.tsx`](../../web/src/pages/GuidePage.tsx), [`web/src/components/GuideMarkdownView.tsx`](../../web/src/components/GuideMarkdownView.tsx), [`web/src/components/GuideDiagrams.tsx`](../../web/src/components/GuideDiagrams.tsx) (Create)
    * **Type / Scope:** Zero-Dependency Build-Time Markdown AST Compiler & Lazy `/guide` View.
    * **Proposed Changes:** Compile `docs/guide/*.md` at build time inside `web/src/build-static.ts` (zero npm dependencies; AST JSON blocks `{ kind, level?, id?, text?, items?, rows?, language? }` + `toc[]`) into `src/opendv/api/static/assets/guide/{intro,whitepaper}.json` served by FastAPI `/assets/{asset_path:path}`; render lazily in `GuidePage.tsx` with sticky ToC, `"← Back to Workspace"`, strict URL allowlist (`https:`, `http:`, `/`, `#` only, zero `dangerouslySetInnerHTML`), and inline WCAG-AA SVG architecture diagrams (`GuideDiagrams.tsx`).

35. [`web/src/components/ExportImportModal.tsx`](../../web/src/components/ExportImportModal.tsx), [`web/src/components/RunControlDialog.tsx`](../../web/src/components/RunControlDialog.tsx), [`web/src/components/Step4HoldPanels.tsx`](../../web/src/components/Step4HoldPanels.tsx), [`web/src/components/AskFiboDrawer.tsx`](../../web/src/components/AskFiboDrawer.tsx), [`web/src/pages/RunExplorerPage.tsx`](../../web/src/pages/RunExplorerPage.tsx), [`web/src/pages/SettingsHub.tsx`](../../web/src/pages/SettingsHub.tsx), [`web/src/styles/tokens.css`](../../web/src/styles/tokens.css) (Modify)
    * **Type / Scope:** Drawer Chrome, Native Dialogs, Legacy Link Fixes & AA Tokens.
    * **Proposed Changes:** Replace `/step/` / `explorer` navigation references in `RunExplorerPage.tsx` and `ExportImportModal.tsx`; add `DraftGlossaryPanel` (`ontology: OntologyGlossaryResp`, `onApprove(yaml, sha)`, `onReject(feedback)`, `onConfirm(sha)`) in `Step4HoldPanels.tsx`; support optional `ontologyRunsControls` / `runsControls` step binding in `RunControlDialog.tsx`; support read-only concept suggestion handoff in `AskFiboDrawer.tsx`; embed `Runs` (`AgentIoDrawer` retained here) and `Settings` (`provider|secrets|mcp`) cleanly in drawers; enforce `<dialog>.showModal()`; and add AA tokens for `<mark>`, zone chips, cluster rails, and `/guide`.

36. **Delete Legacy Files:** `web/src/pages/Step1Scope.tsx`, `web/src/pages/Step2Sources.tsx`, `web/src/pages/Step3Preview.tsx`, `web/src/pages/Step4Discovery.tsx`, `web/src/pages/Step5Explorer.tsx`, `web/src/pages/Step6Vault.tsx`, `web/src/pages/Step7Storage.tsx`, `web/src/pages/DVSchemaExplorerPage.tsx`, `web/src/components/ArchitectObservatory.tsx`, `web/src/components/GuidedReadinessBrief.tsx`, `web/src/components/Step5CatalogKeyTier.tsx`, `web/src/components/Step5DiffAntiPattern.tsx`, `web/src/components/CitationInspectorDrawer.tsx` (relocating/preserving `normalizeAlgA9bText` inside `EvidencePreviewPane.tsx` if needed) + **Atomic Test Update:** [`web/tests/store.test.ts`](../../web/tests/store.test.ts), [`web/tests/guided_ui.test.ts`](../../web/tests/guided_ui.test.ts), [`web/tests/steps1_4.test.ts`](../../web/tests/steps1_4.test.ts), [`web/tests/phase3_export_seal.test.ts`](../../web/tests/phase3_export_seal.test.ts) (Modify)
    * **Type / Scope:** Legacy File Retirement (formatted as plain code paths, never relative links checked post-deletion) + Atomic Test Import Migration.
    * **Proposed Changes:** Delete retired legacy files atomically alongside rewriting `steps1_4.test.ts` (to Stage 1 `SetupDataPage` + Stage 2 `BusinessConceptsPage` + `EvidencePreviewPane`), `guided_ui.test.ts` (to Stage 3 `VaultModelPage` + Stage 4 `CompileExportPage`), `store.test.ts` (`/projects/:id/step/1..7` & `/step/*` redirects + zero eager `getOntologyBundle`/`getVaultIr`), and `phase3_export_seal.test.ts` (adding happy-dom `HTMLDialogElement.prototype.showModal`/`close` polyfills + confirming `<dialog>` seal flow instead of `winObj.confirm`).

#### Phase 3 — New Tests, Architecture Gates & Documentation Sync

37. [`tests/api/test_visibility_routes.py`](../../tests/api/test_visibility_routes.py) (Create)
    * **Type / Scope:** Backend API Integration, Security & 10k-Scale Payload Tests.
    * **Proposed Changes:** Verify all 9 visibility endpoints, paginated `/evidence/tables/index` (`TableIndexPageResp` vs unpaginated `list[TableIndexEntry]`) and `?layer=staged` concepts, `FreshnessEnvelope` (`build_input_provenance`), eager `400`/`422` `business_context_hints` checks with `remediation`, Stage 2 hint propagation, stale `reject_stale_ir=True` waiver guard, stale `STALE_CACHE_MISS` replay, `verify_vault` persistence + deterministic `V1–V5`/`V6b` scorecard (`V6` & `DV-AP-011` `SKIPPED` on imported `.opendv.zip`), `horizon-review` on `CERTIFIED` & `CERTIFIED_FAST`, wave-scoped `VaultStatusResp.cegar_result`, HTML CSP headers (`_security.py`), `/guide` & `/step/*` SPA HTML responses (`server.py`), `SseStreamAdapter` async thread offload (`sse.py`), and 10k-table / 2,840-concept response payload bounds (`<= 150 KB` page JSON, zero monolithic IR/ontology transfers).

38. [`tests/cli/test_visibility_cli_parity.py`](../../tests/cli/test_visibility_cli_parity.py) (Create)
    * **Type / Scope:** CLI Parity Tests.
    * **Proposed Changes:** Test `opendv ontology glossary --action show`, `opendv ontology concepts {list,show}`, and `opendv vault {entities list,entities show,lineage,scorecard,fragility,sample-proof}` across in-process (`--project <id>` without `--expected-sha256`) and `--api-url` modes (`--json` and plain output).

39. [`tests/storage/test_sample_proof_prover.py`](../../tests/storage/test_sample_proof_prover.py) (Create)
    * **Type / Scope:** Layer-2 DuckDB Prover & Scoped DDL Tests.
    * **Proposed Changes:** Assert `entity_ddl.py` across `Z0–Z4` (with `locks` + `planned_exclusion_sets`); assert `sample_proof.py` `:memory:` bounds (`<= 15` rows/table, `<= 20` dependency-closed tables + `truncated_neighbors`, `128MB`, `10s` interrupt), `<MASKED_PII>` pre-cast/post-masking across all zones (`vw_*` included), `SYNTHETIC_EDGE` fallback when proving samples absent, `SqliteRuntimeStore` `sample_proof_cache` isolation/purge + `user_version` migration, and zero writes to `project.sqlite`.

40. [`tests/architecture/test_schema_sync.py`](../../tests/architecture/test_schema_sync.py) (Modify)
    * **Type / Scope:** Architecture Contract Sync Test.
    * **Proposed Changes:** Update `len(cmd_paths)` from `76` to `84` and assert presence + HTTP route mappings of all 8 new visibility CLI subcommand paths.

41. [`tests/docs/test_m5_phase1_to_4_doc_sync.py`](../../tests/docs/test_m5_phase1_to_4_doc_sync.py) (Modify)
    * **Type / Scope:** Documentation Sync Architecture Test.
    * **Proposed Changes:** Update root-doc assertions from `"7-Step"`, `"DV Schema Explorer"`, and `"Project Workflow"` to match the 4-Stage + Day-2 Hub chrome; register `docs/designs/app-e2e-experience-redesign.md` and `docs/guide/{introduction,technical-whitepaper}.md` in `ACTIVE_V2_DOCS` while preserving all AA contrast, security, code-fence, and V1-supersession assertions.

42. [`web/tests/visibility_and_redesign.test.ts`](../../web/tests/visibility_and_redesign.test.ts) (Create)
    * **Type / Scope:** Frontend Redesign Unit & DOM Tests (`bun test`).
    * **Proposed Changes:** Cover Projects Landing, Day-2 Hub auto-forward, legacy redirects, Stage 1 paginated table/doc preview toggle, Stage 2 `Ontology Explorer` + `Extracted Evidence` filters and `pendingOps`, Stage 3 Zone Explorer/DDL/IR/Scorecard/Waiver/Fragility/Sample-Row Proof + Stale banner, `/guide?tab=intro|whitepaper` JSON block rendering + sticky ToC + URL allowlist + preserved unsaved state, `ModelingStrategyDialog`, single-SSE stream guard, and zero `window.confirm`.

43. [`web/playwright.config.ts`](../../web/playwright.config.ts), [`web/e2e/live_smoke.ts`](../../web/e2e/live_smoke.ts) & [`web/e2e/uat_89.pw.ts`](../../web/e2e/uat_89.pw.ts) (Modify)
    * **Type / Scope:** Playwright Live & Full-Suite E2E Drivers (`playwright.config.ts` hosts `_UatMockHarness` over live `create_app`/`OpenDVService`).
    * **Proposed Changes:** Update mock harness scripts/routes if needed in `playwright.config.ts` and update E2E navigation assertions for Projects Landing -> Day-2 Hub -> 4 Stages (updating old zero-`tables/index` Step 2 probes), `/guide` direct load & refresh + ToC focus, legacy `/projects/:id/step/1..7` & `/step/*` redirects, keyboard accessibility, and native `<dialog>` focus trapping.

44. [`DESIGN.md`](../../DESIGN.md), [`AGENTS.md`](../../AGENTS.md), [`CLAUDE.md`](../../CLAUDE.md), [`README.md`](../../README.md), [`docs/designs/v2-workbench-ui-design.md`](v2-workbench-ui-design.md) & [`docs/designs/SITEMAP.md`](SITEMAP.md) (Modify)
    * **Type / Scope:** Architecture, Style & Navigation Documentation.
    * **Proposed Changes:** Update workspace navigation and UX chrome descriptions to Day-2 Hub + 4 Stages, and keep `docs/designs/SITEMAP.md` synchronized.

### Verification Plan

*   **Contract & Type Generation / Validation:**
    *   `uv run python -m opendv.cli.export_contracts`
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `uv run python scripts/generate_cli_reference.py`
    *   `cd web && bun run codegen`
*   **Static Analysis, Linting & Architecture Gates:**
    *   `uv run ruff check src tests`
    *   `uv run mypy src`
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast`
    *   `uv run pytest tests/architecture/ tests/docs/` (verifies 5-layer DAG imports, `< 5,000` `cl100k_base` token ceiling `D16`, closed `36-ErrorCode` catalog, `84`-command contract parity, and `ACTIVE_V2_DOCS` / relative-link sync)
*   **Backend Unit & Integration Tests:**
    *   `uv run pytest tests/api/test_visibility_routes.py tests/cli/test_visibility_cli_parity.py tests/storage/test_sample_proof_prover.py`
    *   `uv run pytest` (full backend regression suite)
*   **Frontend Build, Typecheck, Lint & Unit Tests:**
    *   `cd web && bun run typecheck`
    *   `cd web && bun run lint`
    *   `cd web && bun test tests`
    *   `cd web && bun run build` (verifies bundled SPA + `static/assets/guide/{intro,whitepaper}.json` output)
*   **E2E & Scale Verification:**
    *   `cd web && bun run test:e2e:live` (`live_smoke.ts` against built static bundle)
    *   `cd web && bun run test:e2e` (`uat_89.pw.ts` Playwright suite)
    *   Synthetic 10k-table / 2,840-concept deterministic assertions inside `tests/api/test_visibility_routes.py` (`<= 150 KB` paginated list responses, zero monolithic IR/ontology transfers, zero LLM calls on read lenses) and `:memory:` prover bounds/cache assertions inside `tests/storage/test_sample_proof_prover.py`.

--------------------------------------------------------------------------------

*Drafted with EGM*
