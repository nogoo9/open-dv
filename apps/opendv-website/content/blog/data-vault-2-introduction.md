# What Is Data Vault 2.0? Why Teams Use It and How Open-DV Automates It

When companies outgrow a single application database, analytics pipelines break in predictable ways. A Third Normal Form (`3NF`) warehouse fractures whenever upstream software adds fields or merges tenants, while Kimball Star Schemas force engineers to bake mutable business definitions directly into history tables—rewriting old data whenever an accountant changes how metrics or customers are grouped.

**Data Vault 2.0**, created by **Dan Linstedt** and formalized with **Michael Olschimke**, is a data warehousing architecture, modeling system, and agile delivery methodology built specifically to solve those two failure modes. Understanding how Data Vault 2.0 splits identity, relationships, and history clarifies why modern cloud teams adopt it—and why `open-dv` uses it as its compilation target.

## What Is Data Vault 2.0?

Data Vault 2.0 separates enterprise data into four layers—**Staging** (`Z0`–`Z1`), **Raw Data Vault** (`Z2`), **Business Data Vault** (`Z3`), and **Information Marts** (`Z4`)—anchored on three core structural entity types inside the Raw Vault:

- **Hubs (`hub_*`):** Store the immutable list of unique **business keys** representing core domain nouns (`customer_id`, `cusip`, `invoice_number`). A Hub holds zero descriptive attributes, never overwrites history, and scopes colliding source namespaces through a **Business Key Collision Code (`bkcc`)**.
- **Links (`lnk_*`, `t_lnk_*`):** Record associations, hierarchies, and atomic transactions across two or more Hubs (for example, *Institutional Filer* holds *Security*). Every standard Link is physically modeled as many-to-many (`M:N`) so source cardinality shifts (`1:1 -> 1:N -> M:N`) never require redesigning primary keys.
- **Satellites (`sat_*`, `mas_*`, `esat_*`, `sat_*_pii`):** Store all descriptive context and temporal history attached to a single parent Hub or Link. Satellites are strictly **insert-only**: changes are detected via a deterministic payload digest (`hash_diff`), and PII fields can be isolated into separate crypto-shreddable Satellites (`sat_*_pii`).

On top of that immutable core, **Business Vault** adds sparse, rebuildable structures—Point-in-Time (`pit_*`) tables for fast multi-satellite snapshot joins, Bridges (`brg_*`), and Same-As Links (`sal_*`) for mastering duplicate entities across systems—before projecting familiar **Information Marts** (`dim_*`, `fct_*` Star Schemas or One Big Table views) for analysts and BI dashboards.

![Four-zone Data Vault 2.0 architecture across Staging, Raw Vault Hubs Links Satellites, Business Vault PITs and SALs, and Information Marts alongside Open-DV automation](/images/blog/data-vault-2-introduction/dv2-architecture-and-opendv-fit.svg "Data Vault 2.0 zones decouple immutable raw facts from mutable business definitions; Open-DV automates the entire pipeline deterministically.")

## Why Engineering Teams Use Data Vault 2.0

Cloud warehouses such as Snowflake, Databricks, Google BigQuery, and DuckDB make storage cheap and parallel compute elastic, but they do not solve schema coupling or regulatory traceability on their own. Teams choose Data Vault 2.0 over `3NF` or standalone Star Schemas for four practical reasons:

| Dimension | Third Normal Form (`3NF`) | Kimball Star Schema | Data Vault 2.0 |
| :--- | :--- | :--- | :--- |
| **Upstream Schema Changes** | Brittle foreign-key chains break on source drift | SCD Type 2 dimension updates rewrite downstream assumptions | **Additive:** attach new Satellites or Links without touching existing Hubs |
| **Multi-Source Integration** | Requires upfront enterprise standardization before loading | Couples source harmonization directly into ETL transforms | **Passive + Active:** `bkcc` isolates keys at ingest; `sal_*` reconciles duplicates later |
| **Audit & Compliance** | In-place updates overwrite historical evidence | Filtered/cleaned early; hard to reconstruct raw arrival state | **Insert-Only System of Record:** preserves all raw facts with `load_dts` & `rec_src` |
| **Parallel Loading & Automation** | Heavy parent/child load dependencies | Dimensions must load before Facts | **Parallel & Metadata-Driven:** deterministic hash keys load Hubs, Links, and Satellites concurrently |

