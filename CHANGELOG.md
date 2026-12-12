# Changelog

All notable **application and platform code changes** to `open-dv` (`src/opendv/`, `web/`, `schemas/v2/`, and runtime dependencies or packaging) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to Semantic Versioning / PEP-440 (`X.Y.Z` or prereleases `X.Y.ZaN`, `X.Y.ZbN`, `X.Y.ZrcN`).

> **Scope Note:** This changelog is strictly product-scoped (`src/opendv/`, `web/`, `schemas/v2/`, and runtime packaging). Website-only updates (`apps/opendv-website/`), test-suite refactors, documentation consolidation, and agent-rule updates are recorded separately in [`docs/ENGINEERING_CHANGELOG.md`](docs/ENGINEERING_CHANGELOG.md) and deploy continuously without a product bump or git tag.

## [Unreleased]

## [2.1.2] - 2026-12-12

### Changed

- **Runtime Dependencies & OpenAPI Contracts (`pyproject.toml`, `web/package.json`, `schemas/v2/openapi.json`):** Upgraded Python runtime floors (`duckdb>=2.0.1`, `sqlglot>=30.38.0`, `pydantic>=2.14.4`, `pyyaml>=6.0.4`, `fastapi>=0.165.1`, `uvicorn>=0.55.0`, `python-multipart>=0.0.34`, `liteparse>=2.22.0,<2.23`, `httpx>=0.29.0`, `typer>=0.29.3`, plus optional `databricks-sql-connector>=4.10.0`, `anthropic>=2.17.0`, and `google-genai>=3.7.0`), upgraded Web Workbench dependencies (`@xyflow/react@^13.0.3`, `elkjs@^0.12.2`), and regenerated `schemas/v2/openapi.json` (`"format": "binary"` on multipart file upload fields) and `web/src/api/types.generated.ts`.

### Fixed

- **Extracted Evidence Detail Cache Race (`web/src/components/ExtractedEvidenceTree.tsx`):** Updated `detailCacheRef.current` synchronously before clearing `inflightRef` so rapid expand/collapse interactions do not trigger duplicate `getOntologyConceptDetail` requests.
- **Web Workbench Accessibility & Lint Compliance (`web/src/`):** Replaced non-semantic labeled containers with `<section>`, added explicit `role="note"` / `role="document"` and roving `tabIndex` on `role="treeitem"` rows, replaced array-index keys with deterministic content-occurrence keys, and simplified the nested attribute guard in `src/opendv/service/_mcp_concept_binding_guard.py`.

## [2.1.1] - 2026-12-12

### Fixed

- **Cold-Start Glossary Isolation (`src/opendv/grounding/providers/glossary/knowledge_source.py`, `src/opendv/service/workflows/_ontology_knowledge_ctx.py`):** Added `GlossaryKnowledgeSource.empty()` and updated `build_reference_knowledge_source()` so unpinned `"arbitrary"` and `"glossary"` projects start with a zero-term knowledge source instead of silently loading the bundled SaaS `example_glossary.yaml`.
- **Semantic Scan Query-Term Tokenization (`src/opendv/service/workflows/_semantic_scan_helpers.py`):** Tokenized multi-word anchor labels via `_extract_subtokens()` before invoking `expand_query_terms()`, eliminating single-character slicing during deterministic table decode.
- **Critic IR Visibility (`src/opendv/modeling/_prompt_helpers.py`):** Extended `_compact_ir()` to surface Hub `bkcc_*` and `survivorship_priority`, Link `participant_details`, `driving_hub`, `degenerate_keys`, and `attributes`, plus `reference_tables` and `pit_bridges` (with `hops`) to Gates `V7` and `V8`.
- **Sharded Merge & Frozen Shared-Hub Integrity (`src/opendv/verifier/_l1_shard_triage.py`, `src/opendv/modeling/_sharding_helpers.py`, `src/opendv/modeling/_sharding.py`):** Preserved per-table composite business-key `pk_ord` order in `merge_draft_shards()`, replaced tied `_SAT_KIND_PRIORITY` ranks with a strict total order, computed and passed `boundary_neighbors_by_shard` for cross-shard halo filtering, and wired `validate_frozen_shared_hub_keys()` via `enforce_frozen_shared_hub_keys()`.
- **Post-Steer Gate `V7` Ratchet (`src/opendv/modeling/horizon.py`, `src/opendv/modeling/_horizon_helpers.py`, `src/opendv/modeling/engine.py`, `src/opendv/modeling/review.py`):** Re-runs Gate `V7` (`evaluate_v7_and_v6b()`) after `Bucket A` structural rewrites pass deterministic `V1–V6b` checks, tripping the `hq-v8-regression` ratchet on `V7` score drops below `v7_floor` and propagating updated `v7_verdict` results back to `DVModelingResult`.

