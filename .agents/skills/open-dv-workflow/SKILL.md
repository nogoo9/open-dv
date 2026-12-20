---
name: open-dv-workflow
description: >-
  Guides users and runs end-to-end Open-DV V2 workflows across the local 4-Stage
  Web Workbench (:8420), unified opendv CLI, and opendv mcp serve: starting
  loopback services, configuring harnesses/keyring secrets, attaching structured
  and PDF/note sources with local OCR, constructing and committing Graph A
  ontologies ("document_scan", FIBO Q&A, visual glossary), running the 3-Loop
  CEGAR Vault build with Budget Meter, /preview, Decisions, and Run Explorer,
  emitting Stage 4 (Step 7) SQL/dbt across 11 targets, and exporting .opendv.zip.
---

# Open-DV V2 End-to-End Workflow & Q&A Guide

## Overview

`open-dv-workflow` covers the unified **Open-DV V2** lifecycle across the Claude WCAG 2.1 AA **4-Stage Web Workbench (`http://127.0.0.1:8420`, `web/`)**, **`uv run opendv`** (`119` subcommands across `17` top-level entries, in-process or `--api-url http://127.0.0.1:8420`), and **`opendv mcp serve`** (`--profile project|state|parsing|analysis|all --capability read_only|agent_stage|steward_full`), plus bundled public skills (`opendv skills list|export`, `8` skills incl. `opendv-conformance`) *(for stateless `opendv model {spec, profile, verify, run}` agent workflows with zero `.opendv/` writes, see [opendv-modeling](../opendv-modeling/SKILL.md); for enterprise federation see [opendv-conformance](../opendv-conformance/SKILL.md))*:

1. **Setup, Health & Keyring Secrets (`Settings` & `Project Hub`)**: Start/probe loopback `opendv serve`, read offline docs at `/guide?tab=intro|whitepaper|glossary`, verify LLM providers (`agy`, `claude-cli`, `claude`, `gemini`) via `opendv --json doctor [--probe]`, verify/manage project leases (`opendv project verify`, `opendv project lease {list,release}`), configure user-global OS keyring secrets (`opendv secrets`), `CegarPolicy` presets / `stage1_max_concurrency` (`opendv settings`, `opendv project settings`), and follow structured `remediation.actions`.
2. **Stage 1 · Setup & Data (`/projects/:id/setup`)**: Initialize project-scoped state (`.opendv/projects/<id>/project.sqlite` with Merkle `entity_blobs` + `.opendv/.runtime/runtime.sqlite` `user_version = 6`, starter packs or workspace seeds, explicit wave sealing via `opendv project wave {list,show,seal}`), enqueue async multi-file uploads (`upload_ingest`), attach SQLite/DuckDB/CSV/Parquet/XLSX/Databricks/PDF/notes (supporting `--select-pattern`, `--exclude-pattern`, `--tables-manifest` for large schemas) with automatic PII detection and SSRF/path-escape guards, trigger local Tesseract OCR (`OcrPageReceipt`), and browse the paginated `Catalog` (`opendv source catalog` / `opendv source jobs list`).
3. **Stage 2 · Business Concepts (`/projects/:id/concepts`)**: Run agentic ontology discovery (`opendv ontology construct [--discovery-mode incremental_new] [--steward-control structural]`, structured `"document_scan"` + soft pooling + `Checks 1–6` contradiction cards), inspect local doc blocks via `opendv ontology docs {sections,search,read}`, exercise Ask FIBO Q&A + span citation resolution (`opendv ontology fibo-qa`), resolve Phase-A glossary holds (`opendv ontology glossary`) & clarification holds (`opendv ontology answer`), explore scalable visual glossary previews with inline `TermHint` tooltips, enforce the `100%` column accountability gate, edit CodeMirror YAML, and validate/commit CAS `36`-op `OntologyDelta`s (`opendv ontology commit`).
4. **Stage 3 · Vault Model & Proof (`/projects/:id/vault`)**: Preview delta-wave scope via `opendv vault build --explain-scope` (`--full-rebuild` override), build `VaultSchemaIR v2.0` (`opendv vault build [--policy balanced|fast|strict|symbolic_only] --wait`; omitting `--policy` inherits the active project `settings_snapshot`), watch live `ModelingProgressPayload` telemetry, read-only candidate IR `/preview`, and **`Budget Meter`** (`Turns · Tokens · Active Seconds`), inspect runs in **`Run Explorer`**, persist manual modeling overrides (`opendv vault decisions {list,create,revise,revoke}` / Decisions tab), resolve generalized interrupts & Steward Holds (`opendv vault hold`), waivers (`opendv vault waive`), and Horizon Critic reviews (`opendv vault horizon`), and inspect `Model Score` / `Lock-In & Constraints` tabs (`opendv score`, `opendv constraints`).
5. **Stage 4 · Compile & Export (`/projects/:id/export`)**: Compile & execute deterministic `5-Zone (Z0–Z4)` DDL/DML across `11` targets (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`), optionally emitting/running cost-fenced Step-7 Estate Verification SQL packs (`--include-estate-tests`, `--execute-estate-tests` locally on `duckdb_local`), managing multi-team federation (`opendv registry {init,status,verify,list,publish,propose,snapshot,diff}`, `opendv project mount {add,list,upgrade,diff}`), running read-only `opendv storage query`, sealing certified waves explicitly, and exporting/importing streaming `.opendv.zip` (`core_project_state` default, `<= 32 MiB` heap).
6. **Grounded Open-DV Q&A**: Answer architecture, DV 2.0 modeling/hashing, CLI, and troubleshooting questions strictly from verified in-repo specifications.

## Dependencies

- **`uv`**: Ensure `uv` is available on `PATH`. Execute every Python script and `opendv` CLI call via `uv run` (never bare `python` or `python3`).
- **`KeyringSecretStore` / env**: Configure provider API keys or catalog credentials via `uv run opendv secrets set <NAME> --prompt` (secrets are never written to `project.sqlite` or `.opendv.zip`).
- **`chrome-devtools`** *(plus built-in `browser` subagent)*: Use when verifying screens in `:8420` (`Project Hub`, `Setup`, `Concepts`, `Vault`, `Export`, `Run Explorer`, `Guide`, `Settings`), and with Remote Chrome in [youtube-uploader](../youtube-uploader/SKILL.md) for YouTube Studio uploads.

See [Web Workbench & Unified CLI Playbook](./references/ui_and_dual_cli_playbook.md), [Multi-Wave Evolution Continuation](./references/multi_wave_contract_continuation.md), and [Q&A Knowledge Index](./references/opendv_qa_knowledge_index.md).

## Quick Start

Start the loopback service and verify health + agent readiness:

```powershell
# Terminal 1 (from open-dv root) — loopback open access (zero login tokens)
uv run opendv serve --host 127.0.0.1 --port 8420

# Terminal 2 — run helper doctor writing JSON output to a file
uv run .agents/skills/open-dv-workflow/scripts/opendv_workflow.py doctor --output scratch/doctor.json
```

Initialize a project, attach a new wave source, and evolve `VaultSchemaIR v2.0`:

```powershell
# 1. List projects & latest Vault IR readiness
uv run .agents/skills/open-dv-workflow/scripts/opendv_workflow.py list-contracts --limit 20 --output scratch/projects.json

# 2. Attach new wave data into the project & inspect profiles
uv run .agents/skills/open-dv-workflow/scripts/opendv_workflow.py ingest-parse --project-id am_demo --file data/public_am/sec_13f_holdings.csv --limit 20 --output scratch/ingest.json

# 3. Run CEGAR Vault build and compile Step 7 storage DDL
uv run .agents/skills/open-dv-workflow/scripts/opendv_workflow.py evolve-vault --project-id am_demo --policy balanced --targets duckdb_local,dbt --output scratch/vault_run.json
```

## Utility Scripts

Helper scripts live in [scripts/opendv_workflow.py](./scripts/opendv_workflow.py) (using [scripts/opendv_api_client.py](./scripts/opendv_api_client.py) and [scripts/opendv_stage_commands.py](./scripts/opendv_stage_commands.py)). Commands write JSON via `--output <file>` and support `--limit`:

- `doctor [--probe] --output <file>`: Queries `GET /api/v1/system/doctor` (and with `--probe`, probes the active `harness_provider` via `POST /api/v1/agents/readiness/test` and merges the updated record + `remediation`).
- `configure-harness [--provider agy|claude-cli|claude|gemini] [--cegar-policy ...] [--v7-critic-tier FRONTIER_CRITIC|STANDARD_WORKER] [--dbt-dialect ...] [--max-turns N] [--max-tokens N] [--timeout-seconds N] --output <file>`: Validates and updates `PUT /api/v1/settings`.
- `list-contracts --limit <n> [--project-id <id>] --output <file>`: Lists projects (`GET /api/v1/projects`) and run summaries (`GET /api/v1/projects/{id}/runs`).
- `ingest-parse [--project-id <id>] [--domain-namespace <ns>] [--starter-pack-id <id>] [--kind ...] [--uri ...] [--file ...] [--note ...] --limit <n> --output <file>`: Initializes/attaches sources (`POST /api/v1/projects`, `POST .../sources`, `POST .../sources/upload`) and reads `/evidence/tables/index` & `/evidence/documents/map`.
- `discover-commit --project-id <id> [--discovery-mode incremental_new|incremental_reverify|full_rebuild] [--hint ...] [--fibo-question ...] [--export-format yaml|json|ttl] --output <file>`: Runs `POST .../ontology/construct` (omitting `discovery_mode` when unset so project `settings_snapshot` applies), optional `fibo-qa`, and ontology export.
- `evolve-vault --project-id <id> [--policy fast|balanced|strict|symbolic_only] [--targets duckdb_local,postgres,...] [--run-id <rid> --answers-json <file>] --output <file>`: Launches `POST .../runs` (omitting `policy` when unset so project `settings_snapshot.cegar_policy` applies), polls run state, submits Steward decisions (`POST .../decisions`), and compiles `POST .../storage/compile`.
- `explore-schema --project-id <id> [--sql "SELECT ..."] [--limit <n>] --output <file>`: Reads `GET .../vault/ir`, `GET .../storage/targets`, and executes guarded read-only `POST .../storage/query`.
- `export-logs-bundle --project-id <id> [--run-id <rid>] [--since-seq <n>] --limit <n> [--export-bundle-zip <path>] [--full-demo] --output <file>`: Fetches run logs (`GET .../runs/{rid}/logs`) and downloads portable `.opendv.zip` (`core_project_state` default, `--full-demo` optional).
- `search-docs --query "<terms>" --scope {all|docs|cli|api|design} --limit <n> --output <file>`: Searches V2 docs and schemas so every answer cites exact files and lines.

## Workflow & Guardrails

1. **Service & Secrets First**: Ensure `:8420` is reachable (`doctor`) and real provider auth is active; never bind `0.0.0.0` without `--allow-remote-unauthenticated` (`D18`, exit code `40`), and never expect a `--mode deterministic` UI toggle (`422 AGENT_NOT_CONFIGURED`).
2. **Structured `ProblemDetails.remediation` Handling**: Parse `remediation.summary` and `remediation.actions` verbatim from `CliEnvelope.problem.remediation`, HTTP `ProblemDetails.remediation`, `GET /api/v1/agents/readiness`, and `GET /api/v1/system/doctor` (`opendv --json doctor [--probe]`). Execute `actor: "agent"` (`requires_tty: false`) actions directly (e.g., `uv sync --extra sdk`, `uv run opendv settings set --harness-provider <target>`); never execute or fake `actor: "human"` actions (`requires_tty: true`, e.g., `claude auth login`, `agy`, `uv run opendv secrets set <KEY> --prompt`)—report the exact human command and never paste secrets into argv or chat.
3. **One Mutating Job Per Project (`409 PROJECT_JOB_ACTIVE`)**: SQLite WAL serializes active ontology/vault runs per project; inspect `Run Explorer` (`GET .../runs/{rid}/logs`) or send `POST .../controls` (`pause`/`raise-budget`) before starting another run.
4. **Zero-SQL `VaultSchemaIR v2.0` vs. Step 7**: Keep modeling additive across waves (`INV-01..06`, `EVO-01..08`), verify via `POST .../vault/verify`, and materialize DDL/SQL only via Step 7 (`POST .../storage/compile|migrate|regenerate`).
5. **Grounded Q&A**: Run `search-docs` across `DESIGN.md`, `docs/designs/`, `docs/29..32`, `docs/16-cli-reference.md`, and `schemas/v2/` before answering technical questions.
6. **Opinionated, Beginner-Friendly Output**: Lead every stage summary with a plain-English verdict (`Ready` / `Needs Your Decision` / `Blocked — Fix Required`), translate DV2 jargon with technical names in parentheses by default (switching to DV2 shorthand once the user uses it), cap tables at 5–8 rows (`+N more`), rank risks by business impact (*Hard to Undo* first), and close with 1–3 numbered next-step options (plus an optional `:8420` Web Workbench hint).
