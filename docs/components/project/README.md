# Open-DV Project State Component (`src/opendv/project/`)

The **Project State Component** (`src/opendv/project/`, Layer 2 + Layer-1 `models/{project_spi,_security_guards}.py` + Layer-4 `service/bundles/` + Layer-5 REST/CLI/MCP surfaces) manages durable per-project multi-wave metadata, source attachments, typed artifacts, volatile runtime coordination, OS-safe file locking, and portable `.opendv.zip` v2 archives across Windows and POSIX hosts, acting as the stateful backbone described in the [Platform & Component Workflow Vision](../../designs/platform-workflow-vision.md).

- **Two-Protocol Layer-2 SPI (`src/opendv/project/spi.py`):** Exposes strictly two `@runtime_checkable` protocols: `ProjectStore` (`13` methods backed by `SqliteProjectStore` across `5` WAL tables in `.opendv/projects/<id>/project.sqlite`) and `RuntimeCoordinationStore` (`16` methods backed by `SqliteRuntimeStore` across `4` tables in `.opendv/.runtime/runtime.sqlite`), orchestrated by `ProjectService`.
- **Multi-Wave Governance & Lease Fencing:** Enforces `OPEN -> SEALED` wave lifecycles (`WaveRecord` + `wave_pinned_revisions`), explicit-only `CERTIFIED` sealing with expanded `InputProvenance` checks, lazy Wave `N+1` auto-open, `22` closed `core.*` `ArtifactKind` policies (with unified `core.project_glossary` + `core.{catalog_descriptions,glossary_draft,glossary_patch}`), and job-lease-only `lease_fence_epoch` fencing under `_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`.
- **Cross-OS Security & Streaming Bundles:** Shares `O_NOFOLLOW` / symlink / containment / `ZipInfo` primitives in Layer-1 `opendv.models._security_guards`, Win32 SID DACL / POSIX `0600`/`0700` ACLs and tri-state `ALIVE|DEAD|INACCESSIBLE` OS liveness probes in `project/_os/`, and canonical v2-only `64 KB` chunked streaming `.opendv.zip` codecs (`MAX_BUNDLE_ENTRIES = 500`, `target_manifest.json` exemption) in `service/bundles/`.
- **Unified Layer-5 Surfaces (`36` `ErrorCode`s, `76` CLI Subcommands, Unified MCP):** Exposes `/api/v1/projects/{id}/{waves,leases,verify}` + `/storage/targets/{tid}/{files,file,bundle}` endpoints, `opendv project` & `opendv storage export` (`--out`, `--zip`) subcommands, `5` modeling flags ported onto `project settings set`, `TargetDdlPanel` + `WaveSealBar` in React 19 `web/`, `WAVE_SEALED` (`409`) and `CAPABILITY_DENIED` (`403`), and unified stdio `opendv mcp serve --profile project|state|parsing|all --capability read_only|agent_stage|steward_full` (`37` unique / `36` active tools with `--project`, `opendv://` resources).

## Schema & Module Summary (`21` Modules in `src/opendv/project/`)

- **Durable (`project.sqlite`, `5` tables):** `projects`, `waves`, `wave_pinned_revisions`, `sources`, `artifacts` (`PRAGMA user_version = 1`, `?mode=ro` recovery).
- **Volatile (`.runtime/runtime.sqlite`, `4` tables):** `leases`, `control_signals`, `run_events` (pruned past `10,000` rows), `run_state_records`.
- **Modules (`21`):** root (`__init__.py`, `spi.py`), `_os/` (`__init__.py`, `acl.py`, `locks.py`, `proc_fs.py`), `core/` (`__init__.py`, `service.py`, `waves.py`, `_leases.py`, `_policies.py`, `_seal.py`, `_sweep.py`), `stores/` (`__init__.py`, `sqlite.py`, `runtime_sqlite.py`, `_sqlite_ddl.py`, `_sqlite_queries.py`, `_sqlite_lifecycle.py`, `_sqlite_mutations.py`, `_runtime_queries.py`).

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/project/README.md`](README.md)) | All | Architecture overview, SPI & SQLite schema summary, `21`-module summary, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators, Stewards & External Agents | 5-layer placement, multi-wave workflows (`wave seal`, `--seal`, lazy Wave `N+1`), `.opendv.zip` export/import, `project settings set`, unified `opendv mcp serve` (`--profile` x `--capability`), `doctor`/`verify`/`lease release` runbooks, and `36`-code troubleshooting. |
| **Architecture Design** ([`project-state-component.md`](../../designs/project-state-component.md)) | Architects & Reviewers | End-to-end 5-layer SPI architecture, split SQLite schemas, lock hierarchy, fencing & wave invariants, streaming bundle spec, and verification plan. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Developers | Exact `V2_LAYER_BANS` contract, complete `21`-module map + cross-layer touchpoints, `< 5,000`-token `D16` & 8-line clone guards, extension recipes (`ProjectStore`, `ArtifactKind`), and conformance checklists. |
