# Open-DV v2.0.0 Changelog

**Released:** `2026-12-06` · Initial clean-sheet Open-DV V2 release.

```bash
pip install open-dv-py==2.0.0 && opendv serve
```

## Added

- **5-Layer Downward DAG Architecture (`src/opendv/`):** Strict dependency layers (`models`, `project`, `grounding`, `parsing`, `sources`, `verifier`, `storage`, `modeling`, `agents`, `service`, `api`, `cli`) enforced by import-boundary and `< 5,000`-token per-module checks.
- **Split SQLite State Engine & `.opendv.zip` Portability (`opendv.project`):** Durable per-project state in `SqliteProjectStore` (`.opendv/projects/<id>/project.sqlite`), ephemeral telemetry in `SqliteRuntimeStore` (`.runtime/runtime.sqlite`), sealed multi-wave locking, and `.opendv.zip` (`core_project_state`) project bundles.
- **Two-Module Ontology Grounding & Bundled FIBO Pack v2 (`src/opendv/grounding/`):** Bundled FIBO Pack v2 (`2,240` classes, `767` properties, `942` individuals across `9` modules), `GlossaryKnowledgeSource`, composite PK/FK containment discovery, cold-start `"arbitrary"` glossary bootstrapping, and span-grounded unstructured grounding.
- **Local Unstructured Parsing Engine (`src/opendv/parsing/`):** Native `.pdf`, `.docx`, `.md`, and `.txt` extraction via `liteparse`, `python-docx`, and Pillow/OCR redaction preserving character-span provenance.
- **3-Loop CEGAR Data Vault 2.0 Engine & DuckDB Sandbox (`src/opendv/modeling/`, `src/opendv/verifier/`):** Mode-1 stateless verification and Mode-2 bounded CEGAR (`L1` fixpoint codemods, `V1`–`V6` gates, `V6b` anti-patterns `DV-AP-001..012`, `V7` semantic critic, `V8` Horizon Critic `BRK-01..08`), verified in an in-memory DuckDB sandbox (`src/opendv/storage/prover/`).
- **11 Deterministic Stage-4 Emitters:** AST-compiled outputs across `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt` (`automate_dv`).
- **Unified CLI, REST/SSE API, MCP Server & Contract Exports (`schemas/v2/`):** `opendv` CLI (`84` subcommands across `13` groups), FastAPI REST + W3C SSE service (`:8420`), stdio MCP server (`opendv mcp serve`), and exported `cli-spec.json`, `error-codes.json`, `openapi.json`, and `baseline-digests.json`.
- **React 19 4-Stage Web Workbench (`web/`):** Projects Landing, Day-2 Project Hub, Stages 1–4 (`Setup`, `Concepts`, `Vault`, `Export`) with `Guided` / `Observatory` modes, `Budget Meter`, `Run Explorer`, offline `/guide`, and keyring-backed Models/Secrets settings.

## Security & Governance

- Fail-closed loopback binding guard on `opendv serve` (exit code `40` unless `--allow-remote-unauthenticated`).
- OS keyring secret storage (`KeyringSecretStore`), Win32 binary-SID / POSIX `0600`/`0700` file ACLs, `.opendv.zip` anti-zip-slip and anti-zip-bomb validation, SSRF/path-escape guards, and pre-LLM PII taint suppression (`pii_core.sanitize_untrusted_text()`, `sat_*_pii` isolation, `"draft_glossary"` quarantine).

## Related References

- [Open-DV v2.1.0 Changelog](/blog/v2-1-0-release/)
- [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/)
- [Open-DV Current System Architecture](/blog/architecture/)
