# Open-DV v2.2.0 Tutorial Video Series — Master Production Script

> **Target Version:** `open-dv-py` `v2.2.0` (`origin/main` `ee970c66`)
> **Series Scope:** 8 voiced, 1920×1080 30fps MP4 tutorials with zoomed output analysis, English `.vtt`/`.srt` closed captions, and `1280×720` `.webp` posters.
> **Surfaces Covered:**
> - **Tutorials 01–07 (Sandbox Browser):** Live React 19 4-Stage Web Workbench (`http://127.0.0.1:8420`) on the `data/public_am/` SEC Asset-Management IBOR & ESG Stewardship corpus.
> - **Tutorial 08 (Terminal + Artifact Inspector):** Real 4-turn `agy.EXE` CLI session (`conv 91e420dd`) using all `4` exported Open-DV Agent Skills (`opendv-parsing`, `opendv-grounding`, `data-vault-2-modeling`, `opendv-modeling`) on `data/public_am/am_custody_and_voting_guide.pdf` and `tests/fixtures/business_vault_hints/manifest.json` — captured verbatim from live NDJSON execution logs and generated workspace artifacts.

---

## Terminal Recording Research Summary (Windows)

Before building Tutorial 08, we evaluated four Windows terminal video capture approaches:

| Approach | How It Works | Pros | Cons / Windows Verdict | Selected? |
| :--- | :--- | :--- | :--- | :---: |
| **Charmbracelet `vhs`** | `.tape` script drives `ttyd` + headless Chrome + `ffmpeg` | Declarative `.tape` syntax, native `.mp4` output | Known Windows ConPTY / MinGW `ttyd` spawning hangs and headless Chrome WebGL canvas blank-frame bugs unless run inside WSL2 or Docker. | No |
| **`asciinema` + `agg` + `ffmpeg`** | Records PTY `.cast`, renders GIF via `agg`, transcodes to MP4 | Authentic interactive timing | Requires POSIX PTY (WSL2 only on Windows); GIF intermediate limits palette/crispness and lacks paired JSON/YAML artifact inspection. | No |
| **`ffmpeg -f gdigrab`** | Captures Windows desktop HWND region | Zero scripting setup | Fragile DPI/window-chrome cropping, non-deterministic run timing, hard to sync cleanly with beat-level TTS voiceover. | No |
| **Real-Execution Capture + Playwright Chromium Split-Screen Stage** | `run_terminal_tutorial.py` executes real `uv run opendv ...` commands in an isolated temp workspace, recording real exit codes & generated files into `terminal-run.json`; `terminal_stage.html` + `capture_terminal_tutorial.mjs` render a 1920×1080 dark split-screen (Terminal left + Live Artifact Inspector right) via Playwright Chromium & pipe through `render_tutorials.mjs` | 100% deterministic on Windows, pixel-crisp `JetBrains Mono` typography, real CLI exit codes (`5` -> `0`) and real JSON/YAML outputs, and shares the exact zoom callout + Kore `-16 LUFS` TTS + `.vtt`/`.srt` pipeline as Tutorials 01–07 | Requires writing the two-stage runner + HTML renderer scripts | **Yes (Selected)** |

---

## Narrator & Audio Specification

- **Voice & Model:** `Kore` via `gemini-3.8-flash-tts` (`synth_tutorials_tts.py`)
- **Loudness Normalization:** `-16 LUFS` (`loudnorm=I=-16:TP=-1.5:LRA=11`), `24 kHz` mono WAV -> `96 kbps` AAC in MP4
- **Inter-Beat Gap:** `0.35s` silence between beats
- **Captions:** Synced `WEBVTT` (`.vtt`) and SubRip (`.srt`) generated from beat durations and phrase weights

---

## Tutorial 01 (`tut-01-setup-profiling`): Project Setup, Grounding Modes & Local Source Profiling

- **Stage / Route:** `Stage 1 · Setup & Data` (`/projects/am-ibor-w1/setup`)
- **Dataset:** `data/public_am/am_sec_treasury_ibor.sqlite`, `am_esg_stewardship_proxy.parquet`, `am_stewardship_domain_notes.md`
- **Key Metric:** `7 tables · 1 doc · 0 raw PII rows sent off-wire`

### On-Screen Interactions
1. Click `+ New Project`, fill `Project ID` = `am-ibor-w1`, `Domain Namespace` = `asset_management`, `Domain Mode` = `fibo`, click `Create Project`.
2. Inspect the three Stage 1 grounding cards (`Financial (FIBO Pack v2)`, `Enterprise Glossary`, `Arbitrary Cold Start`), enter Business Context Hints in `#hints-box`, and click `Save Hints`.
3. Click `Path / Databricks` to attach `sqlite` (`public_am/am_sec_treasury_ibor.sqlite`) and `parquet` (`public_am/am_esg_stewardship_proxy.parquet`).
4. Click `Upload Files`, select `am_stewardship_domain_notes.md`, click `Upload & Profile`.
5. Click `am_esg_stewardship_proxy` in the catalog (showing `31 cols` and PII count summary), inspect `Source & Document Preview` (`30 rows`), and scroll horizontally across the 31 columns.

