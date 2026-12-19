# Open-DV Platform & Component Workflow Vision (`docs/designs/platform-workflow-vision.md`)

**Status:** Active Vision (2026-12-02, Author: Eterna2)  
**Primary State Anchor:** [`opendv.project`](../components/project/README.md) (`ProjectService`, `SqliteProjectStore`, `RuntimeCoordinationStore`)

## 1. Platform Premise: Standalone Tools + Governed Lifecycle Platform

**Open-DV** serves two complementary roles for Data Vault 2.0 engineering:

1. **Standalone Tools & SPIs:** Every core capability—unstructured layout parsing (`opendv.parsing`), physical source profiling & containment analysis (`opendv.sources`), neuro-symbolic ontology grounding (`opendv.grounding`), declarative DV 2.0 synthesis (`opendv.modeling`), 3-Loop CEGAR & runtime verification (`opendv.verifier`), static lock-in constraint analysis (`opendv.constraints`), 6-pillar quality scoring (`opendv.scoring`), and multi-dialect storage compilation (`opendv.storage`)—runs independently via the `opendv` CLI, Python APIs, or stdio MCP without requiring a project database.
2. **Project-Backed Platform:** [`opendv.project`](../components/project/README.md) composes those standalone components behind a unified state component (`project.sqlite` + content-addressed source blobs + `.runtime/runtime.sqlite`) so teams and autonomous agents can construct, audit, export, reload, and evolve a Data Vault 2.0 warehouse across multiple waves.

### System & Component Composition Diagram

```mermaid
flowchart LR
    PS["opendv.parsing<br/>LiteParse + PII Blackout"] --> PJ[("opendv.project<br/>ProjectService &amp; Wave/Artifact State")]
    SC["opendv.sources<br/>Profilers + Key Containment"] --> PJ
    GR["opendv.grounding<br/>FIBO Pack v2 + Glossary"] --> PJ
    PJ --> MD["opendv.modeling &amp; verifier<br/>Graph A -> CertifiedVaultIR"]
    MD --> AN["opendv.constraints &amp; scoring<br/>Lock-In Analysis + 6-Pillar Score"]
    MD --> ST["opendv.storage<br/>11 Targets + Estate Verification Packs"]
    AN -. "Conformance Federation<br/>(mounted_contracts / vw_port_*)" .-> PJ
    ST --> DDL["Compiled DDL/DML &amp; Migration Bundles"]
    PJ --> BND["Portable .opendv.zip v2 Bundles"]
    BND -. "Reload / Add Data / Open Wave N+1" .-> PJ
```

## 2. High-Level Workflows

### Workbench Stages to Pipeline Steps Mapping

| Workbench Stage | Pipeline Steps | Primary Deliverables & Components |
| :--- | :--- | :--- |
| **1. Setup & Data** | **Steps 1–3** | Project init (`wave-1`), structured source attachment & profiling (`opendv.sources`), unstructured parsing & OCR (`opendv.parsing`) into `SOURCE_PROFILE` and `DOCUMENT_MAP`. |
| **2. Business Concepts** | **Steps 4–5** | Managed or Mode-1 grounding (`opendv.grounding` + MCP broker), glossary bootstrap & `HOLD_CHECKPOINTED` steward sign-off, 100% column accountability, committed `GraphAOntology` (`core.ontology`). |
| **3. Vault Model & Proof** | **Step 6** | DV 2.0 synthesis & 3-loop CEGAR (`opendv.modeling`, `opendv.verifier`, `:memory:` DuckDB `V1–V8`), `MODELING_DECISION` persistence, and `CertifiedVaultIR` (`core.vault_ir`). |
| **4. Compile & Export** | **Step 7** | Multi-dialect DDL/DML & bundle compilation (`opendv.storage`, 11 targets, `HUB_FEEDER` / `vw_port_*` conformance federation, Step-7 Estate Verification SQL packs), `TargetEvalGate` verification, and `.opendv.zip` v2 export/import. |

### A. Forward Schema Construction (Create -> Ontology -> Data Vault 2.0 -> Export DDL)

