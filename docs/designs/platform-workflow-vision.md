# Open-DV Platform & Component Workflow Vision (`docs/designs/platform-workflow-vision.md`)

**Status:** Active Vision (2026-12-02, Author: Eterna2)  
**Primary State Anchor:** [`opendv.project`](../components/project/README.md) (`ProjectService`, `SqliteProjectStore`, `RuntimeCoordinationStore`)

## 1. Platform Premise: Tools + Governed Lifecycle Platform

**Open-DV** serves two complementary roles for Data Vault 2.0 engineering:

1. **Standalone Tools & SPIs:** Every core capability—unstructured layout parsing (`opendv.parsing`), physical source profiling & containment analysis (`opendv.sources`), neuro-symbolic ontology grounding (`opendv.grounding`), declarative DV 2.0 synthesis (`opendv.modeling`), 3-Loop CEGAR & runtime verification (`opendv.verifier`), and multi-dialect storage compilation (`opendv.storage`)—runs independently via the `opendv` CLI, Python APIs, or stdio MCP without requiring a project database.
2. **Project-Backed Platform:** [`opendv.project`](../components/project/README.md) integrates those standalone components behind a unified project-state component (`project.sqlite` + content-addressed source blobs + `.runtime/runtime.sqlite`) so teams and autonomous agents can construct, audit, export, reload, and evolve a Data Vault 2.0 warehouse across multiple waves.

```mermaid
flowchart LR
    PS["opendv.parsing<br/>LiteParse + PII Blackout"] --> PJ[("opendv.project<br/>ProjectService & Wave/Artifact State")]
    SC["opendv.sources<br/>Profilers + Key Containment"] --> PJ
    GR["opendv.grounding<br/>FIBO Pack v2 + Glossary"] --> PJ
    PJ --> MD["opendv.modeling & verifier<br/>Graph A -> CertifiedVaultIR"]
    MD --> ST["opendv.storage<br/>11 Targets: SQL, dbt, Iceberg, Parquet"]
    ST --> DDL["Compiled DDL/DML &amp; Migration Bundles"]
    PJ --> BND["Portable .opendv.zip v2 Bundles"]
    BND -. "Reload / Add Data / Open Wave N+1" .-> PJ
```

## 2. High-Level Workflows

### A. Forward Schema Construction (Create → Ontology → Data Vault 2.0 → Export DDL)

1. **Create Project & Scope (`Step 1`):** Initialize a project (`project init` or Web Step 1) with an initial `OPEN` wave (`wave-1`), domain mode (`fibo`, `glossary`, or `arbitrary`), modeling preferences, and optional seed ontology.
2. **Attach, Profile & Parse Data (`Steps 2–3`):** Register structured catalogs/files (`sqlite`, `duckdb`, `parquet`, `csv`, `databricks_uc`, etc.) and unstructured documents (`pdf`, `docx`, `md`, `txt`). `opendv.sources` and `opendv.parsing` produce immutable `SOURCE_PROFILE`, `DOCUMENT_MAP`, `CATALOG_DESCRIPTIONS`, and redacted/tokenized metadata under `ProjectService`.
3. **Construct & Commit Ontology (`Steps 4–5`):** Run managed discovery or stateless Mode-1 grounding (`opendv.grounding` + MCP broker), resolving `HOLD_CHECKPOINTED` steward clarifications (or glossary bootstrap approval in `arbitrary` mode) before committing `GraphAOntology` (`core.ontology`).
4. **Synthesize & Certify Data Vault 2.0 Model (`Step 6`):** Run `opendv.modeling` and `opendv.verifier` (3-Loop CEGAR, DuckDB dynamic proving, `V1`–`V8` gates, explicit waivers) to produce `CertifiedVaultIR` (`core.vault_ir`).
5. **Compile & Export Target DDL (`Step 7`):** Compile `CertifiedVaultIR` via `opendv.storage` into SQL DDL/DML/migrations (`duckdb_local`, `databricks`, `snowflake`, `postgres`, `bigquery`, `tsql`, `redshift`, `clickhouse`) or format bundles (`dbt`, `iceberg`, `parquet`), inspected and exported via REST, CLI (`opendv storage compile --out` / `opendv storage export`), or the Web Workbench DDL viewer.

### B. Iterative Maintenance & Multi-Wave Evolution (Load → Add Data → Evolve)

1. **Load Project State:** Reopen an existing local project directly from `SqliteProjectStore` or hydrate a workspace from a portable `.opendv.zip` v2 bundle (`project import` or Web Export/Import modal).
2. **Seal Completed Wave (`EvolutionLockSpec`):** Seal a certified wave (`project wave seal`, `--seal`, or the Web Workbench Wave Seal action) to freeze its inputs and emit additive `EvolutionLockSpec` constraints.
3. **Add More Data & Update Ontology/Model:** Attach new sources or drifted schemas; `opendv.project` automatically opens `wave-{N+1}` carrying active context and sealed `prior_ir`. Incremental discovery, ontology updates, and Step 6 synthesis preserve existing Hub business keys, Links, and Satellites while generating additive migration DDL (`03_migration.sql`) in Step 7.

## 3. Variants Within Phases & Standalone Tool Usage

Each phase supports interchangeable variants without bypassing project-state governance when persisted:
- **Execution mode:** Managed autonomous runs (Step 4 / Step 6 orchestrators + SSE + Hold/Steering) vs. stateless Mode-1 external coding agents (`opendv {parse, model, ontology}` + `.agents/skills/`).
- **Knowledge mode:** `fibo` (bundled FIBO Pack v2), `glossary` (steward YAML glossary), or `arbitrary` (cold-start glossary bootstrap + catalog descriptions + sidecars).
- **Workbench & verification depth:** Guided vs. Architect Observatory views; `fast` / `balanced` / `strict` CEGAR policies; optional real-row DuckDB proving (`sat_*_pii`, Dual Zero Keys, Ghost records).
- **Target ecosystems:** Direct SQL dialects, orchestrator `dbt` projects, open table `iceberg`/`parquet` layouts, or full local DuckDB materialization and read-only SQL querying.
