# Open-DV System Architecture

Open-DV is a neuro-symbolic Data Vault 2.0 modeling, evolution, and verification platform built around a 5-layer Python DAG (`src/opendv/`), a React 19 Web Workbench (`web/`), split durable/volatile SQLite stores, and a deterministic 11-target compiler. This living document is CI-synchronized against runtime contracts and links into component guides and historical design records.

## 1. System Snapshot & Layered DAG

| Metric | Value | Source of Truth |
| :--- | :--- | :--- |
| `Version` | `2.1.1` | `opendv.__version__` (`src/opendv/__init__.py`) |
| `CLI Subcommands` | `100` | `schemas/v2/cli-spec.json` (`subcommands`) |
| `CLI Top-Level Entries` | `14` | `12` Typer groups + `2` root commands (`serve`, `doctor`) |
| `Storage Targets` | `11` | `8` SQL dialects + `dbt`, `iceberg`, `parquet` (`src/opendv/storage/`) |
| `ArtifactKinds` | `23` | `ArtifactKind` enum (`src/opendv/models/project_spi.py`) |
| `Runtime DB Version` | `4` | `RUNTIME_USER_VERSION` (`src/opendv/project/stores/_sqlite_ddl.py`) |
| `Runtime DB Tables` | `7` | `RUNTIME_DDL` in `.runtime/runtime.sqlite` |
| `ErrorCodes` | `36` | `ErrorCode` enum (`src/opendv/models/errors.py`) |
| `Harnesses` | `4` | `agy`, `claude-cli`, `claude`, `gemini` (`src/opendv/agents/ports.py`) |
| `Bundled Public Skills` | `4` | `opendv/skills/` wheel force-includes (`pyproject.toml`) |

Imports flow strictly downward across the 5 layers of `src/opendv/` (`models` -> `project` / `parsing` / `grounding` / `sources` / `verifier` / `storage` -> `modeling` / `agents` -> `service` -> `api` / `cli`). Non-`service` layers never import `opendv.project`, and `cli` never imports `api`.

```mermaid
flowchart TB
    L5["Layer 5: Delivery Surfaces<br/>api/ (FastAPI + SSE :8420) · cli/ (Typer + stdio MCP)"]
    L4["Layer 4: Application Orchestration<br/>service/ (OpenDVService, Stage 1-4 Workflows, Bundles, Readiness)"]
    L3["Layer 3: Agentic Synthesis<br/>modeling/ (CEGAR, Sharding, Critics) · agents/ (4 Harnesses)"]
    L2["Layer 2: Pure Domain & State Engines<br/>project/ (ProjectStore, RuntimeStore) · parsing/ · grounding/ · sources/ · verifier/ · storage/"]
    L1["Layer 1: Pure Contracts & Security<br/>models/ (StrictModel IRs, 36 ErrorCodes, 23 ArtifactKinds, JCS, Security Guards)"]
    L5 --> L4
    L4 --> L3
    L4 --> L2
    L3 --> L2
    L2 --> L1
```

## 2. 4-Stage Workbench, Pipeline Steps & SQLite State

The React 19 Workbench maps four user-facing lifecycle stages onto the internal 7-step neuro-symbolic pipeline, persisted across split SQLite stores:

| Workbench Stage | Pipeline Steps | Core Engines & Stores | Stage Governance Controls |
| :--- | :--- | :--- | :--- |
| **1. Setup & Data** | **Steps 1–3** | `sources/`, `parsing/`, `project/` | `Stage1JobManager` async multi-file upload queue, eager local Tesseract OCR (`OcrPageReceipt`), harmonized `Sources` / `Catalog`, and `409 PROJECT_JOB_ACTIVE` mutual exclusion. |
| **2. Business Concepts** | **Steps 4–5** | `grounding/`, `agents/`, `service/` | `JobMcpBroker` scout isolation, `"document_scan"` + `browse_documents` (`--steward-control`, Checks 1–5 contradictions), Phase A glossary bootstrap, `100%` column accountability, CodeMirror + visual glossary, `TermHint`, and CAS `OntologyDelta` commit (`GraphAOntology`). |
| **3. Vault Model & Proof** | **Step 6** | `modeling/`, `verifier/`, `storage/` | `@ship-vault` + `L1` codemods + 3-loop CEGAR + `:memory:` DuckDB prover (`V1–V8`, `Z0–Z4`), live `ModelingProgressPayload`, read-only `/preview`, generalized interrupts, and persisted `MODELING_DECISION` wave pins. |
| **4. Compile & Export** | **Step 7** | `storage/`, `service/bundles/` | Deterministic AST/format emission across `11` targets, `TargetEvalGate` verification receipts, local DuckDB SQL runner, and portable `.opendv.zip` v2 bundles. |

