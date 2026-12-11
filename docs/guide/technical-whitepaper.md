# Open-DV Technical Whitepaper

Open-DV V2 pairs bounded AI agents with deterministic compilers to build, verify, and evolve Data Vault 2.0 warehouses. Agents propose business semantics and declarative plans from redacted metadata, while Python verifiers and an in-memory DuckDB sandbox prove every rule before emitting SQL, dbt, or Apache Iceberg definitions.

> Architecture Specification · Version 2.1.0 · Apache-2.0 License · Audience: Data Platform Architects, Analytics Engineers, AI Infrastructure Engineers, and Compliance Officers

## Executive Summary

Enterprise data teams want the speed of AI coding assistants without letting an LLM write unchecked production DDL. When an unguarded model generates warehouse SQL straight from table names, it guesses at joins, merges unrelated keys that share a column name, drops drifted fields silently, leaks PII into analytics views, and overwrites historical records with `UPDATE` statements.

Open-DV takes a different path by separating exploration from certification. AI agents inspect sanitized local profiles and propose structured JSON plans. Deterministic Python compilers and symbolic checkers verify every structural invariant, and an ephemeral `:memory:` DuckDB sandbox proves idempotent sample execution before any SQL or Iceberg table is emitted.

| Responsibility | Proposed by AI Agents | Certified by Python & DuckDB |
| --- | --- | --- |
| Domain Discovery | Cluster tables, locate policy rules, and propose `_AOps` deltas. | Local overlap profiling, 9-pattern PII masking, and server receipts. |
| Ambiguity Resolution | Flag tied or zero-overlap candidate keys and pause. | Checkpointed `HOLD_CHECKPOINTED` prompts for human sign-off. |
| Vault Design | Propose Hubs, Links, Satellites, and triage in JSON IR. | `L1` codemods, `V1–V5` and `V6b` graph rules, and full column accounting. |
| Runtime Correctness | Repair failing drafts from compact `ProblemDetails` feedback. | Ephemeral `:memory:` DuckDB `2x` batch proof (`DV-DYN-001..015`). |
| Multi-Wave Stability | Plan companion extensions and Same-As Links for new feeds. | Immutable `LOCK-W001` locks, `EVO-01..08`, and `FreshnessEnvelope`. |

## Why Naive Data Modeling Breaks

Data models rarely fail on Day 1. They fail six months later when a new feed arrives with the same column name and a different business meaning, or when upstream engineers add three attributes to an existing extract.

Manual Data Vault engineering handles long-term change well, because it separates immutable business keys into `Hubs`, relationships into `Links`, and insert-only attribute history into `Satellites`. Yet manual modeling is slow, and unguarded prompt-to-SQL generation breaks on five predictable traps.

### Five Traps in Multi-Source Warehousing

- **Silent key collisions.** Separate source systems routinely reuse generic column names such as `cik` or `id`. In SEC filings, `sec_13f_holdings.cik` identifies the investment manager (`0001067983`, Berkshire Hathaway), while `sec_security_master.cik` identifies the corporate issuer (`0000320193`, Apple Inc.). Their actual value overlap is `0.00`, yet name-based matching merges them into a corrupt key.
- **Source-driven Hub sprawl.** Prompted directly from CSVs without a business ontology first, code generators emit one physical Hub per input table (`AP-11`), creating `hub_sap_customer` beside `hub_sfdc_customer` and rebuilding data silos inside the vault.
- **Hash key fragility.** Joining columns with raw separators (`col1 || '||' || col2`) causes collisions whenever values contain delimiters, while `CONCAT_WS` drops `NULL` inputs silently (`AP-08`, `AP-09`). Warehouses also diverge on empty strings versus `NULL` and character lengths versus UTF-8 bytes.
- **Silent drops and PII leakage.** Upstream schema additions disappear in hand-maintained views, or sensitive fields such as `contact_email` land inside financial Satellites queried directly by BI tools.
- **Destructive updates and reload storms.** Running SQL `UPDATE` erases audit history—overwriting an Oct 20 close NAV of `$216.28` with a Nov 20 restatement of `$245.00`—while altering an existing Satellite in place invalidates historical `SAT_HASH_DIFF` digests and triggers full reloads.

### How Open-DV Compares

| Approach | Multi-Source Semantics | Policy Document Lineage | Cross-Dialect Output | Day-2 Evolution |
| --- | --- | --- | --- | --- |
| Manual DV 2.0 SQL or dbt | Slow workshops; drifts from source schemas. | Detached wiki pages outside build artifacts. | Hand-ported per target engine. | Fragile manual regression checks. |
| Traditional Star ETL | Conformed dimensions fracture on new feeds. | Not tracked in DDL or DML. | Coupled to engine procedures. | `ALTER TABLE` locks and SCD2 rewrites. |
| Prompt-to-SQL | Guesses silently on colliding column names. | Invents quotes or exposes raw PII. | Unchecked SQL with dialect bugs. | Overwrites Wave 1 tables or drops keys. |
| Open-DV V2 | Explicit `Graph A`, holds, and `BKCC`. | Verbatim page hashes pinned in `Graph A`. | Single IR lowered to 11 targets. | Additive-only `EVO-01..08` + `LOCK-W001`. |

Every Open-DV project moves through four transparent stages shared identically across the browser Workbench (`:8420`), unified CLI (`opendv`), and `stdio` MCP server:

[diagram:workflow-4stage]

## 1. Three-Graph Separation & 5-Layer Downward DAG

Mixing raw files, business glossaries, and dialect SQL inside a single prompt makes errors impossible to isolate. Open-DV avoids that tangle by separating three formal graphs connected only by checked compiler boundaries.

### Graph A: Business Ontology

`GraphAOntology` is the shared business contract holding Concepts, Relationships, Enumerations, Key Authority Tiers, and Source Citations inside `project.sqlite` and `graph_a.json`. It stores zero table names, hash recipes, or SQL engine assumptions.

Instead of letting agents rewrite raw ontology files, every edit must go through 36 typed `OntologyDelta` operations (`_AOps`) checked by Compare-And-Swap optimistic hashes (`base_sha256`) over canonical RFC 8785 JSON (`sha256_jcs`):

