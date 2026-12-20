# Open-DV Modeling Engine User Guide (`opendv.modeling`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture & Governance Design:** [`dv2-modeling-engine-and-governance.md`](../../designs/dv2-modeling-engine-and-governance.md) · **External Agent Skill:** [`.agents/skills/opendv-modeling/SKILL.md`](../../../.agents/skills/opendv-modeling/SKILL.md) · **Full CLI Reference:** [`16-cli-reference.md`](../../16-cli-reference.md)

The **Modeling Engine** turns profiled tables (CSV, Parquet, SQLite, DuckDB, XLSX, Databricks UC) plus an optional ontology and business preferences into a **verified Data Vault 2.0 schema (`CertifiedVaultIR`)** and an **additive evolution lock (`EvolutionLockSpec`)**—without ever letting an LLM author raw SQL.

After certification in Stage 3 (`Vault Model & Proof` / Step 6), Stage 4 (`Compile & Export` / Step 7, `opendv storage compile` / `export`) compiles that IR deterministically across **5 Zones (`Z0`–`Z4`)** and **11 targets** (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`).

---

## Table of Contents

1. [How Modeling Works & The 5 Zones (`Z0`–`Z4`)](#1-how-modeling-works--the-5-zones-z0z4)
2. [Choosing Your Mode (Mode 1 vs. Mode 2)](#2-choosing-your-mode-mode-1-vs-mode-2)
3. [Walkthrough A: Managed Project Modeling (`vault build` + Holds + Horizon + Seal)](#3-walkthrough-a-managed-project-modeling-vault-build--holds--horizon--seal)
4. [Walkthrough B: Stateless External-Agent Mode (`opendv model`)](#4-walkthrough-b-stateless-external-agent-mode-opendv-model)
5. [Policies, `ModelingPreferences` & Business Hints](#5-policies-modelingpreferences--business-hints)
6. [Querying Excluded `mas_*` & `sat_*_pii` Satellites](#6-querying-excluded-mas_-and-sat_pii-satellites)
7. [Troubleshooting Common Verification & Modeling Rules](#7-troubleshooting-common-verification--modeling-rules)

---

## 1. How Modeling Works & The 5 Zones (`Z0`–`Z4`)

```mermaid
flowchart LR
    PROF["Profiled Tables + Ontology<br/>(PII-tokenized rows + PK/FK overlaps)"] --> MODE{"Choose Mode"}
    MODE -->|"Mode 1: External Agent / CI<br/>opendv model verify"| VER["Deterministic Rewrite (L1)<br/>+ Gates V1-V6b + Micro-Batched DuckDB"]
    MODE -->|"Mode 2: Autonomous Engine<br/>opendv vault build / model run"| CEGAR["Two-Phase Stage 3 (3A Z2 Shards + Delta Overlay -> 3B Steiner Z3)<br/>+ Prefix Cache + Micro-Batched V6 + Parallel V7/V8"]
    VER -->|"exit 0: CERTIFIED_FAST"| IR["CertifiedVaultIR + EvolutionLockSpec<br/>(5 Zones Z0-Z4)"]
    CEGAR -->|"exit 0: CERTIFIED"| IR
    IR --> STEP7["Stage 4 (Step 7): opendv storage compile | export<br/>(11 SQL / dbt / Iceberg / Parquet Targets)"]
```

Every `CertifiedVaultIR` separates physical artifacts into **5 Data Vault 2.0 Zones (`Z0`–`Z4`)**:

| Zone | Physical / View Prefix | Purpose |
| :---: | :--- | :--- |
| **`Z0` (`bronze`)** | Raw sources + `ref_*` | Immutable landed raw data plus static code/lookup reference tables (`ref_*`). |
| **`Z1` (`staging`)** | `stg_*` | Transient views computing length-prefixed SHA-256 `hk_*`, `LINK_HK`, alphabetical `hash_diff`, and declarative `LateralUnnestSpec` / `StructuredExtractSpec` flattening (`StructType`). |
| **`Z2` (`raw_vault`)** | `hub_*`, `lnk_*`, `t_lnk_*`, `hal_*`, `sat_*`, `mas_*`, `esat_*`, `sat_*_pii`, `sat_*_ext_vN` | Strictly append-only Raw Vault: key-only Hubs (`INV-05`), mutable/hierarchical/transactional Links, Single/Multi-Active/Effectivity/PII Satellites, and additive Wave-2+ extensions. |
| **`Z3` (`business_vault`)** | `sal_*`, `esat_sal_*`, `vw_<esat>_intervals`, `pit_*`, `pit_lnk_*`, `brg_*`, `bv_sat_*` | Crosswalk Same-As Links (`sal_*`), closed effectivity intervals, Hub/Link Point-In-Time snapshots (`pit_*`, `pit_lnk_*`), multi-hop & cycle-safe recursive `hal_*` BOM Bridges (`brg_*`), and declarative `BusinessRuleSatSpec` (`bv_sat_*`) guarded by `EVAL-AST-01`. |
| **`Z4` (`information_mart`)** | `vw_<hub>_current` | Analytical views joining each Hub with its non-`PII`, non-`MAS` Satellites via ordered `COALESCE` survivorship. |

---

## 2. Choosing Your Mode (Mode 1 vs. Mode 2)

| Need | Use | Internal LLM Keys? | Command |
| :--- | :--- | :---: | :--- |
| **Managed end-to-end project (`Stage 3`)** | Mode 2 Project (`vault`) | Yes | `opendv vault build --project <id>` |
| **Standalone autonomous CEGAR** | Mode 2 Stateless (`model run`) | Yes | `opendv model run --input req.json --profile p.json` |
| **External agent / CI verification** | Mode 1 Stateless (`model verify`) | **0** | `opendv model spec\|profile\|verify` |

### Prerequisites

- **Mode 1:** Run `uv sync && uv run opendv --json doctor` (no LLM API keys needed).
- **Mode 2:** Configure your harness and API key:

```bash
uv run opendv settings set --harness-provider claude-cli
uv run opendv secrets set ANTHROPIC_API_KEY --prompt
```

---

## 3. Walkthrough A: Managed Project Modeling (`vault build` + Holds + Horizon + Seal)

Inside a workspace managed by `opendv.project`:

```bash
# 1. Set ModelingPreferences, domain hints, and real-row proving sample count
uv run opendv --json project settings set \
  --project am_demo \
  --pref multi_source_hub_strategy=unified_canonical_when_same_arity \
  --pref esat_on_mutable_links=auto_when_turnover_known \
  --hints-text "ERP overrides CRM for legal_name and credit_tier. Include a 2-hop bridge from trades -> accounts -> funds." \
  --proving-sample-rows 200 \
  --real-row-proving

# 2. (Optional) Record a Wave-1 pre-certification waiver before building
uv run opendv --json vault waive \
  --project am_demo \
  --rule DV-AP-003 \
  --entity hub_legacy_item \
  --rationale "Upstream legacy feed exposes only integer surrogate key with no natural business key."

# 3. Preview delta vs. full-rebuild scope, then run autonomous CEGAR modeling (`balanced` policy)
uv run opendv --json vault build --project am_demo --explain-scope
uv run opendv --json vault build --project am_demo --policy balanced --wait
# To bypass Wave-N delta overlay and recompute all shards from scratch: --full-rebuild

# 4. If status == HOLD_CHECKPOINTED (exit 5), inspect open questions & answer
uv run opendv --json vault status --project am_demo --holds-only
uv run opendv --json vault hold \
  --project am_demo \
  --run <run_id> \
  --answers-json '{"Q-P1-customer-9837d9fb": "erp takes priority over crm"}' \
  --wait

# 5. If paused at V8 Horizon Critic (S6-06), accept, steer, or revert cleanly
uv run opendv --json vault horizon \
  --project am_demo \
  --run <run_id> \
  --action steer \
  --notes "Split settlement allocations into mas_trade_settlement_leg with leg_seq CDK." \
  --added-fields allocation_leg_seq,settled_amt
# Or undo steer: uv run opendv --json vault horizon --project am_demo --run <run_id> --action revert

# 6. Persist durable Steward modeling decisions (core.modeling_decision, Decisions tab)
uv run opendv --json vault decisions list --project am_demo
uv run opendv --json vault decisions create --project am_demo --title "Keep natural CUSIP BK" --direction "Key hub_security strictly on CUSIP with TIER_1_GLOBAL_STANDARD"

# 7. Verify, seal the wave, and export Stage-4 (Step-7) DDL
uv run opendv --json vault verify --project am_demo
uv run opendv --json project wave seal --project am_demo
uv run opendv storage export --project am_demo --target duckdb_local --out ./out_ddl
```

- **Stage 3 Live Visibility, Draft Preview & Decisions:** Managed runs emit unthrottled milestone `STAGE_UPDATE` telemetry alongside coalesced shard progress (`ModelingProgressPayload` over `/events`), store compact `ir_sha256` draft previews in `.runtime/runtime.sqlite` (`run_draft_previews`, `GET /api/v1/projects/{id}/runs/{rid}/preview` during `RUNNING`), cache completed Stage-3A shards in `shard_synthesis_cache`, pause via generalized interrupts (`interrupt_id`, `resume_payload`), and replay entity-prioritized `core.modeling_decision` directives (`opendv vault decisions {list,create,revise,revoke}`) into subsequent runs with stale-certification rebuild cues in the Decisions tab.
- **Two-Phase Stage 3 (`Stage 3A -> Stage 3B`) & Delta Overlay:** Wide catalogs (`> 40` tables / `> 150` cols) run `Stage 3A` 1-hop Raw Vault shards behind runner semaphores (`<= 12` SDK / `<= 3` CLI + `HTTP 429` backoff) with static leading-prefix prompt caching, run `L1` codemods on dirty Wave-`N+1` slices spliced over clean prior entities via `overlay_delta_onto_prior_ir()` (`DeltaSynthesisPlan`), and trigger `Stage 3B` (`K=3` Steiner subgraphs `<= 40` entities over `Z2EntitySkeleton`) only when `mounted_contracts`, `CompetencyQuestionSpec`s, or Zone-3 rules/PITs/Bridges exist.

---

## 4. Walkthrough B: Stateless External-Agent Mode (`opendv model`)

External coding agents (see [`.agents/skills/opendv-modeling/SKILL.md`](../../../.agents/skills/opendv-modeling/SKILL.md)) author `DraftVaultIR` JSON themselves and use Open-DV deterministically as a compiler/prover:

### Step 1: Inspect Live Contract Schemas, Rules & Bundled Agent Skills

```bash
uv run opendv --json model spec --part all
uv run opendv --json model spec --part skill
uv run opendv skills list
uv run opendv skills export --target agents --dir .agents/skills
```

### Step 2: Profile Sources & Interview Questions (`P1`–`P4`)

Save a source manifest `manifest.json` (or pass repeatable `--source kind:uri`):

```json
{
  "sources": [
    {"source_id": "erp", "kind": "csv", "uri": "tests/fixtures/business_vault_hints/erp_customers.csv"},
    {"source_id": "crm", "kind": "csv", "uri": "tests/fixtures/business_vault_hints/crm_customers.csv"}
  ]
}
```

```bash
uv run opendv --json model profile \
  --sources-file tests/fixtures/business_vault_hints/manifest.json \
  --sample-rows 200 \
  --max-questions 3 \
  --questions-offset 0 \
  --out profile_bundle.json
```

`profile_bundle.json` automatically HMAC-tokenizes PII values (`<PII:16hex>`), computes single & composite (`arity 2..4`) PK/FK overlaps, sets `table_sample_flags`, and surfaces prioritized `P1–P4` architecture questions (survivorship, multi-hop bridges, mutable/transactional links, low-cardinality lookups).

Supported adapters: `csv`, `parquet`, `sqlite`, `duckdb`, `xlsx`, and `databricks_uc` (with `options` + `secret_refs`, never inline tokens).

### Step 3: Author `req.json` & `draft.json`, then Verify (`V1`–`V6b` + DuckDB Proving)

Minimal `req.json` (`VerifyDraftRequest`):

```json
{
  "policy": "balanced",
  "modeling_preferences": {
    "multi_source_hub_strategy": "unified_canonical_when_same_arity",
    "low_cardinality_strategy": "auto_ref_table",
    "link_cardinality_strategy": "allow_transactional_links",
    "esat_on_mutable_links": "auto_when_turnover_known",
    "surrogate_key_strategy": "reject_when_natural_exists"
  }
}
```

Minimal `draft.json` (`DraftVaultIR` fragment — remember Hubs keep `"attributes": []` per `INV-05`, PII lives in `sat_kind: "PII"`, and every column appears in `column_triage`):

```json
{
  "ir_version": "2.0",
  "project_id": "stateless",
  "ontology_version": "1.0.0",
  "wave_number": 1,
  "hubs": [
    {
      "hub_name": "hub_customer",
      "key_tier": "TIER_2_ENTERPRISE_SOR",
      "business_keys": [
        {
          "table_id": "src_1_erp_customers:erp_customers",
          "col_name": "cust_id",
          "source_id": "src_1_erp_customers",
          "key_tier": "TIER_2_ENTERPRISE_SOR",
          "bkcc_value": "ENTERPRISE",
          "canonical_col_name": "cust_id"
        }
      ],
      "source_bindings": [
        {
          "source_id": "src_1_erp_customers",
          "table_id": "src_1_erp_customers:erp_customers",
          "col_mappings": {
            "cust_id": "cust_id"
          }
        }
      ],
      "attributes": [],
      "survivorship_priority": ["src_1_erp_customers"]
    }
  ],
  "links": [],
  "satellites": [
    {
      "sat_name": "sat_customer_erp",
      "sat_kind": "STANDARD",
      "parent_name": "hub_customer",
      "source_bindings": [
        {
          "source_id": "src_1_erp_customers",
          "table_id": "src_1_erp_customers:erp_customers",
          "col_mappings": {
            "legal_name": "legal_name"
          }
        }
      ],
      "attributes": [
        {
          "name": "legal_name",
          "logical_type": "UTF8_STRING",
          "nullable": false,
          "is_pii": false
        }
      ]
    },
    {
      "sat_name": "sat_customer_erp_pii",
      "sat_kind": "PII",
      "parent_name": "hub_customer",
      "source_bindings": [
        {
          "source_id": "src_1_erp_customers",
          "table_id": "src_1_erp_customers:erp_customers",
          "col_mappings": {
            "email": "email"
          }
        }
      ],
      "attributes": [
        {
          "name": "email",
          "logical_type": "UTF8_STRING",
          "nullable": true,
          "is_pii": true,
          "classification_tag": "EMAIL"
        }
      ]
    }
  ],
  "bridges": [],
  "column_triage": [
    {
      "table_id": "src_1_erp_customers:erp_customers",
      "col_name": "cust_id",
      "disposition": "MODELED",
      "target_ref": "hub_customer"
    },
    {
      "table_id": "src_1_erp_customers:erp_customers",
      "col_name": "legal_name",
      "disposition": "MODELED",
      "target_ref": "sat_customer_erp"
    },
    {
      "table_id": "src_1_erp_customers:erp_customers",
      "col_name": "email",
      "disposition": "MODELED",
      "target_ref": "sat_customer_erp_pii"
    }
  ]
}
```

Run fast schema dry-run or full DuckDB real-row verification:

```bash
uv run opendv --json model verify --input req.json --draft-ir draft.json --profile profile_bundle.json --dry-run
uv run opendv --json model verify --input req.json --draft-ir draft.json --profile profile_bundle.json --out verify_result.json
```

If any check fails (`exit 5`), `remediation_hints[]` tells you the exact `gate`, `rule_id`, `entity_name`, `suggested_fix`, and whether it is `waivable`.

### Step 4: Python API Example (`verify_draft_vault`)

```python
from pathlib import Path
from opendv.modeling import VerifyDraftRequest, verify_draft_vault
from opendv.models import DraftVaultIR, GraphAOntology, ModelingPreferences
from opendv.service.workflows.modeling_stateless import profile_sources_stateless
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter

def run_mode1_example(manifest_path: Path, draft: DraftVaultIR, ontology: GraphAOntology):
    bundle = profile_sources_stateless(sources_file=manifest_path, max_questions=3)
    req = VerifyDraftRequest(
        draft_ir=draft,
        profiles=bundle.profiles,
        ontology=ontology,
        policy="balanced",
        modeling_preferences=ModelingPreferences(low_cardinality_strategy="keep_in_satellite"),
        source_rows_by_table=bundle.source_rows_by_table,
        table_sample_flags=bundle.table_sample_flags,
    )
    return verify_draft_vault(req, prover=DuckDbProverAdapter())
```

---

## 5. Policies, `ModelingPreferences` & Business Hints

### 5.1 `CegarPolicy` Presets

| Policy | `K_max` Retries | Gate `V7` | Gate `V8` Horizon | Blocking `V6b` Rules | Allows Waivers / Disables? | Terminal Status |
| :--- | :---: | :---: | :---: | :--- | :---: | :--- |
| **`symbolic_only`** | `0` | Off | Off | Advisory only | Yes | `CERTIFIED_FAST` |
| **`fast`** | `2` | Off | On demand | Advisory only | Yes | `CERTIFIED_FAST` |
| **`balanced`** *(default)* | `4` | Floor `90` (`FRONTIER_CRITIC`) | `auto` | `DV-AP-001`, `003`, `009`, `010`, `011` | Yes | `CERTIFIED` |
| **`strict`** | `6` | Floor `95` (locked) | `auto` | All `18` (`ONT-AP-001..006`, `DV-AP-001..012`) | `disabled_v6b_blocks` forbidden | `CERTIFIED` |

### 5.2 Tier-1 `ModelingPreferences` Switches

| Field | Options (Default First) | Effect |
| :--- | :--- | :--- |
| **`multi_source_hub_strategy`** | `unified_canonical_when_same_arity` \| `companion_hub_with_sal` | Merge compatible multi-source BKs into one Hub or keep companion Hubs linked by `sal_*`. |
| **`low_cardinality_strategy`** | `auto_ref_table` \| `keep_in_satellite` | Extract static `<= 20`-distinct columns into `Z0` `ref_*` tables or keep in Satellites. |
| **`link_cardinality_strategy`** | `prefer_standard_or_mas` \| `allow_transactional_links` | Prefer mutable `lnk_*` or permit immutable `t_lnk_*` transaction links. |
| **`esat_on_mutable_links`** | `auto_when_turnover_known` \| `always_on_driving_hub` \| `off` | Attach append-only `Z2` `esat_*` + `Z3` `vw_<esat>_intervals` on mutable Links. |
| **`surrogate_key_strategy`** | `reject_when_natural_exists` \| `allow_with_bkcc_note` | Require natural business keys when available (`>= 0.99`). |
| **`disabled_v6b_blocks`** | list of `ONT-AP-*` / `DV-AP-*` IDs (`[]`) | Downgrade listed `V6b` rules under `balanced` (forbidden under `strict`). |
| **`clarify_mode`** | `auto` \| `ask_on_ambiguity` | Log survey items automatically (`auto`) or pause at `HOLD_CHECKPOINTED`. |
| **`max_survey_questions`** | `int >= 1` or `null` (`5`) | Max `P1–P4` clarification items per Mode-2 batch. |

### 5.3 Tier-2 Domain Guidance (Mode 2 Only)

In Mode 2 (`model run` / `vault build`), supply plain-English modeling hints (`<= 1,500` tokens) via `project settings set --hints-file` or `business_context_hints`, or customize `.opendv/agents/dv2-modeling-guide.md` (`<= 2,500` tokens, requires `opendv settings trust-workspace`). *Note: Mode 1 `model verify` rejects `business_context_hints` and `guide_markdown`; encode those choices directly in `DraftVaultIR`.*

### 5.4 Forward Ontology Alignment (`Gate V1b`), M-MAD Critics, Hardened `DuckDBProver` & Nested/BV IR

- **Forward Ontology Alignment (`Gate V1b`, `DV-STR-018..023`) & Hardened `V5` Locks (`EVO-03`):**
  When a `GraphAOntology` is supplied, `verifier/_v1b_{ontology_alignment,tier_temporal}.py` validates Graph A -> Graph C fidelity under `gate="V1"`, including non-waivable `DV-STR-021` (`is_pii=True` / `PII_ISOLATION` enforcement), key-authority alignment (`DV-STR-022`), and temporal/user-excluded columns (`DV-STR-023`). Across sealed waves, `models/evolution_lock.py` + `verifier/_v5_lock_specs.py` enforce Hub/Link/Satellite grain and column-type locks, while `Alg A.9a` emits `EVO-03` diagnostics whenever a Wave-N+1 type change is not lossless widening.
- **M-MAD Multi-Critic Panel (`V7` / `V6b` Firewall & `>80`-Entity Partitioning):**
  Mode-2 `Gate V7` evaluates structured `SemanticCriticSubscores` with deterministic floor gating (`MMAD_MIN_AXIS_FLOOR = 70`, `MMAD_PRIVACY_AXIS_FLOOR = 85`, `MMAD_AXIS_HEADLINE_SLACK = 15`), enforces a deterministic `V6b` agent waiver firewall (`_waiver_rubric.py` requiring `>= 30` non-whitespace chars & `>= 4` distinct words referencing grounded facts), anonymizes `cross_provider_critics` payloads (`_mmad_critics.py`), and partitions schemas exceeding `80` core entities into 1-hop Hub clusters (`_critic_partitioner.py`).
- **Hardened Micro-Batched `:memory:` `DuckDBProver` (`_micro_batch.py`, `_digest_ri_prover.py`, `_bitemporal_probes.py`, `_cq_sql_prover.py`, `_metamorphic_probes.py`):**
  - **Micro-Batched Slicing & `ProvingRowStorePort`:** Partitions `> 200`-table catalogs and God-Hub stars into `<= 200`-table `Z1 -> Z2` and rule/CQ-pruned `Z2 -> Z3 -> Z4 + CQ` DuckDB batches (`<= 1 GiB` RAM) with in-memory `SqlAstVerifier` caching and lazy sample loading through `ProvingRowStorePort`.
  - **Pass-1 Seeding & `>5,000`-Row Salted RI:** Seeds cross-keyspace Hubs from `PkContainmentOverlap` edges and verifies referential integrity on truncated `>5,000`-row parent Hubs via salted `target_key_digests` (`_digest_ri_prover.py`).
  - **Retroactive Bitemporal Restatements & Dirty-Bronze Parity:** Probes forward, retroactive late-arrival, and same-`applied_dts` restatements (`DV-DYN-008` true-delta `hash_diff`, `DV-DYN-015` PIT/bitemporal resolution), dirty-Bronze BK canonicalization (`_dirty_probes.py`), and composite `mas_*` `CDK` uniqueness hints.
  - **`CQ2SQL` & Metamorphic Probes (`MR-1..MR-3`):** Executes `CompetencyQuestionSpec` queries against live DuckDB schemas with Cartesian fan-out detection (`_cq_sql_prover.py`) and checks batch/permutation (`MR-1`), idempotent append (`MR-2`), and attribute-order (`MR-3`) invariance (`_metamorphic_probes.py`).
- **Nested/Hierarchical & Business Vault Constructs (All `11` Targets):**
  `VaultSchemaIR` supports `StructType` across all `11` targets, declarative Zone-1 `LateralUnnestSpec` & `StructuredExtractSpec` (`_z1_extract_exprs.py`), Link-PITs (`pit_lnk_*`), cycle-safe bounded recursive `hal_*` BOM Bridges (`_recursive_bridge_dml.py`), and declarative 11-target `BusinessRuleSatSpec` (`_business_sat_compiler.py`) protected by `EVAL-AST-01` Zone-0/Zone-1 bypass checks.

---

## 6. Querying Excluded `mas_*` & `sat_*_pii` Satellites

To protect privacy and preserve 1:1 Hub grain, `information_mart.vw_<hub>_current` (`Z4`) excludes `mas_*` (multi-active `1:N` rows) and `sat_*_pii`. Query them directly while filtering Dual Zero/Ghost sentinels (`0x00..00` and `0xFF..FF`):

```sql
-- Latest multi-active batch per Hub key (mas_*)
WITH ranked_mas AS (
    SELECT m.*, RANK() OVER (PARTITION BY m.hk_customer ORDER BY m.load_dts DESC) AS _batch_rk
    FROM raw_vault.mas_customer_phone AS m
    WHERE m.hk_customer <> REPEAT('0', 64) AND m.hk_customer <> REPEAT('f', 64)
)
SELECT h.customer_id, r.phone_type, r.phone_number, r.load_dts
FROM raw_vault.hub_customer AS h
INNER JOIN ranked_mas AS r ON r.hk_customer = h.hk_customer
WHERE r._batch_rk = 1 AND h.hk_customer <> REPEAT('0', 64) AND h.hk_customer <> REPEAT('f', 64);
```

```sql
-- Authorized PII join (sat_*_pii)
WITH current_pii AS (
    SELECT p.*, ROW_NUMBER() OVER (PARTITION BY p.hk_customer ORDER BY p.load_dts DESC) AS _rn
    FROM raw_vault.sat_customer_erp_pii AS p
    WHERE p.hk_customer <> REPEAT('0', 64) AND p.hk_customer <> REPEAT('f', 64)
)
SELECT v.hk_customer, v.cust_id, v.legal_name, p.email
FROM information_mart.vw_customer_current AS v
LEFT JOIN current_pii AS p ON p.hk_customer = v.hk_customer AND p._rn = 1;
```

---

## 7. Troubleshooting Common Verification & Modeling Rules

| Rule / Error | Cause | How To Fix |
| :--- | :--- | :--- |
| **`INV-05`** | A Hub specifies non-empty `attributes`. | Keep `"attributes": []` on `hub_*` and move columns to a `sat_*` (`STANDARD` or `PII`). |
| **`DV-COL-001`** | Profiled column missing from `column_triage` or omission rationale `< 15` chars. | Classify every `(table_id, col_name)` in `column_triage` (`>= 15`-char rationale if omitted). |
| **`ANTI_SILO_VIOLATION`** | An active source or Hub is disconnected. | Connect all active Hubs/sources with `lnk_*`, `t_lnk_*`, `hal_*`, unified Hubs, or `sal_*`. |
| **`DV-STR-009`** | Satellite attached to an immutable `t_lnk_*` Link. | Move attributes directly onto `t_lnk_*`, re-parent to an owning Hub, or use `link_kind="STANDARD"`. |
| **`DV-STR-012`** | Single Satellite mixes columns from multiple sources/tables. | Split into one Satellite per source feed and order survivorship on the Hub. |
| **`DV-STR-016` / `017`** | Broken `brg_*` bridge hop chain or conflicting types in `survivorship_priority`. | Align `BridgeHopSpec` hops along Links; widen/align overlapping column types across `survivorship_priority` Satellites. |
| **`DV-AP-003`** | Hub uses a surrogate key when a natural key candidate (`>= 0.99`) exists. | Switch to the natural key, or waive explicitly / set `allow_with_bkcc_note` if only local surrogate exists. |
| **`DV-AP-009`** | PII column placed in a `STANDARD` Satellite. | Move PII columns into a dedicated `sat_*_pii` Satellite (`sat_kind="PII"`). |
| **`DV-DYN-004` / `007`** | Duplicate `(parent_hk, load_dts)` rows (`004`) or sample truncated before proving FKs (`007`). | Model as `mas_*` with `child_dependent_keys` (`004`), or increase `--sample-rows` / verify in Step 7 (`007`). |
| **`DV-DYN-008` / `015`** | Consecutive identical `hash_diff` in Satellite (`008`) or incomplete PIT / bitemporal `applied_dts` restatement failure (`015`). | Ensure Satellite loads filter unchanged `hash_diff` deltas (`008`) and align bitemporal `effective_from`/`applied_dts` + `pit_*`/`pit_lnk_*` joins (`015`). |
| **`DV-STR-018..023`** | Forward ontology alignment failure (`V1b` under `gate="V1"`): unmapped concept/rel (`018–020`), `is_pii=True` leak (`021`, non-waivable), key-authority drift (`022`), or temporal/excluded mismatch (`023`). | Map active `GraphAOntology` concepts/relationships, isolate `is_pii=True` columns into `sat_*_pii`, and match declared `key_tier`/`temporal_role`. |
| **`EVO-03` / `EVAL-AST-01`** | Non-lossless Wave-N+1 column type narrowing (`EVO-03`) or Business Vault SQL bypassing `Z0`/`Z1` (`EVAL-AST-01`). | Widen types losslessly (`Alg A.9a`) and route `BusinessRuleSatSpec` inputs strictly through `Z2`/`Z3` vault entities. |
| **`UNTRUSTED_WORKSPACE_OVERRIDE`** | Custom `dv2-modeling-guide.md` is not trusted or contains symlinks. | Run `uv run opendv --json settings trust-workspace --path .`. |
