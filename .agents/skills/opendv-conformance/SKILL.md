---
name: opendv-conformance
description: >-
  Enterprise Data Vault 2.0 Conformance Federation & 100k-table scaling workflows:
  manage conflict-free one-file-per-contract Git Conformance Packs (opendv registry),
  vendor copy-on-pin mounted_contracts (opendv project mount) and vw_port_* Logical
  Port views, choose HUB_FEEDER vs EXTERNAL_READ_ONLY vs TIER_3_LOCAL_SCOPED -> sal_*,
  preview delta wave cost via vault build --explain-scope, emit/run cost-fenced Step-7
  Estate Verification SQL packs, and invoke the 9 conformance stdio MCP tools.
---

# Open-DV Enterprise Conformance & Federation Skill (`opendv registry` / `project mount`)

Use this skill to coordinate shared Data Vault 2.0 Hubs, Same-As crosswalks (`sal_*`), and backward-compatible Logical Port views (`vw_port_*`) across independent domain projects (`100,000+` tables) without a central SaaS server or LLM-authored SQL (`OBJ-01`).

> **CLI Flag Contract:** `--json` is a global flag placed before command groups (`uv run opendv --json registry ...`, `uv run opendv --json project mount ...`). Every `--registry-path` must stay inside `OPENDV_WORKSPACE_ROOTS`, and every `WitnessVectorSpec` must contain **synthetic, PII-free** values only.

---

## Step 1: Quick Reference — CLI, MCP & Gates

| Capability | Unified CLI (`opendv`) | Stdio MCP (`--profile project\|all`) | Capability Tier |
| :--- | :--- | :--- | :--- |
| **Registry Init / Status / Verify** | `registry {init, status, verify} --registry-path <dir>` | `registry_init`, `registry_status`, `registry_verify` | `init`: `agent_stage+` · others: `read_only+` |
| **Registry List / Publish / Propose / Diff** | `registry {list, publish, propose} --registry-path <dir>`, `registry diff --old <a.json> --new <b.json>` | `registry_propose` | `agent_stage+` |
| **Registry Snapshot** | `registry snapshot --registry-path <dir> --project <id>` | — | CLI / REST |
| **Mount Lifecycle** | `project mount {add, list, upgrade, diff} --project <id>` | `project_mount_add`, `project_mount_list`, `project_mount_upgrade`, `project_mount_diff` | `list`/`diff`: `read_only+` · `add`/`upgrade`: `agent_stage+` |
| **Delta Scope Preview** | `vault build --project <id> --explain-scope` | `vault_explain_scope` | `read_only+` |
| **Full Rebuild Override** | `vault build --project <id> --full-rebuild` | `vault_build` (`full_rebuild=True`) | `agent_stage+` |
| **Estate SQL Packs** | `storage {compile, migrate} --include-estate-tests`, `storage estate-tests [--execute-estate-tests]` | `storage_compile`, `storage_migrate` | `agent_stage+` |

### Conformance Symbolic Gates (`DV-CONF-001..004`)

| Rule ID | Gate | Failure Mode & HTTP / Reason |
| :--- | :---: | :--- |
| **`DV-CONF-001`** | `V5` | Hub `LockedHubGrainSpec` / `BKCC` / canonical BK type mismatch against an active `EnterpriseHubContractSpec` (`422 VERIFICATION_GATE_FAILED`, `reason="conformance_contract_violation"`). |
| **`DV-CONF-002`** | `V1` | Unmerged shared Hub candidate claims `TIER_1_GLOBAL_STANDARD` or `TIER_2_ENTERPRISE_SOR` instead of `TIER_3_LOCAL_SCOPED` (`422 VERIFICATION_GATE_FAILED`). |
| **`DV-CONF-003`** | `V1` | Cross-project `BusinessRuleSatSpec` or `MartViewSpec` mounts raw `sat_*`/`mas_*`/`esat_*` tables directly instead of typed `vw_port_*` views (`422 VERIFICATION_GATE_FAILED`). |
| **`DV-CONF-004`** | `V5` | Breaking `vw_port_*` column removal, incompatible `EVO-05` type shift, or `contract_epoch` regression (`409 REVISION_CONFLICT`, `reason="mounted_epoch_superseded"`). |

---

## Step 2: Walkthrough A — Conflict-Free Git Conformance Pack (`opendv registry`)

Contracts live as individual canonical RFC 8785 JCS files (`hubs/hub_<name>.json`, `crosswalks/sal_<name>.json`, `domains/<project_id>.json`) with per-contract `contract_epoch` and **zero developer-edited shared `manifest.json`**, so disjoint domain PRs never collide on merge:

```bash
# 1. Initialize and verify a local Git conformance registry (inside OPENDV_WORKSPACE_ROOTS)
uv run opendv --json registry init --registry-path ./conformance_repo
uv run opendv --json registry status --registry-path ./conformance_repo
uv run opendv --json registry verify --registry-path ./conformance_repo

# 2. Propose a Hub or Crosswalk contract from a sealed project (writes local JSON; no auto-push)
uv run opendv --json registry propose --registry-path ./conformance_repo --project equities --hub hub_instrument
uv run opendv --json registry diff --old ./conformance_repo/hubs/hub_instrument_v1.json --new ./conformance_repo/hubs/hub_instrument.json
```