```json
[
  {
    "op": "AddConcept",
    "concept_name": "InstitutionalFiler",
    "key_authority_tier": "TIER_3_LOCAL_SCOPED",
    "bkcc": "SEC_13F"
  },
  {
    "op": "AddExternalMapping",
    "concept_name": "Issuer",
    "entry_id": "fibo:CUSIP",
    "grounding_receipt_id": "rcpt_cusip_9821"
  },
  {
    "op": "AddSourceCitation",
    "concept_name": "StewardshipEngagementCase",
    "verbatim_quote": "carbon_intensity_tco2e_per_musd > 350.0"
  }
]
```

### Graph B: Local Physical Profiles & Document Maps

Graph B collects deterministic evidence on-device so raw customer data never leaves the local machine in an LLM prompt.

- **Structured profiling.** Runs `src/opendv/sources/profiler.py` across 6 formats (`sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`) to measure null rates, uniqueness, string shapes (`FIXED_DIGITS_10`, `ALPHANUM_9`), multi-column foreign-key containment (`pk_containment_overlaps` across arities 2 to 4), and up to 5 redacted samples. Nine local PII recognizers scrub sensitive fields to `<MASKED_PII>`.
- **Document parsing.** Runs `src/opendv/parsing/` locally across `.pdf`, `.docx`, `.md`, and `.txt` via `liteparse`, `python-docx`, and `Pillow` inside archive guards (`BoundedZipReader`). Every page stores a canonical SHA-256 hash alongside redacted text, pausing scanned images until a human approves OCR (`approved_scan_pages`).

```json
{
  "table_name": "sec_13f_holdings",
  "columns": [
    { "col_name": "cik", "format_shape": "FIXED_DIGITS_10", "sample_values": ["0001067983"] },
    { "col_name": "cusip", "format_shape": "ALPHANUM_9", "sample_values": ["037833100"] },
    { "col_name": "contact_email", "pii_tags": ["EMAIL"], "sample_values": ["<MASKED_PII>"] }
  ],
  "pk_containment_overlaps": [
    { "from": "13f.cik", "to": "master.cik", "overlap": 0.00 }
  ]
}
```

### Graph C: Storage-Neutral Vault Plan

`VaultSchemaIR v2.0` translates ontology and physical profiles into a target-independent Data Vault plan spanning Zones `Z0` through `Z4`. Agents write an initial `DraftVaultIR` (or partition large catalogs into `DraftShardIR` work units). After `L1` normalization, static verification (`V1–V6b`), and `:memory:` DuckDB probing (`V6`), the plan seals into `CertifiedVaultIR` with `100%` column triage accounting and monotonic Apache Iceberg `field_id` numbers.

### Five-Layer Acyclic Python Architecture

Every backend package under `src/opendv/` obeys a strict downward dependency DAG checked automatically in CI by `tests/architecture/test_import_contracts.py`:

[diagram:five-layer-dag]

| Layer | Packages | Responsibility & Boundary |
| --- | --- | --- |
| Layer 1 · Core Contracts | `models/` | Pydantic v2 `StrictModel` DTOs, RFC 8785 hashing, archive guards, 36 `ErrorCode`s, and 8 `CliExitCode`s. Imports only stdlib and Pydantic. |
| Layer 2 · Domain Engines | `project/`, `grounding/`, `sources/`, `parsing/`, `verifier/`, `storage/` | SQLite WAL stores, FIBO and Glossary SPI, 6 source adapters, document parsing, `L1` and `V1–V6b` gates, SQLGlot emitters, and `:memory:` DuckDB prover. |
| Layer 3 · AI Orchestration | `agents/`, `modeling/` | Harness adapters (`agy`, `claude-cli`, `claude`, `gemini`), `Budget Meter`, read-only scouts, CEGAR loop, sharding, and `V7`/`V8` critics. |
| Layer 4 · Workflow Facade | `service/` | Unified `OpenDVService`, CAS concurrency, `FreshnessEnvelope`, `.opendv.zip` v2 bundles, OS keyring secrets, paginated visibility endpoints, and SSE streams. |
| Layer 5 · Thin Transports | `api/`, `cli/` | Loopback FastAPI + SSE server (`:8420`), 100-subcommand `opendv` CLI (`cli-spec.json`), and 37-tool `stdio` MCP server (`opendv mcp serve`). |

## 2. Three-Tier Key Authority & BKCC Resolution

Identical identifier strings do not guarantee identical entities across enterprises. Before hashing any business key, Open-DV requires every Hub and Link to bind an authority tier (`KeyTierEnum`) and a **Business Key Collision Code** (`BKCC`).

### Key Governance Tiers

| Authority Tier | Intended Keys | Canonical BKCC | Cross-Source Merging |
| --- | --- | --- | --- |
| `TIER_1_GLOBAL_STANDARD` | Global standards such as CUSIP, ISIN, LEI, or ISO country codes. | Shared literal `6:GLOBAL`. | Independent feeds merge naturally into one Hub such as `hub_issuer`. |
| `TIER_2_ENTERPRISE_SOR` | Enterprise master or internal system-of-record sequence keys. | Dynamic source column or SOR literal. | Sources under the same master authority merge cleanly; outsiders stay separate. |
| `TIER_3_LOCAL_SCOPED` | Source-local IDs or role-scoped keys such as `sec_13f.cik`. | Per-source namespace literal such as `7:SEC_13F`. | Isolates colliding numeric strings across feeds even with identical formatting. |

### Three Domain Grounding Modes

Open-DV matches tables and documents to business meanings across three modes backed by a synchronous Layer-2 `KnowledgeSource` SPI and Layer-4 agentic reranking (`src/opendv/grounding/`):

