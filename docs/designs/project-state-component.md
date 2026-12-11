# Consolidated Open-DV Project State Component

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-11-28
*   **CLI Reference:** [`docs/16-cli-reference.md`](../16-cli-reference.md)
*   **REQ-DOC-01 Suite:** Component README [`docs/components/project/README.md`](../components/project/README.md) · User Guide [`docs/components/project/user-guide.md`](../components/project/user-guide.md) · Contributor Guide [`docs/components/project/contributor-guide.md`](../components/project/contributor-guide.md) · Architecture Design [`docs/designs/project-state-component.md`](./project-state-component.md)

--------------------------------------------------------------------------------

## Overview

`open-dv` is transitioning from a single 7-step application (Steps 1–7: workspace scope, source attach & profiling, ontology grounding, schema synthesis, explorer & steward holds, Data Vault 2.0 CEGAR modeling & certification, and SQL/dbt target materialization) centered on `src/opendv/service/state_store.py` toward standalone functional components (`src/opendv/grounding/`, `src/opendv/modeling/`, `src/opendv/parsing/`, `src/opendv/sources/`, and `src/opendv/storage/`). Today, project persistence, multi-wave bookkeeping, file sidecars, and lease checks sit inside Layer-4 `src/opendv/service/` and expose raw SQLite queries and filesystem paths up into REST and CLI entrypoints (see Section 1 for the 5-layer stack definitions).

This design hoists project lifecycle persistence out of `src/opendv/service/` into a standalone Layer-2 functional component (`src/opendv/project/`) accompanied by the four-document suite required by `REQ-DOC-01`. The component owns three durable concerns behind a pluggable `@runtime_checkable` `ProjectStore` Service Provider Interface (SPI): project identity and settings, explicit multi-wave state (`OPEN -> SEALED`), and typed artifact envelopes governed by a closed Layer-1 `ArtifactKind` enum and immutable `ARTIFACT_KIND_POLICIES` map (`18` canonical `core.*` kinds). Volatile runtime state—active job leases, DuckDB write/export locks, control signals, streaming run events, volatile workspace-local telemetry (unbundled runtime state: `run_state`, `run_checkpoint`, `attempt_snapshot`, `cegar_result`), proving sample caches, and live/compiled target outputs—lives separately in a workspace-scoped `RuntimeCoordinationStore` under `.opendv/.runtime/`, while OS file mutexes reside under `.opendv/.locks/`.

Because `open-dv` is not live in production, pre-release compatibility shims (`ProjectStateManager`, `ProjectsService`, `BundleStateStorePort`, `ProjectStatePort`, the overloaded `active_wave_id` pointer, dual bundle versions, and `opendv settings project-set`) are retired directly rather than bridged. Phase 1 ships SQLite Write-Ahead Logging (WAL) production adapters (`SqliteProjectStore` at `.opendv/projects/<id>/project.sqlite` and `SqliteRuntimeStore` at `.opendv/.runtime/runtime.sqlite`) behind the open SPI protocols, verified against SQLite `tmp_path` conformance tests without maintaining duplicate production in-memory stores. Pure-stdlib `ZipInfo` validation and path-containment primitives are deduplicated in internal Layer-1 `src/opendv/models/_security_guards.py` (shared across `parsing/`, `project/_os/`, and `service/bundles/`), while `.opendv.zip` bundle codecs and `zip_guard.py` remain in Layer-4 `src/opendv/service/bundles/` retargeted onto `ProjectService` and `RuntimeCoordinationStore`, avoiding Layer-2 callback inversion. Pure state, parsing, and workflow capabilities are exposed across Python, REST, CLI (`opendv project ...`), and the unified Layer-5 stdio `opendv mcp serve` entrypoint (`--profile project|state|parsing|all`, orthogonal `--capability read_only|agent_stage|steward_full`), reusing shared MCP error/spillover helpers (`_mcp_parse_tools.py`, `SpilloverRef`) alongside cursor pagination, byte bounds, redaction masks, and read-only `opendv://projects/...` Resource Templates.

### Domain & Project State Glossary

| Term / Symbol | Meaning in `open-dv` V2 |
| :--- | :--- |
| **`ProjectStore` & `RuntimeCoordinationStore`** | Split Layer-2 `@runtime_checkable` storage SPIs. `ProjectStore` persists durable project state (`.opendv/projects/<id>/project.sqlite`), while `RuntimeCoordinationStore` manages workspace-scoped volatile execution state (`.opendv/.runtime/runtime.sqlite` and `.opendv/.runtime/projects/<id>/`). |
| **`ProjectView` & `ProjectChangeSet`** | `ProjectView` is a zero-handle, immutable Layer-1 snapshot of project metadata, wave pointers, settings, and source head summaries (with ephemeral SQLite connections closed unconditionally in `finally:` after read). `ProjectChangeSet` is an atomic multi-record write batch committed in one `BEGIN IMMEDIATE` transaction with mandatory `required_lease_epoch`. |
| **`WaveRecord` & `wave_pinned_revisions`** | `WaveRecord` tracks explicit modeling waves (`wave-1`, `wave-2`, …) with `status` (`OPEN \| SEALED`), `certification_status`, and wave-scoped pointers. `wave_pinned_revisions` is an indexed join table freezing exact input/output revision IDs (`core.ontology`, `core.source_profile`, `core.document_map`, `core.source_attachment`, `core.vault_ir`, `core.evolution_lock`, waivers, horizon assumptions, digest-bound OCR receipts), `source_id` bindings, and per-source `approved_scan_pages` consent once sealed. |
| **`CERTIFIED` vs. `CERTIFIED_FAST` (`Mode 1`, `Mode 2`, `V7`, `V8`, `horizon`)** | **Mode 1** (`verify_draft_vault`) runs deterministic SQL/schema/hash verification without LLM repair loops; **Mode 2** runs LLM-assisted CEGAR (Counterexample-Guided Abstraction Refinement). **`V7`** is the deterministic Data Vault 2.0 structural/witness critic, and **`V8 Horizon Critic`** (invoked via `horizon` / `vault_horizon` / `horizon-review` actions) performs LLM-backed horizon/grain review. Full Mode 2 CEGAR with `V7` and `V8` yields `CERTIFIED`; Mode 1 builds (skipping `V7`/`V8`) and Mode 2 `fast`/`symbolic_only` builds without horizon review yield `CERTIFIED_FAST`. Only `CERTIFIED` waves with undrifted `InputProvenance` may transition `OPEN -> SEALED`. |
| **`ArtifactKind` & `ArtifactEnvelope`** | `ArtifactKind` (Layer-1 `StrEnum`) + `ARTIFACT_KIND_POLICIES` declare static rules (`scope`, `mutability`, `is_binary`, `export_policy`, `sealed_wave_policy`) for the `18` canonical durable `core.*` kinds. `ArtifactEnvelope` holds per-revision instance data hashed via RFC 8785 JSON Canonicalization Scheme (JCS) SHA-256 or attachment byte SHA-256. |
| **`lease_fence_epoch`** | Monotonic integer stored on `projects` inside `project.sqlite`. Bumped atomically inside `commit_changeset` or lease transitions under `.locks/<id>.lock` **strictly on `active_job_lease` lifecycle transitions** (`claim_job_lease`, `release_job_lease`, dead/expired lease eviction, `force_release_lease`) and `replace_project`, blocking delayed leased workers whose epoch no longer matches (unleased concurrent commits on disjoint keys use `expected_revisions` CAS instead). |
| **Domain Workflow & Ops Terms** | **`FIBO`**: Financial Industry Business Ontology pack; **`Steward Holds` / `HOLD_CHECKPOINTED`**: human-approval pause status on a Step-6 run awaiting review; **`S6-06 STEER`**: user-steering hold step in Step 6; **`proving_samples`**: HMAC-tokenized data slices keyed by keyring salt `PROVING_SALT_<project_id>`; **`ArtifactFileSpec`**: Step-7 generated file descriptor distinct from `ArtifactEnvelope`; **`evidence_tables_index`**: indexed project source tables (`TableIndexEntry[]`) exposed to scouts/MCP; **`JobMcpBroker` & `BrokerHoldCoordinator`**: internal Step-4 HTTP MCP proxy server and hold-pause coordinator in Layer 4; **`external_mcp.py` & `_ext_mcp_guards.py`**: Layer-4 external MCP client & SSRF/PII egress guards; **`build_workspace_seed_concepts`**: seed concept-memory loader; **`unverified_receipt_ids`**: IDs of imported `core.mcp_receipt` records flagged `imported_unverified` because external tool execution provenance cannot be re-verified offline; **Tier-1 / Tier-2 readiness**: fast SQL/lease readiness (`< 50 ms` budget) vs. full harness CLI/provider checks; **`PACK`**: packed error-code lookup string in `web/src/api/client.ts`. |
| **Platform Gates & Rules** | `V2_LAYER_BANS` (static AST import graph checks in `tests/architecture/`), `D16` (`< 5,000` `cl100k_base` tokens per module across `src/opendv/`, `tests/conftest.py`, `tests/helpers/`, and non-generated `web/src/`), `D18` (loopback single-operator trust model), `EVO-01..08` (additive Data Vault 2.0 wave evolution rules), `REQ-DOC-01` (4-document suite per component), and the 8-line duplicate-code guard. |

--------------------------------------------------------------------------------

## The Problem

Auditing `src/opendv/service/` and its REST/CLI callers surfaced six structural defects in the existing persistence layer:

1.  **Non-Atomic Multi-Step Writes and CAS Check-Then-Act Races:**
    Core workflows—including `init_project`, `commit_ontology`, `persist_cegar_result`, `submit_vault_waiver`, `apply_vault_waivers`, `apply_fibo_repin`, and `import_project_bundle`—split related mutations across separate `BEGIN IMMEDIATE` transactions and perform Compare-And-Swap (CAS) checks outside the database write lock. On `conflict="replace"`, bundle import deletes the existing project directory before inserting replacement rows, risking total project loss on mid-import failure.
2.  **Missing Lease Fencing, PID-Reuse Gaps, and Destructive-Operation Races:**
    `save_revision` and `update_project_pointers` do not verify a monotonic lease fencing epoch. `delete_project` and bundle replacement check `has_active_lease` outside the mutating transaction and ignore target-level `duckdb_write:<project_id>:<target_id>` leases. On macOS, `get_process_start_ts` returns a constant `1`, disabling PID-reuse detection on stale leases, and Windows `OpenProcess` treats `ERROR_ACCESS_DENIED` as dead. Calling `shutil.rmtree(..., ignore_errors=True)` in `delete_project` silently leaves locked files on Windows and orphaned per-project keyring salts (`PROVING_SALT_<project_id>`), while corrupt SQLite headers can deadlock deletion entirely.
3.  **Raw SQL Bypass and Unencapsulated Disk Sidecars:**
    Tier-1 harness readiness (`scan_active_provider_runs` in `service/_readiness_tier1.py:51-87`) opens SQLite directly via `sqlite3` to join `leases` with `projects.settings_snapshot_json`, coupling startup health checks to raw persistence schema details. Meanwhile, five unencapsulated disk locations (`runs/*.jsonl`, `runs/*.cegar_result.json`, `proving_samples/`, `sources/`, and `targets/`) leak raw `Path` arithmetic and `state_manager` references across Layer 4 and up into Layer 5 (`api/_route_helpers.py`, `api/_tasks.py`, `cli/mcp_stdio.py`).
4.  **Duplicated Artifact Kind Maps and Overlapping State Ports:**
    Nine `rev_kind` entries are duplicated across `_state_ddl.py`, `bundles/exporter.py`, and `bundles/_bundle_validate.py`. Storage methods return untyped `dict[str, Any]` payloads, while `ProjectStateManager`, `ProjectsService`, `BundleStateStorePort`, and `ProjectStatePort` overlap in responsibility (compounded by a `getattr(..., "_state_manager")` identity check inside `_mcp_ports.py:236`).
5.  **Implicit Wave State and Overwritten Source History:**
    `projects.active_wave_id` stores a `wave_ir` revision identifier rather than a logical wave identifier, conflating wave identity with one compiled IR artifact. `SourceSummary.locked_in_wave` is hardcoded to `None`, `resolve_evolution_lock_for_wave` walks `wave_ir` `parent_rev_id` chains, and `sources_and_tables` overwrites `SourceProfile` records in place when Wave $N+1$ schema drift arrives ($S_k(t) \to S_k(t+1)$), erasing per-wave lineage.
6.  **Split MCP Conventions, Repository Doc-vs-Code Drift, and No Swappable Store Interface:**
    Operator documentation and error contracts have drifted out of sync with code: `AGENTS.md:139` and `README.md:175` describe `.opendv/projects/<id>/project.sqlite` while code creates workspace-wide `.opendv/project.sqlite`; `README.md:53` labels `opendv mcp serve` as "read-only" even though mutating tools exist; `AGENTS.md:48,140` and `CLAUDE.md:8,10,17` reference `429 BUDGET_EXCEEDED` (absent from `models/errors.py`); and golden bundle `tests/golden_v2/am_core_bundle.core.opendv.zip` requires lockstep updates for `waves.json`/`sources.json` alongside its parity and parsing callers. Without a standalone Layer-2 component and storage SPI, switching from SQLite to folder-based or remote project storage requires rewriting Layer-4 workflows.

--------------------------------------------------------------------------------

## Goals

*   **Standalone Layer-2 Project Component (`src/opendv/project/`) with Strict Layer Isolation:**
    Separate Layer-1 pure DTOs (`src/opendv/models/project_spi.py`) and deduplicated Layer-1 internal security guards (`src/opendv/models/_security_guards.py`, excluded from `models/__init__.py`) from Layer-2 runtime SPIs, domain wave/service logic, SQLite stores, and OS lock/ACL/PID helpers (`src/opendv/project/{spi.py, core/, stores/, _os/}`), enforced by bidirectional `V2_LAYER_BANS` (`project/core` <-> `project/stores` isolated; `sqlite3` banned on `service/` post-Phase 3) and documented by a `REQ-DOC-01` 4-document suite.
*   **Per-Project SQLite WAL Durable Store Behind One Atomic Two-Protocol SPI:**
    Deliver `SqliteProjectStore` (`.opendv/projects/<id>/project.sqlite`, `PRAGMA user_version = 1`, `PRAGMA foreign_keys = ON` per connection, `?mode=ro` read paths, ephemeral SQLite connections closed in `finally:`, unified atomic `.staging-<uuid>` `replace_project(..., allow_new=...)` covering init and `fail`/`rename`/`replace` imports via `.backup-replace-<uuid>`, corrupt-safe `.trash-<uuid>` deletion, and revision-scoped source attachments) alongside `SqliteRuntimeStore` behind two `@runtime_checkable` SPIs (`ProjectStore`, `RuntimeCoordinationStore`).
*   **Isolated Runtime Coordination, Atomic Epoch Fencing, and Safe Cross-OS Locking:**
    Separate workspace-scoped `RuntimeCoordinationStore` (`.opendv/.runtime/runtime.sqlite` targeting `< 1 ms` `list_active_leases()`, bounded `_harness_factory.py` TTL leases with persistent `host_id` and tri-state `ALIVE | DEAD | INACCESSIBLE` OS probing, `WHERE seq > ?` control signals, capped `RunStreamEvent` logs, volatile `run_state_records`, and `purge_project_runtime_state(project_id)`; `.opendv/.runtime/projects/<id>/` for proving samples, live DuckDB databases, and disposable Step-7 target outputs) paired with mandatory `required_lease_epoch` fencing scoped strictly to `active_job_lease` transitions and `replace_project` under global lock order `_registry.lock -> <project_id>.lock -> project.sqlite -> runtime.sqlite`.
*   **Directly Retire Legacy State Shims and Sidecar Bypasses:**
    Remove `ProjectStateManager`, `ProjectsService`, `BundleStateStorePort`, `ProjectStatePort`, raw SQL inside `service/_readiness_tier1.py`, direct Layer-5 `state_manager` bypasses (`api/_route_helpers.py`, `api/_tasks.py`, `cli/mcp_stdio.py`), and `opendv settings project-set` (porting its 5 modeling flags onto existing `opendv project settings set`), routing Layer-4 workflows through `OpenDVService` and Layer-2 `ProjectService`.
*   **Explicit Multi-Wave Lifecycle (`OPEN -> SEALED`) and Lazy Wave Continuity:**
    Track waves via `WaveRecord` and `wave_pinned_revisions` (recording `source_id` bindings, per-wave `approved_scan_pages` consent, and full `InputProvenance` verification at seal), auto-open Wave 1 on init, restrict sealing to explicit actions on verified `CERTIFIED` waves (`wave seal`, `vault build --seal`, `storage migrate --seal`), lazily auto-open Wave $N+1$ in `project/core/` on governed untargeted post-seal writes (`409 WAVE_SEALED` on explicit sealed targets/pinned revisions; `agent_stage` uses typed `concept_memory_update` / `ontology_construct` while raw `artifact_put` is `steward_full`-only), derive `SourceSummary.locked_in_wave` via indexed `SEALED`-wave SQL, and replace `active_wave_id` with `open_wave_id`, `latest_sealed_wave_id`, and `active_vault_ir_rev_id`.
*   **Closed Typed Artifact Policies and Layer-4 Single-Handle `.opendv.zip` Bundles:**
    Replace duplicated `rev_kind` maps with closed Layer-1 `ArtifactKind` + `ARTIFACT_KIND_POLICIES` for the `18` canonical durable `core.*` kinds, keeping disposable compiled Step-7 target files in `.runtime/projects/<id>/targets/`, and keep single-version (`"2.0"`) streaming `.opendv.zip` codecs + `zip_guard.py` in Layer-4 `src/opendv/service/bundles/` enforcing Section 6 archive caps, inner JCS/wave checks, `sources.json`, and shared `duckdb_export_read` locks.
*   **Unified Layer-5 Stdio `opendv mcp serve` Combining Tools and Bounded Resource Templates:**
    Consolidate operator MCP access under `opendv mcp serve` (`--profile project|state|parsing|all`, orthogonal `--capability read_only|agent_stage|steward_full`, optional `--project` on `state`, stdio-only), preserving the `6` `PARSING_MCP_TOOL_NAMES` tools and parsing options, reusing `_mcp_parse_tools.py` (`SpilloverRef`, `asyncio.to_thread()`), and enforcing Section 7.1 capability profiles, size bounds, PII/OCR redaction masks, and bounded `opendv://projects/...` `resources/list` + `resources/templates/list` in Layer-5 `cli/_mcp_surface_*.py` and `_mcp_resources.py`.
