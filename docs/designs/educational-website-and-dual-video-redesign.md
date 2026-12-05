# Open-DV Educational Website & Dual-Video Redesign

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-12-05

--------------------------------------------------------------------------------

## Overview

**Open-DV** is a local-first, agentic Data Vault 2.0 compiler and lifecycle manager: it infers a shared business ontology from structured tables and policy documents, synthesizes and proves 5-zone SQL and dbt warehouses (`Z0`–`Z4`), and enforces additive multi-wave schema evolution without destructive table rewrites. This design covers a clean-slate redesign of the Open-DV static website (`apps/opendv-website/`), its interactive diagrams, its shared Technical Whitepaper (`/guide/`), and its voiced video walkthroughs. The website is not live yet and carries zero backward-compatibility constraints.

The target audience is software developers and data engineers who know SQL, relational schemas, APIs, and CI, but do not know Data Vault 2.0 or ontology modeling. Today's site leads with internal specification jargon before explaining what problem Open-DV solves. The redesign restructures the site around plain-English engineering mental models, step-by-step interactive animations driven by one 3-wave investment story (`data/public_am/`, Open-DV's bundled public Asset Management sample dataset, micro-slice), a single-document Technical Whitepaper on `/guide/` checked against `src/opendv/`, and two reproducible voiced videos (a 60–90s introductory video and a 3–5 min Workbench walkthrough).

### Terminology & Repo Topology

| Term / Path | Role / Plain-English Definition |
| :--- | :--- |
| `src/opendv/` | Open-DV V2 Python core organized into a strict 5-layer downward import Directed Acyclic Graph (DAG): Layer 1 `models/`, Layer 2 domain cores, Layer 3 `agents/` + `modeling/`, Layer 4 `service/`, Layer 5 `api/` + `cli/`. |
| `web/` | Local-first React 19 + Vite + Bun Workbench served on `:8420`, including its built-in `/guide` documentation view. |
| `apps/opendv-website/` | Standalone Bun + React 19 Static Site Generator (SSG) documentation and marketing website (zero Python files, zero CDN dependencies). |
| `Graph A` / `Graph B` | `Graph B` is the deterministic structural profile computed from raw files; `Graph A` is the human-approved business ontology derived from `Graph B` plus policy docs. |
| `Hub` / `Link` / `Satellite` / `EXT` | Core Data Vault 2.0 tables: `Hub` stores unique business keys; `Link` connects keys (`Same-As Link` bridges cross-system IDs, `Transactional Link` records immutable events); `Satellite` stores append-only attribute history; `EXT` adds new epoch columns without `ALTER TABLE`. |
| `PIT` / `Bridge` | Business Vault (`Z3`) performance helper tables: Point-In-Time (`PIT`) aligns snapshot joins across Satellites; `Bridge` pre-joins multi-hop Hub/Link paths. |
| `L1` & `V1–V8` | Deterministic verification stack: `L1` applies automatic AST code repairs; `V1–V6b` enforce structural, key, history, unstructured span, Day-2 evolution, `:memory:` DuckDB (`V6`), and anti-pattern (`V6b`) gates; `V7`/`V8` run modeling critics. (Distinct from the retired legacy V1 codebase.) |
| `KeyTierEnum` & `BKCC` | Key authority classification (`TIER_1`..`TIER_3_LOCAL_SCOPED`) and Business Key Collision Code (`BKCC`) preventing two tenants or domains from colliding on identical integer IDs. |
| `public_am` & Financial IDs | Bundled public Asset Management teaching dataset (`SEC Form 13F` filings, `CIK` Central Index Key, `CUSIP` security ID, `LEI` Legal Entity Identifier, `NAV` Net Asset Value, `ESG` stewardship metrics, `FIBO` Financial Industry Business Ontology). |
| `14,997`-char CI cap | Repository CI file-size check across Windows/Linux line endings; website files target `< 12,000` characters (`<= 4,000` estimated tokens) for Windows CRLF headroom. |
| `liteparse` & `gemini-api tts` | `liteparse` is the local document parser for `.pdf`/`.docx`/`.md`; `gemini-api tts` is the Gemini text-to-speech CLI used to synthesize `.wav` narration. |
| `OPENDV_SITE_BASE_PATH` / `NO_PROXY` | Build env var setting the GitHub Pages path prefix (`/open-dv`), and loopback Playwright proxy bypass (`127.0.0.1,localhost,::1`). |

## The Problem

A typical developer landing on the current `apps/opendv-website/` hits four barriers within the first minute:

1. **Undefined jargon before problem framing:** The hero and initial diagrams present internal compiler terms (`Graph A`, `Alg A.5`, `BKCC`, `JobMcpBroker`, `DraftVaultIR`, `DV-DYN-001..015`, `BRK-01..08`, `E(IR_k)`) without stating what Open-DV takes as input, what runnable artifacts it outputs, or why standard `UPDATE`-in-place tables lose audit history across feeds.
2. **Backwards pedagogy:** The site critiques "naive LLM Data Vault SQL" before teaching why Data Vault 2.0 separates entity identities (`Hub`), relationships (`Link`), and append-only attribute history (`Satellite` + isolated Personally Identifiable Information, `PII`) in the first place, or why agreeing on business concepts before generating tables prevents multi-source schema collisions.
3. **Dense, non-responsive visuals and passive media:** Existing diagrams use fixed `920px` coordinate-coded SVGs (`min-inline-size: 42rem`) that overflow `390px` mobile screens, lack step-by-step teaching flow for ontology construction and 5-zone (`Z0–Z4`) generation, and rely on a 10-screen coordinate-pinned UI gallery plus a silent screenshot slideshow video.
4. **Factual drift and broken client wiring:** Shared documentation (`docs/guide/technical-whitepaper.md` and `web/src/components/GuideDiagrams.tsx`) currently misassigns Layers 2/3, `KeyTierEnum`, Algorithm A.5 examples, and `V1–V6b` / `EVO-01..08` rules; website snippets cite retired `pypdf`/`bronze.stg_*`; and `src/client/hydrate.ts` hardcodes single-video chapter sync (`e >= 165`), omits `[data-youtube-trigger]`, strips SVG marker IDs inside the lightbox, and leaves `Layout.tsx` pointing to `/tour/`.

The proposed solution flips the experience into a three-route educational architecture (`/`, `/walkthrough/`, `/guide/`): teach the multi-source schema problem and Data Vault mental model first in plain SQL terms, walk through animated step-by-step diagrams with opt-in `Plain English ⇄ Formal Spec` disclosures into `/guide/`, demonstrate Day-2 resilience across three progressive investment waves, and ship two voiced videos built with an audio-first `gemini-api tts` + Playwright + `ffmpeg` pipeline.

## Goals

*   **Plain-English 60-Second Comprehension:** A developer unfamiliar with Data Vault 2.0 understands Open-DV's inputs, checked SQL/dbt outputs, and core value proposition within 60 seconds on `/` without encountering unexplained internal rule IDs in primary diagram copy.
*   **Interactive Animated Education:** Walk readers step by step through (1) building a shared ontology from tables, policy PDFs, and human holds, (2) generating all 5 Data Vault zones (`Z0`–`Z4`) from concrete sample rows with an interactive bug-catch proof, and (3) absorbing Wave 2 and Wave 3 domains with zero `ALTER TABLE` rewrites or broken downstream views.
*   **1-to-1 Continuity Across Site, Video, and Quick Start:** Ground all diagrams, sample SQL, and the 3–5 min Workbench walkthrough on one plain-labeled 3–4 row micro-slice of `data/public_am/` (Holdings & Securities -> ESG Stewardship + Custody/Voting PDF -> EU Custody LEI & bi-temporal NAV restatements), backed by pre-generated static JSON fixtures validated against `src/opendv/`.
*   **Dual Voiced Videos Without Git Bloat:** Deliver a tightly compressed 60–90s introductory video (`<= 6 MB`, 1080p30, self-hosted on GitHub Pages) and a 3–5 min Workbench walkthrough (1080p30, uploaded to GitHub Releases + optional `youtube-nocookie.com` click-to-load facade), both with synchronized `.vtt`/`.srt` captions and reproducible audio-first scripts.
*   **Shared Technical Whitepaper & Drift Elimination:** Render `/guide/` using shared Markdown and diagram code from `web/` directly from `docs/guide/technical-whitepaper.md` (sticky ToC, deep-linkable headings) and fix all five factual discrepancies across `docs/guide/technical-whitepaper.md`, `web/src/components/GuideDiagrams.tsx`, `AGENTS.md`, and website copy.
*   **Mobile, Accessibility, and CI Compliance:** Preserve Bun + React 19 SSG, Claude `DESIGN.md` WCAG 2.1 AA light-only styling, zero-CDN `public/fonts/*.woff2` assets, `prefers-reduced-motion: reduce`, zero horizontal overflow at `390×844` and `861–1024px` tablet widths across all routes, `< 12,000` characters per TS/TSX file (below the `14,997`-char CI cap with Windows CRLF headroom), `< 15 KB` minified `dist/assets/hydrate.js`, zero `.py` files under `apps/opendv-website/`, and passing Semgrep (`--metrics=off`), Biome, `bun test`, Python `ruff`/`pytest`, and Playwright E2E gates on Linux and Windows.

