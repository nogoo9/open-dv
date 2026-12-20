# Open-DV Technical Whitepaper

Open-DV V2 pairs bounded AI agents with deterministic compilers and an in-memory proof sandbox so enterprises can build, score, and evolve audit-proof Data Vault 2.0 warehouses across 11 targets without letting an LLM author unchecked production SQL.

> Architecture Specification · Version 2.4.0 · Apache-2.0 License · Audience: Chief Data Officers, CTOs, Risk & Compliance Leaders, Data Platform Architects, and Analytics Engineers

## Executive Summary

Enterprise data leaders face a sharp operational paradox: AI coding assistants promise week-long warehouse builds in hours, yet letting a probabilistic language model write unchecked database code creates severe audit, privacy, and re-engineering risk. In production analytics, AI mistakes rarely look like obvious syntax errors. Instead, they show up as silent join corruption when two feeds reuse a generic column name, quiet drops of newly added vendor attributes, regulated customer emails leaking into reporting views, or in-place `UPDATE` statements that erase historical financial balances.

Open-DV resolves this paradox with a strict separation of duties: **AI agents propose structured blueprints, deterministic math proves every structural and privacy rule, and human stewards govern business ambiguity.** Agents inspect only privacy-redacted local metadata to draft declarative warehouse designs. Deterministic Python checks then validate key isolation, privacy quarantine, future evolution safety, and a **6-Pillar Model Quality Score**, before proving SQL execution twice inside an isolated in-memory DuckDB sandbox. Only after a model clears every gate does a pure template compiler emit production schema definitions (`DDL`), dbt models, or Apache Iceberg tables.

### Business Outcomes for Technology & Risk Leaders

| Executive Concern | Traditional Prompt-to-SQL or Manual ETL | Open-DV V2 Guarantee |
| :--- | :--- | :--- |
| AI Hallucination Liability | Language models write raw DDL and row-mutation SQL (`DML`); subtle join or hash bugs ship unnoticed. | Zero unverified LLM SQL: agents draft declarative JSON blueprints while pure **Abstract Syntax Tree** (`AST`) compilers emit SQL. |
| Regulatory & Audit Defensibility | In-place updates overwrite balances; compliance rules remain disconnected in static PDFs. | Insert-only audit history with bi-temporal tracking and byte-verified PDF quote lineage. |
| Customer Privacy & GDPR Readiness | Sample rows or contact fields leak inside cloud prompts and shared staging tables. | Local pre-masking of **Personally Identifiable Information** (`PII`) prior to every prompt plus isolated privacy tables for selective erasure. |
| Future Schema & Re-Keying Lock-In | New regional identifiers or feed changes trigger costly table rewrites and outages. | Thirteen Lock-In Checks and sealed releases enforce non-breaking additive evolution. |
| Warehouse & Vendor Lock-In | Modeling logic must be hand-ported across Snowflake, Databricks, BigQuery, or dbt. | One verified intermediate blueprint compiles identically across 11 analytical targets. |

### Reader Guide by Role

- **Executives, CDOs & Compliance Officers (5-minute read):** Read this **Executive Summary**, **Why Naive Data Modeling Breaks**, the **Executive Takeaway** box at the start of Sections 1–6, and **Sections 8–9** (Security, Trade-Offs, and 90-Day Rollout).
- **Enterprise & Data Platform Architects:** Read **Sections 1–6** for Three-Graph Separation, source-scoped Key Authority (**Business Key Collision Codes**, `BKCC`), **Counterexample-Guided Abstraction Refinement** (`CEGAR`), **13 Lock-In Constraints**, **6-Pillar Model Quality Scoring**, and **Horizon V8 Foresight**.
- **Staff & Analytics Engineers:** Inspect the worked JSON and SQL receipts in **Section 7** (3-Wave Asset Management Case Study) and deployment workflows in **Section 10**.

| Lifecycle Responsibility | Proposed by Bounded AI Agents | Certified by Deterministic Python & DuckDB |
| :--- | :--- | :--- |
| Domain Discovery | Cluster wide tables, locate relevant policy clauses in PDFs, draft test questions, and propose additive business concepts. | Deterministic key discovery, join containment checks, 6 industry domain rulesets, 5 pinned reference vocabularies, and statistical confidence bounds. |
| Ambiguity Resolution | Flag low-confidence mappings or colliding business keys and pause without guessing. | Risk-weighted active learning and human-steward checkpoints locked before any SQL is generated. |
| Vault Design | Draft intermediate blueprints covering core entities (**Hubs**), relationships (**Links**), and history (**Satellites**). | Automatic cleanup rules, structural firewalls, non-waivable privacy separation, blind multi-critic review, and 100% column accountability. |
| Quality & Lock-In Scoring | Test candidate automated fixes in memory and draft optional plain-English release briefings. | **13 Lock-In Constraints** ranked by blast radius, **6-Pillar Model Quality Score** (`A–F`), non-fakeable release blocker caps, and anchored **Horizon V8** checks. |
| Execution & Day-2 Evolution | Plan additive companion extensions and identifier crosswalks for newly arriving feeds. | Ephemeral in-memory DuckDB double-execution proofs (`delta = 0`), referential checks, business-question SQL proofs, and sealed **Wave Locks**. |

## Why Naive Data Modeling Breaks

**Executive Takeaway:** Warehouses rarely fail on launch day; they fail six months later when an acquisition, European data feed, or regulatory restatement collides with brittle Day-1 design shortcuts. Manual Data Vault 2.0 prevents those failures by isolating immutable identities (**Hubs**), relationships (**Links**), and append-only history (**Satellites**), yet hand-built modeling takes months—while unguarded AI-generated SQL falls into five predictable failure modes.

### Five Failure Modes in Multi-Source Warehousing

- **Silent key collisions across files.** Independent feeds often reuse generic column names such as `cik` or `id`. In SEC filings, `sec_13f_holdings.cik` identifies the asset manager (`0001067983`, Berkshire Hathaway), whereas `sec_security_master.cik` identifies the corporate issuer (`0000320193`, Apple Inc.). Their actual value overlap is `0.00`, yet name-based AI joins merge unrelated companies into corrupted records.
- **Source-driven entity sprawl.** Prompted directly from CSV headers without an agreed enterprise vocabulary, code generators mirror operational tables one-to-one (`hub_sap_customer` beside `hub_sfdc_customer`), rebuilding data silos inside the warehouse.
- **Hash key delimiters and null drift.** Joining multi-column keys with raw separators (`col1 || '||' || col2`) fails if text values contain separator characters. Meanwhile, `CONCAT_WS` silently drops null columns, and database engines treat empty strings differently.
- **Silent column drops and privacy leaks.** Newly added vendor fields vanish quietly in hand-written views, or sensitive fields such as personal email addresses leak directly into BI reporting tables.
- **Destructive updates and backfill storms.** Running `UPDATE` overwrites financial history—erasing an October 20 close fund price of `$216.28` when a November 20 restatement reports `$245.00`. Adding columns directly to historical Satellites also invalidates change-detection hashes and forces expensive full-table reloads.

### How Open-DV Compares

| Capability | Manual Data Vault 2.0 or dbt | Traditional Star / Kimball ETL | Unguarded Prompt-to-SQL | Open-DV V2 (v2.4.0) |
| :--- | :--- | :--- | :--- | :--- |
| Multi-Source Semantics | Months of workshops; drifts from real files. | Conformed dimensions fracture on new feeds. | Guesses silently on colliding column names. | Explicit business graph, human holds, and key scopes. |
| Policy Document Lineage | Detached wiki or PDF rules outside code. | Untracked outside the warehouse build. | Invents policy quotes or leaks sensitive text. | Byte-verified PDF quote hashes pinned to concepts. |
| Cross-Dialect Portability | Hand-ported SQL per cloud platform. | Coupled to warehouse-specific procedures. | Unchecked dialect drift across engines. | Single verified blueprint lowered cleanly to 11 targets. |
| Day-2 Evolution | Manual regression testing before changes. | Table locks and destructive Type-2 rewrites. | Overwrites earlier tables or breaks prior hashes. | Sealed waves, additive extensions, and 13 lock-in checks. |