### Beat-by-Beat Script & Output Analysis

- **Beat `1a-create-mode` — Create Project, Grounding Modes & Context Hints**
  - **Voiceover:** "Welcome to Open-DV two-point-two. Start by creating an isolated local project and choosing a grounding mode. For asset management, we select Financial with the bundled FIBO Pack, alongside Enterprise Glossary governance and Arbitrary Cold Start. Under the hood, Open-DV ships five wheel-bundled reference ontology packs—FIBO, FHIR/OMOP, ISA-95/GS1, TM Forum SID, and Schema.org B2B—paired with six built-in DomainPacks across common, finance, healthcare, manufacturing, telecom, and SAP ERP. API keys stay in your OS keyring, and the local Workbench binds strictly to loopback with zero login tokens."
  - **Zoom:** `null`
- **Beat `1b-attach-sources` — Attach Real Structured & Policy Sources**
  - **Voiceover:** "Next, attach structured and unstructured sources together: our SEC 13F and Treasury SQLite database, an ESG stewardship Parquet file, and a plain Markdown governance policy. Every source stays on your machine while Open-DV prepares deterministic profiles."
  - **Zoom:** `null`
- **Beat `1c-zoom-catalog` — Zoom: Catalog Table Preview & Local Privacy Fence**
  - **Voiceover:** "Look closely at the profiled output: Python profiles all six SQLite tables plus thirty-one ESG columns locally—running empirical functional-dependency and containment checks while indexing policy sections like the stewardship officer email requirement in our Markdown notes. The catalog tracks PII counts and column shapes locally so zero raw PII rows ever leave your machine in agent prompts."
  - **Zoom Target:** `catalog-preview` (`scale: 1.62`)
  - **Callout:** `Local Catalog & Privacy Fence` — `7 tables + 31 ESG cols indexed locally · policy spans mapped without off-wire row leaks.`

### How to Read the Output & Things to Note
- **7 tables + 1 Markdown doc:** 6 SQLite tables (`issuers`, `securities`, `institutional_filers`, `holdings_13f`, `treasury_rates`, `yield_curves`) plus `am_esg_stewardship_proxy` (30 rows, 31 columns).
- **Local-only privacy fence:** Sensitive columns (`steward_review_required` in `am_esg_stewardship_proxy`, plus `stewardship_officer_email` introduced in `am_stewardship_domain_notes.md`) are isolated before Stage 3 marts or outbound prompts.
- **Security note:** `opendv serve` refuses non-loopback `--host` binds (exit code `40`, `REMOTE_BIND_UNAUTHENTICATED`) unless `--allow-remote-unauthenticated` is explicitly passed.

---

## Tutorial 02 (`tut-02-ontology-holds`): Ontology Discovery, Clarification Holds, Ask FIBO & Column Coverage

- **Stage / Route:** `Stage 2 · Business Concepts` (`/projects/am-ibor-w1/concepts`)
- **Key Metric:** `11 grounded concepts · 100% column coverage · 0% cik split`

### On-Screen Interactions
1. Click `Discover Business Concepts` and wait for `STEP4 · HOLD_CHECKPOINTED`.
2. Switch to `Draft Glossary & Holds`, zoom into Hold card `q-filer-bk`, and click `Submit Answer & Resume Discovery →`. Wait for `STEP4 · COMPLETED`.
3. Click `Ask FIBO`, search `Financial Security`, inspect hits, and close the drawer.
4. Switch to `Extracted Evidence`, click `Accept All Ready (N)`, click `Column Coverage` to inspect mapped vs. excluded column coverage (`Column Coverage & Exclusions` modal), close it, and click `Validate & Save`.
5. Switch to `Ontology Explorer`, select `Institutional Filer`, and inspect the committed Graph A revision (`ont-0.1.0`) and Focused Concept Graph.

### Beat-by-Beat Script & Output Analysis

- **Beat `2a-discovery-hold` — Discovery Pause on Clarification Hold**
  - **Voiceover:** "In Stage 2, the discovery agent reads your local schema profiles and policy prose to propose business concepts. When it detects two CIK columns across holdings and issuers with zero value overlap, it pauses cleanly at a Clarification Hold instead of guessing."
  - **Zoom:** `null`
- **Beat `2b-zoom-hold` — Zoom: Hold Evidence Table & BKCC Split**
  - **Voiceover:** "Zooming into the Hold card shows real sample rows side by side: Berkshire Hathaway's filer CIK versus Apple's issuer CIK. Confirming this split assigns distinct Tier-3 locally scoped collision keys so filers and issuers never merge into the same Hub."
  - **Zoom Target:** `hold-card` (`scale: 1.68`)
  - **Callout:** `Clarification Hold (q-filer-bk)` — `0001067983 Filer vs 0000320193 Issuer · resolved into scoped BKCC keys before SQL.`