## Non-Goals

*   Preserving legacy routes (`/tour/`), legacy copy, `shot-*` screenshot slugs, or the 10-screen coordinate-pinned Workbench gallery from the unlaunched site.
*   Integrating `invideo` MCP or cloud stock-footage editors into the video pipeline.
*   Running Python, `uv`, WASM DuckDB, or live LLM calls in visitors' browsers or inside `.github/workflows/pages.yml`.
*   Committing multi-take video renders or large 1080p60 MP4 binaries into Git history.
*   Adding a dark-mode toggle or building a full multi-page API/CLI reference site (deep CLI and component guides remain linked on GitHub).

## Open Questions

*   **OQ-1 (Resolved — Option A):** When neither `OPENDV_WALKTHROUGH_VIDEO_URL` nor `OPENDV_WALKTHROUGH_YOUTUBE_ID` is configured at build time, `/walkthrough/` renders the WebP poster, a pre-release status notice, non-seeking chapter offsets/jump-to-transcript links, a filterable transcript, and the 4 unpinned Stage 1–4 highlights. (Rejected alternatives: *Option B* failed the build without env vars; *Option C* omitted `/walkthrough/` until release.) Local preview and CI may pass `OPENDV_WALKTHROUGH_VIDEO_URL` to mount a local or remote MP4; offline CI exercises native `<video>` playback on `/` via the self-hosted 60–90s intro.
*   **OQ-2 (Resolved):** Pin `gemini-3.8-flash-tts`, CLI default voice `Kore`, and a `1.0` speaking rate in `scripts/video/manifest.json` so both videos share one narrator (overridable in one manifest field before final render).
*   **OQ-3 (Resolved):** The interactive HTML mockup prototype models all three routes (`/`, `/walkthrough/`, `/guide/`), all three 3-view interactive diagrams, `Plain English ⇄ Formal Spec` toggles, walkthrough player/chapters/highlights, single-document whitepaper with sticky ToC, and a `390×844` mobile layout toggle.
*   **A-7 (Resolved — Full Prototype Scope):** Author confirmed keeping the 3×3 interactive diagram matrix, dual voiced videos, and `scripts/website/generate_fixtures.py` with all hardened schemas and CI checks.

## Critical User Journeys (CUJs)

### CUJ 1: New Developer Grasps Open-DV's Value in 60 Seconds

*   **Given**: A software developer or data engineer with SQL experience and zero Data Vault 2.0 knowledge visits `https://nogoo9.github.io/open-dv/` on desktop (`1440×900`), tablet (`861–1024px`), or mobile (`390×844`).
*   **When**: They read the Hero, optionally play the embedded 60–90s voiced intro video, and scroll through the "Motivation & Agentic Mental Model" section (4 failure modes, 3 agentic lifecycle pillars, and 4 Data Vault primitives).
*   **Then**: They can state what inputs Open-DV accepts, what SQL/dbt it emits, why `UPDATE`-in-place tables lose audit history across multiple feeds, and what `Hub`, `Link`, and `Satellite` tables do—without encountering undefined internal rule codes (`DV-DYN-*`, `BRK-*`, `Alg A.5`).

### CUJ 2: Interactive Walkthrough of Ontology, Zones `Z0–Z4`, Verification, and Day-2 Resilience

*   **Given**: The developer is on `/` (with either default motion or `prefers-reduced-motion: reduce` enabled).
*   **When**: They step through Diagram 1 (Building the Ontology from `data/public_am/` micro-slice tables + policy PDF + human hold), Diagram 2 (tracing one holding row across `Z0` Bronze -> `Z1` Staging -> `Z2` Raw Vault -> `Z3` Business Vault -> `Z4` Information Mart and clicking "Inject a Bug" to watch deterministic checks + DuckDB proof catch and repair it), and Diagram 3 (3-Wave Day-2 Evolution + Breaking-Change Guard, 4-Scenario Change Playbook, and plain-English Engine Architecture across Wave 1 Holdings -> Wave 2 ESG + PII -> Wave 3 EU Custody LEI + NAV drift).
*   **Then**: Each control updates active nodes, views, concrete sample rows, and plain-English annotations via unified URL-reflected state (`?ontology=`, `?zones=`, `?wave=`, `?fault=`, `?view=`); `390×844` mobile displays stacked cards with `>= 44×44px` hit targets across all 3 views with zero horizontal overflow; reduced-motion users see full-opacity state transitions with auto-play disabled.

### CUJ 3: Skeptical Architect Audits Formal Invariants on `/guide/`

*   **Given**: A senior data architect is inspecting an interactive diagram step on `/`.
*   **When**: They expand `<details class="spec-disclosure">` (`Plain English ⇄ Formal Spec`) on a step and click the deep link into `/guide/#<anchor>`.
*   **Then**: `/guide/` loads the single-document Technical Whitepaper (no hidden secondary tab) scrolled to the matching anchor, with sticky ToC (collapsible `<details>` on `< 860px`) and accurate 5-Layer DAG, `KeyTierEnum`, Algorithm A.5, `V1–V6b` + `V7`/`V8`, `EVO-01..08`, and 11-target dialect snippets matching `src/opendv/` and the Workbench built-in `/guide`.

### CUJ 4: Developer Watches the Voiced Walkthrough and Reproduces Locally

*   **Given**: A developer navigates to `/walkthrough/` (via top nav or the CTA below the 60–90s intro).
*   **When**: They play the 3–5 min Workbench walkthrough (Release MP4, YouTube click-to-load facade, or `OQ-1` Option A poster + chapters + filterable transcript), inspect the 4 unpinned Stage 1–4 highlights, and run the 3-mode Quick Start (`uv sync && uv run opendv --json doctor`, `uv run opendv serve --host 127.0.0.1 --port 8420`, `uv run opendv --json vault verify --project am_demo`, or `uv run opendv mcp serve`).
*   **Then**: Sibling HTML5 `<video>` players pause when another starts, active video durations drive exact chapter highlights, captions match narration, and `data/public_am/` project tables match the entities taught on `/`.

### CUJ 5: Maintainer Rebuilds Videos, Fixtures, and Passes CI on Linux & Windows

*   **Given**: A maintainer updates copy, a diagram step, or a Workbench screen and runs the offline media/fixture scripts plus CI checks from `open-dv/`.
*   **When**: They run the audio-first video pipeline (`gemini-api tts` -> `ffprobe` -> Playwright 1080p30 -> `ffmpeg`) and execute `generate_fixtures.py --check`, Python `ruff`/`pytest`, Bun `build`/`typecheck`/`lint`/`test`, Playwright E2E, `web` build/tests, and Semgrep (`--metrics=off`).
*   **Then**: Captions and `src/data/video-chapters.json` intervals regenerate deterministically from cumulative `ffprobe` durations, the intro MP4 stays `<= 6 MB`, every `.ts`/`.tsx` file stays `< 12,000` chars (`< 14,997` CI cap), `dist/assets/hydrate.js` stays `< 15 KB`, zero `.py` files exist under `apps/opendv-website/`, and all checks exit `0`.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

