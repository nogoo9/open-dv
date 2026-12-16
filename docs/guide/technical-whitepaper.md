# Open-DV Technical Whitepaper

Open-DV V2 pairs bounded AI agents with deterministic compilers to build, verify, and evolve Data Vault 2.0 warehouses. Agents propose business semantics and declarative plans from redacted metadata, while Python verifiers and an in-memory DuckDB sandbox prove every rule before emitting SQL, dbt, or Apache Iceberg definitions.

> Architecture Specification · Version 2.2.0 · Apache-2.0 License · Audience: Data Platform Architects, Analytics Engineers, AI Infrastructure Engineers, and Compliance Officers

## Executive Summary

Enterprise data teams want the speed of AI coding assistants without letting an LLM write unchecked production DDL. When an unguarded model generates warehouse SQL straight from table names, it guesses at joins, merges unrelated keys that share a column name, drops drifted fields silently, leaks PII into analytics views, and overwrites historical records with `UPDATE` statements.

Open-DV takes a different path by separating exploration from certification. AI agents inspect sanitized local profiles and propose structured JSON plans. Deterministic Python compilers and symbolic checkers verify every structural invariant, and an ephemeral `:memory:` DuckDB sandbox proves idempotent sample execution before any SQL or Iceberg table is emitted.

| Responsibility | Proposed by AI Agents | Certified by Python & DuckDB |
| --- | --- | --- |
| Domain Discovery | Cluster tables, locate policy rules, author `CompetencyQuestionSpec` (`CQ2Onto`), and propose `_AOps` deltas. | `FastRFD` & `AIND` discovery, SAP DDIC/catalog & SQL query-log mining, `6` `DomainPack`s (`29` validators), `5` JCS packs, Split Conformal sets, and Checks 1–6. |
| Ambiguity Resolution | Flag tied or multi-member conformal candidate sets and pause. | Structural active learning & checkpointed `HOLD_CHECKPOINTED` prompts for human sign-off. |
| Vault Design | Propose Hubs, Links, Satellites, Zone-1 extractions, `pit_lnk_*`, recursive `hal_*`, `bv_sat_*`, and triage in JSON IR. | `L1` codemods, `V1–V5` + `Gate V1b` (`DV-STR-018..023`), `V6b` (`ONT-AP-001..006`, `DV-AP-001..012`), `M-MAD` critics, and full column accounting. |
| Runtime Correctness | Repair failing drafts from compact `ProblemDetails` feedback. | Ephemeral `:memory:` DuckDB proof (`DV-DYN-001..015`), salted `>5,000`-row RI, retroactive bitemporal probes, `CQ2SQL`, and `MR-1..MR-3`. |
| Multi-Wave Stability | Plan companion extensions and Same-As Links for new feeds. | Hardened `LOCK-W001` grain/type locks, `Alg A.9a` lossless-widening `DV-EVO-007` guard, `EVO-01..08`, and `FreshnessEnvelope`. |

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

`GraphAOntology` is the shared business contract holding Concepts, Relationships, Enumerations, Key Authority Tiers, Source Citations, and formal `CompetencyQuestionSpec` (`competency_questions`) inside `project.sqlite` and `graph_a.json`. Concepts and relationships may set `is_planned_deferral=True` for intentional multi-wave deferral while storing zero table names, hash recipes, or SQL engine assumptions.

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

