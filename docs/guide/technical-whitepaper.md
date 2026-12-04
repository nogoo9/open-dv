# Open-DV Technical Whitepaper

## Abstract

Open-DV V2 replaces monolithic prompt-to-DDL code generation with a **formally verified, multi-graph compiler architecture** for Data Vault 2.0. By strictly decoupling semantic business concepts (`Graph A`), profiled physical sources (`Graph B`), and a storage-neutral physical vault plan (`Graph C: UniversalVaultSchemaIR v2.0`), Open-DV guarantees deterministic structural correctness, reproducible cross-dialect compilation across 11 targets, and non-destructive Day-2 schema evolution.

## 1. Three-Graph Separation & 5-Layer Downward DAG

Open-DV enforces strict boundaries across both semantic modeling graphs and Python package layers (`src/opendv/`):

- **Graph A (`GraphAOntology`):** Canonical business concepts, relationships, enumerations, `table_bindings`, `key_authority_tier`, and verbatim `DocumentCitationRef` / `ExternalMcpEvidenceRef` provenance. Zero SQL identifiers or physical storage assumptions appear in Graph A.
- **Graph B (`SourceProfile` & `DocumentMap`):** Physical catalog metadata (`ColumnProfile`, format shape, surrogate scores, PK containment overlaps, up to 5 masked sample values) alongside PII-redacted page maps (`PageTextView.masked_text`) gated by explicit page-level OCR consent (`approved_scan_pages`).
- **Graph C (`CertifiedVaultIR` v2.0):** Zero-SQL deterministic specification across Zones `Z0–Z4` (Bronze, Staging with Hash Recipes, Raw Vault Hubs/Links/Satellites, Business Vault PIT/Bridges, and Information Marts), plus Zero-Key (`-1` Unknown, `-2` Error) and Ghost seed contracts.

[diagram:five-layer-dag]

All Python code obeys a strict downward acyclic dependency graph verified statically in CI:

1. **Layer 1 (`opendv.models`):** `StrictModel(extra="forbid")` DTOs, RFC 8785 JCS canonical hashing (`sha256_jcs`), and closed `ErrorCode` catalog (`36` typed error codes).
2. **Layer 2 (`opendv.project`, `opendv.storage`, `opendv.agents`, `opendv.verifier`):** Sibling domain subsystems—SQLite WAL project/runtime persistence (`project.sqlite` vs ephemeral `.runtime/runtime.sqlite`), dialect lowers, SQLGlot compiler & entity-scoped DDL, DuckDB prover (`duckdb_prover.py` & `:memory:` `sample_proof.py`), agent harness adapters, and symbolic `V1–V6b` verification gates.
3. **Layer 3 (`opendv.grounding`, `opendv.parsing`, `opendv.modeling`):** FIBO/Glossary grounding engines, deterministic PDF/DOCX/Markdown extraction with sticky `do_not_send_to_agent` privacy redaction, and the **3-Loop CEGAR** Data Vault synthesizer.
4. **Layer 4 (`opendv.service`):** Single authoritative workflow facade (`OpenDVService`), paginated read models, freshness derivation (`build_input_provenance`), key-hint checks, and SSE telemetry adapters.
5. **Layer 5 (`opendv.api`, `opendv.cli`, `opendv.mcp_server`):** Thin HTTP routes (`/api/v1/...`), unified `opendv` CLI (`84` subcommands), and `opendv mcp serve` exposing zero business logic.

## 2. Three-Tier Key Authority & BKCC Resolution

Cross-source entity integration requires deterministic Business Key Collision Code (`BKCC`) governance before hashing any Hub key:

| Tier | Policy | BKCC Strategy | Collision Risk |
| --- | --- | --- | --- |
| `TIER_1_GLOBAL_STANDARD` | Industry-wide unique identifiers (LEI, ISIN, CUSIP, ISO country) | Shared canonical `'GLOBAL'` literal | Global natural merge across all sources |
| `TIER_2_ENTERPRISE_SOR` | Enterprise master or system-of-record IDs | Dynamic source-column or SOR BKCC | Scoped to enterprise authority |
| `TIER_3_LOCAL_SOURCE` | Local operational sequence or vendor IDs | Mandatory per-source `source_id` BKCC literal | Prevents false key collisions across feeds |

Hash recipes (`HashRecipeSpec`) are synthesized purely symbolically in Graph C (`HUB_HK`, `LINK_HK`, `SAT_HASH_DIFF`) with deterministic uppercase trimming, coalesce sentinels (`UNKNOWN`, `-1`, `-2`), and canonical delimiter separation before being lowered per SQL dialect.

## 3. 3-Loop CEGAR Synthesis & Verification Stack

The Vault synthesizer (`opendv.modeling`) runs an iterative **Counterexample-Guided Abstraction Refinement (CEGAR)** loop paired with deterministic verification gates:

[diagram:cegar-3loop]

- **Verification Gates (`V1–V6b`):**
  - `V1`: Source column 100% accounting & triage closure (`MODELED`, `SYSTEM_METADATA`, `SYSTEM_SURROGATE_DROPPED`, `OMITTED_INTENTIONALLY`).
  - `V2`: Hub/Link/Satellite structural completeness (`HUB_HK`, `LINK_HK`, `SAT_HASH_DIFF`, BKCC rules, planned concept exclusion).
  - `V3`: Link participant typing, role uniqueness, degenerate keys, and Hub-to-Hub referential closure.
  - `V4`: PII containment (`sat_*_pii` isolation) and document provenance rules.
  - `V5`: Cross-zone naming, monotonic `IRField.field_id`, and identifier byte-length compliance (`postgres` 63 B, `redshift` 127 B, `sqlserver_fabric` 128 B, etc.).
  - `V6`: Real runtime DuckDB execution (`DV-DYN-001..015`) validating idempotency (`2x` re-run count stability), zero-key (`-1`/`-2`) seeding, ghost rows, `SAT_HASH_DIFF` delta suppression, and PII redaction. Results persist in `runtime.sqlite` (`wave_verify_receipts`).
  - `V6b`: Structural anti-pattern linter (`DV-AP-001..011`) requiring Steward-signed `AntiPatternJustification` waivers on fresh waves before certification.
- **Opt-In Tier-B Horizon Review (`V8`):** Evaluates temporal & structural extension hypotheses against `CERTIFIED` or `CERTIFIED_FAST` models without forcing unrequested rewrites.
- **The 15 Non-Negotiable Invariants:** Include zero Hub descriptive attributes (`INV-05`), mandatory Sat split (`STANDARD` vs `PII`), immutable sealed waves, fail-closed PII redaction before agent calls (`FR-INT-02`), single active job fencing (`409 PROJECT_JOB_ACTIVE`), and deterministic `sha256_jcs` provenance tracking.

## 4. Day-2 Wave Evolution & `EVO-01..08` Guarantees

Sealed waves freeze active `ontology_rev_id`, `active_vault_ir_rev_id`, and `EvolutionLockSpec` pins inside `project.sqlite`. Opening **Wave N+1** computes constraint fragility across `UNIQUE_KEYS`, `NULLABILITY`, `FOREIGN_KEYS`, and `INCREMENTAL` boundaries while enforcing eight structural absorption guarantees (`EVO-01` through `EVO-08`):

- New sources attach new raw Satellites (`EVO-01`) or feed existing Hubs without altering Hub surrogate keys (`EVO-02`).
- Existing Hub keys, Link participant signatures, and `IRField.field_id` monotonic ordering stay locked (`EVO-03`, `EVO-04`).
- Multi-active Satellites (`EVO-05`), Effectivity Satellites (`EVO-06`), Pit/Bridge extensions (`EVO-07`), and additive Information Mart columns (`EVO-08`) evolve forward safely with explicit wave-delta badges (`+W00N`).

Every read lens computes a canonical `FreshnessEnvelope` (`FRESH` vs `STALE` with explicit drifted axes such as `ontology`, `source_profile`, `glossary`, `preferences`, `settings`) via `compute_wave_input_provenance`. Inline waivers reject stale waves (`422 VERIFICATION_GATE_FAILED`) until the Vault is rebuilt.

## 5. 10k-Table Scale, `:memory:` Sample-Row Proof & 11 Targets

To remain responsive at 10,000+ source tables and thousands of concepts, Open-DV never transfers monolithic JSON bundles into the browser shell:

- **Cursor Pagination & Raw Projection (`_visibility_ontology.py` / `_visibility_vault.py`):** Concept catalogs, entity catalogs, 3-hop lineage graphs (`<= 60` nodes), and rule scorecards slice directly with server-side filters and `PageMeta` facets (`<= 150 KB` per HTTP response).
- **Entity-Scoped DDL (`entity_ddl.py`):** Compiles a single Hub, Link, Satellite, Staging, or Mart entity on demand across 8 dialects without full-project recompilation.
- **Bounded `:memory:` DuckDB Sample-Row Proof (`sample_proof.py`):** Executes a dependency-closed sub-slice (`<= 20` tables, `<= 15` rows per table, `128 MB` memory limit, `10s` interrupt timer) inside an isolated `:memory:` DuckDB connection. It projects masked real sample rows (`<MASKED_PII>`) or deterministic synthetic edge data (`-1`, `-2`, Ghost), traces row linkage across `Z0 -> Z4`, and caches results in `runtime.sqlite` (`sample_proof_cache`) with zero writes to `project.sqlite`.
- **Target Compilation (`v7`):** Certified IR lowers cleanly to `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt` (`automate_dv` 0.11.x with 8 selectable SQL dialects).