```mermaid
flowchart LR
  subgraph Offline ["Offline Build & Media Pipeline (Python + TTS + Playwright)"]
    PAM["data/public_am/"] --> FIX["scripts/website/generate_fixtures.py (--check in ci.yml)"]
    FIX --> JSON["apps/opendv-website/src/data/fixtures/*.json"]
    MAN["scripts/video/manifest.json (gemini-3.8-flash-tts, Kore, 1.0)"] --> TTS["gemini-api tts + ffmpeg (-16 LUFS) + ffprobe"]
    TTS --> REC["Node Playwright 1080p30 Capture"]
    REC --> ENC["ffmpeg H.264 yuv420p + WebP Posters + .vtt/.srt + video-chapters.json"]
    ENC -->|"Intro <= 6 MB"| PAGES_ASSET["apps/opendv-website/public/{video,screenshots}/"]
    ENC -->|"3-5m Walkthrough -> .dev/video-out/"| REL["GitHub Releases + Optional YouTube"]
  end

  subgraph SSG ["Bun Static Build (.github/workflows/pages.yml - Bun Only)"]
    WP["docs/guide/technical-whitepaper.md + web/ shared Guide"] --> BUN["src/build.ts (React 19 SSR + Bun.build -> hydrate.js)"]
    JSON --> BUN
    PAGES_ASSET --> BUN
    MOD["src/client/hydrate.ts (+ optional stepper.ts < 12,000 chars)"] --> BUN
    BUN --> DIST["dist/{index.html, walkthrough/index.html, guide/index.html, assets/*}"]
  end

  subgraph Runtime ["Visitor Browser Runtime (Zero External CDNs on Load)"]
    DIST --> HOME["/ (7 Educational Bands + 3 3-View Diagrams + 60-90s Intro)"]
    DIST --> WALK["/walkthrough/ (Release MP4 / YouTube Facade / OQ-1 Fallback + 4 Stage Cards)"]
    DIST --> GUIDE["/guide/ (Single-Document Whitepaper + Sticky ToC + Fail-Closed SVGs)"]
  end
```

### 1. Three-Route Information Architecture & Responsive Navigation

The site replaces the unlaunched single-wall specification layout and retired `/tour/` route with `/`, `/walkthrough/`, and `/guide/` rendered via React 19 `renderToStaticMarkup`, alongside `404.html`, `sitemap.xml`, `robots.txt`, and `.nojekyll`:

*   **Sticky Header (`src/components/Layout.tsx`):** Consolidates navigation to **5 compact links** (`Ontology` -> `/#how-it-works`, `Vault & Proof` -> `/#strategy`, `Day-2 Ops` -> `/#resilience`, `Walkthrough` -> `/walkthrough/`, `Whitepaper` -> `/guide/`) plus **2 compact actions** (`GitHub`, `Quick Start` -> `/#quick-start`). Drops the `ResizeObserver` header-measurement script in favor of a pure CSS breakpoint (`<= 860px`) opening a native `popover="auto"` mobile menu with `>= 44×44px` tap targets, and removes legacy `12-Screen Tour` / `/tour/` footer links and the `/video/opendv-tour-poster.webp` `og:image` path.
*   **Route `/` (`src/pages/HomePage.tsx`) — 7-Band Progressive Curriculum:**
    Primary `/` cards and SVG labels teach plain English without exposing raw internal rule codes or Python IR structs (`_AOps`, `SourceProfile`, `DocumentMap`, `DV-COL-001`, `INV-05`, `Alg A.9b`); formal identifiers appear only inside opt-in `<details class="spec-disclosure">` disclosures linking to `/guide/#<anchor>`:
    1.  `#overview` **Hero & Voiced 60–90s Intro Video:** Plain-English positioning for Open-DV (`Across Tables`, `Agent + Proof`, `Across Time`), self-hosted `60–90s` (`<= 6 MB`) MP4 with `.vtt` captions, clickable chapters, and direct CTA to `/walkthrough/`.
    2.  `#why` **Motivation & Agentic Mental Model (`4` Failure Modes -> `3` Lifecycle Pillars -> `4` Vault Primitives):** Contrasts semantic collisions & PDF-hidden rules (`sec_13f_holdings.csv` Filer `cik=0001067983` vs `sec_security_master.csv` Issuer `cik=0000320193`, plus `am_custody_and_voting_guide.pdf`), overwritten history from `UPDATE`-in-place, manual Data Vault engineering boilerplate, and unguarded LLM SQL drift; follows with the 3-pillar lifecycle and four plain-SQL blocks (`Hub`, `Link / Same-As Link`, `Satellite / EXT`, `PII Satellite`).
    3.  `#how-it-works` **Animated Diagram 1 — 3-View Ontology Inference (`View 1: High-Level Data Flow` ⇄ `View 2: Sample Derivation Flow` ⇄ `View 3: Engine Architecture`):** Highlights all three domain modes (`fibo` FIBO Pack v2, `glossary` YAML/Excel `--sidecar`, `arbitrary` auto-bootstrapping with Review Hold -> Pin):
        *   *View 1 (5 Step Cards + `[TABLES]` vs `[DOCS]` Filter Pills + 5-Tab Inspector):* Side-by-side table and document tracks in Steps 1–3 converging into human clarification holds and locked business concepts in Steps 4–5 (with `Formal Spec` disclosing `Graph B`, `liteparse`, `ground_columns` `>= 0.65`, `KeyTierEnum`, `_AOps`, and `Graph A`).
        *   *View 2 (Clickable Anchored Concept Graph SVG):* Selecting `InstitutionalFiler`, `Issuer`, `StewardshipEngagementCase`, or `SecurityHolding` updates the 3-panel trace (`Raw Sample Fragment -> Inference & Grounding Logic -> Graph Output & Vault Handoff`).
        *   *View 3 (Plain-English 6-Component Engine Architecture):* Interactive SVG grouping `src/opendv/` into plain roles (`1. Table Scanner` `sources/profiler.py`, `2. Document Scanner` `parsing/_engine.py`, `3. Read-Only AI Scouts` `agents/`, `4. FIBO & Quote Matcher` `grounding/`, `5. Ontology Coordinator` `service/ + agents/`, `6. Server Commit Gate` `service/ + verifier/`) with OCR consent, key holds, and reject feedback paths driving a 3-panel breakdown (`What It Does & Guardrail -> 3-Step public_am Example -> Pass vs. Problem Path`).
    4.  `#strategy` **Animated Diagram 2 — 3-View Vault Architecture (`View 1: 5-Zone Lineage` ⇄ `View 2: Modeling Walkthrough` ⇄ `View 3: Engine Architecture`):**
        *   *View 1 (5-Swimlane Column-Level Lineage + 3 Bug Overlays):* Traces `cik`, `cusip`, `holding_id`, `shares`/`market_value_usd`, and `contact_email` across `Z0 Bronze`, `Z1 Staging`, `Z2 Raw Vault`, dedicated `Z3 Business Vault` (`pit_holding_daily`, `brg_filer_exposure`, `bsat_holding_rules`), `Z4 Information Mart`, and `Verify & Prove`. Interactive **"Inject a Bug"** toggles render 3 failure overlays on the SVG (`Business Key Collision`, `PII Mixed into Core Satellite`, `Illegal Direct Hub-to-Hub Edge`; disclosed in `Formal Spec` as `L1`, `V6b / DV-AP-009`, `V1`) alongside `:memory:` DuckDB sample proofs.
        *   *View 2 (Clickable Data Vault Lineage SVG):* Selecting Triage (`0 UNRESOLVED` column accounting), `Z2 Raw Vault`, `Z3 Business Vault`, or `Z4 Information Mart` updates the 3-panel concrete example (`Input Graph + Bronze Rows -> Modeling Rule -> Generated Rows & Proof`; formal codes `DV-COL-001`, `INV-05`, `Alg A.5`, `SAT_HASH_DIFF`, `DV-AP-009` kept in `Formal Spec`).
        *   *View 3 (Plain-English 6-Component Engine Architecture):* Interactive SVG (`1. Job Runner` `service/ + models/`, `2. AI Blueprint Drafter` `modeling/engine.py + agents/`, `3. Auto-Fixer` `verifier/l1_codemods.py + _l1_drift_and_bucket_a.py`, `4. Rule Checker / Linter` `verifier/v1..v6b + modeling/critics.py`, `5. Sandbox Test Runner` `storage/prover/duckdb_prover.py`, `6. SQL & dbt Generator` `storage/sql_compiler/`) with auto-retry and human-hold arrows.
    5.  `#resilience` **Animated Diagram 3 — 3-View Day-2 Evolution & Wave Ops (`View 1: Wave Progression` ⇄ `View 2: Day-2 Change Playbook` ⇄ `View 3: Engine Architecture`):**
        *   *View 1 (3-Wave Growth SVG + Mistake Simulator):* Steps from `Wave 1 (Holdings & Securities)` -> `Wave 2 (+ ESG Stewardship, Custody PDF, PII Split & EXT Companion)` -> `Wave 3 (+ EU Custody LEI Same-As Link & Bi-Temporal NAV Restatements)` showing `LOCK-W001` tables untouched (`0 ALTER IN-PLACE`, `0 DROP`), plus a **"Try a Day-2 Mistake"** bar surfacing breaking-change guard overlays (`Formal Spec`: `V5 DV-EVO-001..008`).
        *   *View 2 (4-Scenario Playbook SVG):* Clicking `New Domain / Policy`, `New Columns via EXT epoch=2`, `New ID via Same-As Link`, or `Restated History & Lossless Widening` updates a 3-panel trace (`Day-2 Change Request -> Why Naive SQL Breaks -> Additive Migration & Lock Proof`).
        *   *View 3 (Plain-English 6-Component Day-2 Ops SVG):* Clickable architecture (`1. Wave Sealer` `service/ + project/`, `2. Drift Watch` `service/ + sources/`, `3. Additive Planner` `modeling/horizon.py`, `4. Lock Guard` `verifier/_v5_evolution.py`, `5. Migration Builder` `storage/ + modeling/`, `6. Upgrade Prover` `storage/prover/duckdb_prover.py`).
    6.  `#targets` **Compilation Targets & Multi-Dialect Previews (`11 Targets`, `5 Dialect/Format Tabs`):** Lists all 11 Stage-4 targets (`DuckDB`, `Snowflake`, `BigQuery`, `Databricks UC`, `Postgres`, `SQL Server / Fabric`, `Redshift`, `ClickHouse`, `dbt / automate_dv`, `Apache Iceberg`, `Parquet`) paired with interactive tabs for `DuckDB`, `Snowflake`, `BigQuery`, `Databricks`, and `dbt / automate_dv` using `staging.stg_*` views and Algorithm A.5 hash framing.
    7.  `#quick-start` **3-Mode Adoption Quick Start & Local-First Guarantees:** Tabbed copyable commands across **Web Workbench `:8420`**, **CLI Project & `.opendv.zip`**, and **MCP & Stateless CI**, alongside cards covering OS keyring secrets, model-agnostic harnesses (`agy`, `claude-cli`, `claude`, `gemini`), `CegarPolicy` presets, and loopback security.
