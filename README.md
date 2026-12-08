# `open-dv` — Data Vault 2.0 Modeller, Prover & Multi-Dialect Compiler (`2.0.0`)

[![Website: opendv.nogoo9.xyz](https://img.shields.io/badge/Website-opendv.nogoo9.xyz-141413.svg)](https://opendv.nogoo9.xyz/)
[![Architecture: Zero Unverified LLM SQL](https://img.shields.io/badge/Architecture-Zero%20Unverified%20LLM%20SQL-cc785c.svg)](docs/designs/v2-clean-sheet-architecture.md)
[![Data Vault: 2.0 Verified](https://img.shields.io/badge/Data%20Vault-2.0%205--Zone%20(Z0--Z4)-181715.svg)](docs/DV2_AGENT_REFERENCE_GUIDE.md)
[![Ontology Grounding: FIBO Pack v2 + Glossary](https://img.shields.io/badge/Ontology%20Grounding-FIBO%20Pack%20v2%20%2B%20Glossary-2d7a4f.svg)](docs/components/grounding/user-guide.md)
[![Modeling Engine: Two-Mode DV 2.0](https://img.shields.io/badge/Modeling%20Engine-Two--Mode%20DV%202.0-2d7a4f.svg)](docs/components/modeling/user-guide.md)
[![Unstructured Parsing: LiteParse + Pillow](https://img.shields.io/badge/Unstructured%20Parsing-LiteParse%20%2B%20Pillow-2d7a4f.svg)](docs/components/parsing/user-guide.md)
[![Project State: Multi-Wave SPI](https://img.shields.io/badge/Project%20State-Multi--Wave%20SPI-2d7a4f.svg)](docs/components/project/user-guide.md)
[![Design System: WCAG 2.1 AA](https://img.shields.io/badge/Design%20System-Claude%20WCAG%20AA-8f442d.svg)](DESIGN.md)
[![Storage Targets: 11 Emitters](https://img.shields.io/badge/Emitters-11%20Targets-2d7a4f.svg)](src/opendv/storage/)

> **Website & Resources:** [Interactive Overview](https://opendv.nogoo9.xyz/) · [7 Live Workbench Video Tutorials](https://opendv.nogoo9.xyz/tutorials/) · [Engineering Blog](https://opendv.nogoo9.xyz/blog/) · [Technical Whitepaper](https://opendv.nogoo9.xyz/blog/technical-whitepaper/) · [Meet the Collective](https://opendv.nogoo9.xyz/about/) · [Changelog](CHANGELOG.md)

**`open-dv`** turns spreadsheets, SQLite/DuckDB/Parquet tables, cloud catalogs, and PDF/Word domain documents into a verified **Data Vault 2.0** warehouse (**Hubs**, **Links**, **Satellites**, **PITs**, **Bridges**, and **Reference Tables**).

LLM agents propose business concepts and schema designs in typed JSON (`OntologyDelta` and declarative `VaultSchemaIR v2.0`), while deterministic Python verifiers (`L1` + `V1–V6/V6b` + `V7` + `V8` Horizon Critic), an in-memory DuckDB prover, and pure SQL compilers verify every invariant and emit DDL across **11 warehouse targets**—**never trusting an LLM to write raw SQL**.

### Why Open-DV? (Failure Modes Eliminated & Three Core Pillars)

| What Breaks in Naive Pipelines | How Open-DV Solves It |
| :--- | :--- |
| **Silent Key Collisions Across Files** (`cik` means filer in 13F vs issuer in Security Master) | **1. Infer Shared Meaning Before SQL:** Profile tables + PDFs locally (`LiteParse`), pause at **Clarification Holds**, and commit typed **Graph A** ontology locks. |
| **Overwritten Audit History & Fragile Alters** (`UPDATE` destroys restated NAVs) | **2. AI Plans JSON; Firewall Proves SQL:** Agents emit `VaultSchemaIR v2.0` inside **3-Loop CEGAR**; deterministic `V1–V6/V6b` gates + `:memory:` DuckDB prove every table. |
| **Heavy DV 2.0 Boilerplate & Unguarded LLM SQL Drift** | **3. Seal Waves & Evolve Additively:** Gate **V8 Horizon Critic (`BRK-01..08`)** predicts Day-2 breakages (e.g., `HLD_BRK_001`), while `sal_*`, `mas_*`, and EXT tables absorb Wave 2 schemas without `ALTER IN-PLACE`. |

- **Local-First Security:** API keys remain in your OS keyring (`KeyringSecretStore`), model harnesses (`agy`, `claude-cli`, `claude`, `gemini`) swap freely under `CegarPolicy`, and `opendv serve` fails closed on non-loopback binds (`127.0.0.1:8420`).

---

## Table of Contents

1. [How Open-DV Works](#1-how-open-dv-works)
2. [5-Minute Quick Start (Project Platform + Web Workbench)](#2-5-minute-quick-start-project-platform--web-workbench)
3. [Multi-Wave Evolution & `.opendv.zip` Bundles](#3-multi-wave-evolution--opendvzip-bundles)
4. [Standalone CLI Tools (No Project DB Required)](#4-standalone-cli-tools-no-project-db-required)
5. [4-Stage Web Workbench & 11 Export Targets](#5-4-stage-web-workbench--11-export-targets)
6. [Documentation Map (User Guides, Contributors & Architecture)](#6-documentation-map-user-guides-contributors--architecture)
7. [Developer Checks & Tests](#7-developer-checks--tests)

---

## 1. How Open-DV Works

Open-DV gives you two ways to work (see [`docs/designs/platform-workflow-vision.md`](docs/designs/platform-workflow-vision.md)):

- **As an End-to-End Platform:** [`opendv.project`](docs/components/project/README.md) coordinates source files, semantic grounding, ontology revisions, Data Vault verification, DDL compilation, and multi-wave history inside a single portable workspace (`.opendv/projects/<id>/project.sqlite`).
- **As Standalone Tools:** [`parse`](docs/components/parsing/user-guide.md), [`ontology`](docs/components/grounding/user-guide.md), and [`model`](docs/components/modeling/user-guide.md) also run statelessly from the CLI or Python with zero workspace state—handy for CI pipelines and external coding agents.

```mermaid
flowchart LR
    INIT["1. Create Project<br/>opendv project init"] --> SRC["2. Attach &amp; Profile<br/>CSVs, SQL, Parquet, PDFs"]
    SRC --> ONT["3. Ground Ontology<br/>FIBO Pack v2 / Glossary"]
    ONT --> VAULT["4. Build &amp; Verify DV 2.0<br/>3-Loop CEGAR + DuckDB Prover"]
    VAULT --> DDL["5. Export Target DDL<br/>11 SQL / dbt / Iceberg Targets"]
    DDL -. "Seal Wave &amp; Reload (.opendv.zip)<br/>Add Wave N+1 Data" .-> SRC
```

---

## 2. 5-Minute Quick Start (Project Platform + Web Workbench)

Requires **Python 3.12+**, **`uv`**, and **Bun 1.x**.

### Step 1: Install & Check Your Environment

```bash
# Install Python dependencies and unified `opendv` CLI
uv sync

# Build the React 19 Web Workbench UI
bun install --cwd web
bun run --cwd web build

# Check CLI, schemas, and configured AI harnesses
uv run opendv --json doctor
```

Configure an LLM provider key in your OS keyring (stored safely outside project files and never included in `.opendv.zip` exports):

```bash
uv run opendv secrets set ANTHROPIC_API_KEY --prompt
uv run opendv --json settings show
```

### Step 2: Run Your First End-to-End Project (Create -> Ontology -> DV 2.0 -> DDL Export)

Try it on the bundled Asset Management sample dataset ([`data/public_am/`](data/public_am/) — full tutorial in [`examples/v2_asset_management/README.md`](examples/v2_asset_management/README.md)):

```bash
# 1. Create a new project (choose fibo, glossary, or arbitrary domain mode)
uv run opendv project init --project am_demo --namespace asset_management --starter-pack multi_asset_ibor

# 2. Attach structured tables and a domain PDF
uv run opendv source attach --project am_demo --kind csv --uri data/public_am/sec_13f_holdings.csv
uv run opendv source attach --project am_demo --kind pdf --uri data/public_am/am_custody_and_voting_guide.pdf

# 3. Ground columns & document concepts into a committed ontology
uv run opendv ontology construct --project am_demo --discovery-mode incremental_new --wait

# 4. Synthesize and prove a 5-Zone Data Vault 2.0 model (VaultSchemaIR v2.0)
uv run opendv vault build --project am_demo --policy balanced --wait
uv run opendv --json vault verify --project am_demo

# 5. Compile and export runnable SQL / dbt deliverables
uv run opendv --json storage compile --project am_demo --target duckdb_local --verify-runtime
uv run opendv storage export --project am_demo --target duckdb_local --out ./out_ddl
```

> **Arbitrary Domains (No FIBO/Glossary Needed):** Pass `--domain-mode arbitrary` on `opendv project init` to have Step 4 auto-bootstrap a domain glossary (`BOOTSTRAP -> REVIEW HOLD -> PIN`) from your catalog comments, sidecar data dictionaries (`--sidecar`), and value profiles.

### Step 3: Launch the Web Workbench (`:8420`)

Prefer a visual interface? Start the local Workbench server:

```bash
uv run opendv serve --host 127.0.0.1 --port 8420
```

Open **`http://127.0.0.1:8420`** in your browser. Loopback access needs no login tokens (remote non-loopback `--host` binding fails closed unless `--allow-remote-unauthenticated` is passed).

---

## 3. Multi-Wave Evolution & `.opendv.zip` Bundles

Open-DV preserves existing **Hub business keys**, **Link grains**, and **historical hash diffs** when new data arrives later:

```bash
# Seal Wave 1 once certified (freezes inputs & writes additive EvolutionLockSpec rules)
uv run opendv project wave seal --project am_demo

# Attach Wave 2 data — `opendv.project` automatically opens wave-2 carrying prior state
uv run opendv source attach --project am_demo --kind parquet --uri data/public_am/am_esg_stewardship_proxy.parquet
uv run opendv ontology construct --project am_demo --discovery-mode incremental_new --wait
uv run opendv vault build --project am_demo --policy balanced --wait
uv run opendv --json storage migrate --project am_demo --target duckdb_local --seal

# Export a portable bundle (excludes secrets) and reload it on any machine
uv run opendv project export --project am_demo --out am_demo.opendv.zip
uv run opendv project import am_demo.opendv.zip --conflict rename
```

---

## 4. Standalone CLI Tools (No Project DB Required)

Every component also runs statelessly for scripting, CI checks, or external coding agents:

```bash
# 1. Unstructured Parsing: inspect a PDF and export DuckDB-ready JSONL chunks
uv run opendv --json parse inspect data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json parse extract data/public_am/am_custody_and_voting_guide.pdf --pages 1-2 --out doc_ir.json
uv run opendv --json parse export doc_ir.json --target chunks --format jsonl --out chunks.jsonl

# 2. Ontology Grounding: search FIBO Pack v2 or ground a local profile deterministically
uv run opendv --json ontology fibo-qa --query "CUSIP"
uv run opendv --json model profile --sources-file manifest.json --sidecar dict.xlsx --include-catalog-comments --out profile.json
uv run opendv --json ontology ground --profile profile.json --glossary glossary.yaml --mode deterministic_only --skip-reason "local_check" --out grounding_resp.json
uv run opendv --json ontology project --grounding grounding_resp.json --profile profile.json --glossary glossary.yaml --out graph_a.yaml

# 3. DV 2.0 Verification: check an agent-authored VaultSchemaIR v2.0 draft with DuckDB proving
uv run opendv --json model verify --input req.json --draft-ir draft_ir.json --profile profile.json
```

All `84` CLI subcommands across `13` command groups are documented in [`docs/16-cli-reference.md`](docs/16-cli-reference.md) (plus `--api-url http://127.0.0.1:8420` remote proxying and `opendv mcp serve` for AI coding tools).

---

## 5. 4-Stage Web Workbench & 11 Export Targets

### 4-Stage Web Workbench (`web/`, styled with [`DESIGN.md`](DESIGN.md))

Watch all **7 live feature tutorials with voiceover and closed captions** at [**opendv.nogoo9.xyz/tutorials/**](https://opendv.nogoo9.xyz/tutorials/).

| Stage 1 · Setup & Source Profiling | Stage 2 · Ontology Studio & Clarification Holds |
| :---: | :---: |
| ![Stage 1: Setup & Profiling](apps/opendv-website/public/screenshots/stage-1-setup.webp)<br/>Attach tabular files + PDFs, inspect profiled columns, and configure harnesses & budget. | ![Stage 2: Ontology Studio](apps/opendv-website/public/screenshots/stage-2-ontology.webp)<br/>Inspect FIBO Pack v2 / Glossary evidence spans and resolve Clarification Holds before SQL. |
| **Stage 3 · 5-Zone Vault, Scorecard & Horizon Proof** | **Stage 4 · Multi-Target Compile, Seal & Wave 2** |
| ![Stage 3: Vault Model & Proof](apps/opendv-website/public/screenshots/stage-3-vault-proof.webp)<br/>Inspect `Z0–Z4` lineage, deterministic Rule Scorecard, Sample-Row Proof, and Gate V8 fragility verdicts. | ![Stage 4: Compile & Export](apps/opendv-website/public/screenshots/stage-4-compile-seal.webp)<br/>Seal certified waves into `EvolutionLockSpec`, query live DuckDB, and export across 11 targets. |

| Tab | Route | What You Do Here |
| :--- | :--- | :--- |
| **Workspace (`Project Hub` + `4-Stage` Lifecycle)** | `/` · `/projects/:id` · `/projects/:id/{setup,concepts,vault,export}` | Start at `Projects Landing` or `Project Hub`, then move through **`1. Setup & Data`**, **`2. Business Concepts`**, **`3. Vault Model & Proof`** (**5-Zone** `Z0–Z4` + `information_mart`, Rule Scorecard, Fragility, Sample-Row Proof, and **`Guided ⇄ Observatory`** view with live **`Budget Meter`**), and **`4. Compile & Export`** (**Wave Seal**, 11 targets, DuckDB query runner). |
| **Run Explorer** | `/projects/:id/runs` | Watch live SSE execution logs, compare CEGAR iteration diffs, adjust budgets, and review Horizon Critic checks. |
| **Guide** | `/guide?tab=intro\|whitepaper` | Read the bundled offline Open-DV Introduction and Technical Whitepaper (`docs/guide/`) with interactive architecture diagrams. |
| **Settings** | `/settings` | Pick your AI harness (`agy`, `claude-cli`, `claude`, `gemini`), `CegarPolicy` preset, OS keyring secrets, and MCP registration. |

### 11 Deterministic Stage-4 Targets (`src/opendv/storage/`)

- **SQL Dialects (`8`):** `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`
- **Formats & Orchestrators (`3`):** `iceberg`, `parquet`, `dbt` (`--dbt-dialect` configurable)

---

## 6. Documentation Map (User Guides, Contributors & Architecture)

### Component Guides (`docs/components/`)

Each component provides an entry README, a practical **User Guide** (with walkthroughs & examples), a detailed **Contributor Guide** (module maps, layer rules & test gates for coding agents), and an **Architecture Design** doc:

| Component | Entry README | User Guide (Simple & Examples) | Contributor Guide (For Agents) | Architecture Design (Diagrams & Tradeoffs) |
| :--- | :--- | :--- | :--- | :--- |
| **Project State (`opendv.project`)** | [`README`](docs/components/project/README.md) | [`User Guide`](docs/components/project/user-guide.md) | [`Contributor Guide`](docs/components/project/contributor-guide.md) | [`Project State Architecture`](docs/designs/project-state-component.md) |
| **Ontology Grounding (`opendv.grounding`)** | [`README`](docs/components/grounding/README.md) | [`User Guide`](docs/components/grounding/user-guide.md) | [`Contributor Guide`](docs/components/grounding/contributor-guide.md) | [`FIBO Pack v2`](docs/designs/ontology-grounding-engine-and-fibo-pack.md) · [`Arbitrary Domain`](docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · [`Unstructured Step 4`](docs/designs/unstructured-ontology-grounding-and-step4-unification.md) |
| **DV 2.0 Modeling (`opendv.modeling`)** | [`README`](docs/components/modeling/README.md) | [`User Guide`](docs/components/modeling/user-guide.md) | [`Contributor Guide`](docs/components/modeling/contributor-guide.md) | [`DV 2.0 Modeling & Governance`](docs/designs/dv2-modeling-engine-and-governance.md) |
| **Unstructured Parsing (`opendv.parsing`)** | [`README`](docs/components/parsing/README.md) | [`User Guide`](docs/components/parsing/user-guide.md) | [`Contributor Guide`](docs/components/parsing/contributor-guide.md) | [`Unstructured Parsing Engine`](docs/designs/unstructured-parsing-engine.md) |

### Platform Specs, Skills & Codebase Layout

- **Platform Vision & Design Sitemap:** [`docs/designs/platform-workflow-vision.md`](docs/designs/platform-workflow-vision.md) · [`docs/designs/SITEMAP.md`](docs/designs/SITEMAP.md)
- **System & UI Architecture:** [`docs/designs/v2-clean-sheet-architecture.md`](docs/designs/v2-clean-sheet-architecture.md) · [`docs/designs/app-e2e-experience-redesign.md`](docs/designs/app-e2e-experience-redesign.md) · [`docs/designs/v2-workbench-ui-design.md`](docs/designs/v2-workbench-ui-design.md) · [`DESIGN.md`](DESIGN.md)
- **Built-In Guide & Whitepaper:** [`docs/guide/introduction.md`](docs/guide/introduction.md) · [`docs/guide/technical-whitepaper.md`](docs/guide/technical-whitepaper.md)
- **Scenarios, Blueprints & CLI Reference:** [`docs/16-cli-reference.md`](docs/16-cli-reference.md) · [`docs/29-discovery-grounding-and-evolution-scenarios.md`](docs/29-discovery-grounding-and-evolution-scenarios.md) · [`docs/30-enterprise-dv2-modeling-and-loop-engineering.md`](docs/30-enterprise-dv2-modeling-and-loop-engineering.md) · [`docs/31-v2-e2e-requirements-gaps-and-uat-spec.md`](docs/31-v2-e2e-requirements-gaps-and-uat-spec.md) · [`docs/32-v2-user-experience-and-scenario-guide.md`](docs/32-v2-user-experience-and-scenario-guide.md)
- **DV 2.0 Rules & Theory:** [`docs/DV2_AGENT_REFERENCE_GUIDE.md`](docs/DV2_AGENT_REFERENCE_GUIDE.md) · [`docs/00`](docs/00-mission-vision-and-functional-requirements.md) · [`01`](docs/01-core-modelling-spec.md) · [`02`](docs/02-schema-stability-and-evolution.md) · [`04`](docs/04-unstructured-and-multimodal-dv2.md) · [`05`](docs/05-elm-calculus-and-reference-algorithms.md) · [`14`](docs/14-end-to-end-consistency-and-scenarios-audit.md) · [`24`](docs/24-ontology-studio-engineering-learnings.md)
- **External & Repo Agent Skills:** [`.agents/skills/data-vault-2-modeling/`](.agents/skills/data-vault-2-modeling/SKILL.md) · [`.agents/skills/opendv-grounding/`](.agents/skills/opendv-grounding/SKILL.md) · [`.agents/skills/opendv-modeling/`](.agents/skills/opendv-modeling/SKILL.md) · [`.agents/skills/opendv-parsing/`](.agents/skills/opendv-parsing/SKILL.md) · [`.agents/skills/opendv-website-regen/`](.agents/skills/opendv-website-regen/SKILL.md)
- **Team & Collective:** [opendv.nogoo9.xyz/about/](https://opendv.nogoo9.xyz/about/) (13 cats, 2 humans, plus Claude, Gemini & Google Antigravity)
- **Core Directories:** [`src/opendv/`](src/opendv/) (5-layer Python package), [`web/`](web/) (React 19 Workbench), [`schemas/v2/`](schemas/v2/) (OpenAPI/CLI/error contracts), and [`docs/archive/`](docs/archive/README.md) (archived V1 docs & mockups).

---

## 7. Developer Checks & Tests

```bash
# CLI & contract checks
uv run opendv --help
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast

# Non-live Python test suite, lint & static typecheck
uv run pytest tests/ -m "not live_provider" -q
uv run ruff check src tests scripts
uv run mypy src

# Web Workbench & static site
bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test
bun run --cwd apps/opendv-website build
```

## License

Apache License 2.0. See `LICENSE` for details.
