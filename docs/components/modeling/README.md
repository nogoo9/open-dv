# Open-DV Modeling Component (`src/opendv/modeling/`)

The **Modeling Component** (`src/opendv/modeling/`, Layer 3 / Step 6) turns profiled source tables, tokenized proving samples, PK/FK containment overlaps, committed ontology definitions, and user preferences into a verified 5-Zone (`Z0`–`Z4`) Data Vault 2.0 schema (`CertifiedVaultIR`) and immutable wave lock (`EvolutionLockSpec`)—without ever trusting an LLM to write raw SQL DDL or DML.

## System & Component Architecture

```mermaid
flowchart LR
    L4["Layer 4: Service<br/>(OpenDVService, VaultService, modeling_stateless)"] --> MOD["Layer 3: opendv.modeling<br/>engine.py, verify_mode.py, critics.py, horizon.py, _sharding.py"]
    MOD -->|"ModelingHarnessPort (injected)"| AG["Sibling Layer 3: opendv.agents<br/>(@ship-vault, V7 Critic, V8 Horizon)"]
    MOD -->|"Layer 2 (direct import)"| VER["Layer 2: opendv.verifier<br/>hint_survey (P1-P4), L1 Codemods, V1-V5 &amp; V6b"]
    VER -->|"IRRuntimeProver (injected)"| DDB["Layer 2: opendv.storage<br/>DuckDbProverAdapter (:memory: V6)"]
```

- **Mode 1 (`opendv model spec | profile | verify`):** Zero-internal-LLM deterministic verification for external coding agents and CI/CD pipelines (`CERTIFIED_FAST`).
- **Mode 2 (`opendv model run` / `opendv vault build`):** Autonomous CEGAR synthesis (`@ship-vault` + `L1` codemods + `V1–V6b` DuckDB proving + `V7` Semantic Critic + `V8` Horizon Critic with bounded `S6-06` `STEER` / `revert`).

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Declarative IR vs. Raw LLM SQL** | Agents author JSON `DraftVaultIR` verified across `V1–V6b` before deterministic dialect lowering in Step 7. | Guarantees zero SQL injection or dialect syntax hallucinations at the cost of a structured IR translation step. |
| **Port-Injected Peer Dependencies** | `modeling/ports.py` injects harnesses (`ModelingHarnessPort`) and DuckDB prover (`IRRuntimeProver`) from Layer 4. | Prevents circular Layer 3 (`modeling` <-> `agents`) or Layer 2 (`verifier` -> `storage`) coupling and keeps unit tests fast. |
| **Bounded Sharding + Global Critics** | Shard `@ship-vault` synthesis on wide catalogs (`> 40` tables / `> 150` cols) while keeping `V7`/`V8` single-pass compacted (`<= 40k` tokens). | Fits enterprise schemas into context windows while detecting cross-shard graph silos before certification. |

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/modeling/README.md`](README.md)) | All | Component architecture diagram, execution modes, tradeoffs, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Plain-English Mode 1/2 walkthroughs, Zones `Z0`–`Z4`, `CegarPolicy` & `ModelingPreferences`, `mas_*`/`sat_*_pii` SQL templates, and troubleshooting. |
| **Architecture & Governance Design** ([`dv2-modeling-engine-and-governance.md`](../../designs/dv2-modeling-engine-and-governance.md)) | Architects & Reviewers | End-to-end Stages `0`–`8`, agent role contracts & budgets, DV 2.0 hashing/SQL fixes, alternatives considered, and risk mitigations. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Layer-3 import contract, `14`-module map, port contracts, `< 5,000`-token `D16` rules, extension recipes, and PR checks. |
| **External Agent Skill** ([`SKILL.md`](../../../.agents/skills/opendv-modeling/SKILL.md)) | External Coding Agents | Step-by-step protocol for profiling, interviewing (`P1–P4`), authoring `DraftVaultIR`, and iterating on `remediation_hints`. |