*   **Route `/walkthrough/` (`src/pages/WalkthroughPage.tsx`):** Compiles with deterministic env-var precedence (`OPENDV_WALKTHROUGH_VIDEO_URL` checked for `https:` or `/` -> `OPENDV_WALKTHROUGH_YOUTUBE_ID` checked via regex -> `OQ-1` Option A poster + notice + chapters + filterable transcript) plus **4 unpinned Stage 1–4 Highlight Cards** (`public/screenshots/stage-{1..4}-*.webp`, `1280×720`).
*   **Route `/guide/` (`src/pages/GuidePage.tsx`):** Reuses shared `compileGuideMarkdown`, `GuideMarkdownView`, and `GuideDiagrams` extracted/imported from `web/` (single source of truth for both `:8420` Workbench `/guide` and static `/guide/`). Renders `docs/guide/technical-whitepaper.md` with sticky ToC (collapsible `<details>` under `<= 860px`), pure React JSX HTML escaping, local-only image URL checks, fail-closed errors on unknown `[diagram:<id>]` tokens (`workflow-4stage`, `zones-z0-z4`, `five-layer-dag`, `cegar-3loop`) or unresolved relative links, and backtick-aware `splitPipeRow`. Leaves `docs/guide/introduction.md` untouched for Workbench use.

### 2. Curated `data/public_am/` Micro-Slice & Static Fixture Boundary

*   **Offline Fixture Generator (`scripts/website/generate_fixtures.py`):** Kept strictly outside `apps/opendv-website/` so zero `.py` files exist in the website package. Reads bundled `data/public_am/` inputs (`sec_13f_holdings.csv`, `sec_security_master.csv`, `fred_treasury_rates.csv`, `am_esg_stewardship_proxy.parquet`, `am_custody_and_voting_guide.pdf`, `am_stewardship_domain_notes.md`, `wave2_eu_custody_lei_and_drift.parquet`, and `wave2_bitemporal_nav_restatements.csv` — note `wave2_*` files hold Wave 3 multi-jurisdiction and NAV restatement scenarios under preserved dataset filenames). Uses deterministic LLM-free `src/opendv/` lowerers / `:memory:` DuckDB prover against static IR fixtures to emit JSON under `apps/opendv-website/src/data/fixtures/`:
    *   `public-am-slice.json` (`{ waves: WaveSlice[] }`, 3–4 row redacted teaching slice across Waves 1–3)
    *   `dialect-sql-samples.json` (`{ tabs: DialectTabSample[] }` for the 5 dialect/format tabs using `staging.stg_*` reading `bronze.*` and exact Alg A.5 framing)
    *   `sample-proof-rows.json` (`{ zones: ZoneProofRow[], faults: FaultOverlayExample[] }` for `Z0 -> Z4` sample-row proofs and bug overlays)
*   **CI Parity & Build Isolation:** `.github/workflows/pages.yml` installs Bun only (zero Python/`uv`), while `.github/workflows/ci.yml` (`validate-v2`) executes `uv run python scripts/website/generate_fixtures.py --check` so checked-in JSON cannot drift from `src/opendv/`.

### 3. Declarative Diagram State Model & Client Hydration

*   **Typed Diagram Schema (`src/data/diagram-schema.ts`):** Every step and view across Diagrams 1–3 implements typed contracts (`DiagramStep`, `DiagramViewSpec`, `EngineComponentCard`, `QuickStartTab`, `VideoChapterCue`, `WalkthroughHighlight`), with `shortDesc` (`<= 16` words) rendered directly on step cards, active node/edge/track/fault bindings, concrete sample rows, and `{ summary, ruleCodes, whitepaperAnchor }` inside `formalSpec` (kept off primary `/` copy).
*   **Accessible Motion & Mobile Stacking:** State transitions animate `opacity`, `transform`, and `stroke-dashoffset` via CSS only inside `@media (prefers-reduced-motion: no-preference)`; auto-play timers disable under `prefers-reduced-motion: reduce`. Interactive controls use `>= 44×44px` minimum hit targets; on `< 768px` / `<= 860px` viewports, desktop canvases collapse into stacked interactive controls and node selectors across all 3 views of Diagrams 1–3 (eliminating `min-inline-size: 42rem` overflow).
*   **In-Place Client Hydration (`src/client/hydrate.ts`, `< 12,000` chars; built to `dist/assets/hydrate.js < 15 KB` via `src/build.ts`):** Patch the existing 304-line `hydrate.ts` in place (splitting out at most `src/client/stepper.ts` if `hydrate.ts` approaches `12,000` chars) to handle:
    *   Unified URL-reflected state (`?ontology=`, `?zones=`, `?wave=`, `?fault=`, `?view=`), Prev/Next, Play/Pause, track pills, bug toggles, and `aria-live="polite"` announcements.
    *   Video chapter highlighting scoped per `[data-video-scope]` using `[startSec, endSec)` intervals (fixing `e >= 165`), sibling `<video>` auto-pause, transcript filtering, non-seeking transcript jumps under `OQ-1` fallback, and safe click-to-load YouTube `youtube-nocookie.com` iframe creation (`document.createElement`, never `innerHTML`, setting `referrerPolicy="strict-origin-when-cross-origin"` to override `Layout.tsx:81` `no-referrer`; note YouTube reloads `?start=<sec>` on chapter clicks and omits live `timeupdate` sync).
    *   WAI-ARIA tablist keyboard handling + `beforematch` activation for `hidden="until-found"` panels.
    *   SVG `<dialog id="media-lightbox">` cloning that namespaces element IDs, SVG references, ARIA label refs, and active `data-*` state attributes without stripping `<marker>` definitions (exact prefixing mechanics specified in Phase 3).

