# Changelog

All notable **application and platform code changes** to `open-dv` (`src/opendv/`, `web/`, `schemas/v2/`, and runtime dependencies or packaging) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to Semantic Versioning / PEP-440 (`X.Y.Z` or prereleases `X.Y.ZaN`, `X.Y.ZbN`, `X.Y.ZrcN`).

> **Scope Note:** This changelog is strictly product-scoped (`src/opendv/`, `web/`, `schemas/v2/`, and runtime packaging). Website-only updates (`apps/opendv-website/`), test-suite refactors, documentation consolidation, and agent-rule updates are recorded separately in [`docs/ENGINEERING_CHANGELOG.md`](docs/ENGINEERING_CHANGELOG.md) and deploy continuously without a product bump or git tag.

## [Unreleased]

## [2.1.0rc2] - 2026-12-10

### Added

- **Structured-Anchored Unstructured Document Enrichment (`src/opendv/grounding/unstructured/`, `src/opendv/service/workflows/_doc_enrichment.py`):** Anchors PDF, `.docx`, and Markdown retrieval directly onto profiled structured catalogs via 4-signal `ClusterAnchorInventory` queries (cryptic DDL stem expansion, safe non-PII low-cardinality enum literals, sidecar/catalog comments, explicit structural blind spots, and cross-cluster table stubs) over a cached `DocumentBlockIndex` of intact `ParsedDocumentIR` structural blocks (`<= 48 KiB` packets wrapped in `<untrusted_document_evidence>`).
- **Attribute, Relationship & Enumeration Provenance Enrichment:** Adds `description`, `synonyms`, and `source_citations` to `ConceptAttribute` and `source_citations` to `OntologyRelationship` and `OntologyEnumeration` (cutting over pinned starter packs and `schemas/v2/` contracts cleanly), extends `UpdateAttributeMetadata` / `AddSourceCitation` / `UpdateRelationshipMetadata` within the `36`-op `OntologyDelta` algebra, and preserves `HUMAN_ONLY_OPS` by solving wide-table entity splits in pre-projection enrichment ordering.
- **Unified Layer-2 Gate `V4` & Privacy Hardening (`src/opendv/verifier/_citation_verify.py`):** Unifies citation span resolution, PDF newline/hyphen snap-back, `block.spans` narrowing, `approved_scan_pages` OCR gating, and `find_pii_spans()` / `<MASKED_PII>` overlap rejection across Mode-1 CLI, Stage 2 commits, and Stage 3 Gate `V4`, while enforcing `EvolutionLockSpec` advisories for Wave `N+1` `UpdateAttributeMetadata(is_pii=True)` collisions and hard-blocking agent `is_pii=False` downgrades.
- **Steward Control Tiers, Mode-1 Enrichment CLI & Compact Stage-3 Handoff:** Lifts the `--profile` + `--doc` mutual exclusion in `opendv ontology ground`, adds `--enrichment-deltas`, `--doc`, `--approved-scan-pages`, and `--steward-control structural|all|off` (`structural` default single-pass risk-tiering) across `opendv ontology ground|project|construct` and `ground_documents(cluster_id, table_ids)`, and upgrades `_compact_ont()` in `src/opendv/modeling/_prompt_helpers.py` to strip raw `source_citations`/`external_mappings` while forwarding truncated concept descriptions, `key_authority_patterns`, governance metadata, and modeling-significant cluster-scoped attributes to `@ship-vault`.

### Fixed

- **Hardened Script Deletion & Enrichment Citation Safety (`scripts/vendor_fibo_archive.py`, `src/opendv/service/workflows/_doc_enrichment_verify.py`):** Preserves Windows read-only safe removal (`_rmtree_win_safe`) alongside `CodeQL` cleanup guards and null-safe optional attribute description checks during citation verification.

## [2.1.0rc1] - 2026-12-09

### Added