Every Open-DV project moves through four transparent stages shared identically across the local web Workbench (`:8420`), the `119`-subcommand CLI (`opendv`), and the Model Context Protocol (`MCP`) server (`opendv mcp serve`):

[diagram:workflow-4stage]

*Figure 1: Every Open-DV project advances sequentially from local privacy-safe profiling and human-steward agreement through deterministic SQL proving, quality scoring, and sealed multi-target export.*

## 1. Three-Graph Separation & 5-Layer Downward DAG

**Executive Takeaway:** Mixing business definitions, raw customer rows, and database SQL inside one AI prompt makes errors impossible to inspect or contain. Open-DV separates **Agreed Business Meaning** (`Graph A`), **Local Physical Evidence** (`Graph B`), and **Database Blueprints** (`Graph C`) behind strict cryptographic boundaries so regulated rows never enter cloud prompts and AI never touches production SQL.

### Graph A: The Business Ontology (Agreed Meaning Before Code)

`GraphAOntology` serves as the human-approved business contract. It records canonical business concepts, relationships, allowed code lists (**closed Enumerations**), **Key Authority Tiers**, verbatim policy PDF citations, and business test criteria (`CompetencyQuestionSpec`). It contains zero SQL dialects, physical table names, or hashing recipes.

Every change to `Graph A` flows through **36 typed schema operations** (`OntologyDelta`: `16` additive agent operations, `19` steward-only overrides, and `1` server-side rescoring action). Optimistic concurrency via Compare-And-Swap (**CAS**, checking `base_sha256` against canonical **RFC 8785 JSON Canonicalization Scheme** (`JCS`) digests) prevents concurrent overwrites:

```json
[
  {
    "op_type": "AddConcept",
    "concept_uri": "urn:opendv:concept:InstitutionalFiler",
    "concept_name": "InstitutionalFiler",
    "key_authority_tier": "TIER_3_LOCAL_SCOPED",
    "bkcc_default": "SEC_13F"
  },
  {
    "op_type": "AddExternalMapping",
    "concept_uri": "urn:opendv:concept:Issuer",
    "mapping": {
      "standard_uri": "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/FinancialInstruments/CUSIP",
      "reference_pack_id": "fibo-core",
      "reference_pack_sha256": "pinned-fibo-core-jcs-sha256",
      "mapping_type": "skos:exactMatch",
      "confidence": 0.96,
      "grounding_receipt_id": "rcpt_cusip_9821"
    }
  },
  {
    "op_type": "AddSourceCitation",
    "concept_uri": "urn:opendv:concept:StewardshipEngagementCase",
    "citation": {
      "doc_id": "am_stewardship_domain_notes.md",
      "page_number": 1,
      "verbatim_quote": "carbon_intensity_tco2e_per_musd > 350.0"
    }
  }
]
```

### Graph B: Local Physical Profiles & Document Maps (Privacy-First Evidence)

Graph B computes deterministic statistics strictly inside local memory so raw customer files never cross into external AI prompts. Crucially, Open-DV executes **29 structural format and check-digit validators** (CUSIP, ISIN, LEI, IBAN, NPI, ICD-10, GTIN, E.164, and others) *before* masking sample strings into `<MASKED_PII>` or salted `<PII:16hex>` tokens—preserving mathematical proof of identifier format without exposing sensitive values.