### 4. Reproducible Audio-First Dual-Video Pipeline (`scripts/video/`)

*   **Pinned Manifest (`scripts/video/manifest.json`):** Locks narrator config (`model: "gemini-3.8-flash-tts"`, `voice: "Kore"`, `speakingRate: 1.0`, `targetLufs: -16`), scene narration copy, cache keys, URL targets / pre-seeded Workbench steps, and chapter specs for both videos (`intro`, `walkthrough`).
*   **5-Stage Generation Workflow (Orchestrated in TS under repo-root `scripts/video/`, resolving Playwright from `apps/opendv-website/node_modules`, zero `.py` in `apps/opendv-website/`):**
    1.  **Cached Audio Synthesis:** Computes SHA-256 content hashes over `(model, voice, speakingRate, narration)` before calling `gemini-api tts` to emit/reuse 24 kHz mono WAVs.
    2.  **Loudness Normalization & Timing:** Runs `ffmpeg` two-pass `loudnorm` (`I=-16:TP=-1.5`) and inspects exact clip durations via `ffprobe`.
    3.  **Per-Scene Browser Capture:** Launches Chromium via Playwright (`NO_PROXY=127.0.0.1,localhost,::1`) at `1920×1080`, `30 fps` CFR—stepping through `/` URL states for the `60–90s` intro and a pre-seeded `data/public_am/` `:8420` Workbench instance for the `3–5 min` walkthrough, matching each scene's trim/pad length to its exact `ffprobe` audio duration, plus emitting the 4 Stage 1–4 `1280×720` WebP cards (`public/screenshots/stage-{1..4}-*.webp`).
    4.  **Mux & Ceiling Check:** Encodes H.264 `yuv420p` (`-tune stillimage -movflags +faststart`) + WebP posters (`1280×720`), placing the intro MP4 (`<= 6 MB`) at `apps/opendv-website/public/video/opendv-intro-1080p30.mp4` and the walkthrough MP4 in gitignored `open-dv/.dev/video-out/opendv-walkthrough-1080p30.mp4` for GitHub Releases upload (+ optional YouTube ID).
    5.  **Derived Captions & Dual Chapter Manifest:** Emits `.vtt`/`.srt` files, `youtube-chapters.txt`, and `apps/opendv-website/src/data/video-chapters.json` (`{ intro: ChapterCue[], walkthrough: ChapterCue[] }`) from cumulative `ffprobe` intervals.

### 5. Shared Documentation & Five Factual Drift Fixes

Phase 1 updates all five discrepancies simultaneously across `docs/guide/technical-whitepaper.md`, `web/src/components/GuideDiagrams.tsx`, `apps/opendv-website/`, and `AGENTS.md`:

1.  **5-Layer DAG & MCP Entrypoint:** List all 5 layers matching `AGENTS.md`: Layer 1 `models`; Layer 2 `project`, `grounding`, `sources`, `parsing`, `verifier`, `storage`; Layer 3 `agents`, `modeling`; Layer 4 `service`; Layer 5 `api`, `cli` (naming `src/opendv/cli/mcp_stdio.py` instead of the nonexistent `opendv.mcp_server` package name).
2.  **`KeyTierEnum` Exact Literal:** Replace `TIER_3_LOCAL_SOURCE` with `TIER_3_LOCAL_SCOPED` matching `src/opendv/models/diagnostics.py`. (Note: `web/src/components/GuideDiagrams.tsx` does not contain `KeyTierEnum`; its fixes target `five-layer-dag` and `cegar-3loop`.)
3.  **Algorithm A.5 Hash Framing & Sentinels:** Add explicit byte-length prefix SQL and prose examples (`<byte_len>:<val>` joined by `'||'`, canonical `'-1:^^'` / `'-2:^^'` null/error sentinels, `UNHEX(SHA256(...))`, and `UNHEX(REPEAT('00', 32))`) to `docs/guide/technical-whitepaper.md` matching `src/opendv/storage/sql_compiler/dialect_hashing.py`.
4.  **Verification Gates `V1–V6b` (+ `V7`/`V8`) & `EVO-01..08` Alignment:** Map `V1` (bipartite DAG, Link bindings, column triage `DV-COL-001`), `V2` (Hub/Link/Sat business keys & BKCC), `V3` (Zero/Ghost keys & raw Sat immutability), `V4` (unstructured spans/OCR/MCP `Alg A.9b`), `V5` (`EvolutionLockSpec`, `field_id`/dialect byte-limit relocation, `DV-EVO-001..008`), `V6` (`DV-DYN-001..015` DuckDB proofs), `V6b` (`ONT-AP-001..005` + `DV-AP-001..012`, distinguishing active PII isolation `DV-AP-009` and `DV-AP-011` in `storage/prover/_batch_probes.py` from the active Transactional Link guard `DV-AP-007` at `src/opendv/verifier/_v6b_vault_ap.py:330, 340` vs retired PII `DV-AP-007`), plus `V7`/`V8` modeling critics (`modeling/critics.py`).
5.  **Stale Copy, Tooling & `AGENTS.md`:** Replace `bronze.stg_*` with `staging.stg_*` reading `bronze.*`; replace `pypdf`/`pypdfium2` with `liteparse` + `Pillow`; standardize setup commands to `uv sync`; update `AGENTS.md:93` (6 structured adapters: `sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`, plus `.pdf`/`.md`/`.docx`/`.txt`), `AGENTS.md:103` (`Bun + React 19 SSG` replacing Astro), and `AGENTS.md:135`; confirm main `README.md` has no `/tour/` links (while updating stale worktree/website `/tour/` links to `/walkthrough/`).

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Performance & Bundle Budgets:**
    *   Every `.ts` / `.tsx` file under `apps/opendv-website/{src,tests,e2e}/` stays `< 12,000` characters (`<= 4,000` estimated tokens, preserving headroom under the `14,997`-char CI cap across Windows CRLF checkouts).
    *   Zero `.py` files anywhere inside `apps/opendv-website/`.
    *   Zero external font/CSS/script CDN requests on normal page load (`public/fonts/*.woff2`, zero remote Markdown images); third-party requests occur only on explicit user click inside an active YouTube facade (`youtube-nocookie.com`).
    *   Self-hosted `opendv-intro-1080p30.mp4` strictly `<= 6 MB` (`1080p30`, `-movflags +faststart`); minified `dist/assets/hydrate.js` strictly `< 15 KB`.
*   **Security & Static Analysis (`uvx semgrep scan --metrics=off`):**
    *   Zero `p/typescript` or `p/security-audit` errors under `apps/opendv-website/src/`: forbid `innerHTML`, `dangerouslySetInnerHTML`, `eval`, and unvalidated dynamic paths; validate `OPENDV_WALKTHROUGH_YOUTUBE_ID` with `/^[A-Za-z0-9_-]{11}$/` and `OPENDV_WALKTHROUGH_VIDEO_URL` as `https:` or relative `/`; apply CSP `frame-src https://www.youtube-nocookie.com` when a YouTube facade is active.
    *   Sanitize Markdown output (pure React JSX text escaping, local-only image URLs, `http:`/`https:`/`#` + validated relative links, fail-closed unknown `[diagram:<id>]` tokens) once inside shared `web/` compiler code.
*   **Accessibility & Responsive Compatibility:**
    *   Strict light-only WCAG 2.1 AA (`<meta name="color-scheme" content="light">`, zero dark-mode overrides) using Claude `DESIGN.md` tokens (`#faf9f5`, `#f5f0e8`, `#efe9de`, `#181715`, `#cc785c`, `#8f442d`, `#5db8a6`, `#e8a55a`, `#5db872`, `#c64545`).
    *   All interactive controls (stepper buttons, fault triggers, wave pills, mobile menu button) meet `>= 44×44px` minimum hit targets, full keyboard operability, `aria-live="polite"` step updates, and zero horizontal overflow across `390×844`, `861–1024px`, and `1440×900` on `/`, `/walkthrough/`, and `/guide/`.
    *   All automated motion disabled under `prefers-reduced-motion: reduce`; off-screen dialect/format panels retain `hidden="until-found"` for in-page Find (`Ctrl/Cmd+F`).