- **Structured profiling and empirical discovery.** Runs `src/opendv/sources/profiler.py` across 6 formats (`sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`) to measure null rates, uniqueness, string shapes (`FIXED_DIGITS_10`, `ALPHANUM_9`), and up to 5 redacted samples scrubbed by nine local PII recognizers (`<MASKED_PII>`).
- **FastRFD approximate functional dependencies.** `src/opendv/sources/fast_rfd.py` runs pure-Python stripped-partition discovery over up to `2,000` sampled rows (sentinel-filtered) to detect unary (`|X|=1`) and minimal wide-table binary (`|X|=2`) determinants satisfying Kivinen-Mannila `g3` error `e(X -> Y) <= 0.02` (`ApproximateFdCluster`).
- **AIND sentinel-filtered and composite containment.** `src/opendv/sources/containment.py` and `_containment_composite.py` compute salted single-column and zero-lexical composite (`arity 2..4`) `FK -> PK` containment overlaps (`PkContainmentOverlap`) while filtering FK sentinels (`-1`, `-2`, `'N/A'`, `'UNKNOWN'`) before table clustering.
- **SAP DDIC, catalog sidecars, and SQL query-log mining.** `sources/_sap_ddic_parser.py` joins `DD02T`, `DD03L`, `DD03M`, `DD04T`, `DD07T`, `DD08L`, and `DD05S` tables for labels, domain enums, and composite check-table FKs; `sources/_sidecar_parsers.py` & `descriptions.py` extract Oracle, Postgres, Snowflake, Databricks UC, SQLite DDL, Parquet KV, JSON, SQL `COMMENT ON`, CSV, XLSX, and GFM Markdown metadata; and `storage/query_log_miner.py` parses read-only SQL logs via dialect-tolerant `sqlglot` ASTs (`DEFAULT_DIALECT_FALLBACKS`) into equi-join hints (`QueryLogJoinHint`), role aliases, survivorship hints, and derived metric hints with PII literal scrubbing.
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
| Layer 1 · Core Contracts | `models/` | Pydantic v2 `StrictModel` DTOs (`domain_packs.py`, `competency.py`, `business_vault.py`, `evolution_lock.py`, `key_digests.py`, `_portable_type_parser.py` `StructType`), RFC 8785 hashing, archive guards, 36 `ErrorCode`s, and 8 `CliExitCode`s. Imports only stdlib and Pydantic. |
| Layer 2 · Domain Engines | `project/`, `grounding/`, `sources/`, `parsing/`, `constraints/`, `scoring/`, `verifier/`, `storage/` | SQLite WAL stores, `5` bundled JCS reference packs, `HybridRecallIndex`, Split Conformal, `FastRFD`, `AIND`, SAP DDIC/sidecars, SQL query-log miner, Lock-In Constraints & 6-Pillar Scoring, `L1`, `V1–V6b` + `V1b` gates, SQLGlot emitters, `EVAL-AST-01`, and `:memory:` DuckDB prover (`CQ2SQL`, `MR-1..MR-3`). |
| Layer 3 · AI Orchestration | `agents/`, `modeling/` | Harness adapters (`agy`, `claude-cli`, `claude`, `gemini`), `Budget Meter`, read-only scouts, CEGAR loop, sharding, `M-MAD` multi-critic panel (`_mmad_critics.py`, `_waiver_rubric.py`, `_critic_partitioner.py`), and `V8` critics. |
| Layer 4 · Workflow Facade | `service/` | Unified `OpenDVService`, CAS concurrency, structural active learning (`_active_learning.py`), Checks 1–6 contradictions, `FreshnessEnvelope`, `.opendv.zip` v2 bundles, OS keyring secrets, paginated visibility endpoints, opt-in Pre-Seal Brief, and SSE streams. |
| Layer 5 · Thin Transports | `api/`, `cli/` | Loopback FastAPI + SSE server (`:8420`), `105`-subcommand `opendv` CLI (`cli-spec.json`), and unified `stdio` MCP server (`opendv mcp serve`). |

## 2. Three-Tier Key Authority & BKCC Resolution

Identical identifier strings do not guarantee identical entities across enterprises. Before hashing any business key, Open-DV requires every Hub and Link to bind an authority tier (`KeyTierEnum`) and a **Business Key Collision Code** (`BKCC`).

### Key Governance Tiers

| Authority Tier | Intended Keys | Canonical BKCC | Cross-Source Merging |
| --- | --- | --- | --- |
| `TIER_1_GLOBAL_STANDARD` | Global standards such as CUSIP, ISIN, LEI, or ISO country codes. | Shared literal `6:GLOBAL`. | Independent feeds merge naturally into one Hub such as `hub_issuer`. |
| `TIER_2_ENTERPRISE_SOR` | Enterprise master or internal system-of-record sequence keys. | Dynamic source column or SOR literal. | Sources under the same master authority merge cleanly; outsiders stay separate. |
| `TIER_3_LOCAL_SCOPED` | Source-local IDs or role-scoped keys such as `sec_13f.cik`. | Per-source namespace literal such as `7:SEC_13F`. | Isolates colliding numeric strings across feeds even with identical formatting. |