## [2.1.0] - 2026-12-11

> Consolidates and supersedes prereleases `2.1.0rc1` and `2.1.0rc2`.

### Added

- **Generalized Cross-Domain Unstructured Document Enrichment (`#269`, `src/opendv/grounding/unstructured/`, `src/opendv/service/workflows/_doc_enrichment.py`):** Adds a knowledge-first `"document_scan"` Stage-2 phase (`0` LLM calls when no docs are attached) with a Precedence Ladder, heading-less topical sliding windows, soft table-to-document pooling with shared `cross_cutting_blocks`, Data-First 4-Gate Enforcement (`ONT-AP-001..003` Stage-2 synchronous staging with `--ontology-waivers` + Gate-`V6b` `ONT-AP-001..005`), bounded `browse_documents` MCP (`<= 4` calls) and Mode-1 `opendv ontology docs {sections,search,read}` browsing, atomic non-MCP `agy` `post_pin_digest` gating, and deterministic Checks 1–5 prose-vs.-schema contradiction staging (`PROSE_SCHEMA_CONTRADICTION` + hard-blocked `PII_DISMISSAL`).
- **Structured-Anchored Retrieval & Provenance Enrichment (`ConceptAttribute`, `OntologyRelationship`, `OntologyEnumeration`):** Anchors PDF, `.docx`, and Markdown retrieval via `ClusterAnchorInventory` queries (cryptic DDL stem expansion, safe non-PII enum literals, sidecar/catalog comments, explicit blind spots, and cross-cluster stubs) over a cached `DocumentBlockIndex` of `ParsedDocumentIR` blocks (`<= 48 KiB`), extends `36`-op `OntologyDelta` provenance (`description`, `synonyms`, `source_citations`), and exposes `--enrichment-deltas`, `--doc`, `--approved-scan-pages`, `--query-terms`, and `--steward-control structural|all|off` plus `_compact_ont()` (`src/opendv/modeling/_prompt_helpers.py`) Stage-3 handoffs.
- **Unified Layer-2 Gate `V4` & Privacy Hardening (`src/opendv/verifier/_citation_verify.py`):** Unifies span resolution, PDF newline/hyphen snap-back, `approved_scan_pages` OCR gating, ISO-13616 / ISO-7064 Mod-97 IBAN validation (`is_valid_iban()`), email/chat speaker-attribution splitting, `find_pii_spans()` / `<MASKED_PII>` overlap rejection, Wave `N+1` `EvolutionLockSpec` advisories, and hard-blocked agent `is_pii=False` downgrades.
- **Stage 1 Multi-File Upload Queue, Local OCR & Catalog:** Bounded `Stage1JobManager` concurrent ingestion queue with store-owned SSE (`/stage1/jobs/events`), eager local Tesseract OCR (`OcrPageReceipt`, `auto_approve_ocr`), server-paginated `/evidence/catalog` powering `Sources` and `Catalog`, and bidirectional Stage 1 vs. Stage 2/3 `409 PROJECT_JOB_ACTIVE` mutual exclusion.
- **Stage 2 Business Concepts Governance, Glossary Editor & `TermHint` Tooltips:** Lazy-loaded CodeMirror 6 YAML editor paired with a live CST-parsed `GlossaryVisualView`, `100%` column accountability commit gate (`ONT_EVO_CONTRACT_VIOLATION`), `StagedCandidateSpec` confirmation, `TermHint` plain-English UI tooltips, and the offline **Ontology Lifecycle Glossary** tab (`/guide?tab=glossary` compiling `glossary.json`).
- **Stage 3 Live Modeling Visibility, Generalized Interrupts & Decisions:** Bounded `ModelingProgressPayload` telemetry and `LiveModelingProgressPanel`, read-only `Z0–Z4` run preview (`/runs/{rid}/preview`, `RUNTIME_USER_VERSION = 4`), unified `@ship-vault` + `V7` `HIGH_LOCK_IN` `ClarificationQuestion` interrupts (`max_interrupt_rounds` `0..4`), persisted `ArtifactKind.MODELING_DECISION` (`Decisions` tab, Stage 4 rebuild cue, sealed-wave `ACTIVE` pinning), and deterministic `V1–V6` vs. `V6b` gate attribution.
- **Bundled Data Vault 2.0 Agent Skills & CLI/MCP Surface:** Vendor-neutral DV 2.0 skills packaged into the wheel (`opendv/skills/`), CLI (`opendv skills list|export`, `opendv model spec --part skill [--topic]`, `100` leaf subcommands across `14` top-level entries), read-only MCP resources (`opendv://skills/...`), `RemediationHint.skill_ref`, and bounded Mode-2 repair-turn guidance.
- **PyPI Packaging (`open-dv-py`) & Offline Portability:** Renamed PyPI distribution to `open-dv-py` (retaining `opendv` module/CLI), bundled prebuilt Web Workbench static assets and SHA-256 verified `tiktoken` `cl100k_base` BPE vocabulary, and configured PyPI OIDC Trusted Publishing in `.github/workflows/workflow.yml`.

