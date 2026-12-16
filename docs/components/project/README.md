# Open-DV Project State Component (`src/opendv/project/`)

The **Project State Component** (`src/opendv/project/`, Layer 2 + Layer-1 `models/{project_spi,_security_guards}.py` + Layer-4 `service/bundles/` + Layer-5 REST/CLI/MCP surfaces) manages durable per-project multi-wave metadata, source attachments, typed artifacts, volatile runtime coordination, OS-safe file locking, and portable `.opendv.zip` v2 archives across Windows and POSIX hosts—acting as the stateful backbone of the [Platform & Component Workflow Vision](../../designs/platform-workflow-vision.md).

## System & Component Architecture

```mermaid
flowchart TB
    L5["Layer 5: REST (:8420), CLI (105 subcommands / 16 entries), Unified stdio MCP"] --> L4["Layer 4: OpenDVService, Streaming .opendv.zip Bundles, Workflows"]
    L4 --> CORE["Layer 2 (project/core/): ProjectService, Wave Lifecycle, Lease Fencing, Artifact Policies"]
    CORE --> OS["project/_os/: Cross-OS File Mutexes, Win32/POSIX ACLs, Tri-State Liveness"]
    CORE --> PS["ProjectStore SPI (13 methods)<br/>SqliteProjectStore -> project.sqlite (5 tables WAL)"]
    CORE --> RS["RuntimeCoordinationStore SPI (24 methods)<br/>SqliteRuntimeStore -> .runtime/runtime.sqlite (8 tables)"]
    PS &amp; RS --> L1["Layer 1: models/project_spi.py (23 ArtifactKinds) &amp; _security_guards.py"]
```

- **Two-Protocol Layer-2 SPI (`src/opendv/project/spi.py`):** Exposes strictly two `@runtime_checkable` protocols: `ProjectStore` (`13` methods backed by `SqliteProjectStore` across `5` WAL tables in `.opendv/projects/<id>/project.sqlite`) and `RuntimeCoordinationStore` (`24` methods backed by `SqliteRuntimeStore` across `8` tables in `.opendv/.runtime/runtime.sqlite`), orchestrated by `ProjectService`.
- **Multi-Wave Governance & Lease Fencing:** Enforces `OPEN -> SEALED` wave lifecycles (`WaveRecord` + `wave_pinned_revisions`), explicit-only `CERTIFIED` sealing with expanded `InputProvenance` checks, lazy Wave `N+1` auto-open, `23` closed `core.*` `ArtifactKind` policies (including `core.modeling_decision`, unified `core.project_glossary`, and `core.{catalog_descriptions,glossary_draft,glossary_patch}`), and job-lease-only `lease_fence_epoch` fencing under `_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`.
- **Cross-OS Security & Streaming Bundles:** Shares `O_NOFOLLOW` / symlink / containment / `ZipInfo` primitives in Layer-1 `opendv.models._security_guards`, Win32 SID DACL / POSIX `0600`/`0700` ACLs, and canonical v2-only `64 KB` chunked streaming `.opendv.zip` codecs (`MAX_BUNDLE_ENTRIES = 500`, `target_manifest.json` exemption).

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Split Durable vs. Volatile Stores** | Keep project revisions in `.opendv/projects/<id>/project.sqlite` and leases/SSE logs in `.runtime/runtime.sqlite`. | Prevents noisy telemetry writes from blocking project reads or bloating `.opendv.zip`; a single shared DB would increase write contention. |
| **Explicit Sealing + Lazy `N+1`** | Explicit `wave seal` freezes committed waves; untargeted post-seal writes auto-open Wave `N+1`. | Protects production evolution locks without requiring users to run manual wave-creation commands before adding new data. |
| **Disposable Step-7 Targets** | Store compiled DDL/dbt/Parquet in `.runtime/` + `core.target_manifest` metadata rather than binary blobs in SQLite. | Keeps `.opendv.zip` (`core_project_state`) lightweight while allowing deterministic regeneration or `--out` / REST export anytime. |

## Schema & Module Summary (`21` Modules in `src/opendv/project/`)

- **Durable (`project.sqlite`, `5` tables):** `projects`, `waves`, `wave_pinned_revisions`, `sources`, `artifacts` (`PRAGMA user_version = 1`, `?mode=ro` recovery).
- **Volatile (`.runtime/runtime.sqlite`, `8` tables, `PRAGMA user_version = 5`):** `leases`, `control_signals`, `run_events` (pruned past `10,000` rows), `run_state_records`, `sample_proof_cache`, `wave_verify_receipts`, `run_draft_previews`, `pre_seal_brief_cache`.
- **Modules (`21`):** root (`__init__.py`, `spi.py`), `_os/` (`__init__.py`, `acl.py`, `locks.py`, `proc_fs.py`), `core/` (`__init__.py`, `service.py`, `waves.py`, `_leases.py`, `_policies.py`, `_seal.py`, `_sweep.py`), `stores/` (`__init__.py`, `sqlite.py`, `runtime_sqlite.py`, `_sqlite_ddl.py`, `_sqlite_queries.py`, `_sqlite_lifecycle.py`, `_sqlite_mutations.py`, `_runtime_queries.py`).

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/project/README.md`](README.md)) | All | Architecture diagram, key tradeoffs, SPI/SQLite summary, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Step-by-step Create -> Export DDL -> Seal -> Reload & Wave 2 walkthroughs, `.opendv.zip`, MCP profiles, and troubleshooting. |
| **Architecture Design** ([`project-state-component.md`](../../designs/project-state-component.md)) | Architects & Reviewers | Full 5-layer SPI design, split SQLite schemas, lock hierarchy, fencing & wave invariants, streaming bundle spec, and verification plan. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Exact `V2_LAYER_BANS` contract, `21`-module map, tradeoffs, `< 5,000`-token `D16` & 8-line clone guards, extension recipes, and PR checklists. |