*   **CI & Cross-Platform Determinism:**
    *   `ci.yml` (`validate-v2`) passes `generate_fixtures.py --check`, `ruff`, `pytest tests/architecture/ tests/docs/`, Semgrep (`--metrics=off`), `web` typecheck/lint/test/build, and website `build`, `typecheck`, `lint`, `bun test`, and Playwright E2E on Linux and Windows PowerShell (`NO_PROXY=127.0.0.1,localhost,::1`); `pages.yml` builds in Bun-only isolation.

## Risks & Mitigations

| Risk | Likelihood / Impact | Mitigation |
| :--- | :--- | :--- |
| `.ts`/`.tsx` files exceed `14,997`-char CI token cap on CRLF checkouts | Medium / CI fail | Enforce `< 12,000` chars per file (`tests/build.test.ts`), keep `hydrate.ts` lean or split `stepper.ts` only if needed, and shard diagram SVGs/test suites proactively. |
| Self-hosted `opendv-intro-1080p30.mp4` exceeds `6 MB` ceiling | Medium / Asset budget fail | Keep intro focused at `60–90s`, encode with `-tune stillimage -movflags +faststart`, and fail the build script immediately if output exceeds `6,291,456` bytes. |
| `/guide/#anchor` deep links drift from `docs/guide/technical-whitepaper.md` headings | Low / Broken links | Lock canonical slugs in Phase 1 and assert in `tests/build.test.ts` that every `/` `whitepaperAnchor` resolves in generated `dist/guide/index.html`. |
| `390×844` mobile or `861–1024px` tablet layout overflows horizontally | Medium / E2E fail | Drop `ResizeObserver` and `min-inline-size: 42rem`, enforce `<= 860px` card stacking across all 3 diagram views with `>= 44×44px` controls, and assert `scrollWidth <= clientWidth` across all 3 viewports. |
| Static JSON fixtures drift from `src/opendv/` | Low / Stale examples | Run `uv run python scripts/website/generate_fixtures.py --check` in `.github/workflows/ci.yml` (`validate-v2`) while keeping `pages.yml` Bun-only. |
| YouTube `no-referrer` Error 150/153 when embed facade is configured | High if active / Broken player | Override page-level `no-referrer` with per-iframe `referrerPolicy="strict-origin-when-cross-origin"` + CSP meta, and validate IDs before iframe creation. |

--------------------------------------------------------------------------------

## Alternatives Considered

1. **Cloud Stock-Video MCP (`invideo` MCP) vs. Reproducible Audio-First Pipeline (`gemini-api tts` + Playwright + `ffmpeg`):**
   * *Rejected by author:* Stock templates clash with `DESIGN.md`, cannot drive live Workbench UI screens or SQL/JSON tables, add billing/watermark friction, and cannot be regenerated cleanly from Git copy changes.
   * *Selected:* Local manifest-driven `gemini-api tts` (`gemini-3.8-flash-tts`, voice `Kore`, rate `1.0`, `-16 LUFS`) + deterministic Playwright (`1080p30`) + `ffmpeg` pipeline emitting MP4, WebP posters, `.vtt`/`.srt` captions, and `video-chapters.json`.
2. **Unrelated Synthetic Teaching Dataset vs. Curated `data/public_am/` Micro-Slice:**
   * *Rejected by author:* Inventing a synthetic orders example breaks 1-to-1 continuity across site, walkthrough video, and Quick Start.
   * *Selected:* Plain-labeled 3–4 row slice of bundled `data/public_am/` across Waves 1–3, paired with `fibo` / `glossary` (`--sidecar`) / `arbitrary` domain-mode callouts in Diagram 1.
3. **Committing Two `1080p60` MP4 Videos into Git (`public/video/`) vs. Hybrid Media Hosting:**
   * *Rejected by author:* Bloat breaks Git clones (`~40–180 MB`), CI asset caps, and Pages bandwidth quotas.
   * *Selected:* Hybrid hosting—compressed `60–90s` intro (`<= 6 MB`, `1080p30`) self-hosted on Pages, paired with GitHub Releases + optional `youtube-nocookie.com` click-to-load facade for the `3–5 min` walkthrough. *(Subject to `A-7` escalation if author later chooses Option 1.)*
4. **Single Cramped 4-Step Diagram vs. Three Symmetric 3-View Interactive Diagrams (`Ontology`, `Vault & Proof`, `Day-2 Ops`):**
   * *Selected by author:* Three symmetric 3-view interactive diagrams on `/` driven from `diagram-schema.ts`. *(Subject to `A-7` escalation if author later chooses Option 1.)*
5. **Framework Rewrite (Astro / Next.js / Framer Motion / React Flow) vs. Existing Bun + React 19 SSG + In-Place Vanilla TS:**
   * *Selected:* Retain Bun + React 19 SSG, zero external CDNs, `< 12,000`-char TS/TSX cap, and in-place `hydrate.ts` (extracting `stepper.ts` only if needed).
6. **Live Python/DuckDB Inside Website Deploy (`pages.yml`) vs. Offline Static Fixtures Checked in `ci.yml`:**
   * *Selected:* `scripts/website/generate_fixtures.py` emits static JSON checked on `ci.yml` (`validate-v2`), keeping `pages.yml` Bun-only. *(Subject to `A-7` escalation.)*
7. **Keeping 10-Screen Pinned Gallery on `/` & Duplicate `Introduction` Tab on `/guide/` vs. 3-Route IA Reusing `web/` Guide:**
   * *Selected:* Three clean routes (`/`, `/walkthrough/`, `/guide/`), 4 unpinned Stage 1–4 highlights on `/walkthrough/`, and shared `web/` Markdown/diagram rendering on `/guide/` (preserving `docs/guide/introduction.md` for Workbench `/guide`).
8. **Pre-Release `/walkthrough/` Build Failure (`OQ-1` Option B) or Route Removal (`Option C`) vs. Graceful Fallback (`Option A`):**
   * *Selected (`Option A`):* Render WebP poster, pre-release notice, non-seeking chapters, and filterable transcript by default; mount Release MP4 or YouTube facade automatically when build env vars are supplied.
9. **Raw Code Dumps in Architecture Views vs. Plain-English Functional Components + `Input -> Action -> Output` Cards:**
   * *Selected:* Group `src/opendv/` into 6 plain-English component cards per diagram with subtle package-path notes and formal specs kept inside `<details class="spec-disclosure">`.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

*   **Implementation Base:** All changes execute sequentially on **`open-dv/` `main`** (do not assume uncommitted files in `open-dv/worktrees/website-redesign/` are merged; retire or cherry-pick that worktree before starting).
*   **Hard Boundaries:** Keep every `.ts`/`.tsx` file under `apps/opendv-website/` strictly `< 12,000` characters (`<= 4,000` estimated tokens, below the `14,997`-char CI cap with CRLF headroom), keep built `dist/assets/hydrate.js < 15 KB`, and allow zero `.py` files inside `apps/opendv-website/`.

### Phase 1 · Shared Documentation, Guide Compiler Reuse & Five Drift Fixes

*   **Modify `docs/guide/technical-whitepaper.md`:**
    *   Update the 5-Layer DAG table (`Layer 1`: `models`; `Layer 2`: `project`, `grounding`, `sources`, `parsing`, `verifier`, `storage`; `Layer 3`: `agents`, `modeling`; `Layer 4`: `service`; `Layer 5`: `api`, `cli` referencing `src/opendv/cli/mcp_stdio.py` instead of `opendv.mcp_server`).
    *   Replace `TIER_3_LOCAL_SOURCE` with `TIER_3_LOCAL_SCOPED`.
    *   Add explicit Algorithm A.5 SQL examples using `<byte_len>:<val>`, `'||'` delimiter, `'-1:^^'` / `'-2:^^'` sentinels, `UNHEX(SHA256(...))`, and `UNHEX(REPEAT('00', 32))`.
    *   Align Gate descriptions across `V1–V6b` + `V7`/`V8` (`V1` bipartite DAG + `DV-COL-001`; `V2` Hub/Link/Sat keys + BKCC; `V3` Zero/Ghost + raw Sat immutability; `V4` `Alg A.9b` spans/OCR/MCP; `V5` `EvolutionLockSpec`, `field_id`/dialect byte-limit relocation, `DV-EVO-001..008`; `V6` DuckDB `DV-DYN-001..015`; `V6b` `ONT-AP-001..005` + `DV-AP-001..012` distinguishing active PII split `DV-AP-009` and `DV-AP-011` (`storage/prover/_batch_probes.py`) from the active Transactional Link guard `DV-AP-007` at `src/opendv/verifier/_v6b_vault_ap.py:330, 340`; `V7`/`V8` modeling critics).
    *   Lock exact section anchors for `/` `Formal Spec` deep links: `#abstract`, `#1-three-graph-separation-5-layer-downward-dag`, `#2-three-tier-key-authority-bkcc-resolution`, `#3-3-loop-cegar-synthesis-verification-stack`, `#4-day-2-wave-evolution-evo-01-08-guarantees`, `#5-10k-table-scale-memory-sample-row-proof-11-targets`.