- **Financial ontology.** `fibo` ships offline as FIBO Pack v2 (`master_2026Q3`) containing 2,240 classes, 767 properties, and 942 individuals across 9 modules. Calibrated Logit-Normal scores issue server-signed `GroundingReceipt` tokens above `0.65`, while near-ties like Filer (`0.61`) vs. Issuer (`0.34`) on `cik` pause for steward choice.
- **Enterprise glossary.** `glossary` loads YAML or Excel vocabularies (capped at `8 MiB` local / `2 MiB` HTTP), strips glossary boilerplate (`_desc_cleaner.py`), and ranks terms with calibrated BM25 bounds (`[0.52, 0.62]`).
- **Arbitrary domain cold start.** `arbitrary` operates with zero pre-built taxonomy. Phase A proposes a compact `< 4,096`-byte `BootstrapDraftOutput` held behind `HOLD_CHECKPOINTED` approval; Phase B binds columns and multi-column foreign keys against the approved project glossary persisted in `.opendv.zip`.

Policy rules in custody PDFs, clinical notes, or domain manuals ground through `ground_documents` and structured `"document_scan"` enrichment (`src/opendv/grounding/`). After local parsing removes repeating headers and synthesizes topical windows, Stage 2 scores intact blocks against cluster anchors via `ClusterAnchorInventory`, soft pooling, and bounded `browse_documents` / `opendv ontology docs` queries (`<= 48 KiB`), verifies every verbatim `DocumentCitationRef` through Gate `V4`, and stages `Checks 1–5` contradictions under `--steward-control` (`structural`, `all`, or `off`) while rejecting `<MASKED_PII>` tokens (`UNREDACTED_SCAN_BLOCKED`, `CITATION_SPAN_UNRESOLVED`).

The diagram below traces how structured column overlap profiling and policy document spans converge through a Clarification Hold into a verified `Graph A`:

[diagram:ontology-grounding]

### Algorithm A.5 Cryptographic Key Framing

Algorithm A.5 prevents delimiter collisions and cross-engine `NULL` bugs (`dialect_hashing.py`). Each normalized natural key part is formatted as `<utf8_octet_len>:<upper_trimmed_val>`, joined with `'||'`, mapped to `'-1:^^'` for nulls and `'-2:^^'` for errors, and hashed via `UNHEX(SHA256(...))`:

```sql
-- DuckDB Algorithm A.5 Hub key & zero/error sentinels (TIER_3 vs TIER_1)
SELECT
  COALESCE(
    CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(cik)), ''))) AS VARCHAR)
      || ':' || NULLIF(UPPER(TRIM(cik)), ''),
    '-1:^^'
  ) || '||' || '7:SEC_13F' AS filer_prehash_key,
  UNHEX(SHA256(
    COALESCE(
      CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(cik)), ''))) AS VARCHAR)
        || ':' || NULLIF(UPPER(TRIM(cik)), ''),
      '-1:^^'
    ) || '||' || '7:SEC_13F'
  )) AS filer_hk,
  UNHEX(SHA256(
    COALESCE(
      CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(cusip)), ''))) AS VARCHAR)
        || ':' || NULLIF(UPPER(TRIM(cusip)), ''),
      '-1:^^'
    ) || '||' || '6:GLOBAL'
  )) AS issuer_hk,
  UNHEX(REPEAT('00', 32)) AS zero_unknown_hk,
  UNHEX(REPEAT('ff', 32)) AS error_sentinel_hk
FROM staging.stg_sec_13f_holdings;
```

Every Hub seeds structural sentinel rows for **Zero Unknown** (`0x00...00`) and **Zero Error** (`0xff...ff`), paired with `1900-01-01T00:00:00Z` **Ghost Rows** in Satellites so Point-in-Time queries stay lossless.

## 3. 3-Loop CEGAR Synthesis & Verification Stack

Open-DV treats AI agents as creative proposers and deterministic verifiers as the final referee. Across `src/opendv/modeling/` and `src/opendv/verifier/`, **Counterexample-Guided Abstraction Refinement (CEGAR)** turns synthesis into a closed proof loop:

- **Loop 1 — Draft and Merge.** `ship-vault` reads sealed Graph A and Graph B metadata and emits declarative JSON (`DraftVaultIR`, or sharded `DraftShardIR` units on >40-table schemas) plus optional `PENDING_STEWARD` ontology proposals.
- **Loop 2 — Codemods and Symbolic Checks.** Runs `L1 + V1-V5 & V6b`: pure Python codemods inject Algorithm A.5 recipes, wire `-1`/`-2` sentinels, merge shards, and flag untouched columns `UNRESOLVED`, while static gates check bipartite topology, hash coverage, PII isolation, and Day-2 locks in milliseconds inside the `Budget Meter`.
- **Loop 3 — Dynamic In-Memory DuckDB Prover.** Runs `V6 + V7/V8`: because static AST checks cannot catch type mismatches or broken re-run idempotency, Open-DV compiles `Z0–Z4` into ephemeral `:memory:` DuckDB SQL, loads masked sample rows twice (`Run 1` then `Run 2`), and rejects any build where row counts change or PII crosses into `Z3`/`Z4`.

[diagram:cegar-3loop]

### Verification Gate Matrix

| Gate | Implementation | Deterministic Checks |
| --- | --- | --- |
| `L1` | `verifier/l1_codemods.py` | Merges shards, attaches Alg A.5 key recipes and `-1`/`-2` sentinels, marks untouched columns `UNRESOLVED`. |
| `V1` | `verifier/v1_structure.py` | Checks bipartite Hub-to-Link-to-Hub closure and 100% column triage (`DV-COL-001`) across all source tables. |
| `V2` | `verifier/v2_5_gates.py` | Verifies `HUB_HK`, `LINK_HK`, and `SAT_HASH_DIFF` completeness, `BKCC` rules, and approved concept binding. |
| `V3` | `verifier/_v2_v3_checks.py` | Enforces `INV-05` (no descriptive attributes on Hubs), append-only Raw Satellites, role uniqueness, and Ghost records. |
| `V4` | `verifier/_v4_unstructured.py` | Verifies verbatim citation hashes (`DocumentCitationRef`), OCR approvals, and external MCP receipts. |
| `V5` | `verifier/_v5_evolution.py` | Enforces `DV-EVO-001..008`, monotonic `IRField.field_id` ordering, and identifier byte caps (`postgres` 63 B, `redshift` 127 B, `sqlserver_fabric` 128 B). |
| `V6` | `storage/prover/duckdb_prover.py` | Executes `:memory:` DuckDB batch proof (`DV-DYN-001..015`): `2x` idempotent reload (`Δrows = 0`), Ghost joins, delta suppression, and zero PII exposure. |
| `V6b` | `verifier/_v6b_vault_ap.py` | Audits `ONT-AP-001..005` and `DV-AP-001..012`, enforcing Transactional Link immutability (`DV-AP-007`), mandatory PII Satellite separation (`DV-AP-009`), and steward waivers. |
| `V7 / V8` | `modeling/critics.py`, `horizon.py` | Semantic (`V7`) and opt-in Horizon foresight (`V8`) critics report temporal/structural risks without modifying certified state unasked. |

