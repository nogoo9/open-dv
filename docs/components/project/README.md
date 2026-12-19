# Open-DV Project State Component (`src/opendv/project/`)

The **Project State Component** (`src/opendv/project/`, Layer 2 + Layer-1 `models/{project_spi,_security_guards}.py` + Layer-4 `service/bundles/` + Layer-5 REST/CLI/MCP surfaces) manages durable per-project multi-wave metadata, source attachments, typed artifacts, volatile runtime coordination, OS-safe file locking, and portable `.opendv.zip` v2 archives across Windows and POSIX hosts—acting as the stateful backbone of the [Platform & Component Workflow Vision](../../designs/platform-workflow-vision.md).

## System & Component Architecture

```mermaid
flowchart TB
    L5["Layer 5: REST (:8420), CLI (118 subcommands / 17 entries), Unified stdio MCP"] --> L4["Layer 4: OpenDVService, Streaming .opendv.zip Bundles, Workflows"]
    L4 --> CORE["Layer 2 (project/core/): ProjectService, Wave Lifecycle, Lease Fencing, Artifact Policies, Blob GC"]
    CORE --> OS["project/_os/: Cross-OS File Mutexes, Win32/POSIX ACLs, Tri-State Liveness"]
    CORE --> PS["ProjectStore SPI (13 methods)<br/>SqliteProjectStore -> project.sqlite (7 tables WAL + Merkle JCS)"]
    CORE --> RS["RuntimeCoordinationStore SPI (27 methods)<br/>SqliteRuntimeStore -> .runtime/runtime.sqlite (9 tables)"]
    PS &amp; RS --> L1["Layer 1: models/{project_spi,merkle,conformance,_security_guards}.py (25 ArtifactKinds)"]
```

- **Two-Protocol Layer-2 SPI (`src/opendv/project/spi.py`):** Exposes strictly two `@runtime_checkable` protocols: `ProjectStore` (`13` methods backed by `SqliteProjectStore` across `7` WAL tables in `.opendv/projects/<id>/project.sqlite`) and `RuntimeCoordinationStore` (`27` methods backed by `SqliteRuntimeStore` across `9` tables in `.opendv/.runtime/runtime.sqlite`), orchestrated by `ProjectService`.
- **Content-Addressed Merkle JCS Blobs & Compact Runtime Refs:** Decomposable `ArtifactKind`s (`core.vault_ir`, `core.source_profile`, `core.ontology`, `core.catalog_descriptions`, `core.evolution_lock`) store flat `MerkleArtifactManifest` headers in `artifacts.payload_json` backed by deduplicated RFC 8785 JCS `entity_blobs` + `entity_lookup` (`O(Δ)` multi-wave growth, `core/_gc.py` mark-and-sweep GC, `ScopedVaultSlice` partial hydration). `runtime.sqlite` stores compact `ir_sha256` references instead of full-IR attempt blobs, plus `shard_synthesis_cache` for Stage 3 shard checkpoints and `O(1)` `MAX(seq)` event tails.
- **Multi-Wave Governance & Lease Fencing:** Enforces `OPEN -> SEALED` wave lifecycles (`WaveRecord` + `wave_pinned_revisions`), explicit-only `CERTIFIED` sealing with expanded `InputProvenance` checks, lazy Wave `N+1` auto-open, `25` closed `core.*` `ArtifactKind` policies (including `core.modeling_decision`, `core.conformance_snapshot`, `core.mounted_contract`, unified `core.project_glossary`, and `core.{catalog_descriptions,glossary_draft,glossary_patch}`), and job-lease-only `lease_fence_epoch` fencing under `_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`.
- **Cross-OS Security & `O(1)`-RAM Streaming Bundles:** Shares `O_NOFOLLOW` / symlink / containment / `ZipInfo` primitives in Layer-1 `opendv.models._security_guards`, Win32 SID DACL / POSIX `0600`/`0700` ACLs, and 2-pass `O(1)`-RAM streaming `.opendv.zip` (`bundle_version = "2.0"`) codecs writing `<= 64` chunked `artifacts/blobs/*.jsonl` shards (`MAX_STREAMED_JSONL_BYTES = 1024 MiB`, `MAX_JSONL_LINE_BYTES = 4 MiB`, `MAX_JSON_NESTING_DEPTH = 64`, while preserving `MAX_ARCHIVE_ENTRIES = 500` and `250 MiB` caps for Office XML / non-streamed entries).

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Split Durable vs. Volatile Stores** | Keep project revisions in `.opendv/projects/<id>/project.sqlite` and leases/SSE logs in `.runtime/runtime.sqlite`. | Prevents noisy telemetry writes from blocking project reads or bloating `.opendv.zip`; a single shared DB would increase write contention. |
| **Explicit Sealing + Lazy `N+1`** | Explicit `wave seal` freezes committed waves; untargeted post-seal writes auto-open Wave `N+1`. | Protects production evolution locks without requiring users to run manual wave-creation commands before adding new data. |
| **Disposable Step-7 Targets** | Store compiled DDL/dbt/Parquet in `.runtime/` + `core.target_manifest` metadata rather than binary blobs in SQLite. | Keeps `.opendv.zip` (`core_project_state`) lightweight while allowing deterministic regeneration or `--out` / REST export anytime. |

## Schema & Module Summary (`29` Modules in `src/opendv/project/`)

- **Durable (`project.sqlite`, `7` tables, `PRAGMA user_version = 1`):** `projects`, `waves`, `wave_pinned_revisions`, `sources`, `artifacts`, `entity_blobs`, `entity_lookup` (`?mode=ro` recovery).
- **Volatile (`.runtime/runtime.sqlite`, `9` tables, `PRAGMA user_version = 6`):** `leases`, `control_signals`, `run_events` (pruned past `10,000` rows, exempting milestone `STAGE_UPDATE` transitions), `run_state_records`, `sample_proof_cache`, `wave_verify_receipts`, `run_draft_previews`, `pre_seal_brief_cache`, `shard_synthesis_cache`.
- **Modules (`29`):** root (`__init__.py`, `spi.py`), `_os/` (`__init__.py`, `acl.py`, `locks.py`, `proc_fs.py`), `core/` (`__init__.py`, `service.py`, `waves.py`, `_gc.py`, `_leases.py`, `_policies.py`, `_seal.py`, `_sweep.py`), `stores/` (`__init__.py`, `sqlite.py`, `runtime_sqlite.py`, `_sqlite_ddl.py`, `_sqlite_schema_ddl.py`, `_sqlite_queries.py`, `_sqlite_lifecycle.py`, `_sqlite_mutations.py`, `_sqlite_merkle.py`, `_sqlite_merkle_blobs.py`, `_sqlite_merkle_hydrate.py`, `_sqlite_merkle_parts.py`, `_runtime_queries.py`, `_runtime_queries_ext.py`, `_runtime_lease_ops.py`).

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/project/README.md`](README.md)) | All | Architecture diagram, key tradeoffs, SPI/SQLite summary, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Step-by-step Create -> Export DDL -> Seal -> Reload & Wave 2 walkthroughs, `.opendv.zip`, MCP profiles, and troubleshooting. |
| **Architecture Design** ([`project-state-component.md`](../../designs/project-state-component.md)) | Architects & Reviewers | Full 5-layer SPI design, split SQLite schemas, lock hierarchy, fencing & wave invariants, streaming bundle spec, and verification plan. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Exact `V2_LAYER_BANS` contract, `29`-module map, Merkle JCS & streaming bundle internals, `< 5,000`-token `D16` & 8-line clone guards, and PR checklists. |