*   **Modify `web/src/components/GuideDiagrams.tsx`:** Update `five-layer-dag` (`L147–173`: Layer 2 `project/, grounding/, sources/, parsing/, verifier/, storage/`; Layer 3 `agents/, modeling/`; Layer 5 `api/, cli/ (84 cmds + mcp_stdio.py)`) and `cegar-3loop` (`L232`: `L1 + V1–V5 & V6b`). (`GuideDiagrams.tsx` contains no `KeyTierEnum`.) Keep `docs/guide/introduction.md` untouched on disk for Workbench `/guide`.
*   **Modify `web/src/build-static.ts` & `web/src/components/GuideMarkdownView.tsx`:** Fix backtick-aware `splitPipeRow` (`L95`), enforce raw-HTML escaping (pure JSX), reject remote non-local Markdown images and unknown `[diagram:<id>]` / unresolved relative links fail-closed, verify slug deduplication, and export `compileGuideMarkdown` / `GuideMarkdownView` / `GuideDiagrams` cleanly for reuse by `apps/opendv-website/`.
*   **Modify `AGENTS.md`:** Fix `L93` (list the 6 structured adapters `sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc` + `.pdf`/`.md`/`.docx`/`.txt`), `L103` (`Bun + React 19 SSG` replacing Astro), and `L135` build/test commands. (Main `README.md` currently contains zero `/tour/` links; keep it unchanged unless stale website links are introduced.)

### Phase 2 · Offline Fixture Generator & CI Parity (`scripts/website/`, `.github/workflows/`)

*   **Create `scripts/website/generate_fixtures.py`:** Lives outside `apps/opendv-website/`, reads bundled `data/public_am/` sources across Waves 1–3 (`wave2_*` holding Wave 3 scenarios), runs deterministic LLM-free `src/opendv/` lowerers and `:memory:` DuckDB prover against static IR fixtures, and emits JSON under `apps/opendv-website/src/data/fixtures/`:
    *   `public-am-slice.json`: `{ waves: { id, label, rows: Record<string, string | number | null>[] }[] }`
    *   `dialect-sql-samples.json`: `{ tabs: { id, label, language, sql }[] }` (`staging.stg_*` reading `bronze.*`, Alg A.5 byte-length framing)
    *   `sample-proof-rows.json`: `{ zones: { zone, table, pkCols, rowPreview }[], faults: { id, ruleCode, title, failingRow, repairedRow, proofMessage }[] }`
*   **Modify `.github/workflows/ci.yml`:** Add `uv run python scripts/website/generate_fixtures.py --check` to `validate-v2` so checked-in JSON cannot drift from `src/opendv/`, while keeping `.github/workflows/pages.yml` Bun-only.

### Phase 3 · Data Contracts, Styles, Client Hydration & Asset Cleanup (`apps/opendv-website/src/` — Compiles Cleanly)

*   **Create `src/data/diagram-schema.ts`:** Define `DiagramStep`, `DiagramViewSpec` (`pipeline`/`derivation`/`arch`, `lineage`/`examples`/`arch`, `waves`/`playbook`/`arch`), `EngineComponentCard` (referencing verified `src/opendv/` paths), `QuickStartTab`, `VideoChapterCue`, and `WalkthroughHighlight`.
*   **Create `src/data/{ontology-diagram-data.ts,vault-diagram-data.ts,day2-diagram-data.ts,walkthrough-data.ts}` & baseline `src/data/video-chapters.json`:** Populate diagram copy, `public_am` rows, opt-in `formalSpec` disclosures, and baseline dual-video chapter schemas (`{ intro: VideoChapterCue[], walkthrough: VideoChapterCue[] }`, breaking the Phase 4/5 circular dependency before `ffprobe` overwrites intervals in Phase 5).
*   **Modify `src/data/{site-data.ts,types.ts}` & `src/lib/base-path.ts`, `src/preview.ts`:** Update nav links (5 links + 2 actions), 3 domain modes (`fibo`, `glossary`, `arbitrary`), 11 targets, 3-tab Quick Start data, and `data-tabs-group` alignment in `types.ts`.
*   **Modify `src/styles/{tokens.css,layout.css,components.css,diagrams.css}`:** Upgrade interactive hit targets from `40px` to `>= 44×44px`; remove `min-inline-size: 42rem`; add `<= 860px` native `popover="auto"` mobile menu, `components.css` collapsible `<details>` ToC styling under `<= 860px`, `< 768px` / `<= 860px` stacked mobile cards (`show-on-mobile`) across Views 1–3, `[hidden] { display: none !important; }`, and `@media (prefers-reduced-motion: no-preference)` transitions.
*   **Modify `src/client/hydrate.ts` (extract `src/client/stepper.ts` only if `hydrate.ts` nears `12,000` chars; zero `innerHTML`):**
    *   Drop the `ResizeObserver` header script and fix `e >= 165` using `[data-video-scope]` `[startSec, endSec)` intervals + sibling `<video>` pause + transcript filtering + non-seeking fallback chapter handling under `OQ-1`.
    *   Wire URL-reflected stepper controls (`?ontology=`, `?zones=`, `?wave=`, `?fault=`, `?view=`), filter pills, fault overlays, Play/Pause timers (disabled under `prefers-reduced-motion: reduce`), `aria-live="polite"`, and WAI-ARIA tabs + `hidden="until-found"` `beforematch`.
    *   Wire `[data-youtube-trigger]` click-to-load `youtube-nocookie.com` iframe creation validated against `/^[A-Za-z0-9_-]{11}$/` via `document.createElement` with `referrerPolicy="strict-origin-when-cross-origin"`.
    *   Fix `<dialog id="media-lightbox">` cloning to prefix `id` attributes (`lb-`), rewrite `url(#...)`, `href`, `xlink:href`, `aria-labelledby`, `aria-describedby`, `marker-*`, and `clip-path` references, and copy active `data-*` state attributes without deleting `<marker>` definitions.

### Phase 4 · Pages, Shared `/guide/` Integration, `build.ts` & Legacy Deletions (`apps/opendv-website/`)