- **Beat `2c-zoom-graph-a` — Ask FIBO, Column Coverage & Committed Graph A**
  - **Voiceover:** "You can look up standard IRIs anytime in Ask FIBO, audit verbatim policy citations under Extracted Evidence—where Checks 1 through 6 catch prose-versus-schema contradictions—and open Column Coverage to verify one hundred percent column accountability before saving. The committed Graph A revision locks eleven grounded concepts with FIBO mappings and source bindings before a single line of SQL is written."
  - **Zoom Target:** `graph-a-explorer` (`scale: 1.58`)
  - **Callout:** `Committed Graph A (11 Concepts)` — `FIBO skos:exactMatch + quoted policy spans + 100% column coverage in ont-0.1.0.`

### How to Read the Output & Things to Note
- **Clarification Hold `q-filer-bk`:** Prevents silent merging of `holdings_13f.filer_cik` (`0001067983`) and `issuers.cik` (`0000320193`) by assigning distinct `TIER_3_LOCAL_SCOPED` `bkcc` scopes.
- **100% Column Coverage Gate:** Open via `Column Coverage` (`Column Coverage & Exclusions` modal). Every discovered column must be mapped, staged, or explicitly Steward-excluded before commit succeeds.
- **CAS & `OntologyDelta`:** Committing writes an immutable `Graph A` revision (`ont-0.1.0`) guarded by `base_revision_id` SHA-256 compare-and-swap.

---

## Tutorial 03 (`tut-03-vault-scorecard`): 3-Loop CEGAR Synthesis, Zone Explorer, Decisions & Rule Scorecard

- **Stage / Route:** `Stage 3 · Vault Model & Proof` (`/projects/am-ibor-w1/vault?tab=scorecard`)
- **Key Metric:** `10 Hubs · 1 Link · 11 Satellites · Z0–Z4 verified`

### On-Screen Interactions
1. Inspect the Stage 3 toolbar `Build Policy` (`Balanced`, `Checks Only`, `Quick`, `Strict`), open `Modeling Strategies` (`Modeling Strategies & V6 Proving`) to review strategy dropdowns, `Max Interrupt Rounds`, `Downgraded V6b Anti-Patterns`, and `V6 Real Masked Source Row Proving`, close it, and click `Build Vault`.
2. Wait for `STEP6 · COMPLETED`. Filter `Z2`, select `sat_proxy_ballot_pii`, and switch to `Scoped SQL`.
3. Switch to `Rule Scorecard`, filter `V6b` then `All gates`, inspect `V1` (including Gate V1b forward ontology alignment `DV-STR-018..023`) and `V6b` (`DV-AP-009` PII isolation), and click `Re-Verify (V6)`.
4. Switch briefly to `Decisions (N)` (`?tab=decisions`) to show persisted Steward decision overrides (`ACTIVE`/`REVOKED`/`SUPERSEDED`).

### Beat-by-Beat Script & Output Analysis

- **Beat `3a-build-vault` — Policy Selection, Strategies & Build Vault**
  - **Voiceover:** "In Stage 3, pick Balanced in the Build Policy selector and open Modeling Strategies to inspect hub integration, link cardinality, downgraded V6b blocks, and V6 real-row proving—then click Build Vault. Notice the crucial boundary: the AI planner drafts declarative Vault IR JSON, while deterministic Python compilers generate all physical SQL."
  - **Zoom:** `null`
- **Beat `3b-zoom-z2-split` — Zoom: Z2 Raw Vault PII & MAS Split**
  - **Voiceover:** "Filtering Zone Z2 reveals ten Hubs, one Link, and eleven Satellites across our five-zone architecture. Look at sat_proxy_ballot_pii: sensitive stewardship fields like steward_review_required automatically isolated into a dedicated PII Satellite excluded from Z4 marts, while multi-row mandate rules compile into mas_mandate_rule_core with child dependent keys—and Scoped SQL shows the deterministic SHA-256 hash recipe."
  - **Zoom Target:** `z2-pii-split` (`scale: 1.62`)
  - **Callout:** `Automatic Z2 PII & MAS Isolation` — `sat_proxy_ballot_pii isolated from Z4 marts; mas_mandate_rule_core tracks multi-active rules.`
- **Beat `3c-zoom-scorecard` — Zoom: V1–V6b Rule Scorecard & Decisions**
  - **Voiceover:** "Under Rule Scorecard, every table is checked against deterministic gates V1 through V6b—including Gate V1b forward ontology alignment rules DV-STR-018 through 023 under gate V1 and non-waivable PII isolation under DV-STR-021 and DV-AP-009. Any manual Steward overrides live in the Decisions tab, triggering a stale-rebuild cue until re-verified."
  - **Zoom Target:** `scorecard-matrix` (`scale: 1.68`)
  - **Callout:** `V1–V6b Symbolic Verification` — `Gate V1b alignment, Ghost seeds, and DV-STR-021 / DV-AP-009 PII isolation audited per table.`

### How to Read the Output & Things to Note
- **5-Zone Architecture (`Z0–Z4`):** Wave 1 synthesizes `7 Z0` Bronze tables, `7 Z1` Staging views, `10` Hubs, `1` Link, `11` Satellites, `1` PIT, and `10 Z4` Information Mart views.
- **Rule ID precision:** `DV-STR-021` (reported under `gate="V1"`, non-waivable) and `DV-AP-009` (`gate="V6b"`) enforce PII isolation; `DV-AP-007` checks mutable vs. immutable transactional links (`t_lnk_*`).
- **Decisions tab:** Persisted modeling decisions (`ACTIVE`/`REVOKED`/`SUPERSEDED`) survive across rebuilds and mark the active wave stale until rebuilt.

