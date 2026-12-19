# Open-DV Modeling Engine Contributor Guide (`src/opendv/modeling/`)

> **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture & Governance Design:** [`dv2-modeling-engine-and-governance.md`](../../designs/dv2-modeling-engine-and-governance.md) · **Repo Constitution:** [`AGENTS.md`](../../../AGENTS.md)

This guide is for contributors modifying or extending **`src/opendv/modeling/`** (Layer 3) and its surrounding verifier, service, and CLI integration points.

## Table of Contents

1. [Architecture Position & Layer-3 Import Contract](#1-architecture-position--layer-3-import-contract)
2. [Module-by-Module Map](#2-module-by-module-map)
3. [Key Design Principles & Non-Negotiable Invariants](#3-key-design-principles--non-negotiable-invariants)
4. [Common Extension Recipes](#4-common-extension-recipes)
5. [Local Verification & PR Checklist](#5-local-verification--pr-checklist)

---

## 1. Architecture Position & Layer-3 Import Contract

`open-dv` enforces an acyclic **5-layer package DAG** checked statically by [`tests/architecture/test_import_contracts.py`](../../../tests/architecture/test_import_contracts.py):

```text
Layer 5: cli / api          (Typer CLI, FastAPI SSE server; NEVER imports modeling directly)
   │
Layer 4: service            (Calls model_vault/verify_draft_vault & injects concrete ports)
   │
Layer 3: modeling | agents  (Siblings: ZERO modeling -> agents or agents -> modeling imports)
   │
Layer 2: sources | verifier | storage | constraints | scoring   (modeling imports verifier, constraints, scoring)
   │
Layer 1: models             (StrictModel DTOs, VaultSchemaIR v2.0, policy specs, PII tokenizer)
```

### Exact Import Rules for `src/opendv/modeling/`

- **Allowed internal imports:** `opendv.models.*` (Layer 1) and `opendv.verifier.*`, `opendv.constraints.*`, `opendv.scoring.*` (Layer 2) only.
- **Banned imports inside `src/opendv/modeling/` (`V2_LAYER_BANS`):**
  `opendv.sources`, `opendv.storage`, `opendv.agents`, `opendv.service`, `opendv.api`, `opendv.cli`, `duckdb`, `sqlglot`, `fastapi`, `starlette`, `typer`, `mcp`, `rdflib`, `opendv_*`.
- **Reverse ban (must remain bidirectional):** `opendv.modeling` is banned inside `opendv.models`, `opendv.sources`, `opendv.verifier`, `opendv.storage`, `opendv.constraints`, `opendv.scoring`, sibling `opendv.agents`, `opendv.api`, and `opendv.cli`. Only Layer 4 (`opendv.service`) and tests invoke `opendv.modeling`.

### Dependency Injection via `ports.py`

Because `src/opendv/modeling/` cannot import `opendv.agents`, `opendv.storage`, or `opendv.service`, all runtime collaborators cross cleanly through Layer-2/3 `Protocol` ports injected by Layer 4 ([`_run_adapters.py`](../../../src/opendv/service/workflows/_run_adapters.py), [`modeling_stateless.py`](../../../src/opendv/service/workflows/modeling_stateless.py), and [`vault_svc.py`](../../../src/opendv/service/workflows/vault_svc.py)):

| Port (`Protocol` / Callable) | Defined In | Purpose | Injected Concrete Adapter |
| :--- | :--- | :--- | :--- |
| **`ModelingHarnessPort`** | `modeling/ports.py` | Executes single zero-tool turns (`@ship-vault`, `V7`, `V8`) | `wrap_modeling_harness(...)` (`_run_adapters.py`) |
| **`ModelingPackLoader`** | `modeling/ports.py` | Loads agent `SKILL.md` instructions & `dv2-modeling-guide.md` | `ServiceModelingPackLoader` (`_run_adapters.py`) |
| **`ModelingEventSink`** | `modeling/ports.py` | Emits monotonic Step-6 `RunStreamEvent` SSE frames | Managed run JSONL/DB sink or `None` in stateless CLI |
| **`ModelingControlReader`** | `modeling/ports.py` | Polls `pause`, `hint`, `accept-best`, `raise-budget`, `horizon-review`, `revert` signals | Managed `RunStore` signal reader |
| **`ModelingCheckpointStore`** | `modeling/ports.py` | Saves `RunCheckpointRecord` (`S6-02`/`S6-05`/`S6-06`) & `AttemptSnapshotSpec` | Managed `RunStore` checkpoint repository |
| **`ShardSynthesisCachePort`** | `modeling/ports.py` | Caches/resumes completed Stage-3A shard outputs by `(run_id, cluster_id, input_sha256)` | `SqliteRuntimeStore` (`shard_synthesis_cache`) |
| **`ProvingRowStorePort`** | `models/modeling_preferences.py` | Streams proving row samples lazily per DuckDB micro-batch (`<= 1 GiB` RAM) | `.runtime/projects/<id>/proving_samples/` adapter (`_vault_proving.py`) |
| **`ModelingScoutDispatcher`** | `modeling/ports.py` | Optional read-only scout interface on turn ports | Not used in Step-6 zero-tool prompts (`role_kind="none"`) |
| **`IRRuntimeProver`** | `verifier/ports.py` | Executes Gate `V6` micro-batched DuckDB `schema_proof` & `real_data_proof` | `DuckDbProverAdapter` (`storage/prover/duckdb_prover.py`) |

---

## 2. Module-by-Module Map

### Inside `src/opendv/modeling/` (`33` Modules)

Every `.py` module below is kept strictly under `5,000` `cl100k_base` tokens (`D16`):

| Module | Primary Responsibility | Key Entry Points & Symbols |
| :--- | :--- | :--- |
| [`__init__.py`](../../../src/opendv/modeling/__init__.py) | Public Layer-3 facade exports | Re-exports `model_vault`, `verify_draft_vault`, `run_v8_horizon_review`, DTOs, and port contracts |
| [`models.py`](../../../src/opendv/modeling/models.py) | Component request/result/resume DTOs & state helpers | `VerifyDraftRequest`, `VerifyDraftResult`, `DVModelingRequest`, `DVModelingResult`, `WaveEvolutionInput`, `ModelingResumeInput`, `CandidateState`, `is_better_candidate`, `resolve_next_action` |
| [`_model_helpers.py`](../../../src/opendv/modeling/_model_helpers.py) | `D16`-split candidate scoring & waiver preservation helpers | `attach_wave_delta`, `preserve_v7_waivers`, candidate comparison helpers |
| [`ports.py`](../../../src/opendv/modeling/ports.py) | Decoupled `Protocol` ports, turn DTOs & model routing | `ModelingHarnessPort`, `ModelingPackLoader`, `ShardSynthesisCachePort`, `ModelingTurnRequest`, `ModelingTurnResult`, `MODEL_TIER_DEFAULTS`, `resolve_model_for_agent`, `enforce_v7_tier_lock` |
| [`token_utils.py`](../../../src/opendv/modeling/token_utils.py) | Token counting & untrusted hint fencing | `DEFAULT_CONTEXT_SOFT_CEILING_TOKENS` (`40_000`), `count_tokens` (`cl100k_base`), `compact_json_dumps`, `format_untrusted_business_context` |
| [`prompts.py`](../../../src/opendv/modeling/prompts.py) | Prompt builders, guide validation & wide-catalog compaction | `MAX_MODELING_GUIDE_TOKENS` (`2_500`), `MAX_BUSINESS_CONTEXT_HINTS_TOKENS` (`1_500`), `build_ship_vault_prompt`, `build_v7_prompt`, `build_v8_prompt`, `resolve_modeling_guide` |
| [`_prompt_helpers.py`](../../../src/opendv/modeling/_prompt_helpers.py) | `D16`-split prompt compaction & composite serialization | `CompactColumnTuple`, `build_compact_7tuple_summary`, `scan_fragility_surface`, `_compact_ont`, `_select_prioritized_overlaps`, `_compact_overlap_dict` |
| [`_prompt_prefix.py`](../../../src/opendv/modeling/_prompt_prefix.py) | Prefix-cache static Markdown assembly & Hub preallocation ranking | `MAX_PREALLOCATED_HUBS` (`64`), `rank_preallocated_hubs`, `build_ship_vault_static_prefix` |
| [`_skill_refs.py`](../../../src/opendv/modeling/_skill_refs.py) | Bundled skill/guide text resolution helpers | Pack reference loaders for `ship-vault` & `dv2-modeling-guide.md` |
| [`verify_mode.py`](../../../src/opendv/modeling/verify_mode.py) | Mode-1 zero-LLM deterministic verification pipeline | `verify_draft_vault`, `validate_source_rows_pii_tokenized`, `_merge_persisted_waivers`, `_build_remediation_hints`, `_suggest_fix` |
| [`_sharding.py`](../../../src/opendv/modeling/_sharding.py) | Deterministic wide-catalog clustering, parallel sharding & merge | `preallocate_canonical_hubs`, `resolve_cluster_assignments`, `scale_shard_budget`, `preserve_post_merge_draft`, `run_ship_vault_synthesis` |
| [`_sharding_exec.py`](../../../src/opendv/modeling/_sharding_exec.py) | Bounded Stage-3A shard execution, `ShardSynthesisCachePort` & retries | `run_turn_retry`, shard checkpoint read/write and fault isolation |
| [`_sharding_helpers.py`](../../../src/opendv/modeling/_sharding_helpers.py) | `D16`-split sharding grouping & composite containment pinning | `extract_containment_pins` (single & composite overlaps, ignoring `LOW_SUPPRESSED`), `_split_wide_table`, `_fallback_groups` |
| [`_stage3b_z3.py`](../../../src/opendv/modeling/_stage3b_z3.py) | Conditional Stage-3B Zone-3 synthesis via `K=3` Steiner subgraphs | `MAX_STAGE3B_ENTITIES_PER_TURN` (`40`), `STEINER_HOP_LIMIT` (`3`), `Z2EntitySkeleton`, `Stage3BDraftPatch`, `should_run_stage3b`, `run_stage3b_z3_synthesis` |
| [`_decision_selection.py`](../../../src/opendv/modeling/_decision_selection.py) | Entity-prioritized `ProjectModelingDecision` ranking | Prioritizes entity/table-scoped decisions ahead of global defaults (`dropped_decision_ids`) |
| [`_modeling_progress.py`](../../../src/opendv/modeling/_modeling_progress.py) | Unthrottled milestone SSE frames & coalesced shard progress | `ModelingProgressPayload` emission without dropping milestone `STAGE_UPDATE` transitions past `250` |
| [`_progress_preview.py`](../../../src/opendv/modeling/_progress_preview.py) | Compact runtime draft preview builder | Builds `ir_sha256` / summary preview snapshots |
| [`_interrupt_policy.py`](../../../src/opendv/modeling/_interrupt_policy.py) | Generalized Stage-3 human-in-the-loop interrupt policy | `S6-05` / `S6-06` interrupt routing & `--no-interrupts` policy |
| [`_s605_hold.py`](../../../src/opendv/modeling/_s605_hold.py) | `S6-05` clarification hold state & resume helpers | `HOLD_CHECKPOINTED` pause and answer merge |
| [`critics.py`](../../../src/opendv/modeling/critics.py) | Gate `V7` & Gate `V8` LLM critic orchestration + waiver auditing | `run_v7_semantic_critic`, `run_v8_horizon_critic`, `audit_v6b_justifications`, `evaluate_v7_and_v6b`, `score_v7_step` |
| [`_mmad_critics.py`](../../../src/opendv/modeling/_mmad_critics.py) | M-MAD rubric floor gating, cross-provider pairing & anonymization | `MMAD_MIN_AXIS_FLOOR`, `MMAD_PRIVACY_AXIS_FLOOR`, `apply_mmad_rubric_gate`, `anonymize_critic_payload`, `merge_cluster_verdicts_core` |
| [`_waiver_rubric.py`](../../../src/opendv/modeling/_waiver_rubric.py) | Deterministic Gate `V6b` agent waiver firewall | `MIN_AGENT_WAIVER_NON_WS_CHARS` (`30`), `MIN_AGENT_WAIVER_DISTINCT_WORDS` (`4`), `evaluate_agent_waiver_firewall` |
| [`_critic_partitioner.py`](../../../src/opendv/modeling/_critic_partitioner.py) | `>80`-entity 1-hop Hub-cluster partitioning for Gate `V7` | `CLUSTER_REVIEW_ENTITY_TRIGGER` (`80`), `MAX_CLUSTER_OWNED_ENTITIES` (`75`), `CriticClusterPartition`, `total_core_entities` |
| [`_v8_partitioner.py`](../../../src/opendv/modeling/_v8_partitioner.py) | Fragility-filtered `scan_fragility_surface` partitioning for Gate `V8` | Concurrent V8 partitions (`HorizonCriticVerdict.entity_coverage_ratio`) |
| [`_v8_anchor.py`](../../../src/opendv/modeling/_v8_anchor.py) | Anchored V8 Horizon scoring helpers | Anchored horizon metric stability |
| [`_v8_helpers.py`](../../../src/opendv/modeling/_v8_helpers.py) | Shared V8 critic prompt & verdict normalization helpers | Horizon verdict parsing & normalization |
| [`horizon.py`](../../../src/opendv/modeling/horizon.py) | `S6-06` `V8` Horizon outer loop, `STEER`/`REVERT` & deduplication | `run_v8_outer_loop`, `resolve_s606_resume_action`, `record_horizon_assumptions_from_answers`, `deduplicate_horizon_questions` |
| [`_horizon_helpers.py`](../../../src/opendv/modeling/_horizon_helpers.py) | `D16`-split `S6-06` steer/revert snapshot helpers | Steer baseline capture & restoration |
| [`patch_simulator.py`](../../../src/opendv/modeling/patch_simulator.py) | Bucket-A `PatchSimulator` impact preview | Deterministic constraint/score patch simulation |
| [`engine.py`](../../../src/opendv/modeling/engine.py) | Mode-2 CEGAR loop (`S6-01`..`S6-07`) tying all stages together | `model_vault`, `_execute_revert`, `_seed_resumed`, `_finalize` |
| [`_engine_stage3.py`](../../../src/opendv/modeling/_engine_stage3.py) | Stage-3A `L1` / delta overlay & conditional Stage-3B dispatch | `run_l1_and_overlay`, `maybe_run_stage3b` |
| [`_engine_helpers.py`](../../../src/opendv/modeling/_engine_helpers.py) | Shared Mode-2 `RunCtx`, control polling, checkpoints & sealing | `RunCtx`, `init_run_ctx`, `poll_control_signals`, `save_checkpoint`, `checkpoint_result`, `seal_result` |
| [`review.py`](../../../src/opendv/modeling/review.py) | Standalone in-place Gate `V8` upgrade over certified waves | `run_v8_horizon_review` |

### Related Cross-Layer Touchpoints

| Layer | File(s) | Role Relative to `opendv.modeling` |
| :--- | :--- | :--- |
| **Layer 1 (`models`)** | `modeling_preferences.py`, `ontology.py`, `policy.py`, `vault_ir.py`, `vault_ir_certified.py`, `evolution_lock.py`, `business_vault.py`, `_vault_ir_z1_z3.py`, `competency.py`, `key_digests.py`, `diagnostics.py`, `events.py`, `pii_tokenizer.py` | Owns `ModelingPreferences` (`PkContainmentOverlap` composite fields), `OntologyRelationship` (`source_col_names`/`target_col_names`), `CegarPolicySpec`, `DraftVaultIR` (`StructType`, `LateralUnnestSpec`, `StructuredExtractSpec`), `CertifiedVaultIR` (`pit_lnk_*`, recursive `hal_*` bridges), `EvolutionLockSpec` (`Locked{Hub,Link,Satellite}Spec`), `BusinessRuleSatSpec`, `CompetencyQuestionSpec`, salted `key_digests.py`, `SemanticCriticSubscores`, and shared HMAC `<PII:16hex>` utilities. |
| **Layer 2 (`verifier`)** | `hint_survey.py`, `l1_codemods.py`, `_l1_z3_builders.py`, `v1_structure.py`, `v2_5_gates.py`, `_v1b_ontology_alignment.py`, `_v1b_tier_temporal.py`, `_v5_lock_specs.py`, `_cq_ontology_coverage.py`, `v6b_antipatterns.py` | Pure-Python deterministic algorithms: `survey_modeling_hints` (`P1–P4`), `Alg A.1–A.9b` (including `EVO-03` lossless-widening check and `pit_lnk_*` Z3 builders), `Gate V1b` forward alignment (`DV-STR-018..023`, non-waivable `DV-STR-021` PII isolation), hardened `V5` `EvolutionLockSpec` enforcement, `CQ2Onto` (`ONT-AP-006`), `V6` orchestration, and policy-driven `V6b` anti-patterns. |
| **Layer 2 (`sources` & `storage`)** | `sources/{profiler.py, containment.py, fast_rfd.py}`, `storage/prover/{duckdb_prover.py, _digest_ri_prover.py, _bitemporal_probes.py, _dirty_probes.py, _cq_sql_prover.py, _metamorphic_probes.py}`, `storage/sql_compiler/{_sat_bitemporal_dml.py, _recursive_bridge_dml.py, _business_sat_compiler.py, _z1_extract_exprs.py}`, `storage/_ast_bv_and_zone_rules.py` | Bounded sample capture, `FastRFD` + single/composite (`arity 2..4`) FK overlaps, `:memory:` DuckDB proving (Pass-1 seeding, `>5,000`-row salted `target_key_digests` RI, retroactive bitemporal `DV-DYN-008`/`015`, dirty-Bronze parity, composite `mas_*` `CDK` hints, `CQ2SQL`, `MR-1..MR-3`), and 11-target nested Zone-1, bitemporal, recursive `hal_*` BOM Bridge, & `BusinessRuleSatSpec` compilation guarded by `EVAL-AST-01`. |
| **Layer 3 (`agents/packs`)** | `packs/dv2-modeling-guide.md`, `packs/{ship-vault,dv-semantic-critic,dv-horizon-critic}/SKILL.md` | Prompt packs & shared modeling guide loaded by `ModelingPackLoader` (never imported as Python); `ship-vault/SKILL.md` Rules 8–9 govern composite Hub BKs (`pk_ord` order), multi-column `LinkParticipantSpec`, and space-safe Vault slugs (`[Order Details]` -> `hub_order_details`). |
| **Layer 4 (`service`)** | `service/workflows/{modeling_stateless.py, _modeling_stateless_helpers.py, _run_adapters.py, vault_svc.py, _grounding_projection.py}` | Translates CLI/API/grounding inputs into `VerifyDraftRequest`/`DVModelingRequest` (see [`docs/components/grounding/contributor-guide.md`](../grounding/contributor-guide.md) for Steps 2–5 projection handoff), enforces symlink/`O_NOFOLLOW` containment & guide trust, and wires `project.sqlite` persistence or zero-disk stateless flows. |
| **Layer 5 (`cli` / `api`)** | `cli/commands_model.py`, `cli/export_contracts.py` | Exposes `opendv model {spec, profile, verify, run}` through Layer 4 and exports `schemas/v2/` + `web/src/api/types.generated.ts`. |

> **Composite Key & Grounding Handoff ([`docs/components/grounding/contributor-guide.md`](../grounding/contributor-guide.md)):**
> - **`prompts.py` + `_prompt_helpers.py`:** `_compact_ont()` preserves full composite `table_bindings` (no flat `[:8]` slice) and serializes `OntologyRelationship` `source_col_names`, `target_col_names`, and `source_anchor_col_names` alongside `_select_prioritized_overlaps()` / `_compact_overlap_dict()`.
> - **`_sharding.py` + `_sharding_helpers.py`:** `resolve_cluster_assignments()` calls `extract_containment_pins()` to pin single and composite containment `left_col`/`left_cols`/`right_col`/`right_cols` columns across shards (ignoring `LOW_SUPPRESSED`).
> - **`agents/packs/ship-vault/SKILL.md` (Rules 8–9):** Maps composite Hub BKs in `pk_ord` order, maps multi-column `OntologyRelationship` lists onto `LinkParticipantSpec.source_col_names` with distinct `role_name` / `fk_col_name`, and uses space-safe Vault slugs (`[Order Details]` -> `hub_order_details`) while retaining raw physical table/column names on bindings for double-quoted Step-7 DuckDB SQL.

---

## 3. Key Design Principles & Non-Negotiable Invariants

1. **Modular Token Budget (`D16` `< 5,000` tokens/module):**
   Every `.py` file under `src/opendv/` and `.ts`/`.tsx` file under `web/src/` (except `types.generated.ts`) must stay strictly under **`5,000` `cl100k_base` tokens** (enforced by [`tests/architecture/test_module_token_budget.py`](../../../tests/architecture/test_module_token_budget.py)). Split cohesive helpers into private sibling modules (such as `_engine_helpers.py` and `_sharding.py`) instead of growing monoliths.
2. **Strict Schema Contracts (`StrictModel` & Codegen Sync):**
   Use `StrictModel` (`extra="forbid"`) and add `Field(description=...)` on every public DTO field (`DVModelingRequest`, `VerifyDraftRequest`, `ModelingPreferences`, `DraftVaultIR`, `ModelSpecResp`). Any schema or CLI flag change requires regenerating `schemas/v2/` and frontend types via `uv run python -m opendv.cli.export_contracts`.
3. **Zero Unverified LLM SQL & Zero-Tool Mode-2 Turns:**
   Neither Mode 1 (`verify_draft_vault`) nor Mode 2 (`@ship-vault`, `V7`, `V8`) prompts ever emit SQL DDL/DML (`OBJ-01`). All internal Mode-2 turns execute with `allowed_tools: []`; all table stats, ambiguity ratios, `PkContainmentOverlap`, and counterexample diagnostics are pre-computed deterministically before the turn.
4. **Fail-Closed Security & PII Hygiene:**
   - Always route raw row samples through `pii_tokenizer.py` (`<PII:16hex>`) before entering `verify_draft_vault` or `model_vault`; `validate_source_rows_pii_tokenized` rejects untokenized values or stripped `<MASKED_PII>` strings.
   - Mode-2 `business_context_hints` (`<= 1,500` tokens) are sanitized via `format_untrusted_business_context` inside `<untrusted_business_context>` delimiters beneath `V1–V6 > ModelingPreferences > hints/guide`. Mode 1 (`verify_draft_vault`) rejects `business_context_hints` and `guide_markdown` outright.
   - Workspace `--guide` / `--hints-file` paths go through `reject_symlinks_on_path_and_ancestors`, `validate_workspace_containment`, and `safe_open_no_follow` (`O_NOFOLLOW`) in `commands_model.py`, plus SHA-256 `TrustedWorkspaceSpec` verification.
5. **Monotonic Convergence, Anti-Forgery & Safe Fallback:**
   - **Waiver integrity:** `@ship-vault` cannot forge human approvals or `V7` sign-off (`engine.py` resets `actor="agent"` and `reviewed_by_v7=False` on synthesis outputs; only `audit_v6b_justifications` flips `reviewed_by_v7=True` from `V7`'s `accepted_waiver_ids`).
   - **Candidate selection & cycle halt:** `is_better_candidate` prioritizes `(v1_v6_fail_count == 0, lowest energy_e)` while `seen_digests` halts oscillation immediately.
   - **`S6-06 STEER` & `revert` safety:** Entering `STEER` snapshots `pre_steer_fallback_*`, clears `best=None` (`skip_synthesis=False`), caps post-steer `V8` re-scoring to `<= 1` pass, ratchets on `Bucket A` regressions, and supports zero-synthesis `"revert"` restoration.
6. **Bounded Two-Phase Sharding, Prefix Cache & Delta Overlay:**
   - `Stage 3A` shards deterministically when `> 40` tables, `> 150` columns, or `> 40,000` input tokens (`resolve_cluster_assignments`), runs behind `ShardSynthesisCachePort` + runner semaphores (`MAX_SDK_CONCURRENCY = 12`, `MAX_SUBPROCESS_CONCURRENCY = 3` + `HTTP 429` backoff in `agents/_runner_concurrency.py`), and places static `modeling_guide` + sorted `preallocated_hubs` (`<= 64`) ahead of per-shard payloads (`_prompt_prefix.py`).
   - Wave-`N+1` runs execute `run_l1_codemods()` strictly on `dirty_table_ids` and splice untouched entities via `overlay_delta_onto_prior_ir()` (`_l1_delta_overlay.py`, overridden by `--full-rebuild`).
   - `Stage 3B` (`_stage3b_z3.py`) runs conditionally (`should_run_stage3b()`) over `K=3` Steiner subgraphs (`<= 40` entities) built from `Z2EntitySkeleton`.
   - `V7` (`_critic_partitioner.py`) and `V8` (`_v8_partitioner.py`) partition wide schemas concurrently and switch cleanly to `wide_catalog_summary` compaction above `40,000` tokens (`prompts.py`).
7. **Provider-Agnostic Model Routing:**
   Never hardcode LLM model IDs in business logic. `resolve_model_for_agent` resolves `(provider, ModelTier)` in precedence order: `agent_override > tier_override > env_override (OPENDV_*_MODEL) > MODEL_TIER_DEFAULTS`, while `enforce_v7_tier_lock` locks `V7` to `FRONTIER_CRITIC` under `strict`.

---

## 4. Common Extension Recipes

### Adding a New Tier-1 `ModelingPreferences` Switch
1. Add the typed `Literal` / field with default and `Field(description=...)` to `ModelingPreferences` in `src/opendv/models/modeling_preferences.py`.
2. Wire its deterministic effect into Layer 2 (`src/opendv/verifier/l1_codemods.py` / `v6b_antipatterns.py`), CLI parsing (`parse_modeling_pref_updates` in `commands_model.py` if special parsing beyond string/bool/int is needed), and Mode-2 packs (`dv2-modeling-guide.md`) if relevant.
3. Update `user-guide.md` and `tests/modeling/test_governance_preferences.py`, then regenerate `schemas/v2/` and `web/src/api/types.generated.ts` via `export_contracts`.

### Adding a Deterministic Rule or `RemediationHint`
1. Implement the rule in Layer 2 (`src/opendv/verifier/v2_5_gates.py`, `v6b_antipatterns.py`, or `duckdb_prover.py`) emitting a `VerifierDiagnostic` with the appropriate `GateId`, severity, and `waivable` flag.
2. Add an actionable remediation template in `_suggest_fix` (`src/opendv/modeling/verify_mode.py`) so Mode-1 agents and `--json` callers receive clear `REPAIR_DRAFT_IR` instructions.
3. Add a unit test under `tests/modeling/` or `tests/verifier/`.

### Editing Mode-2 Agent Prompts or Pack Instructions
1. Edit the pack (`src/opendv/agents/packs/{ship-vault,dv-semantic-critic,dv-horizon-critic}/SKILL.md` or `dv2-modeling-guide.md`) while keeping `allowed_tools: []` and `dv2-modeling-guide.md <= 2,500` tokens.
2. Edit prompt payload assembly in `src/opendv/modeling/prompts.py` (making sure `_finalize_critic` compaction stays `<= 40,000` tokens on wide catalogs).
3. Test with `tests/modeling/test_prompts_and_compaction.py` and verify token budgets.

### Adding a CLI Flag or Option to `opendv model`
1. Add the option in `src/opendv/cli/commands_model.py` and keep orchestration in Layer 4 (`src/opendv/service/workflows/modeling_stateless.py`)—never import `opendv.modeling` in CLI modules.
2. Regenerate CLI contracts (`uv run python -m opendv.cli.export_contracts`) and update `docs/components/modeling/user-guide.md` / `.agents/skills/opendv-modeling/SKILL.md` so `tests/docs/` passes.

---

## 5. Local Verification & PR Checklist

Run these checks from the repository root before opening or merging a PR touching `src/opendv/modeling/`:

```bash
# 1. Targeted modeling, verifier, Golden Journey E2E & CLI test suites
uv run pytest tests/modeling/ tests/verifier/ tests/e2e/ tests/cli/ -m "not live_provider" -o addopts="" -q

# 2. Architecture boundary, token ceiling (< 5,000 tok), mock, & LLM seam guards
uv run pytest tests/architecture/ -q

# 3. Doc-sync, relative markdown links, & CLI snippet validation
uv run pytest tests/docs/ -q

# 4. Schema / OpenAPI / CLI contract parity & closed ErrorCode AST check
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast

# 5. Static lint & type checking
uv run ruff check src tests scripts
uv run mypy src
```

> **Note on `test_mock_guards.py` & Live UAT:** Tests in `tests/architecture/test_mock_guards.py` enforce strict test-double boundaries—prefer real `:memory:` `DuckDbProverAdapter` execution over mocked provers whenever testing `verify_draft_vault` or `model_vault`. For end-to-end provider changes, run `pytest -m live_provider` against a real configured harness (`agy`, `claude-cli`, or `gemini`) in addition to the offline suite above.