*   **Modify `src/components/Layout.tsx`:** Render 5 nav links + 2 actions, mobile `popovertarget`, updated `L73` `og:image` (`public/screenshots/stage-1-setup.webp` or intro poster), remove `L221` (`12-Screen Tour`) and `L225` (`/tour/`) footer links, remove `/fonts/` CDN links (local `.woff2` only), and emit CSP `frame-src https://www.youtube-nocookie.com` when `OPENDV_WALKTHROUGH_YOUTUBE_ID` is active.
*   **Create `src/pages/GuidePage.tsx`:** Reuse shared `compileGuideMarkdown`, `GuideMarkdownView`, and `GuideDiagrams` from `web/` (validating exact IDs `workflow-4stage`, `zones-z0-z4`, `five-layer-dag`, `cegar-3loop` with fail-closed build throws on unknown tokens) plus sticky ToC (collapsible `<details>` on `<= 860px`).
*   **Create `src/pages/WalkthroughPage.tsx`:** Apply env-var precedence `OPENDV_WALKTHROUGH_VIDEO_URL` (validated `https:` or `/`) -> `OPENDV_WALKTHROUGH_YOUTUBE_ID` (validated regex) -> `OQ-1` Option A poster + pre-release notice + chapters + searchable transcript + 4 unpinned Stage 1–4 cards (`public/screenshots/stage-{1..4}-*.webp`, `1280×720`).
*   **Modify `src/pages/HomePage.tsx`, `src/sections/{HeroSection.tsx,WhyOpenDvSection.tsx,QuickStartSection.tsx}`, Create `src/sections/{OntologyDiagramSection.tsx,VaultDiagramSection.tsx,Day2DiagramSection.tsx,TargetsSection.tsx}`, and Create `src/illustrations/{OntologyDiagramSvg.tsx,VaultDiagramSvg.tsx,Day2DiagramSvg.tsx}`** (keeping every file `< 12,000` chars).
*   **Modify `src/build.ts`:** Emit `/`, `/walkthrough/`, `/guide/`, `404.html` (updating `L119` `/tour/` -> `/walkthrough/`), `sitemap.xml` (fixing `L49` namespace from `http://www.w3.org/2000/svg` to `http://www.sitemaps.org/schemas/sitemap/0.9` and replacing `/tour/` with `/walkthrough/` + `/guide/`), `robots.txt`, `.nojekyll`, and bundle client TS into `dist/assets/hydrate.js`.
*   **Delete legacy pages, sections, data, and `public/` assets (now unreferenced by `HomePage.tsx` / `build.ts`):** Remove `src/data/{explorer-screens-data.ts,wizard-screens-data.ts,workbench-data.ts,tour-data.ts,pipeline-data.ts,ecosystem-data.ts}`, `src/pages/TourPage.tsx`, `src/sections/{HowItWorksSection.tsx,VerifierDeepDiveSection.tsx,WorkbenchShowcaseSection.tsx,VideoTourSection.tsx,EcosystemCliSection.tsx}`, `src/illustrations/{InferenceMatrixDiagram.tsx,SixGateVerifierDiagram.tsx,VaultFirewallDiagram.tsx}`, legacy `public/screenshots/shot-*.{png,webp}`, and legacy `public/video/opendv-tour-*` + `public/video/opendv-walkthrough-1080p60.mp4`.

### Phase 5 · Reproducible Audio-First Dual-Video & Stage 1–4 Stills Pipeline (`scripts/video/`)

*   **Create `scripts/video/{manifest.json,tts.ts,capture.ts,mux.ts,captions.ts,build_videos.ts}`:**
    *   Pin `manifest.json` (`model: "gemini-3.8-flash-tts"`, `voice: "Kore"`, `speakingRate: 1.0`, `targetLufs: -16`), scene definitions, and pre-seeded `data/public_am/` `:8420` Workbench launch command; resolve Playwright via `apps/opendv-website/node_modules`.
    *   Invoke `gemini-api tts --model gemini-3.8-flash-tts --voice Kore` with content-hash WAV caching, run two-pass `ffmpeg` `loudnorm` + `ffprobe` inspection, capture `1920×1080` `30 fps` CFR scenes matching cumulative `ffprobe` durations (`NO_PROXY=127.0.0.1,localhost,::1`), encode H.264 `yuv420p` (`-tune stillimage -movflags +faststart`), emit Stage 1–4 `1280×720` WebP stills (`apps/opendv-website/public/screenshots/stage-{1..4}-*.webp`), write intro MP4 (`<= 6 MB`) to `apps/opendv-website/public/video/opendv-intro-1080p30.mp4`, write walkthrough MP4 to gitignored `open-dv/.dev/video-out/opendv-walkthrough-1080p30.mp4`, and overwrite `apps/opendv-website/src/data/video-chapters.json` + `.vtt`/`.srt` + `youtube-chapters.txt`.

### Phase 6 · Automated Unit, Security & E2E Test Suite (`apps/opendv-website/`)

*   **Modify `tests/build.test.ts` (shard by concern if approaching `12,000` chars):**
    *   Remove stale `/tour/` and `shot-*` assertions; assert `< 12,000` chars per `.ts`/`.tsx` (`< 14,997` CI cap), zero `.py` under `apps/opendv-website/`, `dist/assets/hydrate.js < 15 KB`, valid `sitemap.xml` `http://www.sitemaps.org/schemas/sitemap/0.9` namespace, resolved `/guide/#<anchor>` slugs, zero banned drift literals (including disambiguated PII `DV-AP-007` regex vs active Transactional Link rule), zero `innerHTML`/`dangerouslySetInnerHTML`, fail-closed unknown `[diagram:bad_id]` and unresolved links, backticked pipes, fixture parity with `dist/`, and mandatory `opendv-intro-1080p30.mp4 <= 6 MB` size check.
*   **Modify `e2e/website.pw.ts` (shard by route if approaching `12,000` chars):**
    *   Remove stale `/tour/` and `shot-*` checks; test `/`, `/walkthrough/`, and `/guide/` at `1440×900`, `861–1024px` (tablet header wrap), and `390×844` (`scrollWidth <= clientWidth`, `>= 44×44px` hit targets, `prefers-reduced-motion: reduce`).
    *   Verify all 3 views of Diagrams 1–3, fault overlays (`L1`, `V1`, `DV-AP-009`, `DV-EVO-006`), 3-tab Quick Start & 5 dialect/format tabs, SVG lightbox `<marker>` IDs + active `data-*` preservation, offline `/` `<video>` playback, `/walkthrough/` `OQ-1` fallback + transcript filtering, and zero external CDN requests on load.

--------------------------------------------------------------------------------

## Verification Plan

**Run all commands from `open-dv/`** (on Windows PowerShell, execute commands sequentially and check `$LASTEXITCODE -eq 0` instead of `&&` or exit-masking `;`):

| Verification Gate | Exact Command (`open-dv/` CWD) | Pass Criteria |
| :--- | :--- | :--- |
| **Fixture Parity Check** | `uv run python scripts/website/generate_fixtures.py --check` | Zero diff against static IR inputs & `src/opendv/` lowerers / `DuckDB` prover. |
| **Python Lint & Architecture/Docs Tests** | `uv run ruff check src tests scripts && uv run pytest tests/architecture/ tests/docs/ -v` | Exit `0`, zero Ruff/architecture/doc-sync failures. |
| **Static Build (`Pages Base Path`)** | `OPENDV_SITE_BASE_PATH=/open-dv bun run --cwd apps/opendv-website build` *(PowerShell: `$env:OPENDV_SITE_BASE_PATH="/open-dv"; bun run --cwd apps/opendv-website build`)* | Emits `/`, `/walkthrough/`, `/guide/`, `404.html`, valid `sitemap.xml`, `robots.txt`, `.nojekyll`; zero `/tour/`; `hydrate.js < 15 KB`; intro MP4 `<= 6 MB`. |
| **Website Typecheck & Lint** | `bun run --cwd apps/opendv-website typecheck && bun run --cwd apps/opendv-website lint` | Exit `0`, zero TypeScript or Biome diagnostics. |
| **Website Unit & Invariant Tests** | `bun run --cwd apps/opendv-website test` | All tests pass: `< 12,000` chars per `.ts`/`.tsx`, zero `.py`, `hydrate.js < 15 KB`, fail-closed `[diagram:<id>]`, backticked pipes, drift scan clean. |
| **Semgrep Security Scan** | `uvx semgrep scan --config p/typescript --config p/security-audit --error --metrics=off apps/opendv-website/src` | Exit `0`, zero `innerHTML`, unsafe URLs, or unvalidated IDs. |
| **Playwright E2E Suite** | `bun --cwd apps/opendv-website x playwright install chromium && NO_PROXY=127.0.0.1,localhost,::1 bun run --cwd apps/opendv-website test:e2e` *(PowerShell: `$env:NO_PROXY="127.0.0.1,localhost,::1"; bun run --cwd apps/opendv-website test:e2e`)* | Green across `1440×900`, `861–1024px`, `390×844`, and `prefers-reduced-motion: reduce`; offline `/` `<video>` plays; 0 console errors; 0 3P network calls on load. |
| **Shared Workbench `/guide` Parity** | `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web test && bun run --cwd web build` | `web/` passes typecheck, Biome, Vitest, and build with shared whitepaper & `GuideDiagrams.tsx`. |
| **Video Pipeline QA (When Rendering)** | `bun run scripts/video/build_videos.ts` | Intro `<= 6 MB` (`1080p30`, `-tune stillimage -movflags +faststart`), Stage 1–4 WebPs emitted, `-16 LUFS` verified, `.vtt`/`video-chapters.json` match `ffprobe`. |