*   **Closed Error Catalog Expansion (`34 -> 36`), Diagnostics, and Cross-Artifact Parity:**
    Add `WAVE_SEALED` (`409`, exit `4`) and `CAPABILITY_DENIED` (`403`, exit `2`) plus `ProblemDetails.context` across Python, REST, CLI, `web/`, and schema exports; add `opendv project {verify, wave list|show|seal, lease list|release}` (`67 -> 72` subcommands across `13` groups) alongside existing `opendv project settings {show, set}` and `opendv doctor` diagnostics; fix repository doc drift; regenerate `schemas/v2/*`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts`; and pass all dual-OS Ubuntu/Windows CI checks aligned with `.github/workflows/ci.yml`.

--------------------------------------------------------------------------------

## Non-Goals

*   **Production In-Memory Store Adapters, `FolderProjectStore`, or Remote Storage Backends in Phase 1:** `MemoryProjectStore`, `MemoryRuntimeStore`, `FolderProjectStore`, and remote backends are deferred; Phase 1 validates `SqliteProjectStore` and `SqliteRuntimeStore` via SQLite `tmp_path` conformance tests while keeping the two SPI protocols open.
*   **Persisting `core.target_artifact` or `20 s` Background Lease Heartbeat Threads in Phase 1:** Compiled Step-7 SQL/dbt/Parquet files remain disposable outputs under `.runtime/projects/<id>/targets/` (dropping `core.target_artifact` from `project.sqlite`); background lease heartbeat timer threads remain deferred in favor of bounded `_harness_factory.py` `compute_job_lease_ttl` + OS probes.
*   **Allowing `agent_stage` Raw `artifact_put`, Auto-Opening Waves on Interactive Actions, or Speculative `/artifacts` / `/waves/open` Endpoints:** `agent_stage` mutates Step 3–5 state only through typed workflow tools (`concept_memory_update`, `ontology_construct`), while raw `artifact_put` is restricted to `steward_full` (`403 CAPABILITY_DENIED` under `read_only`/`agent_stage`; `409 WAVE_SEALED` when sealed under `steward_full`). `GET /artifacts`, `GET /artifacts/{revision_id}`, `POST /waves/open`, `opendv project artifact {list, get}`, and `opendv project wave open` remain deferred until UI or workflow consumers exist.
*   **HTTP MCP Transport (`streamable_http` / Bearer-Token MCP Server):** `opendv mcp serve` remains stdio-only in Phase 1; the internal ephemeral Step-4 HTTP `JobMcpBroker` remains separate in Layer 4.
*   **Dynamic Third-Party Artifact Plugins or Layer-2 Callback Hook Inversion:** All `18` durable artifact kinds are statically closed in Layer-1 `ArtifactKind`; unregistered kinds fail closed, `.opendv.zip` codecs + verification remain in Layer-4 `service/bundles/`, and shared pure-stdlib archive/path checks live in internal Layer-1 `models/_security_guards.py`.
*   **Idempotency Replay Ledger, In-Place `rename_project`, or New Web Wave UI Panels:** `idempotency_key` deduplication, project renaming outside `import(conflict="rename")`, and interactive Wave Open/Seal UI controls in `web/` are deferred (Phase-4 `web/` changes are limited to mechanical contract alignment).
*   **Pre-Release Compatibility Shims & Workflow Orchestration in `src/opendv/project/`:** Legacy `.opendv/project.sqlite` auto-migration, `active_wave_id` aliases, `opendv settings project-set` aliases, dual bundle v2.0/v2.1 codecs, API credentials/unmasked PII, loopback FastAPI RBAC (`D18`), and unsealing `SEALED` waves remain excluded.

--------------------------------------------------------------------------------

## Open Questions

None.

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### CUJ 1: Standalone Component State and Atomic Fenced Commits

*   **Given:** A caller or test instantiates Layer-2 `ProjectService` (which owns domain wave rules and lease orchestration, while Layer-4 `OpenDVService` delegates workflow persistence to it) backed by `SqliteProjectStore` (`.opendv/projects/<id>/project.sqlite`) and `SqliteRuntimeStore` (`.opendv/.runtime/runtime.sqlite`).
*   **When:** The caller initializes a project (`init`), reads an ephemeral-handle `ProjectView`, commits a multi-record `ProjectChangeSet` carrying updated settings, `ArtifactWriteOp` items, and `core.audit_log` entries with mandatory `required_lease_epoch`, and concurrently races either an active `active_job_lease:<id>` (e.g., delayed worker vs. lease claim/release/eviction) or a concurrent unleased edit on the same `(kind, key)` revision.
*   **Then:**
    *   `wave-1` (`status="OPEN"`) is created atomically alongside project metadata inside `project.sqlite`, closing SQLite handles in `finally:` after every read/write.
    *   `lease_fence_epoch` bumps atomically strictly on `active_job_lease` transitions (`claim_job_lease`, `release_job_lease`, dead/expired eviction, `force_release_lease`) and `replace_project` inside `.locks/<id>.lock`; unleased concurrent commits on disjoint keys succeed without spurious epoch collisions, while conflicting `(kind, key)` updates fail `409 REVISION_CONFLICT` via `expected_revisions`.
    *   Fenced delayed leased workers or lease-conflicting callers fail deterministically with `409 PROJECT_JOB_ACTIVE`, while `ProjectService` populates `ProblemDetails.context` from `RuntimeCoordinationStore` (`lease_key`, `holder_run_id`, `holder_pid`, `host_id`, `heartbeat_at`, `expires_at`, `reason`).

### CUJ 2: Multi-Wave Evolution (`OPEN -> SEALED`), Source Drift, and Lazy Wave Auto-Open

*   **Given:** A workspace has an active project on `wave-1` (`open_wave_id="wave-1"`) whose Step-6 model achieves full `CERTIFIED` status, while another build reached `CERTIFIED_FAST`.
*   **When:**
    1.  A steward attempts to seal a `CERTIFIED_FAST` build or passes drifted source/consent/setting inputs to `opendv project wave seal`.
    2.  After re-verifying undrifted `CERTIFIED` inputs, the steward runs `opendv project wave seal` (or `vault build --seal` / `storage migrate --seal`), freezing `wave-1` (`open_wave_id=None`, `latest_sealed_wave_id="wave-1"`).
    3.  Later, the steward attaches a drifted schema version of an existing source (`source attach` without `--wave`), runs an untargeted `vault waive` before running `vault build`, and explicitly targets `--wave wave-1` with a modification.
*   **Then:**
    *   `CERTIFIED_FAST` and drifted `InputProvenance` (including `SourceSummary.approved_scan_pages` and modeling settings changes) fail seal checks (`422 VERIFICATION_GATE_FAILED` / `409 REVISION_CONFLICT`).
    *   Sealing pins `wave-1` immutably, records `(wave_id, source_id)` bindings + frozen `approved_scan_pages` in `wave_pinned_revisions` / `WaveRecord.frozen_source_consent`, and surfaces indexed `SourceSummary.locked_in_wave="wave-1"` strictly for `SEALED`-wave bound sources.
    *   Untargeted `source attach` lets `project/core/` compute and commit `wave-2` (`OPEN`) atomically, preserving `wave-1`'s pinned `SourceProfile`, `DocumentMap`, and `core.source_attachment` file via copy-on-write (`sources/<source_id>/<revision_id>/<safe_filename>`).
    *   Untargeted `vault waive` when `open_wave_id is None` fails closed (`422 VERIFICATION_GATE_FAILED`) without opening an empty wave, and explicit writes targeting `wave-1` fail with `409 WAVE_SEALED`.

### CUJ 3: Streaming `.opendv.zip` Export, Import Replacement, and Safe Project Deletion

*   **Given:** A project contains committed artifacts across the `18` canonical kinds, `sources` registry/consent rows, uploaded binary source attachments, a local DuckDB database in `.opendv/.runtime/projects/<id>/targets/`, and a keyring salt `PROVING_SALT_<project_id>`, and a steward runs Layer-4 `opendv project export` (`--full-demo` or default core state), `opendv project import` (`--conflict fail|rename|replace`), and `opendv project delete` (`--allow-corrupt` when degraded).
*   **When:** Export snapshots metadata and claims shared `duckdb_export_read` under `.locks/<id>.lock` before streaming chunks; import validates the single open `O_NOFOLLOW` `ZipFile` handle against Section 6 archive caps and inner JCS/wave invariants before invoking unified `ProjectService.replace_project(..., allow_new=...)` (`fail`/`rename`/`replace`); and `delete` removes a healthy or corrupt project under `_registry.lock -> <id>.lock`.
*   **Then:**
    *   `export_bundle` eliminates full-file (up to `250 MB`) `exporter.py:268` (`in_f.read()`) memory spikes via streaming chunks, and `import_bundle` avoids double-open TOCTOU races while blocking Section 6 forbidden prefixes (`ZipInfo` + depth/ratio checks).
    *   `core.grounding_receipt` downgrades to `"imported_unverified"` while verifying FIBO pack and schema hashes; `conflict="rename"` uses `-copy` -> `-copy-1` suffixes and recomputes JCS SHA-256 on rewritten `CertifiedVaultIR` / `TargetManifest` envelopes; `sources.json` restores connector config, status, and `SourceSummary.approved_scan_pages` consent.
    *   Across `fail`, `rename`, and `replace`, `importer.py` extracts temporary attachments/DuckDB before locking, writes `.opendv/projects/<resolved_pid>/` atomically via `.staging-<uuid>/` (`replace_project(..., allow_new=...)`, backing up `.backup-replace-<uuid>` on `replace`), runs `purge_project_runtime_state(resolved_pid)` on replace, and moves any `--full-demo` `targets/duckdb_local/` into `.opendv/.runtime/projects/<resolved_pid>/targets/duckdb_local/` only after durable commit succeeds.
    *   `delete_project` tombstones `deleting_at` (or bypasses SQLite on `SQLITE_CORRUPT`/`SQLITE_NOTADB` when `allow_corrupt=True`), quarantines to `.trash-<uuid>`, purges `runtime.sqlite` rows + `.runtime/projects/<id>/`, and deletes `PROVING_SALT_<project_id>` from `KeyringSecretStore` via `OpenDVService`.

### CUJ 4: Unified Stdio `opendv mcp serve` Across Capability Profiles and Bounded Resources

*   **Given:** An operator launches `opendv mcp serve` over stdio with default read-only state (`--profile state --capability read_only`), parsing + staged agent access (`--profile all --capability agent_stage --project <id>`), or full steward access (`--profile all --capability steward_full --project <id>`).
*   **When:** A client inspects `tools/list`, `resources/list`, and `resources/templates/list`, reads `opendv://projects/{id}/artifacts/{kind}/{key}` for a large attachment or masked PII table, and attempts to invoke `wave_seal`, raw `artifact_put` (under `agent_stage`), or unredacted parsing (`--allow-unredacted` under `agent_stage`).
*   **Then:**
    *   Omitting `--project` on `--profile project|all`, passing `--project` on `--profile parsing`, passing parsing flags on `project|state`, or passing non-`stdio` `--transport` fails fast (`SYNTAX_INVALID_ARGUMENT`).
    *   Layer-5 MCP handlers expose only `--profile` x `--capability` authorized tools (hiding workspace `project_list` when `--project` is set) and reject unauthorized invocations (`wave_seal`, raw `artifact_put` under `read_only`/`agent_stage`, unredacted parsing under `read_only`/`agent_stage`) with `403 CAPABILITY_DENIED` (while `agent_stage` uses typed `concept_memory_update` and `ontology_construct`).
    *   All MCP tools and resources enforce Section 7.1 bounds (`SpilloverRef` for parsing tools; metadata/cursor bounds for state tools), live/frozen PII & OCR field masks, `2 MB` input caps, and `asyncio.to_thread()` responsiveness with separated `resources/list` and `resources/templates/list`.

### CUJ 5: Operational Diagnostics and Lease Recovery

*   **Given:** A workspace has an orphaned lease after a hard process kill on Windows or macOS, a degraded project folder, or stale root `.opendv/project.sqlite`.
*   **When:** An operator runs `opendv doctor` and `opendv project verify` (reading `RuntimeCoordinationStore.list_active_leases()`, checking SQLite integrity and JCS/attachment digests, and releasing leases via audited `opendv project lease release`).
*   **Then:**
    *   Stale leases resolve across hosts via persistent `host_id` and tri-state OS probes (macOS `EPERM`-safe `proc_pidinfo`, Win32 `OpenProcess` `ERROR_ACCESS_DENIED`-safe `GetProcessTimes`, Linux `/proc`), while `doctor` flags corrupt folders, stale `.trash-*`/`.staging-*`/`.backup-replace-*` directories, and obsolete root `.opendv/project.sqlite` without opening $N$ DBs (`< 1 ms` target lease query budget).

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. Five-Layer Acyclic DAG, Package Layout, and `V2_LAYER_BANS`

All dependencies in `src/opendv/` point downward along a strict 5-layer directed acyclic graph enforced at CI time via [`tests/architecture/test_import_contracts.py`](../../tests/architecture/test_import_contracts.py). Hoisting project state out of Layer-4 `src/opendv/service/` places pure serializable contracts in Layer-1 `src/opendv/models/project_spi.py` and places core wave/service logic, storage SPIs, SQLite adapters, and OS/path safety helpers in Layer-2 `src/opendv/project/`:

```mermaid
flowchart TD
    L5["Layer 5: api/ & cli/ & mcp_stdio.py (REST, Typer, Stdio MCP Profiles & Redaction)"] --> L4["Layer 4: service/ (OpenDVService, workflows, service/bundles/, os_platform)"]
    L5 --> L1["Layer 1: models/ (project_spi.py, _security_guards.py, project.py, sources.py, errors.py, wire_dtos_*.py)"]
    L4 --> L3["Layer 3: agents/ & modeling/"]
    L4 --> L2P["Layer 2: project/ (spi.py, core/, stores/, _os/)"]
    L4 --> L2S["Layer 2 siblings: grounding/, parsing/, sources/, verifier/, storage/"]
    L3 --> L2V["verifier/ (subset of L2 siblings)"]
    L3 --> L1
    L2P --> L1
    L2S --> L1
```

Sideways imports present in today's persistence, bundle, and settings modules are separated without Layer-2 callback inversion:

*   **Retained in Layer 4 (`src/opendv/service/`):** Workflow-coupled orchestration stays in Layer 4: `opendv.agents.ports` (`ServiceRunEventSink`, `ServiceControlSignalReader`, `ServiceRunCheckpointStore` in `_mcp_ports.py` and `_run_adapters.py`), `opendv.sources.starter_packs` (`_project_seeds.py`), `opendv.modeling` (`business_context_hints` `<= 1,500`-token check in `settings_svc.py`), `opendv.verifier` (`build_evolution_lock_from_certified` in `vault_svc.py`), and `src/opendv/service/bundles/` (`exporter.py`, `importer.py`, `_bundle_validate.py`, `zip_guard.py`, where `importer.py:13` calls `get_bundled_fibo_pack_sha256` from `opendv.grounding` directly without needing Layer-2 hooks). Additionally, `settings_svc.py:13` drops its `opendv.agents` import in favor of `compute_workspace_agents_sha256` in Layer-1 `models/project.py`.
*   **Barrel Exclusion for `D16` Compliance:** `src/opendv/models/project_spi.py` and `src/opendv/models/_security_guards.py` stay excluded from `src/opendv/models/__init__.py` barrel re-exports so module token counts stay below the `5,000`-token `cl100k_base` ceiling; downstream modules (`wire_dtos_readiness.py`, `parsing/`, `project/`, `service/`, `api/`, `cli/`, `tests/`) import them explicitly.
*   **Deduplicated Security & OS Primitives (`models/_security_guards.py` + `project/_os/`):** Pure-stdlib `ZipInfo` validation (`_is_reparse_or_symlink`, member-path syntax, compression limits) and `O_NOFOLLOW`/containment primitives (`reject_symlinks_on_path_and_ancestors`, `validate_containment`, `safe_open_no_follow`, explicit `stop_roots` builder) move into internal Layer-1 `src/opendv/models/_security_guards.py` so `parsing/parsers/_zip_guard.py`, `project/_os/`, `project/stores/`, `service/bundles/zip_guard.py`, and `service/parsing_svc.py` share one validator with zero Layer-2 peer coupling and zero duplicate code (`test_clone_detection.py`). OS-heavy helpers (`_os_acl` -> `acl.py`, `_os_locks` -> `locks.py`, `_os_proc_fs` -> `proc_fs.py`) live in `src/opendv/project/_os/`, while general workspace/user-state path helpers (`resolve_user_state_dir`, `resolve_opendv_home`, `validate_workspace_containment`) stay in Layer-4 `src/opendv/service/os_platform.py`. All 6 existing `zip_guard` callers (`src/opendv/api/_route_helpers.py`, `src/opendv/cli/commands_model.py`, `src/opendv/service/fibo_pack_ops.py`, `src/opendv/service/parsing_svc.py`, `src/opendv/service/workflows/_vault_proving.py`, and `src/opendv/service/workflows/_modeling_stateless_helpers.py`) remain intact without adding permanent pass-through shims. Duplicate `replace_with_retry` / `atomic_write_bytes` definitions in deleted `service/bundles/_bundle_ports.py` are removed.

Because `test_v2_import_contracts` scans directories recursively via `target_dir.rglob("*.py")`, `project/core/` and `project/stores/` are sibling packages enforced symmetrically (paired with contributor architecture CI checks covering `V2_LAYER_BANS`, `D16`, `test_clone_detection.py`, and `36`-code parity):

| `V2_LAYER_BANS` Key | Phase `required` | Enforced `banned` Prefixes | Exceptions / Notes |
| :--- | :---: | :--- | :--- |
| `src/opendv/models`, `src/opendv/grounding`, `src/opendv/grounding/kernel`, `src/opendv/grounding/structured`, `src/opendv/parsing`, `src/opendv/sources`, `src/opendv/verifier`, `src/opendv/storage`, `src/opendv/agents`, `src/opendv/modeling`, `src/opendv/api`, `src/opendv/cli` | `True` | All 12 non-service `V2_LAYER_BANS` entries add `"opendv.project"` to `banned`. | Layer 5 (`api/`, `cli/`) reaches project state through `OpenDVService`, `service/os_platform.py`, and `service/bundles/zip_guard.py`. |
| `src/opendv/project` | `False` (P0) -> `True` (P1+) | `opendv.grounding`, `opendv.parsing`, `opendv.sources`, `opendv.verifier`, `opendv.storage`, `opendv.agents`, `opendv.modeling`, `opendv.service`, `opendv.api`, `opendv.cli`, `duckdb`, `sqlglot`, `networkx`, `fastapi`, `starlette`, `typer`, `mcp`, `rdflib`, `pyarrow`, `yaml`, `httpx`, `requests`, `aiohttp`, `keyring`, `jinja2`, `openpyxl`, `liteparse`, `pypdf`, `pypdfium2`, `anthropic`, `google`, `tiktoken`, `jsonschema`, `uvicorn`, `docx`, `pytesseract`, `PIL`, `databricks`, `urllib`, `http`, `socket`, `subprocess`, `opendv_*` | Only Layer-1 `opendv.models`, Python stdlib, `pydantic`, and (`stores/` only) `sqlite3`. |
| `src/opendv/project/core` | `False` (P0) -> `True` (P1+) | `opendv.project.stores`, `sqlite3` | Owns wave lifecycle, pin checks, JCS digest checks, fencing orchestration, and `AuditLogRecord` normalization. |
| `src/opendv/project/stores` | `False` (P0) -> `True` (P1+) | `opendv.project.core` | Thin persistence backends implementing `project/spi.py`. |
| `src/opendv/project/_os` | `False` (P0) -> `True` (P1+) | `opendv.project.core`, `opendv.project.stores`, `opendv.project.spi`, `sqlite3` | Stdlib + Layer-1 `opendv.models.{errors,_security_guards}` only: OS locking, Win32/POSIX ACL, and PID/host probes. |
| `src/opendv/service` | `True` (P3+) | Add `"sqlite3"` after Phase-3 cutover removes `state_store.py` & `_readiness_tier1.py` SQL. | All durable and runtime SQLite access goes through `src/opendv/project/`. |

---

### 2. Layer-1 Contracts (`project_spi.py`) and Layer-2 Storage SPI (`spi.py`)

Pure serializable `StrictModel` DTOs and the closed artifact policy map live in Layer-1 `src/opendv/models/project_spi.py` (zero callables, zero `sqlite3`, zero `mcp`). Pre-existing Layer-1 types updated alongside `project_spi.py` and `spi.py`: `StrictModel` (`opendv.models.diagnostics`), `RevisionMetadata` (`actor` widened at `models/project.py:273` to `ActorKind` so `core.audit_log` writes support `"human" | "agent" | "system"`), `ProjectSettingsSnapshot`, `ProjectSummary`, `ProjectState` (`models/project.py`), `SourceSummary` (with additive `approved_scan_pages: list[int] = Field(default_factory=list)` in `models/sources.py`), `OcrPageReceipt` (with additive `source_binary_sha256: str | None = None`, `document_map_rev_id: str | None = None`), and `AuditLogRecord`, `ControlSignalRecord`, `RunStreamEvent`, `RunEventLogPage` (`opendv.models.events`). Layer 4/5 projects internal Layer-2 `ProjectView` snapshots into REST/CLI/Web `ProjectState` payloads without leaking internal persistence handles.

```python
# src/opendv/models/project_spi.py (Layer 1 — Pure Serializable DTOs & Closed Artifact Policies)
ArtifactScope = Literal["project", "wave", "source", "run"]
ArtifactMutability = Literal["immutable", "mutable", "append_only"]
ExportPolicy = Literal["core_project_state", "full_demo"]
SealedWavePolicy = Literal["freeze", "append_only"]
RunRecordKind = Literal["run_state", "run_checkpoint", "attempt_snapshot", "cegar_result"]
LeaseKind = Literal["active_job_lease", "duckdb_write", "duckdb_export_read"]
ActorKind = Literal["human", "agent", "system"]
WavePinRole = Literal[
    "ontology", "vault_ir", "evolution_lock", "horizon_assumption", "concept_memory",
    "staged_candidate", "ontology_proposal", "vault_waiver", "ontology_waiver",
    "source_profile", "document_map", "source_attachment", "ocr_receipt",
]

class ArtifactKind(StrEnum):
    ONTOLOGY = "core.ontology"
    VAULT_IR = "core.vault_ir"
    EVOLUTION_LOCK = "core.evolution_lock"
    HORIZON_ASSUMPTION = "core.horizon_assumption"
    CONCEPT_MEMORY = "core.concept_memory"
    STAGED_CANDIDATE = "core.staged_candidate"
    ONTOLOGY_PROPOSAL = "core.ontology_proposal"
    VAULT_WAIVER = "core.vault_waiver"
    ONTOLOGY_WAIVER = "core.ontology_waiver"
    SOURCE_PROFILE = "core.source_profile"
    DOCUMENT_MAP = "core.document_map"
    SOURCE_ATTACHMENT = "core.source_attachment"
    TARGET_MANIFEST = "core.target_manifest"
    TARGET_CONFIG = "core.target_config"
    AUDIT_LOG = "core.audit_log"
    GROUNDING_RECEIPT = "core.grounding_receipt"
    OCR_RECEIPT = "core.ocr_receipt"
    MCP_RECEIPT = "core.mcp_receipt"

class ArtifactKindPolicy(StrictModel):
    kind: ArtifactKind
    scope: ArtifactScope
    mutability: ArtifactMutability
    is_binary: bool = False
    export_policy: ExportPolicy = "core_project_state"
    sealed_wave_policy: SealedWavePolicy

# ARTIFACT_KIND_POLICIES: Mapping[ArtifactKind, ArtifactKindPolicy] (18 immutable entries in Layer 1)

class InputProvenance(StrictModel):
    ontology_rev_id: str | None = None
    source_profile_rev_ids: dict[str, str] = Field(default_factory=dict)       # source_id -> rev_id
    document_map_rev_ids: dict[str, str] = Field(default_factory=dict)         # source_id -> rev_id
    approved_scan_pages_hashes: dict[str, str] = Field(default_factory=dict)   # source_id -> JCS sha256
    ocr_receipt_rev_ids: list[str] = Field(default_factory=list)               # receipts matching doc_map digests
    waiver_rev_ids: list[str] = Field(default_factory=list)
    horizon_assumption_rev_ids: list[str] = Field(default_factory=list)
    concept_memory_rev_id: str | None = None
    preferences_sha256: str
    settings_modeling_sha256: str  # hashes business_context_hints, cegar_policy, v7_critic_tier, dbt_sql_dialect

class ArtifactEnvelope(StrictModel):
    revision_id: str
    kind: ArtifactKind
    key: str  # canonical per-kind keys: "default" for singletons; "<source_id>" / "<target_id>" / "<revision_id>"
    wave_id: str | None = None
    run_id: str | None = None
    parent_rev_id: str | None = None
    content_sha256: str  # RFC 8785 JCS SHA-256 for JSON; byte SHA-256 for binary attachments
    payload: dict[str, Any] | None = None
    input_provenance: InputProvenance | None = None  # populated on core.vault_ir writes
    attachment_ref: str | None = None  # "sources/<source_id>/<revision_id>/<safe_filename>"
    metadata: RevisionMetadata
    is_active: bool = True
    created_at: str

class WaveRecord(StrictModel):
    wave_id: str
    wave_number: int = Field(ge=1)
    status: Literal["OPEN", "SEALED"]
    certification_status: Literal["CERTIFIED_FAST", "CERTIFIED"] | None = None
    ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    evolution_lock_rev_id: str | None = None
    frozen_source_consent: dict[str, list[int]] | None = None  # sealed per-source approved_scan_pages
    sealed_at: str | None = None
    created_at: str
    updated_at: str

class ProjectView(StrictModel):
    project_id: str
    domain_namespace: str
    settings_snapshot: ProjectSettingsSnapshot
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    lease_fence_epoch: int = Field(ge=0)
    waves: list[WaveRecord]
    sources: list[SourceSummary]
    created_at: str
    updated_at: str

class ProjectHeadUpdate(StrictModel):
    # Caller-editable project fields plus typed derived head pointers computed by ProjectService.commit_changeset
    domain_namespace: str | None = None
    settings_snapshot: ProjectSettingsSnapshot | None = None
    open_wave_id: str | None = None
    latest_sealed_wave_id: str | None = None
    active_ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    source_head_updates: dict[str, tuple[str | None, str | None]] = Field(default_factory=dict)  # source_id -> (profile_rev_id, doc_map_rev_id)

class WaveMutation(StrictModel):
    # Follows Pydantic model_fields_set for nullable updates (matching ProjectSettingsPatchReq in models/project.py)
    action: Literal["insert", "update"]
    wave_id: str
    wave_number: int | None = None
    status: Literal["OPEN", "SEALED"] | None = None
    certification_status: Literal["CERTIFIED_FAST", "CERTIFIED"] | None = None
    ontology_rev_id: str | None = None
    active_vault_ir_rev_id: str | None = None
    evolution_lock_rev_id: str | None = None
    frozen_source_consent: dict[str, list[int]] | None = None
    sealed_at: str | None = None

class SourceMutation(StrictModel):
    # Authoritative registry and scan-consent fields (profile/doc-map pointers derived in ProjectHeadUpdate)
    action: Literal["upsert", "update_consent", "delete"]
    source_id: str
    kind: str | None = None
    uri_or_filename: str | None = None
    binary_sha256: str | None = None
    connector_config: dict[str, Any] | None = None
    status: str | None = None
    table_count: int | None = Field(default=None, ge=0)
    page_count: int | None = Field(default=None, ge=0)
    tables_index: list[dict[str, Any]] | None = None
    approved_scan_pages: list[int] | None = None
    attached_at: str | None = None

class ArtifactWriteOp(StrictModel):
    # is_binary=True: payload must be None, attachment_filename non-empty, and exactly one of
    # attachment_bytes or staged_attachment_path provided; is_binary=False: payload non-None and attachment fields None.
    revision_id: str
    kind: ArtifactKind
    key: str
    wave_id: str | None = None
    run_id: str | None = None
    parent_rev_id: str | None = None
    content_sha256: str
    payload: dict[str, Any] | None = None
    input_provenance: InputProvenance | None = None
    attachment_bytes: bytes | None = None
    staged_attachment_path: str | None = None
    attachment_filename: str | None = None
    metadata: RevisionMetadata
    deactivate_prior_active: bool = True

class ArtifactDeleteOp(StrictModel):
    revision_id: str

class WavePinOp(StrictModel):
    wave_id: str
    revision_id: str
    role: WavePinRole
    source_id: str | None = None  # populated for scope="source" kinds: source_profile, document_map, source_attachment, ocr_receipt

class ProjectChangeSet(StrictModel):
    project_id: str
    required_lease_epoch: int = Field(ge=0)  # mandatory on every commit (leased and unleased)
    bump_lease_epoch: bool = False           # True ONLY on active_job_lease transitions/eviction/force_release/replace_project
    expected_revisions: dict[str, str | None] = Field(default_factory=dict)  # "{kind}:{key}" -> rev_id
    project_updates: ProjectHeadUpdate | None = None
    wave_mutations: list[WaveMutation] = Field(default_factory=list)
    source_mutations: list[SourceMutation] = Field(default_factory=list)
    artifact_writes: list[ArtifactWriteOp] = Field(default_factory=list)
    artifact_deletes: list[ArtifactDeleteOp] = Field(default_factory=list)
    pin_revisions: list[WavePinOp] = Field(default_factory=list)

class CommitResult(StrictModel):
    project_id: str
    committed_revisions: list[str]
    auto_opened_wave_id: str | None = None
    sealed_wave_id: str | None = None
    lease_fence_epoch: int
    committed_at: str

class LeaseRecord(StrictModel):
    lease_key: str
    project_id: str
    lease_kind: LeaseKind
    target_id: str | None = None
    holder_run_id: str
    holder_pid: int
    process_start_ts: int  # scalar int (OS process start timestamp in integer ticks / microseconds, > 0)
    host_id: str
    lease_epoch: int = Field(ge=0)
    harness_provider: str | None = None
    step: str | None = None
    heartbeat_at: str
    expires_at: str

class RunStateRecord(StrictModel):
    project_id: str
    run_id: str
    record_kind: RunRecordKind
    seq: int = Field(default=0, ge=0)
    attempt_id: str | None = None
    payload_json: str
    updated_at: str

class ArtifactPage(StrictModel):
    items: list[ArtifactEnvelope]  # payload=None when include_payload=False
    next_cursor: str | None = None
    total_count: int | None = None

class WaveDetailResp(StrictModel):
    wave: WaveRecord
    pinned_revisions: list[WavePinOp] = Field(default_factory=list)

class WaveSealResp(StrictModel):
    project_id: str
    wave_id: str
    sealed_at: str
    pinned_count: int = Field(ge=0)
    lease_fence_epoch: int = Field(ge=0)

class LeaseReleaseResp(StrictModel):
    project_id: str
    lease_key: str
    released: bool
    audit_revision_id: str | None = None
    lease_fence_epoch: int = Field(ge=0)

class DegradedProjectEntry(StrictModel):
    project_id: str
    path: str
    reason: str
    detail: str

class StoreDiagnostics(StrictModel):
    backend: str
    root_path: str
    total_projects: int = Field(ge=0)
    degraded_projects: list[DegradedProjectEntry] = Field(default_factory=list)
    active_leases: list[LeaseRecord] = Field(default_factory=list)
    leftover_trash_dirs: list[str] = Field(default_factory=list)
    leftover_staging_dirs: list[str] = Field(default_factory=list)
    leftover_backup_dirs: list[str] = Field(default_factory=list)
    obsolete_root_sqlite: bool = False

class ProjectVerifyReport(StrictModel):
    project_id: str
    ok: bool
    integrity_ok: bool
    checked_revisions: int = Field(ge=0)
    checked_attachments: int = Field(ge=0)
    checked_pins: int = Field(ge=0)
    errors: list[str] = Field(default_factory=list)
```