### Cross-Domain Packs, Grounding Modes & Conformal Calibration

Open-DV generalizes across regulated and commercial industries through Layer-1 `DomainPack`s, compiled reference packs, hybrid subword/dense recall, Split Conformal Prediction, and synchronous `KnowledgeSource` providers (`src/opendv/grounding/`):

- **Six pluggable DomainPacks and 29 validators.** `src/opendv/models/domain_packs.py` registers `common`, `finance`, `healthcare`, `manufacturing`, `telecom`, and `erp_sap` (`BUILTIN_DOMAIN_PACK_IDS` plus custom `register_domain_pack`), supplying `29` pure-stdlib structural and check-digit validators (`DOMAIN_VALIDATOR_FUNCTIONS`), `PairedColumnRuleSpec` (`amount_currency`, `quantity_uom`), foreign role prefixes, and `AcronymContextGuardSpec`.
- **Multi-standard compiler and five bundled JCS packs.** Build-time `scripts/vendor_pack.py` compiles OWL/RDFS, SKOS, and LinkML sources (`scripts/_pack_frontends/`) into deterministic RFC 8785 JCS Pack v2 (`2.0.0`) assets registered in `schemas/v2/baseline-digests.json`: `fibo-core` (`FIBO` `master_2026Q3`: `2,240` classes, `767` properties, `942` individuals), `fhir-omop-core` (`FHIR R4 + OMOP CDM v5.4`), `isa95-gs1-core` (`ISA-95 + GS1 EPCIS`), `tmf-sid-core` (`TM Forum SID`), and `schemaorg-b2b` (`Schema.org B2B`), served by `FiboKnowledgeSource` and `ReferencePackKnowledgeSource`.
- **Enterprise glossary reasoning.** `GlossaryKnowledgeSource` & `_reasoning.py` load YAML or Excel vocabularies (`<= 8 MiB` local / `<= 2 MiB` HTTP), evaluate `8`-hop ancestor DAG closures, `domain`/`range`/`played_by` alignment, symmetric `disjoint_with`/`inverse_of` constraints, table-context hints, and `validator_id` surface checks alongside opacity-gated description recall (`[0.52, 0.62]`).
- **Arbitrary domain cold start.** `arbitrary` operates with zero pre-built taxonomy: Phase A proposes a compact `< 4,096`-byte `BootstrapDraftOutput` held behind `HOLD_CHECKPOINTED` approval; Phase B binds columns and multi-column foreign keys against the approved project glossary persisted in `.opendv.zip`.
- **Hybrid recall and Split Conformal active learning.** `HybridRecallIndex` (`kernel/char_ngram.py`) fuses posting-list BM25 (`LexicalIndex`), boundary-padded character `3/4`-gram TF-IDF cosine (`CharNgramIndex`, `RRF_RANK_CONSTANT = 60`, `SUBWORD_SCORE_CAP = 0.6400`), and optional `DenseEmbedderPort` (`DenseRecallIndex`). `kernel/_conformal.py` (`ConformalPredictionSet`) computes finite-sample split conformal prediction sets `C_{1-alpha}(x)` over `(K+1)` candidate + null probabilities (`s(x, y) = 1 - p_hat(y | x)`) while enforcing the `0.6500` (`PATH_A_RECEIPT_FLOOR`) receipt floor; uncertain sets feed `service/workflows/_active_learning.py` weighted by structural role (`pk_or_determinant = 3.0`, `fk_or_aind = 2.0`, `descriptive = 1.0`).
- **Document enrichment Checks 1–6 and CQ2Onto coverage.** Structured `"document_scan"` enrichment pairs `ClusterAnchorInventory`, soft pooling, `<= 64 KiB` `browse_documents` queries (paired with `<= 48 KiB` enrichment packets), and Gate `V4` citation checks (`UNREDACTED_SCAN_BLOCKED`, `CITATION_SPAN_UNRESOLVED`) with six deterministic contradiction gates (`Checks 1–5` plus Check 6 `RELATIONSHIP_CONTAINMENT_MISMATCH` in `_doc_contradictions_rel.py`) and `CompetencyQuestionSpec` `CQ2Onto` NetworkX Steiner coverage (`ONT-AP-006` in `_cq_ontology_coverage.py`).