- **Stage 1 Multi-File Upload Queue, Local OCR & Catalog:** Bounded `Stage1JobManager` concurrent ingestion queue with store-owned project SSE (`/stage1/jobs/events`), eager local Tesseract OCR (`OcrPageReceipt`, retroactive `auto_approve_ocr`, and `/system/doctor` `parsing_capabilities`), server-paginated `/evidence/catalog` powering the two-tab `Sources (N)` and `Catalog (T tables · D docs)` UI, and bidirectional Stage 1 vs. Stage 2/3 `409 PROJECT_JOB_ACTIVE` mutual exclusion.
- **Stage 2 Business Concepts Governance & Glossary Editor:** Lazy-loaded CodeMirror 6 YAML editor paired with a live CST-parsed side-by-side Glossary Visual Preview (`GlossaryVisualView`), `100%` column accountability commit gate (`ONT_EVO_CONTRACT_VIOLATION`) with four-state column exclusions, isolated tentative `r8` confirmation via `StagedCandidateSpec`, multi-run staged-op deduplication, focused concept graph inside Ontology Explorer, and live `DiscoveryProgressPayload` SSE telemetry.
- **Stage 3 Live Modeling Visibility, Generalized Interrupts & Decisions:** Bounded `ModelingProgressPayload` live telemetry and collapsible `LiveModelingProgressPanel`, read-only `Z0–Z4` run preview (`GET /api/v1/projects/{project_id}/runs/{rid}/preview`, `run_draft_previews` table, `RUNTIME_USER_VERSION = 3`), unified `@ship-vault` + `V7` `HIGH_LOCK_IN` `ClarificationQuestion` interrupts (`max_interrupt_rounds` `0..4`, default `2`), persisted `ArtifactKind.MODELING_DECISION` (`Decisions` tab, Stage 4 rebuild cue UI, REST/CLI CRUD, sealed-wave `ACTIVE` pinning, and Wave `N+1` inheritance), and deterministic `V1–V6` vs. `V6b` gate-conflict attribution.
- **Bundled Data Vault 2.0 Agent Skills & CLI/MCP Surface:** Vendor-neutral Data Vault 2.0 modeling skill (`.agents/skills/data-vault-2-modeling/`) and bundled public skill integration across wheel packaging (`opendv/skills/`), CLI (`opendv skills list|export`, `opendv model spec --part skill [--topic]`, `97` leaf subcommands across `14` top-level entries), read-only MCP resources (`opendv://skills/...`), `RemediationHint.skill_ref`, and bounded Mode-2 CEGAR repair-turn guidance (`<= 400` tokens on turns `k >= 2`).
- **PyPI Packaging (`open-dv-py`) & Offline Portability:** Renamed the PyPI distribution package to `open-dv-py` (retaining the `opendv` import module and `opendv` CLI entrypoint), packaged prebuilt Web Workbench static assets across both wheel and source distributions, bundled the `tiktoken` `cl100k_base` BPE vocabulary with SHA-256 verified offline fallback, and configured PyPI OIDC Trusted Publishing in `.github/workflows/workflow.yml`.

### Fixed

- **Stage 2 Discovery-to-Commit Column Bindings (`#267`):** Format-agnostic `AP-12` enumeration guard with `ONT-AP-002` parity, deterministic business-key hold re-entry and LLM `AddConcept` binding backfill, compiled-draft `POST /ontology/accountability` preview matching commit gate semantics, and tabular non-BK manual bind + `user_excluded` controls.
- **Stage 3 DV 2.0 Verifier & DuckDB Prover Parity (`#265`):** Resolved 9 DV 2.0 parity gaps across `hint_survey` `P4` ranking/deduplication, `DV-DYN-004` bitemporal CDC remediation, per-edge `DV-DYN-006`/`007` completeness reporting + Pass-2 RI superseding, `Alg A.4` `>= 5`-Hub sparse mega-link splits, `DV-AP-012` `MAS` exclusion, composite `driving_keys` `ESAT_INTERVALS` projection, shared `estimate_sat_write_amplification()`, `locks`/`physical_aliases` forwarding through `eval_gate.py`/`storage_svc.py`, and skill `antipattern-catalog.md` parity.
- **Stage 3 SSE & Narrator Telemetry:** Fixed SSE `step6` reload hydration, post-hold/horizon/hint SSE reconnect, `run_id:seq` deduplication across runs, narrator stage label fallback, and sharded turn accounting.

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