Layer-2 `src/opendv/project/spi.py` exports strictly two `@runtime_checkable` protocols (following the Layer-2 SPI separation in `grounding/spi.py` and `modeling/ports.py`), with zero callback hooks and zero `project/core/` imports:

```python
# src/opendv/project/spi.py (Layer 2 — Strictly Two @runtime_checkable Protocols)
@runtime_checkable
class ProjectStore(Protocol):
    def list_projects(self) -> list[ProjectSummary]: ...
    def get_project_view(self, project_id: str) -> ProjectView: ...
    def list_wave_pins(self, project_id: str, wave_id: str) -> list[WavePinOp]: ...
    def get_artifact(
        self, project_id: str, *, revision_id: str | None = None,
        kind: ArtifactKind | None = None, key: str | None = None, include_payload: bool = True
    ) -> ArtifactEnvelope: ...  # (kind, key) resolves active is_active=1 for immutable/mutable; append_only requires revision_id or list_artifacts
    def list_artifacts(
        self, project_id: str, *, kind: ArtifactKind | None = None, wave_id: str | None = None,
        run_id: str | None = None, is_active_only: bool = False,
        cursor: str | None = None, limit: int = 50, include_payload: bool = False
    ) -> ArtifactPage: ...
    def open_attachment(self, project_id: str, attachment_ref: str) -> AbstractContextManager[BinaryIO]: ...
    def commit_changeset(self, changeset: ProjectChangeSet, *, derived_heads: ProjectHeadUpdate | None = None) -> CommitResult: ...
    def replace_project(
        self, project_id: str, namespace: str, settings: ProjectSettingsSnapshot, *,
        waves: Sequence[WaveRecord] = (), pins: Sequence[WavePinOp] = (), sources: Sequence[SourceMutation] = (),
        artifacts: Sequence[ArtifactWriteOp] = (), required_lease_epoch: int | None = None, allow_new: bool = False
    ) -> ProjectView: ...  # Single atomic snapshot write path (.staging-<uuid> + os.rename) for init (allow_new=True) and import fail/rename/replace
    def bump_lease_fence_epoch(self, project_id: str) -> int: ...
    def mark_deleting_and_remove(self, project_id: str, *, allow_corrupt: bool = False) -> None: ...
    def verify_integrity(self, project_id: str) -> tuple[bool, list[str]]: ...
    def diagnostics(self) -> StoreDiagnostics: ...
    def close(self) -> None: ...

@runtime_checkable
class RuntimeCoordinationStore(Protocol):
    def claim_lease(
        self, project_id: str, *, lease_key: str, lease_kind: LeaseKind, target_id: str | None,
        holder_run_id: str, holder_pid: int, process_start_ts: int, host_id: str,
        ttl_seconds: int, harness_provider: str | None = None, step: str | None = None, lease_epoch: int = 0
    ) -> LeaseRecord: ...
    def renew_lease(self, project_id: str, *, lease_key: str, holder_run_id: str, ttl_seconds: int) -> LeaseRecord: ...
    def release_lease(self, project_id: str, *, lease_key: str, holder_run_id: str | None = None) -> None: ...
    def list_active_leases(self, *, project_id: str | None = None) -> list[LeaseRecord]: ...
    def get_lease(self, lease_key: str) -> LeaseRecord | None: ...
    def append_control_signal(self, project_id: str, signal: ControlSignalRecord) -> int: ...
    def poll_control_signals(self, project_id: str, run_id: str, *, after_seq: int = 0) -> list[ControlSignalRecord]: ...
    def append_run_event(self, project_id: str, event: RunStreamEvent) -> int: ...
    def tail_run_events(self, project_id: str, run_id: str, *, since_seq: int = 0, limit: int | None = None) -> RunEventLogPage: ...
    def upsert_run_state(self, record: RunStateRecord) -> None: ...
    def get_run_state(self, project_id: str, run_id: str, record_kind: RunRecordKind) -> RunStateRecord | None: ...
    def list_run_states(self, project_id: str, record_kind: RunRecordKind, *, run_id: str | None = None) -> list[RunStateRecord]: ...
    def runtime_project_dir(self, project_id: str) -> Path: ...
    def remove_runtime_project_dir(self, project_id: str) -> None: ...
    def purge_project_runtime_state(self, project_id: str) -> None: ...
    def close(self) -> None: ...
```

Layer-2 `ProjectService` (`src/opendv/project/core/service.py`) owns domain policy checks (`409 WAVE_SEALED`, `is_active = 0` supersession computation, `InputProvenance` & `content_sha256` verification, typed `ProjectHeadUpdate` computation, `AuditLogRecord` -> `core.audit_log` `ArtifactWriteOp` conversion, `.opendv/.locks/` coordination, and startup directory sweeps) with this explicit public API:

*   **Lifecycle & Queries:** `init_project(project_id, namespace, settings, *, initial_artifacts=(), audit_records=()) -> ProjectView` *(constructs `wave-1` `OPEN` and calls `replace_project(..., allow_new=True)`)*, `list_projects() -> list[ProjectSummary]`, `get_project_view(project_id) -> ProjectView`, `list_waves(project_id) -> list[WaveRecord]`, `get_wave_detail(project_id, wave_id) -> WaveDetailResp`, `get_artifact(project_id, *, revision_id=None, kind=None, key=None, include_payload=True) -> ArtifactEnvelope`, `list_artifacts(project_id, *, kind=None, wave_id=None, run_id=None, is_active_only=False, cursor=None, limit=50, include_payload=False) -> ArtifactPage`, `open_attachment(project_id, attachment_ref) -> AbstractContextManager[BinaryIO]`, `verify_project(project_id) -> ProjectVerifyReport`, `diagnostics() -> StoreDiagnostics`, `close() -> None`.
*   **Atomic Fenced Writes & Waves:** `commit_changeset(changeset, *, audit_records=(), holder_run_id=None) -> CommitResult`, `open_next_wave_if_needed(view, *, allow_auto_open: bool) -> tuple[WaveMutation, list[WavePinOp]] | None` *(computes new `OPEN` `WaveRecord` plus inherited active `WavePinOp` rows for `source_profile`, `document_map`, `source_attachment`, `ontology`, `evolution_lock`, `concept_memory`, and `target_config`)*, `seal_wave(project_id, *, wave_id: str | None = None, actor: ActorKind, expected_provenance: InputProvenance | None = None, release_lease_key: str | None = None, holder_run_id: str | None = None) -> WaveSealResp`.
*   **Leases, Deletion & Replacement:** `claim_job_lease(project_id, *, lease_kind, target_id, holder_run_id, ttl_seconds, harness_provider=None, step=None) -> LeaseRecord`, `renew_job_lease(project_id, *, lease_key, holder_run_id, ttl_seconds) -> LeaseRecord`, `release_job_lease(project_id, *, lease_key, holder_run_id=None) -> None`, `list_leases(project_id: str | None = None) -> list[LeaseRecord]`, `force_release_lease(project_id, *, lease_key, actor: ActorKind, reason: str) -> LeaseReleaseResp`, `delete_project(project_id, *, allow_corrupt: bool = False) -> None`, `replace_project(project_id, namespace, settings, *, waves=(), pins=(), sources=(), artifacts=(), required_lease_epoch: int | None = None, allow_new: bool = False) -> ProjectView`. *(Note: when updating an existing project with `required_lease_epoch is None`, `replace_project` reads `old_epoch` under lock and bumps to `old_epoch + 1`; `RevisionMetadata.actor` is widened to `ActorKind`; `OpenDVService.delete_project` removes `PROVING_SALT_<project_id>` directly after `ProjectService.delete_project` returns without callbacks.)*

Naming `src/opendv/project/stores/` avoids colliding with sibling Layer-2 `src/opendv/storage/` (Step-7 SQL/format emitters).

---

### 3. On-Disk Layout, State Ownership, and SQLite Schemas

Durable per-project directories live strictly separate from volatile runtime coordination directories so open runtime handles never block Windows directory renames and readiness checks never open $N$ project SQLite files:

```text
<OPENDV_HOME>/ (.opendv/)
├── .locks/
│   ├── _registry.lock                  # Workspace-level creation/import/replace/delete lock
│   └── <project_id>.lock               # Cross-OS per-project mutex for leases & writes
├── .runtime/
│   ├── runtime.sqlite (+ -wal/-shm)    # Leases, control signals, run_events, run_state_records
│   └── projects/
│       └── <project_id>/
│           ├── proving_samples/        # HMAC-tokenized Step-2/3 proving row caches
│           └── targets/                # Disposable compiled SQL/dbt/Parquet Step-7 outputs
│               └── duckdb_local/
│                   └── <project_id>.duckdb
└── projects/
    ├── .staging-<uuid>/                # Private SqliteProjectStore staging dir before os.rename / swap
    ├── .backup-replace-<uuid>/         # Private rollback backup held briefly during replace_project swap
    ├── .trash-<uuid>/                  # Quarantined directory swept on startup (> 1h age guard)
    └── <project_id>/
        ├── project.sqlite (+ -wal/-shm)# Per-project WAL DB (PRAGMA user_version = 1)
        └── sources/
            └── <source_id>/
                └── <revision_id>/
                    └── <safe_filename> # Immutable per-revision source file w/ extension

<OS_USER_STATE>/opendv/host_id          # Owner-only UUIDv4 resolved via resolve_user_state_dir
  ├── Windows: %LOCALAPPDATA%\opendv\host_id
  ├── macOS:   ~/Library/Application Support/opendv/host_id
  └── Linux:   ${XDG_STATE_HOME:-~/.local/state}/opendv/host_id
```

| State Category | Owning Store | `export_policy` / Location | Notes |
| :--- | :--- | :--- | :--- |
| Projects, `WaveRecord`, `wave_pinned_revisions`, `sources` registry & consent | `ProjectStore` | `core_project_state` (`sources.json` in bundle) | `sources` is authoritative for `uri_or_filename`, `connector_config_json`, `status`, and `approved_scan_pages_json` consent while mirroring active `core.source_profile` / `core.document_map` pointers; `wave_pinned_revisions` pins per-wave immutable `core.source_profile`, `core.document_map`, `core.source_attachment`, and `core.ocr_receipt` snapshots (`source_id` indexed for `locked_in_wave` reads). |
| `17` `core_project_state` `core.*` kinds (`core.ontology`, `core.vault_ir`, `core.evolution_lock`, `core.horizon_assumption`, `core.concept_memory`, `core.staged_candidate`, `core.ontology_proposal`, `core.vault_waiver`, `core.ontology_waiver`, `core.source_profile`, `core.document_map`, `core.target_manifest`, `core.target_config`, `core.audit_log`, `core.grounding_receipt`, `core.ocr_receipt`, `core.mcp_receipt`) | `ProjectStore` | `core_project_state` | Stored uniformly in `artifacts` as `ArtifactEnvelope` rows (with `core.source_attachment` below completing all `18` `ArtifactKind` entries). `core.document_map` persists `approved_scan_pages=[]`, and workflow/MCP readers hydrate `DocumentMap.approved_scan_pages` at read time from `WaveRecord.frozen_source_consent` (when `SEALED`) or `SourceSummary.approved_scan_pages` (when `OPEN`). |
| Uploaded source attachments (`core.source_attachment`) | `ProjectStore` | `full_demo` | Immutable revision-scoped `sources/<source_id>/<revision_id>/<safe_filename>` written via `atomic_write_bytes`. |
| Volatile `run_state`, `run_checkpoint`, `attempt_snapshot`, `cegar_result` | `RuntimeCoordinationStore` | `.opendv/.runtime/runtime.sqlite` (`run_state_records`) | Crash-durable across Step-6 `HOLD_CHECKPOINTED` runs without contending on `project.sqlite` or serializing Layer-3 `DVModelingResult` inside `ProjectStore`; purged per `project_id` on delete/replace. |
| Active leases (`active_job_lease:*`, `duckdb_write:*`, `duckdb_export_read:*`), `control_signal`, `RunStreamEvent` | `RuntimeCoordinationStore` | `.opendv/.runtime/runtime.sqlite` | Bounded TTL (`compute_job_lease_ttl`) + OS liveness probes; `list_active_leases()` targets `< 1 ms` latency. |
| Proving sample caches, disposable Step-7 target files (`ArtifactFileSpec`), & live DuckDB files | `RuntimeCoordinationStore` / runtime dir | `.opendv/.runtime/projects/<id>/` | Compiled Step-7 SQL/dbt/Parquet outputs regenerate from sealed IR + `core.target_config`; DuckDB snapshots under shared `duckdb_export_read` for `--full-demo`. |

#### 3.1 Per-Project SQLite Schema (`.opendv/projects/<id>/project.sqlite`)

```sql
-- Executed on every ephemeral connection open inside SqliteProjectStore:
-- PRAGMA foreign_keys = ON;
-- PRAGMA busy_timeout = 5000;
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    domain_namespace TEXT NOT NULL,
    open_wave_id TEXT,
    latest_sealed_wave_id TEXT,
    active_ontology_rev_id TEXT,
    active_vault_ir_rev_id TEXT,
    settings_snapshot_json TEXT NOT NULL,
    lease_fence_epoch INTEGER NOT NULL DEFAULT 0,
    deleting_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS waves (
    wave_id TEXT PRIMARY KEY,
    wave_number INTEGER NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'SEALED')),
    certification_status TEXT CHECK (certification_status IN ('CERTIFIED_FAST', 'CERTIFIED') OR certification_status IS NULL),
    ontology_rev_id TEXT,
    active_vault_ir_rev_id TEXT,
    evolution_lock_rev_id TEXT,
    frozen_consent_json TEXT,
    sealed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_waves_single_open ON waves(status) WHERE status = 'OPEN';

CREATE TABLE IF NOT EXISTS wave_pinned_revisions (
    wave_id TEXT NOT NULL REFERENCES waves(wave_id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES artifacts(revision_id),
    role TEXT NOT NULL,
    source_id TEXT,
    PRIMARY KEY (wave_id, revision_id, role)
);
CREATE INDEX IF NOT EXISTS idx_wave_pins_revision ON wave_pinned_revisions(revision_id);
CREATE INDEX IF NOT EXISTS idx_wave_pins_source ON wave_pinned_revisions(source_id, wave_id) WHERE source_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    uri_or_filename TEXT NOT NULL,
    binary_sha256 TEXT,
    connector_config_json TEXT NOT NULL,
    status TEXT NOT NULL,
    table_count INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    active_profile_rev_id TEXT,
    active_doc_map_rev_id TEXT,
    tables_index_json TEXT NOT NULL,
    approved_scan_pages_json TEXT NOT NULL DEFAULT '[]',
    attached_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sources_status ON sources(status);

CREATE TABLE IF NOT EXISTS artifacts (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    revision_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    artifact_key TEXT NOT NULL,
    wave_id TEXT REFERENCES waves(wave_id) ON DELETE SET NULL,
    run_id TEXT,
    parent_rev_id TEXT,
    content_sha256 TEXT NOT NULL,
    payload_json TEXT,
    input_provenance_json TEXT,
    attachment_ref TEXT,
    metadata_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_artifacts_active_key ON artifacts(kind, artifact_key) WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_artifacts_kind_wave_seq ON artifacts(kind, wave_id, seq_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_run_seq ON artifacts(run_id, seq_id) WHERE run_id IS NOT NULL;
```

Key index and immutability rules:
*   When Wave $N+1$ supersedes an `immutable` or `mutable` artifact under `(kind, artifact_key)`, `ProjectService` passes `deactivate_prior_active=True` so the store clears `is_active = 0` on the superseded row before inserting the new active row (`wave_pinned_revisions` guards in `ProjectService` block content edits or `ArtifactDeleteOp` deletions on revisions pinned in `SEALED` waves, never `is_active = 0` supersession in a newer `OPEN` wave). All `append_only` writes store `is_active = 0` (via `ProjectService` normalization), exempting them from `idx_artifacts_active_key` while remaining queryable by `(kind, wave_id, seq_id)` and `(run_id, seq_id)`. `list_artifacts(..., is_active_only=False)` returns all matching rows by default and filters `WHERE is_active = 1` when `is_active_only=True`.
*   `sources` stores authoritative connector configuration, upload status, and `approved_scan_pages_json` consent while mirroring active `core.source_profile` / `core.document_map` head columns computed atomically inside `ProjectService.commit_changeset` (exposed on `ProjectView.sources` via `SourceSummary.approved_scan_pages`). `core.document_map` stores `approved_scan_pages=[]`, and at `wave seal`, `waves.frozen_consent_json` snapshots each bound source's active `approved_scan_pages` list so subsequent Wave $N+1$ consent or `sources` reattach changes never alter historical Wave $N$ reads.

#### 3.2 Workspace Runtime Schema (`.opendv/.runtime/runtime.sqlite`)

```sql
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS leases (
    lease_key TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    lease_kind TEXT NOT NULL CHECK (lease_kind IN ('active_job_lease', 'duckdb_write', 'duckdb_export_read')),
    target_id TEXT,
    holder_run_id TEXT NOT NULL,
    holder_pid INTEGER NOT NULL,
    process_start_ts INTEGER NOT NULL,
    host_id TEXT NOT NULL,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    harness_provider TEXT,
    step TEXT,
    heartbeat_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_leases_project ON leases(project_id, lease_kind);

CREATE TABLE IF NOT EXISTS control_signals (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    signal_id TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ctrl_proj_run_seq ON control_signals(project_id, run_id, seq);

CREATE TABLE IF NOT EXISTS run_events (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    step TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, seq)
);

CREATE TABLE IF NOT EXISTS run_state_records (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    record_kind TEXT NOT NULL CHECK (record_kind IN ('run_state', 'run_checkpoint', 'attempt_snapshot', 'cegar_result')),
    seq INTEGER NOT NULL DEFAULT 0,
    attempt_id TEXT,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, record_kind, seq)
);
CREATE INDEX IF NOT EXISTS idx_run_state_proj_kind ON run_state_records(project_id, record_kind, updated_at);
```

Run event retention keeps a single workspace `runtime.sqlite` and prunes `run_events` back to `10,000` rows per `(project_id, run_id)` on every `100`th insert past capacity (`seq > 10_000 and seq % 100 == 0`) inside the append transaction (bounded at `<= 10,099` rows), eliminating unbounded JSONL scans without splitting into $N+1$ runtime databases.

---

### 4. Concurrency, Lease Fencing, and Directory Lifecycle

Cross-store coordination enforces one global lock hierarchy and separates durable write fencing (`active_job_lease`) from target DuckDB locks:

```text
Global Lock Hierarchy:
.opendv/.locks/_registry.lock  -->  .opendv/.locks/<project_id>.lock  -->  project.sqlite  -->  runtime.sqlite
```

