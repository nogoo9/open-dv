# Open-DV System Architecture

Open-DV is a neuro-symbolic Data Vault 2.0 modeling, evolution, and verification platform built around a 5-layer Python DAG (`src/opendv/`), a React 19 Web Workbench (`web/`), split durable/volatile SQLite stores, and a deterministic 11-target compiler. This living document is CI-synchronized against runtime contracts and links into component guides and historical design records.

## 1. System Snapshot & Layered DAG

| Metric | Value | Source of Truth |
| :--- | :--- | :--- |
| `Version` | `2.4.0` | `opendv.__version__` (`src/opendv/__init__.py`) |
| `CLI Subcommands` | `119` | `schemas/v2/cli-spec.json` (`subcommands`) |
| `CLI Top-Level Entries` | `17` | `15` Typer groups + `2` root commands (`serve`, `doctor`) |
| `Storage Targets` | `11` | `8` SQL dialects + `dbt`, `iceberg`, `parquet` (`src/opendv/storage/`) |
| `ArtifactKinds` | `25` | `ArtifactKind` enum (`src/opendv/models/project_spi.py`) |
| `Project DB Tables` | `7` | `PROJECT_DDL` (`USER_VERSION = 1`) in `project.sqlite` |
| `Runtime DB Version` | `6` | `RUNTIME_USER_VERSION` (`src/opendv/project/stores/_sqlite_schema_ddl.py`) |
| `Runtime DB Tables` | `9` | `RUNTIME_DDL` in `.runtime/runtime.sqlite` |
| `Runtime SPI Methods` | `27` | `RuntimeCoordinationStore` (`src/opendv/project/spi.py`) |
| `ErrorCodes` | `36` | `ErrorCode` enum (`src/opendv/models/errors.py`) |
| `Harnesses` | `4` | `agy`, `claude-cli`, `claude`, `gemini` (`src/opendv/agents/ports.py`) |
| `Bundled Public Skills` | `8` | `opendv/skills/` wheel force-includes (`pyproject.toml`) |

Imports flow strictly downward across the 5 layers of `src/opendv/` (`models` -> `project` / `parsing` / `grounding` / `sources` / `constraints` / `scoring` / `verifier` / `storage` -> `modeling` / `agents` -> `service` -> `api` / `cli`). Non-`service` layers never import `opendv.project`, `constraints/` and `scoring/` have zero peer imports, and `cli` never imports `api`.

