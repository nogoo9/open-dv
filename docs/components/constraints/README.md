# Open-DV Constraints Component (`src/opendv/constraints/`)

The **Constraints Component** (`src/opendv/constraints/`, Layer 2) provides deterministic, $O(N \log N)$ static analysis (linear scanning plus deterministic sort) of Data Vault 2.0 pre-seal structure, identity key tiers, relationship grains, satellite velocities, and hashing/type sentinels across the 13 core `CON-*` rules and 8 evolution guarantees (`EVO-01..08`).

## System & Component Architecture

```mermaid
flowchart LR
    CLI["Layer 5: CLI / MCP"] --> L4["Layer 4: VaultAnalysisService"]
    L4 --> ENGINE["src/opendv/constraints/engine.py<br/>analyze_constraints() / get_constraints_spec()"]
    L3["Layer 3: opendv.modeling"] --> SURF["src/opendv/constraints/surface.py<br/>scan_fragility_surface()"]
    ENGINE --> CAT["_catalog.py<br/>(RULE_CATALOG / DOMAINS / TIERS)"]
    ENGINE --> HUB["hub_rules.py<br/>(CON-HUB-001..003)"]
    ENGINE --> LNK["link_rules.py<br/>(CON-LNK-001..004)"]
    ENGINE --> SAT["sat_rules.py<br/>(CON-SAT-001..004)"]
    ENGINE --> TYP["type_rules.py<br/>(CON-TYP-001..002)"]
    ENGINE --> EVO["evo_guarantees.py<br/>(EVO-01..08)"]
    ENGINE --> H8["horizon_v8.py<br/>(V8 JCS Match)"]
```

- **Stateless Mode (`--ir`):** Evaluates `VaultSignalIndex` and `CertifiedVaultIR` without database persistence.
- **Managed Mode (`--project`):** Inspects active SQLite project stores, evolution locks, and ontology waivers.

---

## Key Design Choices

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Plain-Function Layer 2 Module** | Pure deterministic Python functions. **Note:** Layer 2 bans all Layer-2 peers, as well as Layers 3 (`modeling`, `agents`), 4 (`service`), and 5 (`api`, `cli`). | Keeps constraints completely decoupled and reusable across CLI, MCP, and tests. |
| **$O(N \log N)$ Signal Index Scanning** | Builds an in-memory `VaultSignalIndex` over IR entities and profiled columns, then deterministically sorts findings. | Sub-millisecond analysis times even on large schemas (`> 1,000` entities). |

---

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`README.md`](README.md)) | All | Architecture, modules, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | CLI usage, rule catalog, severity filtering, and troubleshooting. |
| **Architecture Spec** ([`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md)) | Architects | Full lock-in & constraints specification. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers | Module map, test hygiene, and token budgets (`< 5,000` tokens). |
| **External Agent Skill** ([`../../../.agents/skills/opendv-constraints/SKILL.md`](../../../.agents/skills/opendv-constraints/SKILL.md)) | External Coding Agents | Step-by-step protocol for constraint analysis and MCP workflows. |
