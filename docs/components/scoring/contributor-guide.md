# Open-DV Scoring Component Contributor Guide (`src/opendv/scoring/`)

> **Component README:** [`README.md`](README.md) · **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture Spec:** [`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-scoring/SKILL.md`](../../../.agents/skills/opendv-scoring/SKILL.md)

## Layer-2 Contributor Rules
1. **Strict Layer Boundary:** `src/opendv/scoring/` is a Layer-2 module. It bans all Layer-2 peers, as well as Layers 3 (`modeling`, `agents`), 4 (`service`), and 5 (`api`, `cli`).
2. **Strict Token Budget (`D16`):** Every module must remain under `5,000` `cl100k_base` tokens.
3. **Module Map & Touchpoints:**
   - `__init__.py`: Public exports.
   - `engine.py`: Scoring orchestration (`evaluate_model_score()`, `get_score_spec()`).
   - `pillars.py`: Pillars 1–5 role ownership & scoring math.
   - `_role_maps.py`: `DvEntityRole` mapping tables.
   - `verification_pillar.py`: Pillar 6 vault-level verification math.
   - `calibration.py`: Score calibration and grading curves.
   - `remediation.py`: Remediation clustering.
   - **Layer-1, Layer-3 & Layer-4 Touchpoints:** Consumes Layer-1 models (`models/scoring.py`, `models/constraints.py`, `models/vault_signals.py`, `models/diagnostics.py`, `models/vault_ir_certified.py`, `models/json_hasher.py`, `models/project.py`, `models/_project_staging.py`); called by Layer-3 `../modeling/patch_simulator.py` (`simulate_patch_plan()`, which imports `evaluate_model_score` and lives in Layer 3 — banned inside `src/opendv/scoring/`) and Layer-4 `service/` (`VaultAnalysisService`, `_vault_analysis_io.py`, `_pre_seal_brief.py`).