---

## Tutorial 04 (`tut-04-fragility-proof`): Gate V8 Horizon Critic & `:memory:` DuckDB Sample-Row Proof

- **Stage / Route:** `Stage 3 · Vault Model & Proof` (`/projects/am-ibor-w1/vault?tab=fragility`)
- **Key Metric:** `V8 Horizon Critic · Real :memory: DuckDB proof`

### On-Screen Interactions
1. Open `Constraint & Limit Fragility`, click `Run Horizon Review (V8)` (if `NOT_RUN`), and wait for `V8 Horizon Verdict`.
2. Filter fragility category `HUB_KEY_TIER`, then reset to `All`, inspecting `Tier-A Structural Fragility` and `EVO-01..08` cards.
3. Switch to `Sample-Row Proof`, keep `Masked Real Source`, click `Run Sample-Row Proof`, wait for `COMPUTED` or `CACHE_HIT`, and scroll the output rows horizontally.

### Beat-by-Beat Script & Output Analysis

- **Beat `4a-run-horizon` — Run Gate V8 Horizon Review**
  - **Voiceover:** "A schema that passes Wave 1 can still break six months later when upstream systems change. Open Constraint and Limit Fragility to run Gate V8—our proactive Horizon Critic that stress-tests your model against realistic future business changes."
  - **Zoom:** `null`
- **Beat `4b-zoom-fragility` — Zoom: V8 Horizon Verdict & Breakage Matrix**
  - **Voiceover:** "The fragility view pairs a Tier-B V8 Horizon Verdict—summarizing evolutions absorbed natively alongside Bucket A ops and Bucket B questions—with the Tier-A Structural Fragility ledger and EVO-01 through 08 guarantees so you catch key-tier or cardinality limits before sealing Wave 1."
  - **Zoom Target:** `v8-fragility` (`scale: 1.65`)
  - **Callout:** `Gate V8 Horizon & Tier-A Fragility` — `Summarizes natively absorbed changes alongside Bucket A/B findings and EVO-01..08 rules.`
- **Beat `4c-zoom-proof` — Zoom: `:memory:` DuckDB Sample-Row Proof**
  - **Voiceover:** "Finally, Sample-Row Proof compiles and runs your Z0-to-Z4 SQL inside an isolated one-hundred-twenty-eight-megabyte in-memory DuckDB sandbox on real masked rows. Zooming into the output confirms length-prefixed SHA-256 hash keys, minus-one Unknown and minus-two Error Zero-Keys, Ghost seeds, and masked PII columns—complementing Gate V6's automated bitemporal and metamorphic replay checks."
  - **Zoom Target:** `duckdb-proof` (`scale: 1.68`)
  - **Callout:** `Live :memory: DuckDB Row Proof` — `Verifies Alg A.5 SHA-256 keys, -1/-2 Zero-Keys, Ghost seeds, and <MASKED_PII> transforms.`

### How to Read the Output & Things to Note
- **Tier-A vs. Tier-B:** Tier-A Structural Fragility is computed deterministically; Tier-B V8 Horizon Review adds LLM scenario stress-testing (`absorbed_natively`, `bucket_a_ops`, `bucket_b_questions`).
- **Dual Zero-Keys & Ghost Seeds:** `-1` (`0x00..00`) = mandatory unknown key; `-2` (`0xFF..FF`) = optional/inapplicable/error slot; Ghost row (`1900-01-01T00:00:00Z`, `SYSTEM_SEED`) makes `pit_*` inner equi-joins lossless.

---

## Tutorial 05 (`tut-05-compile-seal`): 11-Target Compilation, Materialized DuckDB Querying & Wave Sealing

- **Stage / Route:** `Stage 4 · Compile SQL / dbt & Export` (`/projects/am-ibor-w1/export`)
- **Key Metric:** `11 targets compiled · Wave 1 sealed (wave-1)`

### On-Screen Interactions
1. Click `Compile All 11 Targets`, wait for `11/11 compiled`, inspect `Snowflake`, `dbt (automate_dv)`, and `DuckDB Local`.
2. Select `DuckDB Local`, click `Materialize Target`, wait for `Loaded N rows into duckdb_local`, and run `SELECT * FROM information_mart.vw_holding_current LIMIT 5` in `Local DuckDB SQL Runner`.
3. Scroll to top, click `Seal Wave (wave-1)` -> `Confirm Seal (wave-1)` (`Latest Sealed: wave-1`), and note `Export .opendv.zip`.

### Beat-by-Beat Script & Output Analysis

- **Beat `5a-compile-targets` — Compile Across 11 SQL & dbt Targets**
  - **Voiceover:** "In Stage 4, one verified Vault IR compiles deterministically across eleven storage targets—eight SQL dialects including DuckDB, Snowflake, BigQuery, Postgres, and Databricks, plus Iceberg, Parquet, and a ready-to-run dbt automate_dv project."
  - **Zoom:** `null`
