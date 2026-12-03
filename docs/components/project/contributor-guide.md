# Open-DV Project State Contributor Guide (`src/opendv/project/`)

> **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture Design:** [`project-state-component.md`](../../designs/project-state-component.md) · **Repo Constitution:** [`AGENTS.md`](../../../AGENTS.md)

This guide is for contributors modifying or extending **`src/opendv/project/`** (Layer 2) and its Layer-1 (`models/project_spi.py`, `_security_guards.py`, `errors.py`), Layer-4 (`service/bundles/`, `app_service.py`), and Layer-5 (`api/`, `cli/`, `web/`) integration surfaces.

## Table of Contents

1. [Architecture Position, SPIs & Layer-2 Import Contract](#1-architecture-position-spis--layer-2-import-contract)
2. [Module-by-Module Map (`21` Modules + Cross-Layer Touchpoints)](#2-module-by-module-map-21-modules--cross-layer-touchpoints)
3. [Key Design Principles & Non-Negotiable Invariants](#3-key-design-principles--non-negotiable-invariants)
4. [Common Extension Recipes](#4-common-extension-recipes)
5. [Local Verification & PR Checklist](#5-local-verification--pr-checklist)

---

## 1. Architecture Position, SPIs & Layer-2 Import Contract

`open-dv` enforces an acyclic **5-layer package DAG** checked statically by [`tests/architecture/test_import_contracts.py`](../../../tests/architecture/test_import_contracts.py):

```text
Layer 5: cli / api          (REST routes, Typer CLI _commands_project, stdio MCP; BANNED from opendv.project)
   │
Layer 4: service            (OpenDVService, bundles/ v2 codecs, workflows/*; ONLY caller of opendv.project; sqlite3 BANNED)
   │
Layer 3: agents | modeling  (Siblings; BANNED from opendv.project)
   │
Layer 2: project            <── THIS COMPONENT: ProjectService, ProjectStore (13), RuntimeCoordinationStore (16)
         │  peers: grounding | parsing | sources | verifier | storage (ZERO cross-imports with project)
Layer 1: models             (project_spi.py, _security_guards.py, errors.py, project.py, sources.py)
```

### Strictly Two `@runtime_checkable` SPI Protocols ([`src/opendv/project/spi.py`](../../../src/opendv/project/spi.py))

1. **`ProjectStore` (`13` methods):** `list_projects`, `get_project_view`, `list_wave_pins`, `get_artifact`, `list_artifacts`, `open_attachment`, `commit_changeset`, `replace_project`, `bump_lease_fence_epoch`, `mark_deleting_and_remove`, `verify_integrity`, `diagnostics`, `close`.
2. **`RuntimeCoordinationStore` (`16` methods):** `claim_lease`, `renew_lease`, `release_lease`, `list_active_leases`, `get_lease`, `append_control_signal`, `poll_control_signals`, `append_run_event`, `tail_run_events`, `upsert_run_state`, `get_run_state`, `list_run_states`, `runtime_project_dir`, `remove_runtime_project_dir`, `purge_project_runtime_state`, `close`.

### Exact Import Rules (`V2_LAYER_BANS`)

- **Allowed inside `src/opendv/project/`:** Python stdlib, `pydantic`, and `opendv.models.*` (plus `sqlite3` strictly inside `src/opendv/project/stores/`).
- **Subpackage isolation inside `src/opendv/project/`:**
  - `src/opendv/project/core`: bans `opendv.project.stores` and `sqlite3`.
  - `src/opendv/project/stores`: bans `opendv.project.core`.
  - `src/opendv/project/_os`: bans `opendv.project.core`, `opendv.project.stores`, `opendv.project.spi`, and `sqlite3`.
- **Reverse bans across the codebase:** `"opendv.project"` is banned in all `12` non-service entries (`models`, `grounding`, `grounding/kernel`, `grounding/structured`, `parsing`, `sources`, `verifier`, `storage`, `agents`, `modeling`, `api`, `cli`). Only `opendv.service` imports `opendv.project`, and `src/opendv/service` bans `"sqlite3"`.

---

## 2. Module-by-Module Map (`21` Modules + Cross-Layer Touchpoints)

### Inside `src/opendv/project/` (`21` Modules)

Every `.py` module below stays strictly below `5,000` `cl100k_base` tokens (`D16`):

| Module | Primary Responsibility | Key Entry Points & Symbols |
| :--- | :--- | :--- |
| [`__init__.py`](../../../src/opendv/project/__init__.py) | Public Layer-2 component facade | `ProjectService`, `ProjectStore`, `RuntimeCoordinationStore`, `SqliteProjectStore`, `SqliteRuntimeStore` |
| [`spi.py`](../../../src/opendv/project/spi.py) | Strictly two `@runtime_checkable` SPI protocols | `ProjectStore` (`13` methods), `RuntimeCoordinationStore` (`16` methods) |
| [`_os/__init__.py`](../../../src/opendv/project/_os/__init__.py) | OS safety primitives exports | Re-exports ACL, lock, and liveness helpers |
| [`_os/acl.py`](../../../src/opendv/project/_os/acl.py) | Win32 SID DACL / POSIX `0600`/`0700` ACLs & atomic writes | `set_owner_only_permissions`, `verify_owner_only_permissions`, `open_staged_file_no_follow`, `replace_with_retry`, `atomic_write_bytes`, `atomic_write_text` |
| [`_os/locks.py`](../../../src/opendv/project/_os/locks.py) | Cross-OS file mutexes with ABA eviction & `(st_dev, st_ino)` checks | `locked_file_access` (`409 PROJECT_JOB_ACTIVE` on lock timeout) |
| [`_os/proc_fs.py`](../../../src/opendv/project/_os/proc_fs.py) | Tri-state OS liveness probes & WAL FS safety checks | `ProcessLiveness`, `probe_process_liveness`, `local_host_id`, `check_wal_filesystem_safe`, `current_process_start_ts` |
| [`core/__init__.py`](../../../src/opendv/project/core/__init__.py) | Core package exports | `ProjectService`, `open_next_wave_if_needed`, `build_input_provenance` |
| [`core/service.py`](../../../src/opendv/project/core/service.py) | Backend-agnostic `ProjectService` orchestration & lock hierarchy | `ProjectService` (`project_lock`, `registry_and_project_lock`, `init_project`, `commit_changeset`, `seal_wave`, `claim_job_lease`, `verify_project`, `delete_project`, `replace_project`) |
| [`core/waves.py`](../../../src/opendv/project/core/waves.py) | Pure wave lifecycle, provenance & pin-inheritance policies | `open_next_wave_if_needed`, `build_input_provenance`, `compute_preferences_sha256`, `compute_settings_modeling_sha256` |
| [`core/_leases.py`](../../../src/opendv/project/core/_leases.py) | Job-lease fencing & `ProblemDetails.context` enrichment | `canonical_lease_key`, `preflight_commit_fencing`, `claim_lease_under_lock`, `renew_lease_under_lock`, `force_release_lease_under_lock`, `enrich_job_active_error` |
| [`core/_policies.py`](../../../src/opendv/project/core/_policies.py) | Closed `ArtifactKind` validation, JCS digest & sealed guards | `parse_artifact_kind`, `validate_and_normalize_artifact_op`, `validate_sealed_wave_and_source_guards`, `build_derived_heads_and_mutations` |
| [`core/_seal.py`](../../../src/opendv/project/core/_seal.py) | Wave sealing & project integrity orchestration under lock | `list_all_artifacts`, `seal_wave_under_lock`, `verify_project_under_lock` |
| [`core/_sweep.py`](../../../src/opendv/project/core/_sweep.py) | Startup cleanup of `> 1 h` stale staging/trash/spill dirs | `DEFAULT_SWEEP_AGE_SECONDS`, `sweep_stale_workspace_dirs` |
| [`stores/__init__.py`](../../../src/opendv/project/stores/__init__.py) | SQLite storage adapter exports | `SqliteProjectStore`, `SqliteRuntimeStore` |
| [`stores/sqlite.py`](../../../src/opendv/project/stores/sqlite.py) | Durable per-project `SqliteProjectStore` (`ProjectStore`) | `SqliteProjectStore` (`project.sqlite` WAL, `replace_project`, `commit_changeset`) |
| [`stores/runtime_sqlite.py`](../../../src/opendv/project/stores/runtime_sqlite.py) | Volatile workspace `SqliteRuntimeStore` (`RuntimeCoordinationStore`) | `SqliteRuntimeStore` (`.runtime/runtime.sqlite` + `.runtime/projects/<id>/`) |
| [`stores/_sqlite_ddl.py`](../../../src/opendv/project/stores/_sqlite_ddl.py) | `PROJECT_DDL` (`5` tables), `RUNTIME_DDL` (`4` tables) & `?mode=ro` | `PROJECT_DDL`, `RUNTIME_DDL`, `USER_VERSION = 1`, `run_ro_query`, `rw_transaction`, `map_sqlite_error` |
| [`stores/_sqlite_queries.py`](../../../src/opendv/project/stores/_sqlite_queries.py) | Read queries, `base64url` cursor paging & `verify_project_db` | `read_project_view`, `read_artifact`, `list_artifacts_page`, `read_wave_pins`, `verify_project_db` |
| [`stores/_sqlite_lifecycle.py`](../../../src/opendv/project/stores/_sqlite_lifecycle.py) | Quarantine deletion, `deleting_at` resume & diagnostics | `mark_deleting_and_remove_project`, `collect_store_diagnostics`, `populate_staged_project` |
| [`stores/_sqlite_mutations.py`](../../../src/opendv/project/stores/_sqlite_mutations.py) | Atomic SQLite writes, attachment staging & CAS checks | `apply_project_head_updates`, `apply_wave_mutations`, `apply_source_mutations`, `insert_artifact_row`, `apply_wave_pins` |
| [`stores/_runtime_queries.py`](../../../src/opendv/project/stores/_runtime_queries.py) | Runtime row mapping, DuckDB conflicts & `10,000`-row pruning | `RUN_EVENTS_MAX_ROWS`, `row_to_lease`, `check_duckdb_lease_conflicts`, `append_run_event_tx`, `tail_run_events_query` |

### Related Cross-Layer Touchpoints

| Layer | File(s) | Role Relative to `opendv.project` |
| :--- | :--- | :--- |
| **Layer 1 (`models`)** | `project_spi.py`, `_security_guards.py`, `errors.py`, `project.py`, `sources.py`, `wire_dtos_{vault,discovery,readiness}.py` | `22` `ArtifactKind` policies, `WaveRecord`, `ProjectChangeSet`, `InputProvenance`, `O_NOFOLLOW`/`stop_roots`/`ZipInfo` guards (excluded from `models/__init__.py` for `D16`), `36` `ErrorCode`s + `ProblemDetails.context`, `approved_scan_pages`, `StoreDiagnostics`. |
| **Layer 4 (`service`)** | `app_service.py`, `_project_facade.py`, `os_platform.py`, `bundles/{zip_guard,exporter,importer,_bundle_validate}.py`, `workflows/*` | `OpenDVService` composition root (`close()`), canonical v2-only `.opendv.zip` codecs (`64 KB` chunks, `MAX_BUNDLE_ENTRIES = 500`, `target_manifest.json` exemption), compiled target DDL export (`_storage_export.py`), workflow orchestration via `asyncio.to_thread()`. |
| **Layer 5 (`api`, `cli`, `web`)** | `api/routes_projects.py`, `api/_routes_vault_storage.py`, `cli/_commands_project.py`, `cli/_commands_settings.py`, `cli/mcp_stdio.py`, `cli/_mcp_surface_{project,lifecycle}.py`, `cli/_mcp_resources.py`, `web/src/` | Project/wave/lease/verify + compiled DDL `/storage/targets/{tid}/{files,file,bundle}` REST routes + `StreamingResponse` bundles + lifespan `close()`, `76` CLI subcommands (`13` groups, including `storage export`), unified stdio MCP (`--profile` x `--capability`), React 19 `web/` cutover (`TargetDdlPanel`, `WaveSealBar`, `open_wave_id`, `latest_sealed_wave_id`, `active_vault_ir_rev_id`). |

### Key Architecture Tradeoffs

| Decision | Choice Made | Why & Alternative Rejected |
| :--- | :--- | :--- |
| **Durable vs. Volatile Store Split** | Separate per-project `project.sqlite` (`5` tables) + workspace `.runtime/runtime.sqlite` (`4` tables). | Prevents volatile SSE log writes and job lease heartbeats from bloating `.opendv.zip` or contending with durable project commits; single shared SQLite file would stall UI reads during active CEGAR runs. |
| **Artifact Taxonomy** | Closed `ArtifactKind` enum (`22` `core.*` kinds) with explicit Layer-1 `ArtifactKindPolicy`. | Enforces uniform seal/export/mutability governance in one table (`_policies.py`) instead of ad-hoc per-endpoint `if/elif` checks. |
| **Lease-Only Epoch Fencing** | `lease_fence_epoch` bumps strictly on `active_job_lease` transitions & `replace_project`. | Preserves concurrent unleased edits on disjoint artifact keys via `expected_revisions` CAS while reliably invalidating stale crashed workers. |

---

## 3. Key Design Principles & Non-Negotiable Invariants

1. **Modular Token Budget (`D16`) & 8-Line Clone Guard:** Every `.py` file in `src/opendv/`, `tests/conftest.py`, `tests/helpers/*.py`, and every non-generated `web/src/**/*.{ts,tsx}` file must remain `< 5,000` `cl100k_base` tokens (`tests/architecture/test_module_token_budget.py`), and `tests/architecture/test_clone_detection.py` enforces `0` duplicate blocks `>= 8` lines across `cli`, `api`, `service`, `sources`, `parsing`, `grounding`, `agents`, and `project`.
2. **Global Lock Hierarchy & Ephemeral SQLite Handles:** Never acquire locks out of order (`.opendv/.locks/_registry.lock -> .opendv/.locks/<project_id>.lock -> project.sqlite -> runtime.sqlite`). Always open SQLite connections ephemerally with `PRAGMA foreign_keys = ON` and `PRAGMA busy_timeout = 5000` and close them unconditionally in `finally:` (`?mode=ro` for reads with locked WAL recovery fallback).
3. **Job-Lease-Only Epoch Fencing (`lease_fence_epoch`):** `lease_fence_epoch` advances strictly on `active_job_lease` transitions (`claim`, `release`, expired eviction), `force_release_lease`, and `replace_project` (not on unleased writes or `duckdb_write`/`duckdb_export_read`), preserving concurrent unleased commits on disjoint keys via `expected_revisions` CAS.
4. **Error Catalog Parity (`36` Codes) & `ProblemDetails.context`:** Keep `src/opendv/models/errors.py`, `service/_guided_errors.py`, `service/_remediation.py`, `web/src/api/client.ts`, `schemas/v2/error-codes.json`, `scripts/check_error_codes.py`, and `tests/architecture/test_error_mapping_table.py` synchronized at `36` codes.
5. **Security Containment & Zero Skips:** Consume `opendv.models._security_guards` (`stop_roots`, `safe_open_no_follow`, `validate_containment`, `validate_zip_member_info`) instead of duplicating OS/archive checks, keep Layer-5 MCP auth & PII/OCR redaction out of Layer 2, and preserve `0` skipped tests across the non-live suite.

---

## 4. Common Extension Recipes

### Adding a New `ProjectStore` Backend

1. Implement all `13` methods of `opendv.project.spi.ProjectStore` (for example, a future `FolderProjectStore`) inside a new module under `src/opendv/project/stores/` respecting `V2_LAYER_BANS`.
2. Enforce `deleting_at` guards, `expected_revisions` CAS, `required_lease_epoch` checks, and `InputProvenance` / JCS verification inside the backend or via `ProjectService`.
3. Verify protocol conformance against the shared `tests/project/test_store_conformance.py` contract suite:

```python
from opendv.project import ProjectStore, RuntimeCoordinationStore, SqliteProjectStore, SqliteRuntimeStore

def check_store_conformance(opendv_home: str) -> None:
    project_store = SqliteProjectStore(opendv_home)
    runtime_store = SqliteRuntimeStore(opendv_home)
    assert isinstance(project_store, ProjectStore)
    assert isinstance(runtime_store, RuntimeCoordinationStore)
```

### Adding a New `ArtifactKind` Policy

1. Add the `core.<name>` enum member to `ArtifactKind` and its `ArtifactKindPolicy(scope, mutability, is_binary, export_policy, sealed_wave_policy)` entry to `ARTIFACT_KIND_POLICIES` in `src/opendv/models/project_spi.py`.
2. If the kind participates in wave pinning or MCP `artifact_put` validation, register its `WavePinRole` (and `_ARTIFACT_PAYLOAD_MODELS` entry in `src/opendv/cli/_mcp_surface_project.py`).
3. Update `tests/project/test_artifact_policies.py` and regenerate `schemas/v2/` contracts if wire schemas changed.

### Extending REST / CLI / MCP Surfaces

1. Route all Layer-5 calls through Layer-4 `OpenDVService` (never import `opendv.project` in `api/` or `cli/`).
2. Add capability gating (`LIFECYCLE_*` / `STATE_*`) in `src/opendv/cli/_mcp_surface_*.py` and update `web/` if REST DTOs changed.
3. Regenerate contracts and CLI reference (`uv run python -m opendv.cli.export_contracts` and `uv run python scripts/generate_cli_reference.py`) and run `bun run --cwd web codegen`.

---

## 5. Local Verification & PR Checklist

```bash
# 1. Project conformance, waves, concurrency, policies, OS guards, MCP stdio & REST routes
uv run pytest tests/project/ tests/cli/test_mcp_stdio.py tests/api/test_projects_routes.py -o addopts="" -q -rs

# 2. Architecture DAG, D16 (<5k tokens), 8-line clone guard, error mapping & doc sync
uv run pytest tests/architecture/ tests/docs/ -o addopts="" -q -rs

# 3. Contracts, 36-code AST parity & CLI reference idempotency
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast
uv run python scripts/generate_cli_reference.py

# 4. Full non-live Python suite (0 failures, 0 skips), lint & strict mypy
uv run pytest tests/ -m "not live_provider" -o addopts="" -q -rs
uv run ruff check src tests scripts
uv run mypy src tests/helpers
```