```mermaid
sequenceDiagram
    participant Lock as ".opendv/.locks/p1.lock"
    participant RT as "runtime.sqlite"
    participant DB as "projects/p1/project.sqlite"
    participant SVC as "ProjectService (core)"
    participant W1 as "Run W1 (Epoch E+1)"
    participant U as "Unleased Write U (expected_revisions)"
    participant Z as "Delayed Worker Z (Epoch E)"

    W1->>Lock: Acquire locked_file_access(p1)
    W1->>RT: Check active_job_lease:p1 (empty or expired/dead)
    W1->>DB: BEGIN IMMEDIATE -> UPDATE projects SET lease_fence_epoch = E + 1
    W1->>RT: Upsert active_job_lease:p1 (epoch=E+1, host_id, ttl=compute_job_lease_ttl)
    W1->>Lock: Release lock
    Z->>Lock: Acquire locked_file_access(p1)
    Z->>SVC: commit_changeset(holder_run_id=Z, required_lease_epoch=E)
    SVC->>DB: Epoch / active lease check fails (E != E+1)
    SVC->>RT: Lookup current lease context
    SVC-->>Z: Reject 409 PROJECT_JOB_ACTIVE (context.reason="stale_lease_epoch")
    Z->>Lock: Release lock
    W1->>Lock: Release active_job_lease:p1 (epoch=E+2)
    U->>Lock: Acquire locked_file_access(p1)
    U->>RT: Verify zero live active_job_lease:p1 (evict expired if needed -> epoch stays E+2)
    U->>DB: commit_changeset(required_lease_epoch=E+2, bump_lease_epoch=False, expected_revisions)
    DB-->>U: CommitResult(lease_fence_epoch=E+2)
    U->>Lock: Release lock
```

*   **Stale-Writer Fencing, `renew_job_lease`, & `force_release_lease`:** `ProjectChangeSet.required_lease_epoch` is mandatory (non-optional). Every mutating `ProjectService` call—leased or unleased—acquires `.opendv/.locks/<id>.lock` in `project/core/service.py`. Leased commits (`holder_run_id is not None`) verify an unexpired matching `holder_run_id` row in `runtime.sqlite` alongside `required_lease_epoch == projects.lease_fence_epoch`. Unleased mutations (`source attach`, `ontology commit`, `wave seal`, settings patch) verify zero live `active_job_lease:<id>` rows (evicting any expired/dead lease with an epoch bump) and check `expected_revisions` (`409 REVISION_CONFLICT` on concurrent key collisions) **without** bumping `lease_fence_epoch`, preventing spurious `409 PROJECT_JOB_ACTIVE` errors across concurrent unleased writes to disjoint keys. Whenever an active lease conflicts or an epoch is stale, `ProjectService` catches the store error and populates `ProblemDetails.context` from `RuntimeCoordinationStore`. `ProjectService.renew_job_lease()` acquires `.locks/<id>.lock`, checks `lease_epoch == projects.lease_fence_epoch`, and delegates to `RuntimeCoordinationStore.renew_lease()`, which fails closed (`409 PROJECT_JOB_ACTIVE`, `context.reason="lease_missing_or_expired"`) whenever a row is absent, expired (`expires_at < now`), or `holder_run_id` mismatches. On normal `release_job_lease`, expired eviction, `force_release_lease`, or `replace_project`, `.locks/<id>.lock` is held and `projects.lease_fence_epoch` advances monotonically (`force_release_lease` also deletes live rows in `runtime.sqlite` and commits an `AuditLogRecord`).
*   **`duckdb_write` vs. `duckdb_export_read` Isolation:** Only `active_job_lease` transitions (`claim`, `release`, expired eviction), `force_release_lease`, and `replace_project` advance `projects.lease_fence_epoch`. Target-level `duckdb_write:<id>:<target_id>` (claimed by `StorageService` around `materialize_duckdb_local`) and non-exclusive `duckdb_export_read:<id>:<target_id>:<reader_id>` (claimed by `StorageService.query_target` inside `try ... finally:` and by `export_bundle` *before* releasing `.locks/<id>.lock` after its metadata snapshot) never bump `projects.lease_fence_epoch` (no SQL `refcount` needed). Multiple `duckdb_export_read` readers co-exist without blocking each other; `duckdb_write` claims block only on conflicting `duckdb_write` or active `duckdb_export_read:*` rows; `delete_project` and `replace_project` block if any `active_job_lease:*`, `duckdb_write:*`, or `duckdb_export_read:*` row exists. `ErrorCode.PROJECT_JOB_ACTIVE` description covers `active_job_lease`, `duckdb_write`, `duckdb_export_read`, and `stale_lease_epoch`.
*   **Cross-OS Lock Guards & Tri-State Liveness (`project/_os/` + `service/os_platform.py`):**
    *   *Mutex Safety & Timeout Mapping:* In `project/_os/locks.py`, `_PATH_LOCKS` refcount updates and identity-checked eviction (`_PATH_LOCKS.get(key) is entry and entry.refcount == 0`) run inside `_PATH_LOCKS_GUARD`; POSIX locks verify post-`flock` `(st_dev, st_ino)` (`os.fstat(fd)` vs `os.stat(lock_path)`) with retry (`docs/24` §2.7); and retryable lock-acquisition busy timeouts (`EAGAIN`/`EACCES`/`WinError 33`) map to `409 PROJECT_JOB_ACTIVE` (`context={"reason": "lock_timeout"}`) rather than `500`.
    *   *Host Identity & Tri-State OS Probes:* `service/os_platform.py` retains `resolve_user_state_dir` (`<OS_USER_STATE>/opendv/host_id`), `resolve_opendv_home`, and `validate_workspace_containment`, passing `host_id` into `SqliteRuntimeStore`. Leases with `holder_host_id != local_host_id` stay TTL-governed; same-host liveness in `project/_os/proc_fs.py` uses an explicit tri-state probe (`ALIVE | DEAD | INACCESSIBLE`): Linux `/proc/<pid>/stat`, Win32 `OpenProcess` + `GetProcessTimes` (`ERROR_ACCESS_DENIED` / `WinError 5` -> `INACCESSIBLE`, TTL-governed instead of `0`), and macOS `proc_pidinfo(pid, PROC_PIDTBSDINFO)` (`ESRCH` -> `DEAD`; `EPERM` + `os.kill(pid, 0)` -> `INACCESSIBLE`, TTL-governed; reject `<= 0` scalar start ticks).
    *   *Async Offloading:* Whenever async Layer-4/5 code invokes synchronous `ProjectService` or `ParsingService`, calls run inside `asyncio.to_thread()`.
*   **Unified Creation & Atomic Import (`init`, `conflict="fail"|"rename"|"replace"`):**
    `SqliteProjectStore.replace_project(..., allow_new=...)` builds `.staging-<uuid>/` internally (writing `project.sqlite`, `waves`, `wave_pinned_revisions`, `sources`, `artifacts`, and copied `sources/` attachments), checkpoints WAL (`TRUNCATE`), closes handles, and publishes via `os.rename(staging, target)`. `ProjectService.init_project` uses `allow_new=True` with `wave-1` (`OPEN`). On `import`, Layer-4 `importer.py` validates the archive and extracts temporary attachment and `--full-demo` DuckDB files *before* acquiring `_registry.lock -> <id>.lock` (preventing large extraction from stalling global workspace locks past `15 s`). Under `_registry.lock -> <id>.lock` and zero live leases: `conflict="rename"` probes `<id>-copy`, `<id>-copy-1`, ... (`importer.py`); `conflict="fail"` and `conflict="rename"` call `replace_project(..., allow_new=True)` for atomic multi-wave creation; `conflict="replace"` swaps existing `.opendv/projects/<id>/` via `.backup-replace-<uuid>` (`replace_with_retry`), purges runtime rows via `RuntimeCoordinationStore.purge_project_runtime_state(resolved_pid)`, and removes stale `.runtime/projects/<resolved_pid>/`. Across all three conflict modes, any `--full-demo` `targets/duckdb_local/` database moves into `.opendv/.runtime/projects/<resolved_pid>/targets/duckdb_local/<resolved_pid>.duckdb` strictly after the durable swap commits.
*   **Corrupt-Safe `delete_project` (`allow_corrupt=True`):** Under `_registry.lock -> <id>.lock` and zero live leases, when `project.sqlite` is healthy, `SqliteProjectStore.mark_deleting_and_remove` tombstones `deleting_at`, checkpoints WAL (`TRUNCATE`), and renames `.opendv/projects/<id>` to `.trash-<uuid>` via `replace_with_retry` (re-invokable on already-tombstoned `deleting_at IS NOT NULL` folders if a prior rename hit transient lock contention). When `project.sqlite` is missing or fails integrity open via `FileNotFoundError`, `SQLITE_CORRUPT`, `SQLITE_NOTADB`, or `PRAGMA quick_check` (never `SQLITE_BUSY`!) with `allow_corrupt=True`, SQLite writes are bypassed and the folder quarantines directly to `.trash-<uuid>`. Then `ProjectService` runs `purge_project_runtime_state(project_id)` and `remove_runtime_project_dir(project_id)`, and `OpenDVService.delete_project` removes `PROVING_SALT_<project_id>` from `KeyringSecretStore`.
*   **Ephemeral SQLite Hygiene, Tombstone Guards & Startup Sweep:**
    *   *Per-Call Connection & `?mode=ro` Recovery:* Both SQLite stores open per-call connections inside `try ... finally: conn.close()` with `PRAGMA foreign_keys = ON` and `PRAGMA busy_timeout = 5000` (`tmp_path` conformance tests avoid `:memory:` handle loss). Read paths pass `models/_security_guards.py` symlink/ancestor checks, hold `.locks/<id>.lock` during multi-query bundle export snapshots, use `?mode=ro` URIs, and when encountering an unrecovered `-wal` error fall back to a brief read-write open under lock for WAL recovery (or raise `INTERNAL_SERVER_ERROR` / `UNSAFE_WAL_FILESYSTEM` if unwritable).
    *   *Tombstone & Corrupt Handling:* `get_project_view()`, `commit_changeset()`, and `ProjectService.claim_job_lease()` enforce `deleting_at IS NULL` (`404 RESOURCE_NOT_FOUND` when tombstoned). `list_projects()` skips dot-prefixed internal directories, symlinks, `deleting_at` tombstones, and corrupt DBs (recorded in `DoctorResponse.project_store`), while `get_project_view(id)` raises `404 RESOURCE_NOT_FOUND` or `SQLITE_CORRUPT` errors directly.
    *   *Startup Sweep & Shutdown:* Startup sweeps remove `.trash-*`, `.staging-*`, `.backup-replace-*`, and orphaned `<OS_USER_STATE>/opendv/parse_spill/` entries older than `1` hour (`DoctorResponse.project_store.obsolete_root_sqlite` also flags workspace-root `.opendv/project.sqlite`). `OpenDVService.close()` runs in FastAPI lifespan shutdown, `CliClient`/`run_cli_action` `finally:`, and `run_mcp_stdio_server` `finally:`.

---

### 5. Explicit Multi-Wave Lifecycle (`OPEN -> SEALED`) and Pointer Model

Wave state rules live inside `src/opendv/project/core/waves.py` and `ProjectService`, keeping `ProjectStore` free of wave policy logic:

```mermaid
stateDiagram-v2
    [*] --> Wave1_OPEN : project init (auto-open wave-1)
    Wave1_OPEN --> Wave1_SEALED : wave seal / vault build --seal / storage migrate --seal (CERTIFIED + undrifted)
    Wave1_SEALED --> Wave2_OPEN : untargeted source attach / ontology commit / vault build (workflow)
    Wave1_SEALED --> Wave1_SEALED : explicit --wave wave-1 write returns 409 WAVE_SEALED
    Wave2_OPEN --> Wave2_SEALED : explicit seal when CERTIFIED
```

*   **Pointer Cutover (`active_wave_id` Retired):** `ProjectState`, `ProjectSummary`, `BundleProjectSnapshot`, and `VaultStatusResp` replace `active_wave_id` with `open_wave_id`, `latest_sealed_wave_id`, and `active_vault_ir_rev_id`. `WaveEvolutionInput.prior_wave_id` carries logical `wave_id` (`"wave-1"`), and `resolve_evolution_lock_for_wave` (`_vault_revisions.py:108-147`) reads `WaveRecord.evolution_lock_rev_id` from `latest_sealed_wave_id`.
*   **Explicit-Only Sealing & Expanded `InputProvenance` Verification:** When `core.vault_ir` is written, workflows populate `ArtifactEnvelope.input_provenance` (Section 2, `InputProvenance`). Any modeling-relevant `opendv project settings set` change or `SourceSummary.approved_scan_pages` change clears `certification_status` to `None` on the active `OPEN` wave (`active_vault_ir_rev_id` remains readable via `GET /vault/ir` for diffing until rebuilt, with `VaultStatusResp.certification_status=None`). Sealing runs exclusively via `opendv project wave seal`, `vault build --seal`, or `storage migrate --seal`. `VaultBuildReq(seal=True)` with `policy="fast"` or `"symbolic_only"` fails upfront with `422 VERIFICATION_GATE_FAILED` before launching the `202` task; async verified `CERTIFIED` runs call `seal_wave` upon non-hold completion. `storage migrate --seal` preflight-checks `CERTIFIED` + undrifted `InputProvenance`, acquires `active_job_lease` + `duckdb_write` before DuckDB (or non-DuckDB) ETL, releases `duckdb_write`, and calls `seal_wave(..., release_lease_key=...)` atomically inside one `.locks/<id>.lock` scope. `ProjectService.seal_wave` verifies optional caller `expected_provenance` alongside live `ProjectView` inputs against `core.vault_ir.input_provenance` (`409 REVISION_CONFLICT` on drift), freezes `approved_scan_pages` into `waves.frozen_consent_json`, materializes `wave_pinned_revisions` rows with non-null `source_id` bindings (`core.source_profile`, `core.document_map`, `core.source_attachment`, and `source_binary_sha256`-matched `core.ocr_receipt`), and transitions `status="SEALED"`.
*   **Immutability (`w.status = 'SEALED'`), Historical `--wave` Resolution, & Source Deletion:** Both `409 WAVE_SEALED` checks (revisions, attachments, deletes) and `SourceSummary.locked_in_wave` (`"wave-<N>"` formatted from `MIN(wave_number)` joining `waves w ON w.wave_id = wave_pinned_revisions.wave_id` on `source_id` + `w.status = 'SEALED'`) filter strictly to `SEALED` waves so inherited `OPEN`-wave pins never lock prematurely. `SourceMutation(action="delete")` on a source bound in any `SEALED` wave raises `409 SOURCE_COMMITTED_IN_VAULT`. Wave $N+1$ source reattach writes new immutable `core.source_profile` / `core.document_map` / `core.source_attachment` revisions without touching prior sealed pins. Historical `--wave` reads (`GET /vault/ir`, `POST /vault/verify`, `storage compile`, `storage migrate`, `load_verifier_inputs`, `resolve_readable_source_path`) resolve `core.source_profile`, `core.document_map`, `core.source_attachment`, `source_binary_sha256`-matched `core.ocr_receipt`, and `WaveRecord.frozen_source_consent` from `wave_pinned_revisions` (hydrating `DocumentMap.approved_scan_pages` on read), and verify `SourceBlob.binary_sha256 == expected_binary_sha256` on local workspace files (`409 REVISION_CONFLICT` / `SOURCE_BINARY_ABSENT` on external modification).
*   **Lazy Wave $N+1$ Auto-Open & `storage compile` vs. `migrate`:** Untargeted upstream/regenerative workflow writes when `open_wave_id is None` (`source attach/reattach/upload`, `ontology construct/commit`, `vault build`) call `ProjectService.open_next_wave_if_needed(view, allow_auto_open=True)` inside `project/core/`, passing explicit `WaveMutation(action="insert", ...)` and inherited active `WavePinOp` rows (`source_profile`, `document_map`, `source_attachment`, `ontology`, `evolution_lock`, `concept_memory`, `target_config`) to `commit_changeset`. Untargeted interactive Step-6 actions (`vault waive`, `horizon-review`, `S6-06 STEER`) do not auto-open waves when `open_wave_id is None` (`422 VERIFICATION_GATE_FAILED`). Raw `artifact_put` is `steward_full`-only (`403 CAPABILITY_DENIED` under `read_only`/`agent_stage`; `409 WAVE_SEALED` if sealed); `agent_stage` uses typed `concept_memory_update` / `ontology_construct` instead. Non-sealing (`target-read-only`) `storage compile` defaults to `latest_sealed_wave` IR when an `OPEN` wave lacks an IR (appending `core.target_manifest` without modifying DuckDB targets), whereas mutating `storage migrate` requires `--wave` (`422 VERIFICATION_GATE_FAILED` if omitted; `404 RESOURCE_NOT_FOUND` if the target wave lacks a certified IR).

| Project Wave State | `source attach/reattach/upload`, `ontology construct/commit`, `vault build` | `source approve-scan` / `source detach` | `vault waive`, `horizon-review`, `S6-06 STEER` | `wave seal` | `GET /vault/ir` vs. `vault verify` / `storage compile` *(non-sealing)* | `storage migrate` *(mutating)* |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `OPEN` (no IR yet) | Writes into `open_wave` | Updates `open_wave` (`detach` fails `409 SOURCE_COMMITTED_IN_VAULT` if pinned in sealed wave) | Fails `404`/`422` (no IR) | Fails `422 VERIFICATION_GATE_FAILED` | Reads `latest_sealed_wave` IR if present (or `--wave`), else `404` | Targets `--wave` if it holds an IR (e.g. `latest_sealed_wave`), else `404` (`422` if `--wave` omitted) |
| `OPEN` (post-drift stale IR, `certification_status=None`) | Updates `open_wave` | Updates `open_wave` (scan edit keeps cert cleared) | Allowed in `open_wave` | Fails `422 VERIFICATION_GATE_FAILED` | `GET /vault/ir` returns stale IR (`certification_status=None`); `vault verify` fails `422 VERIFICATION_GATE_FAILED` unless `--wave` targets prior sealed IR | Fails `422 VERIFICATION_GATE_FAILED` unless `--wave` targets prior sealed IR |
| `OPEN` (`CERTIFIED_FAST`) | Updates `open_wave` (clears cert on drift) | Clears cert -> `None` on consent edit | Allowed in `open_wave` | Fails `422 VERIFICATION_GATE_FAILED` | Reads `open_wave` IR (`--wave` overrides) | Allowed locally (`--seal` rejected `422`) |
| `OPEN` (`CERTIFIED`) | Updates `open_wave` (clears cert on drift) | Clears cert -> `None` on consent edit | Allowed in `open_wave` | Seals `open_wave` if undrifted | Reads `open_wave` IR (`--wave` overrides) | Allowed; claims `active_job_lease`, runs ETL, releases & seals atomically (`--seal`) |
| `open_wave_id=None` (`latest_sealed=N`) | Untargeted write auto-opens `wave-(N+1)`; `--wave wave-N` fails `409 WAVE_SEALED` | `approve-scan` auto-opens `wave-(N+1)`; `detach` on sealed-pinned source fails `409 SOURCE_COMMITTED_IN_VAULT` | `--wave wave-N` fails `409 WAVE_SEALED`; untargeted fails `422 VERIFICATION_GATE_FAILED` | Fails `409 WAVE_SEALED` | Reads `latest_sealed_wave` IR; `compile` appends `core.target_manifest` | Allowed (`append_only` receipts/manifests; never alters frozen inputs) |

---

### 6. Closed `ArtifactKind` Policies (`18` Kinds) and Layer-4 Streaming `.opendv.zip` Codecs

Static rules for the `18` durable artifact kinds live exclusively on code-defined `ARTIFACT_KIND_POLICIES` in Layer-1 `src/opendv/models/project_spi.py` (`core.target_artifact` is omitted; Step-7 generated files remain disposable in `.runtime/projects/<id>/targets/`):

*   **Naming, `immutable` vs. `mutable` & `ArtifactScope` Rules:** `ArtifactKind` enforces lowercase dot-separated `core.*` strings (no colons, avoiding NTFS Alternate Data Stream rejection in `models/_security_guards.py`); unknown strings fail with `400 SYNTAX_INVALID_ARGUMENT` (`context={"artifact_kind": "<kind>"}`). `immutable` kinds never overwrite in place—every write creates a new `revision_id` with `parent_rev_id`, supersedes active pointers (`is_active = 0` on prior active row), and forbids deletion once pinned in any `SEALED` wave (`409 WAVE_SEALED`). `mutable` kinds represent current working state (`core.concept_memory`, `core.staged_candidate`, `core.ontology_proposal`, `core.target_config`), allow `ArtifactDeleteOp` when unpinned, and govern post-seal writes via `sealed_wave_policy`: `core.target_config` (`sealed_wave_policy="append_only"`) permits writes with no open wave, whereas `core.concept_memory` (`sealed_wave_policy="freeze"`) requires an active `OPEN` wave. `append_only` rows always store `is_active = 0` and append chronologically.
*   **Instance Storage & Digest Verification:** `ArtifactEnvelope` persists `(revision_id, kind, key, wave_id, run_id, parent_rev_id, content_sha256, payload, input_provenance, attachment_ref, metadata, is_active, created_at)`. `ProjectService.commit_changeset` recomputes and verifies `op.content_sha256` against `sha256_jcs(payload)` or attachment bytes before calling `ProjectStore`.

