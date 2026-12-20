# Open-DV End-State User Experience & Scenario Guide (`4-Stage Workbench`)

> **Module:** `docs/32-v2-user-experience-and-scenario-guide.md` · **Revision:** v2.1.0 (2026-12-11)

> [!NOTE] **Clean-Sheet V2 & v2.1.0 Update:** Per-file `LOCAL_ONLY` (`do_not_send_to_agent`, `opendv.term_extractors`, `ExcludedSourceTombstone`) and V1 `opendvctl` / `/sessions` / `HttpOnly` cookie vault are **retired** in Open-DV V2; privacy enforcement uses `<MASKED_PII>` sample-value masking in prompts/logs, `sat_*_pii` satellite isolation, local Tesseract `OcrPageReceipt` + selective page inspection, `KeyringSecretStore` OS secret management (`opendv secrets`), and secret stripping in `.opendv.zip`. In `v2.1.0`, the UI is organized around the **4-Stage Workbench** (`Projects Landing`, `Project Hub`, `Setup`, `Concepts`, `Vault`, `Export`), built-in **Guide** (`/guide?tab=intro|whitepaper|glossary`), inline `TermHint` field definitions, **Run Explorer**, and **Settings**.

> **Audience:** Business Data Stewards, Domain Analysts, Enterprise Data Architects, Platform Engineers, and QA/UAT Teams.  
> **Companion Engineering Spec:** [31-v2-e2e-requirements-gaps-and-uat-spec.md](31-v2-e2e-requirements-gaps-and-uat-spec.md) · **Strategy Reference:** [30-enterprise-dv2-modeling-and-loop-engineering.md](30-enterprise-dv2-modeling-and-loop-engineering.md) · **Canonical Terms:** [ontology-lifecycle-glossary.md](guide/ontology-lifecycle-glossary.md)

---

## §1. Vision, Personas & Plain-English Artifact Glossary

Open-DV turns raw enterprise data (databases, Parquet/CSV feeds, policy documents, and inline domain rules) into a **certified, evolution-safe Data Vault 2.0 schema** that can materialize onto DuckDB locally, Databricks Unity Catalog, Apache Iceberg, Pure Parquet, dbt, or cloud warehouses — with **human clarity at every stage**.