- **Multi-format profiling** (`src/opendv/sources/`): Connects read-only to `sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, and Databricks Unity Catalog (`databricks_uc`), computing null rates, uniqueness, format patterns, and up to five scrubbed samples across nine local PII recognizers.
- **Empirical key and join discovery** (`FastRFD` & salted `AIND`): **Relaxed Functional Dependency** (`FastRFD`) discovery identifies single and compound business keys (`g3 <= 0.02` over `<= 2,000` sampled rows) with zero LLM calls, while salted **HMAC-SHA256 Approximate Inclusion Dependency** (`AIND`) checks measure single and composite (`arity 2..4`) foreign-key overlaps after ignoring placeholder sentinels (`-1`, `-2`, `'N/A'`, `'UNKNOWN'`).
- **Enterprise catalog and query-log mining:** Ingests offline SAP Data Dictionary tables (`DD02T`, `DD03L`, `DD03M`, `DD04T`, `DD07T`, `DD08L`, `DD05S`), relational database comment sidecars, and `sqlglot` AST equi-join hints from SQL query logs with literal PII scrubbing.
- **Sandboxed document parsing** (`src/opendv/parsing/`): Extracts `.pdf`, `.docx`, `.md`, and `.txt` locally via `liteparse`, `python-docx`, and `Pillow` inside zip-bomb and XML entity guards, pinning SHA-256 page digests and blocking scanned PDFs (`UNREDACTED_SCAN_BLOCKED`) until explicit human OCR approval.

```json
{
  "table_name": "sec_13f_holdings",
  "columns": [
    { "col_name": "cik", "format_shape": "FIXED_DIGITS_10", "sample_values": ["0001067983"] },
    { "col_name": "cusip", "format_shape": "ALPHANUM_9", "sample_values": ["037833100"] },
    { "col_name": "holding_id", "format_shape": "PREFIX_ALPHANUM", "sample_values": ["HLD_BRK_001"] }
  ],
  "pk_containment_overlaps": [
    { "from": "13f.cik", "to": "master.cik", "overlap": 0.00 }
  ]
}
```

### Graph C: Storage-Neutral Vault Plan

`VaultSchemaIR v2.0` (`Graph C`) serves as the engine-neutral **Intermediate Representation** (`IR`) joining human-approved business concepts (`Graph A`) and empirical data profiles (`Graph B`). Across the five warehouse zones (`Z0` raw landing through `Z4` BI marts), agents propose draft blueprints (`DraftVaultIR`, or cluster-sharded `DraftShardIR` bundles on large schemas). Deterministic fixpoint cleanup rules, static verification gates, Lock-In and Quality analyzers, and in-memory DuckDB proofs then certify the blueprint into `CertifiedVaultIR` with `100%` column accountability and monotonic Apache Iceberg `field_id` assignments.

### Five-Layer Acyclic Python Architecture

Every backend module under `src/opendv/` obeys a strict downward **Directed Acyclic Graph** (`DAG`) verified continuously in CI (`tests/architecture/test_import_contracts.py`). Higher orchestration layers and external transports can never bypass core verification or database locking:

[diagram:five-layer-dag]

*Figure 2: Strict five-layer downward dependency rules prevent AI orchestration, CLI commands, or API endpoints from bypassing core validation, locking, and compilation engines.*

| Layer | Packages | Architectural Responsibility & Boundary |
| :--- | :--- | :--- |
| Layer 1 · Contracts | `models/` | Strict Pydantic v2 **Data Transfer Objects** (`DTO`s: `GraphAOntology`, `VaultSchemaIR v2.0`, `DomainPack`, `EvolutionLockSpec`, `ConstraintReport`, `ModelScoreReport`), RFC 8785 JCS hashing, archive guards, `36` `ErrorCode`s, and `8` `CliExitCode`s. Zero upward imports. |
| Layer 2 · Pure Engines | `project/`, `grounding/`, `sources/`, `parsing/`, `constraints/`, `scoring/`, `verifier/`, `storage/` | Split SQLite **Write-Ahead Log** (`WAL`) stores, `5` bundled JCS packs, `HybridRecallIndex`, Split Conformal calibration, `FastRFD`/`AIND`, SAP DDIC & query-log miner, **13 Lock-In Constraints** (`CON-*`), **6-Pillar Scoring**, `L1`, `V1–V6b` + `V1b`, AST emitters, `EVAL-AST-01`, and DuckDB prover. |
| Layer 3 · AI Orchestration | `agents/`, `modeling/` | Harness adapters (`agy`, `claude-cli`, `claude`, `gemini`), `Budget Meter`, read-only scouts, 3-Loop **CEGAR**, cluster sharding, `PatchSimulator`, blind **Multi-Model Adversarial Debate** (`M-MAD`), `V8` Horizon Critic, and `8` bundled skills. |
| Layer 4 · Workflow Facade | `service/` | `OpenDVService` and lightweight `VaultAnalysisService`, CAS concurrency, active learning, document Checks 1–6, `FreshnessEnvelope`, `.opendv.zip` v2 bundles, OS keyring secrets, opt-in Pre-Seal Brief, and **Server-Sent Event** (`SSE`) progress streams. |
| Layer 5 · Thin Transports | `api/`, `cli/` | Loopback FastAPI + SSE server (`:8420`), `119`-subcommand `opendv` CLI across `17` top-level entries (`cli-spec.json`), and scoped `stdio` MCP (`opendv mcp serve`, `53` tools). |

## 2. Three-Tier Key Authority & BKCC Resolution

**Executive Takeaway:** A standalone AI confidence score of `0.84` cannot tell an auditor whether `cik` denotes a fund manager or a public issuer, or whether multiple signals agree. Open-DV replaces silent guesswork with **Key Authority Tiers**, **Business Key Collision Codes** (`BKCC`)—explicit source-system namespace tags baked into hash keys so identically formatted IDs never collide—and calibrated human pauses whenever uncertainty affects join keys.

### Key Governance Tiers

| Authority Tier | Target Identifiers | Canonical `BKCC` | Cross-Source Merging Behavior |
| :--- | :--- | :--- | :--- |
| `TIER_1_GLOBAL_STANDARD` | Universal identifiers such as CUSIP, ISIN, LEI, or ISO codes. | Shared literal `6:GLOBAL`. | Independent feeds merge automatically into one canonical entity such as `hub_issuer`. |
| `TIER_2_ENTERPRISE_SOR` | Enterprise master IDs or central system-of-record keys. | Source-system column or SOR tag. | Feeds sharing authority merge cleanly; external IDs attach safely via Same-As Links (`sal_*`). |
| `TIER_3_LOCAL_SCOPED` | Application-local keys or role-scoped filing IDs (`sec_13f.cik`). | Per-source namespace literal such as `7:SEC_13F`. | Keeps colliding numeric IDs strictly separated across sources despite identical formatting. |

### Cross-Domain Packs, Calibrated Recall & Document Firewalls

Open-DV operates across finance, healthcare, manufacturing, telecom, SAP ERP, and cold-start enterprise domains via `src/opendv/grounding/`:

- **Six pluggable DomainPacks and 29 format validators:** Registers `common`, `finance`, `healthcare`, `manufacturing`, `telecom`, and `erp_sap`, supplying `29` pure-stdlib check-digit and pattern validators (`iso_17442_lei`, `iso_6166_isin`, `cusip`, `iban`, `npi`, `icd10`, `loinc`, `gtin`, `gln`, `e164`, `imei`, `sap_dats`), paired unit/currency rules, and acronym disambiguation guards.
- **Five pinned JCS reference packs:** Build-time `scripts/vendor_pack.py` compiles `OWL/RDFS`, `SKOS`, and `LinkML` standards into pinned RFC 8785 JCS packs checked against `schemas/v2/baseline-digests.json`: `fibo-core` (`FIBO` `master_2026Q3`: `2,240` classes, `767` properties, `942` individuals), `fhir-omop-core` (`FHIR R4 + OMOP CDM v5.4`), `isa95-gs1-core` (`ISA-95 + GS1 EPCIS`), `tmf-sid-core` (`TM Forum SID`), and `schemaorg-b2b` (`Schema.org B2B`).
- **Custom enterprise glossaries and cold-start mode:** `GlossaryKnowledgeSource` validates custom YAML or Excel vocabularies (`<= 8 MiB`) with `8`-hop cycle checks and `validator_id` verification. In unmapped `arbitrary` cold-start mode, initial structural discovery (**Phase A**) quarantines ungrounded drafts (`0` verified receipts) until a steward approves `v0001`.
- **Five-channel calibrated matching and active learning:** `HybridRecallIndex` merges BM25 lexical search, character `3/4`-gram cosine similarity (`RRF_RANK_CONSTANT = 60`), and optional embeddings across five calibrated signals competing against an explicit no-match null hypothesis. Auto-binding requires `point >= 0.65`, `lower >= 0.45` (`90%` credible bound), and `p_null < 0.25`; tied Split Conformal candidate sets pause for steward sign-off prioritized by structural blast radius (`3.0x` PK, `2.0x` FK, `1.0x` descriptive attribute).
- **Bounded document grounding, Checks 1–6 & CQ2Onto:** Targeted `"document_scan"` retrieval queries policy PDFs on unresolved table blind spots (`wide_table`, `fk_less_table`, `competing_bks`) in `<= 48 KiB` packets, strips conversational speaker headers while retaining business thresholds, runs six deterministic contradiction checks (including non-waivable `PII_DISMISSAL` and `RELATIONSHIP_CONTAINMENT_MISMATCH`), and enforces **Competency-Question Ontology coverage** (`CQ2Onto`, `ONT-AP-006`).
- **Proactive external identifier promotion** (`CON-HUB-002`): Discovery scouts flag co-located non-PK universal identifiers (`LEI`, `ISIN`, `CUSIP`, `IBAN`, `SKU`) beside internal keys and raise a hold prompt so stewards confirm canonical Hub promotion before modeling begins.

[diagram:ontology-grounding]

*Figure 3: Column grounding balances empirical value overlap, pinned domain vocabularies, and policy citations—pausing for human confirmation whenever key meanings collide.*

### Algorithm A.5 Cryptographic Key Framing & Nested Struct Normalization

**Algorithm A.5** prevents delimiter concatenation bugs (`a || b`) and database `NULL` mismatches by framing every normalized key token as `<utf8_octet_len>:<upper_trimmed_val>`, **prepending the BKCC tag first**, joining tokens with `'||'`, mapping nulls to `'-1:^^'` and invalid errors to `'-2:^^'`, and hashing with `UNHEX(SHA256(...))`. Nested `StructType`, `ArrayType`, and `MapType` payloads normalize recursively using canonical RFC 8785 JCS UTF-8 JSON across all 11 targets:

```sql
-- DuckDB Algorithm A.5 Hub key & zero/error sentinels (BKCC-first framing)
SELECT
  '7:SEC_13F||' || COALESCE(
    CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(cik)), ''))) AS VARCHAR)
      || ':' || NULLIF(UPPER(TRIM(cik)), ''),
    '-1:^^'
  ) AS filer_prehash_key,
  UNHEX(SHA256(
    '7:SEC_13F||' || COALESCE(
      CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(cik)), ''))) AS VARCHAR)
        || ':' || NULLIF(UPPER(TRIM(cik)), ''),
      '-1:^^'
    )
  )) AS filer_hk,
  UNHEX(SHA256(
    '6:GLOBAL||' || COALESCE(
      CAST(OCTET_LENGTH(ENCODE(NULLIF(UPPER(TRIM(cusip)), ''))) AS VARCHAR)
        || ':' || NULLIF(UPPER(TRIM(cusip)), ''),
      '-1:^^'
    )
  )) AS issuer_hk,
  UNHEX(REPEAT('00', 32)) AS zero_unknown_hk,
  UNHEX(REPEAT('ff', 32)) AS error_sentinel_hk
