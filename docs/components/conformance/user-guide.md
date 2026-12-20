# Open-DV Enterprise Conformance User Guide (`registry` & `project mount`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Design:** [`enterprise-100k-table-scaling.md`](../../designs/enterprise-100k-table-scaling.md) · **Full CLI Reference:** [`16-cli-reference.md`](../../16-cli-reference.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-conformance/SKILL.md`](../../../.agents/skills/opendv-conformance/SKILL.md)

The **Enterprise Conformance** workflow coordinates shared Data Vault 2.0 Hubs, Same-As Links (`sal_*`), and backward-compatible Logical Port views (`vw_port_*`) across independent domain teams using local Git JSON directories and copy-on-pin `.opendv.zip` snapshots—without a central server or LLM-written SQL.

---

## Table of Contents

1. [How Federation Works (Registry + Copy-on-Pin Mounts)](#1-how-federation-works-registry--copy-on-pin-mounts)
2. [Walkthrough A: Initialize, Propose & Verify a Git Conformance Registry](#2-walkthrough-a-initialize-propose--verify-a-git-conformance-registry)
3. [Walkthrough B: Mount Upstream Contracts, `HUB_FEEDER` & `vw_port_*` Evolution](#3-walkthrough-b-mount-upstream-contracts-hub_feeder--vw_port_-evolution)
4. [Walkthrough C: Step-7 Estate Verification SQL Packs (`--include-estate-tests`)](#4-walkthrough-c-step-7-estate-verification-sql-packs---include-estate-tests)
5. [CLI, REST & MCP Command Reference](#5-cli-rest--mcp-command-reference)
6. [Troubleshooting Conformance & Epoch Errors](#6-troubleshooting-conformance--epoch-errors)

---

## 1. How Federation Works (Registry + Copy-on-Pin Mounts)

```mermaid
flowchart LR
    CORE["Core Owner Project<br/>(Hub DDL + WitnessVectors + vw_port_*)"] -->|"registry propose"| REG["Git Registry (--registry-path)<br/>hubs/*.json · crosswalks/*.json · domains/*.json"]
    REG -->|"registry snapshot"| FEEDER["Feeder Domain Project<br/>(HUB_FEEDER -> hub_*__feeder_*)"]
    CORE -->|"PublishedDomainContract JSON / .opendv.zip"| MOUNT["Consumer Zone-3 Project<br/>(opendv project mount add)"]
    MOUNT -->|"EXTERNAL_READ_ONLY + vw_port_*"| STEP7["Stage 4 (Step 7)<br/>11 Targets + Estate Verification SQL"]
```

- **One-File-Per-Contract Git Registry:** Every contract lives in its own canonical JCS JSON file (`hubs/hub_<name>.json`, `crosswalks/sal_<name>.json`, `domains/<project_id>.json`) with its own `contract_epoch: int`. Disjoint domain PRs never edit a shared manifest file.
- **Stage-2 Matching & Pattern-Family Holds:** When a registry snapshot is pinned (`opendv registry snapshot`), Stage 2 ranks top-5 Enterprise Hub candidates (`0.45 * bm25 + 0.35 * fibo + 0.20 * shape`) and groups ambiguous `< 0.85` or homonym bindings into plain-English Pattern-Family cards (*Conform Staging Key*, *Bridge via ID Crosswalk*, *Distinct Domain Concept*). Unmerged candidates seal locally under `TIER_3_LOCAL_SCOPED` and reconcile additively later via `sal_*`.
- **Copy-on-Pin Mounts (`EXTERNAL_READ_ONLY` vs. `HUB_FEEDER`):** Downstream projects never read sibling `project.sqlite` files. Instead, `opendv project mount add` copies a verified `PublishedDomainContract` snapshot into consumer `project.sqlite` (`core.mounted_contract`) and binds cross-domain rules to `vw_port_<domain>_<entity>` views.

---

## 2. Walkthrough A: Initialize, Propose & Verify a Git Conformance Registry

All `--registry-path` directories must reside inside `OPENDV_WORKSPACE_ROOTS` (symlink-free, loopback-only over REST).

```bash
# 1. Initialize the one-file-per-contract directory layout (hubs/, crosswalks/, domains/)
uv run opendv --json registry init --registry-path ./enterprise_registry

# 2. Propose contracts locally from a sealed/verified Core owner project (writes JCS JSON; never auto-pushes Git)
uv run opendv --json registry propose \
  --registry-path ./enterprise_registry \
  --project equities_core \
  --hub hub_instrument \
  --target-schema-hint vault_core

# 3. Verify canonical JCS schemas, ownership boundaries, and DuckDB Algorithm A.5 Witness Vectors
uv run opendv --json registry verify --registry-path ./enterprise_registry
uv run opendv --json registry status --registry-path ./enterprise_registry
uv run opendv --json registry list --registry-path ./enterprise_registry

# 4. Pin the verified conformance pack snapshot into a domain project before ontology/vault build
uv run opendv --json registry snapshot --registry-path ./enterprise_registry --project fixed_income --wave wave-1
```

> **PII Safety (`WitnessVectorSpec`):** Synthetic witness vectors in `hubs/hub_<name>.json` must use synthetic non-production inputs only; any detected PII, secret, or redaction placeholder fails closed with `422 VERIFICATION_GATE_FAILED` (`reason="conformance_contract_violation"`).

---

## 3. Walkthrough B: Mount Upstream Contracts, `HUB_FEEDER` & `vw_port_*` Evolution

### Step 1: Mount as `HUB_FEEDER` or `EXTERNAL_READ_ONLY`

```bash
# Option 1: Mount an upstream domain from an exported .opendv.zip bundle (Zone-3 consumer)
uv run opendv --json project mount add \
  --project asset_risk_bv \
  --from-bundle ./equities_core.opendv.zip \
  --role EXTERNAL_READ_ONLY

# Option 2: Mount from a standalone PublishedDomainContract JSON file (Feeder loading shared Hub)
uv run opendv --json project mount add \
  --project fixed_income \
  --contract-file ./published_equities_contract.json \
  --entity hub_instrument \
  --role HUB_FEEDER
```

### Step 2: Inspect Scope, Build & Handle Upstream Wave Upgrades

```bash
# Dry-run dirty-table, invalidated Zone-3, shard, and token estimate before building
uv run opendv --json vault build --project asset_risk_bv --explain-scope --registry-path ./enterprise_registry

# Build Zone-3 consumer (Stage 3B Steiner synthesis over mounted_contracts)
uv run opendv --json vault build --project asset_risk_bv --policy balanced --wait

# Check for newer upstream waves (UPSTREAM_WAVE_AVAILABLE) and diff breaking vs. additive changes
uv run opendv --json project mount list --project asset_risk_bv --registry-path ./enterprise_registry
uv run opendv --json project mount diff --project asset_risk_bv --from-bundle ./equities_core_w2.opendv.zip

# Upgrade pinned mount cleanly when upstream added sat_*_ext_v2 or incremented contract_epoch
uv run opendv --json project mount upgrade --project asset_risk_bv --from-bundle ./equities_core_w2.opendv.zip
```

- **Additive Upstream Evolution:** When an upstream domain splits or adds attributes into `sat_*_ext_vN`, its `vw_port_<domain>_<entity>` view coalesces across `sat_*` and `sat_*_ext_vN` so downstream `bv_sat_*` and `information_mart` queries continue passing without breaking.
- **Breaking Evolution:** Removing an exposed `vw_port_*` column, incompatible `EVO-05` type shifts, or changing Hub grain/BKCC fails closed (`409 REVISION_CONFLICT`, `reason="mounted_epoch_superseded"`) until the consumer reviews `mount diff` and upgrades.

---

## 4. Walkthrough C: Step-7 Estate Verification SQL Packs (`--include-estate-tests`)

Generate deterministic `SELECT`-only aggregate cross-domain orphan-FK, grain uniqueness, and prefix-bucketed hash-collision checks (`verification/estate_verification_pack.sql` across all targets, plus `dbt` `verification/estate_schema_tests.yml` data tests when `--target dbt` — distinct from `models/mounted_upstream/schema.yml`):

```bash
# Compile target artifacts including estate verification SQL & dbt tests
uv run opendv --json storage compile \
  --project asset_risk_bv \
  --target snowflake \
  --include-estate-tests \
  --high-water-mark 2026-01-01T00:00:00Z \
  --prefix-len 8

# Local read-only audit execution on duckdb_local (must migrate/materialize duckdb_local first)
uv run opendv --json storage migrate --project asset_risk_bv --target duckdb_local
uv run opendv --json storage estate-tests \
  --project asset_risk_bv \
  --target duckdb_local \
  --execute-estate-tests
```

> **Current Execution Scope (`_storage_compile.py`):** `--execute-estate-tests` executes read-only verification SQL locally against `duckdb_local` only and records `proof_scope = "ESTATE_WAREHOUSE_PUSHDOWN"` (denoting Step-7 estate SQL pack execution against the compiled SQL target, alongside `estate_sql_pack_sha256`). Remote warehouse targets such as `databricks_uc`, `snowflake`, and `bigquery` are **emit-only** (`--include-estate-tests` emits cost-fenced `SELECT`-only SQL — plus `verification/estate_schema_tests.yml` for `--target dbt` — for execution in your warehouse CI runner).

---

## 5. CLI, REST & MCP Command Reference

| Capability | Unified CLI (`opendv`) | REST Endpoint (`/api/v1/...`) | Stdio MCP Tool (`--profile project\|all`) |
| :--- | :--- | :--- | :--- |
| **Registry Init / Status / Verify** | `registry {init, status, verify}` | `POST /conformance/registry/init`, `GET .../status`, `POST .../verify` | `registry_init` *(agent+)*, `registry_status`, `registry_verify` |
| **Registry List / Publish / Propose / Diff** | `registry {list, publish, propose, diff}` | `GET /conformance/registry/list`, `POST .../{publish,propose,diff}` | `registry_propose` *(agent+)* |
| **Registry Snapshot** | `registry snapshot --registry-path --project` | `POST /projects/{id}/conformance/snapshot` | — |
| **Mount Lifecycle** | `project mount {add, list, upgrade, diff}` | `POST /projects/{id}/mounts/add`, `GET .../mounts`, `POST .../mounts/upgrade`, `GET .../mounts/diff` | `project_mount_list`, `project_mount_diff`, `project_mount_add` *(agent+)*, `project_mount_upgrade` *(agent+)* |
| **Dry-Run Scope** | `vault build --explain-scope` | `POST /projects/{id}/vault/explain-scope` | `vault_explain_scope` |
| **Estate SQL Tests** | `storage {compile, migrate, estate-tests}` | `POST /projects/{id}/storage/{compile,migrate,estate-tests}` | `storage_compile`, `storage_migrate` |

---

## 6. Troubleshooting Conformance & Epoch Errors

| Rule / `ErrorCode` | HTTP / Exit | Root Cause | How To Fix |
| :--- | :---: | :--- | :--- |
| **`DV-CONF-001` (`VERIFICATION_GATE_FAILED`)** | `422` / `2` | Hub grain, `BKCC`, or key types diverge from the shared `LockedHubGrainSpec`. | Conform staging key columns/order to the contract, or keep locally scoped (`TIER_3_LOCAL_SCOPED`). |
| **`DV-CONF-002` (`VERIFICATION_GATE_FAILED`)** | `422` / `2` | Unmerged shared-concept Hub uses `TIER_1_GLOBAL_STANDARD` or `TIER_2_ENTERPRISE_SOR`. | Switch unmerged Hub to `TIER_3_LOCAL_SCOPED` and reconcile via `sal_*`, or conform to the enterprise Hub. |
| **`DV-CONF-003` (`VERIFICATION_GATE_FAILED`)** | `422` / `2` | Consumer directly mounts/references an upstream raw `sat_*` / `mas_*` / `esat_*`. | Expose and bind to a typed `vw_port_<domain>_<entity>` Logical Port view instead. |
| **`DV-CONF-004` / `MOUNTED_EPOCH_SUPERSEDED`** | `409 REVISION_CONFLICT` / `4` | Upstream removed an exposed `vw_port_*` field, shifted type non-additively (`EVO-05`), or mutated grain. | Run `project mount diff` and `project mount upgrade` with the updated upstream snapshot. |
| **`LOOPBACK_ORIGIN_FORBIDDEN`** | `403` / `2` | Remote HTTP client tried passing `--registry-path`, `--contract-file`, `--from-bundle`, or `--execute-estate-tests`. | Run conformance filesystem/local execution commands on `127.0.0.1` loopback or via CLI. |
| **`estate_execution_emit_only`** | `400 SYNTAX_INVALID_ARGUMENT` / `2` | `--execute-estate-tests` passed with `--target` other than `duckdb_local`. | Omit `--execute-estate-tests` to emit SQL/dbt tests for remote targets, or target `duckdb_local`. |