### 1.1 Who Uses Open-DV & How the UI Adapts
- **Business Data Steward / Domain Analyst (`Default Guided View`):** Wants plain-English explanations (*"What is the AI doing right now? Why does this table exist? If I click Option A vs Option B, what locks forever vs stays flexible?"*), inline `TermHint` tooltips, and `/guide?tab=glossary` definitions without decoding compiler codes (`DV-DYN`, `BKCC`, `CDK`, `@toon_v1`).
- **Enterprise Data / Vault Architect (`1-Click Observatory View`):** Inspects FIBO SKOS matches, `"document_scan"` contradiction cards, bidirectional CodeMirror `ontology.yaml` + scalable visual preview, Data Vault `5-Zone (Z0–Z4)` topology, DuckDB counterexample rows, 5-dimension Critic rubrics, counterfactual Wave-2+ breakage stress tests, persisted `MODELING_DECISION` overrides, and zero-SQL `UniversalVaultSchemaIR v2.0`.
- **Platform / Analytics Engineer (`Stage 4 Export & Unified opendv CLI`):** Controls target storage medium (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`), runs safe **Incremental Migrations (`Wave K -> Wave N`)** or **Full Regenerations**, manages keyring secrets (`opendv secrets`), and automates CI/CD via unified `opendv` (`119` subcommands across `17` entries) + `.opendv.zip` portability.

### 1.2 End-to-End 4-Stage Workbench & Internal 7-Step Journey Overview

```mermaid
flowchart LR
  HUB["0. Projects Landing & Project Hub<br/>(/ · /projects/:id)"] --> ST1["1. Setup & Data<br/>(/setup · Steps 1-3: Attach, OCR Queue, Catalog)"]
  ST1 --> ST2["2. Business Concepts<br/>(/concepts · Steps 4-5: Doc Scan, Glossaries, Graph A)"]
  ST2 --> ST3["3. Vault Model & Proof<br/>(/vault · Step 6: CEGAR Z0-Z4, Preview, Decisions)"]
  ST3 --> ST4["4. Compile & Export<br/>(/export · Step 7: 11 Targets, Seal Wave, .opendv.zip)"]
```

### 1.3 Plain-English Artifact Glossary (Every Artifact Users Encounter)

| User-Facing Concept | Storage Inside `.opendv/projects/<id>/` | What It Is & Why It Matters | Do Users Edit It Manually? |
| :--- | :--- | :--- | :--- |
| **Durable Project State** | `project.sqlite` (5 SQLite WAL tables, `23` closed `core.*` `ArtifactKind`s) | Permanent source of truth: attached source configs (`0` secrets), ontology versions, `VaultSchemaIR v2.0`, `EvolutionLockSpec` locks, human decisions (`core.modeling_decision`, `core.horizon_assumption`), and `core.audit_log`. | Managed automatically (exportable as `Core` `.opendv.zip`). |
| **Volatile Runtime Coordination** | `../.runtime/runtime.sqlite` (`PRAGMA user_version = 4`, `7` tables) | Disposable workspace leases, run control signals, SSE logs, sample-proof caches, wave verify receipts, and Stage 3 candidate previews (`run_draft_previews`). | Managed automatically during live runs and cleared safely on purge. |
| **Evidence Profiles & Document Map** | `core.source_profile`, `core.document_map`, `core.concept_memory` | Deterministic schema stats (PK/FK/types, composite `arity 2..4` containment) and lossless document TOC/page maps + steward pinned/muted terms. | Curated cleanly in Stage 1 (`Sources` & `Catalog`). |
| **Catalog Descriptions & Sidecars** | `core.catalog_descriptions` (`CatalogDescriptionBundle`, mutable/freeze) | Per-source PII-stripped raw DB comments (`databricks_uc`, `duckdb`, `sqlite`, `parquet`) and normalized tabular sidecars (`CSV`, `XLSX <= 10 MiB`, `Markdown`); physical `SourceProfile` stays immutable. | Attached via Stage 1 or `--sidecar` / `--include-catalog-comments`. |
| **Pinned Domain Glossaries & Drafts** | `core.project_glossary`, `core.glossary_draft`, `core.glossary_patch` | Steward-approved domain glossaries (`<= 8 MiB` local) bootstrapped in Phase A (`HOLD_CHECKPOINTED`) or evolved additively in Wave 2 (`append_only` draft/patch audit), keeping `imported_unverified` on imports until `--action confirm`. | Reviewed visually in Stage 2 or approved via `opendv ontology glossary`. |
| **Conceptual Ontology (`Graph A`)** | `core.ontology` (`GraphAOntology` YAML/JCS) | Human-reviewed business contract: Concepts, definitions, FIBO matches, `ConceptTableBinding`, attributes, `target_link` Relationships, `3-Tier` key patterns, `target_reference_table` Enumerations, exclusions, and PII rules. | Edited visually or in Stage 2 CodeMirror `ontology.yaml`. |
| **DV Model, Decisions & Evolution Lock** | `core.vault_ir`, `core.modeling_decision`, `core.evolution_lock` | Physical Data Vault blueprint (`hub_*`, `lnk_*`, `sat_*`, `mas_*`, `esat_*`, `sal_*`, `ref_*`, `pit_*`, `brg_*`), durable Steward modeling directives, and Wave-1..K locks (`LOCK-W001`). | Synthesized by Stage 3; guided/overridden via **Decisions** tab (`opendv vault decisions`). |
| **Certified Schema IR** | `active_vault_ir_rev_id` (`VaultSchemaIR v2.0`) | Zero-SQL universal blueprint (`FIXED_BINARY(32)`, monotonic `field_id`s, `PredicateAST`, Zero/Ghost seeds, layout hints). | Output of Stage 3; compiled in Stage 4. |
| **Target Materialization** | `.runtime/` + `core.target_manifest` (`V001..V00N.sql`, `demo_vault.duckdb`) | Engine-specific DDL, Iceberg/Parquet/dbt outputs, and built-in local DuckDB demo database. Completely regenerable from `project.sqlite`. | Generated & executed in Stage 4 (`Export`). |
| **Portable Project Archive** | `<project>.core.opendv.zip` **(Default)** or `.full_demo.opendv.zip` | Signed zip package sharing projects safely across Git, teammates, or laptops with keyring secrets stripped (`0` secret leakage). | Exported/imported via Header, Landing, Stage 4, or CLI. |

---

## §2. Global Workspace Navigation, Settings Hub & Portable Sharing

### 2.1 Global Header Bar & Project Hub (`/`, `/projects/:id`)
Across the **4-Stage Workbench**, **Run Explorer**, **Guide**, and **Settings**:
- Top navigation displays **`open-dv`**, **Active Project Switcher Pill**, **`Project Hub`** (`/projects/:id`), the **4 Lifecycle Stages** (**`1. Setup`**, **`2. Concepts`**, **`3. Vault`**, **`4. Export`**), **`Run Explorer`** (`/projects/:id/runs`), **`Guide`** (`/guide?tab=intro|whitepaper|glossary`), **`Settings`** (`/settings`), and **`Export / Import`**.
- **Guide (`/guide?tab=intro|whitepaper|glossary`):** Bundled offline documentation tabs compiled cleanly into static JSON (`intro.json`, `whitepaper.json`, `glossary.json`) alongside inline **`TermHint`** popovers across Stage 2 and Stage 3 fields.
- Switching Projects in the dropdown swaps Sources, Ontology History, Stage 3 Wave Timeline, and Stage 4 Targets in place without losing work or contaminating another project's baseline.

### 2.2 Platform Settings Hub (`/settings`) & Databricks UC Setup
Before connecting remote warehouses or switching LLM providers, stewards/engineers configure workspace defaults in 3 clean tabs:
1. **`AI Agent Harness & CEGAR Policy`:** Choose execution provider (`agy`, `claude-cli`, `claude`, `gemini`), configure `stage1_max_concurrency` (`1..8`, default `2`), frontier critic tier (`ModelTier.FRONTIER_CRITIC`), `Budget Meter` defaults (`Turns · Tokens · Active Seconds`), and default Stage 3 CEGAR strictness (`Fast Dev`, `Balanced Enterprise` [default], `Strict Regulated`, `Symbolic-Only`).
2. **`Data Connections & Secrets`:** Store non-sensitive connection profiles (`host`, `http_path`, `default_catalog`, `default_schema`, `credentials_ref`), test connectivity, read the built-in **`How to Configure Databricks Unity Catalog`** guide (`CAN USE`, `GRANT USE CATALOG/SCHEMA/SELECT`, `'pii'='true'` column tags, `OPENDV_ALLOWED_HOSTS`, `uv sync --extra databricks`), and save tokens inside **`KeyringSecretStore`** (`opendv secrets` / `/api/v1/secrets` OS keyring vault, `0` plaintext written to disk or `.opendv.zip`).
3. **`External MCP, Adapters & Agent Packs`:** Inspect static `SOURCE_ADAPTERS`, `DocumentMapBuilder` readers, `11` Storage Targets, configured `ExternalMcpServerSpec` servers (including `approved_scan_pages` / `allow_unredacted_external_ocr` gates), and `6` single-format Markdown `SKILL.md` agent packs (`src/opendv/agents/packs/`).

*(Historical wireframes in `docs/archive/assets/unified-wizard/` reflect early layout studies; live `4-Stage Workbench` screens are served at `:8420`.)*

### 2.3 Portable Project Export & Import (`.opendv.zip` · `Core Project State` Default)
Accessible from the **Global Header**, **Landing / Setup**, **Stage 4 Footer**, or `opendv project export|import`:
- **Default Export Profile (`Core Project State` / `core_project_state`):** Confirmed default pre-selected everywhere across UI & CLI. Exports `project.sqlite` (with all `23` registered core artifact kinds except binary source blobs) — `source_profile`, `ontology`, `project_glossary`, `catalog_descriptions`, `vault_ir`, `evolution_lock`, `horizon_assumption`, `modeling_decision`, `ocr_receipt`, and `vault_waiver`. Perfect for Git and cross-team handoff.
- **Opt-In Demo Profile (`Full Self-Contained Demo` / `full_demo`):** Explicitly selectable when sending a ready-to-query local bundle; embeds `targets/duckdb_local/demo_vault.duckdb` (`ZIP_STORED`), generated `V001..V00N` / full SQL, and uploaded source files (`<= 250 MB`) so Stage 2 citations and Stage 4 real-data regeneration work out of the box.
- **Built-In Safety Shield:** Automatically strips all secret values (`credentials_ref: DATABRICKS_TOKEN` name kept only; `KeyringSecretStore` tokens stay on the host). On import into a new workspace, `zip_guard.py` validates ZIP traversal/ADS/decompression ratios & SHA-256 integrity, preserves historical glossary pins with `provenance="imported_unverified"` until steward runs `opendv ontology glossary --project <id> --action confirm --expected-sha256 <sha>`, resolves duplicate names (`am-ibor-2026-copy` or `409`), and marks Stages 1–4 **`READY_OFFLINE`** immediately (prompting to bind `DATABRICKS_TOKEN` in Settings *only* when live warehouse inspection is needed).

---

## §3. Stage-by-Stage User Experience Guide (`4-Stage Workbench`)

### Project Init & Hub (`/` and `/projects/:id`)
- **Objective:** Create a cleanly named Project scoped to a domain namespace, inspect Day-2 wave health (`FreshnessEnvelope`, pending runs, quick links), or resume/import an existing Project.
- **What the User Sees & Does:**
  - **New Project:** Enter `Project Name` (e.g., `am-ibor-2026`, or auto-slug), `Domain Namespace` (`^[a-z][a-z0-9_]{0,63}$`), and `domain_mode` (`fibo` [default], `glossary`, or `arbitrary`), picking `Blank (v0.0.0)`, `Workspace Seed`, or `Starter Pack` (with live Hub/Link preview).
  - **Resume or Import:** Select any saved project (`Namespace` + active wave pill), upload a `.yaml`/`.json`/`.ttl` ontology, or import a portable `.opendv.zip` archive.
- **Expected Output:** Project initialized under `.opendv/projects/<project_id>/project.sqlite` at `v0.0.0` (Blank) or `v1.0.0` (Seed/Pack/Import) with signed `core.audit_log` ledger.

---

### Stage 1 (`Setup & Data` · `/projects/:id/setup`) — Ingestion Queue, Local OCR & Harmonized Catalog
- **Objective:** Connect structured databases/files (`sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`) and unstructured policy documents/inline notes (`pdf`, `docx`, `md`, `txt`) with **zero AI cost**, process scanned PDFs via bounded local OCR, and inspect harmonized tables and pages before discovery.
- **What the User Sees & Does:**
  - **Async Multi-File Upload Queue & Concurrency Governance:** Uploading multiple files immediately clears the file picker, enqueues bounded background `upload_ingest` jobs (`stage1_max_concurrency` `1..8`, default `2`), streams progress over `/stage1/jobs/events` (`cancel`, `dismiss`, `retry`), and enforces `409 PROJECT_JOB_ACTIVE` mutual exclusion against concurrent Stage 2/3 runs.
  - **Structured Adapters, Sidecars & Secrets:** Attach files, DBs, or Databricks UC tables (with inline **Bind Secret Token** prompt for missing `KeyringSecretStore` entries), attach optional `--sidecar` dictionaries (`CSV`, hardened `XLSX <= 10 MiB`, strict `Markdown`), or toggle `--include-catalog-comments` (stored PII-stripped in `core.catalog_descriptions`).
  - **Policy Docs & Eager Local Tesseract OCR:** Upload PDFs/DOCX/MD or type inline notes. Scanned raster pages trigger bounded local Tesseract OCR (`OMP_THREAD_LIMIT=1`) when enabled (`POST .../stage1/ocr` or `auto_approve_ocr=true`), persisting `core.ocr_receipt` artifacts (`source_binary_sha256`-matched across document revisions) and failing closed on unapproved scanned pages.
  - **Harmonized `Sources` & Paginated `Catalog` (`/evidence/catalog`):** Browse 400+ tables cleanly with server-side pagination, filter by source/unprocessed/`needs_ocr`, inspect column shape stats (`PK`, `FK ➔ table.col`, multi-column `arity 2..4` containment), view lazy document outlines/pages (`skip_unapproved=true`), and pin/mute seeds in `core.concept_memory`.
- **Expected Output:** `core.source_profile`, `core.document_map`, `core.ocr_receipt`, `core.catalog_descriptions`, and zero plaintext secrets on disk.

---

### Stage 2 (`Business Concepts` · `/projects/:id/concepts`) — Document Scan, Grounding, Visual Glossary & 100% Column Accountability
- **Objective:** Discover, enrich, verify, and commit Canonical Business Concepts (`GraphAOntology`) across structured tables and policy documents before Stage 3 (`Vault Model & Proof`).
- **What the User Sees & Does:**
  - **Structured-Anchored Unstructured Enrichment (`#269`):** Runs deterministic `"document_scan"` over local `ParsedDocumentIR` (stripping repeating headers/footers, synthesizing topical windows, dropping PII blocks) -> extracts per-cluster `ClusterAnchorInventory` (`BlindSpotSignal`, safe enum literals) -> scores intact blocks via soft pooling + `cross_cutting_blocks` -> bounds scout inspection via `browse_documents` / `opendv ontology docs` (`<= 48 KiB`), verifies every verbatim quote synchronously through Gate `V4`, and classifies `EnrichmentDeltaBatch` proposals into `LOW_DESCRIPTIVE` vs. `HIGH_STRUCTURAL`.
  - **Domain Modes & Phase A -> Steward Hold -> Phase B (`arbitrary`):** In `fibo` (`2,240` classes), grounds exact/close SKOS matches (`>= 0.65`) vs. empirical Path B1 (`table.column` or `Doc p.#quote`); in `arbitrary`, drafts `BootstrapDraftOutput` (`0` server receipts) and pauses at `HOLD_CHECKPOINTED` (`glossary_approval`) until steward approves `PinnedGlossaryRevision`, then runs `Phase B` grounding (`MCP` or non-MCP `agy` auto-staging).
  - **Contradiction Staging & `--steward-control` (`structural | all | off`):** Automatically runs Checks 1–6 (`PII_DISMISSAL` hard-blocked everywhere; `PROSE_SCHEMA_CONTRADICTION`, `MISSING_ENTITY_CONCEPT`, `AMBIGUOUS_BOUNDARY`, `KEY_AUTHORITY_CONFLICT`, `RELATIONSHIP_CONTAINMENT_MISMATCH` staged cleanly as plain-English contradiction cards with clickable `(page_number, char_start, char_end)` Citation Drawers).
  - **Scalable Ontology Workbench (`Interactive Graph`, `Visual Glossary & Catalog`, `CodeMirror YAML`, `Scorecard & Diffs`):**
    - **`Visual Glossary` + Inline `TermHint`:** Clickable plain-English inspector and hover glossary definitions for every Graph A field (`concept_name`, `target_link`, `key_authority_patterns`, `target_reference_table`, `column_exclusions`).
    - **`100%` Column Accountability Gate:** Reconciles every discovered source column (`mapped` via `ConceptTableBinding` or explicitly `omitted` via `ColumnExclusionSpec` with human sign-off), blocking silent column drops.
    - **Tentative `r8` Relationship Confirmation & CodeMirror YAML (`Ctrl/Cmd+S` / `onBlur`):** Review tentative relationships, inspect `ONT-AP-001..005` warnings (`[↻ Apply Refactor]` / `[✓ Sign Steward Waiver]`), and commit atomic CAS `OntologyDelta` updates (`core.ontology`).
- **Expected Output:** Immutable committed `GraphAOntology` revision pinned on the active open wave, ready for Stage 3.

---

### Stage 3 (`Vault Model & Proof` · `/projects/:id/vault`) — 3-Loop CEGAR, Live Progress, Preview & Decisions
- **Objective:** Synthesize, verify, repair, anti-pattern-harden, and future-proof a **storage-agnostic `VaultSchemaIR v2.0`** strictly for the active Project — keeping stewards informed in plain English (`Guided View`) while giving architects white-box telemetry (`Observatory View`).
- **What the User Sees & Does:**
  - **Bound Project State, Strategy & Policy Presets:** Displays `Ontology vX.Y.Z` + `Attached Sources` + `Wave N` timeline (`Wave 1 Cold Start` or `🔒 Auto-Bound Evolution Lock`), strategy switches (`ModelingPreferences`), and `CegarPolicy` (`Fast Dev`, `Balanced Enterprise` [default], `Strict Regulated`, `Symbolic-Only`).
  - **Live Progress Telemetry (`ModelingProgressPayload`), Draft `/preview` & `Guided ⇄ Observatory`:**
    - `Guided` shows the **4-Milestone Journey Bar** (`Confirm Scope & Rigor` -> `AI Drafts & Self-Tests Schema` -> `Review Key Business Choices` -> `Readiness Brief`), plain-English Cause-and-Effect Narrator, `"Why Does This Table Exist?"` inspector, and **Consequence-Driven Decision Coach** (`🔒 Permanent Lock-In` vs. `🟢 Flexible Additive`, 2-row sample preview).
    - `Observatory` streams live phase/attempt/defect-energy progress (`ModelingProgressPayload` over `/events`), loads transient read-only **`Z0–Z4` Candidate Graph** previews (`GET .../runs/{rid}/preview` backed by `.runtime/runtime.sqlite` `run_draft_previews`), displays `D6`-masked DuckDB counterexamples (`V6`), `V6b` anti-patterns (`ONT-AP-001..005`, `DV-AP-001..012`), and mid-loop controls (`Pause`, `Queue Hint`, `Accept Best`).
  - **Generalized Interrupts (`V8` Horizon & Holds) & `Decisions` Tab (`core.modeling_decision`):**
    - Generalized interrupt envelopes (`interrupt_id`, `resume_payload`) resolve both L3 key ambiguities and opt-in Gate `V8` counterfactual Horizon Critic findings (`BRK-01..08`, warm restart saving `core.horizon_assumption`).
    - Dedicated **Decisions Tab** (`opendv vault decisions {list,create,revise,revoke}`) lets stewards author, edit, or revoke durable `ACTIVE` modeling directives with token-budget meter and stale-certification rebuild cues.
- **Expected Output:** Certified **zero-SQL `VaultSchemaIR v2.0`** + non-breaking evolution locks persisted cleanly in `project.sqlite`.

---

### Stage 4 (`Compile & Export` · `/projects/:id/export`) — 11 Targets, Wave Seal, Local DuckDB & `.opendv.zip`
- **Objective:** Materialize the certified `VaultSchemaIR v2.0` cleanly onto any storage target — migrating existing deployed waves additively or regenerating cleanly from scratch — execute verified local DuckDB queries, and seal waves explicitly.
- **What the User Sees & Does:**
  - **Target Engine & Mode Selector (`11` Targets):** Choose **DuckDB Local**, **Databricks UC**, **Snowflake**, **PostgreSQL**, **BigQuery**, **SQL Server / Fabric**, **Redshift**, **ClickHouse**, **Apache Iceberg**, **Pure Parquet**, or **dbt / AutomateDV**, and switch **`Incremental Migration`** (`V002__wave_2_incremental.sql`, zero destructive `ALTER`/`DROP` on sealed Raw Vault tables) vs. **`Full Schema Regeneration`**.
  - **Verified Receipts, DuckDB Query Runner & Explicit Wave Seal:** Inspect generated SQL/manifests (`TargetEvalGate`), click **`Apply Migration to duckdb_local`**, query materialized views (`SELECT ... FROM information_mart.vw_*`) live, seal the certified wave explicitly (`WaveSealBar` / `opendv project wave seal`, freezing `EvolutionLockSpec`), or export portable `.opendv.zip` (`Core Project State` default or `Full Self-Contained Demo`).
- **Expected Output:** Verified target DDL/artifacts + `core.target_manifest` + explicitly `SEALED` wave ready for automatic Wave `N+1` continuation.

---

### Run Explorer (`/projects/:id/runs`) & CLI/MCP Parity
- **Run Explorer (`/projects/:id/runs`):** Replays any run's CEGAR attempt timeline, `Budget Meter` (`Turns · Tokens · Active Seconds`), W3C SSE logs (`GET .../runs/{rid}/logs`), DuckDB counterexamples, and Horizon Critic (`V8`) actions.
- **Unified `opendv` CLI & Read-Only MCP (`opendv` / `opendv mcp serve`):** `100` leaf subcommands across `14` entries (`opendv vault build`, `opendv project export|import`, `opendv storage compile|migrate|regenerate|query`, `opendv ontology docs|ground|project`, `opendv skills list|export`, `opendv mcp serve`) plus **Mode-1 stateless grounding/modeling** (`.agents/skills/opendv-grounding/SKILL.md`, `.agents/skills/opendv-modeling/SKILL.md`).

---

## §4. Complete End-to-End Scenario Playbook (`20` Real-World Scenarios)

> Every scenario below states the concrete **Trigger / Inputs**, **What Happens in UI & Backend**, and **Exact Expected Outputs & State Updates**.

### Group A — Stage 1–2 Discovery, Document Scan & Multi-Wave Ontology Scenarios (`SCEN-01` .. `SCEN-09`)

#### `SCEN-01`: Exact Standard FIBO Match (`Issuer`, `Holding13F`)
- **Inputs:** SQLite tables `issuers`, `holdings_13f` (`am_sec_treasury_ibor.sqlite`).
- **Flow:** `@table-cluster-scout` profiles columns via `inspect_table_profile`; `@ontology-architect` queries `search_concepts(scopes=["fibo"])` hitting `fibo-sec-sec-sch:SecuritiesHolding` (`>= 0.65` exact match) and resolves SQL types from `tables.jsonl`.
- **Expected Outputs:** Stage 2 renders **Sage Green `✓ skos:exactMatch`** badge (`Grounded · Path A (Exact)`), full FIBO class URI, `hub_holding_13f`, and typed attributes (`shares -> integer`, `market_value_usd -> decimal`). Commits cleanly as `MINOR` (`v1.0.0`) with zero warnings.

#### `SCEN-02`: Domain-Specialized Close FIBO Match (`TreasuryRate`, `ComplianceBreachAlert`)
- **Inputs:** `yield_curves` CSV/SQLite + `am_esg_stewardship_proxy.parquet` flagging mandate breaches.
- **Flow:** Matched against general FIBO classes (`fibo:ReferenceInterestRate`, `fibo:Compliance`) with nuance difference in grain (`daily tenor rate` vs general reference rate). Backend records `skos:closeMatch` (`>= 0.65` valid under Path A2).
- **Expected Outputs:** Card highlights in **Warm Amber (`≈ skos:closeMatch · Review Nuance`)**; **`≈ Close Matches Only`** filter isolates it; clicking opens the side-by-side Domain vs FIBO Comparator with `[Keep Close Match]`, `[Swap FIBO]`, and `[Switch to Path B Empirical]`. Commits cleanly once reviewed.

#### `SCEN-03`: Novel / Proprietary Structured Concept (`Beyond-FIBO` Empirical)
- **Inputs:** `am_esg_stewardship_proxy.parquet` introducing `EsgRating`, `CarbonEmissionsDisclosure`, `ProxyBallot`, `InvestmentMandateRule` (absent from FIBO).
- **Flow:** `search_concepts` confirms no `>= 0.65` FIBO match; `GovernanceValidator` accepts empirical `STRUCTURED_SCHEMA` evidence (`column_profile` `evidence_refs`); `OBS-21` fix ensures UI reflects backend Path B1 validity.
- **Expected Outputs:** Card displays **Slate/Teal `Grounded · Path B (Empirical)`** badge (NEVER `UNGROUNDED`), explicit `table.column (SQL TYPE)` badges (`boolean`, `decimal`, `date`), and splits cleanly into 4 separate Stage 3 Hubs instead of collapsing onto 1 Hub (`OBS-28` fix).

#### `SCEN-04`: `1x`-Mentioned Document-Only Policy Entity (Zero Physical Table)
- **Inputs:** `am_stewardship_domain_notes.md` mentioning `StewardshipEngagementCase`, `MacroRegimeSignal`, and `IntradayMarginHaircutSchedule` once each (`0` SQL tables yet).
- **Flow:** `@doc-ontology-scout` / `@page-range-scout` reads intact pages via `read_document_pages` and calls `record_concept_finding(..., verbatim_quote=..., page_number=...)`; Python resolves exact `(char_start, char_end)` spans and infers types (`*_date -> date`, `*_bps -> integer`).
- **Expected Outputs:** Appears under **`Document-Observed`** with **`1x · Semantic` + `Grounded · Path B (Document)`** + clickable Citation Drawer. In Stage 3, unbacked policy entities sit cleanly in **`Planned Ontology Concepts (Awaiting Physical Feed)`** instead of crashing `Gate 1` with `PHANTOM_HUB_REJECTED`.

#### `SCEN-05`: Cross-Modal Hybrid Enrichment & 3-Tier Business Key Authority Upgrade
- **Inputs:** `am_sec_treasury_ibor.sqlite` (`issuers.cik`) + `am_esg_stewardship_proxy.parquet` + `am_stewardship_domain_notes.md` (`waiver_expiry_date`, `Issuer.lei_code` > `cik`).
- **Flow:** Agent merges SQL columns + `Doc p.#quote` attributes onto unified CBCs and emits `key_authority_patterns` (`ISO 17442 lei_code` Tier 1 > `SEC cik` Tier 2); Step 5 lossless commit writes both patterns and enumerations into `ontology.yaml`.
- **Expected Outputs:** Stage 2 attribute list shows SQL types alongside `Doc p.#quote` rows; committed `core.ontology` persists non-empty `key_authority_patterns` & `reference_enumerations`; Stage 3 uses Tier-1 `'GLOBAL'` `bkcc` rules cleanly.

#### `SCEN-06`: Polysemic / Overloaded Term Clarification Q&A
- **Inputs:** Table column `haircut_bps` alongside policy entity `IntradayMarginHaircutSchedule` (or overloaded `Fund` / `Account`).
- **Flow:** `@domain-clarifier` enforces `NO GUESSING`, checks `DynamicConceptRegistry`, and invokes `emit_clarification_question`.
- **Expected Outputs:** Stage 2 surfaces interactive Q&A radio choices + custom rationale box; submitting binds `@ontology-architect`'s next synthesis deterministically.

#### `SCEN-07`: Fail-Closed Quarantine, Draft Glossary Gate & Signed Admin Waiver (`Path B2`)
- **Inputs:** Zero-evidence hypothetical placeholder (`FutureCryptoCustody`) with `< 0.65` FIBO score and no table/doc quote, OR an unapproved Phase-A `"draft_glossary"` preview / `imported_unverified` `.opendv.zip` receipt.
- **Flow:** `GovernanceValidator.validate_grounding` blocks auto-promotion (`UngroundedConceptError` HTTP `422`), quarantining candidate into `core.staged_candidate` (`+ core.concept_memory`). Unpinned `"draft_glossary"` runs mint **`0` `server_verified` receipts** during `HOLD_CHECKPOINTED`, and imported `.opendv.zip` pins stay `imported_unverified` until `--action confirm` (`v{N+1:04d}`). Non-admin waiver attempts fail closed (`InvalidGroundingWaiverError`).
- **Expected Outputs:** UI shows **`Ungrounded · Evidence or Admin Waiver Required`** (or **`HOLD_CHECKPOINTED` `glossary_approval`**); only attaching verified table/doc evidence, executing an Admin `StewardWaiverRecord` (`rationale >= 10` chars), or running `--action approve|confirm` permits commit.

#### `SCEN-08`: `<MASKED_PII>` Privacy Containment, Sanitized Comments/Sidecars, `sat_*_pii` Isolation & Scanned-Page Gate
- **Inputs:** Sources, DB comments, or `.xlsx`/`.csv`/`.md` sidecars containing `stewardship_officer_email`, HTML/zero-width obfuscated PII, literal `[REDACTED_*]` strings, UC `'pii'='true'`, high-entropy secret columns (`src/opendv/sources/pii.py`), or scanned raster PDF pages (`institutional_scanned_schedule_ocr_test.pdf` / `am_custody_and_voting_guide.pdf` page 4; V1 `LOCAL_ONLY` / `am_restricted_client_override_local_only.md` retired).
- **Flow:** `pii_core.sanitize_untrusted_text()` strips entities, zero-width chars, and PII spans *before* truncation; `_zip_xml_guard.py` blocks UTF-16 XXE and `<dimension>` bombs; profiler masks PII values as `<MASKED_PII>` (`<= 5` sample rows) before agent prompts/logs; unapproved scanned pages (`needs_ocr=True`) stay blocked until explicit `approve-scan` or Stage 1 local Tesseract OCR (`core.ocr_receipt`). Stage 3 isolates PII columns into `sat_*_pii`.
- **Expected Outputs:** `AgentIoDrawer` (`Run Explorer` logs) and `CatalogDescriptionBundle` contain **`0`** raw email/SSN/secret values or truncated `[REDACTED_` leaks; Stage 3 renders dashed Terracotta `sat_proxy_ballot_pii` with PII Mask enabled, and `V4` checks `OcrPageReceipt` integrity cleanly.

#### `SCEN-09`: Multi-Wave Ontology Evolution (`Incremental`, Wave-2 `GlossaryPatchProposal` vs `Redo from Scratch` & Deployed Contract Guard)
- **Inputs:** Wave-1 committed `v1.0.0` (and pinned `v0001` glossary) + Wave-2 Parquet (`SUSTAINALYTICS 2025`), cross-source containment joins, new doc (`✦ NEW`), Wave-2 `GlossaryPatchProposal`, and edited inline note (`↻ UPDATED`).
- **Flow:** Stage 1 diffs prior `processed_sources` and computes cross-source containment; Stage 2 offers `incremental_new` (scans new/updated + FK anchors, binds `deployed_contract` lock, drafts additive `GlossaryPatchProposal` -> `v0002` `parent_sha256`), `incremental_reverify`, or `full_rebuild`.
- **Expected Outputs:** `incremental_new` produces `⊕ EXTENDS v1.0.0` cards (`v1.0.0 -> v1.1.0` `MINOR`, `sal_*` for locked Hubs); `full_rebuild` rebuilds holistically while preserving `v1.0.0` in history; attempting to delete a deployed Hub/Link blocks fail-closed (`ONT_EVO_CONTRACT_VIOLATION`).

---

### Group B — Stage 3 Modeling, Loop Repair, Anti-Patterns & Horizon Stress Scenarios (`MOD-01` .. `MOD-07`)

#### `MOD-01`: Clean Cold-Start Convergence (`REASONABLY_STABLE`)
- **Inputs:** Clean Wave-1 project (`issuer`, `security`, `holding_13f`).
- **Flow:** Stages `00..03` synthesize cold-start Vault; `L1` codemods settle in `1` pass (`0` tokens); `V1–V6` DuckDB pass `15/15`; `V7` `@dv-semantic-critic` scores `>= 90`; `V8` `@dv-horizon-critic` confirms `ABSORBED_NATIVELY` + `REASONABLY_STABLE` (`96/100`).
- **Expected Outputs:** `Guided` view steps smoothly `① ➔ ② ➔ ③ (auto-skipped/0 holds) ➔ ④ Readiness Brief (48/48 cols, 15/15 tests)`, certifying `VaultSchemaIR v2.0` (`0` SQL tokens).

#### `MOD-02`: DuckDB Counterexample Auto-Repair (`mas_*` & `esat_*`)
- **Inputs:** `wave1_wide_positions_and_ballots.parquet` containing multiple concurrent votes per meeting (`PRX_NVDA_2024_1..3`) and `A->B->A` boomerang assignments (`TRAP-01`, `TRAP-04`).
- **Flow:** Attempt 1 `V6` DuckDB Batch 1/4 emits masked counterexample rows (`DV-DYN-004` uniqueness violation & `DV-DYN-013` timeline gap). Loop `L2` feeds `@toon_v1` + failing rows to `@ship-vault`.
- **Expected Outputs:** Attempt 2 promotes `mas_proxy_ballot` (composite CDK) and `esat_custodian_assignment` (Driving Key); Defect Energy drops monotonically (`E: 130 ➔ 0 ↓`); `Guided` Narrator explains *"Added Sub-Item Key so multiple votes on the same ballot never overwrite each other"*.

#### `MOD-03`: Anti-Pattern Smell Steering vs. Self-Dealing Audit vs. Steward Waiver
- **Inputs:** Feed with `>= 25` mixed-velocity columns (`God Satellite DV-AP-005`), technical `etl_snapshot_ts` in `hash_diff` (`DV-AP-011`), static 5-row lookup (`DV-AP-004`), and `Strict Regulated` vs `Balanced` policy (`TRAP-02`, `TRAP-03`, `TRAP-07`).
- **Flow:** `SourceSmellPreScanner` warns before Attempt 1 (`<antipattern_radar>`, `0` tokens). Any leftover smell triggers `V6b WARN-STEER` in Loop `L2` (`RECLASSIFY_TO_SYSTEM_META`, split `_core`/`_high_freq`, `ref_*`). If agent submits `AntiPatternJustification`, only isolated `V7` Critic or Human Steward can accept it.
- **Expected Outputs:** Smell count drops `Warnings: N ➔ 0` on Attempt Scrubber (or unwaived nodes show Amber `#d4a017` `[↻ Steer]` / `[✓ Sign Waiver]`; `Strict Regulated` refuses certification until resolved).

#### `MOD-04`: Irreducible Ambiguity Escalated to Human Decision Coach (`L3` Hold)
- **Inputs:** Ambiguous natural key grain or non-additive split (`L3 Key Conflict`).
- **Expected Outputs:** `Guided` view renders **`GuidedDecisionCardDTO`** (`🔒 Lock-In Choice` badge, `2`-row sample data contrast, Option A vs Option B consequences). Selecting Option A stores the decision, resumes SSE live via `Last-Event-ID`, and finishes cleanly.

#### `MOD-05`: Counterfactual Future-Wave Breakage Stress Check & Anti-Infinite-Loop Guards (`V8`)
- **Inputs:** Schema containing Wave-1 `Bucket A` fragility (`ticker` BK while `isin` exists, `INT32` qty) AND `Bucket B` business ambiguity (`lnk_trade_settlement` lacking multi-custodian split CDK).
- **Flow:** Stage `06b` / `V8` (`@dv-horizon-critic` on `ModelTier.FRONTIER_CRITIC`): filters `ABSORBED_NATIVELY` updates, executes at most `1` outer auto-steer for `Bucket A` (`max_horizon_auto_steers=1`, protected by `best_candidate` ratchet), and executes `0` blind retries on `Bucket B`, pausing with concrete future source/fields (`prime_allocations_w2.csv: [trade_id, custodian_lei, allocation_leg_seq, settled_amt, settlement_ccy]`).
- **Expected Outputs:** User either clicks **`[✓ Accept Boundary]`** OR enters assumption & clicks **`[↻ Steer & Restart]`**, hardening `mas_trade_settlement_leg`, saving `core.horizon_assumption`, reporting **`REASONABLY_STABLE (96/100)`**, and guaranteeing `0` infinite loops across restarted/future runs.

#### `MOD-06`: Wave-2 Additive Evolution & `sal_*` Cross-Wave Key Upgrade (`Stage 3` ➔ `Stage 4` Incremental)
- **Inputs:** Wave-1 deployed Vault (`hub_issuer` keyed on `cik`) onboarding Wave-2 `eu_custody_lei` (`lei_code` + `cik <-> lei_code` crosswalk + `EVO-02` dropped column + new attributes).
- **Flow:** Stage 3 locks Wave-1 Hubs/Satellites (`DV-EVO-003`), appends Tier-1 `'GLOBAL'` `lei_code`, synthesizes Business Vault `sal_issuer` + `sat_issuer_ext_v2`, and updates `SchemaWaveDelta`. Stage 4 (`Export`) runs **`Incremental Migration (Wave 1 ➔ Wave 2)`**.
- **Expected Outputs:** `V002__wave_2_incremental.sql` contains **`0` `DROP`/`ALTER` statements on Wave-1 Raw Vault tables**, preserves `100%` of existing Wave-1 rows/hashes, refreshes `Z1`/`Z4` views (`CREATE OR REPLACE VIEW`), and matches fresh `Full Schema Regeneration` **`64/64` (`100%`)** in `information_schema.columns`.

#### `MOD-07`: CEGAR Policy Profiles & Non-Bypassable Hard-Gate Floor
- **Inputs:** Switching profile across `Fast Dev` (`K_max=2`, Critic optional) vs `Balanced Enterprise` (`K_max=4`, Critic `>= 90`) vs `Strict Regulated` (`K_max=6`, Critic `>= 95`, block unwaived warnings) vs `Symbolic-Only` (`0` LLM retries), plus an intentionally broken `V6` DuckDB invariant.
- **Flow:** Engine enforces `CLI/Stage 3 Override > Project Policy > Settings Default > .env`. Even when `Fast Dev` or `--no-semantic-critic` lowers loop retries, the certification gate enforces non-bypassable `V1–V6` static + evolution + PII + DuckDB invariants.
- **Expected Outputs:** Broken `V6` output is stamped **`UNCERTIFIED_DRAFT`** (never promoted to `deployed_contract`), and `AgenticPipelineReport` records exact `effective_cegar_policy`.

---

### Group C — Portability, Recovery & Headless Operations Scenarios (`OPS-01` .. `OPS-04`)

#### `OPS-01`: Default Git-Safe Export & Cross-Laptop Import (`Core Project State`)
- **Inputs:** Certified Wave-2 project (`am-ibor-2026`) using `DATABRICKS_TOKEN` bound in `KeyringSecretStore` (`opendv secrets`), plus historical `PinnedGlossaryRevision` (`v0001`/`v0002`) and `CatalogDescriptionBundle` entries.
- **Flow:** Click `Export / Import` (defaults automatically to **`Core Project State`**) or run `uv run opendv project export --project am-ibor-2026 --out am-ibor-2026.core.opendv.zip` (`core_project_state` is default). Import on Teammate's laptop (`opendv project import`), then confirm imported glossary pin via `uv run opendv ontology glossary --project am-ibor-2026 --action confirm --expected-sha256 <sha>`.
- **Expected Outputs:** Creates **`~12.6 KB` `.core.opendv.zip`** (`0` secret bytes) including `pinned_glossaries` and `catalog_descriptions`. `zip_guard.py` validates traversal/ADS/ratio/SHA-256, handles existing name (`am-ibor-2026-copy` or `409`), restores identical `vault_ir`, `modeling_decision`, & `horizon_assumption`, keeps imported pins `imported_unverified` until `--action confirm` appends `v{N+1:04d}`, and runs Stages 2–4 **`READY_OFFLINE`** immediately (`DATABRICKS_TOKEN` flagged optional `NEEDS_LOCAL_SECRET_BINDING` for live Stage 1 sync only).

#### `OPS-02`: Self-Contained Demo Export & Instant Zero-Rebuild Query (`Full Demo`)
- **Inputs:** Same project materialized into `demo_vault.duckdb` in Stage 4 (`Export`).
- **Flow:** Explicitly select **`Full Self-Contained Demo`** in Export modal or pass `--profile full_demo`; import into Workspace C (`Demo Laptop`) and open Stage 4 / `uv run opendv storage query --project am-ibor-2026 --sql "..."`.
- **Expected Outputs:** Creates **`.full_demo.opendv.zip`** (`demo_vault.duckdb` stored with `ZIP_STORED` so `>100:1` DEFLATE ratio guards stay intact + uploaded source binaries/docs `<= 250 MB`; `0` secrets leaked). Workspace C inspects PDF citations AND executes `SELECT * FROM information_mart.vw_issuer_stewardship_360` immediately (`2` rows, **`0` rebuild steps**, and real-data Stage 4 regen works standalone).

#### `OPS-03`: Missing Keyring Secret Recovery on Remote Connectors
- **Inputs:** Project with attached Databricks UC tables when `KeyringSecretStore` entry `DATABRICKS_TOKEN` is absent and `env:DATABRICKS_TOKEN` is unset.
- **Flow:** Open Stage 1 (`Setup`) and click **`Bind Secret Token`** or **`Edit`** on attached Databricks source.
- **Expected Outputs:** Service returns `MISSING_CREDENTIALS` (`422`); modal renders inline **Bind Secret Token** prompt pre-filling saved non-sensitive `host`, `http_path`, `catalog`, `schema_name`, `selected_tables`; entering token stores it via `POST /api/v1/secrets` (`KeyringSecretStore`) and resumes table inspection immediately.

#### `OPS-04`: Headless CI/CD & Standalone Coding-Agent Workflow (`Claude Code` / `Antigravity` Mode 1 & Mode 2)
- **Inputs:** Same project inputs in CI pipeline or local `Claude Code` / `Antigravity` session without launching Web UI (either Mode-2 managed `project.sqlite` or Mode-1 stateless `opendv ontology {spec, glossary, ground --profile, project}` + `opendv model {profile, verify}`).
- **Flow:** Execute `uv run opendv ontology construct --project am-ibor-2026 --discovery-mode incremental_new --wait`, `uv run opendv vault build --project am-ibor-2026 --policy strict --wait`, `uv run opendv project export --project am-ibor-2026 --out am-ibor-2026.core.opendv.zip` (defaults to `core_project_state`), `uv run opendv storage compile --project am-ibor-2026 --target duckdb_local --verify-runtime`, and `uv run opendv storage migrate --project am-ibor-2026 --target duckdb_local` (or follow [`.agents/skills/opendv-grounding/SKILL.md`](../.agents/skills/opendv-grounding/SKILL.md) for zero-`.opendv/` Mode 1).
- **Expected Outputs:** CLI mounts `opendv mcp serve --transport stdio` parity (`0` Windows lock deadlocks), respects `core_project_state` export default & `V1–V6` floor, emits identical `VaultSchemaIR v2.0` + Tier-2 storage outputs, and updates `project.sqlite` cleanly in Mode 2 (`0` bytes in Mode 1) for subsequent Web UI inspection.

---

## §5. Master End-State Persistence & `.opendv.zip` Inclusion Reference

| Path Under `.opendv/` | Tier & Role | Owner Stage | Included in `Core` (Default) | Included in `Full Demo` | Security / Special Handling |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `projects/<id>/project.sqlite` (5 WAL tables + `23` `ArtifactKind`s) | Tier 1 (Authoritative SQLite WAL) | Landing & Stages 1–4 | **Yes** | **Yes** | Strips any plaintext credentials (`credentials_ref` names only). |
| `core.source_profile`, `core.document_map`, `core.ontology`, `core.vault_ir`, `core.ocr_receipt`, `core.vault_waiver` | Tier 1 (Content-Addressed Artifacts) | Stages 1–3 | **Yes** | **Yes** | `<MASKED_PII>` redaction in samples/telemetry; SHA-256 verified. |
| `core.project_glossary` & `core.catalog_descriptions` | Tier 1 (Glossary & Desc History) | Stages 1–2 | **Yes** | **Yes** | `PinnedGlossaryRevision` (`v0001..`) & PII-stripped `CatalogDescriptionBundle`; imported pins stay `imported_unverified` until `--action confirm`. |
| `core.evolution_lock`, `core.horizon_assumption`, `core.modeling_decision` | Tier 1 (Locks, Horizon & Steward Decisions) | Stage 3 (`Vault`) | **Yes** | **Yes** | Locks `field_id` HWM, companion `epoch_tag`, Hub BKs, horizon assumptions, and Steward modeling directives. |
| `core.audit_log` | Tier 1 (Authoritative Ledger) | Stages 1–4 | **Yes** | **Yes** | Verified cleanly on `.opendv.zip` import. |
| `.runtime/runtime.sqlite` (`PRAGMA user_version = 4`, `7` tables) | Runtime (Disposable Coordination) | Runtime Only | **No** | **No** | Holds active `leases`, `control_signals`, `run_events`, `sample_proof_cache`, `wave_verify_receipts`, and Stage 3 `run_draft_previews`. |
| `targets/duckdb_local/demo_vault.duckdb` | Tier 2 (Derived / Regenerable) | Stage 4 (`Export`) | **No** *(Git-safe)* | **Yes** (`ZIP_STORED`) | Stored uncompressed (`ZIP_STORED`) so sparse pages never trip `>100:1` zip-bomb checks. |
| `sources/<source_id>/<rev>/*` *(uploaded `.sqlite`/`.parquet`/`.csv`/`.pdf`/`.md` `<= 250 MB`)* | Source Inputs (`core.source_attachment`) | Stage 1 (`Setup`) | **No** *(Git-safe)* | **Yes** | Enables standalone Stage 2 citations & Stage 4 real-data regeneration. |
| `targets/<target>/migrations/V*.sql` & `full_regeneration/*` & `core.target_manifest` | Tier 2 (Derived / Regenerable) | Stage 4 (`Export`) | **No** | **Yes** | Bit-for-bit regenerable anytime from Tier-1 `project.sqlite`. |
| `KeyringSecretStore` OS keyring entries | OS Credential Store | Runtime Only | **NEVER** | **NEVER** | Secret values never enter `project.sqlite` or `.opendv.zip`. |