FROM staging.stg_sec_13f_holdings;
```

Every Hub seeds sentinel rows for **Zero Unknown** (`0x00...00` for missing optional joins) and **Zero Error** (`0xff...ff` for rejected source keys), paired with `1900-01-01T00:00:00Z` **Ghost Rows** in Satellites so time-series joins never drop orphaned keys or produce null-join gaps.

## 3. 3-Loop CEGAR Synthesis & Verification Stack

**Executive Takeaway:** Rather than spending expensive AI tokens lecturing a language model over mechanical database invariants—or letting an AI grade its own work—Open-DV uses **Counterexample-Guided Abstraction Refinement** (`CEGAR`): deterministic Python fixpoint rules clean up designs in milliseconds, static checks guarantee 100% column and privacy accounting, blind multi-model reviewers audit semantics, and an in-memory DuckDB engine executes the compiled SQL twice before release.

### Context Isolation, Zero-Token Survey & Three Proof Loops

- **Zero-PII synthesis & structural survey** (`S6-02`): Stage `S6-01` (pre-prompt sanitization) tokenizes identifiers to `<PII:16hex>`, enforces a `40,000`-token context limit (automatically sharding above `40` tables or `150` columns into 1-hop Hub clusters), and overwrites any AI-submitted waiver field (`actor="agent"`, `reviewed_by_v7=False`) so agents cannot forge steward approvals. Stage `S6-02` runs a deterministic zero-token survey (across structural patterns `P1–P4`: survivorship, bridge paths, link volatility, and lookup vs. Satellite choices) before calling any LLM.
- **Loop 1 — Draft & Merge:** `@ship-vault` (`allowed_tools: []`) emits declarative `DraftVaultIR` JSON (`L0` LLM drafting prompt widens unlocked non-provenance numerics to `INT64`/`DECIMAL(18+, scale)` by default) alongside optional uncommitted `PENDING_STEWARD` suggestions.
- **Loop 2 — Fixpoint Codemods & Symbolic Firewall** (`L1`): `run_l1_codemods` (`max_passes = 3`, halting when JCS digests stabilize) executes deterministically in order: `Alg A.9a` (Wave-2 extension routing to `sat_*_ext_v2`) -> `Alg A.4` (explicit `BKCC` bindings and splitting sparse `< 95%` non-null FKs) -> `Alg A.2` (demoting `<= 20`-value lookup codes to `ref_*`) -> `Alg A.3` (**Effectivity Satellites** `esat_*` when link churn `> 0.05` plus `auto_sal_esat=True` attaching `esat_sal_*` history on `sal_*` Same-As Links) -> `Alg A.1` (mandatory `sat_kind="PII"` isolation and splitting high-velocity feeds `>= 50 MiB/day`). Static gates `V1–V6b` + `Gate V1b` + `EVAL-AST-01` verify topology and `100%` column triage in milliseconds. (`widen_narrow_numerics=False` keeps `L1` integer widening opt-in.)
- **Loop 3 — Dynamic In-Memory DuckDB Prover & Lexicographic Energy:** Gate `V6` executes Zones `Z0–Z4` inside an isolated `:memory:` DuckDB sandbox (`1 GB` RAM, `threads=2`, external access disabled, configuration locked, `30.0s` cap, micro-batched `<= 200` tables/batch), running real sample rows twice (`Run 1` then `Run 2`) and requiring `delta = 0` duplicates and `0` PII rows in `Z3`/`Z4`. Synthesis minimizes lexicographic error energy `E = 100 * fail(V1..V6) + 10 * fail(V6b) + max(0, floor_V7 - score_V7)`, guaranteeing AI critics never run until all deterministic proofs pass (`k_max = 4`, `v7_floor = 90` in `balanced`; `k_max = 6`, `v7_floor = 95` in `strict`).

[diagram:cegar-3loop]

*Figure 4: Three closed verification loops ensure deterministic cleanup, static rule enforcement, double-run DuckDB proof, and blind semantic review converge before release.*

### Verification Gate Matrix

| Gate | Core Modules (`src/opendv/`) | Deterministic Checks & Guarantees |
| :--- | :--- | :--- |
| `L1` | `verifier/l1_codemods.py`, `_l1_z3_builders.py` | 3-pass fixpoint cascade, `Alg A.5` & `-1`/`-2` sentinels, `esat_sal_*` crosswalks, **Point-in-Time** (`pit_*` / `pit_lnk_*`) builders, `Alg A.9a` (`DV-EVO-007`), and `UNRESOLVED` stamps. |
| `V1 / V1b` | `verifier/v1_structure.py`, `_v1b_ontology_alignment.py` | Bipartite Hub-Link-Hub closure, `DV-COL-001` column triage, Bridge/Link-PIT `DV-STR-016`, survivorship `DV-STR-017`, and Forward Alignment `Gate V1b` (`DV-STR-018..023`, including non-waivable `DV-STR-021` PII separation). |
| `V2` | `verifier/v2_5_gates.py` | `HUB_HK`, `LINK_HK`, and `SAT_HASH_DIFF` completeness, `BKCC` bindings, and approved concept alignment. |
| `V3` | `verifier/_v2_v3_checks.py` | `INV-05` (zero descriptive attributes on Hubs), append-only Raw Satellites, role uniqueness, and Ghost rows. |
| `V4` | `verifier/_v4_unstructured.py` | Verbatim SHA-256 PDF citation digests, `approved_scan_pages` OCR approval, raw document zone (`U1`) blob isolation, and `steward_gate_status = 'APPROVED'` DML guards. |
| `V5` | `verifier/_v5_evolution.py`, `_v5_lock_specs.py` | `DV-EVO-001..004, 006..008`, `LockedHubGrainSpec`/`LockedLinkGrainSpec`/`LockedSatelliteSpec`, Iceberg **High-Water Mark** (`HWM`) `field_id`s, and engine identifier limits (`postgres` 63 B, `redshift` 127 B, `sqlserver_fabric` 128 B). |
| `V6` | `storage/prover/duckdb_prover.py` & peers | `DV-DYN-001..015`, cross-keyspace seeding, `>5,000`-row salted key referential integrity, bitemporal probes (`DV-DYN-008`/`015`), dirty-Bronze parity, **Multi-Active Satellite** (`MAS`) **Child Dependent Key** (`CDK`) hints, **Competency-Question SQL** (`CQ2SQL`), `EVAL-AST-01`, **Metamorphic Relations** (`MR-1..MR-3`), and `DV-AP-011` merged into `v6b_all`. |
| `V6b` | `verifier/_v6b_vault_ap.py`, `_cq_ontology_coverage.py` | `ONT-AP-001..006` (`CQ2Onto`) + `DV-AP-001..012` (`DV-AP-007` Transactional Link immutability, `DV-AP-009` PII separation, `DV-AP-012` `pit_*` index guard). |
| `V7 / V8` | `modeling/critics.py`, `_mmad_critics.py`, `horizon.py` | Blind **Multi-Model Adversarial Debate** (`M-MAD`) 5-axis panel (`MMAD_MIN_AXIS_FLOOR = 70`, `MMAD_PRIVACY_AXIS_FLOOR = 85`, breach cap `84`), `0%` anti-pattern waiver firewall, Hub clustering (`<= 75` owned), and anchored `V8` Horizon Critic. |

### The 15 Non-Negotiable Architecture Invariants

Every change to `open-dv` satisfies fifteen continuous CI invariants covering: **Vault correctness** (`1` zero unverified LLM SQL, `2` `100%` column accountability, `3` Algorithm A.5 keys with `BKCC` and `-1`/`-2` sentinels, `4` insert-only Raw Vault `INV-01..06`, `5` additive Day-2 evolution), **Provenance & privacy** (`6` span-grounded quotes, `7` fail-closed PII masking, `13` guarded read-only ingestion adapters), and **Architecture & parity** (`8` canonical JSON determinism, `9` schema-generated contracts, `10` strict 5-layer DAG, `11` typed `ProblemDetails` across `36` `ErrorCode`s, `12` `119`-command `opendv` CLI, `14` fenced WAL locks, and `15` cross-document component parity).

## 4. Day-2 Wave Evolution & EVO-01..08 Guarantees

**Executive Takeaway:** Most schema tools treat every database deployment like a blank slate. Open-DV treats a certified release as a **sealed contractual baseline** (`LOCK-W001`): historical business keys and change-hash definitions cannot be quietly rewritten or dropped. When new feeds or restatements arrive months later, Open-DV automatically opens **Wave N+1** and emits strictly additive tables (`CREATE TABLE` plus companion **Extension Satellites** `sat_*_ext` and **Same-As Links** `sal_*`) so existing analytics keep running without interruption.

### Wave Lifecycle State Machine & EvolutionLockSpec

- **OPEN** (`wave-1`): Active modeling wave for attaching data sources, locking business definitions in `Graph A`, and proving candidate blueprints.
- **CERTIFIED:** `VaultSchemaIR v2.0` has passed `L1`, `V1–V6b`, in-memory DuckDB `V6` double-run proofs, and any steward-approved waivers.
- **SEALED** (`LOCK-W001`): `opendv project wave seal` freezes business keys, Hub/Link grains, `SAT_HASH_DIFF` attribute sets, Satellite epoch numbers, source column type floors, and Apache Iceberg `field_id` watermarks. Any destructive change is blocked (`DV-EVO-002`).
- **Auto-Open Wave N+1:** Attaching new feeds or revising `Graph A` automatically opens `wave-{N+1}` inheriting `LOCK-W001`, generating additive `+W002` migrations (`0` `DROP`, `0` destructive `ALTER`) while verifying `FreshnessEnvelope` (`FRESH` / `STALE`) across ontology, source profiles, glossaries, preferences, and settings.

[diagram:day2-evolution]

*Figure 5: Sealed waves freeze Wave 1 production keys and route Wave 2 extensions into non-breaking companion Satellites and Same-As Links.*

### The Eight Structural Evolution Guarantees (`EVO-01..08`)

| Guarantee | Day-2 Business Event | Deterministic Mechanism |
| :--- | :--- | :--- |
| `EVO-01` | Additional non-breaking columns arrive on an existing feed. | Routes new attributes into a companion Satellite without altering locked Hubs. |
| `EVO-02` | Acquisitions or EU feeds introduce new IDs (e.g., LEI beside CUSIP). | Bridges Hubs via Same-As Links (`sal_issuer_lei` + `esat_sal_*`) while leaving prior feeds untouched. |
| `EVO-03` | Descriptive fields change or historical balances are restated. | Appends history in insert-only Satellites (`sat_*`, `mas_*`, `esat_*`) with `applied_dts` bi-temporal tracking and lossless widening (`DV-EVO-007`). |
| `EVO-04` | Net-new business domains arrive (e.g., Wave 2 **Environmental, Social & Governance** (`ESG`) stewardship). | Appends new Hubs and Links beside sealed entities with zero regression to existing marts. |
| `EVO-05` | Regulated customer attributes require selective erasure or **Role-Based Access Control** (`RBAC`). | Isolates PII in dedicated `sat_*_pii` tables for independent access control and GDPR crypto-shredding. |
| `EVO-06` | Extra attributes widen a sealed Satellite (`sub_advisor_code`). | Blocks in-place mutation (`DV-EVO-006`) and creates companion extension Satellite `sat_*_ext_w2` at `epoch=2`. |
| `EVO-07` | BI analysts need faster historical multi-Satellite joins. | Rebuilds Zone-3 **Point-in-Time** (`pit_*`, `pit_lnk_*`) indexes anchored cleanly on Ghost rows (`1900-01-01`). |
| `EVO-08` | Analytical views evolve across SQL warehouses and Iceberg tables. | Refreshes Zone-4 mart views (`vw_*`) additively without rewriting Zone-2 tables or regressing `field_id`s. |

## 5. 10k-Table Scale, :memory: Sample-Row Proof & 11 Targets

**Executive Takeaway:** Real enterprise estates span thousands of tables—too large to fit inside any AI context window or browser diagram at once. Open-DV scales from a single spreadsheet to `5,000` tables per domain (`100,000+` federated across Git Conformance Packs) by organizing every warehouse into five standard zones, paginating UI slices under `150 KB`, sharding synthesis into 1-hop Hub clusters, and compiling one certified blueprint identically across **11 database, dbt, and open-table targets**.

[diagram:zones-z0-z4]

*Figure 6: Five clean warehouse zones separate raw ingestion, key hashing, insert-only history, derived business logic, and BI consumption views.*

### Five-Zone Warehouse Topology & Declarative Business Vault

| Zone | Physical Objects | Architectural & Governance Role |
| :--- | :--- | :--- |
| `Z0` · Bronze & Ref | `brz_*`, `ref_*` | Immutable source mirrors plus small lookup reference tables (`ref_investment_discretion`). |
| `Z1` · Staging | `staging.stg_*` views | Normalizes text, unnests nested structs/arrays safely (`LateralUnnestSpec`), binds `BKCC` and `-1`/`-2` sentinels, and computes Algorithm A.5 keys. |
| `Z2` · Raw Vault | `hub_*`, `lnk_*`, `t_lnk_*`, `sal_*`, `hal_*`, `sat_*`, `mas_*`, `esat_*`, `sat_*_pii` | Append-only system of record supporting standard/transactional Links (`t_lnk_*`), hierarchical links (`hal_*` for **Bill of Materials** `BOM`), multi-active/effectivity Satellites, nested payloads, and non-waivable PII separation. |
| `Z3` · Business Vault | `pit_*`, `pit_lnk_*`, `brg_*`, `bv_sat_*`, `vw_<esat>_intervals` | Hub and Link Point-in-Time indexes, Bridge tables (`brg_*`), cycle-safe recursive `hal_*` BOM queries (`_visited_path`, depth `1..32`), and AST-verified calculated rules (`EVAL-AST-01`). |
| `Z4` · Information Mart | `information_mart.vw_*` views | BI-ready projections joining natural business keys, decoded labels, and Z3 metrics—strictly free of binary hashes and PII. |

### Scaling Mechanics & 11 Deterministic Compilation Targets

- **Paginated slices, cluster sharding & interactive vs. CI DuckDB bounds:** Server-side `PageMeta` pagination caps responses (`<= 200` items, 3-hop graph slices `<= 60` nodes, `< 150 KB`), `DraftShardIR` shards large schemas deterministically, `sql_compiler/entity_ddl.py` generates per-entity DDL on demand, and two `:memory:` DuckDB modes cover fast UI previews (`sample_proof.py`: `128 MB` RAM, `20` tables, `15` rows, `10.0s`) and full Gate `V6` proving (`duckdb_prover.py`: `1 GB` RAM, `<= 200` tables/batch, `30.0s`).
- **One verified IR, 11 SQLGlot AST targets:** Lowered cleanly in `src/opendv/storage/emitters/` with zero LLM code generation:

| Target Family | Supported Platforms | Generated Artifacts |
| :--- | :--- | :--- |
| Analytical SQL Engines (`8`) | `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse` | Target-specific hash recipes, DDL, DML, and additive `WaveMigrator` scripts honoring engine identifier limits (`duckdb_local` includes live materialization). |
| Transformation Framework (`1`) | `dbt` (`automate_dv` `0.11.x`) | Schema YAML, staging, Hub/Link/Satellite models, and `8` selectable `dbt_sql_dialect` SQL outputs. |
| Open Table Formats (`2`) | `iceberg`, `parquet` | Apache Iceberg table definitions preserving monotonic `field_id` evolution plus portable Parquet layouts. |

## 6. Lock-In Constraints, 6-Pillar Model Quality Scoring & Horizon V8

**Executive Takeaway:** Passing basic Day-1 syntax checks does not prove a warehouse will survive future business change—nor do raw issue counts help a CTO compare a 5-table pilot with a 200-table estate. Open-DV `2.4.0` builds on the governance triad introduced in `2.3.0`: **13 Lock-In Constraints** (`CON-*`) ranked by blast radius, a scale-invariant **6-Pillar Model Quality Score** (`A–F`) with dry-run **PatchSimulator** fixes, and an anchored **Horizon V8 Critic** paired with an opt-in **Pre-Seal Executive Brief**.

[diagram:horizon-breakage]

*Figure 7: Deterministic Lock-In Constraints, anchored Horizon foresight, and 6-Pillar scoring separate harmless Day-2 additions from costly re-keying traps before Wave Seal.*

### 13 Deterministic Lock-In Constraints & Four Blast-Radius Tiers

Evaluated deterministically in `src/opendv/constraints/` with zero AI token spend, every Lock-In finding separates actionable `RISK` liabilities (each carrying a concrete `breaking_business_shape`, `impact`, and `recommended_action`) from benign `COMMITMENT` inventory across four executive tiers:

| Blast-Radius Tier | Rules Evaluated | Business Meaning & Operational Blast Radius |
| :--- | :--- | :--- |
| `IRREVERSIBLE_REKEY` | `CON-HUB-001`, `CON-HUB-003` | Cannot be corrected after load without re-hashing downstream Links and Satellites (unscoped IDs, code-table Hub hotspots). |
| `NEW_STRUCTURE_REQUIRED` | `CON-LNK-001`, `CON-LNK-002`, `CON-SAT-001` | Preserves history, but later cardinality changes force building and unioning a new Link or `mas_*` structure (fixed Link grain, mutable `t_lnk_*`, single-row Satellite assumption). |
| `DOWNSTREAM_QUERY_DEBT` | `CON-HUB-002`, `CON-LNK-003`, `CON-LNK-004`, `CON-SAT-004` | History stays safe, but analysts suffer slower joins or SQL rewrites (buried `LEI`/`ISIN`, `-2` optional link sentinels, bare `sal_*` lacking `esat_sal_*` effectivity, missing `pit_*` indexes). |
| `ADDITIVE_MITIGABLE` | `CON-SAT-002`, `CON-SAT-003`, `CON-TYP-001`, `CON-TYP-002` | Absorbed cheaply via companion `sat_*_ext`, `applied_dts` bi-temporal timestamps, `L0`/opt-in `CON-TYP-001` wide numerics (`INT64`/`DECIMAL(18+, scale)`), and closed `ref_*` enums. |

### Scale-Invariant 6-Pillar Model Quality Score & `PatchSimulator`

Rather than letting large warehouses hide structural defects inside diluted percentages—or letting incomplete drafts fake an `A`—`src/opendv/scoring/` scores models per entity across **six weighted pillars**, deduplicating root-cause `(entity_name, defect_family)` pairs (`Blocker = -25`, `High = -15`, `Medium = -8`, `Low = -3`):

| Quality Pillar | Weight | Warehouse Entities & Criteria Evaluated |
| :--- | :--- | :--- |
| `Structural Purity` | `25%` | All Z2–Z4 & Z0 `ref` objects: bipartite Hub-Link closure, key grain soundness, and anti-pattern hygiene. |
| `Evolution` | `25%` | `hub`, `link`, `t_link`, `sal`, `sat`, `sat_ext`: `CON-*` lock-in resilience (including `CON-LNK-004` `SAL_TEMPORAL_GAP`) and `V5` additive readiness. |
| `Auditability` | `15%` | `sat`, `sat_ext`, `sat_ai`, `mas`, `esat`, `sat_pii`, `ref`: `100%` column triage accountability, document citation provenance, and attribution integrity. |
| `Volatility & Privacy` | `15%` | `sat`, `sat_ext`, `mas`, `sat_pii`: non-waivable PII quarantine (`sat_*_pii`) and high-churn Satellite splitting. |
| `Temporal & Query` | `10%` | `hub`, `link`, `sat`, `esat`, `pit`, `bridge`, `mart_view`: bi-temporal readiness and Zone-3 `pit_*` / `brg_*` query indexing. |
| `Verification` | `10%` | Vault-wide composite (`70%` static `V1–V6b` + `20%` Gate `V6` DuckDB proof + `10%` digest-matched `V8` Horizon review). |

- **Non-fakeable grades** (`BLOCKER_CAP = 74.0` & `InputCoverage`): Any unwaived `V1–V6` `BLOCKER` caps `overall_score` at `74.0` (`C`). Five-signal `InputCoverage` (`profiles 30%`, `ontology 30%`, `symbolic_verifier 25%`, `v6_prover 10%`, `v8_horizon 5%`) downgrades grades (`A >= 90`, `B >= 80`, `C >= 70`, `D >= 60`, `F < 60`) to `PROVISIONAL_*` below `80%` (`A` caps to `PROVISIONAL_B`) and `INCOMPLETE` below `50%`.
- **Governance transparency** (`Compare Raw` & `PatchSimulator`): Separates `WAIVED` from entity-scoped `ACCEPTED` items and surfaces `raw_score_before_waivers` (`--ignore-waivers`). Before editing project state, `simulate_patch_plan()` (`opendv score simulate`, bounded at `8` patches / `10` ops / `15s`) runs deterministic Bucket-A codemods in memory across `L1 + V1–V6b` to display exact recoverable points.

### Anchored Horizon V8, Breakage Classes (`BRK-01..08`) & Pre-Seal Brief

To inspect future business risk without crying wolf over patterns Data Vault handles natively, `Gate V8` (`@dv-horizon-critic`) pairs deterministic `BRK-01..08` scanning with a **Four-Guard Triage Protocol**:

- **Absorbed natively filter:** Records safe Day-2 additions (`sat_*_ext`, `sal_*`, `EVO-02`, `EVO-06`) silently inside `absorbed_natively` without noisy alerts.
- **Bucket A automated steer** (`<= 1` auto-steer): Applies unambiguous fixes (`SET_BKCC`, `WIDEN_TYPE_TO_DECIMAL`, `SPLIT_HIGH_FREQ_OR_PII_SAT`, `PROMOTE_COLUMN_TO_HUB`, `PROMOTE_HUB_BK_TO_IMMUTABLE`, `INJECT_MAS_CDK`) behind a `V7` quality ratchet and instant `Revert`.
- **Bucket B steward roadmap hold** (`S6-06` & ratification): Pauses (`0` retries) for Lock-In vs. Flexible choices (`Accept`, `Steer`, or entity-scoped `POST .../vault/horizon/ratify`).
- **Fail-closed anchor check & Pre-Seal Executive Brief:** `_v8_anchor.py` rejects any AI Horizon claim lacking a real Vault entity, ontology URI, or `>= 8`-character document quote. Once scored, `opendv score brief` (`POST .../vault/score/brief`) generates an opt-in, PII-fenced **Pre-Seal Executive Brief** cached locally in `.runtime/runtime.sqlite`.

## 7. End-to-End Case Study: Multi-Wave Asset Management

**Executive Takeaway:** Real proof beats abstract diagrams. Tracing one Apple holding (`HLD_BRK_001`) and one Chevron ESG threshold breach (`HLD_BRK_005`) across all three waves in `data/public_am/` demonstrates how Open-DV resolves a silent `cik` key collision, isolates steward officer email governance, proves idempotent SQL twice in DuckDB, seals Wave 1, and absorbs EU custody identifiers (`LEI`) and restated **Net Asset Value** (`NAV`) fund prices later with zero overwrites.

### Phase 1: Heterogeneous Inputs & Local Profiling (Wave 1)

Stage 1 inspects institutional holdings CSVs, security reference tables, ESG Parquet scores, and Markdown stewardship rules locally without sending raw values to an LLM:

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

Meanwhile, `am_esg_stewardship_proxy.parquet` (`scope1_tco2e`, `esg_overall_grade`, `carbon_intensity_tco2e_per_musd`, `breach_severity`) records Chevron (`CVX`) at `carbon_intensity_tco2e_per_musd = 400.22` (`HARD_BREACH`), matching `am_stewardship_domain_notes.md` Section 1 (`> 350.0` triggers a `StewardshipEngagementCase`) and Section 2 (isolating `stewardship_officer_email` on `ProxyBallot` in a dedicated PII Satellite):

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
    { "col_name": "holding_id", "uniqueness": 1.0, "sample_values": ["HLD_BRK_001"] }
  ]
}
```

