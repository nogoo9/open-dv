# Welcome to Open-DV

Open-DV is a local-first workspace for designing, proving, and shipping Data Vault 2.0 data platforms straight from your existing databases, spreadsheets, and policy documents. Instead of writing thousands of SQL lines by hand or letting an LLM guess at unverified joins, Open-DV separates business meaning, physical source profiles, and certified warehouse code across auditable steps that scale from a single CSV to 5,000 tables per domain (100,000+ federated across teams).

## Why Data Vault 2.0?

Modern analytics teams live with a constant tension: upstream schemas change every week, while financial and regulatory audits demand immutable history. Traditional dimensional models fracture whenever a vendor renames a column, introduces a new regional identifier, or restates an earlier balance.

Data Vault 2.0 handles change cleanly by dividing the warehouse into three specialized structures:

- **Hubs.** Store immutable business keys such as `hub_*` entities for Customers, Issuers, Accounts, or Orders.
- **Links.** Record immutable many-to-many associations (`lnk_*`) showing how business keys connect across transactions or ownership edges.
- **Satellites.** Capture descriptive attributes and full change history (`sat_*`) attached cleanly to a Hub or Link, keeping sensitive PII separated inside dedicated `sat_*_pii` tables.

Because Hubs hold no descriptive attributes and Satellites are append-only, onboarding a new vendor feed adds companion Satellites or Link feeds without rewriting sealed Hubs or breaking downstream reporting views.

## How Open-DV Works in Four Stages

Every project moves through four transparent stages inside a single browser workbench with complete CLI and MCP parity, backed by three built-in offline documentation tabs at `/guide?tab=intro|whitepaper|glossary`:

[diagram:workflow-4stage]

1. **Setup & Data.** Connect your AI harness (`agy`, `claude-cli`, `claude`, or `gemini`) inside `/projects/:id/setup`, choose a domain pack or ontology mode, attach structured sources (`sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`), SAP DDIC or DB catalog/SQL comment sidecars, SQL query logs, and reference documents (`pdf`, `markdown`, `docx`), approve any scanned pages requiring OCR, and run local `FastRFD` dependency discovery, `AIND` composite foreign-key containment, and `sqlglot` query-log equi-join mining before synthesis.
2. **Business Concepts.** Build canonical concepts (`Graph A`) grounded in local source profiles (`Graph B`), `6` pluggable `DomainPack`s (`29` structural/check-digit validators), `5` wheel-bundled JCS reference ontology packs, Split Conformal Prediction sets preserving the `0.65` Path-A floor, structured document scans (`"document_scan"`, block indexing, soft pooling, and steward Checks 1–6 contradiction staging), and formal `CompetencyQuestionSpec` (`CQ2Onto`) coverage inside `/projects/:id/concepts`. Inspect committed entities or staged proposals, explore local concept neighborhoods, hover `TermHint` field definitions, and consult `/guide?tab=glossary` alongside Steward-pinned glossary terms.
3. **Vault Model & Proof.** Run the deterministic 3-Loop Counterexample-Guided Abstraction Refinement (CEGAR) builder across Zones `Z0`–`Z4` inside `/projects/:id/vault`. Enforce Forward Ontology Alignment `Gate V1b` (`DV-STR-018..023`), static rule verdicts (`V1–V6b`), `M-MAD` multi-critic `V7` rubric scoring, opt-in `V8` Horizon foresight, hardened `V5` evolution locks, and bounded `:memory:` DuckDB proofs spanning Sample-Row `DV-DYN-001..015`, `CQ2SQL` execution, and metamorphic invariance (`MR-1..MR-3`).
4. **Compile & Export.** Lower the storage-neutral `CertifiedVaultIR`—including nested `StructType` attributes, declarative Zone-1 `UNNEST` and structured extractions, `Link-PIT`s (`pit_lnk_*`), cycle-safe bounded recursive `hal_*` BOM Bridges, and `BusinessRuleSatSpec` (`bv_sat_*`)—inside `/projects/:id/export` to 11 warehouse and table targets (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt`), query materialized DuckDB tables live, seal releases (`Wave 1`, `Wave 2`), or export portable `.opendv.zip` bundles.

## Understanding Zones Z0–Z4

Open-DV compiles every certified model across five well-defined warehouse zones:

[diagram:zones-z0-z4]

| Zone | Role | Examples |
| --- | --- | --- |
| Z0 · Bronze & Ref | Raw source mirrors and static lookup tables | `brz_crm_customers`, `ref_currency_code` |
| Z1 · Staging | Normalized keys, `BKCC` scopes, declarative `UNNEST` / extraction (`LateralUnnestSpec`, `StructuredExtractSpec`), and `SAT_HASH_DIFF` views | `stg_crm_customers` |
| Z2 · Raw Vault | Auditable Hubs, Links (including `hal_*` hierarchies), and Satellites (`STANDARD`, `PII`, `MAS`, `ESAT`, nested `StructType`) | `hub_customer`, `sat_customer_pii`, `lnk_order` |
| Z3 · Business Vault | Hub/Link Point-in-Time (`pit_*`, `pit_lnk_*`), cycle-safe recursive `hal_*` BOM Bridges (`brg_*`), and `BusinessRuleSatSpec` (`bv_sat_*`) | `pit_customer`, `pit_lnk_order`, `brg_bom_rollup`, `bv_sat_margin` |
| Z4 · Information Mart | Clean reporting projections (`vw_*`) joining current state and metrics | `vw_customer_current` |

## Choosing a Domain Mode

Pick the domain pack, bundled reference ontology, or grounding mode in Stage 1 (`Setup & Data`) that matches how your organization maintains definitions:

- **Six pluggable DomainPacks.** Register `common`, `finance`, `healthcare`, `manufacturing`, `telecom`, and `erp_sap` across `29` pure-stdlib structural and check-digit validators, paired-column rules (`amount_currency`, `quantity_uom`), foreign role prefixes, and context-guarded acronym expansions across industries.
- **Five wheel-bundled reference ontology packs.** Ship offline as deterministic RFC 8785 JCS packs for `fibo` and `reference_pack` grounding: `FIBO` (`fibo-core`), `FHIR R4 + OMOP CDM v5.4` (`fhir-omop-core`), `ISA-95 + GS1 EPCIS` (`isa95-gs1-core`), `TM Forum SID` (`tmf-sid-core`), and `Schema.org B2B` (`schemaorg-b2b`), backed by Split Conformal Prediction sets and interactive Q&A.
- **Enterprise glossary mode.** Bootstraps or imports a Steward-approved YAML domain glossary (`glossary`) before concept discovery (`Phase A Draft -> Pin -> Phase B Grounding`) with DAG hierarchy, domain/range, and validator reasoning (`GlossaryKnowledgeSource`) so extracted entities follow company naming and key authority standards.
- **Arbitrary cold start.** Infers business concepts (`arbitrary`) directly from `FastRFD` dependency clusters, `AIND` foreign-key containment, catalog descriptions, SAP DDIC or sidecar dictionaries, SQL query logs, and attached domain notes—suiting custom domains with no pre-built ontology.

## Day-2 Evolution Without Rewrites

Once Wave 1 seals on `/projects/:id/export`, your project opens the Day-2 Project Hub (`/projects/:id`). Attaching new source feeds or updating ontology concepts automatically opens Wave 2, protects certified Hub and Link keys behind `EvolutionLockSpec`, enforces backward-compatible absorption (`EVO-01` through `EVO-08`), and tracks downstream freshness continuously whenever upstream inputs change.
