# `open-dv` — Data Vault 2.0 Modeller, Prover & Multi-Dialect Compiler (`2.4.0`)

[![PyPI version](https://img.shields.io/pypi/v/open-dv-py.svg?color=2d7a4f&label=PyPI%20open-dv-py)](https://pypi.org/project/open-dv-py/)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/nogoo9/open-dv/badge)](https://scorecard.dev/viewer/?uri=github.com/nogoo9/open-dv)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18040/badge)](https://www.bestpractices.dev/projects/18040)
[![Semgrep SAST](https://img.shields.io/github/actions/workflow/status/nogoo9/open-dv/ci.yml?branch=main&label=Semgrep%20SAST&logo=semgrep&logoColor=white)](https://github.com/nogoo9/open-dv/actions/workflows/ci.yml)
[![Website: opendv.nogoo9.xyz](https://img.shields.io/badge/Website-opendv.nogoo9.xyz-141413.svg)](https://opendv.nogoo9.xyz/)
[![Architecture: Zero Unverified LLM SQL](https://img.shields.io/badge/Architecture-Zero%20Unverified%20LLM%20SQL-cc785c.svg)](docs/designs/v2-clean-sheet-architecture.md)
[![Data Vault: 2.0 Verified](https://img.shields.io/badge/Data%20Vault-2.0%205--Zone%20(Z0--Z4)-181715.svg)](docs/DV2_AGENT_REFERENCE_GUIDE.md)
[![Storage Targets: 11 Emitters](https://img.shields.io/badge/Emitters-11%20Targets-2d7a4f.svg)](src/opendv/storage/)

> **Website & Resources:** [Interactive Overview](https://opendv.nogoo9.xyz/) · [8 Live Workbench & Co-Pilot Tutorials](https://opendv.nogoo9.xyz/tutorials/) · [YouTube Playlist](https://www.youtube.com/playlist?list=PLLllCgqXPINo) · [Engineering Blog](https://opendv.nogoo9.xyz/blog/) · [Technical Whitepaper](https://opendv.nogoo9.xyz/blog/technical-whitepaper/) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Changelog](CHANGELOG.md)

**`open-dv`** is a local-first **4-Stage Data Vault 2.0 Workbench & Compiler**. Ingest CSV, Parquet, Excel, SQL databases, and PDF/Word documents, reconcile business concepts with **100% column accountability**, and prove deterministic Data Vault 2.0 SQL (**Hubs**, **Links**, **Satellites**, **PITs**, **Bridges**, and **Reference Tables**) across **11 warehouse targets** inside in-memory DuckDB.

AI agents propose business concepts and declarative `VaultSchemaIR v2.0` models, while deterministic Python gates (`L1` + `V1–V8`) and pure SQLGlot compilers verify every invariant—**never trusting an LLM to write raw SQL**.

### Launch the Local Workbench

Install from PyPI as `open-dv-py` (`Python 3.12+` required; Web Workbench static assets and offline `tiktoken` vocabulary are bundled):

```bash
uv tool install open-dv-py   # or: pip install open-dv-py
opendv serve
```

Or run directly from a source checkout with `uv` (plus **Bun 1.x** when rebuilding the `web/` frontend):

```bash
uv sync && uv run opendv serve
```

Open **`http://127.0.0.1:8420`** in your browser. Loopback access needs no login tokens, API keys stay in your OS keyring (`KeyringSecretStore`), and `opendv serve` fails closed on non-loopback binds (`--allow-remote-unauthenticated` required otherwise).

> **Building the Web UI from a fresh source checkout?** Run `bun install --cwd web && bun run --cwd web build` before `uv run opendv serve`, then check configured AI harnesses (`agy`, `claude-cli`, `claude`, `gemini`) with `uv run opendv --json doctor`.

### Why Open-DV?

| What Breaks in Naive Pipelines | How the Open-DV Workbench Solves It |
| :--- | :--- |
| **Silent Key Collisions Across Files** | Profile tables and PDFs locally, surface ambiguous IDs as **Clarification Holds**, and lock shared business concepts before modeling. |
| **Overwritten Audit History & Fragile Alters** | Generate immutable **5-Zone** (`Z0–Z4`) Data Vault structures where updates append with full hash-diff history—no destructive `ALTER IN-PLACE`. |
| **Unguarded Prompt-to-SQL & Silent Drops** | Agents emit declarative `VaultSchemaIR v2.0`; **100% column accountability** and `:memory:` DuckDB proofs enforce zero unmapped columns and PII isolation. |

---

## Table of Contents

1. [4-Stage Web Workbench & Governance Controls](#1-4-stage-web-workbench--governance-controls)
2. [Four Ways to Adopt Open-DV (Workbench, CLI, MCP, Skills)](#2-four-ways-to-adopt-open-dv-workbench-cli-mcp-skills)
3. [Multi-Wave Evolution & `.opendv.zip` Portability](#3-multi-wave-evolution--opendvzip-portability)
4. [11 Deterministic Export Targets](#4-11-deterministic-export-targets)
5. [Documentation Map (User Guides, Contributors & Architecture)](#5-documentation-map-user-guides-contributors--architecture)
6. [Developer Checks & Tests](#6-developer-checks--tests)

---

## 1. 4-Stage Web Workbench & Governance Controls

The React 19 Workbench (`web/`, styled with [`DESIGN.md`](DESIGN.md)) guides data engineers through a **4-Stage** lifecycle with live **`Budget Meter`** telemetry, **`Run Explorer`** SSE logs, and an offline **`Guide`** reader:

### Core 4-Stage Workflow Overview

Watch all **8 live Workbench & Pure-CLI Co-Pilot tutorials with voiceover and closed captions** at [**opendv.nogoo9.xyz/tutorials/**](https://opendv.nogoo9.xyz/tutorials/) or on the [**Open-DV YouTube playlist**](https://www.youtube.com/playlist?list=PLLllCgqXPINo). The screenshots below illustrate the Core 4-Stage Workflow Overview:

| Stage 1 · Setup & Data | Stage 2 · Business Concepts |
| :---: | :---: |
| ![Stage 1: Setup & Profiling](apps/opendv-website/public/screenshots/stage-1-setup.webp)<br/>Attach structured tables and PDFs, configure harnesses & budgets, and inspect profiled columns. | ![Stage 2: Ontology Studio](apps/opendv-website/public/screenshots/stage-2-ontology.webp)<br/>Inspect grounded concepts, evidence spans, and resolve Clarification Holds before SQL. |
| **Stage 3 · Vault Model & Proof** | **Stage 4 · Compile & Export** |
| ![Stage 3: Vault Model & Proof](apps/opendv-website/public/screenshots/stage-3-vault-proof.webp)<br/>Inspect `Z0–Z4` lineage, 6-Pillar Model Score, Lock-In & Constraints, Rule Scorecard, Sample Proofs, and Gate V8 verdicts. | ![Stage 4: Compile & Export](apps/opendv-website/public/screenshots/stage-4-compile-seal.webp)<br/>Seal certified waves, run live DuckDB queries, and export across 11 warehouse targets. |

### Capabilities & Governance Controls Across Stages 1–4

- **Stage 1 (`Setup & Data`):** Async multi-file upload queue, eager local Tesseract OCR for scanned PDFs, harmonized source & evidence catalog, `FastRFD` stripped-partition functional/composite key discovery, `AIND` sentinel-filtered & zero-lexical composite FK containment, SAP DDIC (`DD02T`/`DD03L`/`DD04T`/`DD07T`/`DD08L`) & Oracle/Postgres/Snowflake/JSON/SQL-comment catalog sidecar parsers, and `sqlglot` AST query-log equi-join mining.
- **Stage 2 (`Business Concepts`):** `6` pluggable `DomainPack`s (`common`, `finance`, `healthcare`, `manufacturing`, `telecom`, `erp_sap` with `29` deterministic validators), `5` wheel-bundled reference ontology packs (`FIBO`, `FHIR R4 + OMOP CDM v5.4`, `ISA-95 + GS1 EPCIS`, `TM Forum SID`, `Schema.org B2B`) compiled via [`scripts/vendor_pack.py`](scripts/vendor_pack.py) (`OWL/RDFS`, `SKOS`, `LinkML`), `GlossaryKnowledgeSource` hierarchy/domain-range/validator reasoning, Split Conformal Prediction + structural active learning, `"document_scan"` structured-anchored enrichment (`Checks 1–6` contradictions including Check 6 relationship-containment mismatch, `--steward-control`), `CompetencyQuestionSpec` (`CQ2Onto` `ONT-AP-006`), `TermHint` hover glossary definitions, CodeMirror YAML glossary editor with live visual preview, **100% column accountability gate**, and tentative relationship confirmation.
- **Stage 3 (`Vault Model & Proof`):** Live modeling progress telemetry, read-only `Z0–Z4` run preview, forward ontology alignment `Gate V1b` (`DV-STR-018..023`, including non-waivable `DV-STR-021` PII isolation), hardened `V5` grain/column-type locks & `Alg A.9a` lossless-widening `EVO-03` guard, `13 CON-*` Lock-In Constraints (`EVO-01..08`), scale-invariant `6-Pillar Model Quality Score` with Bucket-A `PatchSimulator`, anchored Horizon `V8` ratification & opt-in Pre-Seal Executive Brief, `M-MAD` multi-critic panel (`>80`-entity 1-hop Hub-cluster partitioning, `V6b` waiver firewall, optional `cross_provider_critics`), hardened `:memory:` `DuckDBProver` (`>5,000`-row salted key-digest RI, retroactive bitemporal restatements `DV-DYN-008`/`DV-DYN-015`, metamorphic probes `MR-1..MR-3`, `CQ2SQL` verification), generalized human-in-the-loop interrupts, and persisted `MODELING_DECISION` overrides with a Decisions tab and rebuild cue.
- **Stage 4 (`Compile & Export`):** Certified wave sealing (`EvolutionLockSpec`), live DuckDB sample-row verification, and deterministic 11-target DDL/dbt/Iceberg/Parquet export supporting nested/hierarchical & Business Vault IR (`StructType` across all 11 targets, declarative Zone-1 `LateralUnnestSpec` & `StructuredExtractSpec`, `Link-PIT`s `pit_lnk_*`, cycle-safe bounded recursive `hal_*` BOM Bridges, and 11-target `BusinessRuleSatSpec` guarded by `EVAL-AST-01`).

| Workbench Surface | Route | Purpose |
| :--- | :--- | :--- |
| **Workspace (`Project Hub` + `4-Stage` Lifecycle)** | `/` · `/projects/:id` · `/projects/:id/{setup,concepts,vault,export}` | Start at `Projects Landing` or `Project Hub`, then progress through **`1. Setup & Data`**, **`2. Business Concepts`**, **`3. Vault Model & Proof`** (**5-Zone** `Z0–Z4` + `information_mart`, Rule Scorecard, Sample-Row Proof, and **`Guided ⇄ Observatory`** view with live **`Budget Meter`**), and **`4. Compile & Export`**. |
| **Run Explorer** | `/projects/:id/runs` | Stream live SSE execution logs, compare CEGAR iteration diffs, adjust budgets, and review Horizon Critic checks. |
| **Guide** | `/guide?tab=intro\|whitepaper\|glossary` | Read the bundled offline Open-DV Introduction, Technical Whitepaper, and Ontology Lifecycle Glossary (`docs/guide/`) with architecture diagrams. |
| **Settings** | `/settings` | Configure AI harnesses (`agy`, `claude-cli`, `claude`, `gemini`), `CegarPolicy` presets, OS keyring secrets, and MCP servers. |

---

## 2. Four Ways to Adopt Open-DV (Workbench, CLI, MCP, Skills)

```mermaid
flowchart LR
    WB["1. Web Workbench<br/>uv run opendv serve (:8420)"] --> CORE["Shared 4-Stage Engine<br/>Grounding + CEGAR + DuckDB Proof"]
    CLI["2. Unified CLI (119 subcommands)<br/>uv run opendv ..."] --> CORE
    MCP["3. Stdio MCP Server<br/>uv run opendv mcp serve"] --> CORE
    SKILLS["4. Standalone Agent Skills<br/>uv run opendv skills export"] --> EXT["External Coding Agents<br/>(Zero Project DB Required)"]
```

### Path 1: Web Workbench (`127.0.0.1:8420`)

```bash
# Install Python dependencies and check CLI, schemas, and AI harnesses
uv sync
uv run opendv --json doctor

# Build the React 19 Workbench UI (required on a fresh source checkout)
bun install --cwd web
bun run --cwd web build

# Store a provider API key in your OS keyring (never written to project SQLite or .opendv.zip)
uv run opendv secrets set ANTHROPIC_API_KEY --prompt
uv run opendv --json settings show

# Start the local Workbench server on 127.0.0.1:8420
uv run opendv serve --host 127.0.0.1 --port 8420
```

### Path 2: Unified CLI (`119` Subcommands Across `17` Top-Level Entries)

Run end-to-end projects on the bundled Asset Management sample dataset ([`data/public_am/`](data/public_am/) — full walkthrough in [`examples/v2_asset_management/README.md`](examples/v2_asset_management/README.md)):

```bash
# 1. Create a new project (fibo, glossary, or --domain-mode arbitrary)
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

Every component (`parse`, `ontology`, `model`) also runs statelessly with zero project database for CI scripts or coding agents:

```bash
# Unstructured parsing: inspect a PDF and export DuckDB-ready JSONL chunks
uv run opendv --json parse inspect data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json parse extract data/public_am/am_custody_and_voting_guide.pdf --pages 1-2 --out doc_ir.json
uv run opendv --json parse export doc_ir.json --target chunks --format jsonl --out chunks.jsonl

# Deterministic ontology grounding & DV 2.0 DuckDB verification
uv run opendv --json ontology fibo-qa --query "CUSIP"
uv run opendv --json ontology docs sections --doc data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json model profile --sources-file manifest.json --sidecar dict.xlsx --include-catalog-comments --out profile.json
uv run opendv --json ontology ground --profile profile.json --glossary glossary.yaml --mode deterministic_only --skip-reason "local_check" --out grounding_resp.json
uv run opendv --json ontology project --grounding grounding_resp.json --profile profile.json --glossary glossary.yaml --out graph_a.yaml
uv run opendv --json model verify --input req.json --draft-ir draft_ir.json --profile profile.json
```

All `119` leaf CLI subcommands across `17` top-level entries are documented in [`docs/16-cli-reference.md`](docs/16-cli-reference.md) (including `--api-url http://127.0.0.1:8420` remote proxying).

### Path 3: Stdio MCP Server (`opendv mcp serve`)

Expose scoped project, runtime state, stateless parsing, or stateless analysis tools (`53` unique tools across `5` profiles, including `30` project lifecycle/conformance tools) and read-only skill resources to `agy`, `claude-cli`, `claude`, and `gemini`:

```bash
uv run opendv mcp serve --profile project --capability read_only --project am_demo
```

### Path 4: Standalone Agent Skills (`opendv skills` / `opendv-copilot`)

Adopt Open-DV's interactive co-pilot (`opendv-copilot`), Data Vault 2.0 modeling discipline, and deterministic CLI workflows directly inside `agy`, Claude Code, or Cursor:

```bash
# List all 8 bundled public Agent Skills and reference guides
opendv --json skills list

# Export all 8 skills to .agents/skills/ for agy (or --target claude / cursor)
opendv skills export --target agents --force
opendv skills export --target claude --force
```

*(Running from a source checkout? Prefix commands with `uv run`.)*

**First prompts to try in Claude Code or Antigravity:**
- *"Help me get started with open-dv — walk me through the demo project step by step."*
- *"Model the CSVs in `./data` into a Data Vault and highlight any hard-to-undo decisions."*
- *"Audit my existing Data Vault project and show the top risks to fix first."*

---

## 3. Multi-Wave Evolution & `.opendv.zip` Portability

Open-DV preserves existing **Hub business keys**, **Link grains**, and **historical hash diffs** when new datasets arrive in later waves:

```bash
# Seal Wave 1 once certified (freezes inputs & writes additive EvolutionLockSpec rules)
uv run opendv project wave seal --project am_demo

# Attach Wave 2 data — opendv.project automatically opens wave-2 carrying prior state
uv run opendv source attach --project am_demo --kind parquet --uri data/public_am/am_esg_stewardship_proxy.parquet
uv run opendv ontology construct --project am_demo --discovery-mode incremental_new --wait
uv run opendv vault build --project am_demo --policy balanced --wait
uv run opendv --json storage migrate --project am_demo --target duckdb_local --seal

# Export a portable bundle (excludes keyring secrets) and reload it on any machine
uv run opendv project export --project am_demo --out am_demo.opendv.zip
uv run opendv project import am_demo.opendv.zip --conflict rename
```

---

## 4. 11 Deterministic Export Targets

All targets are compiled from verified `VaultSchemaIR v2.0` ASTs under [`src/opendv/storage/`](src/opendv/storage/):

- **SQL Dialects (`8`):** `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`
- **Formats & Orchestrators (`3`):** `iceberg`, `parquet`, `dbt` (`--dbt-dialect` configurable)

---

## 5. Documentation Map (User Guides, Contributors & Architecture)

### Component Guides (`docs/components/`)

| Component | Entry README | User Guide (Examples) | Contributor Guide (For Agents) | Design Spec |
| :--- | :--- | :--- | :--- | :--- |
| **Project State (`opendv.project`)** | [`README`](docs/components/project/README.md) | [`User Guide`](docs/components/project/user-guide.md) | [`Contributor Guide`](docs/components/project/contributor-guide.md) | [`Project State Architecture`](docs/designs/project-state-component.md) |
| **Ontology Grounding (`opendv.grounding`)** | [`README`](docs/components/grounding/README.md) | [`User Guide`](docs/components/grounding/user-guide.md) | [`Contributor Guide`](docs/components/grounding/contributor-guide.md) | [`FIBO Pack v2`](docs/designs/ontology-grounding-engine-and-fibo-pack.md) · [`Arbitrary Domain`](docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · [`Unstructured Step 4`](docs/designs/unstructured-ontology-grounding-and-step4-unification.md) · [`Structured-Anchored`](docs/designs/structured-anchored-unstructured-enrichment.md) · [`Generalized Enrichment`](docs/designs/generalize-unstructured-document-enrichment.md) |
| **DV 2.0 Modeling (`opendv.modeling`)** | [`README`](docs/components/modeling/README.md) | [`User Guide`](docs/components/modeling/user-guide.md) | [`Contributor Guide`](docs/components/modeling/contributor-guide.md) | [`DV 2.0 Modeling & Governance`](docs/designs/dv2-modeling-engine-and-governance.md) |
| **Unstructured Parsing (`opendv.parsing`)** | [`README`](docs/components/parsing/README.md) | [`User Guide`](docs/components/parsing/user-guide.md) | [`Contributor Guide`](docs/components/parsing/contributor-guide.md) | [`Unstructured Parsing Engine`](docs/designs/unstructured-parsing-engine.md) |
| **Vault Constraints (`opendv.constraints`)** | [`README`](docs/components/constraints/README.md) | [`User Guide`](docs/components/constraints/user-guide.md) | [`Contributor Guide`](docs/components/constraints/contributor-guide.md) | [`Constraints & Scoring Spec`](docs/designs/vault-constraints-and-scoring-components.md) |
| **Vault Scoring (`opendv.scoring`)** | [`README`](docs/components/scoring/README.md) | [`User Guide`](docs/components/scoring/user-guide.md) | [`Contributor Guide`](docs/components/scoring/contributor-guide.md) | [`Constraints & Scoring Spec`](docs/designs/vault-constraints-and-scoring-components.md) |
| **Enterprise Conformance (`registry` & `mount`)** | [`README`](docs/components/conformance/README.md) | [`User Guide`](docs/components/conformance/user-guide.md) | [`Contributor Guide`](docs/components/conformance/contributor-guide.md) | [`Enterprise 100k-Table Scaling`](docs/designs/enterprise-100k-table-scaling.md) |

### Platform Specs, Skills & Codebase Layout

- **Platform Vision & Design Sitemap:** [`docs/designs/platform-workflow-vision.md`](docs/designs/platform-workflow-vision.md) · [`docs/designs/SITEMAP.md`](docs/designs/SITEMAP.md)
- **System & UI Architecture:** [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/designs/v2-clean-sheet-architecture.md`](docs/designs/v2-clean-sheet-architecture.md) · [`docs/designs/app-e2e-experience-redesign.md`](docs/designs/app-e2e-experience-redesign.md) · [`docs/designs/v2-workbench-ui-design.md`](docs/designs/v2-workbench-ui-design.md) · [`DESIGN.md`](DESIGN.md)
- **Built-In Guide & Whitepaper:** [`docs/guide/introduction.md`](docs/guide/introduction.md) · [`docs/guide/technical-whitepaper.md`](docs/guide/technical-whitepaper.md) · [`docs/guide/ontology-lifecycle-glossary.md`](docs/guide/ontology-lifecycle-glossary.md)
- **Scenarios, Blueprints & CLI Reference:** [`docs/16-cli-reference.md`](docs/16-cli-reference.md) · [`docs/29-discovery-grounding-and-evolution-scenarios.md`](docs/29-discovery-grounding-and-evolution-scenarios.md) · [`docs/30-enterprise-dv2-modeling-and-loop-engineering.md`](docs/30-enterprise-dv2-modeling-and-loop-engineering.md) · [`docs/31-v2-e2e-requirements-gaps-and-uat-spec.md`](docs/31-v2-e2e-requirements-gaps-and-uat-spec.md) · [`docs/32-v2-user-experience-and-scenario-guide.md`](docs/32-v2-user-experience-and-scenario-guide.md)
- **DV 2.0 Rules & Theory:** [`docs/DV2_AGENT_REFERENCE_GUIDE.md`](docs/DV2_AGENT_REFERENCE_GUIDE.md) · [`docs/00`](docs/00-mission-vision-and-functional-requirements.md) · [`01`](docs/01-core-modelling-spec.md) · [`02`](docs/02-schema-stability-and-evolution.md) · [`04`](docs/04-unstructured-and-multimodal-dv2.md) · [`05`](docs/05-elm-calculus-and-reference-algorithms.md) · [`14`](docs/14-end-to-end-consistency-and-scenarios-audit.md) · [`24`](docs/24-ontology-studio-engineering-learnings.md)
- **External & Repo Agent Skills:** [`.agents/skills/opendv-copilot/`](.agents/skills/opendv-copilot/SKILL.md) · [`.agents/skills/data-vault-2-modeling/`](.agents/skills/data-vault-2-modeling/SKILL.md) · [`.agents/skills/opendv-grounding/`](.agents/skills/opendv-grounding/SKILL.md) · [`.agents/skills/opendv-modeling/`](.agents/skills/opendv-modeling/SKILL.md) · [`.agents/skills/opendv-parsing/`](.agents/skills/opendv-parsing/SKILL.md) · [`.agents/skills/opendv-constraints/`](.agents/skills/opendv-constraints/SKILL.md) · [`.agents/skills/opendv-scoring/`](.agents/skills/opendv-scoring/SKILL.md) · [`.agents/skills/opendv-conformance/`](.agents/skills/opendv-conformance/SKILL.md) · [`.agents/skills/opendv-website-regen/`](.agents/skills/opendv-website-regen/SKILL.md)
- **Team & Collective:** [opendv.nogoo9.xyz/about/](https://opendv.nogoo9.xyz/about/) (13 cats, 2 humans, plus Claude, Gemini & Google Antigravity)
- **Governance, Security & Core Directories:** [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`GOVERNANCE.md`](GOVERNANCE.md) · [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) · [`ROADMAP.md`](ROADMAP.md) · [`SECURITY.md`](SECURITY.md) · [`docs/SECURITY_ASSURANCE.md`](docs/SECURITY_ASSURANCE.md) · [`LICENSE`](LICENSE) · [`src/opendv/`](src/opendv/) (5-layer Python package), [`web/`](web/) (React 19 Workbench), [`schemas/v2/`](schemas/v2/) (OpenAPI/CLI/error contracts), and [`docs/archive/`](docs/archive/README.md) (archived V1 docs & mockups).

---

## 6. Developer Checks & Tests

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