The diagram below traces how structured column overlap profiling and policy document spans converge through a Clarification Hold into a verified `Graph A`:

[diagram:ontology-grounding]

### Algorithm A.5 Cryptographic Key Framing & Nested StructType JCS

Algorithm A.5 prevents delimiter collisions and cross-engine `NULL` bugs (`dialect_hashing.py` & `models/ir_kernel.py`). Each normalized natural key part is formatted as `<utf8_octet_len>:<upper_trimmed_val>`, joined with `'||'`, mapped to `'-1:^^'` for nulls and `'-2:^^'` for errors, and hashed via `UNHEX(SHA256(...))`. Nested `StructType` (plus `ArrayType` and `MapType`) fields normalize recursively via `format_scalar_alg_a5`—normalizing nested `Decimal`s, `DATE32`, UTC `TIMESTAMP_UTC_US`, `BOOLEAN`s, and ordered `StructField`s into canonical RFC 8785 JCS UTF-8 JSON (`sort_keys=True, separators=(",", ":"), ensure_ascii=False`) prior to byte-length prefixing and 11-target SQL lowering (`_collection_exprs.py`):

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
| `L1` | `verifier/l1_codemods.py`, `_l1_z3_builders.py`, `_l1_drift_and_bucket_a.py` | Merges shards, attaches Alg A.5 recipes and `-1`/`-2` sentinels, builds `pit_lnk_*` / Z3 views, runs `Alg A.9a` lossless-widening `DV-EVO-007` guard, and marks untouched columns `UNRESOLVED`. |
| `V1 / V1b` | `verifier/v1_structure.py`, `_v1b_ontology_alignment.py`, `_v1b_tier_temporal.py` | Checks bipartite Hub-to-Link-to-Hub closure, `DV-COL-001`, Bridge/Link-PIT `DV-STR-016`, survivorship `DV-STR-017`, and Forward Alignment `Gate V1b` (`DV-STR-018..023` emitted under `gate="V1"`, including non-waivable `DV-STR-021` PII isolation). |
| `V2` | `verifier/v2_5_gates.py` | Verifies `HUB_HK`, `LINK_HK`, and `SAT_HASH_DIFF` completeness, `BKCC` rules, and approved concept binding. |
| `V3` | `verifier/_v2_v3_checks.py` | Enforces `INV-05` (no descriptive attributes on Hubs), append-only Raw Satellites, role uniqueness, and Ghost records. |
| `V4` | `verifier/_v4_unstructured.py` | Verifies verbatim citation hashes (`DocumentCitationRef`), OCR approvals, and external MCP receipts. |
| `V5` | `verifier/_v5_evolution.py`, `_v5_lock_specs.py` | Enforces `DV-EVO-001..004, 006..008`, hardened `LockedHubGrainSpec` / `LockedLinkGrainSpec` / `LockedSatelliteSpec` & `locked_source_column_types`, Iceberg HWM ordering, and engine identifier byte caps (`postgres` 63 B, `redshift` 127 B, `sqlserver_fabric` 128 B). |
| `V6` | `storage/prover/duckdb_prover.py`, `_digest_ri_prover.py`, `_bitemporal_probes.py`, `_dirty_probes.py`, `_cq_sql_prover.py`, `_metamorphic_probes.py` | Executes `:memory:` DuckDB batch proof (`DV-DYN-001..015`), Pass-1 cross-keyspace seeding, `>5,000`-row salted `target_key_digests` RI, retroactive bitemporal restatements (`DV-DYN-008`/`015`), dirty-Bronze parity, composite MAS `CDK` hints, `CQ2SQL`, `EVAL-AST-01`, and `MR-1..MR-3`. |
| `V6b` | `verifier/_v6b_vault_ap.py`, `_cq_ontology_coverage.py` | Audits `ONT-AP-001..006` (`CQ2Onto`) and `DV-AP-001..012`, enforcing Transactional Link immutability (`DV-AP-007`), mandatory PII Satellite separation (`DV-AP-009`), and steward waivers. |
| `V7 / V8` | `modeling/critics.py`, `_mmad_critics.py`, `_waiver_rubric.py`, `_critic_partitioner.py`, `horizon.py` | `M-MAD` multi-critic `V7` panel (`SemanticCriticSubscores`, floor gating, `V6b` waiver firewall, `>80`-entity 1-hop Hub-cluster partitioning, blind `cross_provider_critics` pairing) and opt-in Horizon foresight (`V8`). |