Those strengths also carry well-known trade-offs: querying a normalized Raw Vault requires wider multi-table joins unless `pit_*`/`brg_*` helpers and Information Mart views are maintained, and teams must author large amounts of repetitive SQL DDL, canonical hashing macros, and SCD-style delta loads without introducing subtle bugs.

## How Data Vault 2.0 Relates to Open-DV

Data Vault 2.0's strict structural rules make it uniquely suited for deterministic automation—which is precisely why human engineers rely on tools like `AutomateDV` and `datavault4dbt`, and why `open-dv` compiles to Data Vault 2.0 rather than ad-hoc warehouse tables:

1. **AI Needs Structural Guardrails (`Zero Unverified LLM SQL`):** Asking an LLM to write raw analytics SQL directly invites hidden `CONCAT_WS` NULL-skipping hash bugs, mutable updates, and mixed-grain joins. In `open-dv`, AI agents draft **declarative JSON** (`GraphAOntology` and `VaultSchemaIR v2.0`), while Python verifiers and DuckDB prove every table before emitting SQL.
2. **Automating the Hardest Human Part (`Ontology Before SQL`):** Traditional Data Vault projects stall during months-long Business Key workshops. Open-DV profiles tabular schemas (`sources/`), reads policy PDFs (`parsing/`), asks clarification questions when keys collide (like filer vs. issuer `cik`), and binds concepts deterministically before SQL exists.
3. **Eliminating Boilerplate and Anti-Patterns:** Open-DV compiles injective length-prefixed hash keys (`Algorithm A.5`), enforces `V1`–`V8` symbolic and DuckDB checks (catching structural smells documented in our [anti-patterns engineering guide](/blog/data-vault-modeling-antipatterns/)), and targets **11 engines** (`duckdb_local`, `snowflake`, `databricks_uc`, `bigquery`, `postgres`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt`).
4. **Protecting Day-2 Operations:** Wave locks (`EvolutionLockSpec`) guarantee that onboarding new feeds in Wave 2+ routes additive attributes into `sat_*_ext_vN` Satellites and cross-system IDs into `sal_*` links rather than mutating deployed tables.

[diagram:zones-z0-z4]

## How Open-DV Differs from AutomateDV and datavault4dbt

Data teams often ask where `open-dv` sits relative to **AutomateDV** and **datavault4dbt**. Both `AutomateDV` (maintained by Datavault-UK) and `datavault4dbt` (maintained by Scalefree) are downstream **dbt Jinja macro libraries**: you first analyze your sources, design the Hubs, Links, Satellites, `bkcc` rules, and PII boundaries by hand, encode those decisions in dbt YAML metadata, and use macros to expand the SQL loading boilerplate inside dbt.

`open-dv` works **upstream of—and optionally compiles down to—that dbt layer**:

| Capability | AutomateDV / datavault4dbt | Open-DV |
| :--- | :--- | :--- |
| **Role in Stack** | Downstream dbt macro libraries executing human-authored Vault YAML | End-to-end modeler, prover, and multi-target compiler (`Steps 1–7`) |
| **Ontology, Docs & PII Discovery** | Not included; human designs keys and splits manually | Profiles tables locally, parses policy PDFs/DOCX (`liteparse`), triggers clarification holds, and isolates `sat_*_pii` automatically |
| **Pre-Deployment Verification** | Compiles whatever YAML is supplied | Runs **3-Loop CEGAR** (`L1` codemods, `18` `Gate V6b` anti-pattern checks, `:memory:` DuckDB `V6` proofs, and `V8` Horizon Critic) |
| **Hash Canonicalization** | Relies on user macro configuration | Always generates injective length-prefixed `Algorithm A.5` hashing (`<byte_len>:<val>\|\|'-1:^^'`) in `Z1` staging SQL |
| **Day-2 Multi-Wave Locks** | Managed by team discipline | Enforces `EvolutionLockSpec` (`Gate V5`), routing Wave 2+ changes into `sat_*_ext_vN` and `sal_*` without mutating deployed BKs |
| **Target Platforms** | Requires dbt + warehouse adapter | Targets `11` engines: `dbt` (pinning `datavault-uk/automate_dv` `0.11.x`) plus direct SQL/formats across DuckDB, Snowflake, Databricks, BigQuery, Postgres, SQL Server/Fabric, Redshift, ClickHouse, Iceberg, and Parquet |

In practice, they complement each other: if your team already standardizes on dbt, Open-DV's `dbt` emitter (`src/opendv/storage/emitters/dbt.py`) compiles verified `VaultSchemaIR v2.0` models into a ready-to-run **AutomateDV** bundle complete with pre-hashed `Z1` SQL—so you get automated discovery and formal proofs upstream without abandoning your existing dbt runner.

## Where to Go Next in Open-DV

Once the core Hubs, Links, Satellites, and `Z0`–`Z4` zone boundaries are clear, explore the rest of the engineering documentation in sequence:

- **[Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/):** How `open-dv` turns common DV 2.0 mistakes into executable `L1`, `Gate V6b`, and DuckDB checks.
- **[Ontology Construction Deep Dive (Part 1)](/blog/ontology-concepts-attributes-enums/):** How `open-dv` separates Concepts, Attributes, Enumerations, and Role Links across tables and PDFs before modeling starts ([Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/)).
- **[Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/):** Full specification of Three-Graph Separation, `BKCC`, 3-Loop CEGAR (`V1`–`V8`), and all 11 emitters.
- **[8 Narrated Tutorials](/tutorials/):** Step-by-step walkthrough of `open-dv` (`7` Workbench modules + `1` Pure-CLI Co-Pilot guide) running on real SEC 13F, Treasury, ESG Parquet, and Markdown policy data.

## References and Further Reading

- Dan Linstedt & Michael Olschimke — *Building a Scalable Data Warehouse with Data Vault 2.0* (Morgan Kaufmann / Elsevier, ISBN `9780128025109`), the foundational specification covering Architecture, Modeling, Methodology, and Implementation.
- **[Data Vault Alliance](https://datavaultalliance.com/):** Official community, standards portal, and certification body founded by Dan Linstedt.
- **Hans Hultgren** — *Modeling the Agile Data Warehouse with Data Vault* (Ensemble Logical Modeling / ELM methodology for identifying Core Business Concepts before table design).
- **Patrick Cuba** — *The Data Vault Guru: A Pragmatic Guide on Building a Data Vault* (practical SQL implementation patterns and cloud-warehouse performance tuning).
- **[Scalefree](https://www.scalefree.com/) & [datavault4dbt](https://www.datavault4dbt.com/):** Data Vault 2.0 consultancy and open-source dbt package ([GitHub: ScalefreeCOM/datavault4dbt](https://github.com/ScalefreeCOM/datavault4dbt)).
- **[AutomateDV Documentation](https://automate-dv.readthedocs.io/):** Widely used open-source dbt package generating Data Vault 2.0 Hubs, Links, Satellites, and PITs from YAML metadata ([GitHub: Datavault-UK/automate-dv](https://github.com/Datavault-UK/automate-dv)).
- **[Data vault modeling (Wikipedia)](https://en.wikipedia.org/wiki/Data_vault_modeling):** High-level historical and structural overview of Hub, Link, and Satellite modeling.