### Phase 2: Ontology Grounding, Clarification Hold & Committed Graph A

In Stage 2, `ground_columns` auto-binds `cusip -> fibo:CUSIP` (`0.96`, `rcpt_cusip_9821`), while `13f.cik` triggers an ambiguous signal split alongside `0.00` overlap with `master.cik`. Rather than guessing, Open-DV pauses at a Clarification Hold. A steward assigns `InstitutionalFiler` (`TIER_3_LOCAL_SCOPED`, `bkcc_default: "SEC_13F"`) separately from `Issuer` (`TIER_1_GLOBAL_STANDARD`, `bkcc_default: "GLOBAL"`), and pins `StewardshipEngagementCase` to the verbatim threshold quote:

```json
{
  "ontology_version": "1.0.0",
  "concepts": [
    {
      "concept_uri": "urn:opendv:concept:InstitutionalFiler",
      "concept_name": "InstitutionalFiler",
      "key_authority_tier": "TIER_3_LOCAL_SCOPED",
      "bkcc_default": "SEC_13F"
    },
    {
      "concept_uri": "urn:opendv:concept:Issuer",
      "concept_name": "Issuer",
      "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
      "bkcc_default": "GLOBAL"
    },
    {
      "concept_uri": "urn:opendv:concept:StewardshipEngagementCase",
      "concept_name": "StewardshipEngagementCase",
      "key_authority_tier": "TIER_2_ENTERPRISE_SOR"
    }
  ],
  "relationships": [
    { "relationship_name": "SecurityHolding", "from_concept": "InstitutionalFiler", "to_concept": "Issuer" }
  ]
}
```

