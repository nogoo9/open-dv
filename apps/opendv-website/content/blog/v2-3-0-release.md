# Open-DV v2.3.0 Changelog

**Released:** `2026-12-16` · Standalone Lock-In Constraints (`CON-*`, `EVO-01..08`), Scale-Invariant 6-Pillar Model Quality Scoring with `PatchSimulator`, Anchored Horizon `V8` Promotion & Pre-Seal Brief, Proactive Multi-Stage Modeling Defaults (`CON-LNK-004`, `CON-TYP-001`, `CON-HUB-002`), and Plain-English Stage-3 Score Explainers.

```bash
pip install -U open-dv-py && opendv serve
# Or with uv:
uv tool upgrade open-dv-py
```

## Added

- **Lock-In Constraints & Safe Evolution (`src/opendv/constraints/`, `#283`):** Replaces flat fragility checks with a zero-peer-import Layer-2 engine evaluating `13` deterministic rules (`CON-HUB-001..003`, `CON-LNK-001..004`, `CON-SAT-001..004`, `CON-TYP-001..002`), ranking findings into four `BlastRadiusTier` severities (`IRREVERSIBLE_REKEY`, `NEW_STRUCTURE_REQUIRED`, `DOWNSTREAM_QUERY_DEBT`, `ADDITIVE_MITIGABLE`), separating `RISK` liabilities from neutral `COMMITMENT` inventory, and binding explicit `EVO-01..08` safe-evolution paths.
- **Scale-Invariant 6-Pillar Model Quality Scoring & `PatchSimulator` (`src/opendv/scoring/`, `modeling/patch_simulator.py`, `#283`):** Scores verified models across six weighted pillars (`Structural Purity`, `Evolution`, `Auditability`, `Volatility & Privacy`, `Temporal & Query`, `Verification`) with root-cause `(entity_name, defect_family)` deduplication against Gate `V6b`, `BLOCKER_CAP = 74.0`, five-stream `InputCoverage` grading (`A–F`, `PROVISIONAL_*`, `INCOMPLETE`), raw-vs-waived toggles, remediation clusters, and in-memory Bucket-A `simulate_patch_plan()` verification.
- **Anchored Horizon `V8`, Entity Ratification & Cached Pre-Seal Brief (`modeling/_v8_anchor.py`, `service/_pre_seal_brief.py`, `#283`):** Upgrades Horizon `V8` with fail-closed quote/IR/ontology anchor validation, `POST /api/v1/projects/{project_id}/vault/horizon/ratify` entity-scoped ratification, and an opt-in PII-fenced Executive Pre-Seal Brief cached per digest in `.runtime/runtime.sqlite` (`RUNTIME_USER_VERSION = 5`).
- **Four-Surface Analysis & Plain-English Workbench UI (`web/`, `api/`, `cli/`, `opendv mcp serve`, `#283`):** Adds Stage-3 **Model Score** and **Lock-In & Constraints** tabs with hover tooltips (`TermHint`) and expandable calculation explainers (`VaultScoreGuide`), dual-mode CLI commands `opendv constraints {spec, analyze}` and `opendv score {spec, evaluate, simulate, brief}`, MCP analysis tools (`vault_constraints`, `vault_score`, `vault_simulate`, `vault_brief`), and `opendv-constraints` / `opendv-scoring` skills.
- **Proactive Multi-Stage Lock-In Defaults & Stage-2 Prompts (`verifier/_l1_alg_a1.py`, `_l1_rules_alg.py`, `agents/packs/`, `#284`):** Automatically attaches Zone-3 `esat_sal_*` provenance/effectivity Satellites onto emitted `SAME_AS` (`sal_*`) Links lacking a companion Satellite (`CON-LNK-004` via `auto_sal_esat=True`), adds `L0` wide-numeric defaults plus opt-in `L1` widening (`widen_unlocked_narrow_numerics()`) sparing sealed contracts and `AI_PROVENANCE_SATELLITE`, and surfaces Stage-2 `CON-HUB-002` external natural key prompts (`LEI`, `ISIN`, `CUSIP`, `IBAN`, `SKU`).

## Removed (Breaking)

- **Legacy Vault Fragility Surface (`#283`):** Removed `GET /api/v1/projects/{project_id}/vault/fragility`, `opendv vault fragility`, `OpenDVService.get_vault_fragility()`, `src/opendv/service/workflows/_visibility_fragility.py`, and Layer-1 DTOs `VaultFragilityResp`, `FragilityCategory`, and `ConstraintFragilityItem`, superseded by `/vault/constraints`, `/vault/score`, `opendv constraints`, and `opendv score`.

## Related References

- [Lock-In Constraints, 6-Pillar Model Scoring & Horizon V8](/blog/vault-lock-in-constraints-and-scoring/)
- [How Multi-Stage Reasoning Builds a Robust Data Vault 2.0 Model](/blog/end-to-end-reasoning-across-stages/)
- [Open-DV v2.2.0 Changelog](/blog/v2-2-0-release/)
- [Open-DV Current System Architecture](/blog/architecture/)
