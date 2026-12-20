# Open-DV Project State User Guide (`opendv.project`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Design:** [`project-state-component.md`](../../designs/project-state-component.md) · **Full CLI Reference:** [`16-cli-reference.md`](../../16-cli-reference.md)

**`opendv.project`** is the workspace state manager for Open-DV. While tools like `opendv parse`, `opendv ontology ground`, and `opendv model verify` can run standalone, `opendv.project` ties them together into a durable multi-wave workspace (`.opendv/projects/<id>/project.sqlite`) so you can:

1. **Create a project**, build an ontology, synthesize a Data Vault 2.0 model, and **export compiled DDL** across 11 warehouse targets.
2. **Seal completed waves**, **reload saved or imported `.opendv.zip` projects**, attach new data, and **evolve** your ontology and Data Vault 2.0 schema additively.

---

## Table of Contents

1. [How Project State Works](#1-how-project-state-works)
2. [End-to-End Walkthrough (Wave 1 → Export DDL → Wave 2 → `.opendv.zip`)](#2-end-to-end-walkthrough-wave-1--export-ddl--wave-2--opendvzip)
3. [Choosing Your Interface (UI, CLI, REST, MCP, Python)](#3-choosing-your-interface-ui-cli-rest-mcp-python)
4. [Command & Multi-Wave Reference](#4-command--multi-wave-reference)
5. [Governance Policies & `mcp serve` Access Control](#5-governance-policies--mcp-serve-access-control)
6. [Privacy, Locking & Retention](#6-privacy-locking--retention)
7. [Troubleshooting Common Errors](#7-troubleshooting-common-errors)

---

## 1. How Project State Works

Open-DV separates **durable project history** from **disposable runtime execution files**:

```mermaid
flowchart LR
    CALLER["CLI / Web UI / REST (:8420) / MCP"] --> SVC["OpenDVService &amp; Bundles"]
    SVC --> PS["ProjectService<br/>(Locks + Wave Lifecycle + Epoch Fencing)"]
    PS -->|"Durable (project.sqlite, 7 tables)"| DB1[".opendv/projects/&lt;id&gt;/project.sqlite<br/>projects, waves, pins, sources, artifacts, entity_blobs, entity_lookup"]
    PS -->|"Volatile (runtime.sqlite, 9 tables)"| DB2[".opendv/.runtime/runtime.sqlite<br/>leases, SSE run events, shard_synthesis_cache, target outputs"]
```

- **Durable per-project database (`.opendv/projects/<id>/project.sqlite`, `7` tables):** Stores project head pointers (`open_wave_id`, `latest_sealed_wave_id`, `active_ontology_rev_id`, `active_vault_ir_rev_id`), ordered waves (`OPEN` -> `SEALED`), source attachments (`sources/<source_id>/<rev>/`), `25` closed `core.*` artifact kinds (`core.ontology`, `core.vault_ir`, `core.evolution_lock`, `core.project_glossary`, `core.modeling_decision`, `core.conformance_snapshot`, `core.mounted_contract`, etc.), and content-addressed RFC 8785 JCS `entity_blobs` + `entity_lookup` (`O(Δ)` storage across waves).
- **Volatile runtime workspace (`.opendv/.runtime/`, `9` tables):** Stores short-lived execution leases, run control signals, SSE logs (pruned past `10,000` rows/run while keeping milestone `STAGE_UPDATE` transitions), proving caches, compact `ir_sha256` draft previews (`run_draft_previews`), Stage-3 `shard_synthesis_cache`, and disposable Stage-4 compiled SQL/dbt/Parquet target folders.

---

## 2. End-to-End Walkthrough (Wave 1 → Export DDL → Wave 2 → `.opendv.zip`)

### Prerequisites & Workspace Health Check

```bash
uv sync
uv run opendv --json doctor
```

If an older workspace still has a legacy root `.opendv/project.sqlite`, `doctor` flags `project_store.obsolete_root_sqlite: true` so you can remove it before initializing projects under `.opendv/projects/<id>/`.

### Part A — Wave 1: Create → Ground → Model → Export DDL → Seal

```bash
# 1. Create a project (initializes wave-1 in OPEN state)
uv run opendv --json project init --project am_demo --namespace asset_management --starter-pack multi_asset_ibor

# 2. Customize modeling preferences, hints, or proving rows (optional)
uv run opendv --json project settings set \
  --project am_demo \
  --pref multi_source_hub_strategy=unified_canonical_when_same_arity \
  --hints-text "IBOR is authoritative for position quantities." \
  --proving-sample-rows 200 \
  --real-row-proving

# 3. Attach data sources and construct an ontology + DV 2.0 model
uv run opendv --json source attach --project am_demo --kind csv --uri data/public_am/sec_13f_holdings.csv
uv run opendv --json ontology construct --project am_demo --discovery-mode incremental_new --wait
uv run opendv --json vault build --project am_demo --policy balanced --wait

# 4. Compile & export runnable DDL for Step 7, then seal Wave 1
uv run opendv --json storage compile --project am_demo --target duckdb_local --verify-runtime
uv run opendv storage export --project am_demo --target duckdb_local --out ./out_ddl
uv run opendv --json project wave seal --project am_demo
```

*(You can also run `vault build --seal --wait` or `storage migrate --seal` to seal atomically upon `CERTIFIED` completion, or click **Seal Wave** in Step 7 of the Web Workbench.)*

### Part B — Reload, Add Data & Evolve Wave 2

Once `wave-1` is `SEALED`, its ontology, source profiles, and `EvolutionLockSpec` are frozen. Adding more data automatically opens **`wave-2`** while inheriting active state:

```bash
# 1. Attach Wave 2 data (lazily opens wave-2 because wave-1 is sealed)
uv run opendv --json source attach --project am_demo --kind parquet --uri data/public_am/am_esg_stewardship_proxy.parquet

# 2. Evolve ontology & DV 2.0 model additively, then emit migration DDL and seal Wave 2
uv run opendv --json ontology construct --project am_demo --discovery-mode incremental_new --wait
uv run opendv --json vault build --project am_demo --policy balanced --wait
uv run opendv --json storage migrate --project am_demo --target duckdb_local --seal
```

### Part C — Export & Re-Import Portable `.opendv.zip` Bundles

Share projects safely across machines or CI runners without leaking keyring API keys:

```bash
# Default portable bundle (JSON/IR/glossary state, ~KBs) vs. full demo bundle (adds raw data & DuckDB)
uv run opendv --json project export --project am_demo --out am_demo.core.opendv.zip
uv run opendv --json project export --project am_demo --out am_demo.full.opendv.zip --full-demo

# Import on any workspace and verify SHA-256 digests & SQLite integrity
uv run opendv --json project import am_demo.core.opendv.zip --conflict rename
uv run opendv --json project verify --project am_demo_2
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

### Part D — Embedded Python `ProjectService` Usage

```python
from pathlib import Path
from opendv.models import ProjectSettingsSnapshot
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore

home = Path(".opendv")
svc = ProjectService(SqliteProjectStore(home), SqliteRuntimeStore(home), opendv_home=home)
try:
    view = svc.init_project("demo_proj", "asset_management", ProjectSettingsSnapshot())
    report = svc.verify_project(view.project_id)
    assert report.ok is True
finally:
    svc.close()
```

---

## 3. Choosing Your Interface (UI, CLI, REST, MCP, Python)

| Surface | Entry Point | Best For |
| :--- | :--- | :--- |
| **Web Workbench (`:8420`)** | `uv run opendv serve --host 127.0.0.1 --port 8420` | Interactive **4-Stage** modeling (`Setup`, `Concepts`, `Vault`, `Export` with `Guided ⇄ Observatory`), Export/Import modals, Wave Seal bar, and Target DDL viewer. |
| **Unified CLI** | `uv run opendv project ...`, `vault ...`, `storage ...` | Terminal & CI automation (works in-process or remotely via `--api-url http://127.0.0.1:8420`). |
| **FastAPI REST (`:8420`)** | `/api/v1/projects/{id}/...` | `waves`, `waves/{wid}/seal`, `leases`, `verify`, streaming `bundle`, `storage/targets/{tid}/{files,file,bundle}`. |
| **Unified Stdio MCP** | `uv run opendv mcp serve` | Connecting external AI coding assistants via `--profile` x `--capability` + `opendv://` resources. |
| **Python API** | `OpenDVService` / `ProjectService` | Embedded backend automation via `ProjectStore` (`13` methods) and `RuntimeCoordinationStore` (`27` methods, `PRAGMA user_version = 6`). |

---

## 4. Command & Multi-Wave Reference

### 4.1 Project, Wave, Lease & Bundle CLI Commands

| Command | Key Flags | Behavior |
| :--- | :--- | :--- |
| `project init` | `--project ID`, `--namespace NS`, `--domain-mode fibo\|glossary\|arbitrary`, `--starter-pack\|--workspace-seed\|--baseline` | Creates `.opendv/projects/<id>/project.sqlite` with an initial `OPEN` `wave-1`. |
| `project settings set` | `--project ID`, `--harness-provider`, `--cegar-policy`, `--v7-critic-tier`, `--dbt-sql-dialect`, `--discovery-mode`, `--max-turns`, `--max-tokens`, `--timeout-seconds`, `--model-override`, `--pref KEY=VAL`, `--hints-file\|--hints-text`, `--proving-sample-rows N`, `--real-row-proving/--no-real-row-proving` | Atomically updates execution, modeling (`ModelingPreferences`), hints (`<= 1,500` tokens), and Step-2/3 proving flags. Modeling edits clear open-wave certification until re-verified. |
| `project verify` | `--project ID` | Runs SQLite integrity checks (`PRAGMA quick_check`, `foreign_key_check`), wave invariants, streaming Merkle JCS leaf/manifest SHA-256 verification across `entity_blobs`, and attachment SHA-256 checks. |
| `project delete` | `--project ID`, `[--allow-corrupt]` | Rejects active leases (`409 PROJECT_JOB_ACTIVE`), quarantines to `.trash-<uuid>`, and purges `.runtime/` state. `--allow-corrupt` recovers missing/corrupt DBs. |
| `project wave list\|show\|seal` | `--project ID`, `[--wave WAVE_ID]` | Inspects wave history/pins or explicitly seals a `CERTIFIED` `OPEN` wave (`409 REVISION_CONFLICT` on input drift). |
| `project lease list\|release` | `--project ID`, `--lease-key KEY`, `[--reason TEXT]` | Lists live leases or force-releases a stalled lease after a worker crash (`core.audit_log`). |
| `project mount {add,list,upgrade,diff}` | `--project ID`, `--role`, `--contract-file\|--from-bundle`, `[--registry-path]`, `[--entity]` | Pins, inspects, diffs, and upgrades immutable `PublishedDomainContract` mounts (`core.mounted_contract`; see [`docs/components/conformance/user-guide.md`](../conformance/user-guide.md)). |
| `project export\|import` | `--project ID --out ZIP [--full-demo]` / `BUNDLE_ZIP [--conflict fail\|rename\|replace]` | Streams `.opendv.zip` v2 bundles via 2-pass `O(1)`-RAM verification (`<= 32 MiB` heap, `<= 64` `artifacts/blobs/*.jsonl` shards, `MAX_STREAMED_JSONL_BYTES = 1024 MiB`, `64 KB` chunks) with SHA-256 verification and zip-slip/zip-bomb guards (`--conflict rename` rewrites `project_id` on manifest headers without re-hashing `entity_blobs`). |

### 4.2 How `--wave` Targeting & Lazy Wave `N+1` Work

| Operation | Targeting an `OPEN` vs. `SEALED` Wave | When No Open Wave Exists (`open_wave_id is None`) |
| :--- | :--- | :--- |
| `source attach`, `source reattach`, `ontology construct`, `ontology commit`, `vault build` | Targets the open wave by default; targeting a sealed wave fails (`409 WAVE_SEALED`). | Automatically opens **Wave `N+1`**, inheriting active profiles, document maps, attachments, ontology, evolution lock, and concept memory pins. |
| `vault waive`, `vault horizon` | Targets the active `OPEN` wave. | Fails closed (`422 VERIFICATION_GATE_FAILED`, `no_open_wave`). |
| `storage compile`, `storage export`, `storage regenerate` | Reads open wave by default (or specified `--wave`). | Falls back cleanly to `latest_sealed_wave` IR. |

---

## 5. Governance Policies & `mcp serve` Access Control

### 5.1 Unified Stdio MCP (`opendv mcp serve`)

Default is fail-closed least privilege (`--profile project --capability read_only --transport stdio`). Responses cap at **`<= 64 KB`** (returning `{truncated: true, ...}` or `SpilloverRef` for parsing):

```bash
# Safe read-only inspector (no project pinned -> 10 state tools + opendv:// resources)
uv run opendv mcp serve --transport stdio --profile state --capability read_only

# Full steward session (project + state + parsing = 49 active tools without --allow-root, 52 with --allow-root)
uv run opendv mcp serve --transport stdio --profile all --capability steward_full --project am_demo --allow-root data/public_am
```

| `--profile` | `--project` Rule | `read_only` | `agent_stage` | `steward_full` |
| :--- | :--- | :---: | :---: | :---: |
| `project` | Required | `17` tools | `26` tools | `30` tools |
| `state` | Optional (`project_list` omitted when set) | `10` (`9` pinned) | `10` (`9` pinned) | `17` (`16` pinned) |
| `parsing` | Forbidden (`SYNTAX_INVALID_ARGUMENT`) | `6` tools (`MODEL_EGRESS`) | `6` tools (`MODEL_EGRESS`) | `6` tools (`--allow-unredacted` allowed) |
| `analysis` | Forbidden (`SYNTAX_INVALID_ARGUMENT`) | `3` tools | Forbidden (`CAPABILITY_DENIED`) | Forbidden (`CAPABILITY_DENIED`) |
| `all` | Required (`--allow-root` adds `3`) | `29` (`32` w/ `--allow-root`) | `38` (`41` w/ `--allow-root`) | **`49` (`52` w/ `--allow-root`)** |

- **`read_only`:** Reads/validates/verifies (`registry_status`, `registry_verify`, `project_mount_list`, `project_mount_diff`, `vault_explain_scope`, `vault_score`, `vault_constraints`, `vault_simulate`), runs bounded `storage_query`, exposes `6` redacted parsing tools and `opendv://` resources.
- **`agent_stage`:** Adds `concept_memory_update`, `ontology_construct`, `vault_build` (without sealing), `storage_compile`, `vault_brief`, `registry_init`, `registry_propose`, `project_mount_add`, and `project_mount_upgrade`. Raw `artifact_put` stays blocked (`403 CAPABILITY_DENIED`).
- **`steward_full`:** Unlocks all lifecycle/state writes (`seal=True`, `artifact_put`, `wave_seal`, `lease_release`, `project_init`/`delete`/`import`, `settings_patch`) while still enforcing `WAVE_SEALED`, CAS, leases, and PII guards.

### 5.2 Closed `ArtifactKind` Policies (`25` `core.*` Kinds)

| `ArtifactKind` | Scope | Mutability | Binary? | Export Policy | Sealed Wave Policy |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `core.ontology`, `core.vault_ir`, `core.evolution_lock`, `core.horizon_assumption` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.source_profile`, `core.document_map` | `source` | `immutable` | `False` | `core_project_state` | `freeze` |
| `core.catalog_descriptions` | `source` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.source_attachment` | `source` | `immutable` | `True` | `full_demo` | `freeze` |
| `core.concept_memory` | `project` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.project_glossary` | `project` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.glossary_draft`, `core.glossary_patch` | `project` | `mutable` | `False` | `never` | `append_only` |
| `core.staged_candidate`, `core.ontology_proposal` | `wave` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.vault_waiver`, `core.ontology_waiver` | `wave` | `append_only` | `False` | `core_project_state` | `freeze` |
| `core.target_manifest` | `wave` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.grounding_receipt` | `wave` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.target_config`, `core.audit_log` | `project` | `mutable` / `append_only` | `False` | `core_project_state` | `append_only` |
| `core.ocr_receipt`, `core.mcp_receipt` | `source` / `run` | `append_only` | `False` | `core_project_state` | `append_only` |
| `core.modeling_decision` | `project` | `mutable` | `False` | `core_project_state` | `freeze` |
| `core.conformance_snapshot`, `core.mounted_contract` | `wave` | `immutable` | `False` | `core_project_state` | `freeze` |

### 5.3 Stage 1 Ingestion Queue, Concurrency & Local OCR Settings

- **`WorkspaceSettings.stage1_max_concurrency` (`1..8`, default `2`):** Bounds workspace-wide Stage 1 worker threads (`upload_ingest` and `ocr_local`). Configure via `opendv settings set --stage1-max-concurrency <N>` or Settings -> LLM Harness & Budget.
- **`ProjectSettingsSnapshot.auto_approve_ocr` (`bool`, default `false`):** When enabled (`opendv project settings set --project <id> --auto-approve-ocr` or `--no-auto-approve-ocr`), newly uploaded and `OPEN`-wave scanned PDFs automatically approve and enqueue local Tesseract OCR (`OMP_THREAD_LIMIT=1`) without altering `settings_modeling_sha256`.
- **Stage 1 Catalog & Jobs CLI/REST Parity:** Inspect paginated tables/documents via `opendv source catalog --project <id>` (`GET /evidence/catalog`) and manage active/failed Stage 1 jobs via `opendv source jobs {list,cancel,dismiss,retry}` (`/stage1/jobs*` and `/stage1/jobs/events`). Active `QUEUED`/`RUNNING` Stage 1 jobs mutually exclude Stage 2/3 lease claims (`409 PROJECT_JOB_ACTIVE`).

---

## 6. Privacy, Locking & Retention

- **MCP PII & OCR Filtering:** `project` and `state` MCP tools strip raw sample values from `core.source_profile`, strip secrets from connector/target configs, strip SQL from `core.mcp_receipt`, and hide unapproved scanned pages (`approved_scan_pages` / `frozen_source_consent`).
- **Safe Cross-OS Locking:** Mutexes follow one global order (`.locks/_registry.lock -> .locks/<project_id>.lock -> project.sqlite -> runtime.sqlite`). Stale lease recovery checks OS process liveness safely (`ALIVE | DEAD | INACCESSIBLE`).
- **Startup Cleanup:** `ProjectService` sweeps orphaned `.trash-*`, `.staging-*`, `.backup-replace-*`, and parse spill directories older than `1` hour on startup, and `delete_project` removes `PROVING_SALT_<project_id>` from `KeyringSecretStore`.

---

## 7. Troubleshooting Common Errors

| `ErrorCode` | HTTP / Exit | Root Cause | How To Fix |
| :--- | :---: | :--- | :--- |
| **`WAVE_SEALED`** | `409` / `4` | Tried modifying a sealed wave or pinned revision. | Omit `--wave` so Open-DV opens Wave `N+1` automatically, or inspect with `project wave show`. |
| **`CAPABILITY_DENIED`** | `403` / `2` | MCP tool or flag blocked by `--capability`. | Re-launch `opendv mcp serve` with `--capability agent_stage` or `steward_full`. |
| **`PROJECT_JOB_ACTIVE`** | `409` / `4` | Active job/DuckDB lease blocks write (`ProblemDetails.context` shows holder PID & expiry). | Wait for the active job, or inspect/release a crashed worker lease via `project lease list` -> `project lease release`. |
| **`REVISION_CONFLICT`** | `409` / `4` | CAS digest mismatch or sources changed between `vault build` and `wave seal`. | Re-fetch latest revisions or re-run `vault build` before sealing. |
| **`SOURCE_COMMITTED_IN_VAULT`** | `409` / `4` | Tried deleting or breaking a source locked by an evolution lock. | Keep the locked source and attach an additional/new source in a new wave. |
| **`UNSAFE_WAL_FILESYSTEM`** | `400` / `2` | `OPENDV_HOME` points to `NFS`, `SMB`, `UNC`, or WSL2 `/mnt/`. | Move `OPENDV_HOME` onto a local filesystem supporting advisory file locks and SQLite WAL. |
| **`ARCHIVE_SECURITY_VIOLATION`** | `422` / `2` | `.opendv.zip` failed zip-slip, symlink, entry-count, depth, or schema checks. | Re-export from a verified workspace (`project verify` -> `project export`). |
| **Corrupt Project DB** | `500` / `1` | `project.sqlite` is missing or corrupt (`doctor` reports `degraded_projects`). | Inspect with `opendv --json doctor`, quarantine via `project delete --project <id> --allow-corrupt`, and re-import from `.opendv.zip`. |