```mermaid
flowchart TB
    L5["Layer 5: Delivery Surfaces<br/>api/ (FastAPI + SSE :8420) · cli/ (Typer 119 cmds / 17 entries + 53-tool stdio MCP)"]
    L4["Layer 4: Application Orchestration<br/>service/ (OpenDVService, Stage 1-4 Workflows, Bundles, Readiness)"]
    L3["Layer 3: Agentic Synthesis<br/>modeling/ (CEGAR, Sharding, Critics) · agents/ (4 Harnesses)"]
    L2["Layer 2: Pure Domain & State Engines<br/>project/ (ProjectStore, RuntimeStore) · parsing/ · grounding/ · sources/ · constraints/ · scoring/ · verifier/ · storage/"]
    L1["Layer 1: Pure Contracts & Security<br/>models/ (StrictModel IRs, 36 ErrorCodes, 25 ArtifactKinds, JCS, Security Guards)"]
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
| **1. Setup & Data** | **Steps 1–3** | `sources/`, `parsing/`, `storage/query_log_miner.py`, `project/` | `Stage1JobManager` async multi-file upload queue, eager OCR (`OcrPageReceipt`), `FastRFD` stripped-partition functional/composite key discovery, `AIND` sentinel-filtered & zero-lexical composite FK containment, SAP DDIC (`DD02T`/`DD03L`/`DD04T`/`DD07T`/`DD08L`) & Oracle/Postgres/Snowflake/JSON/SQL-comment sidecar parsers, `sqlglot` AST query-log equi-join mining (`_query_log_enrichment.py`), and `409 PROJECT_JOB_ACTIVE` mutual exclusion. |
| **2. Business Concepts** | **Steps 4–5** | `grounding/`, `models/{domain_packs,competency}.py`, `agents/`, `service/` | `6` pluggable `DomainPack`s (`29` validators), multi-standard pack compiler (`scripts/vendor_pack.py`) & `5` bundled JCS packs (FIBO, FHIR+OMOP, ISA-95+GS1, TMF SID, Schema.org B2B), `GlossaryKnowledgeSource` hierarchy/domain-range/validator reasoning (`_reasoning.py`), `HybridRecallIndex` (`char_ngram` + `DenseEmbedderPort`), Split Conformal (`_conformal.py`, `0.6500` Path-A floor) + structural active learning, `"document_scan"` + Checks 1–6 (`RELATIONSHIP_CONTAINMENT_MISMATCH`), `CompetencyQuestionSpec` (`CQ2Onto` `ONT-AP-006`), and CAS `OntologyDelta` commit. |
| **3. Vault Model & Proof** | **Step 6** | `modeling/`, `verifier/`, `storage/prover/` | `@ship-vault` + `L1` codemods (`Alg A.1–A.9b`), forward alignment `Gate V1b` (`DV-STR-018..023`, non-waivable `DV-STR-021` PII isolation under `gate="V1"`), hardened `V5` grain/column-type locks & `Alg A.9a` `DV-EVO-007` lossless-widening guard, M-MAD multi-critic panel (`SemanticCriticSubscores`, deterministic floor gating, `V6b` waiver firewall, `>80`-entity 1-hop Hub-cluster partitioning, `cross_provider_critics` anonymization), hardened `:memory:` `DuckDbProverAdapter` (Pass-1 seeding, `>5,000`-row salted `target_key_digests` RI, bitemporal late-arrival `DV-DYN-008`/`015`, dirty-Bronze BK canonicalization, composite MAS `CDK` hints, `CQ2SQL`, `MR-1..MR-3`), and `MODELING_DECISION` wave pins. |
| **4. Compile & Export** | **Step 7** | `storage/`, `service/bundles/` | Deterministic 11-target emission (`StructType`, declarative Zone-1 `LateralUnnestSpec`/`StructuredExtractSpec`, `Link-PIT`s `pit_lnk_*`, cycle-safe recursive `hal_*` BOM Bridges, 11-target `BusinessRuleSatSpec` with `EVAL-AST-01` zone-bypass guard), `TargetEvalGate` receipts, local DuckDB runner, and `.opendv.zip` v2 bundles. |

### Issue #279 Multi-Domain & Verification Architecture Highlights
*   **Stage 1 Discovery & Mining:** `sources/fast_rfd.py` mines minimal unary/binary FDs; `sources/containment.py` & `_containment_composite.py` isolate sentinel-filtered composite FKs prior to clustering; `sources/_sap_ddic_parser.py` & `_sidecar_parsers.py` ingest SAP DDIC & catalog comments; `storage/query_log_miner.py` extracts `sqlglot` AST equi-joins (`service/workflows/_query_log_enrichment.py`).
*   **Stage 2 Multi-Domain Grounding & Active Learning:** `models/domain_packs.py` (`6` packs, `29` validators) pairs with `5` JCS packs compiled by `scripts/vendor_pack.py` (OWL/RDFS, SKOS, LinkML), `GlossaryKnowledgeSource` DAG/domain-range/validator reasoning (`providers/glossary/_reasoning.py`), `HybridRecallIndex`, Split Conformal Prediction (`grounding/kernel/_conformal.py`), structural active learning (`service/workflows/_active_learning.py`), Check 6 contradictions, and `CompetencyQuestionSpec` (`models/competency.py`).
*   **Stage 3–4 Formal Alignment, M-MAD Critics & Nested/Business Vault IR:** `verifier/_v1b_{ontology_alignment,tier_temporal}.py` (`V1b`) & `_v5_lock_specs.py` (`V5` / `DV-EVO-001..004, 006..008`) enforce ontology-to-vault invariants; `modeling/{_mmad_critics,_waiver_rubric,_critic_partitioner}.py` gate multi-critic panels & `>80`-entity partitions; `storage/prover/` proves salted RI, bitemporal restatements, `CQ2SQL`, and `MR-1..MR-3`; `storage/sql_compiler/` compiles nested Zone-1 extractions, `pit_lnk_*`, recursive `hal_*` Bridges, and `BusinessRuleSatSpec` guarded by `EVAL-AST-01`.

### Split SQLite Architecture

*   **Durable Project Store (`project.sqlite`, `PRAGMA user_version = 1`, `7` tables):** Per-project WAL database under `.opendv/projects/<id>/project.sqlite` containing `projects`, `waves`, `wave_pinned_revisions`, `artifacts` (`25` closed `core.*` `ArtifactKind`s including `core.modeling_decision`, `core.conformance_snapshot`, `core.mounted_contract`), `sources`, `entity_blobs`, and `entity_lookup`, protected by OS-level file locks and `lease_fence_epoch` fencing.
*   **Volatile Runtime Store (`.runtime/runtime.sqlite`, `PRAGMA user_version = 6`, `9` tables):** Disposable workspace coordination database under `.opendv/.runtime/runtime.sqlite` managed via `RuntimeCoordinationStore` (`27` SPI methods) across `leases`, `control_signals`, `run_events`, `run_state_records`, `sample_proof_cache`, `wave_verify_receipts`, `run_draft_previews`, `pre_seal_brief_cache`, and `shard_synthesis_cache`.

## 3. Four Adoption Surfaces

| Surface | Entry Command | Scope & Notes |
| :--- | :--- | :--- |
| **Web Workbench** | `uv run opendv serve` | Loopback FastAPI + W3C SSE (`127.0.0.1:8420`) serving the React 19 SPA (`web/`): Projects Landing, Project Hub, 4 Stages, Run Explorer, Guide (`/guide?tab=intro|whitepaper|glossary`, [`docs/guide/ontology-lifecycle-glossary.md`](./guide/ontology-lifecycle-glossary.md)), and Settings. |
| **Unified CLI** | `uv run opendv` | `119` leaf subcommands across `17` top-level entries (`15` Typer groups + `serve`, `doctor`) supporting in-process execution, `--api-url`, and `--json` `ProblemDetails`. |
| **Stdio MCP Server** | `uv run opendv mcp serve` | Unified `stdio` Model Context Protocol server (`53` unique tools across `--profile project|state|parsing|analysis|all` x `--capability read_only|agent_stage|steward_full`) with `opendv://` resources. |
| **Bundled Public Skills** | `uv run opendv skills list` | `8` wheel-bundled skills (`opendv-copilot`, `data-vault-2-modeling`, `opendv-modeling`, `opendv-grounding`, `opendv-parsing`, `opendv-constraints`, `opendv-scoring`, `opendv-conformance`) exported via `opendv skills export` for external agents. |