| Canonical `ArtifactKind` | `scope` | `mutability` | `is_binary` | `export_policy` | `sealed_wave_policy` |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `core.ontology` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.vault_ir` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.evolution_lock` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.horizon_assumption` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.concept_memory` | `project` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.staged_candidate` | `wave` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.ontology_proposal` | `wave` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.vault_waiver` | `wave` | `append_only` | `False` | `core_project_state` | `freeze` |
| `core.ontology_waiver` | `wave` | `append_only` | `False` | `core_project_state` | `freeze` |
| `core.source_profile` | `source` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.document_map` | `source` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.source_attachment` | `source` | `immutable` | `True` | `full_demo` | `freeze` |
| `core.target_manifest` | `wave` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.target_config` | `project` | `mutable` | `False` | `core_project_state` | `append_only` |
| `core.audit_log` | `project` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.grounding_receipt` | `wave` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.ocr_receipt` | `source` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.mcp_receipt` | `run` | `append_only` | `False` | `core_project_state` | `append_only` |

Streaming single-handle bundle codecs stay in Layer-4 `src/opendv/service/bundles/` (`exporter.py`, `importer.py`, `_bundle_validate.py`, `zip_guard.py`) orchestrated against `ProjectService` and `RuntimeCoordinationStore` (`_bundle_ports.py` retired in Phase 3):

*   **Single `bundle_version="2.0"` Archive & Schema Sync:** Archive contains `manifest.json`, `project.json`, `waves.json`, `wave_pinned_revisions.json`, `sources.json`, `artifacts/` (grouped JSON envelopes + append-only `.jsonl` exports), plus `sources/<source_id>/<revision_id>/<safe_filename>` and `targets/duckdb_local/` under `--full-demo`. `schemas/v2/project-bundle-v2.schema.json` updates in lockstep to validate `open_wave_id`, `latest_sealed_wave_id`, `active_vault_ir_rev_id`, `WaveRecord[]` (`frozen_source_consent`), `wave_pinned_revisions[]`, `sources[]`, and `artifacts/`.
*   **Single-Handle Streaming Security & Inner Envelope Verification:** `export_bundle` claims shared `duckdb_export_read` (before releasing `.locks/<id>.lock` after reading metadata) and streams source attachments / `--full-demo` DuckDB files in `64 KB` chunks, eliminating `exporter.py:268`'s full-file `in_f.read()` buffer spike. `import_bundle` opens the archive once via an `O_NOFOLLOW` `ZipFile` file descriptor with explicit `stop_roots` (`abspath` + `realpath` preventing false macOS `/tmp -> /private/tmp` symlink errors), streams `manifest.json` first via deduplicated `ZipInfo` (`<= 4 MB`, checking ratio inside the chunk loop), enforces `MAX_BUNDLE_ENTRIES = 500` (`zip_guard.py:22`, matching `parsing/parsers/_zip_guard.py:17`), caps total decoded JSON at `<= 32 MB`, exempts `targets/duckdb_local/target_manifest.json` from `_is_binary_member` (`zip_guard.py:213-214`, failing closed with `422 ARCHIVE_SECURITY_VIOLATION` on `ValidationError`), caps individual JSON objects / `.jsonl` lines (and `target_manifest.json`) at `<= 16 MB`, runs a string-and-escape-aware lexer verifying bracket depth `<= 64` prior to `json.loads` (`RecursionError -> 422 ARCHIVE_SECURITY_VIOLATION`), streams binaries in `64 KB` chunks (`<= 250 MB` uncompressed, `<= 100x` ratio), and extends `zip_guard.py:197-199`'s existing `.startswith((".lock", ".staging", ".tmp"))` prefix check with `.runtime`, `.trash-`, and `.backup-replace-`. Inside `prevalidate_bundle_entries`, import verifies every inner `ArtifactEnvelope.content_sha256` against `sha256_jcs(payload)` and validates `waves.json` invariants (`<= 1` `OPEN` wave, `SEALED` requires `CERTIFIED`, valid pin refs).
*   **Layer-4 Integrity Verification & Rename / Routing Transforms:** Because codecs remain in Layer 4, `importer.py` runs verification directly: `core.grounding_receipt` sets `provenance="imported_unverified"` and checks `reference_pack_sha256` against `get_bundled_fibo_pack_sha256()` plus `schema_fingerprint` against `SourceProfile`; `core.ocr_receipt` checks `source_binary_sha256` / `document_map_rev_id` and page digests against `DocumentMap` / `SourceSummary`; and `core.mcp_receipt` records `unverified_receipt_ids`. On `conflict="rename"`, Layer-4 import rewrites `CertifiedVaultIR.project_id`, `duckdb_local/<resolved_pid>.duckdb`, and `TargetManifest.generated_files`, recomputing `ArtifactEnvelope.content_sha256` via JCS on mutated envelopes before atomic snapshot commit (`replace_project(..., allow_new=True)`), and extracts any `--full-demo` `targets/duckdb_local/` database into `.runtime/projects/<resolved_pid>/targets/duckdb_local/` across `fail`, `rename`, and `replace` post-commit.

---

### 7. Unified Stdio MCP, REST/CLI Surfaces, Error Catalog (`34 -> 36`), and `REQ-DOC-01`

#### 7.1 Unified Stdio MCP (`opendv mcp serve`) in Layer 5

Extend the stdio MCP server in `src/opendv/cli/mcp_stdio.py` (leaving Step-4 internal HTTP `JobMcpBroker` untouched in Layer 4) while reusing shared wrappers, `SpilloverRef`, and PII masking helpers from `src/opendv/service/_mcp_parse_tools.py` and `src/opendv/service/_mcp_scout_tools.py`. Transport-level capability gating and PII/OCR redaction live exclusively in Layer-5 `src/opendv/cli/_mcp_surface_project.py` (or `_mcp_surface_state.py`), `_mcp_surface_lifecycle.py`, and `_mcp_resources.py` (never inside Layer-1 `models/project_spi.py` or Layer-2 `ProjectService`):

*   **Flags & Profile Matrix (`4dc8e29` Backward-Compatible):** `opendv mcp serve [--profile project|state|parsing|all] [--capability read_only|agent_stage|steward_full] [--project <id>] [--transport stdio] [--allow-root <dir>] [--allow-unredacted|--no-allow-unredacted] [--max-inline-bytes <n>] [--spill-dir <dir>]`. Preserving `--profile` keeps `4dc8e29` callers intact: `--profile project` exposes the `17` Step 1–7 domain lifecycle tools (`3` shared read tools + `14` ontology/vault/storage workflow tools, requiring `--project`); `--profile state` exposes the `17` pure project/wave/artifact/source/lease state tools and bounded resources (optional `--project`); `--profile parsing` preserves the `6` `PARSING_MCP_TOOL_NAMES` tools (`parse_spec`, `parse_inspect`, `parse_extract`, `parse_render_page`, `parse_validate_ir`, `parse_export_ir`, forbidding `--project`); and `--profile all` combines all surfaces (omitting workspace `project_list` when `--project` is set, requiring `--project`). Defaults are fail-closed (`--profile project --capability read_only --transport stdio`). Passing `--project` on `parsing`, parsing flags (`--allow-root`, `--allow-unredacted`, `--max-inline-bytes`, `--spill-dir`) on `project`/`state`, or non-`stdio` `--transport` fails fast with `SYNTAX_INVALID_ARGUMENT`.
*   **Layer-5 Capability Profiles (`--capability`):** Under `D18`, `--capability` bounds IDE assistants and external agents across both workflow/state tools and parsing egress. Disallowed tools or flags are omitted from `tools/list` and rejected server-side with `403 CAPABILITY_DENIED`.

| Capability | Allowed on `--profile state` (`17` Total) | Allowed Across `--profile project` (`17` Lifecycle) & `parsing` (`6`) | Blocked / Denied (`403 CAPABILITY_DENIED`) |
| :--- | :--- | :--- | :--- |
| `read_only` | `project_list` *(omitted when `--project` set)*, `project_get`, `source_list`, `evidence_tables_index`, `wave_list`, `wave_show`, `lease_list`, `artifact_list`, `artifact_get`, `project_verify`, bounded `opendv://` Resources | `project_get`, `source_list`, `evidence_tables_index`, `ontology_status`, `ontology_validate`, `ontology_search`, `vault_status`, `vault_verify`, bounded `storage_query`; all `6` `PARSING_MCP_TOOL_NAMES` tools strictly under `MODEL_EGRESS` redaction | All mutating state/workflow tools (`artifact_put`, `concept_memory_update`, etc.), LLM-spawning workflows, `--allow-unredacted`, and `redact=False` on `parse_extract`/`parse_render_page` |
| `agent_stage` | Same read tools as `read_only` (typed staging flows through `--profile project` / `all` workflow tools) | `read_only` + `concept_memory_update`, `ontology_construct`, `vault_build` *(budgeted, no `seal=True`)*, `storage_compile`; `6` `PARSING_MCP_TOOL_NAMES` under `MODEL_EGRESS` redaction | `project_init`/`delete`/`import`, `settings_patch`, `wave_seal`, `lease_release`, `artifact_put`, `ontology_commit`, `ontology_answer`, `vault_horizon`, `storage_migrate`, `--allow-unredacted`, and `redact=False` |
| `steward_full` | All `17` state tools *(enforcing `409 WAVE_SEALED`, CAS, leases, secret/path guards)* | All `17` lifecycle tools *(including `seal=True` on `vault_build`/`storage_migrate`)* + `6` `PARSING_MCP_TOOL_NAMES` *(unredacted only with explicit `--allow-unredacted`)* | Never bypasses `409 WAVE_SEALED`, CAS, active leases, or PII/path guards |

*   **Explicit `--profile state` Tool Contracts (`OpenDVService`-Routed):** Tools route exclusively through Layer-4 `OpenDVService` (preserving Layer-5 `opendv.project` bans):

| Tool | Signature & Contract |
| :--- | :--- |
| `project_list` / `project_get` | `project_list() -> list[ProjectSummary]`; `project_get(project_id) -> ProjectState` |
| `source_list` / `evidence_tables_index` | `source_list(project_id) -> list[SourceSummary]`; `evidence_tables_index(project_id, source_id=None) -> list[TableIndexEntry]` |
| `wave_list` / `wave_show` / `wave_seal` | `wave_list(project_id) -> list[WaveRecord]`; `wave_show(project_id, wave_id) -> WaveDetailResp`; `wave_seal(project_id, wave_id=None) -> WaveSealResp` |
| `lease_list` / `lease_release` | `lease_list(project_id) -> list[LeaseRecord]`; `lease_release(project_id, lease_key, reason="") -> LeaseReleaseResp` |
| `project_verify` / `project_init` / `project_delete` | `project_verify(project_id) -> ProjectVerifyReport`; `project_init(project_id, namespace, settings=None) -> ProjectState`; `project_delete(project_id, allow_corrupt=False) -> dict` |
| `project_import` / `settings_patch` | `project_import(bundle_path, conflict="fail", trust_workspace=False) -> ImportReadinessReport`; `settings_patch(project_id, patch: ProjectSettingsPatchReq) -> ProjectState` |
| `artifact_list` / `artifact_get` / `artifact_put` | `artifact_list(project_id, kind=None, wave_id=None, is_active_only=False, cursor=None, limit=50) -> ArtifactPage` (opaque `base64url` `seq_id:revision_id` cursor, `include_payload=False`); `artifact_get(project_id, revision_id=None, kind=None, key=None) -> ArtifactEnvelope \| dict` (`revision_id` or active `immutable`/`mutable` `(kind, key)`); `artifact_put(project_id, kind, key, payload, wave_id=None, reason="") -> ArtifactEnvelope` (`steward_full`-only; Layer-1 `StrictModel` + server JCS) |

*   **Response Bounds, PII/OCR Masking & `resources/list` Separation:**
    *   *Bounds & Shared Wrappers:* Reuse `_mcp_parse_tools.py` (`raise_mcp_tool_error`, `asyncio.to_thread(run_mcp_sync)`, `run_mcp_async`, `SpilloverRef` for parsing IR/PNG outputs with `<OS_USER_STATE>/opendv/parse_spill` included in `> 1 h` startup sweeps). Paginated state collections (`artifact_list`, `source_list`, `evidence_tables_index`, `ontology_search`), `storage_compile`, and `resources/read` enforce a `<= 64 KB` serialized JSON ceiling (`limit` default `50`, max `200`, paging via `next_cursor` or `{truncated: true, total_bytes, sha256, summary, hint}` metadata descriptors); single-object `artifact_get` payloads `> 64 KB` return bounded metadata descriptors.
    *   *PII & OCR Consent Masks:* Reuse `_mask_table_profile()` (`src/opendv/service/_mcp_scout_tools.py`) and `src/opendv/models/pii_tokenizer.py` in Layer-5 serializers so `core.source_profile` redacts `sample_values`, `top_value_frequencies`, `observed_enum_values`, and raw `connector_config` secrets whenever `pii_tags` or `shape_stats.pii_suppressed` is set; `core.document_map` and `core.ocr_receipt` hydrate live (`SourceSummary.approved_scan_pages`) or sealed (`WaveRecord.frozen_source_consent`) consent and strip text, `heading_preview`, and `table_headers` from unapproved scanned pages (`422 UNREDACTED_SCAN_BLOCKED` on strict scan reads); `core.mcp_receipt` strips raw SQL/query parameters; `core.source_attachment` / `core.target_config` return metadata only.
    *   *Input Caps, Thread Offload & Resource Separation:* Tool inputs reject payloads `> 2 MB` at frame/argument deserialization, and sync SQLite/DuckDB/parsing calls run via `asyncio.to_thread()`. `resources/list` returns statically bounded concrete URIs (`<= 25` active entries: scoped project first or workspace projects ordered by `updated_at DESC`), distinct from `resources/templates/list` (`opendv://projects/{project_id}`, `.../waves`, `.../waves/{wave_id}`, `.../artifacts/{kind}/{key}`, `.../sources`).

#### 7.2 REST & CLI Consolidation

