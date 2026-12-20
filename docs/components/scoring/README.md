# Open-DV Scoring Component (`src/opendv/scoring/`)

The **Scoring Component** (`src/opendv/scoring/`, Layer 2) evaluates 6-pillar Data Vault 2.0 Model Quality Scores (`structural_purity`, `evolution`, `auditability`, `volatility_privacy`, `temporal_query`, `verification`), input coverage ratios, Blocker score caps, and waiver governance. Bucket-A patch plan simulations live in Layer 3 (`src/opendv/modeling/patch_simulator.py`), and managed/stateless Pre-Seal Executive Briefs (`opendv score brief`, `POST /api/v1/projects/{id}/vault/score/brief`, MCP `vault_brief`, `dv-preseal-brief`) are orchestrated in Layer 4 (`src/opendv/service/_pre_seal_brief.py`, cached in `runtime.sqlite`).

## System & Component Architecture

```mermaid
flowchart LR
    CLI["Layer 5: CLI / MCP"] --> L4["Layer 4: VaultAnalysisService"]
    L4 --> ENGINE["src/opendv/scoring/engine.py<br/>evaluate_model_score() / get_score_spec()"]
    L4 --> BRIEF["src/opendv/service/_pre_seal_brief.py<br/>Pre-Seal Brief (dv-preseal-brief)"]
    ENGINE --> PILLARS["src/opendv/scoring/pillars.py<br/>Pillars 1-5 (Role-Scoped)"]
    PILLARS --> ROLES["src/opendv/scoring/_role_maps.py<br/>DvEntityRole Ownership"]
    ENGINE --> VERIF["src/opendv/scoring/verification_pillar.py<br/>Pillar 6 (Vault-Level)"]
    ENGINE --> CALIB["src/opendv/scoring/calibration.py & remediation.py<br/>Governance & Clustering"]
    L4 --> SIM["Layer 3: modeling/patch_simulator.py<br/>simulate_patch_plan()"]
    SIM --> ENGINE
```

- **Zero Cross-Engine Double Counting:** Deduplicates diagnostics by `(pillar, entity_name, defect_family)` keeping `max(penalty)`.
- **Governed Waivers:** Supports `WAIVED` and `ACCEPTED` diagnostics charging `0.0` points while retaining `raw_score_before_waivers`.

---

## Key Design Choices

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Plain-Function Layer 2 Module** | Pure deterministic Python functions. **Note:** Layer 2 bans all Layer-2 peers, as well as Layers 3 (`modeling`, `agents`), 4 (`service`), and 5 (`api`, `cli`). | Keeps scoring completely decoupled and testable in isolation. |
| **Deterministic Patch Simulation** | Caps at `max_patches=8`, `max_ops_per_patch=10`, and `15s` deadline. | Prevents combinatorial explosion during interactive agent optimizations. |

---

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`README.md`](README.md)) | All | Architecture, modules, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | CLI usage, pillar breakdown, min-score gating, and patch simulation. |
| **Architecture Spec** ([`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md)) | Architects | Full model quality scoring & patch simulation specification. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers | Module map, test hygiene, and token budgets (`< 5,000` tokens). |
| **External Agent Skill** ([`../../../.agents/skills/opendv-scoring/SKILL.md`](../../../.agents/skills/opendv-scoring/SKILL.md)) | External Coding Agents | Step-by-step protocol for score evaluation, coverage, and patch simulation. |