### The 15 Non-Negotiable Architecture Invariants

Every change to `open-dv` obeys fifteen invariants tracked in `AGENTS.md`:

- **Vault correctness:** Zero unverified LLM SQL (`1`), 100% column triage (`2`), Algorithm A.5 keys with `BKCC` and `-1`/`-2` sentinels (`3`), `INSERT`-only Raw Vault `INV-01..06` (`4`), and additive Day-2 schema evolution (`5`).
- **Provenance & privacy:** Span-grounded document quotes (`6`), fail-closed `<MASKED_PII>` masking `FR-INT-02` (`7`), and guarded read-only ingestion adapters (`13`).
- **Architecture & runtime discipline:** `StrictModel` / RFC 8785 determinism (`8`), exporter-only `schemas/v2/` generation (`9`), strict 5-layer downward DAG (`10`), typed `ProblemDetails` across 36 `ErrorCode`s (`11`), unified 100-command `opendv` CLI (`12`), lease-fenced `Graph A` locks `409 PROJECT_JOB_ACTIVE` (`14`), and 4-doc component parity (`15`).

## 4. Day-2 Wave Evolution & EVO-01..08 Guarantees

Warehouses do not fail on initial go-live; they break months later when feeds drift, new regions introduce legal identifiers, or finance restates prior balances. Open-DV turns every release into a locked checkpoint called a Wave.

### Wave State Machine & EvolutionLockSpec

Each project maintains discrete `WaveRecord` states inside `project.sqlite`:

- **OPEN.** `wave-1` starts as the active staging and verification wave for source attachment, Graph A modeling, and iterative synthesis.
- **CERTIFIED.** `VaultSchemaIR v2.0` has cleared `L1`, `V1–V6b`, `:memory:` DuckDB `V6` probes, and any steward-signed waivers.
- **SEALED.** `project wave seal` freezes `ontology_rev_id`, `active_vault_ir_rev_id`, Hub business keys, Link signatures, Satellite `SAT_HASH_DIFF` sets, `epoch` pins, and Iceberg `field_id` high-water marks in `LOCK-W001`. Destructive edits against sealed state fail immediately with `409 WAVE_SEALED` (`DV-EVO-002`).
- **Auto-Open Wave N+1.** Attaching new feeds or updating Graph A opens `wave-{N+1}` inheriting `LOCK-W001`, allowing `WaveMigrator` (`wave_migrator.py`) to emit incremental `+W002` deltas with zero `DROP` or destructive `ALTER` statements on sealed Raw Vault tables.

The wave architecture below contrasts locked Wave 1 tables against additive Wave 2 and Wave 3 companion tables:

[diagram:day2-evolution]

### The Eight Structural Guarantees

| Guarantee | Day-2 Scenario | Deterministic Mechanism |
| --- | --- | --- |
| `EVO-01` | New entities arrive in later feeds such as Wave 2 ESG. | Appends new Hubs, Links, and Satellites cleanly alongside Wave 1 structures. |
| `EVO-02` | Alternate IDs appear such as EU LEI alongside US CUSIP. | Keeps locked Hub BKs intact (`DV-EVO-003`) and bridges entities via Same-As Link `sal_issuer_lei`. |
| `EVO-03` | Extra columns arrive on an existing sealed feed such as `sub_advisor_code`. | Blocks in-place column mutation (`DV-EVO-006`) and spawns companion `sat_holding_ext_w2` (`epoch=2`). |
| `EVO-04` | Numeric or text types widen such as `INT` to `BIGINT`. | Permits verified SQLGlot `_alter_widen_column_sql`; blocks narrowing (`DV-EVO-007`) and `NOT NULL` tightening (`DV-EVO-008`). |
| `EVO-05` | Multi-valued attributes share one parent key. | Emits Multi-Active Satellites (`mas_*`) keyed by sub-sequence without inflating Hub cardinality. |
| `EVO-06` | Link validity periods or accounting restatements occur. | Emits Effectivity Satellites (`esat_*`) and appends bi-temporal records (`as_of_date`, `applied_dts`). |
| `EVO-07` | Downstream reporting needs fast multi-wave joins. | Extends Zone 3 `pit_*` and `brg_*` helpers anchored on Ghost records (`1900-01-01`). |
| `EVO-08` | BI views evolve across engines and Iceberg tables. | Expands Information Mart views (`vw_*`) additively with monotonic `field_id` numbers above HWM. |

### Continuous Freshness Tracking

Every Workbench panel and API read endpoint checks a `FreshnessEnvelope` (`FRESH` or `STALE`) across five inputs: `ontology`, `source_profile`, `glossary`, `preferences`, and `settings` (`compute_wave_input_provenance`). When upstream metadata drifts after synthesis, quick-waivers fail cleanly with `422 VERIFICATION_GATE_FAILED` until the Vault rebuilds.

## 5. 10k-Table Scale, :memory: Sample-Row Proof & 11 Targets

Enterprise catalogs can span thousands of tables. Open-DV keeps both interactive browser views and LLM synthesis responsive by partitioning warehouse roles into five zones and capping every graph slice and DuckDB sandbox run.

[diagram:zones-z0-z4]

### Five-Zone Warehouse Topology