- **Beat `5b-zoom-sql` — Zoom: Materialized DuckDB & Live Query Rows**
  - **Voiceover:** "Click Materialize Target to build and populate a local DuckDB warehouse directly from your public_am files, then query it right inside the Workbench. Here vw_holding_current returns live holdings joined cleanly across Hubs and Satellites, with sensitive PII columns kept strictly out of Z4 views."
  - **Zoom Target:** `materialize-sql` (`scale: 1.65`)
  - **Callout:** `Materialized public_am DuckDB Output` — `Real rows queried live from information_mart.vw_holding_current after ETL load.`
- **Beat `5c-zoom-seal` — Zoom: Evolution Lock & Wave 1 Seal**
  - **Voiceover:** "Once verified, sealing Wave 1 writes an immutable Evolution Lock pinning composite Hub and Link keys, BKCC scopes, and lossless-widening column types. Future Wave 2 feeds can only append new Satellites and Links with zero destructive ALTER rewrites—and Export .opendv.zip packages the reproducible project without keyring secrets."
  - **Zoom Target:** `wave-seal-lock` (`scale: 1.6`)
  - **Callout:** `Immutable Evolution Lock (wave-1)` — `Pins ontology, Hub keys & Alg A.9a type widths so Wave 2/3 schemas stay strictly append-only.`

### How to Read the Output & Things to Note
- **11 Targets:** `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`.
- **Portable `.opendv.zip`:** Defaults to `core_project_state` (excludes OS keyring secrets and local warehouse binaries unless `full_demo` / CLI `--full-demo` is selected).

---

## Tutorial 06 (`tut-06-run-explorer`): Run Explorer, CEGAR Attempt Diffs, MCP Receipts & PII Telemetry

- **Stage / Route:** `Runs · Audit & Telemetry` (`/projects/am-ibor-w1/runs`)
- **Key Metric:** `Last-Event-ID ledger · .jsonl compliance export`

### On-Screen Interactions
1. Click `Runs` in the top navigation bar, click timeline events to inspect payload details.
2. Click `2 Attempt IR & Gate Diffs` to inspect CEGAR iteration hashes and diagnostics.
3. Click `3 Broker, OCR & MCP Receipts`, then `4 Redaction & Budget Telemetry`, highlighting `<MASKED_PII> Tokens Observed:` and `Download .jsonl`.

### Beat-by-Beat Script & Output Analysis

- **Beat `6a-timeline` — Last-Event-ID Timeline & Run Switcher**
  - **Voiceover:** "Every agent turn in Open-DV is recorded in an append-only Last-Event-ID event ledger. Open Runs from the top bar to audit historical or live Discovery and Vault runs without mutating your active workspace."
  - **Zoom:** `null`
- **Beat `6b-zoom-attempts` — Zoom: Attempt IR & Deterministic Gate Diffs**
  - **Voiceover:** "Zooming into Attempt IR and Gate Diffs lets engineers trace exactly how the three-loop CEGAR synthesis converged: which declarative draft each attempt proposed, which deterministic gate flagged a defect, and how the next repair resolved it."
  - **Zoom Target:** `attempt-diffs` (`scale: 1.62`)
  - **Callout:** `CEGAR Attempt Convergence` — `Inspect exact Vault IR SHA-256 hashes, gate verdicts, and V7/V8 critic scores per iteration.`
- **Beat `6c-zoom-telemetry` — Zoom: MCP Receipts & PII Redaction Telemetry**
  - **Voiceover:** "Finally, the Receipts and Redaction tabs expose every external MCP tool call hash, token and turn budget spend, and exact masked PII hit counts—all downloadable as NDJSON for compliance review."
  - **Zoom Target:** `redaction-telemetry` (`scale: 1.65`)
  - **Callout:** `Compliance Audit & Redaction Ledger` — `SHA-256 MCP receipts + <MASKED_PII> audit counts export cleanly to .jsonl.`

### How to Read the Output & Things to Note
- **Read-only auditability:** Reopening a completed run replays its gapless `seq` log stream (`Last-Event-ID`) without risking accidental edits to committed `Graph A` or `VaultSchemaIR`.

---

## Tutorial 07 (`tut-07-wave2-evolution`): Day-2 Additive Evolution (EU LEI Same-As Links & Bi-Temporal NAV Restatements)

- **Stage / Route:** `Day-2 · Wave 2 Evolution` (`/projects/am-ibor-w1/vault`)
- **Key Metric:** `W002 append-only · 3 applied_dts NAV rows preserved`

### On-Screen Interactions
1. From `Project Hub` (`Latest Sealed: wave-1`), click `+ Attach New Source (Wave N+1)` and attach all 4 Wave 2 `public_am` files (`wave2_eu_custody_lei_and_drift.parquet`, `wave2_bitemporal_nav_restatements.csv`, `wave2_ambiguous_otc_collateral.csv`, `prime_allocations_w2.csv`).
2. Run Wave 2 concept discovery, accept `Issuer LEI`, `Security ISIN`, `Fund NAV`, `OTC Collateral`, `Prime Allocation`, and `Validate & Save`.
3. In Stage 3, click `Build Vault`, toggle `Current Wave Changes Only`, filter `Z2`, and select `sat_nav_bitemp`.
4. In Stage 4, compile & materialize `DuckDB Local`, and run the bi-temporal NAV query on `raw_vault.hub_fund_nav` joined with `raw_vault.sat_nav_bitemp` ordered by `applied_dts ASC`.