### Phase 3: Five-Zone Vault Lineage & PII Quarantine (`Z0` to `Z4`)

Once `Graph A` commits, CEGAR synthesizes `VaultSchemaIR v2.0` across all five zones (sorting `SAT_HASH_DIFF` attributes alphabetically, where `'market_value_usd' < 'shares'`):

[diagram:vault-lineage]

*Figure 8: End-to-end column lineage across Zones Z0 through Z4 preserves separate source key scopes, alphabetical change hashes, rule thresholds, and isolated privacy tables.*

| Attribute | `Z0` · Bronze Value | `Z1` · Staging `Alg A.5` Recipe | `Z2` · Raw Vault Destination | `Z3` / `Z4` · Mart Exposure |
| :--- | :--- | :--- | :--- | :--- |
| `13f.cik` | `0001067983` (Berkshire) | `7:SEC_13F\|\|10:0001067983` -> `filer_hk` | `hub_filer` (`TIER_3_LOCAL_SCOPED`) | Joined via `brg_filer_exposure` to `vw_holdings_current` |
| `cusip` | `037833100` (`AAPL`) / `166764100` (`CVX`) | `6:GLOBAL\|\|9:037833100` -> `issuer_hk` | `hub_issuer` + `lnk_holding` | Merged passively across SEC 13F & ESG Parquet feeds |
| `market_value_usd`, `shares` | `69000000000`, `300000000` (`AAPL`) | `11:69000000000\|\|9:300000000` -> `sat_hashdiff` | `sat_holding_position` (append-only) | `vw_holdings_current` metrics (`weight_pct`) |
| `carbon_intensity_tco2e_per_musd` | `400.22` (`CVX`, `HARD_BREACH`) | Bound to `ENG` threshold `> 350.0` | `hub_stewardship_case` | `bv_sat_holding_rules` escalation flag |
| `stewardship_officer_email` (Proxy Rule) | `<MASKED_PII>` | Excluded from core Satellite hash | `sat_proxy_ballot_pii` (`DV-AP-009` / `DV-STR-021`) | Strictly blocked from `Z3` & `Z4` reporting views |