### Forward Alignment V1b, Hardened V5, M-MAD Critics & DuckDB Prover

- **Forward Ontology Alignment Gate V1b** (`DV-STR-018..023`). Emitted under `gate="V1"`, `verify_v1b_forward_ontology_alignment` ensures every non-deferred `GraphAOntology` concept binds a Hub and parent link (`DV-STR-018`), every relationship realizes a valid Link with self-ref roles and link attributes (`DV-STR-019`), enumerations emit `ref_*` tables unless `keep_in_satellite` (`DV-STR-020`), `is_pii=True` or inherited `PII_ISOLATION` constraints never leak unmasked outside `sat_*_pii` (`DV-STR-021`, unconditionally non-waivable across Hubs, Links, Satellites, and Z4 Marts), Tier-1 concepts never silently downgrade without SAL bridging (`DV-STR-022`), and `temporal_role` or `user_excluded` columns never drop or leak (`DV-STR-023`).
- **Hardened V5 Locks and Alg A.9a Lossless-Widening Guard.** `EvolutionLockSpec` (`models/evolution_lock.py`) locks ordered per-binding Hub BKs/KeyTiers/BKCCs/types (`LockedHubGrainSpec`), directional Link `participant_specs` & degenerate keys (`LockedLinkGrainSpec`), Satellite `hash_diff_cols`/CDKs/driving keys/types/nullability (`LockedSatelliteSpec`), and `locked_source_column_types`, while `Alg A.9a` (`is_lossless_type_widening`) enforces `DV-EVO-007` on retained Satellites and routes incompatible additions into `sat_*_ext_v{N}` (`EVO-06`).
- **M-MAD Multi-Critic Panel** (Gate `V7`). `SemanticCriticSubscores` scores 5 axes (`entity_grain_fidelity`, `relationship_role_semantics`, `temporal_bitemporal_rigor`, `privacy_governance_isolation`, `analytical_survivorship_readiness`). `apply_mmad_rubric_gate` caps headline scores at `min(score, round(mean(axes)), min(axes) + 15)` and `<= min(84, v7_floor - 1)` on any axis `< 70` (or `privacy_governance_isolation < 85`); `evaluate_agent_waiver_firewall` blocks agent waivers on `DV-AP-009`, active Steward conflicts, or short/evasive rationales (`< 30` non-whitespace chars or `< 4` distinct words); `partition_vault_for_critic` splits `>80`-entity IRs into disjoint `<= 75`-entity 1-hop Hub-cluster neighborhoods requiring `entity_coverage_ratio == 1.0`; and `cross_provider_critics` pairs orthogonal model families (`gemini`/`agy` vs. `claude`/`claude-cli`) with `[REDACTED_MODEL]` scrubbing.
- **Hardened In-Memory DuckDB Prover** (`:memory:`). `DuckDbProverAdapter` pairs Pass-1 cross-keyspace safe Hub seeding (`seed_pass1_hub_rows_from_edges`), salted `target_key_digests` RI checks (`_digest_ri_prover.py`) for tables exceeding the `5,000`-row sample cap, Batch-4a (`+31d` forward), 4b (`-15d` retroactive), and 4c (same-`applied_dts` restatement) bitemporal probes verifying `DV-DYN-008` and `DV-DYN-015`, dirty-Bronze Alg A.5 parity (`_dirty_probes.py`), 1..3-col composite MAS `CDK` hints (`_dyn_sat_hints.py`), read-only `CQ2SQL` execution (`_cq_sql_prover.py`), and metamorphic invariance (`MR-1` permutation/micro-batch, `MR-2` `k`-step replay & monotonic append, `MR-3` attribute declaration order invariance).

### The 15 Non-Negotiable Architecture Invariants

Every change to `open-dv` obeys fifteen invariants tracked in `AGENTS.md`:

- **Vault correctness:** Zero unverified LLM SQL (`1`), 100% column triage (`2`), Algorithm A.5 keys with `BKCC` and `-1`/`-2` sentinels (`3`), `INSERT`-only Raw Vault `INV-01..06` (`4`), and additive Day-2 schema evolution (`5`).
- **Provenance & privacy:** Span-grounded document quotes (`6`), fail-closed `<MASKED_PII>` masking `FR-INT-02` (`7`), and guarded read-only ingestion adapters (`13`).
- **Architecture & runtime discipline:** `StrictModel` / RFC 8785 determinism (`8`), exporter-only `schemas/v2/` generation (`9`), strict 5-layer downward DAG (`10`), typed `ProblemDetails` across 36 `ErrorCode`s (`11`), unified `105`-command `opendv` CLI (`12`), lease-fenced `Graph A` locks `409 PROJECT_JOB_ACTIVE` (`14`), and 4-doc component parity (`15`).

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
| `EVO-01` | Additional source columns arrive on an existing feed. | Routes additive attributes to a companion/new Satellite without altering locked Hubs. |
| `EVO-02` | Alternate IDs or feeds arrive (e.g. EU LEI alongside US CUSIP). | Connects new sources to locked Hubs via multi-source Links / Same-As Links `sal_issuer_lei` without altering prior feeds. |
| `EVO-03` | Descriptive business attributes change or multi-valued rates vary over time. | Versions attribute history via insert-only Satellites (`sat_*`, `mas_*`, `esat_*`), `load_dts`, and lossless widening (`DV-EVO-007`). |
| `EVO-04` | Net-new business concepts or relationships arrive (such as Wave 2 ESG). | Appends new Hubs and Links alongside locked entities with zero schema break. |
| `EVO-05` | Regulated PII columns require selective masking or erasure. | Isolates sensitive fields into `sat_*_pii` for selective crypto-shredding or redaction. |
| `EVO-06` | Extra columns widen a sealed feed such as `sub_advisor_code`. | Blocks in-place column mutation (`DV-EVO-006`) and splits companion `sat_*_ext_w2` epochs while freezing prior `hash_diff`s. |
| `EVO-07` | Downstream reporting needs faster multi-Satellite historical joins. | Rebuilds Zone 3 `pit_*` and `brg_*` indexes from immutable Zone 2 tables anchored on Ghost records (`1900-01-01`). |
| `EVO-08` | Analytical views evolve across engines and Iceberg tables. | Refreshes Zone 4 `vw_*` mart projections additively without rewriting historical tables or regressing Iceberg HWM `field_id`s. |

### Continuous Freshness Tracking

Every Workbench panel and API read endpoint checks a `FreshnessEnvelope` (`FRESH` or `STALE`) across five inputs: `ontology`, `source_profile`, `glossary`, `preferences`, and `settings` (`compute_wave_input_provenance`). When upstream metadata drifts after synthesis, quick-waivers fail cleanly with `422 VERIFICATION_GATE_FAILED` until the Vault rebuilds.

## 5. 10k-Table Scale, :memory: Sample-Row Proof & 11 Targets

Enterprise catalogs can span thousands of tables. Open-DV keeps both interactive browser views and LLM synthesis responsive by partitioning warehouse roles into five zones and capping every graph slice and DuckDB sandbox run.

[diagram:zones-z0-z4]

### Five-Zone Warehouse Topology

| Zone | Physical Objects | Governance Role |
| --- | --- | --- |
| Z0 · Bronze & Reference | `brz_*`, `ref_*` | Immutable source mirrors plus static reference tables such as `ref_investment_discretion`. |
| Z1 · Staging | `staging.stg_*` views | Normalizes whitespace/case, flattens arrays/structs via `LateralUnnestSpec` & `StructuredExtractSpec`, applies `-1:^^` and `-2:^^` sentinels, attaches `BKCC`, and computes Algorithm A.5 hashes. |
| Z2 · Raw Vault | `hub_*`, `lnk_*`, `sal_*`, `hal_*`, `sat_*`, `mas_*`, `esat_*`, `sat_*_pii` | Append-only system of record honoring `INV-05`, nested `StructType` payloads, and mandatory `DV-AP-009` / `DV-STR-021` separation for PII attributes. |
| Z3 · Business Vault | `pit_*`, `pit_lnk_*`, `brg_*`, `bv_sat_*`, `vw_<esat>_intervals` | Hub/Link Point-in-Time indices, multi-hop and bounded recursive `hal_*` BOM bridges, and `BusinessRuleSatSpec` policy metrics—strictly excluding `sat_*_pii` and guarding against Z0/Z1 bypasses (`EVAL-AST-01`). |
| Z4 · Information Mart | `information_mart.vw_*` views | Consumption projections joining natural keys, decoded lookups, and Z3 metrics without binary hashes or PII. |