| Zone | Physical Objects | Governance Role |
| --- | --- | --- |
| Z0 · Bronze & Reference | `brz_*`, `ref_*` | Immutable source mirrors plus static reference tables such as `ref_investment_discretion`. |
| Z1 · Staging | `staging.stg_*` views | Normalizes whitespace/case, applies `-1:^^` and `-2:^^` sentinels, attaches `BKCC`, and computes Algorithm A.5 hashes. |
| Z2 · Raw Vault | `hub_*`, `lnk_*`, `sal_*`, `sat_*`, `mas_*`, `esat_*`, `sat_*_pii` | Append-only system of record honoring `INV-05` and mandatory `DV-AP-009` separation for PII attributes. |
| Z3 · Business Vault | `pit_*`, `brg_*`, `bsat_*`, `vw_<esat>_intervals` | Point-in-Time indices, bridge tables, and policy metrics—strictly excluding `sat_*_pii`. |
| Z4 · Information Mart | `information_mart.vw_*` views | Consumption projections joining natural keys, decoded lookups, and Z3 metrics without binary hashes or PII. |

### Scaling Mechanics for Large Catalogs

- **Cursor-paginated read slices.** Queries `project.sqlite` server-side via `_visibility_ontology.py` and `_visibility_vault.py` with `PageMeta` limits (`<= 200`) and 3-hop neighborhoods (`<= 60` nodes), keeping every HTTP payload under `150 KB`.
- **Sharded Vault synthesis.** Splits large schemas via `modeling/_sharding.py` into domain clusters (`DraftShardIR`) sharing common Hub anchors before `l1_codemods.py` merges them deterministically.
- **Entity-scoped DDL.** Compiles DDL on demand via `entity_ddl.py` for any selected Hub, Link, Satellite, or Mart view across 8 dialects without rebuilding the full project.
- **Bounded in-memory sample-row proving.** Executes masked real rows or synthetic `-1`/`-2` edge cases across `Z0 -> Z4` inside an ephemeral `:memory:` DuckDB connection (`sample_proof.py`) strictly bounded to 20 tables, 15 rows per table, `128 MB` RAM, and a `10s` timeout.

### 11 Deterministic Compilation Targets

Every DDL statement, staging view, merge/insert script, and migration script lowers cleanly through SQLGlot AST emitters from one `CertifiedVaultIR`:

| Target Family | Supported Targets | Emitted Artifacts |
| --- | --- | --- |
| Analytical SQL Engines (8) | `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse` | Target hashing, DDL, DML, and `WaveMigrator` scripts honoring engine byte limits; `duckdb_local` also supports instant materialization and Workbench SQL queries. |
| Transformation Framework (1) | `dbt` (`automate_dv` `0.11.x`) | Schema YAML files, staging/hub/link/satellite SQL models, and 8 selectable underlying `dbt_sql_dialect` variants. |
| Open Table Formats (2) | `iceberg`, `parquet` | Apache Iceberg metadata preserving monotonic `field_id` evolution plus runtime Parquet table layouts. |

## 6. Proactive Schema Breakage Analysis: Gate V8 Horizon Critic

A warehouse plan can pass every static validation rule and DuckDB test today and still lock your team into a costly migration next year. Once `LOCK-W001` seals Wave 1, structural choices such as a mutable business key, a narrow numeric column, or a single-active Satellite missing a child dependent key cannot be changed in place without breaking immutable lineage.

To surface those risks before they freeze, Open-DV pairs a deterministic Python scanner (`scan_fragility_surface` in `src/opendv/modeling/_prompt_helpers.py`) with an isolated, zero-tool frontier critic agent (`@dv-horizon-critic`, Gate `V8`, running on `ModelTier.FRONTIER_CRITIC`).

[diagram:horizon-breakage]

### Eight Future-Wave Breakage Classes (BRK-01 to BRK-08)

Rather than asking an LLM to hallucinate vague architectural advice, `scan_fragility_surface` computes six concrete schema vectors—`hub_bks`, `candidate_alt_bks`, `link_arities`, `single_active_sats`, `narrow_numeric_cols`, and `bitemporal_gaps`—so the critic inspects real fragility evidence across eight failure classes:

| Breakage Code | Schema Risk Targeted | What Static Scans & Gate V8 Inspect |
| --- | --- | --- |
| `BRK-01` | Hub business key stability | Flags surrogate or source-local keys likely to split across future feeds, alongside candidate alternate keys (`_isin`, `_lei`, `_cik`). |
| `BRK-02` | Link arity & partial-NULL edges | Detects rigid multi-way Link signatures and nullable optional participants (`BRK-02b`) that fail when partial transactions arrive. |
| `BRK-03` | Hidden 1:1 Satellite entity | Surfaces wide 1:1 Satellites concealing a standalone business concept that downstream waves will reference directly. |
| `BRK-04` | Multi-Active Satellite cardinality | Flags single-active Satellites carrying multi-valued attributes (`_seq`, `_line`, `status`) that lack Child Dependent Keys (`MAS CDKs`). |
| `BRK-05` | KeyTier & BKCC lock-in | Warns when source-local identifiers risk collisions across future systems without `TIER_3_LOCAL_SCOPED` `BKCC` isolation. |
| `BRK-06` | Satellite width & numeric overflow | Identifies narrow `INT32` or undersized decimal precisions and mixed-velocity columns bundled into one hash-diff. |
| `BRK-07` | Effectivity & bi-temporal gaps | Flags balances and link relationships missing `esat_*` validity intervals or `as_of_date` and `applied_dts` restatement tracking. |
| `BRK-08` | PII boundary exposure | Highlights sensitive identity columns placed where later feeds could mix regulated PII into analytics tables. |

### The Four-Guard Triage Protocol

An unconstrained reviewer tends to cry wolf on patterns Data Vault already handles safely, or else rewrite certified models unpredictably. Inside `src/opendv/modeling/critics.py` and `horizon.py`, Gate `V8` enforces four strict guards:

- **Absorbed natively filter.** Never penalizes additive extensions that Data Vault 2.0 absorbs cleanly in Wave 2+ (`sat_*_ext`, `sal_*` crosswalks, `sat_*_pii`, `EVO-02`, and `EVO-03`); records them in `absorbed_natively`.
- **Bucket A deterministic steer.** For unambiguous, evidence-backed technical hardening, emits closed `BucketAOperator` calls (`SET_BKCC`, `WIDEN_TYPE_TO_DECIMAL`, `SPLIT_HIGH_FREQ_OR_PII_SAT`, `PROMOTE_COLUMN_TO_HUB`, `PROMOTE_HUB_BK_TO_IMMUTABLE`, `INJECT_MAS_CDK`) applied directly before `L1` and `V1–V6` verification (`horizon_auto_steers_used <= 1`).
- **Bucket B human roadmap hold.** Whenever future stability hinges on an unobserved product or data roadmap decision, stops immediately (`0` retries) in `HOLD_CHECKPOINTED` (`S6-06`) and presents plain-English Lock-In vs. Flexible choices (`GuidedDecisionCard`).
- **Bucket C watchlist and fast-path.** Non-blocking monitoring items land in `GuidedReadinessBrief.watchlist`; designs scoring `>= 85` with empty Bucket A and Bucket B fast-path cleanly to `REASONABLY_STABLE`.

### Worked Demonstration: Catching Breakages Before Wave 1 Seals

Before freezing Wave 1 on a portfolio dataset, `@dv-horizon-critic` returns a structured `HorizonCriticVerdict` isolating what the architecture already handles from what needs operator action:

```json
{
  "score": 74,
  "classification": "HUMAN_REVIEW_REQUIRED",
  "absorbed_natively": [
    "Additional ESG columns on existing filings absorb cleanly via sat_holding_ext_w2 (EVO-03).",
    "EU LEI identifiers bridge via sal_issuer_lei without modifying hub_issuer (EVO-02)."
  ],
  "bucket_a_ops": [
    {
      "operator": "WIDEN_TYPE_TO_DECIMAL",
      "sat_name": "sat_holding_position",
      "source_column": "market_value_usd",
      "params": { "target_type": "DECIMAL(38,6)" }
    }
  ],
  "bucket_b_questions": [
    {
      "question_id": "hq-brk04-esg-cardinality",
      "brk_code": "BRK-04",
      "title": "Keep sat_issuer_esg single-active or promote MAS with provider CDK?",
      "options": [
        { "option_id": "accept", "label": "Lock-In: One rating per issuer/load_dts" },
        { "option_id": "steer", "label": "Flexible: Convert to mas_issuer_esg keyed by esg_provider_code", "operator_hint": "STEER:INJECT_MAS_CDK" }
      ],
      "impact_summary": "Avoids hash-diff churn if Wave 2 ingests MSCI and Sustainalytics simultaneously."
    }
  ],
  "bucket_c_watchlist": [
    "Monitor custody link turnover in Wave 2 if partial settlement legs arrive without counterparty LEI."
  ]
}
```

When Bucket B triggers an `S6-06` hold (`POST /api/v1/projects/{id}/runs/{rid}/horizon`), the steward picks one of three reversible paths:

- **Accept.** Records the ruling in `HorizonAssumptionSpec` (`horizon_assumptions`) and suppresses duplicate questions across reruns using canonical `(brk_code, entity_name, column_name)` keys.
- **Steer.** Snapshots `pre_steer_fallback_certified_ir`, applies the steered operator through at most one post-steer `V8` re-score, and re-certifies every rule in `L1–V6`.
- **Revert.** Restores the exact `pre_steer_fallback_certified_ir` snapshot immediately with zero re-synthesis cost if steered changes are declined.

## 7. End-to-End Case Study: Multi-Wave Asset Management

Abstract guarantees become concrete when traced across real rows. Open-DV bundles a reproducible 3-wave Asset Management dataset under `data/public_am/` combining SQLite, CSV, Parquet, Markdown, and a custody policy PDF.

Following a single equity holding (`HLD_BRK_001` for Apple) and an ESG breach (`HLD_BRK_005` for Chevron) across all five phases shows what each stage actually reads, blocks, and emits.

### Phase 1: Raw Heterogeneous Inputs & Local Profiling (Wave 1)

Stage 1 attaches structured holdings, issuer reference tables, ESG telemetry, stewardship domain notes, and custody PDFs locally without uploading raw values to an LLM.

```csv
# sec_13f_holdings.csv (Institutional Manager 13F feed: cik = Filer CIK)
holding_id,cik,cusip,ticker,issuer_name,shares,market_value_usd,investment_discretion
HLD_BRK_001,0001067983,037833100,AAPL,Apple Inc.,300000000,69000000000,SOLE
HLD_BRK_005,0001067983,166764100,CVX,Chevron Corp.,118600000,17500000000,SOLE

# sec_security_master.csv (EDGAR reference master: cik = Corporate Issuer CIK)
ticker,cik,company_name,exchange
AAPL,0000320193,Apple Inc.,NASDAQ
BRK-B,0001067983,BERKSHIRE HATHAWAY INC,NYSE
```

Alongside the holdings tables, `am_esg_stewardship_proxy.parquet` flags `Chevron Corp.` (`CVX`, CUSIP `166764100`) at `carbon_intensity_tco2e_per_musd = 400.22` (`HARD_BREACH`), directly matching Section 1 of `am_stewardship_domain_notes.md`, which mandates opening a `StewardshipEngagementCase` above `350.0` while isolating `stewardship_officer_email` (`contact_email`) as PII.

Local profiling produces a redacted `Graph B` digest (`SourceProfile`) summarizing value overlaps and PII masks before any model runs:

```json
{
  "table_name": "sec_13f_holdings",
  "pk_containment_overlaps": [
    { "from": "sec_13f_holdings.cik", "to": "sec_security_master.cik", "overlap": 0.00 },
    { "from": "sec_13f_holdings.cusip", "to": "am_esg_stewardship_proxy.cusip", "overlap": 1.00 }
  ],
  "columns": [
    { "col_name": "cik", "format_shape": "FIXED_DIGITS_10", "sample_values": ["0001067983"] },
    { "col_name": "cusip", "uniqueness": 0.99, "format_shape": "ALPHANUM_9", "sample_values": ["037833100"] },
    { "col_name": "stewardship_officer_email", "pii_tags": ["EMAIL"], "sample_values": ["<MASKED_PII>"] }
  ]
}
```

### Phase 2: Ontology Grounding, Clarification Hold & Committed Graph A