### Beat-by-Beat Script & Output Analysis

- **Beat `7a-attach-wave2` — Open Wave 2 & Attach New Sources**
  - **Voiceover:** "After sealing Wave 1, return to the Project Hub and click Attach New Source to open Wave 2. Here we attach European custody LEIs, bi-temporal NAV restatements, OTC collateral, and prime allocations without altering a single Wave 1 table."
  - **Zoom:** `null`
- **Beat `7b-zoom-w002` — Zoom: W002 Additions & Same-As Link**
  - **Voiceover:** "Running Build Vault in Wave 2 appends new structures alongside the sealed model. Toggling Current Wave Changes Only isolates our new ISO LEI and ISIN Hubs, a sal_issuer Same-As Link connecting them, and sat_nav_bitemp tracking bi-temporal applied_dts—all tagged W002 while W001 stays locked."
  - **Zoom Target:** `w002-changes` (`scale: 1.62`)
  - **Callout:** `Strictly Additive Wave 2 (W002)` — `hub_issuer_lei + sal_issuer + sat_nav_bitemp appended alongside locked W001 Hubs.`
- **Beat `7c-zoom-nav-query` — Zoom: Bi-Temporal NAV Restatements in DuckDB**
  - **Voiceover:** "Materializing Wave 2 in DuckDB and querying sat_nav_bitemp returns all three coexisting closes ordered by applied_dts—the initial 216.28 close, the restated 245.00 dividend accrual, and the 156.25 late pricing adjustment—with zero overwrites, while V002_migrate.sql remains strictly additive."
  - **Zoom Target:** `w2-nav-query` (`scale: 1.65`)
  - **Callout:** `Bi-Temporal Auditability (Zero Overwrites)` — `216.2800 INITIAL_CLOSE, 245.0000 DIVIDEND_ACCRUAL & 156.2500 LATE_PRICING preserved by applied_dts.`

### How to Read the Output & Things to Note
- **3 Coexisting Bi-Temporal Rows:** `AM-CORE-EQ` / `INST_A` / `2026-10-20` preserves `216.28` (`INITIAL_CLOSE`), `245.0` (`DIVIDEND_ACCRUAL_RESTATEMENT`), and `156.25` (`LATE_PRICING_ADJUSTMENT`) across `applied_dts`.
- **Migration SQL (`migrations/V002_migrate.sql`):** Emits additive `CREATE TABLE IF NOT EXISTS` statements and non-destructive `ADD COLUMN` / lossless widening `ALTER COLUMN` statements with zero `DROP` or destructive `ALTER` rewrites.

---

## Tutorial 08 (`tut-08-agy-skills-ontology-to-vault`): Real `agy.EXE` Session End-to-End — Export Skills, Parse PDF, Self-Repair Exit 5 -> Exit 0 & Compile SQL

- **Surface / Route:** `Terminal + Live Artifact Inspector` (Real `agy.EXE` `stream-json` session `91e420dd-a378-4545-8175-4054f186f83c` + `opendv` Mode 1 CLI)
- **Datasets:** `data/public_am/am_custody_and_voting_guide.pdf` (`6` pages; digital `[1,2,3,5,6]`, scanned `[4]`) + `tests/fixtures/business_vault_hints/manifest.json` (`erp_customers.csv`, `crm_customers.csv`, `crm_account_mgr.csv`, `funds.csv`, `accounts.csv`, `trades.csv`)
- **Key Metric:** `4 skills · real agy 4 turns · exit 5 (600->100) -> CERTIFIED_FAST (0)`