### Phase 4: In-Memory DuckDB Proof, 6-Pillar Score & Wave 1 Seal

Before releasing any SQL or dbt code, Gate `V6` executes `Z0–Z4` twice inside `:memory:` DuckDB (`delta = 0` duplicates), Lock-In and Scoring modules verify model health, and `wave-1` seals behind `LOCK-W001`:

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

Across Wave 2 (`wave2_eu_custody_lei_and_drift.parquet` introducing EU custody `lei_code`, `isin`, `swift_bic`, `custodian_fee_bps`) and Wave 3 restatement drift (`wave2_bitemporal_nav_restatements.csv` restating Oct 20 accounting NAV on Nov 20):

```csv
# wave2_eu_custody_lei_and_drift.parquet (sample row)
custody_acct_id,lei_code,isin,swift_bic,settlement_ccy,custodian_fee_bps,effective_dts
EU-CUST-1000,54930010000000000010,DE0007000001,DEUTDEFFXXX,EUR,1.50,2026-11-01T00:00:00Z

# wave2_bitemporal_nav_restatements.csv (Oct 20 initial close vs. Nov 20 restatement)
fund_code,share_class,as_of_date,applied_dts,nav_per_share,aum_usd,restatement_reason
AM-CORE-EQ,INST_A,2026-10-20,2026-10-20T18:00:00Z,216.28,216280000.00,INITIAL_CLOSE
AM-CORE-EQ,INST_A,2026-10-20,2026-11-20T09:30:00Z,245.0,245000000.00,DIVIDEND_ACCRUAL_RESTATEMENT
```

Under sealed `LOCK-W001`, Gate `V5` blocks in-place alterations (`DV-EVO-006`). Instead, `WaveMigrator` emits additive `+W002` and `+W003` tables (`sat_holding_ext_w2` at `epoch=2` via `EVO-06`, `sal_issuer_lei` with auto-attached `esat_sal_*` via `CON-LNK-004`/`EVO-02`, and bi-temporal `sat_fund_nav` via `EVO-03`) so auditors reconstruct both original closes and restated values cleanly:

```sql
-- Bi-temporal NAV audit query over insert-only Z2 sat_fund_nav
SELECT as_of_date, applied_dts, nav_per_share, restatement_reason
FROM raw_vault.sat_fund_nav
WHERE fund_code = 'AM-CORE-EQ' AND as_of_date = DATE '2026-10-20'
ORDER BY applied_dts ASC;
-- Returns: 216.28 (INITIAL_CLOSE @ Oct 20) AND 245.00 (DIVIDEND_ACCRUAL_RESTATEMENT @ Nov 20)
```