### Split SQLite Architecture

*   **Durable Project Store (`project.sqlite`, `PRAGMA user_version = 1`, `5` tables):** Per-project WAL database under `.opendv/projects/<id>/project.sqlite` containing `projects`, `waves`, `wave_pinned_revisions`, `artifacts` (`23` closed `core.*` `ArtifactKind`s including `core.modeling_decision`), and `sources`, protected by OS-level file locks and `lease_fence_epoch` fencing.
*   **Volatile Runtime Store (`.runtime/runtime.sqlite`, `PRAGMA user_version = 4`, `7` tables):** Disposable workspace coordination database under `.opendv/.runtime/runtime.sqlite` managed via `RuntimeCoordinationStore` (`22` SPI methods) across `leases`, `control_signals`, `run_events`, `run_state_records`, `sample_proof_cache`, `wave_verify_receipts`, and `run_draft_previews`.

## 3. Four Adoption Surfaces

| Surface | Entry Command | Scope & Notes |
| :--- | :--- | :--- |
| **Web Workbench** | `uv run opendv serve` | Loopback FastAPI + W3C SSE (`127.0.0.1:8420`) serving the React 19 SPA (`web/`): Projects Landing, Project Hub, 4 Stages, Run Explorer, Guide (`/guide?tab=intro|whitepaper|glossary`, [`docs/guide/ontology-lifecycle-glossary.md`](./guide/ontology-lifecycle-glossary.md)), and Settings. |
| **Unified CLI** | `uv run opendv` | `100` leaf subcommands across `14` top-level entries (`12` Typer groups + `serve`, `doctor`) supporting in-process execution, `--api-url`, and `--json` `ProblemDetails`. |
| **Stdio MCP Server** | `uv run opendv mcp serve` | Unified `stdio` Model Context Protocol server (`--profile project|state|parsing|all --capability read_only|agent_stage|steward_full`) with `opendv://` resources. |
| **Bundled Public Skills** | `uv run opendv skills list` | `4` wheel-bundled skills (`data-vault-2-modeling`, `opendv-modeling`, `opendv-grounding`, `opendv-parsing`) exported via `opendv skills export` for external agents. |

## 4. Component, Schema & Design Deep-Links

| Area | Overview | User Guide | Contributor / Spec |
| :--- | :--- | :--- | :--- |
| **Unstructured Parsing** | [`parsing/README.md`](./components/parsing/README.md) | [`parsing/user-guide.md`](./components/parsing/user-guide.md) | [`parsing/contributor-guide.md`](./components/parsing/contributor-guide.md) |
| **Ontology Grounding** | [`grounding/README.md`](./components/grounding/README.md) | [`grounding/user-guide.md`](./components/grounding/user-guide.md) | [`grounding/contributor-guide.md`](./components/grounding/contributor-guide.md) |
| **DV 2.0 Modeling** | [`modeling/README.md`](./components/modeling/README.md) | [`modeling/user-guide.md`](./components/modeling/user-guide.md) | [`modeling/contributor-guide.md`](./components/modeling/contributor-guide.md) |
| **Project State & Bundles** | [`project/README.md`](./components/project/README.md) | [`project/user-guide.md`](./components/project/user-guide.md) | [`project/contributor-guide.md`](./components/project/contributor-guide.md) |
| **Contracts & CLI** | [`schemas/v2/`](../schemas/v2/) | [`16-cli-reference.md`](./16-cli-reference.md) | [`cli-spec.json`](../schemas/v2/cli-spec.json) · [`openapi.json`](../schemas/v2/openapi.json) |
| **Historical Design Index** | [`designs/SITEMAP.md`](./designs/SITEMAP.md) | [`platform-workflow-vision.md`](./designs/platform-workflow-vision.md) | See [`docs/designs/SITEMAP.md`](./designs/SITEMAP.md) for active and point-in-time design records |
