# Open-DV Modeling Component (`src/opendv/modeling/`)

The **Modeling Component** (`src/opendv/modeling/`, Layer 3 / Step 6) turns profiled source tables, tokenized proving samples, PK/FK containment overlaps, committed ontology definitions, and user preferences into a verified 5-Zone (`Z0`–`Z4`) Data Vault 2.0 schema (`CertifiedVaultIR`) and immutable wave lock (`EvolutionLockSpec`)—without ever trusting an LLM to write raw SQL DDL or DML.

## System & Component Architecture

```mermaid
flowchart LR
    L4["Layer 4: Service<br/>(OpenDVService, VaultService, modeling_stateless)"] --> MOD["Layer 3: opendv.modeling<br/>engine.py, _engine_stage3.py, _sharding.py, _stage3b_z3.py, _prompt_prefix.py, _mmad_critics.py, _critic_partitioner.py, horizon.py"]
    MOD -->|"ModelingHarnessPort (injected)"| AG["Sibling Layer 3: opendv.agents<br/>(@ship-vault, V7/V8, Semaphores <=12 SDK / <=3 CLI + 429 Backoff)"]
    MOD -->|"Layer 2 (direct import)"| VER["Layer 2: opendv.verifier<br/>hint_survey (P1-P4), L1 Codemods + Delta Overlay, V1/V1b, V2-V5 (V5 locks/DV-CONF), V6b &amp; CQ2Onto"]
    VER -->|"IRRuntimeProver (injected)"| DDB["Layer 2: opendv.storage<br/>Micro-Batched DuckDbProverAdapter (<=200 tbls/batch, ProvingRowStorePort, AST Cache) + 11-Target Compiler"]
```

- **Mode 1 (`opendv model spec | profile | verify`):** Zero-internal-LLM deterministic verification for external coding agents and CI/CD pipelines (`CERTIFIED_FAST`), enforcing `Gate V1b` ontology alignment (`DV-STR-018..023`), hardened `V5` locks (`EVO-03`), `DV-CONF-001..004` conformance checks, `CQ2Onto`/`CQ2SQL`, and `MR-1..MR-3` probes.
- **Mode 2 (`opendv model run` / `opendv vault build`):** Two-phase autonomous CEGAR synthesis (`Stage 3A` Z1/Z2 shards + delta overlay `overlay_delta_onto_prior_ir()` -> conditional `Stage 3B` `K=3` Steiner Zone-3/4 synthesis over `Z2EntitySkeleton`, backed by `ShardSynthesisCachePort`, static prefix caching, runner semaphores + HTTP 429 backoff, micro-batched `V6` DuckDB proving, parallel `V7`/`V8` partitioners, and unthrottled milestone `STAGE_UPDATE` telemetry).

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Declarative IR vs. Raw LLM SQL** | Agents author JSON `DraftVaultIR` verified across `V1/V1b–V6b` and compiled deterministically across 11 targets (including `StructType`, Zone-1 `LateralUnnestSpec`/`StructuredExtractSpec`, `pit_lnk_*`, cycle-safe recursive `hal_*` BOM Bridges, and `BusinessRuleSatSpec` guarded by `EVAL-AST-01`). | Guarantees zero SQL injection, zone bypass, or dialect syntax hallucinations at the cost of a structured IR translation step. |
| **Port-Injected Peer Dependencies** | `modeling/ports.py` injects harnesses (`ModelingHarnessPort`) and DuckDB prover (`IRRuntimeProver`) from Layer 4. | Prevents circular Layer 3 (`modeling` <-> `agents`) or Layer 2 (`verifier` -> `storage`) coupling and keeps unit tests fast. |
| **Two-Phase Stage 3 (`Stage 3A -> 3B`), Prefix Caching & Delta Overlay** | Split wide-catalog synthesis into `Stage 3A` (1-hop Raw Vault shards behind `ShardSynthesisCachePort`, static leading-prefix prompt cache, and dirty-slice `overlay_delta_onto_prior_ir()`) followed conditionally by `Stage 3B` (`K=3` Steiner subgraphs `<= 40` entities over `Z2EntitySkeleton`). | Isolates transient `HTTP 429` shard failures without discarding completed work, preserves `> 90%` shard reuse on Wave-2+ deltas (`--full-rebuild` overrides), and skips extra Zone-3 turns on small local runs. |
| **Micro-Batched `:memory:` `DuckDBProver` & `V5` Locks** | Partition `V6` into `<= 200`-table `:memory:` DuckDB batches (`_micro_batch.py`) streaming samples via `ProvingRowStorePort` (`<= 1 GiB` RAM, cached `SqlAstVerifier`), splitting `> 200`-table God-Hub stars into `Z1 -> Z2` and `Z2 -> Z3 -> Z4 + CQ` slices alongside `V5` locks & `DV-CONF-001..004`. | Prevents `:memory:` DuckDB OOMs on `5,000`-table domains while proving salted RI, bitemporal restatements, `CQ2SQL`, and `MR-1..MR-3` before Step-7 deployment. |

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/modeling/README.md`](README.md)) | All | Component architecture diagram, execution modes, tradeoffs, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Plain-English Mode 1/2 walkthroughs, Zones `Z0`–`Z4`, `CegarPolicy` & `ModelingPreferences`, `mas_*`/`sat_*_pii` SQL templates, and troubleshooting. |
| **Architecture & Governance Design** ([`dv2-modeling-engine-and-governance.md`](../../designs/dv2-modeling-engine-and-governance.md)) | Architects & Reviewers | End-to-end Stages `0`–`8`, agent role contracts & budgets, DV 2.0 hashing/SQL fixes, alternatives considered, and risk mitigations. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Layer-3 import contract, `33`-module map, Stage 3A/3B & prefix-cache ports, `< 5,000`-token `D16` rules, extension recipes, and PR checks. |
| **External Agent Skill** ([`SKILL.md`](../../../.agents/skills/opendv-modeling/SKILL.md)) | External Coding Agents | Step-by-step protocol for profiling, interviewing (`P1–P4`), authoring `DraftVaultIR`, and iterating on `remediation_hints`. |