- **PII-Free Witness Vectors:** Every shared Hub contract carries `3–5` synthetic `WitnessVectorSpec` tuples proving bit-exact cross-domain `Algorithm A.5` hash-join compatibility offline in `:memory:` DuckDB (`_witness_prover.py`) with zero production rows in Git.

---

## Step 3: Walkthrough B — Copy-on-Pin Mounting (`opendv project mount`)

Downstream domains and Zone-3 Business Vault projects vendor immutable upstream `PublishedDomainContract` snapshots (`core.mounted_contract`) directly into their own `project.sqlite` — **never** reading a sibling project's SQLite file:

```bash
# 1. Mount an upstream contract as HUB_FEEDER (emits idempotent feeder loads, zero duplicate CREATE TABLE hub_*)
#    or EXTERNAL_READ_ONLY (zero Hub DDL/DML; binds via vw_port_* views)
uv run opendv --json project mount add \
  --project asset_risk_bv \
  --contract-file ./equities_contract.json \
  --role EXTERNAL_READ_ONLY

# 2. Inspect active mounts, check upstream evolution drift, and upgrade when ready
uv run opendv --json project mount list --project asset_risk_bv
uv run opendv --json project mount diff --project asset_risk_bv
uv run opendv --json project mount upgrade --project asset_risk_bv --entity hub_instrument
```

- **Offline Reconciliation (`TIER_3_LOCAL_SCOPED -> sal_*`):** Domains working offline can seal locally under `TIER_3_LOCAL_SCOPED` (`hub_<domain>_<concept>`) and reconcile additively later via a `sal_*` crosswalk (`INV-04`, zero Raw Vault re-hashing).
- **Additive vs. Breaking Evolution:** Upstream `sat_*_ext_vN` splits stay non-breaking because `vw_port_<domain>_<entity>` coalesces across `sat_*` and `sat_*_ext_vN`; breaking column removals or incompatible `EVO-05` type shifts fail closed with `409 REVISION_CONFLICT` (`DV-CONF-004`).

---

## Step 4: Walkthrough C — Delta Scope Previews & Step-7 Estate SQL Packs

```bash
# 1. Preview Wave-2 dirty-cone impact before spending LLM budget
uv run opendv --json vault build --project equities --explain-scope

# 2. Compile cost-fenced SELECT-only Step-7 Estate Verification SQL (plus dbt verification/estate_schema_tests.yml when --target dbt)
uv run opendv --json storage compile \
  --project asset_risk_bv \
  --target dbt \
  --include-estate-tests \
  --high-water-mark 2026-01-01T00:00:00Z \
  --prefix-len 8

# 3. Execute read-only estate SQL locally against duckdb_local (remote cloud targets are emit-only)
uv run opendv --json storage migrate --project asset_risk_bv --target duckdb_local
uv run opendv --json storage estate-tests --project asset_risk_bv --target duckdb_local --execute-estate-tests
```

- **Current Execution Scope:** `--execute-estate-tests` runs locally against `duckdb_local` only (recording `proof_scope = "ESTATE_WAREHOUSE_PUSHDOWN"` and `estate_sql_pack_sha256`). Remote cloud targets (`databricks_uc`, `snowflake`, `bigquery`, etc.) emit cost-fenced `SELECT`-only SQL (and `verification/estate_schema_tests.yml` for `--target dbt`) for execution in your warehouse CI runner.

---

## Guardrails & Troubleshooting

- **`OPENDV_WORKSPACE_ROOTS` path traversal:** Rejects `--registry-path` / `--contract-file` outside trusted workspace roots (`403` / `422`). Register roots via `opendv settings trust-workspace --path <dir>`.
- **`LOOPBACK_ORIGIN_FORBIDDEN`:** Conformance and estate-execution routes accept loopback origins only (`127.0.0.1`).
- **`legacy_sqlite_schema_reset_required` (`500`):** Pre-`2.4.0` dev `project.sqlite` files missing Merkle `entity_blobs` fail closed on open; reset or re-import into a fresh workspace.
- **No Raw PII in Contracts:** `WitnessVectorSpec` rejects any value triggering `detect_pii_in_value()` or `REDACTED_LEAK_RE` (`DV-CONF-001` / `conformance_contract_violation`).

---

## How to Present Results to the User

- **Verdict first, plain English default:** Open with `Ready`, `Needs Your Decision`, or `Blocked — Fix Required` plus shared-entity drift status (`strict` vs. `advisory`); explain contract violations in plain English with `DV-CONF-*` IDs in parentheses unless the user speaks DV2 shorthand.
- **Cap tables:** Show 5–8 shared entities, mounted contracts, or delta-scope items at a time (`+N more` to expand).
- **Close with Next Steps:** End with 1–3 numbered options (marking one **(Recommended)**), e.g., upgrade a contract pin, preview `--explain-scope`, or switch to `opendv-copilot` for guided end-to-end runs.

---

## Related Documentation
- [Enterprise 100k-Table Scaling Spec](../../../docs/designs/enterprise-100k-table-scaling.md)
- [Conformance Component README](../../../docs/components/conformance/README.md)
- [Conformance User Guide](../../../docs/components/conformance/user-guide.md)
- [Conformance Contributor Guide](../../../docs/components/conformance/contributor-guide.md)