In Stage 2, `ground_columns` auto-binds `cusip -> fibo:CUSIP` at `0.96` (`rcpt_cusip_9821`), but `13f.cik` scores only `0.61` Filer vs. `0.34` Issuer alongside `0.00` value overlap with `master.cik`. Rather than guessing, `ontology-first-mate` pauses at `ask_domain_clarification`.

A human steward resolves the hold by separating `InstitutionalFiler` (`TIER_3_LOCAL_SCOPED`, `BKCC = SEC_13F`) from `Issuer` (`TIER_1_GLOBAL_STANDARD`, `BKCC = GLOBAL`), while `page-range-scout` binds `StewardshipEngagementCase` to the verbatim threshold quote `"carbon_intensity_tco2e_per_musd > 350.0"` (`canonical_text_sha256` verified):

```json
{
  "ontology_version": "1.0.0",
  "concepts": [
    {
      "concept_name": "InstitutionalFiler",
      "key_authority_tier": "TIER_3_LOCAL_SCOPED",
      "bkcc": "SEC_13F",
      "table_bindings": ["sec_13f_holdings.cik"]
    },
    {
      "concept_name": "Issuer",
      "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
      "bkcc": "GLOBAL",
      "table_bindings": ["sec_13f_holdings.cusip"]
    },
    {
      "concept_name": "StewardshipEngagementCase",
      "source_citations": ["am_stewardship_domain_notes.md#s1:carbon_intensity_tco2e_per_musd > 350.0"]
    }
  ],
  "relationships": [
    { "name": "SecurityHolding", "from": "InstitutionalFiler", "to": "Issuer", "target_link": "lnk_holding" }
  ]
}
```

### Phase 3: Five-Zone Vault Lineage & PII Quarantine (Z0 to Z4)

Once Graph A is locked, CEGAR synthesizes `VaultSchemaIR v2.0` across all five zones. Every column from `sec_13f_holdings` and `am_esg_stewardship_proxy` lands in its verified physical home:

[diagram:vault-lineage]

Tracing `HLD_BRK_001` (`AAPL`) and `HLD_BRK_005` (`CVX`) step by step shows how raw fields become hashed keys, immutable Satellites, and isolated PII tables:

| Attribute | Z0 · Bronze Raw Value | Z1 · Staging Alg A.5 Recipe | Z2 · Raw Vault Destination | Z3 / Z4 · Consumption Exposure |
| --- | --- | --- | --- | --- |
| `13f.cik` | `0001067983` (Berkshire) | `10:0001067983||7:SEC_13F` -> `filer_hk` | `hub_filer` (`TIER_3_LOCAL_SCOPED`) | Joined via `brg_filer_exposure` to `vw_holdings_current` |
| `cusip` | `037833100` (`AAPL`) / `166764100` (`CVX`) | `9:037833100||6:GLOBAL` -> `issuer_hk` | `hub_issuer` + `lnk_holding` | Merged across SEC 13F & ESG feeds |
| `shares`, `market_value_usd` | `300000000`, `69000000000` (`AAPL`) | `9:300000000||11:69000000000` -> `sat_hashdiff` | `sat_holding_position` (append-only) | `vw_holdings_current` metrics (`weight_pct`) |
| `carbon_intensity_tco2e_per_musd` | `400.22` (`CVX`, `HARD_BREACH`) | Bound to `ENG` rule threshold `> 350.0` | `hub_stewardship_case` | `bsat_holding_rules` breach flag |
| `stewardship_officer_email` | `<MASKED_PII>` | Passed off core Satellite hash | `sat_contact_pii` (quarantined by `DV-AP-009`) | Strictly excluded from Z3 & Z4 Mart views |

### Phase 4: In-Memory DuckDB Proof & Wave 1 Seal

Before any file exports, Gate `V6` compiles `Z0–Z4` SQL inside an ephemeral `:memory:` DuckDB sandbox, loads masked sample rows twice (`Run 1` -> `Run 2`), and seals Wave 1 under `LOCK-W001`:

```json
{
  "wave_id": "wave-1",
  "gate": "V6",
  "engine": "duckdb_memory_sandbox",
  "run1_rows": { "hub_filer": 1, "hub_issuer": 2, "lnk_holding": 2, "vw_holdings_current": 2 },
  "run2_delta_rows": 0,
  "sentinel_zero_keys_present": true,
  "ghost_rows_verified": true,
  "pii_rows_in_mart": 0,
  "sealed_lock": "LOCK-W001"
}
```

### Phase 5: Day-2 Wave 2 & Wave 3 Drift (EU LEI Crosswalk & Bi-Temporal NAV)

Months later, two new upstream feeds arrive: `wave2_eu_custody_lei_and_drift.parquet` (adding ISO 17442 EU `lei_code`, `isin`, `swift_bic`, and `custodian_fee_bps`) and `wave2_bitemporal_nav_restatements.csv` (restating Oct 20 accounting NAV).

```csv
# wave2_eu_custody_lei_and_drift.parquet (sample row)
custody_acct_id,lei_code,isin,swift_bic,settlement_ccy,custodian_fee_bps,effective_dts
EU-CUST-1000,54930010000000000010,DE0007000001,DEUTDEFFXXX,EUR,1.50,2026-11-01T00:00:00Z

# wave2_bitemporal_nav_restatements.csv (Oct 20 initial close vs. Nov 20 restatement)
fund_code,share_class,as_of_date,applied_dts,nav_per_share,aum_usd,restatement_reason
AM-CORE-EQ,INST_A,2026-10-20,2026-10-20T18:00:00Z,216.28,216280000.00,INITIAL_CLOSE
AM-CORE-EQ,INST_A,2026-10-20,2026-11-20T09:30:00Z,245.0,245000000.00,DIVIDEND_ACCRUAL_RESTATEMENT
```

Under `LOCK-W001`, Gate `V5` blocks in-place table edits cleanly (`DV-EVO-006`). Instead, `WaveMigrator` emits additive `+W002` and `+W003` tables (`sat_holding_ext_w2` at `epoch=2`, `sal_issuer_lei` bridging US CUSIPs to EU LEIs via `EVO-02`, and bi-temporal `sat_fund_nav` via `EVO-06`) so auditors can query both initial closes and restated balances at any point in time:

