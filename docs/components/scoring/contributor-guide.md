# Open-DV Scoring Component Contributor Guide (`src/opendv/scoring/`)

> **Component README:** [`README.md`](README.md) · **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture Spec:** [`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-scoring/SKILL.md`](../../../.agents/skills/opendv-scoring/SKILL.md)

## Layer-2 Contributor Rules
1. **Strict Layer Boundary:** `src/opendv/scoring/` is a Layer-2 module. It bans all Layer-2 peers, as well as Layers 3 (`modeling`, `agents`), 4 (`service`), and 5 (`api`, `cli`).
2. **Strict Token Budget (`D16`):** Every module must remain under `5,000` `cl100k_base` tokens.
3. **Module Map & Touchpoints:**
   - `__init__.py`: Public exports.
   - `engine.py`: Scoring orchestration.
   - `pillars.py`: Pillars 1–5 role ownership & scoring math.
   - `_role_maps.py`: `DvEntityRole` mapping tables.
   - `verification_pillar.py`: Pillar 6 vault-level verification math.
   - `calibration.py`: Score calibration and grading curves.
   - `remediation.py`: Remediation clustering.
   - `../modeling/patch_simulator.py`: Pure deterministic patch plan simulator (`simulate_patch_plan()`).
   - **Layer-1 & Layer-4 Touchpoints:** Consumes Layer-1 models (`models/scoring.py`, `models/constraints.py`) and interfaces with Layer-4 service (`VaultAnalysisService`).