### Real `agy.EXE` Flow Recorded Live
1. `opendv --json skills list` and `opendv skills export --target agents --force` -> install the `4` bundled public skills (`opendv-parsing`, `opendv-grounding`, `data-vault-2-modeling`, `opendv-modeling`) into `.agents/skills/` inside `%TEMP%\odv-agy-demo`.
2. **Turn 1 (`turn-1-parse`, `55.49s`, `53,689` tokens):** `agy` reads `.agents/skills/opendv-parsing/SKILL.md`, runs `parse inspect` (`6` pages, scanned `[4]`), verifies `parse render-page --page 4 --redact` fails closed (**`exit 2`** `UNREDACTED_SCAN_BLOCKED`), extracts/validates digital pages (`guide_ir.json`), exports `guide.md` (`1,261 B`) and `chunks.jsonl` (`5` lines, `3,792 B`, `redacted: true`), and queries `chunks.jsonl` via `duckdb.sql("SELECT * FROM read_ndjson('chunks.jsonl')")`.
3. **Turn 2 (`turn-2-profile-qa`, `38.48s`, `27,935` tokens):** `agy` reads `.agents/skills/opendv-grounding/SKILL.md`, runs `ontology spec --part glossary` and `model profile --sources-file data/manifest.json --max-questions 0 --out profile_bundle.json`, inspects `6` tables, `2` email PII tags, `8` overlaps, and `9` `P1–P4` questions, then pauses to ask the Steward for survivorship priority and link mutability confirmation.
4. **Turn 3 (`turn-3-ground-and-certify`, `176.21s`, `102,184` tokens):** After receiving Steward answers, `agy` reads `data-vault-2-modeling/SKILL.md` and `opendv-modeling/SKILL.md`, validates (`21` terms, `100.0%` anchored tables) & approves `glossary.yaml` (`rev_key: v0001`), projects `graph_a.yaml` (`430` lines, `4` concepts, `4` relationships, `3` enumerations), authors `req.json` + `draft_ir.json`, hits real **`exit 5`** (`final_energy_e = 600` across `DV-STR-003`, `DV-G4-001`, `DV-STR-019`, `DV-STR-022`), self-repairs down to **`final_energy_e = 100`** (`1` residual `DV-STR-019`), clears residual `link_attributes`, and passes **`exit 0`** (`CERTIFIED_FAST`, `final_energy_e: 0`, `5` Hubs, `4` Links, `8` Satellites, `1` PIT `pit_customer`, `6` Info Marts, `25/25` column triage, all DuckDB proofs `PASS_FULL`).
5. **Turn 4 (`turn-4-peek-sql`, `27.98s`, `12,782` tokens):** `agy` summarizes `chunks.jsonl`, `graph_a.yaml`, and `verify_result.json`, and compiles `compiled_duckdb.sql` via `SqlGlotVaultCompiler("duckdb_local")` (`44` DDL + `49` DML statements, `81,384 B`) confirming `sat_customer_erp_pii` and `sat_customer_crm_pii` remain excluded from `information_mart.vw_customer_current`.

### Beat-by-Beat Script & Output Analysis

- **Beat `8a-install-export-skills` — Install & Export Open-DV Skills for Real `agy` Run**
  - **Voiceover:** "Every frame in this walkthrough comes directly from a live four-turn Antigravity session using Open-DV's exported Agent Skills. Start in the terminal with opendv skills list and opendv skills export --target agents, installing opendv-parsing, opendv-grounding, opendv-modeling, and data-vault-2-modeling into dot-agents slash skills before handing Turn One to agy."
  - **Zoom Target:** `term-skills-inspector` (`scale: 1.48`)
  - **Callout:** `Real agy Session + Exported Skills` — `Conversation 91e420dd · 4 SKILL.md workflows loaded into .agents/skills/.`
- **Beat `8b-agy-parse-pdf-peek` — Real `agy` Turn 1: `opendv-parsing` PDF Pipeline & DuckDB Peek**
  - **Voiceover:** "Reading opendv-parsing, agy inspects our custody PDF—detecting five digital pages and scanned page four. Running parse render-page on page four with redaction triggers exit code two UNREDACTED_SCAN_BLOCKED, proving fail-closed protection. agy then extracts redacted digital pages, validates zero errors, exports chunks dot jsonl, and inspects all five rows on the right using DuckDB read_ndjson."
  - **Zoom Target:** `term-parse-inspector` (`scale: 1.5`)
  - **Callout:** `Live Turn 1: PDF -> DuckDB Chunks` — `Page 4 blocked at exit 2 · 5 redacted ChunkRecord rows queried via DuckDB.`
- **Beat `8c-agy-profile-steward-qa` — Real `agy` Turn 2: Profile 6 CSVs & Ask Steward Questions**
  - **Voiceover:** "In Turn Two, agy follows opendv-grounding to profile all six source CSVs with --max-questions zero, inspecting table shapes, email PII tags, and PK/FK containment overlaps. Rather than guessing, agy pauses at Confirmation Needed to ask which customer source wins survivorship and whether account-manager assignments need an Effectivity Satellite before we confirm ERP priority and PII isolation."
  - **Zoom Target:** `term-profile-inspector` (`scale: 1.5`)
  - **Callout:** `Live Turn 2: Profile & Steward Q&A` — `6 tables, 2 PII email cols & 9 P1-P4 questions surfaced before glossary authoring.`
- **Beat `8d-agy-ground-project` — Real `agy` Turn 3a: Glossary Quarantine -> `GraphAOntology` YAML**
  - **Voiceover:** "After our steward answers in Turn Three, agy generates twenty-one glossary terms, verifies one hundred percent anchored tables with glossary validate, clears quarantine with approve at revision v0001, and projects graph_a dot yaml—shown on the right with four concepts, four relationships, and three enumerations."
  - **Zoom Target:** `term-grapha-inspector` (`scale: 1.5`)
  - **Callout:** `Live Turn 3a: Approved Graph A YAML` — `21 terms validated (100% anchored tables) -> 430-line GraphAOntology projected.`