### Nested, Hierarchical & Business Vault IR

- **Nested StructType and collection types.** `StructType`, `ArrayType`, and `MapType` (`models/_portable_type_parser.py`) preserve nested semantics across all 11 targets (native structs/rows/tuples in SQL engines plus Iceberg `StructType` and Parquet schemas) and serialize deterministically via RFC 8785 JCS before Alg A.5 hashing.
- **Declarative Zone-1 flattening.** `StagingViewSpec` accepts SQL-injection-free `LateralUnnestSpec` (compiling to `CROSS`/`LEFT LATERAL UNNEST`, `LATERAL FLATTEN`, `LATERAL VIEW EXPLODE`/`POSEXPLODE`, `OPENJSON`, or `ARRAY JOIN` across 8 SQL dialects) and `StructuredExtractSpec` (`JSON_PATH` / `STRUCT_FIELD`), verified statically by `_ast_z1_z3_rules.py`.
- **Link-PITs and cycle-safe recursive BOM Bridges.** `PitBridgeSpec` supports `root_entity_kind="LINK"` (`pit_lnk_*`) to align multi-Satellite non-transactional Links, and bounded recursive `hal_*` BOM Bridges (`recursive_hal_link`, `max_recursion_depth` in `1..32`) compiled via `_recursive_bridge_dml.py` using `WITH RECURSIVE` (or T-SQL `WITH`), zero-key filtering, and `|hex|` `_visited_path` cycle prevention across all 8 SQL dialects.
- **11-target BusinessRuleSatSpec and EVAL-AST-01.** `BusinessRuleSatSpec` (`bv_sat_*` in `models/business_vault.py`) replaces hand-written Zone-3 SQL with a typed `BusinessExprNode` AST (`ColRefExpr`, `LiteralExpr`, `BinaryArithExpr` with `DIV_SAFE`, `CoalesceExpr`, `CaseWhenExpr`, `CastExpr`) compiled across 8 SQL dialects, dbt, Iceberg, and Parquet (`_business_sat_compiler.py`) while `_ast_bv_and_zone_rules.py` (`EVAL-AST-01`) blocks any Zone-0 Bronze or Zone-1 Staging bypass into Z2/Z3/Z4 objects.

### Scaling Mechanics for Large Catalogs

- **Cursor-paginated read slices.** Queries `project.sqlite` server-side via `service/workflows/_visibility_ontology.py` and `service/workflows/_visibility_vault.py` with `PageMeta` limits (`<= 200`) and 3-hop neighborhoods (`<= 60` nodes), keeping every HTTP payload under `150 KB` (while standalone `constraints/` and `scoring/` Layer-2 engines power `GET /vault/constraints`, `GET /vault/score`, and `POST /vault/score/brief`).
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

To surface those risks before they freeze, Open-DV pairs a deterministic Python scanner (`scan_fragility_surface` in `src/opendv/constraints/surface.py`) with an isolated, zero-tool frontier critic agent (`@dv-horizon-critic`, Gate `V8`, running on `ModelTier.FRONTIER_CRITIC`).

[diagram:horizon-breakage]

### Future-Wave Breakage Classes (Deterministic `BRK-01..07` + V8 / Scoring `BRK-08`)

Rather than asking an LLM to hallucinate vague architectural advice, `scan_fragility_surface` and the deterministic constraints engine (`src/opendv/constraints/engine.py`) evaluate `BRK-01..07` (including `BRK-02b`) across concrete schema vectors—`hub_bks`, `candidate_alt_bks`, `link_arities`, `single_active_sats`, `narrow_numeric_cols`, and `bitemporal_gaps`—while Gate `V8` and 6-pillar scoring (`scoring/_role_maps.py`) additionally cover `BRK-08` (PII boundary exposure):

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

