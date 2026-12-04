# Welcome to Open-DV

Open-DV is a local-first workspace for designing, verifying, and shipping **Data Vault 2.0** data platforms directly from your existing databases, spreadsheets, and policy documents. Instead of writing thousands of hand-crafted SQL tables by hand or letting an AI hallucinate schema changes without checks, Open-DV separates **business meaning**, **physical source schemas**, and **certified warehouse code** into auditable steps that scale from a single CSV to 10,000+ tables.

## Why Data Vault 2.0?

Modern analytics teams face two competing pressures: **upstream schemas change constantly**, while **regulatory and business audits require full history**. Traditional star schemas and brittle ETL pipelines break whenever a source system renames a column, adds a new vendor feed, or splits a product line.

Data Vault 2.0 solves this by separating data into three core structures:

- **Hubs (`hub_*`):** Unique business keys identifying core entities such as Customers, Accounts, Trades, or Orders.
- **Links (`lnk_*`):** Immutable many-to-many relationships recording how business keys associate over time.
- **Satellites (`sat_*`):** Descriptive attributes and full historical change tracking attached cleanly to a Hub or Link—splitting PII cleanly into dedicated `sat_*_pii` tables.

Because Hubs never hold descriptive attributes and Satellites are append-only, adding a new source system later adds new Satellites or Link feeds **without rewriting existing Hubs or breaking downstream marts**.

## How Open-DV Works in Four Stages

Every project in Open-DV follows four focused stages inside a single browser workbench (with full CLI and MCP parity):

[diagram:workflow-4stage]

1. **Setup & Data (`/projects/:id/setup`):** Connect your AI harness (`agy`, `claude-cli`, `claude`, or `gemini`), pick a domain mode, attach structured sources (`sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`) and reference documents (`pdf`, `markdown`, `docx`), approve any scanned pages requiring OCR, and preview clustered tables or extracted document text before running synthesis.
2. **Business Concepts (`/projects/:id/concepts`):** Discover and curate canonical business concepts (`Graph A`) grounded in source columns (`Graph B`) and verbatim document citations. Inspect committed concepts or pre-commit staged evidence, view local concept neighborhoods, or review a Steward-pinned Domain Glossary.
3. **Vault Model & Proof (`/projects/:id/vault`):** Run the deterministic 3-Loop Counterexample-Guided Abstraction Refinement (CEGAR) builder across Zones **Z0–Z4**, configure modeling strategies (such as satellite splitting, multi-active satellites, PIT/Bridge tables, and real masked sample probing), inspect every rule verdict (`V1–V6b` + opt-in `V8`), check evolution safety, and execute bounded `:memory:` DuckDB **Sample-Row Proofs** tracing real masked or synthetic rows end-to-end.
4. **Compile & Export (`/projects/:id/export`):** Lower the zero-SQL `CertifiedVaultIR` to 11 warehouse and transformation targets (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`), materialize and query Local DuckDB, seal immutable schema releases (`Wave 1`, `Wave 2`, ...), or export portable `.opendv.zip` project bundles.

## Understanding Zones Z0–Z4

Open-DV compiles every certified model across five clear architectural zones:

[diagram:zones-z0-z4]

| Zone | Role | Examples |
| --- | --- | --- |
| **Z0 (Bronze / Ref)** | Raw landing mirrors and static reference enumerations | `brz_crm_customers`, `ref_currency_code` |
| **Z1 (Staging)** | Hash-key (`HUB_HK`, `LINK_HK`) and `SAT_HASH_DIFF` calculation views | `stg_crm_customers` |
| **Z2 (Raw Vault)** | Core auditable Hubs, Links, and Satellites (`STANDARD`, `PII`, `MAS`, `ESAT`) | `hub_customer`, `sat_customer_pii`, `lnk_order` |
| **Z3 (Business Vault)** | Point-in-Time (`pit_*`) and Bridge (`brg_*`) performance query helpers | `pit_customer`, `brg_account_portfolio` |
| **Z4 (Information Mart)** | Clean consumption views (`vw_*`) joining current state and attributes | `vw_customer_current` |

## Choosing a Domain Mode

Pick the grounding mode in **Stage 1 (`Setup & Data`)** that best matches your organization:

- **Financial (`fibo`):** Grounds concepts against the bundled Financial Industry Business Ontology (`FIBO`) pack with live `Ask FIBO` interactive Q&A. Best for banking, asset management, insurance, and capital markets.
- **Enterprise Glossary (`glossary`):** Bootstraps or imports a Steward-approved YAML domain glossary before concept discovery (`Phase A Draft -> Pin -> Phase B Grounding`), ensuring extracted entities honor your company's canonical naming and key authority rules.
- **Arbitrary Cold Start (`arbitrary`):** Infers business concepts directly from source table clusters, catalog descriptions, sidecar data dictionaries, and attached domain documents—ideal for general SaaS, retail, manufacturing, logistics, or healthcare datasets with no pre-existing ontology.

## Day-2 Evolution Without Rewrites

Once Wave 1 is sealed on `/projects/:id/export`, your project switches to the **Day-2 Project Hub (`/projects/:id`)**. Attaching new source feeds or editing ontology concepts automatically opens **Wave 2**, locks certified Hub and Link identities with `EvolutionLockSpec`, guarantees backward-compatible structural absorption (`EVO-01` through `EVO-08`), and marks downstream outputs cleanly with a live **Freshness** indicator whenever upstream sources or ontologies drift.
