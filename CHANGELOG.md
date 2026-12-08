# Changelog

All notable **application and platform code changes** to `open-dv` (`src/opendv/`, `web/`, `schemas/v2/`, and runtime dependencies or packaging) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to Semantic Versioning / PEP-440 (`X.Y.Z` or prereleases `X.Y.ZaN`, `X.Y.ZbN`, `X.Y.ZrcN`).

> **Scope Note:** Website-only updates (`apps/opendv-website/` — blog posts, tutorials, diagrams, copy) and pure documentation or agent-rule edits deploy continuously via GitHub Pages (`.github/workflows/pages.yml`) on push to `main`. They do **not** require a package version bump, a `CHANGELOG.md` release entry, or a git tag.

## [Unreleased]

### Added

- Vendor-neutral Data Vault 2.0 modeling skill (`.agents/skills/data-vault-2-modeling/`) and bundled public skill integration across wheel packaging (`opendv/skills/`), CLI (`opendv skills list|export`, `opendv model spec --part skill [--topic]`, `92` subcommands across `14` groups), read-only MCP resources (`opendv://skills/...`), `RemediationHint.skill_ref`, and bounded Mode-2 CEGAR repair-turn guidance (`<= 400` tokens on turns `k >= 2`).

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