## 4. Component, Schema & Design Deep-Links

| Area | Overview | User Guide | Contributor / Spec |
| :--- | :--- | :--- | :--- |
| **Unstructured Parsing** | [`parsing/README.md`](./components/parsing/README.md) | [`parsing/user-guide.md`](./components/parsing/user-guide.md) | [`parsing/contributor-guide.md`](./components/parsing/contributor-guide.md) |
| **Ontology Grounding** | [`grounding/README.md`](./components/grounding/README.md) | [`grounding/user-guide.md`](./components/grounding/user-guide.md) | [`grounding/contributor-guide.md`](./components/grounding/contributor-guide.md) |
| **DV 2.0 Modeling** | [`modeling/README.md`](./components/modeling/README.md) | [`modeling/user-guide.md`](./components/modeling/user-guide.md) | [`modeling/contributor-guide.md`](./components/modeling/contributor-guide.md) |
| **Vault Constraints** | [`constraints/README.md`](./components/constraints/README.md) | [`constraints/user-guide.md`](./components/constraints/user-guide.md) | [`constraints/contributor-guide.md`](./components/constraints/contributor-guide.md) |
| **Vault Scoring** | [`scoring/README.md`](./components/scoring/README.md) | [`scoring/user-guide.md`](./components/scoring/user-guide.md) | [`scoring/contributor-guide.md`](./components/scoring/contributor-guide.md) |
| **Project State & Bundles** | [`project/README.md`](./components/project/README.md) | [`project/user-guide.md`](./components/project/user-guide.md) | [`project/contributor-guide.md`](./components/project/contributor-guide.md) |
| **Enterprise Conformance** | [`conformance/README.md`](./components/conformance/README.md) | [`conformance/user-guide.md`](./components/conformance/user-guide.md) | [`conformance/contributor-guide.md`](./components/conformance/contributor-guide.md) |
| **Contracts & CLI** | [`schemas/v2/`](../schemas/v2/) | [`16-cli-reference.md`](./16-cli-reference.md) | [`cli-spec.json`](../schemas/v2/cli-spec.json) · [`openapi.json`](../schemas/v2/openapi.json) |
| **Historical Design Index** | [`designs/SITEMAP.md`](./designs/SITEMAP.md) | [`platform-workflow-vision.md`](./designs/platform-workflow-vision.md) | See [`docs/designs/SITEMAP.md`](./designs/SITEMAP.md) for active and point-in-time design records |