1. **Create Project & Scope (`Step 1`):** Initialize a project (`project init` or Web Step 1) with an initial `OPEN` wave (`wave-1`), domain mode (`fibo`, `glossary`, or `arbitrary`), modeling preferences, and optional seed ontology.
2. **Attach, Profile & Parse Data (`Steps 2–3`):** Register structured catalogs/files (`sqlite`, `duckdb`, `parquet`, `csv`, `databricks_uc`, etc.) and unstructured documents (`pdf`, `docx`, `md`, `txt`). `opendv.sources` and `opendv.parsing` produce immutable `SOURCE_PROFILE`, `DOCUMENT_MAP`, `CATALOG_DESCRIPTIONS`, and redacted/tokenized metadata under `ProjectService`.
3. **Construct & Commit Ontology (`Steps 4–5`):** Run managed discovery or stateless Mode-1 grounding (`opendv.grounding` + MCP broker), resolving `HOLD_CHECKPOINTED` steward clarifications (or glossary bootstrap approval in `arbitrary` mode) before committing `GraphAOntology` (`core.ontology`).
4. **Synthesize & Certify Data Vault 2.0 Model (`Step 6`):** Run `opendv.modeling` and `opendv.verifier` (3-Loop CEGAR, DuckDB dynamic proving, `V1`–`V8` gates, explicit waivers) to produce `CertifiedVaultIR` (`core.vault_ir`).
5. **Compile & Export Target DDL (`Step 7`):** Compile `CertifiedVaultIR` via `opendv.storage` into SQL DDL/DML/migrations (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`) or format bundles (`dbt`, `iceberg`, `parquet`), with optional `mounted_contracts` / `HUB_FEEDER` / `vw_port_*` enterprise conformance and Step-7 estate verification SQL packs, inspected and exported via REST, CLI (`opendv storage compile --out` / `opendv storage export`), or the Web Workbench DDL viewer.

### B. Iterative Maintenance & Multi-Wave Evolution (Load -> Add Data -> Evolve)

```mermaid
stateDiagram-v2
    [*] --> Wave1_Open: project init
    Wave1_Open --> Wave1_Certified: vault build -> CERTIFIED
    Wave1_Certified --> Wave1_Sealed: project wave seal (freeze pins + EvolutionLockSpec)
    Wave1_Sealed --> Wave2_Open: source attach / ontology construct / vault build (auto-open)
    Wave2_Open --> Wave2_Certified: additive evolution + migration DDL
```

1. **Load Project State:** Reopen an existing local project directly from `SqliteProjectStore` or hydrate a workspace from a portable `.opendv.zip` v2 bundle (`project import` or Web Export/Import modal).
2. **Seal Completed Wave (`EvolutionLockSpec`):** Seal a certified wave (`project wave seal`, `--seal`, or the Web Workbench Wave Seal action) to freeze its inputs and emit additive `EvolutionLockSpec` constraints.
3. **Add More Data & Update Ontology/Model:** Attach new sources or drifted schemas; `opendv.project` automatically opens `wave-{N+1}` carrying active context and sealed `prior_ir`. Incremental discovery, ontology updates, and Step 6 synthesis preserve existing Hub business keys, Links, and Satellites while generating additive migration DDL (`migrations/V{wave:03d}_migrate.sql`) in Step 7.

## 3. Architecture Decisions & Key Tradeoffs

| Decision | Choice Made | Why & Alternative Rejected |
| :--- | :--- | :--- |
| **Dual Mode (Tools vs. Platform)** | Layer-2 pure libraries (`parsing`, `grounding`, `sources`, `verifier`, `storage`) compose cleanly under Layer-4/Layer-2 `opendv.project`. | Rejects monolithic coupling where CLI tools require a workspace DB; enables zero-disk Mode-1 CI verification alongside stateful multi-wave projects. |
| **Single Canonical Bundle Format** | v2-only `.opendv.zip` with unified `core.project_glossary` (`core_project_state` default, `full_demo` opt-in). | Rejects V1 fallback compatibility and dual glossary revision kinds; avoids leaking multi-megabyte demo DBs or secrets while keeping cross-machine project reloads lossless. |
| **Explicit Sealing + Lazy `N+1`** | Explicit `wave seal` freezes committed waves, while post-seal writes auto-open `wave-{N+1}` cleanly. | Prevents accidental mutation of shipped production locks without forcing manual wave boilerplate before adding new data. |
| **Step-7 DDL Outside `project.sqlite`** | Compiled SQL/dbt/Parquet deliverables write to `.runtime/projects/<project_id>/targets/` and stream/export via CLI/REST/Web (`TargetDdlPanel`). | Keeps durable project state storage-agnostic (`VaultSchemaIR v2.0`) and reproducible across all 11 targets without storing megabytes of derived text inside SQLite. |

## 4. Variants Within Phases

Each phase supports interchangeable variants without bypassing project-state governance when persisted:
- **Execution mode:** Managed autonomous runs (Step 4 / Step 6 orchestrators + SSE + Hold/Steering) vs. stateless Mode-1 external coding agents (`opendv {parse, model, ontology}` + `.agents/skills/`).
- **Knowledge mode:** `fibo` (bundled FIBO Pack v2), `glossary` (steward YAML glossary), or `arbitrary` (cold-start glossary bootstrap + catalog descriptions + sidecars).
- **Workbench & verification depth:** Guided vs. Architect Observatory views; `fast` / `balanced` / `strict` CEGAR policies; optional real-row DuckDB proving (`sat_*_pii`, Dual Zero Keys, Ghost records).
- **Target ecosystems:** Direct SQL dialects, orchestrator `dbt` projects, open table `iceberg`/`parquet` layouts, or full local DuckDB materialization and read-only SQL querying.