## 8. Security, Privacy & Local-First Sovereignty

**Executive Takeaway:** Regulated finance, healthcare, and air-gapped teams cannot risk unredacted customer data escaping in cloud AI prompts, race conditions corrupting project locks, or API keys leaking in shared project bundles. Open-DV enforces five structural safeguards by default before a single byte leaves your workstation.

| Security & Risk Area | Plain-English Protection | Enforcement Mechanism (`src/opendv/`) |
| :--- | :--- | :--- |
| Customer PII leaking to LLM APIs | Emails, phone numbers, SSNs, IBANs, and secrets are masked locally before prompts are built; scanned PDFs stay blocked without sign-off; GDPR deletion targets isolated `sat_*_pii` tables. | Fail-closed redaction gate (`FR-INT-02`) with nine local PII recognizers, `<MASKED_PII>` / `<PII:16hex>` tokens, `UNREDACTED_SCAN_BLOCKED`, non-waivable `DV-STR-021` / `DV-AP-009` / Check 5 (`PII_DISMISSAL`). |
| Malicious archives or outbound data leaks | Local file and remote connector adapters block path escapes, internal network probes, zip bombs, and XML expansion attacks. | Workspace path containment (`OPENDV_WORKSPACE_ROOTS`), HTTP SSRF blocks, zip caps (`<= 500` entries, `<= 100:1`), XXE guards. |
| Concurrent edits corrupting approved designs | Approved contracts live separately from transient UI run logs behind single-writer project locks. | `.opendv/projects/<id>/project.sqlite` (`7` tables) + `.opendv/.runtime/runtime.sqlite` (`9` tables, `user_version = 6`, WAL mode), fenced via `409 PROJECT_JOB_ACTIVE`. |
| Credential exposure or open network ports | Cloud LLM keys never enter exported project archives, and the Workbench refuses non-localhost network exposure by default. | `KeyringSecretStore` OS keyring isolation (`.opendv.zip` stays secret-free); strict `127.0.0.1:8420` loopback bind (exit `40` on unauthenticated non-loopback). |
| Over-privileged external AI tool calls | External agents connect via permission-scoped profiles rather than unrestricted database access. | `opendv mcp serve` (`44` tools) enforces profiles (`project`, `state`, `parsing`, `analysis`, `all`) and tiers (`read_only`, `agent_stage`, `steward_full`, `403 CAPABILITY_DENIED`). |

## 9. Architectural Trade-Offs, Non-Goals & Enterprise Rollout

**Executive Takeaway:** Durable platforms choose their constraints deliberately. Open-DV accepts four clear architectural boundaries so enterprises gain deterministic auditability, zero vendor lock-in, and repeatable governance—alongside a low-risk 90-day rollout path.

| Design Choice | Alternative Rejected | Operational Trade-Off Accepted | Enterprise Guarantee Preserved |
| :--- | :--- | :--- | :--- |
| Blueprint (`IR`) + AST compiler | Direct AI-written dbt Jinja or raw SQL | Supporting new Vault table patterns updates both Pydantic IRs and `src/opendv/storage/` emitters. | Structural elimination of delimiter bugs, dialect drift, and accidental `UPDATE`/`DROP`. |
| Companion `EXT` and `SAL` tables | In-place `ALTER TABLE ADD COLUMN` | Multi-wave `Z3`/`Z4` reporting views left-join companion `sat_*_ext_vN` and `sal_*` tables. | Keeps historical `SAT_HASH_DIFF` hashes and Iceberg `field_id` contracts intact without backfills. |
| In-memory DuckDB local proof | Dry-running retries on cloud warehouses | Offline DuckDB proofs do not verify live cloud IAM or role permissions before deploy. | Sub-second deterministic execution testing without exposing cloud credentials. |
| Local SQLite storage planes | Mandatory Postgres + Redis cluster | Parallel jobs serialize per project; teams share models via Git or `.opendv.zip` snapshots. | Zero-infrastructure laptop startup (`opendv serve`) and portable immutable archives. |

### Explicit Non-Goals

Open-DV does not replace distributed query engines (Snowflake, Databricks, Trino, Spark), streaming brokers (Kafka), BI dashboards, or free-form chat-to-SQL bots. Its sole purpose is designing, mathematically proving, quality-scoring, and evolving audit-ready Data Vault 2.0 warehouse structures for your existing analytics stack.

### 90-Day Enterprise Adoption Roadmap

- **Days 1–30 (Local Proof & Business Agreement):** Run `open-dv-py` locally on one 3–5 table feed and matching policy PDFs (`fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`, or an enterprise YAML glossary), resolve colliding keys via Clarification Holds, and verify `100%` column accountability.
- **Days 31–60 (CI Quality Gate & Target Integration):** Require `L1 + V1-V5 & V6b` plus a passing **6-Pillar Model Quality Score** (`--min-score 80`) and **13 Lock-In Rules** audit, seal Wave 1 (`LOCK-W001`), and compile `dbt`/`automate_dv` or native warehouse SQL into CI/CD.
- **Days 61–90 (Multi-Wave Scale & Co-Pilot Rollout):** Enable additive Wave `N+1` migrations (`+W002`), Horizon `V8` pre-seal executive briefs, and scoped `opendv mcp serve` plus bundled skills (`opendv-copilot`, `opendv-constraints`, `opendv-scoring`) across data engineering teams.

## 10. Deployment Modes & Quick Start

**Executive Takeaway:** Teams can start in five minutes on a local laptop with the 4-Stage browser Workbench or drop stateless scoring, lock-in checks, and SQL compilation directly into existing CI pipelines and coding agents (`Antigravity`, `Claude Code`, `Gemini`).

- **Stateless CLI & Bundled Agent Skills:** Install `open-dv-py` (`uv tool install open-dv-py` or `pip install open-dv-py`), run `opendv parse`, `opendv ontology`, `opendv model`, `opendv constraints`, `opendv score`, and `opendv storage compile`, or export all `8` bundled skills via `opendv skills export`.
- **Managed Local Workbench** (`127.0.0.1:8420`): Launch the 4-Stage React 19 Workbench featuring single-writer locking, live progress streams, `Budget Meter`, `Run Explorer`, offline `/guide` reference docs, and 11-target exports.

```bash
# Install PyPI distribution & launch local loopback Workbench (:8420)
uv tool install open-dv-py && opendv serve
# Or run directly from source checkout
uv sync && uv run opendv serve

# Inspect environment readiness, bundled skills & 119 CLI subcommands (17 entries)
uv run opendv --help
uv run opendv --json doctor
uv run opendv skills list

# Evaluate 13 Lock-In Constraints, 6-Pillar Model Quality Score & Pre-Seal Brief
uv run opendv --json constraints analyze --project am_demo
uv run opendv --json score evaluate --project am_demo --min-score 80
uv run opendv --json score brief --project am_demo

# Expose scoped stdio MCP tools for external coding agents
uv run opendv mcp serve --profile all --project am_demo --capability steward_full
```

For full command schemas and wire contracts, visit the [GitHub Repository](https://github.com/nogoo9/open-dv), [Unified V2 CLI Reference (docs/16)](https://github.com/nogoo9/open-dv/blob/main/docs/16-cli-reference.md), [Clean-Sheet V2 Architecture](https://github.com/nogoo9/open-dv/blob/main/docs/designs/v2-clean-sheet-architecture.md), and [9-Scenario Discovery & Evolution Matrix (docs/29)](https://github.com/nogoo9/open-dv/blob/main/docs/29-discovery-grounding-and-evolution-scenarios.md).