- **Absorbed natively filter.** Never penalizes additive extensions that Data Vault 2.0 absorbs cleanly in Wave 2+ (`sat_*_ext`, `sal_*` crosswalks, `sat_*_pii`, `EVO-02`, and `EVO-06`); records them in `absorbed_natively`.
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
    "Additional ESG columns on existing filings absorb cleanly via sat_holding_ext_w2 (EVO-06).",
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

When Bucket B triggers an `S6-06` hold (`POST /api/v1/projects/{id}/runs/{rid}/horizon`), the steward picks `Accept` or `Steer` (plus optional `Revert` of a prior steer), and can also ratify entity-scoped Horizon trade-offs in `Lock-In & Constraints` via `POST /api/v1/projects/{id}/vault/horizon/ratify`:

- **Accept.** Records the ruling in `HorizonAssumptionSpec` (`horizon_assumptions`) and suppresses duplicate questions across reruns using canonical `(brk_code, entity_name, column_name)` or entity-scoped `entity_names` keys.
- **Steer.** Snapshots `pre_steer_fallback_certified_ir`, applies the steered operator through at most one post-steer `V8` re-score (logging `steering_score_before` / `steering_score_after`), and re-certifies every rule in `L1–V6`.
- **Revert.** Restores the exact `pre_steer_fallback_certified_ir` snapshot immediately with zero re-synthesis cost if steered changes are declined.
- **Anchor Promotion & Opt-In Brief.** `_v8_anchor.py` validates quote/IR/ontology anchors before promoting `PromotedConstraintFinding` items into `constraints/horizon_v8.py`, while `POST /api/v1/projects/{id}/vault/score/brief` (`pre_seal_brief_cache` in `runtime.sqlite` v5) generates on-demand plain-English pre-seal executive briefs.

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
| `carbon_intensity_tco2e_per_musd` | `400.22` (`CVX`, `HARD_BREACH`) | Bound to `ENG` rule threshold `> 350.0` | `hub_stewardship_case` | `bv_sat_holding_rules` breach flag |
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

Under `LOCK-W001`, Gate `V5` blocks in-place table edits cleanly (`DV-EVO-006`). Instead, `WaveMigrator` emits additive `+W002` and `+W003` tables (`sat_holding_ext_w2` at `epoch=2` via `EVO-06`, `sal_issuer_lei` bridging US CUSIPs to EU LEIs via `EVO-02`, and bi-temporal `sat_fund_nav` via `EVO-03`) so auditors can query both initial closes and restated balances at any point in time:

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
- **Scoped MCP capabilities.** `opendv mcp serve` restricts exposed tools by profile (`project`, `state`, `parsing`, `analysis`, `all`) and capability tier (`read_only`, `agent_stage`, `steward_full`), rejecting out-of-scope mutations with `403 CAPABILITY_DENIED`.

## 9. Architectural Trade-Offs & Non-Goals

Every platform trades short-term convenience for long-term reliability. Open-DV accepts four deliberate constraints so downstream teams gain deterministic behavior:

| Design Choice | Alternative Rejected | Trade-Off Accepted | Guarantee Preserved |
| --- | --- | --- | --- |
| IR-first compilation (`VaultSchemaIR`) + AST emitters | Direct LLM-authored dbt Jinja or Snowflake DDL | New Vault patterns update both Pydantic schemas and `sql_compiler/` emitters. | Structural elimination of delimiter bugs, dialect drift, and `UPDATE`/`DROP` edits. |
| Companion `EXT` and `SAL` tables | In-place `ALTER TABLE ADD COLUMN` | Multi-wave Z3/Z4 views left-join companion `sat_*_ext_vN` and `sal_*` tables. | Preserves historical `SAT_HASH_DIFF` hashes and Iceberg `field_id` locks without backfills. |
| Ephemeral `:memory:` DuckDB probing | Dry-running retries on production cloud clusters | Local proofs cannot detect live warehouse RBAC errors pre-deployment. | Sub-second offline verification (`512 MB` `DuckDbProverAdapter` Gate `V6` / `128 MB` `sample_proof.py`) without exposing production credentials. |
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
