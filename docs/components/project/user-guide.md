# Open-DV Project State User Guide (`opendv.project`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Design:** [`project-state-component.md`](../../designs/project-state-component.md) · **Full CLI Reference:** [`16-cli-reference.md`](../../16-cli-reference.md)

The Open-DV Project State Component (`src/opendv/project/` + Layer-4 `OpenDVService` & `service/bundles/` + Layer-5 CLI/REST/MCP surfaces) provides ACID per-project SQLite WAL persistence, explicit multi-wave sealing (`OPEN -> SEALED`), volatile runtime lease/event coordination, portable `.opendv.zip` v2 archives, and least-privilege `opendv mcp serve` access across Windows and POSIX hosts.

## Table of Contents

1. [Big Picture: 5-Layer Architecture, Split Stores & Lock Hierarchy](#1-big-picture-5-layer-architecture-split-stores--lock-hierarchy)
2. [Choosing Your Workflow](#2-choosing-your-workflow)
3. [Prerequisites & Setup](#3-prerequisites--setup)
4. [Complete Configuration & Parameter Reference](#4-complete-configuration--parameter-reference)
5. [Step-by-Step Worked Examples (Concrete Inputs & Outputs)](#5-step-by-step-worked-examples-concrete-inputs--outputs)
6. [Privacy, Locking, Provenance & Retention Rules](#6-privacy-locking-provenance--retention-rules)
7. [Troubleshooting Common Errors & Remediation Rules](#7-troubleshooting-common-errors--remediation-rules)

---

## 1. Big Picture: 5-Layer Architecture, Split Stores & Lock Hierarchy

### 1.1 Where `opendv.project` Sits in the 5-Layer DAG

```text
Layer 5: cli / api          (Typer CLI 76 subcommands, FastAPI REST :8420, unified stdio opendv mcp serve)
   │
Layer 4: service            (OpenDVService, streaming .opendv.zip v2 bundles/, Steps 1-7 workflows; zero sqlite3)
   │
Layer 3: agents | modeling  (Step 4/6 agent orchestration & DV 2.0 CEGAR modeling; never imports opendv.project)
   │
Layer 2: project            <── THIS COMPONENT: ProjectService, ProjectStore (13), RuntimeCoordinationStore (16)
         │  peers: sources | grounding | parsing | verifier | storage (ZERO cross-imports with project)
Layer 1: models             (project_spi.py, _security_guards.py, 36 ErrorCodes, ProblemDetails.context, DTOs)
```

```mermaid
flowchart LR
    CALLER["Layer 5: CLI / REST / MCP<br/>(opendv project, :8420, mcp serve)"] --> SVC["Layer 4: OpenDVService<br/>+ Streaming Bundles v2"]
    SVC --> PS["Layer 2: ProjectService<br/>(Lock Order + Epoch Fencing + Wave Core)"]
    PS -->|"Durable (5 tables)"| DB1[".opendv/projects/&lt;id&gt;/project.sqlite<br/>+ sources/&lt;sid&gt;/&lt;rev&gt;/"]
    PS -->|"Volatile (4 tables)"| DB2[".opendv/.runtime/runtime.sqlite<br/>+ .runtime/projects/&lt;id&gt;/targets/"]
```

### 1.2 Split Durable vs. Volatile Storage & Lock Hierarchy

- **Durable Per-Project State (`.opendv/projects/<project_id>/project.sqlite`, `5` tables):**
  - `projects`: Head pointers (`open_wave_id`, `latest_sealed_wave_id`, `active_ontology_rev_id`, `active_vault_ir_rev_id`), `settings_snapshot_json`, `lease_fence_epoch`, and `deleting_at` tombstone.
  - `waves`: Ordered `OPEN` / `SEALED` wave lifecycle (`wave_1..N`, partial unique index enforcing `<= 1` `OPEN` wave, `certification_status`, `frozen_consent_json`, `sealed_at`).
  - `wave_pinned_revisions`: Immutable bindings `(wave_id, revision_id, role, source_id)` with indexed `source_id` lookups.
  - `sources`: Attached source metadata, sanitized `connector_config_json`, `active_profile_rev_id`, `active_doc_map_rev_id`, and `approved_scan_pages_json`.
  - `artifacts`: Typed revision envelopes across `22` closed `core.*` `ArtifactKind`s (`content_sha256` JCS digest, `input_provenance_json`, `is_active`, immutable `sources/<source_id>/<revision_id>/<safe_filename>` attachments).
- **Volatile Workspace Coordination (`.opendv/.runtime/runtime.sqlite`, `4` tables):**
  - `leases`: Bounded-TTL `active_job_lease`, exclusive `duckdb_write`, and shared `duckdb_export_read` rows (`< 1 ms` `list_active_leases()`).
  - `control_signals`: Ordered run signals (`pause`, `hint`, `raise-budget`, `accept-best`) polled by `WHERE seq > ?`.
  - `run_events`: `RunStreamEvent` log frames pruned automatically past `10,000` rows per run (`seq > 10_000 and seq % 100 == 0`).
  - `run_state_records`: Volatile `run_state`, `run_checkpoint`, `attempt_snapshot`, and `cegar_result` payloads.
  - `.opendv/.runtime/projects/<project_id>/`: Disposable proving samples, DuckDB databases, and Step-7 compiled `targets/`.
- **Global Lock Order:** Every cross-store critical section acquires mutexes strictly in order: `.opendv/.locks/_registry.lock -> .opendv/.locks/<project_id>.lock -> project.sqlite -> runtime.sqlite`.

---

## 2. Choosing Your Workflow

| Surface | Entry Point | Primary Capabilities | Default Safety |
| :--- | :--- | :--- | :--- |
| **Unified CLI (In-Process or `--api-url`)** | `uv run opendv project ...`, `vault ...`, `storage ...` | Full project init, settings (`--pref`, `--hints-*`, `--proving-*`), `wave {list,show,seal}`, `lease {list,release}`, `verify`, `export`/`import`, `doctor`. | `strict` path containment, `allow_corrupt=False`, explicit sealing only. |
| **FastAPI Loopback REST (`:8420`)** | `/api/v1/projects/{id}/...` | `GET .../waves`, `GET .../waves/{wid}`, `POST .../waves/{wid}/seal`, `GET .../leases`, `DELETE .../leases/{key}`, `POST .../verify`, streaming bundle `GET .../bundle`. | Loopback open access (`D18`), `StrictModel` `extra="forbid"`, `ProblemDetails` with `context`. |
| **Unified Stdio MCP Server** | `uv run opendv mcp serve` | `--profile project\|state\|parsing\|all` x `--capability read_only\|agent_stage\|steward_full` + `opendv://` resources. | Fail-closed `--profile project --capability read_only`; PII/OCR masked, `<= 64 KB` responses. |
| **Python Layer-2 / Layer-4 SPI** | `OpenDVService` or `ProjectService` | Embedded backend automation via `ProjectStore` (`13` methods) and `RuntimeCoordinationStore` (`16` methods). | Mandatory `required_lease_epoch`, JCS digest verification, `?mode=ro` reads. |

---

## 3. Prerequisites & Setup

Verify workspace health, active leases, degraded directories, and obsolete root SQLite detection using `opendv doctor`:

```bash
uv sync
uv run opendv --json doctor
```

If an older workspace still contains a legacy `.opendv/project.sqlite` file at the `.opendv/` root, `DoctorResponse.project_store.obsolete_root_sqlite` reports `true` so you can archive or remove legacy state before initializing projects under `.opendv/projects/<id>/`.

---

## 4. Complete Configuration & Parameter Reference

### 4.1 Project, Wave, Lease, Verify & Settings CLI Commands

| Command | Key Flags / Arguments | Behavior |
| :--- | :--- | :--- |
| `opendv project init` | `--project ID`, `--namespace NS`, `--starter-pack\|--workspace-seed\|--baseline` | Creates `.opendv/projects/<id>/project.sqlite` with initial `OPEN` `wave-1`. |
| `opendv project settings set` | `--project ID`, `--harness-provider`, `--cegar-policy`, `--v7-critic-tier`, `--dbt-sql-dialect`, `--secret-precedence`, `--discovery-mode`, `--max-turns`, `--max-tokens`, `--timeout-seconds`, `--model-override`, `--clear-model-override`, `--clear`, `--pref KEY=VAL`, `--hints-file PATH`, `--hints-text STR`, `--proving-sample-rows N`, `--real-row-proving/--no-real-row-proving` | Atomically updates execution, modeling (`ModelingPreferences`), hints (`<= 1,500` tokens), and Step-2/3 proving flags (`settings project-set` is retired). Modeling edits clear open-wave certification until re-verified. |
| `opendv project verify` | `--project ID` | Runs `PRAGMA quick_check`, `PRAGMA foreign_key_check`, wave invariants, JCS digest checks on every artifact, and attachment SHA-256 verification. |
| `opendv project delete` | `--project ID`, `[--allow-corrupt]` | Rejects live leases (`409 PROJECT_JOB_ACTIVE`), tombstones `deleting_at`, quarantines to `.trash-<uuid>`, and purges `.runtime/` rows & files. `--allow-corrupt` quarantines even when `project.sqlite` is missing or `SQLITE_CORRUPT` (never bypassing `SQLITE_BUSY`). |
| `opendv project wave list` | `--project ID` | Lists `WaveRecord[]` ordered by `wave_number`. |
| `opendv project wave show` | `--project ID`, `--wave WAVE_ID` | Returns `WaveDetailResp` (`wave` + `pinned_revisions[]`). |
| `opendv project wave seal` | `--project ID`, `[--wave WAVE_ID]` | Explicitly seals a `CERTIFIED` `OPEN` wave after validating `InputProvenance` against active inputs (`409 REVISION_CONFLICT` on drift, `422 VERIFICATION_GATE_FAILED` if not `CERTIFIED`). |
| `opendv project lease list` | `--project ID` | Lists currently live leases from `.opendv/.runtime/runtime.sqlite`. |
| `opendv project lease release` | `--project ID`, `--lease-key KEY`, `[--reason TEXT]` | Force-releases a stalled lease, bumps `lease_fence_epoch` on `active_job_lease`, and records `core.audit_log`. |
| `opendv project export` | `--project ID`, `--out ZIP`, `[--full-demo]` | Acquires shared `duckdb_export_read` and streams `.opendv.zip` v2 (`64 KB` chunks; `--full-demo` adds raw sources & `targets/duckdb_local/`). |
| `opendv project import` | `BUNDLE_ZIP`, `[--conflict fail\|rename\|replace]`, `[--trust-workspace]` | Single-handle `O_NOFOLLOW` streaming import (`MAX_BUNDLE_ENTRIES=500`, `<= 250 MB`, JSON depth `<= 64`, inner JCS verification, `target_manifest.json` schema validation). |

### 4.2 Multi-Wave Lifecycle, `--wave` Targeting & `--seal` Flags

| Operation | Wave Targeting (`--wave` / `wave_id`) | Post-Seal Behavior (`open_wave_id is None`) |
| :--- | :--- | :--- |
| `source attach`, `source reattach`, `ontology construct`, `ontology commit`, `vault build` | Optional `--wave`: targets `OPEN` wave by default; targeting a `SEALED` wave fails with `409 WAVE_SEALED` (or `409 SOURCE_COMMITTED_IN_VAULT` on locked deletes). | Untargeted governed writes **lazily auto-open Wave `N+1`** inside `ProjectService`, inheriting active `source_profile`, `document_map`, `source_attachment`, `ontology`, `evolution_lock`, and `concept_memory` pins. |
| `vault waive`, `vault horizon` | Optional `--wave`: targets the active `OPEN` wave. | Fails closed with `422 VERIFICATION_GATE_FAILED` (`no_open_wave`); interactive hold/waiver actions never auto-open a wave. |
| `vault build --seal` | Optional `--wave`, `--seal` | Preflight-rejects `fast`/`symbolic_only` with `422 VERIFICATION_GATE_FAILED`; on `CERTIFIED` non-hold completion, seals the wave atomically. |
| `vault verify`, `vault ir` | Optional `--wave` | Reads open wave by default or specified sealed wave; `vault verify` validates `InputProvenance` freshness. |
| `storage compile`, `storage regenerate` | Optional `--wave` | Non-sealing `storage compile` falls back to `latest_sealed_wave` IR when no open-wave IR exists. |
| `storage migrate --seal` | Optional `--wave`, `--seal` | Preflights `CERTIFIED` status, holds `active_job_lease` + `duckdb_write`, and seals the wave atomically inside one `.locks/<id>.lock` scope. |

### 4.3 Unified Stdio MCP (`opendv mcp serve`) Surface Matrix

`opendv mcp serve [--profile project|state|parsing|all] [--capability read_only|agent_stage|steward_full] [--project ID] [--transport stdio] [--allow-root DIR] [--allow-unredacted|--no-allow-unredacted] [--max-inline-bytes 65536] [--spill-dir DIR]`

- **Defaults:** `--profile project --capability read_only --transport stdio` (fail-closed least privilege).
- **Tool Counts (`37` unique tools across the `3` surfaces; `3` shared read tools `project_get`, `source_list`, `evidence_tables_index`):**

| `--profile` | `--project` Rule | Parsing Flags (`--allow-*`, `--max-inline-bytes`, `--spill-dir`) | `read_only` | `agent_stage` | `steward_full` |
| :--- | :--- | :--- | :---: | :---: | :---: |
| `project` | **Required** | **Forbidden** (`SYNTAX_INVALID_ARGUMENT`) | `9` tools | `13` tools | `17` tools |
| `state` | Optional (`project_list` omitted when set) | **Forbidden** (`SYNTAX_INVALID_ARGUMENT`) | `10` (`9` pinned) | `10` (`9` pinned) | `17` (`16` pinned) |
| `parsing` | **Forbidden** (`SYNTAX_INVALID_ARGUMENT`) | Allowed (`--allow-unredacted` requires `steward_full`) | `6` tools (`MODEL_EGRESS`) | `6` tools (`MODEL_EGRESS`) | `6` tools (unredacted if `--allow-unredacted`) |
| `all` | **Required** (`project_list` omitted) | Allowed (`--allow-unredacted` requires `steward_full`) | `21` active tools | `25` active tools | **`36` active tools** |

- **Capability Tiers:**
  - `read_only`: Read/validate/search/verify tools + bounded `storage_query` + `6` redacted parsing tools + `opendv://` resources.
  - `agent_stage`: Adds `concept_memory_update`, `ontology_construct`, `vault_build` (without `seal=True`), and `storage_compile`. Raw `artifact_put` and `state` mutations remain blocked (`403 CAPABILITY_DENIED`).
  - `steward_full`: Unlocks all `17` lifecycle tools (including `seal=True`), all `17` state tools (including `artifact_put` validated against Layer-1 `StrictModel` + server JCS, `wave_seal`, `lease_release`, `project_init`/`delete`/`import`, `settings_patch`), and `--allow-unredacted` on parsing tools. Never bypasses `409 WAVE_SEALED`, CAS, active leases, or PII/path guards.
- **Bounds & `opendv://` Resources:** Tool inputs cap at **`2 MB`** (`2,097,152` bytes); paginated collections (`artifact_list` default `limit=50`, max `200`, opaque `base64url` `cursor`), `storage_compile`, `artifact_get`, and `resources/read` enforce a **`<= 64 KB`** (`65,536` bytes) JSON response cap (returning `{truncated: true, total_bytes, sha256, summary, hint}` or `SpilloverRef` in `--spill-dir` for parsing outputs). `resources/list` emits `<= 25` concrete URIs separately from `5` `resources/templates/list` patterns (`opendv://projects/{project_id}`, `.../waves`, `.../waves/{wave_id}`, `.../artifacts/{kind}/{key}`, `.../sources`).

### 4.4 Canonical `ArtifactKind` Governance Policies (`22` Closed `core.*` Kinds)

| `ArtifactKind` | Scope | Mutability | Binary? | Export Policy | Sealed Wave Policy |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `core.ontology`, `core.vault_ir`, `core.evolution_lock`, `core.horizon_assumption` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.source_profile`, `core.document_map`, `core.catalog_descriptions` | `source` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.source_attachment` | `source` | `immutable` | `True` | `full_demo` | `freeze` |
| `core.concept_memory` | `project` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.project_glossary` | `project` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.glossary_draft`, `core.glossary_patch` | `project` | `mutable` | `False` | `never` | `freeze` |
| `core.staged_candidate`, `core.ontology_proposal` | `wave` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.vault_waiver`, `core.ontology_waiver` | `wave` | `append_only` | `False` | `core_project_state` | `freeze` |
| `core.target_manifest` | `wave` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.grounding_receipt` | `wave` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.target_config`, `core.audit_log` | `project` (`mutable` / `append_only`) | `mutable` / `append_only` | `False` | `core_project_state` | `append_only` |
| `core.ocr_receipt`, `core.mcp_receipt` | `source` / `run` | `append_only` | `False` | `core_project_state` | `append_only` |

*(Unregistered kinds fail closed with `400 SYNTAX_INVALID_ARGUMENT` carrying `context={"artifact_kind": ...}`. Disposable Step-7 SQL/dbt/Parquet outputs are never stored in `project.sqlite`; they live in `.opendv/.runtime/projects/<id>/targets/`.)*

---

## 5. Step-by-Step Worked Examples (Concrete Inputs & Outputs)

### 5.1 Multi-Wave Project Lifecycle, Settings, Seal & Bundle Round-Trip

```bash
# 1. Initialize project, configure modeling flags & hints, and verify integrity
uv run opendv --json project init --project am_demo --namespace asset_management --starter-pack multi_asset_ibor
uv run opendv --json project settings set --project am_demo --pref multi_source_hub_strategy=unified_canonical_when_same_arity --hints-text "IBOR is authoritative for position quantities." --proving-sample-rows 200 --real-row-proving
uv run opendv --json project verify --project am_demo

# 2. Attach sources, inspect waves, and explicitly seal Wave 1 after CERTIFIED build
uv run opendv --json source attach --project am_demo --kind csv --uri data/public_am/sec_13f_holdings.csv
uv run opendv --json project wave list --project am_demo
uv run opendv --json project wave show --project am_demo --wave wave-1
uv run opendv --json vault build --project am_demo --policy balanced --seal --wait

# 3. Export portable core bundle vs. full demo bundle, then import with rename
uv run opendv --json project export --project am_demo --out am_demo.core.opendv.zip
uv run opendv --json project export --project am_demo --out am_demo.full.opendv.zip --full-demo
uv run opendv --json project import am_demo.core.opendv.zip --conflict rename
```

Sample `project verify` response (`data` excerpt):

```json
{
  "project_id": "am_demo",
  "ok": true,
  "integrity_ok": true,
  "checked_revisions": 4,
  "checked_attachments": 1,
  "checked_pins": 3,
  "errors": []
}
```

### 5.2 Unified Stdio MCP Launch & Lease Recovery Runbook

```bash
# Least-privilege read-only state inspector (no project pinned -> 10 read tools + resources)
uv run opendv mcp serve --transport stdio --profile state --capability read_only

# Full steward session combining project, state, and parsing tools (36 active tools)
uv run opendv mcp serve --transport stdio --profile all --capability steward_full --project am_demo --allow-root data/public_am

# Inspect and force-release a stalled lease with audit trail
uv run opendv --json project lease list --project am_demo
uv run opendv --json project lease release --project am_demo --lease-key active_job_lease:am_demo --reason "manual_crash_recovery"
```

### 5.3 Embedded Python `ProjectService` Usage

```python
from pathlib import Path
from opendv.models import ProjectSettingsSnapshot
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore

home = Path(".opendv")
project_store = SqliteProjectStore(home)
runtime_store = SqliteRuntimeStore(home)
svc = ProjectService(project_store, runtime_store, opendv_home=home)
try:
    view = svc.init_project("demo_proj", "asset_management", ProjectSettingsSnapshot())
    report = svc.verify_project(view.project_id)
    assert report.ok is True
finally:
    svc.close()
```

---

## 6. Privacy, Locking, Provenance & Retention Rules

- **Layer-5 PII & OCR Consent Masking:** `project` and `state` MCP serializers filter `core.source_profile` samples (`sample_values`, `top_value_frequencies`, `observed_enum_values`), raw `connector_config` secrets, `core.mcp_receipt` SQL queries, and unapproved scanned pages in `core.document_map` / `core.ocr_receipt` against live `SourceSummary.approved_scan_pages` (`OPEN`) or `WaveRecord.frozen_source_consent` (`SEALED`). `core.source_attachment` and `core.target_config` return metadata only; plaintext secret keys in `target_config` are rejected.
- **Cross-OS Lock & Liveness Hardening:** Ephemeral SQLite connections enforce `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, and `?mode=ro` non-creating reads with locked `PRAGMA wal_checkpoint(TRUNCATE)` fallback. Cross-host lease checks pair `<OS_USER_STATE>/opendv/host_id` with tri-state `ALIVE | DEAD | INACCESSIBLE` OS process probes (`EPERM`/`WinError 5` never auto-evicts live remote/elevated processes).
- **Bundle & Path Guards:** Both `project/_os/` and `service/bundles/` consume `opendv.models._security_guards` (`O_NOFOLLOW`, `stop_roots`, NTFS reparse/symlink ancestor blocking, `MAX_BUNDLE_ENTRIES = 500`, `<= 250 MB` uncompressed, `<= 100x` ratio, JSON depth `<= 64`, `target_manifest.json` binary exemption).
- **Retention & Startup Sweeps:** `ProjectService` sweeps `.trash-*`, `.staging-*`, `.backup-replace-*`, and orphaned `<OS_USER_STATE>/opendv/parse_spill` directories older than `1` hour on startup; `run_events` automatically prunes past `10,000` rows per run; `delete_project` removes `PROVING_SALT_<project_id>` from `KeyringSecretStore`.

---

## 7. Troubleshooting Common Errors & Remediation Rules

Open-DV defines **`36` closed `ErrorCode`s** (`8` `CliExitCode`s) with structured `ProblemDetails.context` and `remediation`:

| `ErrorCode` | HTTP / Exit | Root Cause | Operator Runbook / Resolution |
| :--- | :---: | :--- | :--- |
| **`WAVE_SEALED`** | `409` / `4` | Targeted a `SEALED` wave or pinned revision with a `freeze`-policy write/delete. | Omit `--wave` so governed writes lazily open Wave `N+1`, or inspect pins via `opendv project wave show --project <id> --wave <wid>`. |
| **`CAPABILITY_DENIED`** | `403` / `2` | MCP tool (`artifact_put`, `wave_seal`, etc.), cross-project ID, or `--allow-unredacted` blocked by active `--capability`. | Re-launch `opendv mcp serve` with `--capability agent_stage` (typed staging) or `--capability steward_full` (steward writes/unredacted reads). |
| **`PROJECT_JOB_ACTIVE`** | `409` / `4` | Active `active_job_lease`, `duckdb_write`, `duckdb_export_read`, `SQLITE_BUSY`, or `stale_lease_epoch` blocks mutation (`ProblemDetails.context` includes `lease_key`, `holder_pid`, `host_id`, `expires_at`). | Wait for the running job to finish, or if the worker crashed, verify via `opendv project lease list --project <id>` and release via `opendv project lease release --project <id> --lease-key <key> --reason "..."`. |
| **`REVISION_CONFLICT`** | `409` / `4` | CAS `expected_revisions` / `base_revision_id` mismatch or `InputProvenance` drifted between `vault build` and `wave seal`. | Re-run `vault build` (or re-fetch latest ontology/artifacts) before sealing or committing. |
| **`SOURCE_COMMITTED_IN_VAULT`** | `409` / `4` | Attempted to delete or break-reattach a source bound by locked `evolution_locks` / sealed wave. | Keep the locked source attached and attach a new source or additive wave extension instead. |
| **`UNSAFE_WAL_FILESYSTEM`** | `400` / `2` | `OPENDV_HOME` resolves onto `NFS`, `SMB`/`CIFS`, `9P`, `DRIVE_REMOTE`, `UNC`, or WSL2 `/mnt/`. | Move `OPENDV_HOME` onto a local filesystem supporting POSIX/Win32 advisory locks and SQLite WAL. |
| **`ARCHIVE_SECURITY_VIOLATION`** | `422` / `2` | Symlink/reparse traversal, depth `> 64`, `> 500` entries, `.runtime`/`.trash-` prefix, or invalid `target_manifest.json` schema in `.opendv.zip`. | Export a clean archive with `opendv project export` and inspect `opendv project verify` on the source workspace. |
| **`INTERNAL_SERVER_ERROR`** *(Corrupt Project)* | `500` / `1` | `project.sqlite` is missing or `SQLITE_CORRUPT` (`DoctorResponse.project_store.degraded_projects`). | Inspect `opendv --json doctor`; quarantine unrecoverable directories via `opendv project delete --project <id> --allow-corrupt` and re-import from `.opendv.zip`. |