*   **Wave Targeting Across Existing `StrictModel` Request DTOs:** Add optional `wave_id: str | None = None` plus `--wave` CLI/query flags on `SourceAttachReq`, `SourceReattachReq`, `OntologyConstructReq`, `OntologyCommitReq`, `VaultBuildReq`, `WaiverSubmitReq`, `HorizonActionReq`, `StorageCompileReq`, and `StorageTargetReq`. (`regenerate_target` / `opendv storage regenerate` honors optional `wave_id`, defaulting to `active_vault_ir_rev_id`'s wave.)
*   **REST API (`/api/v1/projects/...`):** Updates `ProjectState`, `ProjectSummary`, `BundleProjectSnapshot`, and `VaultStatusResp` wave pointers; streams `GET /projects/{project_id}/bundle` via `StreamingResponse`; adds `allow_corrupt: bool = Query(default=False)` on `DELETE /projects/{project_id}`; adds `wave_id: str | None = Query(default=None)` on `GET /projects/{project_id}/vault/ir` and `POST /projects/{project_id}/vault/verify`; adds `seal: bool = False` on `VaultBuildReq` (`202` async task) and `StorageTargetReq`; and adds:
    *   `GET /projects/{project_id}/waves` -> `list[WaveRecord]`
    *   `GET /projects/{project_id}/waves/{wave_id}` -> `WaveDetailResp`
    *   `POST /projects/{project_id}/waves/{wave_id}/seal` -> `WaveSealResp`
    *   `GET /projects/{project_id}/leases` -> `list[LeaseRecord]`
    *   `DELETE /projects/{project_id}/leases/{lease_key}` (query `reason: str = ""`) -> `LeaseReleaseResp`
    *   `POST /projects/{project_id}/verify` -> `ProjectVerifyReport`
*   **CLI (`opendv project ...`, `67 -> 72` Subcommands Across `13` Groups):** Extract existing `project_app` (`commands_core.py:425-508`) and add `opendv project verify`, `opendv project wave {list, show, seal}`, and `opendv project lease {list, release}` inside `src/opendv/cli/_commands_project.py` (updating `main.py:33`), add `--allow-corrupt` on `opendv project delete`, `--wave` on workflow subcommands (`src/opendv/cli/_commands_sources.py`, `commands_workflows.py`), and `--seal` on `vault build` / `storage migrate`. Retire `register_settings_project_set` from `src/opendv/cli/commands_model.py:534-578, 585` (`__all__`) and `src/opendv/cli/main.py:37, 46`, porting all five modeling options (`--pref`, `--hints-file`, `--hints-text`, `--proving-sample-rows`, `--real-row-proving/--no-real-row-proving` backed by `apply_project_settings_cli`) onto existing `opendv project settings set` (`src/opendv/cli/_commands_settings.py`), while existing `opendv doctor` (`commands_core.py`) surfaces `DoctorResponse.project_store`.

#### 7.3 Closed `ErrorCode` Expansion (`34 -> 36`), `ProblemDetails.context`, and Observability

*   **New Error Codes:** `WAVE_SEALED` (`Resolution`, HTTP `409`, `CliExitCode.CONFLICT_OR_LOCKED` [`4`], `urn:opendv:error:wave-sealed`) and `CAPABILITY_DENIED` (`Preconditions`, HTTP `403`, `CliExitCode.VALIDATION_ERROR` [`2`], `urn:opendv:error:capability-denied`). Unregistered artifact kinds reuse `SYNTAX_INVALID_ARGUMENT` (`400`, exit `2`) carrying `context={"artifact_kind": ...}`. Update `PROJECT_JOB_ACTIVE` description to cover `duckdb_write`, `duckdb_export_read`, and `stale_lease_epoch`, and generalize `REVISION_CONFLICT` beyond ontology commits.
*   **Lockstep Contract Propagation:** Add optional `context: dict[str, str | int | bool | None] | None = None` on `ProblemDetails` and `OpenDVError`; add `_RAW_ERROR_COPY` entries in `service/_guided_errors.py`, remediation hints in `service/_remediation.py`, `ErrorCode` & `PACK` string update in `web/src/api/client.ts` (keeping `createProblemDetails` aligned), `36`-code assertions in `tests/architecture/test_error_mapping_table.py` (`line 44` docstring + parity) and `scripts/check_error_codes.py:122-129`, and emit `schemas/v2/error-codes.json` in `cli/export_contracts.py:build_all_contracts()` (`json.dumps(..., indent=2, sort_keys=True)`). Remove inaccurate `429 BUDGET_EXCEEDED` references from `AGENTS.md` and `CLAUDE.md` (keeping accurate `tests/golden_v2/` references for the regenerated golden bundle), and remove `"read-only"` from `README.md:53`.
*   **Observability:** `audit_records` commit inside `ProjectService.commit_changeset` as `core.audit_log` rows with `correlation_id` propagated across structured logs, `AuditLogRecord`, `RunStreamEvent`, and `ProblemDetails`. `409 PROJECT_JOB_ACTIVE` populates `ProblemDetails.context` (`{lease_key, holder_run_id, holder_pid, host_id, heartbeat_at, expires_at, reason}`). `DoctorResponse.project_store` exposes `StoreDiagnostics`.

#### 7.4 `REQ-DOC-01` Component Documentation & Sync

Mirror the sibling [`docs/components/grounding/`](../components/grounding/), [`docs/components/modeling/`](../components/modeling/), and [`docs/components/parsing/`](../components/parsing/) layout in three new files created in Phase 4 paired with this design spec:

*   `docs/components/project/README.md` — Architecture overview, 5-layer SPI contracts, `project.sqlite` + `.runtime/runtime.sqlite` schema summary, and module map.
*   `docs/components/project/user-guide.md` — Multi-wave workflows (`wave seal`, `--seal`, lazy Wave $N+1$), `.opendv.zip` bundle commands, `opendv project settings set` modeling flags, unified stdio `opendv mcp serve` (`--profile project|state|parsing|all` + `--capability`), and `doctor` / `verify` / `lease release` runbooks.
*   `docs/components/project/contributor-guide.md` — Adding `ProjectStore` backends, adding `ArtifactKind` policies, lease lock hierarchy (`_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`), error catalog parity (`36` codes), and conformance checklists.
*   Register `docs/components/project/{user-guide,contributor-guide}.md` in [`tests/docs/test_doc_code_snippets.py`](../../tests/docs/test_doc_code_snippets.py) (`ACTIVE_SNIPPET_DOCS`), and register the full 4-document suite (`docs/components/project/{README,user-guide,contributor-guide}.md` and `docs/designs/project-state-component.md`) in [`tests/docs/test_m5_phase1_to_4_doc_sync.py`](../../tests/docs/test_m5_phase1_to_4_doc_sync.py) (`ACTIVE_V2_DOCS`), alongside updating index sections in `README.md`, `AGENTS.md`, `CLAUDE.md`, `docs/components/modeling/user-guide.md`, `docs/components/parsing/` (matching any shared MCP doc references), `.agents/skills/` (`open-dv-workflow` / `opendv-parsing`), and `docs/designs/SITEMAP.md`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Hard Cutover to Plain Filesystem Folders with Direct Out-of-Band Edits

*   **Pros**: Human-readable YAML/JSON directory layout inspectable directly in Git or editors without querying SQLite.
*   **Cons**: Out-of-band file edits bypass `.opendv/.locks/` mutexes and invalidate RFC 8785 JCS SHA-256 revision digests; guaranteeing atomic multi-file commits, rename recovery, and index queries on Windows adds high file-locking complexity in Phase 1.
*   **Decision Rationale**: Direct out-of-band filesystem mutation undermines digest integrity and cross-OS locking in Phase 1. Kept as a future `FolderProjectStore` adapter behind the `ProjectStore` SPI.

### Alternative B: In-Place Layer-4 Refactoring Without Extracting `src/opendv/project/`

*   **Pros**: Lower upfront file movement by patching `src/opendv/service/state_store.py` inside Layer 4.
*   **Cons**: Leaves project persistence coupled to workflow orchestration, prevents standalone component reuse with a swappable `ProjectStore` SPI, and leaves project state without its `REQ-DOC-01` component suite.
*   **Decision Rationale**: Open-DV's component architecture extracts persistence into standalone Layer-2 `src/opendv/project/` behind open SPIs, while trimming speculative Phase-1 extras (`MemoryProjectStore`, `MemoryRuntimeStore`, `FolderProjectStore`, `core.target_artifact`, Layer-2 bundle hooks, `/artifacts` & `/waves/open` endpoints, `20 s` heartbeat threads, and `idempotency_key`).

### Alternative C: Workspace-Wide `.opendv/project.sqlite` Shared Across All Projects

*   **Pros**: Single SQLite file at workspace root avoids creating per-project subdirectories for database storage.
*   **Cons**: Forces concurrent runs across different projects to contend on one SQLite write lock, diverges from `AGENTS.md:139` (`projects/<id>/project.sqlite`), and complicates isolated project backup, deletion, and future per-project folder storage.
*   **Decision Rationale**: Per-project SQLite WAL databases (`.opendv/projects/<id>/project.sqlite`) isolate write contention per project and align with `AGENTS.md`.

### Alternative D: Nesting `.runtime/` Inside `.opendv/projects/<id>/` (or Splitting Into $N+1$ Runtime SQLite DBs)

*   **Pros**: Keeps durable state and ephemeral run state under one directory tree per project (or isolates per-project runtime writes into separate SQLite files).
*   **Cons**: Open SQLite or DuckDB handles inside `.runtime/` cause Windows `WinError 32`/`WinError 5` sharing violations during `.trash-<uuid>` deletion renames and force `list_active_leases()` to open $2N$ SQLite databases—exceeding the `< 50 ms` Tier-1 readiness budget.
*   **Decision Rationale**: Keeping one workspace `.opendv/.runtime/runtime.sqlite` database (`< 1 ms` target budget) plus `.opendv/.runtime/projects/<id>/` outside `.opendv/projects/<id>/`, paired with `purge_project_runtime_state(project_id)`, avoids handle contention without $N+1$ runtime DB overhead.

### Alternative E: Folding Telemetry, `.opendv.zip` Codecs, `core.target_artifact`, and `ActorContext` Into `project/core/` + Twin Memory Stores

*   **Pros**: Stores volatile telemetry and generated SQL/dbt files in `project.sqlite`, provides zero-disk memory adapters, and enforces MCP profiles inside `ProjectService`.
*   **Cons**: High-churn `core.cegar_result` / `run_state` writes (serializing Layer-3 `DVModelingResult`) violate Layer-2 bans; generated SQL/dbt/Parquet files bloat default bundles and split text vs binary handling; moving `.opendv.zip` codecs into Layer 2 triggers `V2_LAYER_BANS` inversion hooks; twin production memory stores double SQLite/dict parity maintenance; and shipping Layer-2 `ActorContext` or `20 s` timer threads enlarges the Phase-1 boundary unnecessarily.
*   **Decision Rationale**: Keeping volatile telemetry in `RuntimeCoordinationStore`, compiled Step-7 outputs disposable in `.runtime/projects/<id>/targets/`, codecs in Layer-4 `service/bundles/`, capability enforcement + redaction in Layer-5 MCP handlers, SQLite-only production adapters behind open SPIs, and bounded `compute_job_lease_ttl` + OS probes keeps Layer 2 minimal and reversible.

### Alternative F: Unkeyed `WaveSealManifest` Hash Chains and Implicit Sealing on Step-7 `storage compile`/`migrate`

*   **Pros**: Automatic sealing and cryptographic hash chaining across waves without explicit user seal actions.
*   **Cons**: `import(conflict="rename")` mutates `CertifiedVaultIR.project_id`, breaking unkeyed SHA-256 chains across imported projects; implicit sealing during `storage compile` freezes Wave 1 unintentionally on a local SQL preview.
*   **Decision Rationale**: Relational `WaveRecord` rows + `wave_pinned_revisions` remain invariant across project renames, and explicit-only sealing (`wave seal`, `vault build --seal`, `storage migrate --seal` when `CERTIFIED`) prevents accidental wave freezes.

### Alternative G: Failing Closed on All Untargeted Post-Seal Writes or Letting Interactive / Raw Draft Calls Auto-Open Waves

*   **Pros**: Either forces manual `opendv project wave open` before every workflow change or lets unreviewed `artifact_put` / interactive Step-6 actions open empty Wave $N+1$ drafts.
*   **Cons**: Requiring manual `wave open` adds friction to source reattach/vault rebuilds, whereas letting unreviewed raw `artifact_put` (`agent_stage`) or interactive hold actions auto-open a new wave lets an external caller alter released wave boundaries via a draft write.
*   **Decision Rationale**: Governed untargeted workflow writes (`source attach/reattach/upload`, `ontology construct/commit`, `vault build`) atomically open Wave $N+1$ in `project/core/`, explicit sealed-wave targets fail `409 WAVE_SEALED`, interactive Step-6 actions fail `422 VERIFICATION_GATE_FAILED`, and `agent_stage` uses typed `concept_memory_update` / `ontology_construct` while raw `artifact_put` stays `steward_full`-only.

### Alternative H: Extensionless Content-Addressed `blobs/<sha[:2]>/<sha>` with Startup Orphan GC

*   **Pros**: Deduplicates identical binary uploads globally inside a project directory.
*   **Cons**: DuckDB, `openpyxl`, and SQLite connectors require file extensions (`.csv`, `.xlsx`, `.duckdb`, `.sqlite`), and startup garbage collection over shared blobs races active uploads.
*   **Decision Rationale**: Immutable revision-scoped directories (`sources/<source_id>/<revision_id>/<safe_filename>`) preserve file extensions without cross-revision overwrites or GC races.

### Alternative I: Direct Write-Through Ports From Domain Components or Long-Lived Unit-of-Work Sessions

*   **Pros**: ORM-style `with proj.session():` mutation syntax inside domain modules.
*   **Cons**: Write-through embeds partial-failure side effects inside pure domain logic, fails serialization across CLI/REST/MCP processes, and starves SQLite WAL checkpoints by holding open read transactions.
*   **Decision Rationale**: Ephemeral-handle logical snapshot `ProjectView` plus atomic `ProjectChangeSet` commits validated under `required_lease_epoch` eliminate open connection starvation.

### Alternative J: Separate `opendv project mcp serve`, Resources-Only MCP, or `34 -> 37` Error Catalog Expansion

*   **Pros**: Dedicated MCP server subcommand and a distinct error code for unknown artifact kinds.
*   **Cons**: Splits operator IDE configuration across two MCP commands, breaks shipped `--profile project|parsing|all` flows or drops structured workflow/state tools under resources-only designs, and expands the closed `ErrorCode` catalog unnecessarily when `SYNTAX_INVALID_ARGUMENT` + `ProblemDetails.context` already pinpoints invalid kinds.
*   **Decision Rationale**: Extending unified Layer-5 stdio `opendv mcp serve` (`--profile project|state|parsing|all` + `--capability`) preserves `4dc8e29` compatibility while consolidating operator setup, and capping `ErrorCode` additions at `WAVE_SEALED` and `CAPABILITY_DENIED` (`34 -> 36`) preserves concise error taxonomy with `36`-code parity assertions.

--------------------------------------------------------------------------------

## Non-Functional Requirements

### Security & Privacy

*   **Layer-5 MCP Capability Enforcement & `D18` Boundary:** Loopback FastAPI (`127.0.0.1:8420`) keeps `D18` single-operator loopback access while stdio MCP enforces `--profile` (`project`, `state`, `parsing`, `all`), `--capability` (`read_only`, `agent_stage`, `steward_full`), and `--project <id>` strictly in Layer-5 CLI handlers, omitting forbidden tools from `tools/list` and failing closed with `403 CAPABILITY_DENIED` (including blocking `--allow-unredacted` under `read_only`/`agent_stage` and reserving raw `artifact_put` to `steward_full`).
*   **PII & OCR Redaction Boundaries:** Raw unmasked PII (`core.source_profile` samples on `pii_tags` / `pii_suppressed`, `top_value_frequencies`, `observed_enum_values`, unapproved scanned pages absent from live `SourceSummary.approved_scan_pages` or `WaveRecord.frozen_source_consent` including `heading_preview`/`table_headers`, raw `connector_config` secrets, and raw MCP query inputs) is filtered in Layer-5 serializers via shared `_mask_table_profile()` and `models/pii_tokenizer.py`. Secret values live solely in `KeyringSecretStore`; deleting a project invokes Layer-4 `OpenDVService` removal of `PROVING_SALT_<project_id>`.
*   **Filesystem, Archive & SQLite Hardening:** Symlinks and NTFS reparse points are blocked along paths and ancestors via shared Layer-1 `models/_security_guards.py` primitives (`safe_open_no_follow`, explicit `stop_roots`); read paths use `?mode=ro` URIs; Layer-4 archives and JSON payloads validate strictly inside one open `O_NOFOLLOW` descriptor under Section 6 limits (`MAX_BUNDLE_ENTRIES = 500`, `target_manifest.json` JSON depth checks, prefix blocks, inner JCS verification).

### Performance & Latency

*   **Tier-1 Readiness & Snapshot Reads (`< 50 ms` Budget):** `RuntimeCoordinationStore.list_active_leases()` targets `< 1 ms` queries against single `.opendv/.runtime/runtime.sqlite` without opening $N$ project databases. `get_project_view()` executes one brief read transaction, closes SQLite in `finally:`, and uses indexed `sources` and `wave_pinned_revisions(source_id, wave_id)` (`SEALED`) lookups without parsing `payload_json`.
*   **Bounded Streaming & Loop Responsiveness:** Layer-4 `.opendv.zip` codecs stream binary attachments in `64 KB` chunks without `exporter.py:268` large RAM spikes. MCP state collections and `resources/read` enforce Section 7.1 `<= 64 KB` bounds / metadata descriptors, parsing outputs reuse `SpilloverRef` (`--spill-dir`), tool inputs cap at `2 MB`, and synchronous SQLite/DuckDB/parsing calls run inside `asyncio.to_thread()`.

### Reliability, Portability & Rollout

*   **Dual-OS Windows & POSIX Parity:** Directory replacements use exponential-backoff `replace_with_retry` (`WinError 32`/`5`) and `.backup-replace-<uuid>` rollback after `PRAGMA wal_checkpoint(TRUNCATE)`. Cross-host/cross-OS lease recovery pairs `<OS_USER_STATE>/opendv/host_id` with tri-state OS probes (`ALIVE | DEAD | INACCESSIBLE` on macOS, Win32, `/proc`). Stale `.trash-*`, `.staging-*`, `.backup-replace-*`, and orphaned `parse_spill` entries older than `1` hour sweep on startup.
*   **Staged Rollout & Rollback:** Pre-release legacy shims and `.opendv/project.sqlite` layouts retire across five CI-green phases (Phase 0 additive SPI contracts & `ErrorCode`s -> Phase 1 Layer-2 stores & conformance tests -> Phase 2 hardened Layer-4 streaming bundles -> Phase 3 Layer-4 `OpenDVService`, `bundles/` cutover, pointer retirement, Layer-5 `state_manager` call-site cutovers, & `tests/service/` updates -> Phase 4 REST, CLI, Layer-5 stdio MCP, wire DTOs, mechanical `web/` alignment, regenerated golden bundle & contracts, and `REQ-DOC-01` docs), backed by dual-OS pytest (`0` skipped tests) and branch revert.

--------------------------------------------------------------------------------

## Risks & Mitigations

| Risk / Failure Mode | Impact | Mitigation |
| :--- | :--- | :--- |
| **Windows File-Lock Contention on Delete / Replace** | `WinError 32` / `5` aborts folder quarantine or replacement | Separate `.runtime/` outside `.opendv/projects/<id>/`, close ephemeral SQLite handles in `finally:`, resume quarantine on `deleting_at IS NOT NULL`, use `replace_with_retry` + `.backup-replace-<uuid>` rollback, and sweep `> 1 h` `.trash-*` / `.backup-replace-*` dirs at startup |
| **Corrupt `project.sqlite` Deadlocks Deletion** | Stuck unreadable project directories blocking workspace | Isolate `allow_corrupt=True` strictly to `FileNotFoundError`/`SQLITE_CORRUPT`/`SQLITE_NOTADB`/`PRAGMA quick_check` (never `SQLITE_BUSY`), bypass SQLite writes to quarantine directly to `.trash-<uuid>`, and surface corrupt folders in `DoctorResponse.project_store` |
| **Cross-Store Epoch / Lease / Replace Crash Windows** | Stale runtime telemetry reuse or epoch desync across `project.sqlite` and `runtime.sqlite` | Enforce global lock order `_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`; scope monotonic epoch bumps to `active_job_lease` transitions & `replace_project` (relying on `expected_revisions` for unleased writes); hold `duckdb_export_read` across `query_target`/`export_bundle` & `active_job_lease` across `storage migrate --seal`; invoke `purge_project_runtime_state(project_id)` on delete/replace |
| **MCP Capability Escalation & PII / OCR Leakage** | Unauthorized wave mutation, raw PII samples, or unapproved scan text exposed to IDE agents | Isolate MCP auth in Layer 5 with fail-closed `read_only` default, reserve raw `artifact_put` to `steward_full`, block `--allow-unredacted` under `read_only`/`agent_stage`, mask PII/headings via live/frozen `approved_scan_pages` consent + `_mask_table_profile`, enforce Section 7.1 `<= 64 KB` / `SpilloverRef` bounds, and delete `PROVING_SALT_<project_id>` via `OpenDVService` |
| **Malicious `.opendv.zip` Archives & Symlink Traversal** | Zip bombs, `RecursionError`, inner JCS tampering, or NTFS reparse traversal | Stream `O_NOFOLLOW` single handle with explicit `stop_roots`, single-`ZipInfo` `manifest.json`, string-aware depth `<= 64`, `<= 16 MB` JSON/lines (`target_manifest.json` included), `MAX_BUNDLE_ENTRIES = 500`, inner JCS + wave checks, extended prefix blocks in `zip_guard.py`, and shared Layer-1 guards in `models/_security_guards.py` |
| **Linear $O(N)$ Scans & `artifacts` / `run_events` Growth** | Slow project listing or bloated SQLite databases | Keep `RuntimeCoordinationStore.list_active_leases()` in `1` workspace DB open instead of $N$ (`< 50 ms` Tier-1 readiness); drop `core.target_artifact` from `project.sqlite`; query indexed `wave_pinned_revisions(source_id, wave_id)` (`SEALED`) without JSON parsing; prune `run_events` every `100` inserts past `10,000` rows |
| **Cross-Host Lease Abandonment Without Heartbeats** | Stalled remote-host crash waits up to `compute_job_lease_ttl` | Bound TTL tightly via `_harness_factory.compute_job_lease_ttl`; resolve same-host crashes immediately via tri-state OS probes; support audited `force_release_lease` + epoch bump |
| **`D16` `5,000`-Token Ceiling Pressure on Monoliths** | Architecture CI gate failure on `app_service.py`, `errors.py`, `_client.py`, or workflows | Isolate new commands/MCP code in `_commands_project.py`, `_mcp_surface_*.py`, `_mcp_resources.py` (and optional `_project_facade.py` / `_client_project.py` helpers if needed); monitor token counts via `test_module_token_budget.py` at every phase gate |
| **Legacy `.opendv/project.sqlite` Dev Workspaces** | Unexpected empty project list after upgrade | Surface `obsolete_root_sqlite=True` warning with actionable remediation inside `opendv doctor` (`DoctorResponse.project_store`) |

--------------------------------------------------------------------------------

## Additional Resources

*   [`docs/designs/v2-clean-sheet-architecture.md`](./v2-clean-sheet-architecture.md) — V2 platform architecture, REST/CLI contracts, and `D1..D28` invariants.
*   [`docs/designs/ontology-grounding-engine-and-fibo-pack.md`](./ontology-grounding-engine-and-fibo-pack.md) — Reference two-module Layer-2 architecture (`kernel/` + `providers/`), Layer-1 SPI separation, and `GroundingReceipt` verification.
*   [`docs/designs/dv2-modeling-engine-and-governance.md`](./dv2-modeling-engine-and-governance.md) — Multi-wave evolution rules, Step-6 certification tiers, and proving sample workflows.
*   [`docs/designs/unstructured-parsing-engine.md`](./unstructured-parsing-engine.md) — Stage-1 unstructured parsing engine (`opendv.parsing`), `PARSING_MCP_TOOL_NAMES`, `SpilloverRef`, and Layer-2 isolation.
*   [`docs/designs/harness-readiness-and-cli-parity-design.md`](./harness-readiness-and-cli-parity-design.md) — Tier-1 readiness SLA, lease TTL design, `DoctorResponse`, and `ErrorRemediation` architecture.
*   [`docs/24-ontology-studio-engineering-learnings.md`](../24-ontology-studio-engineering-learnings.md) — Windows ACL/handle safety, lock ordering, RFC 8785 JCS hashing, and archive security rules.
*   [`AGENTS.md`](../../AGENTS.md) and [`tests/architecture/test_import_contracts.py`](../../tests/architecture/test_import_contracts.py) — Layer DAG enforcement, `D16` token caps, and `REQ-DOC-01` component doc rules.

--------------------------------------------------------------------------------

## Future Improvements

*   **Storage Backends (`FolderProjectStore`, In-Memory, Remote):** Implement once non-SQLite multi-user or Git-native directory storage requirements emerge beyond Phase-1 local workspaces.
*   **Deferred Endpoints & Lease Heartbeats (`/artifacts`, `/waves/open`, Timer Threads):** Expose `GET /artifacts`, `POST /waves/open`, and `20 s` background lease heartbeats once UI diff browsers or long-running distributed remote workers justify them.
*   **HTTP MCP Transport (`streamable_http`):** Add when remote/multi-host IDE clients require bearer-authenticated HTTP transport beyond local stdio.
*   **Dynamic Artifact Plugins & Quarantine:** Enable forward-compatible custom `ArtifactKind` registration if third-party pipeline stages are introduced.
*   **Idempotency Keys, In-Place Rename & Wave UI Panels (`web/`):** Unlock `idempotency_key` deduplication, non-bundle `rename_project`, and dedicated Wave Seal / History panels when workbench UI requirements expand beyond Phase-4 contract cutover.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

All changes execute sequentially across five CI-green phases (`Phase 0` through `Phase 4`). Every module in `src/opendv/`, `tests/conftest.py`, `tests/helpers/`, and non-generated `web/src/` remains below the `5,000`-token `cl100k_base` ceiling (`D16`), and no duplicated code block exceeds the 8-line clone guard (`tests/architecture/test_clone_detection.py`). Uncreated `Create` files remain formatted as inline code until written in their respective phases.

### Target Files to Create, Modify, or Delete

#### Phase 0: Layer-1 SPI Contracts, Error Catalog (`34 -> 36`), and Pending Architecture Gates

Phase 0 keeps all existing Layer-4/5 callers, OpenAPI/TS schema checks, and `V2_LAYER_BANS` green (deferring OpenAPI wire DTO field edits to Phase 4, `active_wave_id` removal + `DoctorResponse.project_store` to Phase 3, and `required=True` on new `src/opendv/project*` directories to Phase 1).

##### 1. `src/opendv/models/project_spi.py` (`Create`) & Internal Security Guards (`src/opendv/models/_security_guards.py` [`Create`], `src/opendv/models/sources.py` [`Modify`])

*   **Type / Scope**: Layer-1 Pure Serializable DTOs, Policies, Additive Source/OCR Fields & Shared Stdlib Security Guards (`StrictModel`).
*   **Proposed Changes & Rationale**: In `src/opendv/models/project_spi.py`, define `ArtifactKind(StrEnum)` (`18` durable `core.*` kinds), `ArtifactKindPolicy`, `ARTIFACT_KIND_POLICIES`, `ActorKind`, `WavePinRole`, `InputProvenance`, `ArtifactEnvelope`, `WaveRecord`, `ProjectView`, typed `ProjectHeadUpdate`, `WaveMutation`, `SourceMutation`, `ArtifactWriteOp` (with binary vs JSON validators), `ArtifactDeleteOp`, `WavePinOp`, `ProjectChangeSet` (mandatory `required_lease_epoch`, job-lease-only `bump_lease_epoch`), `CommitResult`, `LeaseRecord`, `RunStateRecord`, `ArtifactPage`, `WaveDetailResp`, `WaveSealResp`, `LeaseReleaseResp`, `DegradedProjectEntry`, `StoreDiagnostics`, and `ProjectVerifyReport`, importing pre-existing DTOs from `opendv.models.{diagnostics,project,sources,events}`. Create internal `src/opendv/models/_security_guards.py` (pure stdlib + `opendv.models.errors` + `WINDOWS_RESERVED_NAMES`: `_is_reparse_or_symlink`, `reject_symlinks_on_path_and_ancestors`, `validate_containment`, `safe_open_no_follow`, explicit `stop_roots` builder, `ZipInfo` validation, and bounded chunk/ratio reader). Exclude both `project_spi.py` and `_security_guards.py` from `src/opendv/models/__init__.py` for `D16` compliance. Add `approved_scan_pages: list[int] = Field(default_factory=list)` on `SourceSummary` (`src/opendv/models/sources.py:88-100`) and `source_binary_sha256: str | None = None`, `document_map_rev_id: str | None = None` on `OcrPageReceipt`.

##### 2. [`src/opendv/models/errors.py`](../../src/opendv/models/errors.py) (`Modify`) & [`src/opendv/models/project.py`](../../src/opendv/models/project.py) (`Modify`)

*   **Type / Scope**: Layer-1 Closed Error Code Catalog (`34 -> 36`; 572 lines pre-edit—verify `< 5,000` `cl100k_base` tokens via `test_module_token_budget.py`, splitting only if exceeded) & `RevisionMetadata.actor`.
*   **Proposed Changes & Rationale**: In `errors.py`, add `ErrorCode.WAVE_SEALED` (`Resolution`, HTTP `409`, `CliExitCode.CONFLICT_OR_LOCKED` [`4`], `urn:opendv:error:wave-sealed`) and `ErrorCode.CAPABILITY_DENIED` (`Preconditions`, HTTP `403`, `CliExitCode.VALIDATION_ERROR` [`2`], `urn:opendv:error:capability-denied`); update `PROJECT_JOB_ACTIVE` description to cover `duckdb_write`, `duckdb_export_read`, and `stale_lease_epoch`; generalize `REVISION_CONFLICT` description; add optional `context: dict[str, str | int | bool | None] | None = None` on `ProblemDetails` (`lines 414-430`), `create_problem_details` (`lines 453-480`), and `OpenDVError` (`lines 482-523`); update stale `34`-code docstrings (`lines 1, 32`). In `models/project.py:273`, widen `RevisionMetadata.actor` to `ActorKind` (`Literal["human", "agent", "system"]`).

##### 3. [`src/opendv/service/_guided_errors.py`](../../src/opendv/service/_guided_errors.py) & [`src/opendv/service/_remediation.py`](../../src/opendv/service/_remediation.py) (`Modify`)

*   **Type / Scope**: Layer-4 Guided Error Messaging & Remediation.
*   **Proposed Changes & Rationale**: Add `_RAW_ERROR_COPY` entries and remediation copy for `WAVE_SEALED`, `CAPABILITY_DENIED`, and updated `PROJECT_JOB_ACTIVE` (`opendv project lease release`), and update stale `34`-code module docstrings.

##### 4. [`tests/architecture/test_import_contracts.py`](../../tests/architecture/test_import_contracts.py), [`tests/architecture/test_error_mapping_table.py`](../../tests/architecture/test_error_mapping_table.py), & [`scripts/check_error_codes.py`](../../scripts/check_error_codes.py) (`Modify`)

*   **Type / Scope**: CI Architecture & Error Parity Gates.
*   **Proposed Changes & Rationale**: Add `"opendv.project"` to `banned` across all `12` existing non-service `V2_LAYER_BANS` entries (explicitly including `src/opendv/parsing` at `lines 188-222`), ban `"opendv.parsing"`, `"liteparse"`, `"pypdf"`, and `"pypdfium2"` in `src/opendv/project`, update the `4-layer V2 DAG` docstring at `tests/architecture/test_import_contracts.py:428`, and register `src/opendv/project`, `src/opendv/project/core`, `src/opendv/project/stores`, and `src/opendv/project/_os` (`opendv.models.{errors,_security_guards}` allowed) with `required=False` in Phase 0 (flipped to `True` in Phase 1). Update `test_error_mapping_table.py` (`line 44` docstring + `create_problem_details` / `context` serialization and `36`-code parity alongside set equality) and `scripts/check_error_codes.py:122,125,127,129` (`34 -> 36`).

##### 5. [`src/opendv/cli/export_contracts.py`](../../src/opendv/cli/export_contracts.py) & [`schemas/v2/error-codes.json`](../../schemas/v2/error-codes.json) (`Modify`)

*   **Type / Scope**: Layer-5 Contract Schema Exporter & Error Catalog Sync.
*   **Proposed Changes & Rationale**: Include `schemas/v2/error-codes.json` in `build_all_contracts()` (`json.dumps(..., indent=2, sort_keys=True)` ordering keys consistently in Phase 0) so `write_contracts()` updates `error-codes.json` for all `36` codes without touching `_CLI_HTTP_ROUTES` or `openapi.json` (which `baseline-digests.json` hashes against Phase-4 OpenAPI/CLI contracts).
*   **Phase 0 Verification Gate:** `uv run pytest tests/architecture/test_import_contracts.py tests/architecture/test_error_mapping_table.py tests/architecture/test_schema_sync.py -o addopts="" -q -rs && uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast && uv run ruff check src tests scripts`

#### Phase 1: Layer-2 `src/opendv/project/` Core, SQLite Stores, OS Safety, and Conformance Suite

##### 6. `src/opendv/project/__init__.py` & `src/opendv/project/spi.py` (`Create`)

*   **Type / Scope**: Layer-2 Component Facade & Strictly Two-Protocol SPI.
*   **Proposed Changes & Rationale**: `__init__.py` exports `ProjectService`, `SqliteProjectStore`, and `SqliteRuntimeStore`. `spi.py` defines strictly two `@runtime_checkable` protocols (`ProjectStore` and `RuntimeCoordinationStore`, zero callback hooks, unified snapshot `replace_project(..., allow_new=...)`, typed `ProjectHeadUpdate`, `get_artifact` canonical key/revision rules, `verify_integrity`, and `purge_project_runtime_state`).

##### 7. `src/opendv/project/_os/` (`__init__.py`, `acl.py`, `locks.py`, `proc_fs.py`) (`Create`)

*   **Type / Scope**: Layer-2 OS Safety Primitives (each `< 5,000` tokens; stdlib + `opendv.models.{errors,_security_guards}`).
*   **Proposed Changes & Rationale**: Relocate Win32 DACL / POSIX `0o600`/`0o700` ACL helpers and `replace_with_retry` / `atomic_write_bytes` (`acl.py`); relocate `locked_file_access` with ABA-safe `_PATH_LOCKS_GUARD` eviction, POSIX `(st_dev, st_ino)` post-`flock` check, and `409 PROJECT_JOB_ACTIVE` lock-timeout mapping (`locks.py`); implement tri-state `ALIVE | DEAD | INACCESSIBLE` OS probing (`EPERM`-safe macOS `ctypes` `proc_pidinfo`, `ERROR_ACCESS_DENIED`-safe Win32 `OpenProcess`, Linux `/proc`, scalar `process_start_ts > 0`) without Darwin `statfs` ABI structs (`proc_fs.py` — avoiding OS kernel ABI struct drift across macOS releases); and consume shared containment/`O_NOFOLLOW` primitives from `opendv.models._security_guards` (`resolve_user_state_dir` / `resolve_opendv_home` / `validate_workspace_containment` remain in Layer-4 `service/os_platform.py`).

##### 8. `src/opendv/project/core/` (`__init__.py`, `waves.py`, `service.py`) (`Create`)

*   **Type / Scope**: Layer-2 Backend-Agnostic Domain Core (each `< 5,000` tokens).
*   **Proposed Changes & Rationale**:
    *   `waves.py`: Pure wave policy functions for `WaveRecord` transitions (`OPEN -> SEALED`), explicit-only `CERTIFIED` sealing validating expanded `core.vault_ir.input_provenance` (`409 REVISION_CONFLICT` on drift), `JOIN waves w ... WHERE w.status = 'SEALED'` pin guards (`409 WAVE_SEALED` on revisions/deletes, `409 SOURCE_COMMITTED_IN_VAULT` on sealed-source deletes), indexed `"wave-<N>"` `locked_in_wave`, frozen consent snapshots, `is_active = 0` supersession + `append_only` rules, and pure calculation helper `open_next_wave_if_needed(view, allow_auto_open=...)` returning `tuple[WaveMutation, list[WavePinOp]] | None` (inheriting active `source_profile`, `document_map`, `source_attachment`, `ontology`, `evolution_lock`, `concept_memory`, and `target_config` pins), invoked by `ProjectService`.
    *   `service.py`: Implement `ProjectService` enforcing global lock hierarchy (`_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`), mandatory `required_lease_epoch`, epoch bumps scoped strictly to `active_job_lease` transitions (`claim`, `release`, expired eviction), `force_release_lease`, and `replace_project` (leaving unleased commits on disjoint keys unfenced except `expected_revisions`), `renew_job_lease` (`409 PROJECT_JOB_ACTIVE` on absent/expired rows), `deleting_at IS NULL` check in `claim_job_lease`, `ProblemDetails.context` enrichment from `RuntimeCoordinationStore`, `content_sha256` & JCS verification in `commit_changeset`/`verify_project`, typed `ProjectHeadUpdate` computation, `audit_records -> core.audit_log` conversion, unified `init_project` / `replace_project(..., allow_new=...)`, corrupt-safe `delete_project(allow_corrupt=...)` + `purge_project_runtime_state`, `list_waves`, and `> 1 h` `.trash-*`/`.staging-*`/`.backup-replace-*` / `parse_spill` sweeps.

##### 9. `src/opendv/project/stores/` (`__init__.py`, `_sqlite_ddl.py`, `_sqlite_queries.py`, `sqlite.py`, `runtime_sqlite.py`) (`Create`)

*   **Type / Scope**: Layer-2 SQLite WAL & Runtime Storage Adapters (each `< 5,000` tokens).
*   **Proposed Changes & Rationale**:
    *   `sqlite.py` + `_sqlite_ddl.py` + `_sqlite_queries.py`: Implement `SqliteProjectStore` (`PRAGMA user_version = 1`, `PRAGMA foreign_keys = ON` + `busy_timeout` on every ephemeral connection closed in `finally:`, `?mode=ro` read URI falling back to locked brief read-write WAL recovery or raising `INTERNAL_SERVER_ERROR` / `UNSAFE_WAL_FILESYSTEM` on unrecovered `-wal`, `deleting_at IS NULL` guards, `wave_pinned_revisions` FK + `source_id` index, `input_provenance_json`, unified staged `.staging-<uuid>` `replace_project(..., allow_new=...)` + `.backup-replace-<uuid>` swap, `allow_corrupt` deletion + `deleting_at IS NOT NULL` resume, attachment IO guarded by `opendv.models._security_guards`, `verify_integrity`, and `diagnostics`).
    *   `runtime_sqlite.py`: Implement `SqliteRuntimeStore` (single `.opendv/.runtime/runtime.sqlite` + `.opendv/.runtime/projects/<id>/`) managing `active_job_lease`, exclusive `duckdb_write`, shared multi-reader `duckdb_export_read`, `< 1 ms` target `list_active_leases()`, `WHERE seq > ?` `control_signals`, deterministic `run_events` `10,000`-row pruning (`seq > 10_000 and seq % 100 == 0`), `run_state_records`, and `purge_project_runtime_state(project_id)`.

##### 10. Flip Architecture & Clone Gates ([`tests/architecture/test_import_contracts.py`](../../tests/architecture/test_import_contracts.py) & [`tests/architecture/test_clone_detection.py`](../../tests/architecture/test_clone_detection.py)) (`Modify`)

*   **Type / Scope**: Enable Required Layer & Clone Enforcement on `src/opendv/project`.
*   **Proposed Changes & Rationale**: Flip `required=True` on `src/opendv/project*` in `V2_LAYER_BANS`, append `"src/opendv/project"` to `TARGET_DIRS` in `tests/architecture/test_clone_detection.py:12-20`, and switch `src/opendv/parsing/parsers/_zip_guard.py` to consume shared `ZipInfo` validation from `opendv.models._security_guards` so zero 8-line clones exist across `parsing/`, `project/`, and `service/`.

##### 11. `tests/project/` (`__init__.py`, `test_store_conformance.py`, `test_waves.py`, `test_concurrency_and_leases.py`, `test_artifact_policies.py`, `test_os_guards.py`) (`Create`)

*   **Type / Scope**: Layer-2 Unit, Conformance & Concurrency Suites (`tmp_path`-backed; `:memory:` used solely on explicit single-connection unit fixtures).
*   **Proposed Changes & Rationale**: Valid-input and edge-case assertions covering:
    *   **Store Conformance & SQLite Hygiene:** SPI conformance over `SqliteProjectStore` (`tmp_path`) & `SqliteRuntimeStore`; per-connection `PRAGMA foreign_keys = ON`; `?mode=ro` non-creation & unrecovered-WAL recovery/error handling; `list_projects()` corrupt skip vs `get_project_view()` `404`/`SQLITE_CORRUPT` raise; `SQLITE_BUSY` vs `SQLITE_CORRUPT`.
    *   **Waves, Provenance & Policies:** `CERTIFIED_FAST` / `InputProvenance` drift (`409 REVISION_CONFLICT`); `w.status = 'SEALED'` indexed `"wave-<N>"` `locked_in_wave` & open-wave pin non-locking; `append_only` `is_active = 0` multi-write parity vs `immutable`/`mutable` supersession; `open_next_wave_if_needed` pin inheritance.
    *   **Fencing, Leases & OS Guards:** `active_job_lease` transitions (`claim`, `release`, evicted, `force_release`) fencing stale workers while concurrent unleased commits on disjoint keys succeed (`expected_revisions` `409 REVISION_CONFLICT` on key collision) and `duckdb_write`/`duckdb_export_read` omit epoch bumps; absent/expired `renew_job_lease` (`409 PROJECT_JOB_ACTIVE`); tri-state OS liveness (`EPERM`/`WinError 5` -> `INACCESSIBLE`, scalar `process_start_ts > 0`); POSIX `(st_dev, st_ino)` & `409` lock-timeout mapping; ABA-safe `_PATH_LOCKS_GUARD`; explicit `stop_roots` macOS `/tmp -> /private/tmp`.
    *   **Deletion, Sweeps & Retention:** `_registry.lock -> <id>.lock` delete vs init race, `deleting_at IS NOT NULL` resume, & `purge_project_runtime_state`; `> 1 h` `.trash-*`/`.staging-*`/`.backup-replace-*`/`parse_spill` sweep boundaries; `run_events` pruning at `seq % 100 == 0` past `10,000`.
*   **Phase 1 Verification Gate:** `uv run pytest tests/project/ tests/parsing/ tests/architecture/test_import_contracts.py tests/architecture/test_clone_detection.py tests/architecture/test_module_token_budget.py -o addopts="" -q -rs && uv run mypy src tests/helpers`

#### Phase 2: Hardened Layer-4 Streaming Single-Handle `.opendv.zip` Internals

Phase 2 preserves existing `ProjectsService` (`exporter`/`importer` signatures), `src/opendv/service/bundles/__init__.py` exports, `_bundle_ports.py`, and `BundleProjectSnapshot` fields so Phase 2 builds and passes tests deterministically before Phase 3 cutover.

##### 12. `src/opendv/service/bundles/` (`exporter.py`, `importer.py`, `_bundle_validate.py`, `zip_guard.py`) (`Modify`)

*   **Type / Scope**: Layer-4 Streaming & Archive Security Hardening (Zero Breaking Signature Changes Yet).
*   **Proposed Changes & Rationale**: Delegate path/`O_NOFOLLOW`/`stop_roots`/`ZipInfo` validation in `zip_guard.py` (and `parsing/parsers/_zip_guard.py`) to `opendv.models._security_guards` (preserving all `6` existing `zip_guard` callers in `src/opendv/api/_route_helpers.py:20-23`, `src/opendv/cli/commands_model.py:63-66`, `src/opendv/service/fibo_pack_ops.py:34`, `src/opendv/service/parsing_svc.py:41-44`, `src/opendv/service/workflows/_vault_proving.py:18`, and `src/opendv/service/workflows/_modeling_stateless_helpers.py:41-44`); keep `MAX_BUNDLE_ENTRIES = 500` (`zip_guard.py:22`) and extend `zip_guard.py:197-199`'s `.startswith((".lock", ".staging", ".tmp"))` tuple with `.runtime`, `.trash-`, and `.backup-replace-`; exempt `targets/duckdb_local/target_manifest.json` from `_is_binary_member` (`zip_guard.py:213-214`, failing `422 ARCHIVE_SECURITY_VIOLATION` on `ValidationError`); add `64 KB` chunked binary streaming in `exporter.py` (removing `exporter.py:268` `in_f.read()` memory spike); add single-`ZipInfo` `manifest.json` streaming, `<= 16 MB` per object/`.jsonl` line (including `target_manifest.json`), string-and-escape-aware depth `<= 64` lexing (`RecursionError -> 422 ARCHIVE_SECURITY_VIOLATION`), inner JCS digest verification, and `-copy` -> `-copy-1` rename JCS re-hashing in `importer.py` / `_bundle_validate.py`.

##### 13. [`tests/service/test_bundle_security_and_cross_os.py`](../../tests/service/test_bundle_security_and_cross_os.py) (`Modify`) & `tests/service/test_bundles_v2.py` (`Create`)

*   **Type / Scope**: Layer-4 Bundle Security & Streaming Tests.
*   **Proposed Changes & Rationale**: Verify single-handle `O_NOFOLLOW` TOCTOU defense with explicit `stop_roots`, `manifest.json` single-`ZipInfo` streaming, string-aware JSON depth `<= 64` (allowing `{`/`[` inside OCR/Jinja strings while rejecting depth `65` / `RecursionError`), `16 MB` line (including `target_manifest.json` `ValidationError` `422`) / `32 MB` total JSON / `500` entry / extended prefix path rejections, bounded RAM usage under large attachments (`64 KB` chunking), FIBO/`DocumentMap`/`McpReceipt` checks, and `-copy`/`-copy-1` rename JCS re-hashing.
*   **Phase 2 Verification Gate:** `uv run pytest tests/service/test_bundle_security_and_cross_os.py tests/service/test_bundles_v2.py -o addopts="" -q -rs && uv run ruff check src tests scripts`

#### Phase 3: Layer-1 Pointer Cutover, Bundle & `src/opendv/service/` Cutover, Legacy Deletion & `tests/service/` Alignment

##### 14. Layer-1 `active_wave_id` Cutover & `DoctorResponse.project_store` (`Modify`)

*   **Type / Scope**: `src/opendv/models/project.py`, [`src/opendv/models/wire_dtos_vault.py`](../../src/opendv/models/wire_dtos_vault.py), `src/opendv/models/wire_dtos_readiness.py`, and `src/opendv/modeling/models.py`.
*   **Proposed Changes & Rationale**: Replace `active_wave_id` on `ProjectState` (`project.py:231`), `ProjectSummary` (`project.py:256`), `BundleProjectSnapshot` (`project.py:371-391`, field at `377`), and `VaultStatusResp` (`wire_dtos_vault.py:281-291`, field at `285`) with `open_wave_id`, `latest_sealed_wave_id`, and `active_vault_ir_rev_id`; add `project_store: StoreDiagnostics | None = None` on `DoctorResponse` (`wire_dtos_readiness.py:71-84`) using explicit `from opendv.models.project_spi import StoreDiagnostics`; align `WaveEvolutionInput.prior_wave_id` (`modeling/models.py:49-68`, field at `60-63`) format checks (`"wave-1"`).

##### 15. Retarget Layer-4 Bundles Onto `ProjectService` + `RuntimeCoordinationStore` (`Modify`) & Regenerate Golden Bundle

*   **Type / Scope**: `src/opendv/service/bundles/{__init__.py,exporter.py,importer.py,_bundle_validate.py}` + [`tests/golden_v2/am_core_bundle.core.opendv.zip`](../../tests/golden_v2/am_core_bundle.core.opendv.zip).
*   **Proposed Changes & Rationale**: Remove `BundleSecretStorePort`/`BundleStateStorePort` imports and `__all__` entries in `src/opendv/service/bundles/__init__.py:5-8,31-32`; relocate `make_revision_id` and `coerce_payload_dict` away from `_bundle_ports.py` into `_bundle_validate.py` before deleting `_bundle_ports.py`; retarget `exporter.py` (claiming `duckdb_export_read` before releasing `.locks/<id>.lock` after snapshot collection) and `importer.py` (`sources.json`, `waves.json` invariants, pre-lock staging extraction, unified `ProjectService.replace_project(..., allow_new=...)` across `fail`/`rename`/`replace`, post-swap `purge_project_runtime_state`, `.runtime/projects/<resolved_pid>/targets/duckdb_local/` routing for all three conflict modes) onto `ProjectService` + `RuntimeCoordinationStore`; and regenerate `tests/golden_v2/am_core_bundle.core.opendv.zip` under the new `waves.json`/`sources.json` bundle schema.

##### 16. [`src/opendv/service/os_platform.py`](../../src/opendv/service/os_platform.py), [`src/opendv/service/app_service.py`](../../src/opendv/service/app_service.py), & [`src/opendv/service/__init__.py`](../../src/opendv/service/__init__.py) (`Modify`)

*   **Type / Scope**: Layer-4 OS Bridge, Composition Root, & Package Exports (use thin `src/opendv/service/_project_facade.py` delegate if needed so `app_service.py` stays `< 5,000` `cl100k_base` tokens).
*   **Proposed Changes & Rationale**: Keep `resolve_user_state_dir`, `resolve_opendv_home`, and `validate_workspace_containment` in `src/opendv/service/os_platform.py` and re-export `acl`, `locks`, and `proc_fs` helpers from `opendv.project._os.*`. In `src/opendv/service/app_service.py`, wire `ProjectService` (`SqliteProjectStore`) and `SqliteRuntimeStore` (passing `host_id` from `os_platform`); delete `PROVING_SALT_<project_id>` directly inside `OpenDVService.delete_project`; expose explicit `OpenDVService` facade signatures: `list_waves(project_id) -> list[WaveRecord]` *(delegating to `ProjectService.get_project_view(project_id).waves`)*, `get_wave_detail(project_id, wave_id) -> WaveDetailResp`, `seal_wave(project_id, *, wave_id=None, actor="human") -> WaveSealResp`, `list_leases(project_id) -> list[LeaseRecord]`, `force_release_lease(project_id, *, lease_key, reason="", actor="human") -> LeaseReleaseResp`, `verify_project(project_id) -> ProjectVerifyReport`, `list_artifacts(project_id, *, kind=None, wave_id=None, is_active_only=False, cursor=None, limit=50) -> ArtifactPage`, `get_artifact(project_id, *, revision_id=None, kind=None, key=None) -> ArtifactEnvelope`, `put_artifact(project_id, *, kind, key, payload, wave_id=None, actor="human", reason="") -> ArtifactEnvelope` *(`steward_full` only)*, `close() -> None`; remove `db_path` passing to `HarnessService`. In `src/opendv/service/__init__.py:19-23`, drop `state_store`/`projects_svc`/`_bundle_ports` re-exports, re-export `ServiceRunEventSink`/`ServiceControlSignalReader`/`ServiceRunCheckpointStore` from `opendv.service.workflows._run_adapters`, and keep `atomic_write_bytes` used by `src/opendv/cli/_client.py:457`.

##### 17. Layer-4 Readiness, Settings & Internal MCP Services (`Modify`)

*   **Type / Scope**: `src/opendv/service/{harness_svc.py,readiness.py,_readiness_tier1.py,settings_svc.py,fibo_pack_ops.py,external_mcp.py,_ext_mcp_guards.py,mcp_broker.py,_mcp_tools.py,_mcp_ports.py,_mcp_grounding_tool.py,_mcp_scout_tools.py}`.
*   **Proposed Changes & Rationale**: Replace `db_path: Path | None = None` on `HarnessService.__init__` (`harness_svc.py:45`) and `db_path: Path` on `HarnessReadinessService.__init__` (`readiness.py:66`) and `scan_active_provider_runs(db_path: Path)` (`_readiness_tier1.py:51-87`) with `runtime_store: RuntimeCoordinationStore | None = None` (reading active runs strictly from `LeaseRecord.harness_provider` via `list_active_leases()`); replace `_state_records.utc_now` at `readiness.py:45` with stdlib UTC helper; populate `DoctorResponse.project_store` via `ProjectService.diagnostics()`; migrate `SettingsService` / `apply_project_settings_update` (`settings_svc.py`) onto atomic `ProjectChangeSet` (clearing `certification_status` on modeling setting changes and importing `compute_workspace_agents_sha256` from `opendv.models.project`); retarget external Step-4 MCP proxy (`external_mcp.py`) and SSRF/PII egress guards (`_ext_mcp_guards.py`) plus `fibo_pack_ops.py` away from `state_store`; update `mcp_broker.py:270-293` (`JobMcpBroker.__init__` `state_store` parameter at `:275` -> `project_service: ProjectService, runtime_store: RuntimeCoordinationStore`), `_mcp_tools.py:63-93` (`BrokerToolContext.state_store` at `:68` -> `project_service` + `runtime_store`), `src/opendv/service/_mcp_grounding_tool.py:24,62,76,86,136,174,331,336,337`, and `src/opendv/service/_mcp_scout_tools.py:49-50,76-77,102,299` (hydrating `DocumentMap.approved_scan_pages` per wave and reusing `_mask_table_profile`); retire `ProjectStatePort` (`_mcp_ports.py:38-107`) and pass a single `RunEventSink` into `BrokerHoldCoordinator` (eliminating `_mcp_ports.py:236`'s `getattr(self._sink, "_state_manager", None)` check).

##### 18. Layer-4 Workflow Subdomains (`Modify` — Split by Subdomain; verify `D16` budgets)

*   **Type / Scope**:
    *   **Discovery:** `src/opendv/service/workflows/{__init__.py,discovery_svc.py,_discovery_ontology.py,_discovery_run.py,_discovery_run_ctx.py,_discovery_sources.py,_ontology_human_ops.py,_source_docs.py}` (drop legacy `state_store`/`projects_svc` re-exports in `workflows/__init__.py` and `ProjectStateManager` import in `_discovery_run_ctx.py`; run `asyncio.to_thread()` around `ProjectService` in async methods; raise `409 SOURCE_COMMITTED_IN_VAULT` on sealed-source deletes; clear `certification_status` on `approved_scan_pages` changes; resolve historical `wave_pinned_revisions` + verify `SourceBlob.binary_sha256` in `load_doc_pages_for_record`; digest-match `OcrPageReceipt.source_binary_sha256`).
    *   **Runs & Leases:** `src/opendv/service/workflows/{_harness_factory.py,_run_adapters.py}` (keep `compute_job_lease_ttl`; define `acquire_project_job_lease` passing `harness_provider`/`step` to `ProjectService.claim_job_lease`; relocate `ServiceRunEventSink`, `ServiceControlSignalReader`, and `ServiceRunCheckpointStore` from `src/opendv/service/state_store.py:518-604`; route JSONL/checkpoint/control-signal/`list_runs` helpers through `RuntimeCoordinationStore`).
    *   **Vault & Proving:** `src/opendv/service/workflows/{vault_svc.py,_vault_helpers.py,_vault_proving.py,_vault_revisions.py,_vault_views.py}` (populate expanded `InputProvenance` on `core.vault_ir` writes; store `cegar_result` in `RuntimeCoordinationStore.upsert_run_state`, retiring `runs/*.cegar_result.json` helpers; update `resolve_evolution_lock_for_wave` at `src/opendv/service/workflows/_vault_revisions.py:108-147` to read `WaveRecord.evolution_lock_rev_id`; update `src/opendv/service/workflows/_vault_proving.py:41-52` containment root to `.runtime/projects/`; load wave-pinned profiles/doc maps/`OcrPageReceipt`/`frozen_source_consent` in `load_verifier_inputs`; keep stale open-wave `GET /vault/ir` readable while gating `vault verify`/`wave seal`; cut over `build_vault_status` and fail untargeted post-seal `vault waive` with `422 VERIFICATION_GATE_FAILED`; preflight-reject `VaultBuildReq(seal=True)` with `policy="fast"`/`"symbolic_only"` using `422 VERIFICATION_GATE_FAILED` before spawning `202` task, and seal on verified `CERTIFIED` non-hold completion).
    *   **Storage & Stateless Modeling:** `src/opendv/service/workflows/{storage_svc.py,modeling_stateless.py,_modeling_stateless_helpers.py}` (use `RuntimeCoordinationStore.runtime_project_dir`; migrate `targets/target_configs.json` (`storage_svc.py:127-135,230-250`) onto `ArtifactKind.TARGET_CONFIG`; keep compiled Step-7 SQL/dbt/Parquet files disposable on disk; claim `duckdb_export_read` in `StorageService.query_target` inside `try ... finally:`; honor optional `wave_id` on `regenerate_target` and fail `422 VERIFICATION_GATE_FAILED` on missing `--wave` in `storage migrate`; preflight + hold `active_job_lease` alongside `duckdb_write` during `storage migrate --seal`, releasing and calling `seal_wave(..., release_lease_key=...)` atomically inside one `.locks/<id>.lock` scope; read `latest_sealed_wave` IR on non-sealing `storage compile` when no open-wave IR exists).

##### 19. Retired Legacy Persistence, Bundle Ports & OS Sidecar Modules (`Delete` — 9 Layer-4 Files + Ban `sqlite3` on `service/`) & Phase 3 Caller / Service-Test Cutover (`Modify`)

*   **Type / Scope**: Layer-4 Module Deletions, `sqlite3` Import Ban, Layer-5 `state_manager` Reference Cutover, & Service Test Migration.
*   **Proposed Changes & Rationale**: Delete `src/opendv/service/{state_store.py,_state_ddl.py,_state_records.py,_state_leases.py,_os_acl.py,_os_locks.py,_os_proc_fs.py}`, `src/opendv/service/workflows/projects_svc.py`, and `src/opendv/service/bundles/_bundle_ports.py`, and add `"sqlite3"` to `src/opendv/service` bans in `tests/architecture/test_import_contracts.py`. Before running the Phase 3 gate, cut over Layer-5 `state_manager` call sites in `src/opendv/api/_route_helpers.py:364,417`, `src/opendv/api/_tasks.py:43,50`, and `src/opendv/cli/mcp_stdio.py:58,122`, and migrate `ProjectStateManager`/`active_wave_id`/`BundleStateStorePort` fixtures in [`tests/service/test_bundle_security_and_cross_os.py`](../../tests/service/test_bundle_security_and_cross_os.py), [`tests/service/test_guided_translator_and_secrets.py`](../../tests/service/test_guided_translator_and_secrets.py), [`tests/service/test_harness_readiness.py`](../../tests/service/test_harness_readiness.py), [`tests/service/test_mcp_broker_and_external.py`](../../tests/service/test_mcp_broker_and_external.py), [`tests/service/test_midbuild_e2e_public_am.py`](../../tests/service/test_midbuild_e2e_public_am.py), [`tests/service/test_ontology_delta_commit.py`](../../tests/service/test_ontology_delta_commit.py), [`tests/service/test_project_settings_and_proving_cache.py`](../../tests/service/test_project_settings_and_proving_cache.py), [`tests/service/test_project_settings_wiring.py`](../../tests/service/test_project_settings_wiring.py), [`tests/service/test_sqlite_wal_leases.py`](../../tests/service/test_sqlite_wal_leases.py), and [`tests/service/test_bm25_grounding_citations.py`](../../tests/service/test_bm25_grounding_citations.py) (as needed) so `mypy` and `pytest tests/service/` pass at the Phase 3 Verification Gate.
*   **Phase 3 Verification Gate:** `uv run pytest tests/architecture/test_import_contracts.py tests/project/ tests/service/ -o addopts="" -q -rs && uv run mypy src tests/helpers`

#### Phase 4: Layer-5 Wire DTOs, REST, CLI, Stdio MCP, Mechanical `web/` Cutover, Contracts, and `REQ-DOC-01` Docs

##### 20. Wire Request DTOs (`src/opendv/models/wire_dtos_vault.py`, `src/opendv/models/wire_dtos_discovery.py`) (`Modify`)

*   **Type / Scope**: Layer-1 Additive Wire Request Fields (`StrictModel`).
*   **Proposed Changes & Rationale**: Add `seal: bool = False` on `VaultBuildReq` and `StorageTargetReq` (`wire_dtos_vault.py`), and `wave_id: str | None = None` on `SourceAttachReq`, `SourceReattachReq`, `OntologyConstructReq`, `OntologyCommitReq` (`src/opendv/models/wire_dtos_discovery.py:135-176,364`), `VaultBuildReq`, `WaiverSubmitReq`, `HorizonActionReq`, `StorageCompileReq`, and `StorageTargetReq` (`wire_dtos_vault.py`).

##### 21. `src/opendv/api/` Modules (`server.py`, `routes_projects.py`, `_route_helpers.py`, `_tasks.py`, `_routes_vault_storage.py`) (`Modify`)

*   **Type / Scope**: Layer-5 FastAPI REST Endpoints & Lifespan.
*   **Proposed Changes & Rationale**: Call `OpenDVService.close()` inside FastAPI lifespan shutdown (`server.py`); remove remaining internal workflow imports (`_route_helpers.py`, `_tasks.py`, completing Phase-3 `state_manager` removal); stream `GET /projects/{project_id}/bundle` via `StreamingResponse`; add `allow_corrupt: bool = Query(default=False)` on `DELETE /projects/{project_id}`; add `wave_id: str | None = Query(default=None)` on `GET /projects/{project_id}/vault/ir` (`_routes_vault_storage.py:195`) and `POST /projects/{project_id}/vault/verify` (`_routes_vault_storage.py:200`); add `/projects/{project_id}/waves` (`WaveRecord[]`), `/projects/{project_id}/waves/{wave_id}` (`WaveDetailResp`), `/projects/{project_id}/waves/{wave_id}/seal` (`WaveSealResp`), `/projects/{project_id}/leases` (`LeaseRecord[]`), `/projects/{project_id}/leases/{lease_key}` (`LeaseReleaseResp`), and `/projects/{project_id}/verify` (`ProjectVerifyReport`); wire `--wave` / `wave_id` and `seal` on vault build (`202` async task) / storage migrate / regenerate routes with explicit `from opendv.models.project_spi import WaveDetailResp, WaveSealResp, LeaseReleaseResp, ...`.

##### 22. `src/opendv/cli/_commands_project.py` (`Create`) & Core/Workflow/Source CLI Modules (`Modify`)

*   **Type / Scope**: Layer-5 Typer CLI & Client Adapter (`commands_core.py`, `_commands_settings.py`, `_commands_sources.py`, `commands_workflows.py`, `commands_model.py`, `main.py`, `_client.py`, `_client_workflows.py`, `export_contracts.py`; verify `_client.py` stays `< 5,000` `cl100k_base` tokens via `test_module_token_budget.py` after edits, delegating new project helpers to `src/opendv/cli/_client_project.py` if needed).
*   **Proposed Changes & Rationale**: Move `project_app` (`lines 425-508`) out of `src/opendv/cli/commands_core.py` into `src/opendv/cli/_commands_project.py` (`main.py:33` imports `project_app` from `_commands_project`) adding `verify`, `wave list|show|seal`, `lease list|release`, and `--allow-corrupt` on `delete`; extend `commands_core.py:258-371` (`McpProfileOpt` + `mcp_serve`) to add `"state"` to `--profile project|state|parsing|all` and orthogonal `--capability read_only|agent_stage|steward_full` (default `read_only`) while keeping `PARSING_MCP_TOOL_NAMES` + `--allow-root`/`--allow-unredacted`/`--max-inline-bytes`/`--spill-dir` intact; remove `register_settings_project_set` from `src/opendv/cli/commands_model.py:534-578,585` (`__all__`) and `src/opendv/cli/main.py:37,46`, porting `--pref`, `--hints-file`, `--hints-text`, `--proving-sample-rows`, and `--real-row-proving/--no-real-row-proving` onto existing `opendv project settings set` (`src/opendv/cli/_commands_settings.py`) for `67 -> 72` subcommands across `13` groups; add `--wave` across `_commands_sources.py:69-125` and `commands_workflows.py` plus `--seal` on `vault build` / `storage migrate`; update `VaultBuildReq` docstring in `commands_workflows.py:233`; add `CliClient.close()` invoked in `run_cli_action` `finally:`; update `_client.py` / `_client_workflows.py` imports from `opendv.models.project_spi`; register new `/projects/{project_id}/...` CLI routes in `export_contracts.py:_CLI_HTTP_ROUTES` and drop `"settings project-set"`.

##### 23. Unified Stdio MCP (`src/opendv/cli/{_mcp_surface_project.py,_mcp_surface_lifecycle.py,_mcp_resources.py}` [`Create`] & `src/opendv/cli/mcp_stdio.py` [`Modify`])

*   **Type / Scope**: Layer-5 Unified Stdio MCP Server (`opendv mcp serve`).
*   **Proposed Changes & Rationale**: Partition surface registration, `--capability` filtering, and resource templates into `< 5,000`-token modules; remove remaining `build_workspace_seed_concepts` / dummy `JobMcpBroker` refs; invoke `svc.close()` in `run_mcp_stdio_server` `finally:`; preserve `register_parsing_mcp_tools` / `PARSING_MCP_TOOL_NAMES` (`6` tools) and `_mcp_parse_tools.py` (`raise_mcp_tool_error`, `asyncio.to_thread(run_mcp_sync)`, `run_mcp_async`, `SpilloverRef`) across `project|state|parsing|all`; require `--project` on `project|all` and forbid it on `parsing`, reject non-`stdio` `--transport` and parsing flags on `project|state` with `SYNTAX_INVALID_ARGUMENT`; omit `project_list` when `--project` is passed; exclude disallowed tools from `tools/list` and fail closed with `403 CAPABILITY_DENIED` (including `--allow-unredacted` / `redact=False` under `read_only`/`agent_stage`; `artifact_put` reserved for `steward_full`, with `agent_stage` using typed workflow tools); enforce Section 7.1 `<= 64 KB` response ceilings, `<= 2 MB` inputs, `_mask_table_profile` + `pii_tokenizer.py` PII/OCR masks (reading live `SourceSummary.approved_scan_pages` / `WaveRecord.frozen_source_consent`), `asyncio.to_thread()`, separated `resources/list` (`<= 25` active URIs) vs `resources/templates/list`, and update `src/opendv/cli/mcp_stdio.py:1,362,386-391,437` docstrings and `instructions`.

##### 24. Mechanical `web/` Contract Cutover (`Modify` — 14 Frontend Files + Static Assets)

*   **Type / Scope**: React 19 / TypeScript Workbench (`web/src/` + `src/opendv/api/static/**`).
*   **Proposed Changes & Rationale**: Regenerate `web/src/api/types.generated.ts` and `web/src/api/openapi.ts`; update `web/src/api/client.ts` (`PACK` string adding `WAVE_SEALED` and `CAPABILITY_DENIED` + `context: null` in `createProblemDetails`); update `active_wave_id` explicitly across `web/src/App.tsx`, `web/src/components/ArchitectObservatory.tsx`, `web/src/pages/DVSchemaExplorerPage.tsx`, `web/src/pages/Step1Scope.tsx`, `web/src/pages/Step6Vault.tsx`, `web/src/pages/Step7Storage.tsx`, `web/src/store/projectStore.ts`, `web/src/store/runActions.ts`, and `web/src/store/selectors.ts:522,535,538` (using `active_vault_ir_rev_id` for IR availability guards vs `open_wave_id ?? latest_sealed_wave_id` for wave badges); narrow `409` conflict matching in `web/src/components/ExportImportModal.tsx` to `PROJECT_ID_CONFLICT`; update `web/src/pages/Step2Sources.tsx:533-549` (keeping `"wave-<N>"` `SourceSummary.locked_in_wave` data values while formatting `"LOCK-wave-<N>"` badge text in UI); rebuild `src/opendv/api/static/**`.

##### 25. Regenerated Machine Contracts & CLI Reference (`Modify` — 6 Files)

*   **Type / Scope**: Checked-In Schemas & CLI Docs.
*   **Proposed Changes & Rationale**: Regenerate [`schemas/v2/error-codes.json`](../../schemas/v2/error-codes.json), [`schemas/v2/cli-spec.json`](../../schemas/v2/cli-spec.json), [`schemas/v2/openapi.json`](../../schemas/v2/openapi.json), [`schemas/v2/project-bundle-v2.schema.json`](../../schemas/v2/project-bundle-v2.schema.json), [`schemas/v2/vault-schema-ir-v2.schema.json`](../../schemas/v2/vault-schema-ir-v2.schema.json), and [`docs/16-cli-reference.md`](../16-cli-reference.md).

##### 26. `REQ-DOC-01` Component Docs & Repository Doc Alignment (`Create` 3 / `Modify` 12)

*   **Type / Scope**: Component Documentation Suite & Repository Indexes.
*   **Proposed Changes & Rationale**:
    *   `Create` (`3`): `docs/components/project/README.md`, `docs/components/project/user-guide.md`, `docs/components/project/contributor-guide.md` (linking them in `docs/designs/project-state-component.md` upon creation).
    *   `Modify` (`12`): [`docs/designs/project-state-component.md`](./project-state-component.md) (`Status: Proposed -> Implemented`), [`docs/designs/SITEMAP.md`](./SITEMAP.md) (`lines 18, 22, 27, 32`: `67 -> 72` subcommands across `13` groups, `34 -> 36` error codes, removed `settings project-set`, and component status), [`AGENTS.md`](../../AGENTS.md) (`lines 7, 45-49, 68, 89, 97, 99, 102, 139-140, 194`: `5`-layer DAG, `34 -> 36` error codes, `67 -> 72` CLI subcommands, `ProjectStore` + `.runtime`, `cli` `opendv.project` ban, remove `429 BUDGET_EXCEEDED`, keep accurate `tests/golden_v2/` golden-bundle reference), [`CLAUDE.md`](../../CLAUDE.md) (`lines 8, 10, 17`: `4-layer -> 5-layer` DAG, `34 -> 36` error codes, remove `429 BUDGET_EXCEEDED`), [`README.md`](../../README.md) (`lines 52-53, 161, 172-175, 179, 184, 192, 194`: `34 -> 36` codes, `67 -> 72` subcommands, move `project.sqlite WAL store` from `service/` to `project/` while keeping `zip_guard`, remove `"read-only"` MCP label, replace `settings project-set` -> `project settings set`), [`docs/components/modeling/user-guide.md`](../components/modeling/user-guide.md) (`lines 212, 215, 257, 273, 292, 1057`: `active_wave_id` & `opendv project settings set`), [`docs/components/parsing/README.md`](../components/parsing/README.md), [`docs/components/parsing/user-guide.md`](../components/parsing/user-guide.md), [`docs/components/parsing/contributor-guide.md`](../components/parsing/contributor-guide.md), [`.agents/skills/opendv-parsing/SKILL.md`](../../.agents/skills/opendv-parsing/SKILL.md), [`tests/docs/test_doc_code_snippets.py`](../../tests/docs/test_doc_code_snippets.py) (`ACTIVE_SNIPPET_DOCS` for `{user-guide,contributor-guide}.md`), and [`tests/docs/test_m5_phase1_to_4_doc_sync.py`](../../tests/docs/test_m5_phase1_to_4_doc_sync.py) (`ACTIVE_V2_DOCS` for all four suite files: `docs/components/project/{README,user-guide,contributor-guide}.md` + `docs/designs/project-state-component.md`) *(plus [`.agents/skills/open-dv-workflow/SKILL.md`](../../.agents/skills/open-dv-workflow/SKILL.md) / `ui_and_dual_cli_playbook.md` if CLI counts or flags are touched)*.

##### 27. Layer-5 & Existing Integration Test Alignment (`Create` 2 / `Modify` 17)

*   **Type / Scope**: New MCP/API Tests & Explicit Write Allowlist Across Remaining Layer-1/2/5 Test Suites (`tests/service/` migrated in Phase 3 Step 19).
*   **Proposed Changes & Rationale**:
    *   `Create` (`2`): `tests/cli/test_mcp_stdio.py` (Layer-5 `--profile` x `--capability` matrix, `403 CAPABILITY_DENIED` on raw `artifact_put` / `--allow-unredacted` under `read_only` & `agent_stage`, `> 64 KB` metadata/collection truncation & `SpilloverRef` checks across `artifact_list`/`resources/read`/`storage_compile`, live & sealed PII/OCR field redaction, `opendv://` `resources/list` vs `resources/templates/list`, `--project` hiding `project_list`, `--transport` validation) and `tests/api/test_projects_routes.py` (`/projects/{project_id}/waves`, `/projects/{project_id}/waves/{wave_id}`, `/projects/{project_id}/waves/{wave_id}/seal`, `/projects/{project_id}/leases`, `/projects/{project_id}/leases/{lease_key}`, `/projects/{project_id}/verify`, `?allow_corrupt=true` delete, `?wave_id=` on `/vault/ir` + `/vault/verify`, streamed bundle, `DoctorResponse.project_store`, async `VaultBuildReq(seal=True)` preflight & completion).
    *   `Modify` (`17`): Update [`tests/cli/test_model_cli_and_governance.py`](../../tests/cli/test_model_cli_and_governance.py), [`tests/cli/test_settings_cli_parity.py`](../../tests/cli/test_settings_cli_parity.py), and [`tests/cli/test_cli_exit_codes_and_mcp_stdio.py`](../../tests/cli/test_cli_exit_codes_and_mcp_stdio.py) (`lines 580-589, 619-628` `svc.state_manager` -> `ProjectService`, `line 1001` `67 -> 72` subcommands, `lines 1051-1127` `test_cli_06` capability matrix, plus new `opendv project {verify,wave list|show|seal,lease list|release}`, `--allow-corrupt`, `--wave`, `--seal`, `CliClient.close()`, and retired `settings project-set` with 5 ported flags); update [`tests/parsing/test_cli_and_mcp_parsing.py`](../../tests/parsing/test_cli_and_mcp_parsing.py), `tests/parsing/test_live_agy_uat.py` *(retired in v2.1.0; consolidated into `tests/live/`)*, and [`tests/parsing/test_grounding_and_modeling_integration.py`](../../tests/parsing/test_grounding_and_modeling_integration.py) (`CORE_BUNDLE_ZIP` schema + `lines 868-918` `svc.state_manager` -> `ProjectService`); update [`tests/parity/test_v2_cli_api_parity.py`](../../tests/parity/test_v2_cli_api_parity.py) (`line 132` regenerated golden-bundle assertions); migrate `ProjectStateManager`, `active_wave_id`, and `36`-code `ErrorCode` fixtures/assertions across [`tests/api/_api_test_helpers.py`](../../tests/api/_api_test_helpers.py), [`tests/api/test_harness_readiness_routes.py`](../../tests/api/test_harness_readiness_routes.py), [`tests/api/test_loopback_http_and_sse.py`](../../tests/api/test_loopback_http_and_sse.py), [`tests/grounding/test_grounding_surfaces_and_benchmarks.py`](../../tests/grounding/test_grounding_surfaces_and_benchmarks.py), [`tests/grounding/test_knowledge_sources_and_sidecars.py`](../../tests/grounding/test_knowledge_sources_and_sidecars.py), [`tests/grounding/test_grounding_kernel_and_calibration.py`](../../tests/grounding/test_grounding_kernel_and_calibration.py), `tests/grounding/test_grounding_live_uat.py` *(retired in v2.1.0; consolidated into `tests/live/`)*, [`tests/models/test_ir_models_and_json_hasher.py`](../../tests/models/test_ir_models_and_json_hasher.py), [`tests/parity/_v2_parity_helpers.py`](../../tests/parity/_v2_parity_helpers.py), and [`tests/storage/test_wave_evolution_and_sql_guard.py`](../../tests/storage/test_wave_evolution_and_sql_guard.py) (re-checking `tests/parity/test_public_datasets_manifest.py` and `tests/parity/test_v2_scenarios_registry.py` during execution).

---

### Verification Plan

CI gates align with `.github/workflows/ci.yml` (supplemented by targeted phase checks and a local `codegen` drift check):

*   **Contract & Schema Parity:**
    *   `uv run python -m opendv.cli.export_contracts --check` -> passes with zero drift across `openapi.json`, `cli-spec.json`, `error-codes.json`, `project-bundle-v2.schema.json`, and `vault-schema-ir-v2.schema.json`.
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast` -> validates all `36` error codes with zero errors.
    *   `uv run python scripts/generate_cli_reference.py && git diff --exit-code docs/16-cli-reference.md` -> zero CLI reference drift.
*   **Architecture, Env Parity & Documentation Gates:**
    *   `uv run pytest tests/architecture/ tests/docs/ -o addopts="" -q -rs` -> confirms bidirectional 5-layer `V2_LAYER_BANS` (`project/` + `service/` `sqlite3` ban), `D16` `< 5,000` tokens across `src/opendv/`, `tests/conftest.py`, `tests/helpers/`, and non-generated `web/src/`, 8-line clone guard (`tests/architecture/test_clone_detection.py` covering `src/opendv/project` and `parsing/`), `36`-code parity, OpenAPI/CLI/TS sync (`tests/architecture/test_schema_sync.py`), `.env.example` parity (`tests/architecture/test_ci_and_wheel_packaging.py`), and valid `REQ-DOC-01` doc snippets/links with zero skips.
*   **Conformance, Concurrency, Wheel & Dual-OS Suite:**
    *   `uv run pytest tests/project/ tests/cli/test_mcp_stdio.py tests/api/test_projects_routes.py -o addopts="" -q -rs` -> verifies SQLite store conformance, multi-wave seal/`InputProvenance` checks, job-lease-only `lease_fence_epoch` fencing, streaming bundles, regenerated golden bundle parity, and stdio MCP capability/redaction bounds.
    *   `uv run pytest tests/ -m "not live_provider" -o addopts="" -q -rs` on Ubuntu and Windows paired with CI `(\d+)\s+skipped\b` zero-skip log verification -> `0` failures and `0` skipped tests.
    *   `uv build --wheel --out-dir "$WHEEL_DIR"` + `.github/workflows/ci.yml:77-114` wheel archive asset assertions (`opendv/api/static/index.html`, `6` `SKILL.md` packs, `opendv/schemas/v2/*`) and isolated temp-venv CLI/import smoke checks (`WHEEL_OK`).
*   **Static Analysis & Linting:**
    *   `uv run ruff check src tests scripts` (`0` errors) and `uv run mypy src tests/helpers` (`0` errors).
*   **Frontend & Website Build / E2E:**
    *   `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test` (plus local pre-check `bun run --cwd web codegen && git diff --exit-code web/src/api/types.generated.ts`), then `bun run --cwd web playwright install chromium --with-deps` (Linux) / `bun run --cwd web playwright install chromium` (Windows) `&& bun run --cwd web test:e2e` -> exit 0.
    *   `bun run --cwd apps/opendv-website typecheck && bun run --cwd apps/opendv-website lint && OPENDV_SITE_BASE_PATH=/open-dv bun run --cwd apps/opendv-website build && bun test apps/opendv-website/tests` -> exit 0.

--------------------------------------------------------------------------------

*Drafted with EGM*