### Fixed

- **Stage 2 Discovery-to-Commit Column Bindings (`#267`):** Format-agnostic `AP-12` enumeration guard with `ONT-AP-002` parity, deterministic BK hold re-entry and `AddConcept` binding backfill, compiled-draft `POST /ontology/accountability` preview parity, and tabular manual bind + `user_excluded` controls.
- **Stage 3 DV 2.0 Verifier & DuckDB Prover Parity (`#265`):** Resolved 9 DV 2.0 parity gaps across `hint_survey` `P4` ranking, `DV-DYN-004` CDC remediation, `DV-DYN-006`/`007` completeness & Pass-2 RI superseding, `Alg A.4` `>= 5`-Hub mega-link splits, `DV-AP-012` `MAS` exclusion, composite `driving_keys` `ESAT_INTERVALS`, `estimate_sat_write_amplification()`, `locks`/`physical_aliases` forwarding, and skill `antipattern-catalog.md` parity.
- **Script Deletion, Citation Safety & SSE Telemetry:** Hardened Windows read-only safe removal (`_rmtree_win_safe`), CodeQL cleanup guards, null-safe optional attribute description checks during citation verification, SSE reload hydration, post-hold/horizon/hint SSE reconnect, and sharded turn accounting.

## [2.0.0] - 2026-12-06

### Added

- Clean-sheet 5-layer DAG architecture in `src/opendv/` (`models`, `project`, `grounding`, `parsing`, `sources`, `verifier`, `storage`, `modeling`, `agents`, `service`, `api`, `cli`) backed by architectural boundary and `< 5,000`-token module checks.
- Layer-2 `opendv.project` state engine (`SqliteProjectStore` in `.opendv/projects/<id>/project.sqlite`, `SqliteRuntimeStore` in `.runtime/runtime.sqlite`), wave sealing, and portable `.opendv.zip` v2 bundles (`core_project_state` default).
- Two-module ontology grounding engine (`src/opendv/grounding/`) with bundled FIBO Pack v2 (`2,240` classes, `767` properties, `942` individuals across `9` modules), `GlossaryKnowledgeSource`, Module 1B unstructured grounding, cold-start arbitrary-domain glossary bootstrap, and composite PK/FK containment discovery.
- Stage-1 local unstructured parsing engine (`src/opendv/parsing/`) supporting `.pdf`, `.docx`, `.md`, and `.txt` via `liteparse`, `python-docx`, and Pillow/OCR redaction with span-grounded citations.
- Data Vault 2.0 Modeling Engine (`src/opendv/modeling/`) and symbolic verifier (`src/opendv/verifier/`): Mode-1 stateless verification and Mode-2 bounded 3-Loop CEGAR (`L1`, `V1`–`V6`, `V6b` anti-patterns `DV-AP-001..012`, `V7` advisory critic, `V8` Horizon Critic `BRK-01..08`), proved against an in-memory DuckDB sandbox (`src/opendv/storage/prover/`).
- `11` deterministic Stage-4 SQL and project emitters (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`).
- Unified `opendv` CLI (`84` subcommands across `13` groups), FastAPI REST + W3C SSE API (`:8420`), unified stdio MCP server (`opendv mcp serve`), and exported contracts under `schemas/v2/` (`cli-spec.json`, `error-codes.json`, `openapi.json`, `baseline-digests.json`).
- React 19 4-Stage Web Workbench (`web/`): Projects Landing, Day-2 Project Hub, Stages 1–4 (`Setup`, `Concepts`, `Vault`, `Export`) with `Guided ⇄ Observatory`, `Budget Meter`, `Run Explorer`, built-in `/guide`, and Models/Secrets settings (including Bedrock environment support).
- Static documentation and engineering blog microsite (`apps/opendv-website/`) deployed via `.github/workflows/pages.yml`.

### Security & Governance

- Fail-closed loopback binding guard on `opendv serve` (exit code `40` unless `--allow-remote-unauthenticated`), OS keyring secret storage (`KeyringSecretStore`), Win32 binary-SID / POSIX `0600`/`0700` ACLs, `.opendv.zip` anti-zip-slip and anti-zip-bomb guards, SSRF/path-escape guards, and CodeQL custom path-guard extension pack.
- Pre-LLM PII taint suppression (`pii_core.sanitize_untrusted_text()`, `ColumnShapeStats.pii_suppressed`, `sat_*_pii` isolation) and `"draft_glossary"` quarantine until human confirmation.