```sql
-- Bi-temporal NAV audit query over insert-only Z2 sat_fund_nav
SELECT as_of_date, applied_dts, nav_per_share, restatement_reason
FROM raw_vault.sat_fund_nav
WHERE fund_code = 'AM-CORE-EQ' AND as_of_date = DATE '2026-10-20'
ORDER BY applied_dts ASC;
-- Returns: 216.28 (INITIAL_CLOSE @ Oct 20) AND 245.00 (DIVIDEND_ACCRUAL_RESTATEMENT @ Nov 20)
```

## 8. Security, Privacy & Local-First Operations

Regulated financial, healthcare, and air-gapped environments cannot risk raw data leakage in agent contexts or noisy state corruption during modeling retries. Open-DV isolates five boundaries by default:

- **Fail-closed PII redaction.** Enforces `FR-INT-02` with nine local recognizers that scrub emails, phone numbers, SSNs, IBANs, and credentials to `<MASKED_PII>` before assembling any prompt. Visual OCR on scanned PDFs blocks (`UNREDACTED_SCAN_BLOCKED`) until explicitly unlocked via `approved_scan_pages`.
- **Archive and connector hardening.** Routes path and HTTP adapters through `_security_guards.py` and `_zip_xml_guard.py` for SSRF checks, workspace containment (`OPENDV_WORKSPACE_ROOTS`), zip-bomb caps, and XML External Entity (`XXE`) guards.
- **Separated durable and runtime SQLite WAL state.** Approved contracts (`Graph A`, `WaveRecord` locks, `CertifiedVaultIR`) reside in `.opendv/projects/<id>/project.sqlite`, while SSE `run_events`, active TTL leases, and verification receipts live separately in `.opendv/.runtime/runtime.sqlite` behind single-writer lease fencing (`409 PROJECT_JOB_ACTIVE`).
- **Loopback default and OS keyring.** Credentials sit outside project folders in `KeyringSecretStore` so `.opendv.zip` exports stay clean. The embedded server binds strictly to `127.0.0.1:8420`, refusing `0.0.0.0` without explicit `--allow-remote-unauthenticated` (`exit 40` otherwise).
- **Scoped MCP capabilities.** `opendv mcp serve` restricts exposed tools by profile (`project`, `state`, `parsing`, `all`) and capability tier (`read_only`, `agent_stage`, `steward_full`), rejecting out-of-scope mutations with `403 CAPABILITY_DENIED`.

## 9. Architectural Trade-Offs & Non-Goals

Every platform trades short-term convenience for long-term reliability. Open-DV accepts four deliberate constraints so downstream teams gain deterministic behavior:

| Design Choice | Alternative Rejected | Trade-Off Accepted | Guarantee Preserved |
| --- | --- | --- | --- |
| IR-first compilation (`VaultSchemaIR`) + AST emitters | Direct LLM-authored dbt Jinja or Snowflake DDL | New Vault patterns update both Pydantic schemas and `sql_compiler/` emitters. | Structural elimination of delimiter bugs, dialect drift, and `UPDATE`/`DROP` edits. |
| Companion `EXT` and `SAL` tables | In-place `ALTER TABLE ADD COLUMN` | Multi-wave Z3/Z4 views left-join companion `sat_*_ext_vN` and `sal_*` tables. | Preserves historical `SAT_HASH_DIFF` hashes and Iceberg `field_id` locks without backfills. |
| Ephemeral `:memory:` DuckDB probing | Dry-running retries on production cloud clusters | Local proofs cannot detect live warehouse RBAC errors pre-deployment. | Sub-second offline verification (`128 MB` cap) without exposing production credentials. |
| Dual SQLite WAL planes (`project.sqlite` + `runtime.sqlite`) | Mandatory Postgres + Redis server stack | Multi-writer web hosts serialize active jobs; team sync uses Git or `.opendv.zip`. | Zero-infra desktop startup (`uv run opendv serve`) and portable single-archive exports. |

### Explicit Non-Goals

Open-DV does not replace Spark or Trino query engines, Kafka CDC pipelines, BI dashboards, or free-form chat-to-SQL tools. Its single responsibility is compiling, mathematically proving, and safely evolving Data Vault 2.0 warehouse structures for your existing analytical engine.

## 10. Deployment Modes & Quick Start

Both workflows share the same verified Python engine without locking teams into a single runtime:

- **Stateless CLI and Agent Skills.** Install `open-dv-py` (`pip install open-dv-py` or `uv tool install open-dv-py`) or run from source via `uv run opendv`, invoke `opendv parse`, `opendv ontology`, `opendv model`, and `opendv storage compile`, and inspect or install bundled agent skills with `opendv skills list` / `opendv skills export`.
- **Managed Local Workbench.** Start the 4-Stage React Workbench (`127.0.0.1:8420`) with WAL project locking, live SSE tracing, `Budget Meter`, `Run Explorer`, offline `/guide?tab=intro|whitepaper|glossary` docs, and 11-target exports.

```bash
# Install PyPI distribution & launch local loopback Workbench (:8420)
uv tool install open-dv-py && opendv serve
# Or run from source checkout
uv sync && uv run opendv serve

# Inspect harness readiness, bundled skills & CLI subcommands
uv run opendv --help
uv run opendv --json doctor
uv run opendv skills list

# Expose scoped stdio MCP tools for external agent harnesses
uv run opendv mcp serve --profile all --capability steward_full
```

For full command schemas and wire specs, visit the [GitHub Repository](https://github.com/nogoo9/open-dv), [Unified V2 CLI Reference (docs/16)](https://github.com/nogoo9/open-dv/blob/main/docs/16-cli-reference.md), [Clean-Sheet V2 Architecture](https://github.com/nogoo9/open-dv/blob/main/docs/designs/v2-clean-sheet-architecture.md), and [9-Scenario Discovery & Evolution Matrix (docs/29)](https://github.com/nogoo9/open-dv/blob/main/docs/29-discovery-grounding-and-evolution-scenarios.md).
