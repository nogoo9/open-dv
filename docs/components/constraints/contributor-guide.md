# Open-DV Constraints Component Contributor Guide (`src/opendv/constraints/`)

> **Component README:** [`README.md`](README.md) · **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture Spec:** [`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-constraints/SKILL.md`](../../../.agents/skills/opendv-constraints/SKILL.md)

## Layer-2 Contributor Rules
1. **Strict Layer Boundary:** `src/opendv/constraints/` is a Layer-2 module. It bans all Layer-2 peers, as well as Layers 3 (`modeling`, `agents`), 4 (`service`), and 5 (`api`, `cli`).
2. **Strict Token Budget (`D16`):** Every module must remain under `5,000` `cl100k_base` tokens.
3. **Module Map & Touchpoints:**
   - `__init__.py`: Public exports.
   - `engine.py`: Orchestration (`analyze_constraints()`, `get_constraints_spec()`).
   - `_catalog.py`: Rule registry and metadata catalog.
   - `hub_rules.py`: `CON-HUB-001..003` implementation.
   - `link_rules.py`: `CON-LNK-001..004` implementation.
   - `sat_rules.py`: `CON-SAT-001..004` implementation.
   - `type_rules.py`: `CON-TYP-001..002` implementation.
   - `evo_guarantees.py`: Static evolution guarantee catalog builders (`EVO-01..08`).
   - `horizon_v8.py`: Horizon V8 digest matching.
   - `surface.py`: `scan_fragility_surface()` implementation.
   - **Layer-1, Layer-3 & Layer-4 Touchpoints:** Consumes Layer-1 models (`models/vault_signals.py`, `models/constraints.py`, `models/diagnostics.py`, `models/sat_volatility.py`, `models/vault_ir_certified.py`, `models/vault_ir.py`, `models/ontology.py`, `models/sources.py`, `models/evolution_lock.py`, `models/json_hasher.py`, `models/_project_staging.py`, `models/domain_packs.py`, `models/modeling_preferences.py`); consumed by Layer-3 `opendv.modeling` (`_prompt_helpers.py`, `_v8_partitioner.py`, `patch_simulator.py`) and Layer-4 `service/` (`VaultAnalysisService`, `_vault_analysis_io.py`).