- **Beat `8e-agy-model-verify-certify` — Real `agy` Turn 3b: Verify Failures (`exit 5`) -> Self-Repair -> `exit 0`**
  - **Voiceover:** "Loading data-vault-2-modeling and opendv-modeling, agy authors DraftVaultIR and hits a genuine exit code five from model verify with energy six hundred across six diagnostics—multi-source participant bindings, concept alignment, spurious links, and BKCC scope. It patches req dot json and draft_ir dot json down to energy one hundred, clears the last residual link attribute, and certifies exit zero CERTIFIED_FAST with five Hubs, four Links, eight Satellites, and pit_customer."
  - **Zoom Target:** `term-verify-pass` (`scale: 1.52`)
  - **Callout:** `Live Iterative Repair: 600 -> 100 -> 0` — `5 Hubs · 4 Links · 8 Satellites (PII & ESAT) · 1 PIT · 25/25 triaged · energy 0.`
- **Beat `8f-agy-peek-results-sql` — Real `agy` Turn 4: Peek Artifacts & Compile DuckDB `Z0–Z4` SQL**
  - **Voiceover:** "In Turn Four, we ask agy to peek at every output and compile runnable SQL. SqlGlotVaultCompiler emits forty-four DDL and forty-nine DML statements for DuckDB on the right—creating hub_customer, sat_customer_crm_pii, esat_customer_account_manager_crm, and information_mart dot vw_customer_current with regulated email completely excluded and Dual Zero Keys filtered."
  - **Zoom Target:** `term-sql-peek` (`scale: 1.5`)
  - **Callout:** `Live Turn 4: 44 DDL · 49 DML Compiled` — `compiled_duckdb.sql verified: PII isolated in Z2 and excluded from Z4 marts.`

### Things to Note (Terminal Mode 1 Gotchas)
- **Flag ordering:** `--json` is a global Typer option and MUST precede the subcommand (`opendv --json model profile ...`, not `opendv model profile --json`).
- **Draft glossary quarantine:** `opendv ontology ground --glossary` rejects unapproved drafts; always run `opendv ontology glossary --action approve` first.
- **Mode 1 vs. Mode 2:** Mode 1 (`model verify`, `ontology project`, `parse`) writes zero `.opendv/` state and accepts up to `1,000` tables / `20,000` columns locally; Mode 2 (`opendv project init` / `vault build` / `storage compile`) adds SQLite state, wave sealing, and Step 7 DDL emission.

---

## Critic Audit Log (`egm-codebase-details` on `feat/tutorial-videos-v22`)

All 6 blocking findings and 11 precision improvements identified by the Factual Critic Auditor were resolved prior to recording:
1. **Tutorial 01 PII & Pack accuracy:** Removed the inaccurate claim that `am_esg_stewardship_proxy.parquet` contains `stewardship_officer_email` or that `Stage1PreviewPanel` renders `pii_tags` inline; clarified `steward_review_required` (isolated in `sat_proxy_ballot_pii`) vs. `am_stewardship_domain_notes.md`, and separated the `5` wheel-bundled reference ontology packs (`fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`) from the `6` built-in `DomainPack`s (`common`, `finance`, `healthcare`, `manufacturing`, `telecom`, `erp_sap`).
2. **Tutorial 02 exact UI labels:** Updated `Accept All Grounded` -> `Accept All Ready (N)`, `Upload File` -> `Upload Files`, `Submit Answer` -> `Submit Answer & Resume Discovery →`, and `Column Coverage & Accountability` -> `Column Coverage` (`Column Coverage & Exclusions`).
3. **Tutorial 03 policy/strategy UI separation:** Placed `Build Policy` (`Balanced`) in the Stage 3 toolbar (`VaultModelPage.tsx`) and restricted `Modeling Strategies` (`Modeling Strategies & V6 Proving`) to strategy dropdowns, `Max Interrupt Rounds`, `Downgraded V6b Anti-Patterns`, and `V6 Real Masked Source Row Proving`; removed `Cross-Provider Blind Critics` from UI steps.
4. **Tutorial 04 V8 & DuckDB Prover attribution:** Separated `Sample-Row Proof` (`run_entity_sample_proof` showing `-1`/`-2`/Ghost/`<MASKED_PII>`) from **Gate V6** (`DuckDbProverAdapter` bitemporal & metamorphic checks), and matched `VaultFragilityTab.tsx` (`absorbed_natively`, `bucket_a_ops`, `bucket_b_questions`) without asserting hidden `94/100` or `bucket_c_watchlist` UI elements; updated `routeHint` to `?tab=fragility`.
5. **Tutorial 05/06/07 exact labels & Wave 2 row count:** Updated `Stage 4 · Compile SQL / dbt & Export`, `Confirm Seal (wave-1)`, `<MASKED_PII> Tokens Observed:`, CLI `--full-demo` (`full_demo` BundleMode), **3** coexisting Wave 2 `AM-CORE-EQ` bi-temporal NAV rows (`216.28`, `245.00`, `156.25`), and `V002_migrate.sql` additive `CREATE TABLE IF NOT EXISTS` + non-destructive `ADD COLUMN` / lossless widening `ALTER COLUMN` statements.
6. **Tutorial 08 `DV-STR-021` precondition:** Ensured `run_terminal_tutorial.py` hydrates `req.json["ontology"]` from `graph_a.yaml` so Gate V1b `DV-STR-021` triggers alongside Gate V6b `DV-AP-009` on the intentional PII isolation failure (`exit 5`).
