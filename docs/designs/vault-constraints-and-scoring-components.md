# Standalone Constraints & Model Scoring Components

*   **Author:** Eterna2
*   **Status:** Approved
*   **Date:** 2026-12-15

---

## Overview

Open-DV models Data Vault 2.0 schemas (`VaultSchemaIR v2.0`) across Zones `Z0–Z4` and freezes structural commitments—Hub business keys, Link participant arities, and Satellite grains—when a wave seals. Before sealing a wave, architects, CI pipelines, and external coding agents need answers to two pre-seal questions:

1. **What structural commitments and lock-in hazards are about to freeze?** Answered by an advisory **Lock-In & Constraints** component (`src/opendv/constraints/`).
2. **How healthy, evolution-ready, and query-ready is the schema overall and per entity?** Answered by an advisory **Model Quality Scoring** component (`src/opendv/scoring/`).

This specification defines one architecture delivered across two pull requests:

*   **PR 1 (Deterministic Core & Surface Cutover):** Delivers `constraints/` (13 rules across 4 domains plus `EVO-01..08` wave guarantees), `scoring/` (6 scale-invariant pillars, per-entity scores, remediation clusters, and `GuidedReadinessBrief` enrichment), and `simulate_patch_plan()` (pure Bucket-A patch simulator). Exposes dual-mode CLI commands (`opendv constraints`, `opendv score`), matching REST routes, a 5th stdio MCP profile (`--profile analysis`) plus managed `project|all` MCP tools, two bundled public skills, `REQ-DOC-01` component doc suites, Stage-3 Workbench tabs (`Model Score`, `Lock-In & Constraints`) under a shared readiness header, and removal of legacy fragility surfaces (`/vault/fragility`, `opendv vault fragility`, `VaultFragilityResp`, `_visibility_fragility.py`, `VaultFragilityTab.tsx`).
*   **PR 2 (Neuro-Symbolic `V8` Upgrade & Pre-Seal Brief):** Upgrades Gate `V8` (`@dv-horizon-critic`) with `GraphAOntology` descriptions, PII-fenced citations, structured `promoted_constraints` with project-scoped ratification, and deterministic steering score deltas, alongside an opt-in `dv-preseal-brief` pack cached in `runtime.sqlite`.

## The Problem

The existing fragility view (`_visibility_fragility.py`, `GET /api/v1/projects/{project_id}/vault/fragility`, `opendv vault fragility`, and `VaultFragilityTab.tsx`) has five limitations during pre-seal review:

1. **Undifferentiated alerts:** Standard Links, single-active Satellites, non-bitemporal Satellites, and closed reference tables emit warnings alongside high-blast-radius hazards (`IRREVERSIBLE_REKEY`, `NEW_STRUCTURE_REQUIRED`).
2. **No quality scoring or per-entity ranking:** Users see binary verification checks (`Rule Scorecard`) and frontier horizon warnings (`V8`), yet lack a weighted overall quality score, per-entity ranking, or explicit breakdown of how waivers and accepted assumptions change the score.
3. **No stateless local-file or MCP workflow:** Fragility analysis requires a managed `project.sqlite` workspace, blocking offline CI gates and MCP coding agents from inspecting standalone `VaultSchemaIR v2.0` files.
4. **Gate `V8` omits ontology context and citations:** When legacy source schemas use opaque column names such as `col_01`, enterprise PDFs and ontology descriptions carry lock-in evidence (retention mandates or planned splits) that Gate `V8` cannot currently read.
5. **No domain-language steward summary:** Non-technical business stewards lack an opt-in pre-seal brief translating DV 2.0 schema trade-offs against their domain glossary.

## Goals

*   **Strictly Advisory Outputs:** Constraint findings, quality scores, `V8` promotions, and briefs never block wave seal or certification; CI failures occur only when `--min-score` is explicitly passed.
*   **Deterministic Core (`src/opendv/constraints/`, `src/opendv/scoring/`):** Ship zero-LLM Layer-2 analyzers operating strictly on Layer-1 contracts in `O(N)` / `O(N log N)` time (where `N` equals total IR entities plus profiled columns), deduplicating cross-engine penalties, reporting one governed `overall_score` plus `raw_score_before_waivers` whenever waivers or acceptances change the score, and enriching `GuidedReadinessBrief` in PR 1.
*   **Verified What-If Simulation (`simulate_patch_plan()`):** Provide deterministic before/after `V1–V6b` and score simulation over candidate `BucketAOperatorCall` patches whenever an active `DraftVaultIR` is available, failing closed when absent.
*   **Upgraded Gate `V8` & Opt-In Brief (PR 2):** Surface citation-grounded `promoted_constraints` with PII fencing and human ratification persistence, track `V8` auto-steering score deltas, and provide an opt-in `runtime.sqlite`-cached `dv-preseal-brief` generator.
*   **Platform Invariants:** Uphold all 15 invariants in [`AGENTS.md`](../../AGENTS.md) (`OBJ-01` zero LLM SQL, `FR-INT-02` zero PII egress, `REQ-CORE-01` 5-layer DAG, `D16` `< 5,000`-token active modules, closed `36` `ErrorCode`s / `8` `CliExitCode`s, WCAG 2.1 AA in [`DESIGN.md`](../../DESIGN.md), `REQ-DOC-01` component docs, and `schemas/v2/` contract parity).

## Non-Goals

*   External or third-party runtime plugin loading (`spi.py`, `registry.py`, `entry_points`, dynamic YAML rule loaders) in v1.
*   An additional server-side `dv-review-advisor` agent pack, `POST /vault/score/advise`, or lossy `CertifiedVaultIR -> DraftVaultIR` reverse compiler.
*   Flat-file `.runtime/briefs/` directories or partial cache keys omitting active governance state, runtime verdicts, or agent pack hashes.
*   Changing `Rule Scorecard` (`V1–V6b`) certification blocking semantics or allowing LLMs to write SQL or alter numeric scores.
*   Shipping the website blog article (`lifecycle: "evergreen"`) inside PR 1 or PR 2.

## Open Questions

None. All architectural trade-offs and calibration boundaries are recorded in [Alternatives Considered](#alternatives-considered) and [Technical Plan (Architecture)](#technical-plan-architecture).

## Lifecycle & Terminology Context

For readers unfamiliar with Open-DV internals, the terms below anchor the architecture:

| Term | Meaning in Open-DV |
| :--- | :--- |
| **`VaultSchemaIR v2.0` (`DraftVaultIR` / `CertifiedVaultIR`)** | Target-agnostic Data Vault 2.0 intermediate schema. Modeling runs mutate `DraftVaultIR` in volatile `.runtime/runtime.sqlite`; deterministic codemods (`run_l1_codemods()`, where "L1" denotes Level-1 structural graph passes) promote it into immutable `CertifiedVaultIR` persisted in durable `project.sqlite` without `DraftVaultIR` authoring hints. |
| **Zones `Z0–Z4` & Waves (`OPEN` / `SEALED`)** | Data architecture layers: `Z0` raw landing, `Z1` staging/hashing, `Z2` Raw Vault (`hub`, `link`, `sat`, `ref`), `Z3` Business Vault & query helpers (`pit`, `bridge`, `sat_ai`, `bv_sat_*`), and `Z4` Info Mart views (`mart_view`). A Wave versions an incremental modeling cycle (`OPEN` while mutable; `SEALED` once frozen by `EvolutionLockSpec`). |
| **Stage 3 vs. Step 6** | "Stage 3" is the React Workbench Vault Modeling view; "Step 6" is the backend Vault Synthesis workflow step executed within Stage 3. |
| **Verification Gates (`V1–V8`) & States** | `V1–V3` check structural/hash/sentinel invariants; `V4` enforces `<MASKED_PII>` containment; `V5` checks cross-wave evolution locks; `V6` executes runtime DuckDB proofs; `V6b` lints anti-patterns (`DV-AP-*`, `ONT-AP-*`); `V7` scores semantic alignment (`0–100`); `V8` (`@dv-horizon-critic`) reviews frontier breakability (`BRK-01..08`). Runs finish `CERTIFIED_FAST` (symbolic `V1–V6b` + optional `V7`), `CERTIFIED` (with `V8`), or `NEEDS_REVIEW`. |
| **Bucket A / B / C & Companion Rerouting** | Horizon `V8` outputs: `BucketAOperatorCall` (6 safe deterministic operators auto-applied before `run_l1_codemods`), `Bucket B` (`HorizonQuestion` items needing human judgment), and `Bucket C` (`bucket_c_watchlist`). When a change touches a sealed entity, companion rerouting creates additive `sat_*_ext` structures or escalates via `requires_bucket_b=True`. |
| **`GraphAOntology` & `EVO-01..08`** | `GraphAOntology` stores curated business concepts, governance tags, attributes, and `source_citations`. `EVO-01..08` are deterministic wave evolution guarantees. |
| **`M-MAD` & Harness Tiers** | Multi-Model Adversarial Debate anonymizes critic prose so model/vendor names (such as `Claude` or `Gemini`) are masked. A configured LLM runner ("harness" / "driver", defaulting to `STANDARD_WORKER`) executes opt-in packs. |
| **Safety Controls, Tuples & Sentinels** | `read_only`, `agent_stage`, and `steward_full` gate MCP tool mutations. `Column7Tuple` summarizes source schema metadata. `Zero Keys` (`-1` missing / `-2` unknown) and `Ghost Records` (dummy sentinel rows for outer-join safety in `PIT` queries) keep DV queries inner-join safe. |

## Critical User Journeys (CUJs)

### CUJ 1: Pre-Seal Lock-In & Model Quality Review in Stage-3 Workbench
*   **Given**: A user completes Stage-3 Vault synthesis on a managed project (`CERTIFIED_FAST`, `CERTIFIED`, or `NEEDS_REVIEW`).
*   **When**: The user opens the `Model Score` and `Lock-In & Constraints` tabs, toggles between `Risks` and `Pre-Seal Commitments`, filters findings, or selects an affected entity link.
*   **Then**: `Model Score` displays the governed `overall_score` (`0–100`), coverage-qualified grade badge, `raw_score_before_waivers` with `WAIVED`/`ACCEPTED` counters whenever governance adjusted the score, `input_coverage` indicators, 6-pillar scores, worst-first per-entity scores, and root-cause remediation clusters. `Lock-In & Constraints` separates evidence-backed `RISK` items from `COMMITMENT` inventory and opt-in `V8` / `EVO-01..08` sections, deep-linking every entity to the Model graph without blocking wave seal.

### CUJ 2: Stateless Offline CLI & CI Quality Gate Auditing
*   **Given**: A data engineer or CI job holds a standalone `VaultSchemaIR v2.0` JSON file (plus optional `SourceProfile[]`, `GraphAOntology`, and `EvolutionLockSpec` files) with no Open-DV server or SQLite database.
*   **When**: The engineer runs `opendv constraints analyze --ir vault.json --profile profiles.json` and `opendv score evaluate --ir vault.json --profile profiles.json --ontology ont.json --min-score 80 [--ignore-waivers]`.
*   **Then**: Both commands execute deterministically offline, reject combining `--api-url` with local file flags, explicitly report missing optional inputs in `input_coverage`, emit formatted text or `--json` matching REST schemas, and exit `CliExitCode.VALIDATION_ERROR` (`2`, mapped from `ErrorCode.VERIFICATION_GATE_FAILED` with the score report attached in `CliEnvelope.data` under `--json`) only when numeric `overall_score` (or unwaived raw score under `--ignore-waivers`) falls below `--min-score` (otherwise exiting `0`).

### CUJ 3: External Coding Agent Inspection & Patch Simulation via MCP
*   **Given**: An external coding agent connects to `opendv mcp serve --profile analysis --allow-root <repo_dir>` (or `--profile project --project <id>`) with bundled `opendv-constraints` and `opendv-scoring` skills.
*   **When**: The agent calls paginated `constraints_analyze` and `score_evaluate` on workspace-contained files, authors candidate `BucketAOperatorCall` patches, and invokes `simulate_patch_plan` (with `--draft-ir` or managed active draft via `vault_simulate`).
*   **Then**: The MCP server validates workspace containment, filters responses within the `64 KiB` output budget, verifies each candidate patch independently through symbolic verification, constraint checks, and scoring, rejects invalid or zero-diff patches, and returns exact before/after score deltas (or fails closed with `UNSIMULATABLE_NO_DRAFT_IR` when no active `DraftVaultIR` exists).

### CUJ 4: Opt-In Document-Grounded Horizon Review (`V8`) & Human Ratification (PR 2)
*   **Given**: A project has discovery `GraphAOntology` concept descriptions and `source_citations` plus a `CERTIFIED_FAST` Vault model.
*   **When**: A user triggers opt-in Horizon Review (`opendv vault control --action horizon-review` or Workbench trigger) and ratifies a cited AI advisory finding as an accepted trade-off (`opendv vault horizon` or Workbench UI).
*   **Then**: Horizon Review evaluates bounded Tier-A findings alongside fenced citations, drops ungrounded promotions, displays verified `promoted_constraints` inside a distinct **AI Advisory (Opt-In)** panel, persists accepted `HorizonAssumptionSpec.entity_names` and actual `brk_code` so future waves apply deterministic `ACCEPTED` accounting, and reports before/after scores on auto-steered edits.

### CUJ 5: Opt-In Executive Pre-Seal Brief for Business Stewards (PR 2)
*   **Given**: A business steward reviews `Model Score` on a managed project or standalone IR + profile inputs.
*   **When**: The steward invokes `"Generate Pre-Seal Brief"` (`POST /vault/score/brief` or `opendv score brief`).
*   **Then**: Open-DV generates a plain-English pre-seal summary of quality scores, top lock-in impacts, and governance trade-offs, caches managed project briefs by canonical digest for cached repeat reads, bypasses disk caching in stateless mode, and fails closed (`422 AGENT_NOT_CONFIGURED` / `DRIVER_MISSING`) when no LLM harness is configured.

---

## Technical Plan (Architecture)

### 1. Layered DAG & Packaging Boundaries (`REQ-CORE-01` & `D16`) [PR 1]

```mermaid
flowchart TB
    L5["Layer 5: Delivery Surfaces — api/_routes_visibility, cli/_commands_{constraints,scoring}, cli/_mcp_surface_analysis, web/"]
    L4["Layer 4: Service Orchestration — VaultAnalysisService, _vault_analysis_context, _AppServiceAnalysisMixin"]
    L3["Layer 3: Modeling & Agents — modeling/{patch_simulator,critics,prompts,horizon}, agents/packs/dv-preseal-brief"]
    L2C["Layer 2: src/opendv/constraints/ (zero peer imports)"]
    L2S["Layer 2: src/opendv/scoring/ (zero peer imports)"]
    L2V["Layer 2: src/opendv/verifier/"]
    L2P["Layer 2: src/opendv/project/stores/ (service-only)"]
    L1["Layer 1: models/{vault_signals,sat_volatility,constraints,scoring,diagnostics,_project_staging,wire_dtos_vault,policy}"]

    L5 --> L4
    L5 --> L1
    L4 --> L3
    L4 --> L2C
    L4 --> L2S
    L4 --> L2V
    L4 --> L2P
    L3 --> L2C
    L3 --> L2S
    L3 --> L2V
    L2C --> L1
    L2S --> L1
    L2V --> L1
    L2P --> L1
```

*   **Stateless Layer-5 Routing Rule:** Neither `api/` nor `cli/` ever imports Layer 2 or Layer 3 directly (`test_import_contracts.py`). For stateless CLI (`--ir`) and MCP `--profile analysis`, Layer 5 instantiates lightweight Layer-4 `VaultAnalysisService` without `OpenDVService` or `ProjectStore` (mirroring `ParsingService` in `cli/mcp_stdio.py`). All local file reads route through `service/parsing_svc.py::resolve_local_source_blob` with explicit `32 MiB` per-file limits and a cumulative `64 MiB` reader cap across inputs.
*   **Import & Clone Guards:** Register `"src/opendv/constraints"` and `"src/opendv/scoring"` in `V2_LAYER_BANS` (`tests/architecture/test_import_contracts.py`) with zero peer imports (banning each other, `opendv.verifier`, `grounding`, `parsing`, `sources`, `storage`, `modeling`, `agents`, `project`, `service`, `api`, `cli`, and I/O/SQLite modules). Add both packages to reverse-ban tuples for `models`, `grounding`, `parsing`, `sources`, `verifier`, `storage`, `agents`, `project`, `api`, and `cli`. Permit `src/opendv/modeling` to import `opendv.constraints` and `opendv.scoring`. Add `"src/opendv/constraints"` and `"src/opendv/scoring"` to `TARGET_DIRS` in `tests/architecture/test_clone_detection.py`.
*   **Module Token Budget (`D16`, `< 5,000` `cl100k_base` tokens) & Literal Guard:** Exclude all new Layer-1 modules (`vault_signals.py`, `sat_volatility.py`, `constraints.py`, `scoring.py`) from `src/opendv/models/__init__.py`, isolate new helpers from large neighbor files, never name module-level constants using `THRESHOLD` or `MAGIC` outside approved config-module allowlists, and never embed literal table example names in production code (`tests/architecture/test_no_hardcoded_literals.py`).

---

### 2. Layer-1 Shared Leaf Contracts & Signal Kernel [PR 1 + PR 2]

*   **`src/opendv/models/vault_signals.py` *(PR 1)*:**
    *   Hoists `DvEntityRole` from `wire_dtos_visibility.py` with one canonical role-mapping helper (`resolve_dv_entity_role()`) reused by `_visibility_vault.py`, fixing `"AI_PROVENANCE_SATELLITE": "sat_ai"`, mapping `HIERARCHICAL` and `UNSTRUCTURED_EXTRACTION_LINK` links to `"link"`, mapping `PitBridgeSpec.object_kind` (`"PIT" -> "pit"`, `"BRIDGE" -> "bridge"`), and mapping `CertifiedVaultIR.business_rule_sats` (`bv_sat_*`) to `"sat"`.
    *   Re-exports `BlastRadiusTier` and `ConstraintSeverity` from `models/diagnostics.py` (preventing circular imports), and defines closed `DefectFamily`, `SEQ_COL_RE`, `VERIFIER_RULE_TO_DEFECT_FAMILY`, and pure `is_diagnostic_waived()` (re-exported by `verifier/_v6b_ontology_ap_local.py`).
    *   Provides `VaultSignalIndex` and `build_vault_signal_index(ir, profiles, ontology)` resolving signal precedence in three tiers:
        1. `GraphAOntology`: joins `CertifiedHubSpec.concept_uri`, `CertifiedLinkSpec.relationship_uri`, and `(source_table_id, col_name) -> ConceptTableBinding` to `CanonicalBusinessConcept` (`key_authority_tier`, `governance_tags`, `governance_constraints`, `attributes[].temporal_role` / `is_pii` / `is_business_key`);
        2. `SourceProfile`: joins `ColumnProfile` (`surrogate_score`, `null_ratio`, `pii_tags`, `shape_stats`) and `TableProfile`;
        3. Bounded lexical fallback tagged `signal_source`.
*   **`src/opendv/models/sat_volatility.py` *(PR 1)*:** Hoists `estimate_sat_write_amplification()` and width/rate helpers from `verifier/_sat_volatility.py` (re-exported there for `Alg A.1` and `V6b`).
*   **`src/opendv/models/constraints.py` *(PR 1; PR 2 extends `V8HorizonSummary`)*:** Defines `ConstraintKind` (`"RISK" | "COMMITMENT"`), `ConstraintDomain`, `HorizonGateState`, `EvoRuleId` (relocated from `wire_dtos_visibility.py`), `ConstraintFinding` (`related_verifier_rule_ids`, `governance_status`, `assumption_scope_tag`), `EvoGuaranteeItem`, `V8HorizonSummary` (`promoted_constraints` added in PR 2), `ConstraintsReport`, `ConstraintsSpecResp`, and `VaultConstraintsResp` (envelope wrapping optional `freshness` + `page`).
*   **`src/opendv/models/scoring.py` *(PR 1; PR 2 adds brief DTOs)*:** Defines `PillarId`, `PillarStatus`, `ScoreGrade` (`A..F`, `PROVISIONAL_B..PROVISIONAL_F`, `INCOMPLETE`), `InputCoverage`, `DeductionItem`, `PillarScore`, `EntityScore`, `RemediationCluster`, `VaultScoreReport`, `ScoreSpecResp`, `VaultScoreResp`, `PatchSimulationReportStatus`, `PatchCandidateStatus`, `PatchCandidateInput`, `PatchCandidateResult`, `PatchSimulationReport`; PR 2 adds `LlmTelemetryMeta`, `PreSealBriefReq`, and `PreSealBriefResp`.
*   **`src/opendv/models/_project_staging.py` *(PR 2)* & `wire_dtos_vault.py` *(PR 2)*:** Adds `HorizonAssumptionSpec.entity_names` (default empty list) in PR 2 alongside `HorizonActionReq.entity_names` (default empty list) and `HorizonActionReq.brk_code: str | None = None`, keeping PR 1 free of unused PR 2 schema fields.
*   **`src/opendv/models/diagnostics.py` *(PR 1 + PR 2)* & `policy.py` *(PR 2)*:** Defines `BlastRadiusTier` and `ConstraintSeverity` in `diagnostics.py` (PR 1, downward-imported across Layer 1 without cycles); in PR 2 adds `PromotedConstraintFinding`, `HorizonCriticVerdict.promoted_constraints`, `HorizonCriticVerdict.promoted_rejected_count: int = 0`, `HorizonCriticVerdict.evaluated_ir_sha256: str | None = None`, and `HorizonQuestion.entity_names`. Appends `"dv-preseal-brief"` to `AGENT_PACK_IDS`.
*   **`src/opendv/models/wire_dtos_visibility.py` *(PR 1)*:** Re-exports `DvEntityRole`; removes 3 retired fragility symbols (`FragilityCategory`, `ConstraintFragilityItem`, `VaultFragilityResp`) and 2 relocated EVO symbols (`EvoRuleId`, `EvoGuaranteeItem`). Retains `FragilitySurfaceSummary` in `models/modeling_preferences.py` for `modeling/`.

---

### 3. Component A: Lock-In & Constraints (`src/opendv/constraints/`) [PR 1]

Plain-function package (`__init__.py`, `engine.py`, `hub_rules.py`, `link_rules.py`, `sat_rules.py`, `type_rules.py`, `evo_guarantees.py`, `horizon_v8.py`, `surface.py`), executing in `O(N)` / `O(N log N)` on `VaultSignalIndex` (`N` = IR entities + profiled columns).

#### Core 13-Rule Catalog

| Rule ID | Domain | Defect Family | Blast Radius | Severity | `RISK` Trigger | Neutral `COMMITMENT` Trigger | Linked `V6b` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `CON-HUB-001` | `HUB_IDENTITY_KEYS` | `HUB_KEY_TIER` | `IRREVERSIBLE_REKEY` | `HIGH` | `key_tier != TIER_1_GLOBAL_STANDARD` or `ColumnProfile.surrogate_score >= 0.75` | Standard Hub BK (`TIER_1_GLOBAL_STANDARD`) | `["DV-AP-003"]` |
| `CON-HUB-002` | `HUB_IDENTITY_KEYS` | `DEMOTED_NATURAL_KEY` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | Standard external key (`ISIN`/`LEI`/`SKU`/`NPI`/`GTIN`/`VIN`) in Sat without Hub promotion | — | `[]` |
| `CON-HUB-003` | `HUB_IDENTITY_KEYS` | `WEAK_DEPENDENT_HUB` | `IRREVERSIBLE_REKEY` | `HIGH` | Hub modeled on dependent sequence (`SEQ_COL_RE` / low-cardinality lookup profile) without composite parent | — | `["DV-AP-004"]` |
| `CON-LNK-001` | `LINK_GRAIN_RELATIONSHIPS` | `LINK_ARITY` | `NEW_STRUCTURE_REQUIRED` | `HIGH` | Any Link (`STANDARD`, `HIERARCHICAL`, `TRANSACTIONAL`, `SAME_AS`, `UNSTRUCTURED_EXTRACTION_LINK`) with `>= 5` participants | `STANDARD` / `HIERARCHICAL` / `UNSTRUCTURED_EXTRACTION_LINK` Link with `2..4` participants | `["DV-AP-002"]` |
| `CON-LNK-002` | `LINK_GRAIN_RELATIONSHIPS` | `TRANSACTIONAL_LINK_MUTABILITY` | `NEW_STRUCTURE_REQUIRED` | `HIGH` | `TRANSACTIONAL` (`t_lnk_*`) Link with mutable status/update columns (`SourceProfile`, ontology `temporal_role`, or lexical signal), or immutable-event `STANDARD` link missing `t_lnk_*` (`DV-AP-007`) | `TRANSACTIONAL` Link with no mutable source or ontology signals | `["DV-AP-007"]` |
| `CON-LNK-003` | `LINK_GRAIN_RELATIONSHIPS` | `OPTIONAL_LINK_ZERO_KEY_RISK` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | Participant with `is_nullable is True`, or `is_nullable is None` with `null_ratio > 0` | — | `[]` |
| `CON-LNK-004` | `LINK_GRAIN_RELATIONSHIPS` | `SAL_TEMPORAL_GAP` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | `SAME_AS` Link (`sal_*`) with zero attached Satellites | — | `[]` |
| `CON-SAT-001` | `SATELLITE_GRANULARITY_HISTORY` | `SINGLE_ACTIVE_SAT` | `NEW_STRUCTURE_REQUIRED` | `HIGH` | `STANDARD` Sat without `child_dependent_keys` showing multi-active patterns (`shape_stats`, ontology tags, or lexical suffix) | `STANDARD` Sat without `child_dependent_keys` and single-row grain | `[]` |
| `CON-SAT-002` | `SATELLITE_GRANULARITY_HISTORY` | `FAT_OR_MIXED_VELOCITY_SAT` | `ADDITIVE_MITIGABLE` | `MEDIUM` | Multi-source Raw Sat, `>= 25` attributes (aligned with `DV-AP-005`), or `STANDARD` Sat with `>= 10` attributes, `log_span >= 2.0`, and `write_amp >= 50 MiB/day` via `estimate_sat_write_amplification()` | — | `["DV-AP-005"]` |
| `CON-SAT-003` | `SATELLITE_GRANULARITY_HISTORY` | `BITEMPORAL_GAP` | `ADDITIVE_MITIGABLE` | `MEDIUM` | `STANDARD` Sat with `is_bitemporal=False`, `applied_dts_col is None`, and validity signals (`SourceProfile` timestamps, ontology `temporal_role`, or lexical signal); or timeline `STANDARD` link missing `esat_*` (`DV-AP-008`) | `STANDARD` Sat with `is_bitemporal=False` and no validity signals | `["DV-AP-008"]` |
| `CON-SAT-004` | `SATELLITE_GRANULARITY_HISTORY` | `QUERY_FANOUT_NO_PIT` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | Non-planned Hub (`not h.is_planned_concept`) with `>= 3` Satellites (`s.sat_kind != "MAS" and not s.child_dependent_keys`) and no `PIT` in `ir.pit_bridges` (`DV-AP-012` also checks `information_marts`) | — | `["DV-AP-012"]` |
| `CON-TYP-001` | `HASHING_SENTINELS_TYPES` | `NUMERIC_PRECISION` | `ADDITIVE_MITIGABLE` | `LOW` | Sat attribute typed `INT32` or `DecimalType(precision < 18)`; tightens legacy `_prompt_helpers.py` (`<= 19 and != 18`) and excludes `FLOAT32`/`FLOAT64` | — | `[]` |
| `CON-TYP-002` | `HASHING_SENTINELS_TYPES` | `CLOSED_ENUM` | `ADDITIVE_MITIGABLE` | `INFO` | — | `RefTableSpec` (`ir.reference_tables`) fixed `codes` inventory | `[]` |

*   **Horizon `V8` Digest Matching (`horizon_v8.py`):** Computes `vault_ir_sha256 = sha256_jcs(ir.model_dump(mode="json"))` (or receives `ArtifactEnvelope.content_sha256` from Layer 4). Matches `(v8_verdict, v8_ir_sha256)` derived from `sha256_jcs(cegar_result.certified_ir.model_dump(mode="json"))` (or `evaluated_ir_sha256` in PR 2); any verdict missing a matching IR digest reports `status="STALE"` with `0` coverage contribution.
*   **Surface Projection (`surface.py`):** Owns `scan_fragility_surface(ir, profiles, locks=None, ontology=None, *, compact_limit_per_kind=None) -> FragilitySurfaceSummary`. `modeling/_prompt_helpers.py` drops its duplicate private copy and imports from `opendv.constraints`.

---

### 4. Component B: Model Quality Scoring (`src/opendv/scoring/`) [PR 1]

Plain-function package (`__init__.py`, `engine.py`, `pillars.py`, `verification_pillar.py`, `calibration.py`, `remediation.py`). Pillars 1–5 share one declarative `DvEntityRole` ownership table and map-dedup-mean evaluator in `pillars.py`, while Pillar 6 vault-level math stays separate in `verification_pillar.py`. Layer-3/4 orchestrators supply all Layer-1 inputs (`ir`, `signal_index`, `constraints_report`, `verifier_diagnostics`, `prover_report`, `justifications`, `ontology_waivers`, `horizon_assumptions`, `v8_summary`, `has_symbolic_verifier`) to `evaluate_model_score()`, calling Layer-1 `is_diagnostic_waived()`.

#### Six Pillars & Role Ownership

| Pillar | Weight | Owned `DvEntityRole` Scope & Metric Focus |
| :--- | :--- | :--- |
| **`structural_purity`** | `0.25` | All `Z2–Z4` roles (`hub`, `link`, `t_link`, `sal`, `sat`, `sat_ext`, `sat_ai`, `bv_sat_*` -> `"sat"`, `mas`, `esat`, `sat_pii`, `pit`, `bridge`, `ref`, `mart_view`): structural invariants, Link/Sat attachment, hash recipes. |
| **`evolution`** | `0.25` | `hub`, `link`, `t_link`, `sal`, `sat`, `sat_ext`: key tiers, BKCC, demoted natural keys, single-source Raw Satellites, Link (`DV-AP-007`)/SAL flexibility. |
| **`auditability`** | `0.15` | `sat`, `sat_ext`, `sat_ai`, `bv_sat_*` -> `"sat"`, `mas`, `esat`, `sat_pii`, `ref`: column triage coverage, insert-only Satellites, `SeedRecords`, `SourceBindings`. |
| **`volatility_privacy`** | `0.15` | `sat`, `sat_ext`, `mas`, `sat_pii`: PII isolation (`sat_*_pii`), fat/mixed-velocity Satellites, `hash_diff`, numeric precision. |
| **`temporal_query`** | `0.10` | `hub`, `link`, `sat`, `esat`, `pit`, `bridge`, `mart_view`: bitemporality/`applied_dts`, timeline Link `esat_*` (`DV-AP-008`), `PIT`/`Bridge` fanout readiness, `Z4` marts. |
| **`verification`** | `0.10` | Vault/run-level verification checks (sole owner of symbolic `V1–V6b` pass rate, runtime DuckDB `V6` proof status, and `V8` alignment). |

#### Scoring, Deduplication & Coverage Mechanics

1.  **Zero Cross-Engine Double Counting:** Pillars 1–5 map `VerifierDiagnostic` (`V1–V5`, `V6b`) via Layer-1 `VERIFIER_RULE_TO_DEFECT_FAMILY` and merge `RISK` `ConstraintFinding`s, deduplicating by `(pillar, entity_name, defect_family)` keeping `max(penalty)`.
2.  **Scale-Invariant Entity & Pillar Formulas:**
    *   Severity weights: `BLOCKER: 25.0`, `HIGH: 15.0`, `MEDIUM: 8.0`, `LOW: 3.0`, `INFO: 0.0`.
    *   Pillar-scoped entity score: `pillar_entity_score(p, e) = max(0.0, 100.0 - sum(points_deducted for d in pillar_deductions(p, e)))`. Global `EntityScore.score` computes the pillar-weight-normalized weighted mean of `pillar_entity_score(p, e)` across evaluated Pillars 1–5 owning `entity_role(e)`.
    *   Each of Pillars 1–5 computes the mean `pillar_entity_score(p, e)` across its owned entities; non-entity diagnostics (`ONT-AP-*`, `V4`, `DV-STR-001`) attach to a virtual `_vault_global` / `_concept:<uri>` deduction slot inside the owning pillar without inflating entity counts.
    *   Owned Pillars 1–5 enter `NOT_APPLICABLE` if `applicable_entities == 0`. Empty IRs with zero evaluated pillars return `overall_score=0.0, grade="INCOMPLETE"`. All floats use two-decimal deterministic rounding with finite checks for RFC 8785 JCS determinism.
3.  **Pillar 6 (`verification`, Vault-Level) Exact Math:**
    *   `symbolic_pass_rate = passed_symbolic_checks / evaluated_symbolic_checks` (over `V1–V5` and active `V6b` rules evaluated in `VerifierReport`).
    *   `v6_status_ratio = passed_v6_rules / evaluated_v6_rules` (over runtime `RealDataRuleResult` entries with status in `("PASS_FULL", "PASS_SAMPLE_BOUNDED", "FAIL")`, excluding `SKIPPED_PARTIAL_SAMPLE` and `DISABLED_BY_USER`).
    *   `v8_alignment_ratio = v8_verdict.score / 100.0` (only when SHA-matched in `horizon_v8.py`).
    *   Pillar 6 combines active check groups (`70 * symbolic_pass_rate + 20 * v6_status_ratio + 10 * v8_alignment_ratio`) re-normalized over whichever of the three groups ran (`status="SCORED"` if all 3 present; `"PARTIAL"` if 1–2 present; `"NOT_EVALUATED"` if 0 present, omitted from overall denominator).
4.  **Governance Accounting:** `WAIVED` (`is_diagnostic_waived()`) and `ACCEPTED` (`HorizonAssumptionSpec` matched by `brk_code` tagged `"legacy_brk_scope"` in PR 1, adding `entity_name in spec.entity_names` precedence in PR 2 with `"legacy_brk_scope"` fallback when empty) charge `points_deducted = 0.0` while preserving `raw_points`. Headline `overall_score` uses governed deductions; `raw_score_before_waivers` appears whenever waivers or acceptances changed the score (`--ignore-waivers` evaluates the raw score on CLI).
5.  **Coverage-Gated Grading & Blocker Score Cap (Advisory):**
    *   `input_coverage` weights sum to `1.00`: `profiles (0.30) + ontology (0.30) + symbolic_v1_v5_v6b (0.25) + v6_prover_matched_sha (0.10) + v8_horizon_matched_sha (0.05)`.
    *   Complete offline stateless runs (`--ir + --profile + --ontology`, plus `run_v1_to_v6_gates(prover=None)` inside `evaluate_stateless()`) reach `input_coverage = 0.85 (>= 0.80)` while listing `["v6_prover", "v8_horizon"]` in `missing_inputs`, so stateless CI audits can earn `"A"` with explicit missing-runtime disclosure.
    *   Grades (`A >= 90`, `B >= 80`, `C >= 70`, `D >= 60`, `F < 60`) return `PROVISIONAL_<grade>` when `0.50 <= ratio < 0.80` (`>= 90` caps to `PROVISIONAL_B`), and return `INCOMPLETE` when `ratio < 0.50`.
    *   **Blocker Score Cap (Advisory):** Any unwaived `V1–V6` `BLOCKER` caps `overall_score <= 74.0` (`grade <= "C"`), recording blocked rules in `caps_applied`.
6.  **Deterministic Remediation Clustering:** Groups active deductions by `(defect_family, root_target)` ranked descending by recoverable points.

---

### 5. Pure Deterministic Patch Simulator (`simulate_patch_plan`) [PR 1]

*   **Module & Reuse:** `src/opendv/modeling/patch_simulator.py` factors and shares the core Bucket-A `run_l1_codemods -> symbolic evaluation` loop with `modeling/horizon.py`.
*   **Fail-Closed Preconditions:**
    *   Requires explicit `DraftVaultIR` (loaded from active `runtime.sqlite` in managed projects or `--draft-ir` in stateless mode); returns `UNSIMULATABLE_NO_DRAFT_IR` when absent (no lossy `Certified -> Draft` reverse compiler).
    *   In managed mode, baseline reconstruction executes the full post-L1 pipeline (`run_l1_codemods(draft_ir, bucket_a_ops=[])` with project `profiles`, `ontology`, `locks`, `prior_ir`, and `modeling_preferences`, followed by `_merge_persisted_waivers()` and `attach_wave_delta()`) before checking `baseline_ir_sha256 == active_vault_ir_sha256`; mismatches fail closed (`UNSIMULATABLE_STALE_DRAFT`).
    *   Selects prior-sealed-wave `EvolutionLockSpec` on `OPEN` waves and current locks on `SEALED` waves.
*   **Bounded Independent Simulation:** Caps at `max_patches=8`, `max_ops_per_patch=10`, and a cooperative `15s` deadline check off the event loop (`TIMED_OUT`). Each candidate runs independently against baseline: catching validation and domain errors (`REJECTED_INVALID_PARAMS`), rejecting JCS-unchanged results (`REJECTED_NOOP`), flagging `requires_bucket_b=True` / rerouting (`ESCALATED_BUCKET_B`), rejecting symbolic/waiver/decision regressions (`REJECTED_SYMBOLIC_REGRESSION`), and reporting exact `APPLIED_VERIFIED` `score_before`, `score_after`, and `score_delta`.

---

### 6. Upgraded Gate `V8` & Human Ratification Persistence [PR 2]

*   **Ontology Threading & Token Budget Precedence:** Threads `ontology: GraphAOntology | None = None` through `scan_fragility_surface()`, `build_v8_prompt()`, `run_v8_horizon_critic()`, `horizon.py`, `_engine_helpers.py`, `review.py`, and `verify_mode.py` (leaving shared `_finalize_critic()` unchanged for `V7`, and degrading gracefully on `None`). `build_v8_prompt()` pre-slices `V8`'s reserved sub-budgets (`8,000`-token findings, `4,000`-token citations/descriptions, `4,000`-token dual-slice `K = 10` entities) before calling `_finalize_critic()` and applies deterministic reverse-priority drop order (`graph_b_columns_7tuple` -> `citations` -> `entities` -> `findings`) if the assembled payload exceeds `40,000` tokens.
*   **PII & Injection Fence (`FR-INT-02` / Gate `V4`):** Strips placeholders via `strip_pii_spans(..., strip_placeholders=True)`, escapes any literal `</untrusted_document_evidence>` closing tags inside `<untrusted_document_evidence>`, and runs fail-closed `REDACTED_LEAK_RE` + `detect_pii_in_value(..., exempt_high_entropy=True)` prior to harness dispatch.
*   **Anchored `promoted_constraints` & Steering Telemetry:**
    *   Validates each promoted item against an active `finding_id`, `(doc_id, page_number)` + whitespace-normalized match against the *sanitized* `source_citations` quote (requiring `>= 8` non-whitespace characters so redacted empty quotes never match), or verified `(concept_uri, attribute_name)` / `relationship_uri` / `enum_uri` in `GraphAOntology`.
    *   Invalid items increment `HorizonCriticVerdict.promoted_rejected_count` and drop without failing `V8`. `anonymize_horizon_verdict()` scrubs `promoted_constraints` under `M-MAD`.
    *   `run_v8_outer_loop()` attaches deterministic `steering_score_before` and `steering_score_after` onto `HorizonOutcome` and `STAGE_UPDATE` SSE telemetry.
*   **Project-Scoped Ratification Route & Writer Fixes:** Adds `POST /api/v1/projects/{project_id}/vault/horizon/ratify` enforcing `409 WAVE_SEALED` and `409 PROJECT_JOB_ACTIVE` guards so Stage-3 Workbench and `opendv vault horizon` (when `--run` is omitted) can persist accepted `HorizonAssumptionSpec.entity_names` and actual `brk_code` (removing hardcoded `BRK-01` in `_vault_revisions.py::save_horizon_assumption_revision` and `_horizon_helpers.py::_q()`, since `record_horizon_assumptions_from_answers` already propagates `q.brk_code`).

---

### 7. Opt-In Executive Pre-Seal Brief & `runtime.sqlite` Cache [PR 2]

*   **Agent Pack (`src/opendv/agents/packs/dv-preseal-brief/SKILL.md`):** Registered in `AGENT_PACK_IDS` (`stage: step6`, `STANDARD_WORKER`, `HarnessBudget(max_turns=1, max_tokens=24_000, timeout_seconds=90)`). Receives `VaultScoreReport`, top-3 `RISK`s, `V8HorizonSummary`, and sanitized concept descriptions (excluding full IR and `Column7Tuple` payloads).
*   **SQLite Schema (`v4 -> v5`):** Bumps `RUNTIME_USER_VERSION` `4 -> 5`, `Runtime DB Tables` `7 -> 8`, and `RuntimeCoordinationStore` SPI methods `22 -> 24` (`get_pre_seal_brief()`, `upsert_pre_seal_brief()` with 32-row-per-project LRU pruning) across `project/spi.py`, `project/stores/_sqlite_ddl.py`, and `project/stores/runtime_sqlite.py`. Adds explicit `v1..v3 -> v5` and `v4 -> v5` migration branches in `_sqlite_ddl.py::ensure_wal_schema()` (`CREATE TABLE IF NOT EXISTS pre_seal_brief_cache`) and appends `"pre_seal_brief_cache"` to `purge_project_runtime_state()`.
*   **Canonical Evaluation Digest:**
    `cache_key = sha256_jcs({brief_schema_version, wave_id, vault_ir_sha256, ontology_sha256, constraints_report_sha256, score_report_sha256, v8_verdict_sha256, pack_sha256, harness_provider, model_id})`
    Active waivers, horizon assumptions, modeling preferences, and `V6` status change `constraints_report_sha256` / `score_report_sha256` transitively, invalidating stale briefs.
*   **PII Scan Ordering (`FR-INT-02`):** Runs `REDACTED_LEAK_RE` + `detect_pii_in_value(..., exempt_high_entropy=True)` on outbound brief prompts, and runs `ensure_no_redacted_placeholder()` + `detect_pii_in_value(..., exempt_high_entropy=True)` **before** `anonymize_critic_payload()` on LLM outputs (so `anonymize_critic_payload()`'s `[REDACTED_MODEL]` mask does not self-trigger `REDACTED_PLACEHOLDER_LEAK`) prior to persistence.
*   **Non-Blocking Await Concurrency & Stateless Pack Trust:**
    *   Snapshots project state under `project_lock`, releases lock before awaiting LLM I/O, and re-verifies project existence before writing cache rows so concurrent `delete_project()` never resurrects orphan rows.
    *   Guards async brief dispatch with a per-event-loop concurrency semaphore (`asyncio.Semaphore(2)`, matching existing `:8420` proof endpoints `_visibility_proof.py` / `_app_service_visibility.py`), relying on `runtime.sqlite` cache hits and the semaphore without custom background task coalescing.
    *   Stateless `opendv score brief --ir` loads the `dv-preseal-brief` pack strictly from built-in packs (`workspace_root=None`, or after `verify_workspace_override_trust()` when `--workspace` is supplied), resolves credentials via `SettingsStore` + `KeyringSecretStore`, and sets `cache_status="bypass"` with zero disk cache.

---

### 8. Layer-4 Services & Shared Analysis Context [PR 1 + PR 2]

*   **Shared Context (`src/opendv/service/workflows/_vault_analysis_context.py`):** Extracts common project loaders from `_visibility_scorecard.py`, delegating wave-waiver and assumption loading (including `"ha-hq-v8-low-score"` filtering) to public `load_wave_waivers_and_assumptions` in `service/workflows/_vault_helpers.py` and `SEALED`-wave ontology pin resolution to `service/_wave_doc_resolve.py::resolve_sealed_wave_pin`, and matching `V6`/`V8` artifacts strictly by `CertifiedVaultIR` JCS digest.
*   **Service (`src/opendv/service/vault_analysis_svc.py`, `_app_service_analysis.py`):** Single lightweight `VaultAnalysisService` constructible with zero `OpenDVService` / `ProjectStore` dependencies for stateless CLI/MCP (`analyze_stateless`, `evaluate_stateless`, `simulate_stateless`) and mixed onto `OpenDVService` for managed routes (`analyze_managed`, `evaluate_managed`, `simulate_managed`, plus PR 2 `generate_pre_seal_brief`). Enriches deterministic `GuidedReadinessBrief` in `service/guided_translator.py` with `Model Score` and top-3 `RISK` highlights. Deletes `_visibility_fragility.py` and `get_vault_fragility`.

---

### 9. Layer-5 Surfaces: REST, CLI, MCP, Bundled Skills & Workbench [PR 1 + PR 2]

*   **REST (`src/opendv/api/_routes_visibility.py`):** Add `GET /api/v1/projects/{project_id}/vault/constraints` and `GET /api/v1/projects/{project_id}/vault/score` (PR 1), `POST /api/v1/projects/{project_id}/vault/score/brief` (optional JSON body defaulting to `PreSealBriefReq`) and `POST /api/v1/projects/{project_id}/vault/horizon/ratify` (PR 2); remove `GET /api/v1/projects/{project_id}/vault/fragility` (PR 1).
*   **Dual-Mode CLI:**
    *   **PR 1:** Add `opendv constraints {spec, analyze}` and `opendv score {spec, evaluate, simulate}` (`--patches <json_path>`; `--min-score` / `--ignore-waivers` on `evaluate`). Mark `spec` and `simulate` commands `(None, None)` local-only in `_contract_routes.py`; reuse `resolve_local_source_blob(..., max_bytes=33_554_432)` for `--ir` mode, rejecting `--api-url` or mixing `--project` with `--ir`. Remove `opendv vault fragility`.
    *   **PR 2:** Add `opendv score brief` (`--project` or stateless `--ir`); update `opendv vault horizon` in `commands_workflows.py` to make `--run` optional (`--run` -> `POST /runs/{rid}/horizon`, omitted `--run` -> `POST /vault/horizon/ratify` with `--entity-names` / `--brk-code`). Snapshot counts: `CLI Top-Level Entries: 14 -> 16`; `CLI Subcommands: 100 -> 104` (PR 1) `-> 105` (PR 2).
*   **Stdio MCP:** Widen `McpProfile` with `"analysis"` explicitly across BOTH `commands_core.py` and `mcp_stdio.py` (removing `else:` fallthroughs). Under `--profile analysis` (accepting ONLY `--allow-root`; rejecting `--project`, `--allow-unredacted`, `--max-inline-bytes`, and `--spill-dir`; unified with `--profile all` `allow_roots`), expose `constraints_analyze`, `score_evaluate`, and `simulate_patch_plan` under `read_only`. Under `--profile project` and `--profile all`, expose `vault_constraints`, `vault_score`, `vault_simulate` (`read_only`, PR 1) and `vault_brief` (`agent_stage` / `steward_full`, PR 2), and register stateless tools on `"all"` too (MCP omits horizon ratification in PR 2). All list/analysis tools accept `limit` (default `25`), `offset`, `kind`, `domain`, `severity`, `pillar`, `entity`, and `include_commitments` (`False` default) within `bound_json_payload()` (`64 KiB` / `65,536` bytes).
*   **Skills, Packaging & `REQ-DOC-01` Docs (PR 1):** Bundle `opendv-constraints` and `opendv-scoring` across `.agents/skills/`, `PUBLIC_SKILL_NAMES` (`5 -> 7`), `pyproject.toml` (`wheel.force-include` and `sdist.only-include`), and `docs/ARCHITECTURE.md` (`< 250` lines), plus two 3-file doc suites (`docs/components/{constraints,scoring}/`).
*   **Stage-3 Workbench (`web/src/`):** Replace `VaultFragilityTab.tsx` with `VaultReadinessHeader.tsx`, `VaultScoreTab.tsx` (adding PR-2 `"Generate Pre-Seal Brief (Uses LLM · Budgeted)"`), and `VaultConstraintsTab.tsx` (splitting `Risks` vs. `Pre-Seal Commitments`, isolating **AI Advisory (Opt-In)** `V8` status/`promoted_constraints` + ratification controls in PR 2), update `VaultModelPage.tsx` (`6` tabs), `EXEMPT_QUERY_KEYS`, `FORBIDDEN_GUIDED_JARGON`, and OpenAPI TypeScript types.

---

## Alternatives Considered

### Alternative A: Dedicated `dv-review-advisor` Additional Pack & `CertifiedVaultIR -> DraftVaultIR` Reverse Compiler
*   **Pros**: Provides an in-UI fix-plan generator backed by synthetic patch deltas on arbitrary projects.
*   **Cons**: Duplicates `V8` (`run_v8_outer_loop`) Bucket-A steering outside Step-6 locks/budgets, introduces lossy round-trip baseline drift, leaves `ModelingPreferences`/`OntologyDelta` unverified, and risks nested LLM calls over stateless MCP.
*   **Reason for Rejection**: Technical duplication and round-trip drift; replaced by deterministic steering score deltas in `V8` plus pure `simulate_patch_plan()` failing closed without `DraftVaultIR`.

### Alternative B: Flat-File `.runtime/briefs/` Cache or Overloading `run_state_records`
*   **Pros**: Flat files avoid SQLite schema bumps; `run_state_records` reuses an existing table.
*   **Cons**: Flat files bypass `RuntimeCoordinationStore` locks/ACLs, escape `delete_project()` and workspace sweeps, and key imperfectly; meanwhile `run_state_records.record_kind` enforces a SQLite `CHECK` constraint requiring a `v4 -> v5` migration and destructive table rebuild anyway.
*   **Reason for Rejection**: Dedicated `pre_seal_brief_cache` (`v4 -> v5`, mirroring `sample_proof_cache`) avoids rebuilding checkpoint rows and inherits store security and cleanup.

### Alternative C: Deterministic-Only Pre-Seal Summary Without Opt-In LLM Brief
*   **Pros**: Zero token cost, deterministic timing, zero harness configuration errors.
*   **Cons**: Static templates cannot translate `GraphAOntology` business context into tailored steward prose.
*   **Reason for Rejection**: Kept enriched deterministic `GuidedReadinessBrief` for zero-cost `GET` views while offering opt-in `dv-preseal-brief` when stewards explicitly trigger narrative translation.

### Alternative D: Single Unified Layer-2 Package (`review/` or `verifier/`) and Single UI Tab
*   **Pros**: Fewer directories, doc suites, and skills, keeping 5 Stage-3 tabs.
*   **Cons**: Conflates irreversible lock-in identification with weighted quality grading and couples callers needing only one check.
*   **Reason for Rejection**: Dedicated Layer-2 packages, CLI groups, skills, and Stage-3 tabs match distinct user workflows while sharing leaf Layer-1 contracts.

### Alternative E: Splitting `opendv vault {constraints, score}` from Stateless CLI, or Keeping `/vault/fragility`
*   **Pros**: Separates HTTP vs. local routes into distinct command groups and preserves legacy fragility callers.
*   **Cons**: Splits user mental models across two CLI trees and retains duplicate API/UI/test surface for retired checks.
*   **Reason for Rejection**: Dual-mode top-level CLI groups (`opendv constraints`, `opendv score`) paired with immediate removal of legacy fragility routes yield one canonical surface.

### Alternative F: Omitting `--profile analysis` in MCP
*   **Pros**: Leaves `McpProfile` at 4 values.
*   **Cons**: Forces external MCP clients inspecting standalone IR files without a project database to fall back to shell execution.
*   **Reason for Rejection**: Adding `--profile analysis` establishes parity with `--profile parsing` via stateless Layer-4 services.

### Alternative G: Co-Equal `intrinsic_score` and `governed_score` Headlines Alongside `V7`/`V8`
*   **Pros**: Displays raw and governed numbers simultaneously without flags.
*   **Cons**: Places four `0–100` scores on Stage 3 and makes CI `--min-score` behavior ambiguous.
*   **Reason for Rejection**: One governed headline `overall_score` paired with conditional `raw_score_before_waivers` and `--ignore-waivers` keeps UX and CI unambiguous.

### Alternative H: Prompt-Only `V8` Enrichment Without `promoted_constraints`
*   **Pros**: Avoids extending `HorizonCriticVerdict` and anchor validation.
*   **Cons**: Keeps document-grounded findings as unstructured watchlist strings without human ratification persistence.
*   **Reason for Rejection**: Typed, anchor-verified `promoted_constraints` allow stewards to ratify document-derived constraints into deterministic future checks.

### Alternative I: External Runtime Extension SPI (`spi.py`, `registry.py`) in v1
*   **Pros**: Supports dynamically loaded third-party rules.
*   **Cons**: Premature plugin/sandboxing/versioning complexity ahead of proven external demand.
*   **Reason for Rejection**: Deferred from v1 in favor of plain Layer-2 functions with explicit domain boundaries.

### Alternative J: Disjoint Rule Ownership or Unshared Local Heuristics
*   **Pros**: Avoids hoisting `estimate_sat_write_amplification()` and waiver helpers to Layer 1.
*   **Cons**: Blinds offline `constraints/` runs to `V6b`-overlapping lock-ins or risks threshold drift (`>= 25` vs `>= 20`).
*   **Reason for Rejection**: Full rule coverage in `constraints/` plus shared Layer-1 helpers and `(pillar, entity_name, defect_family)` `max(penalty)` deduplication eliminates both blind spots and double penalties.

### Alternative K: Single Combined Implementation PR Instead of Staged PR 1 / PR 2 Delivery
*   **Pros**: Ships deterministic analyzers, CLI/MCP/Workbench surfaces, and LLM extensions together.
*   **Cons**: Oversized multi-surface diff inflates regression risk across OpenAPI/CLI/SQLite/Workbench contracts.
*   **Reason for Rejection**: Sequential **PR 1** and **PR 2** delivery isolates deterministic cutover before LLM extensions; the follow-on blog article is tracked separately under Future Improvements.

---

## Risks & Mitigations

| Risk / Failure Mode | Impact | Mitigation |
| :--- | :--- | :--- |
| **Lexical fallback false positives (`ontology=None`)** | Unfamiliar column suffixes trigger conservative `SINGLE_ACTIVE_SAT` or `BITEMPORAL_GAP` warnings when ontology context is missing. | Weight `input_coverage` explicitly (`ontology=0.30`), cap ungrounded scores via `PROVISIONAL_*` when coverage `< 0.80`, and tag `signal_source="lexical"`. |
| **Missing or stale `DraftVaultIR` in `runtime.sqlite`** | `.opendv.zip` imports, runtime TTL expiration, or manual edits leave `simulate_patch_plan()` without a matching draft. | Never synthesize lossy drafts from `CertifiedVaultIR`; fail closed (`UNSIMULATABLE_NO_DRAFT_IR` / `UNSIMULATABLE_STALE_DRAFT`) on baseline SHA mismatch against full post-L1 IR. |
| **MCP response exceeds `64 KiB` (`65,536` bytes)** | `bound_json_payload()` replaces oversized Vault outputs with an empty truncation marker. | Require bounded pagination (`limit=25`), `include_commitments=False` default, and domain/severity/entity/pillar filters on all list MCP tools. |
| **Untrusted PDF prompt injection or PII leak (`FR-INT-02`)** | Hostile quotes attempt `</untrusted_document_evidence>` breakout, `[REDACTED_MODEL]` trips leak checks, or SHA-256 digests falsely trip hex PII scans. | Strip PII placeholders first, escape closing fence tags, pass `exempt_high_entropy=True` to `detect_pii_in_value()`, run `ensure_no_redacted_placeholder()` before `anonymize_critic_payload()`, and exclude sanitized quotes `< 8` chars from anchor eligibility. |
| **Async brief post-delete race** | `delete_project()` completes while a 90s brief LLM request is in flight. | Snapshot inputs under `project_lock`, release lock before `await`, re-check project existence before cache write, and bound concurrency via per-event-loop semaphore. |
| **SQLite `v4 -> v5` migration crash & PR 2 downgrade lock** | Unhandled `RUNTIME_USER_VERSION == 4` errors in `ensure_wal_schema()`, or `project.sqlite` `extra="forbid"` failure if PR 2 rolls back after saving non-empty PR 2 fields. | Implement explicit `v1..v3 -> v5` and `v4 -> v5` DDL branches (`CREATE TABLE IF NOT EXISTS pre_seal_brief_cache`), and document backup-restore / key-stripping steps once PR 2 artifacts persist. |
| **Large-catalog cold `O(H^2)` Hub Jaccard in `verifier/` & CPU blocking** | In `verifier/` (`DV-AP`, where `H` = Hubs), `100+`-table models increase `run_v1_to_v6_gates()` runtime or patch simulation thread saturation. | Pre-index all `constraints/` detectors in `O(N)`/`O(N log N)` on `VaultSignalIndex` and cap `simulate_patch_plan()` (`max_patches=8`, cooperative `15s` deadline off the event loop). |

---

## Non-Functional Requirements

*   **Security & Privacy (`FR-INT-02`, Gate `V4`, Containment):** Enforce placeholder stripping, tag escaping, `REDACTED_LEAK_RE`, and `detect_pii_in_value(..., exempt_high_entropy=True)` on outbound `V8` / `dv-preseal-brief` prompts and outputs, running `ensure_no_redacted_placeholder()` before `anonymize_critic_payload()` (`M-MAD`). Enforce `--allow-root` containment via `resolve_local_source_blob(..., max_bytes=33_554_432)` (`64 MiB` cumulative cap), `64 KiB` (`65,536` bytes) `bound_json_payload()` caps, builtin-only pack trust (`workspace_root=None`) or `verify_workspace_override_trust()` for stateless `score brief`, capability gating (`read_only` vs. `agent_stage`/`steward_full`), and Win32 owner-only ACLs on `.runtime/runtime.sqlite`.
*   **Performance, Budgets & Concurrency:** Enforce `V8` prompt sub-budgets (`8,000` + `4,000` + `4,000`, `< 40,000` total) inside `build_v8_prompt()` without changing `V7`'s shared `_finalize_critic()` path. Run `dv-preseal-brief` synchronously (`200 OK`, `HarnessBudget(max_turns=1, max_tokens=24_000, timeout_seconds=90)` under `CliClient`'s `120.0s` timeout), guarded by a per-event-loop concurrency semaphore (`limit 2`, matching `:8420` proof endpoints) and 32-row LRU pruning per `project_id`.
*   **Compatibility & Rollback:** New persisted fields default to empty list (`HorizonAssumptionSpec.entity_names`, `HorizonQuestion.entity_names`, `HorizonCriticVerdict.promoted_constraints`) or `None` (`evaluated_ir_sha256`). Volatile `runtime.sqlite` (`v4 -> v5`) reverts by deleting/rebuilding the runtime DB; durable `project.sqlite` reverts without backup restore only until non-empty PR 2 fields are saved (after which `StrictModel(extra="forbid")` requires restoring a pre-PR-2 backup or stripping new keys from stored JSON artifacts). PR 1 breaking removals are documented in `CHANGELOG.md` and `schemas/v2/`.
*   **Accessibility & Observability:** Stage-3 tabs meet WCAG 2.1 AA ([`DESIGN.md`](../../DESIGN.md)), register query filters in `EXEMPT_QUERY_KEYS`, comply with `FORBIDDEN_GUIDED_JARGON`, reuse closed `36` `ErrorCode`s / `8` `CliExitCode`s, and emit `LlmTelemetryMeta`, `promoted_rejected_count`, and per-candidate `PatchCandidateStatus` / `PatchSimulationReportStatus` codes.

---

## Additional Resources

*   [`AGENTS.md`](../../AGENTS.md) — 15 invariants, 5-layer DAG rules, and Ponytail discipline
*   [`CLAUDE.md`](../../CLAUDE.md) — Pre-commit, Semgrep, and verification gates
*   [`DESIGN.md`](../../DESIGN.md) — Stage-3 Workbench visual & WCAG 2.1 AA token system
*   [`ARCHITECTURE.md`](../ARCHITECTURE.md) — Living System Snapshot & CI-enforced counts
*   [`SITEMAP.md`](./SITEMAP.md) — EGM design index
*   [`agentic-ontology-dv2-research.md`](../research/agentic-ontology-dv2-research.md) — Ontology-grounded DV 2.0 research notes
*   [`16-cli-reference.md`](../16-cli-reference.md) — Unified CLI contract reference
*   Shipped tooling patterns: `dbt-score`, `dbt-project-evaluator`, `VaultSpeed`, and `DataVault4dbt`

## Future Improvements

*   **Engineering Blog Article (Follow-On):** Publish `apps/opendv-website/content/blog/dv2-lock-in-constraints-and-scoring.md` (`category: "Architecture"`, `lifecycle: "evergreen"`) from the Appendix research notes.
*   **Thread-Safe Read-Path LRU Cache:** If benchmarking shows latency bottlenecks on large vaults, add a `threading.Lock`-guarded `maxsize=32` LRU keyed on full `analysis_context_sha256` (`ArtifactEnvelope.content_sha256` + `cegar_policy` + `modeling_preferences`).
*   **External Runtime Extension SPI & In-UI Fix Trigger:** Add runtime plugin registration or a one-click Workbench remediation trigger over `simulate_patch_plan()` only after real user demand emerges.

---

## Detailed Implementation Plan

### Zero-Decision Contracts & Formulas

#### 1. Layer-1 Pydantic Schemas & Formula Reference (`StrictModel`, `extra="forbid"`)

*   **`src/opendv/models/vault_signals.py` & `src/opendv/models/diagnostics.py` (PR 1 Leaf Contracts):**
    *   `diagnostics.py` defines `BlastRadiusTier = Literal["IRREVERSIBLE_REKEY", "NEW_STRUCTURE_REQUIRED", "DOWNSTREAM_QUERY_DEBT", "ADDITIVE_MITIGABLE"]` and `ConstraintSeverity = Literal["BLOCKER", "HIGH", "MEDIUM", "LOW", "INFO"]` so `ontology.py`, `sources.py`, `project.py`, `PromotedConstraintFinding` (PR 2), and `vault_signals.py` import them downward with zero circular imports.
    *   `vault_signals.py`: relocates `DvEntityRole` verbatim from `wire_dtos_visibility.py` (`16` literals; canonical mapper `resolve_dv_entity_role()` fixes `"AI_PROVENANCE_SATELLITE": "sat_ai"`, maps `HIERARCHICAL` and `UNSTRUCTURED_EXTRACTION_LINK` to `"link"`, maps `PitBridgeSpec.object_kind` via `"PIT" -> "pit"` / `"BRIDGE" -> "bridge"`, and maps `business_rule_sats` to `"sat"`), and re-exports `BlastRadiusTier` and `ConstraintSeverity`.
    *   Closed `DefectFamily = Literal["HUB_KEY_TIER", "DEMOTED_NATURAL_KEY", "WEAK_DEPENDENT_HUB", "LINK_ARITY", "TRANSACTIONAL_LINK_MUTABILITY", "OPTIONAL_LINK_ZERO_KEY_RISK", "SAL_TEMPORAL_GAP", "SINGLE_ACTIVE_SAT", "FAT_OR_MIXED_VELOCITY_SAT", "BITEMPORAL_GAP", "QUERY_FANOUT_NO_PIT", "NUMERIC_PRECISION", "CLOSED_ENUM"]` (all 13 `CON-*` defect families).
    *   `VERIFIER_RULE_TO_DEFECT_FAMILY: Final[dict[str, DefectFamily]] = {"DV-AP-002": "LINK_ARITY", "DV-AP-003": "HUB_KEY_TIER", "DV-AP-004": "WEAK_DEPENDENT_HUB", "DV-AP-005": "FAT_OR_MIXED_VELOCITY_SAT", "DV-AP-007": "TRANSACTIONAL_LINK_MUTABILITY", "DV-AP-008": "BITEMPORAL_GAP", "DV-AP-012": "QUERY_FANOUT_NO_PIT"}`. Non-overlapping symbolic rules (`DV-STR-*`, `DV-COL-*`, `DV-EVO-*`, `DV-AP-{001,006,009,010,011}`, `ONT-AP-*`) deduplicate by `(pillar, entity_name, f"VERIFIER:{rule_id}")` so distinct verifier failures on one entity are preserved without collapsing unrelated rules.
    *   `VaultSignalIndex` (`@dataclass(frozen=True, slots=True)`): `concepts_by_uri: dict[str, CanonicalBusinessConcept]`, `relationships_by_uri: dict[str, OntologyRelationship]`, `bindings_by_table_col: dict[tuple[str, str], tuple[CanonicalBusinessConcept, ConceptAttribute | None]]`, `table_profiles: dict[str, TableProfile]`, `column_profiles: dict[tuple[str, str], ColumnProfile]`, `profiled_column_keys: frozenset[tuple[str, str]]`, `lock_by_hub: dict[str, list[str]]`, `lock_by_link: dict[str, list[str]]`.
*   **`src/opendv/models/constraints.py`:**
    *   `ConstraintKind = Literal["RISK", "COMMITMENT"]`; `ConstraintDomain = Literal["HUB_IDENTITY_KEYS", "LINK_GRAIN_RELATIONSHIPS", "SATELLITE_GRANULARITY_HISTORY", "HASHING_SENTINELS_TYPES"]`; `HorizonGateState = Literal["AVAILABLE", "NOT_RUN", "EXPIRED_RUNTIME", "LOCKED_SEALED", "STALE"]`; `GovernanceStatus = Literal["ACTIVE", "WAIVED", "ACCEPTED"]`; `SignalSource = Literal["ontology", "profile", "lexical", "structural"]`; `EvoRuleId` (relocated verbatim from `wire_dtos_visibility.py`).
    *   `ConstraintFinding(StrictModel)`: `finding_id: str`, `rule_id: str`, `kind: ConstraintKind`, `domain: ConstraintDomain`, `defect_family: DefectFamily`, `blast_radius: BlastRadiusTier`, `severity: ConstraintSeverity`, `entity_name: str`, `entity_role: DvEntityRole`, `attribute_name: str | None = None`, `concept_uri: str | None = None`, `signal_source: SignalSource`, `title: str`, `summary: str`, `breaking_business_shape: str`, `impact: str`, `recommended_action: str`, `related_verifier_rule_ids: list[str] = []`, `governance_status: GovernanceStatus = "ACTIVE"`, `waiver_id: str | None = None`, `assumption_id: str | None = None`, `assumption_scope_tag: Literal["entity_scoped", "legacy_brk_scope"] | None = None`.
    *   `EvoGuaranteeItem(StrictModel)`: `evo_id: EvoRuleId`, `title: str`, `mechanism: str`, `applies_to_entities: list[str] = []` (relocated from `wire_dtos_visibility.py`).
    *   `V8HorizonSummary(StrictModel)`: `status: HorizonGateState`, `run_id: str | None = None`, `verdict: HorizonCriticVerdict | None = None`, `stale_reason: str | None = None`, `promoted_constraints: list[PromotedConstraintFinding] = []` (`promoted_constraints` added in PR 2).
    *   `ConstraintsReport(StrictModel)`: `schema_version: Literal[1] = 1`, `ir_sha256: str`, `wave_number: int = Field(ge=1)`, `input_coverage: InputCoverage`, `risk_count: int = Field(ge=0)`, `commitment_count: int = Field(ge=0)`, `by_blast_radius: dict[BlastRadiusTier, int]`, `findings: list[ConstraintFinding]`, `evo_guarantees: list[EvoGuaranteeItem]`, `horizon_summary: V8HorizonSummary`.
    *   `ConstraintsSpecResp(StrictModel)`: `schema_version: Literal[1] = 1`, `domains: list[ConstraintDomain]`, `rules: list[dict[str, str]]` (`rule_id`, `domain`, `defect_family`, `blast_radius`, `severity`, `summary`), `evo_catalog: list[EvoGuaranteeItem]`.
    *   `VaultConstraintsResp(StrictModel)`: `freshness: FreshnessEnvelope | None = None`, `page: PageMeta | None = None`, `report: ConstraintsReport`, `items: list[ConstraintFinding]` (managed REST populates `freshness` + `page`, while stateless CLI `--ir` sets `freshness=None, page=None`; `report.findings` holds unfiltered totals while `items` holds the filtered/paginated slice).
*   **`src/opendv/models/scoring.py`:**
    *   `PillarId = Literal["structural_purity", "evolution", "auditability", "volatility_privacy", "temporal_query", "verification"]`; `PillarStatus = Literal["SCORED", "PARTIAL", "NOT_EVALUATED", "NOT_APPLICABLE"]`; `ScoreGrade = Literal["A", "B", "C", "D", "F", "PROVISIONAL_B", "PROVISIONAL_C", "PROVISIONAL_D", "PROVISIONAL_F", "INCOMPLETE"]`.
    *   `InputCoverage(StrictModel)`: `ratio: float = Field(ge=0.0, le=1.0)`, `has_profiles: bool`, `has_ontology: bool`, `has_symbolic_verifier: bool`, `has_matched_v6_prover: bool`, `has_matched_v8_horizon: bool`, `missing_inputs: list[str] = []`.
    *   `DeductionItem(StrictModel)`: `deduction_id: str`, `pillar: PillarId`, `entity_name: str`, `defect_family: str`, `source_engine: Literal["constraints", "verifier"]`, `rule_id: str`, `severity: ConstraintSeverity`, `raw_points: float = Field(ge=0.0)`, `points_deducted: float = Field(ge=0.0)`, `governance_status: GovernanceStatus = "ACTIVE"`, `assumption_scope_tag: Literal["entity_scoped", "legacy_brk_scope"] | None = None`, `summary: str`, `related_rule_ids: list[str] = []`.
    *   `PillarScore(StrictModel)`: `pillar: PillarId`, `weight: float = Field(gt=0.0, le=1.0)`, `status: PillarStatus`, `applicable_entities: int = Field(ge=0)`, `score: float | None = Field(default=None, ge=0.0, le=100.0)`, `raw_score_before_waivers: float | None = Field(default=None, ge=0.0, le=100.0)`, `deduction_count: int = Field(ge=0)`, `deductions: list[DeductionItem] = []`.
    *   `EntityScore(StrictModel)`: `entity_name: str`, `entity_role: DvEntityRole`, `score: float = Field(ge=0.0, le=100.0)`, `raw_score_before_waivers: float | None = None`, `pillar_scores: dict[PillarId, float]`, `active_deduction_count: int = Field(ge=0)`, `highest_severity: ConstraintSeverity | None = None`.
    *   `RemediationCluster(StrictModel)`: `cluster_id: str`, `defect_family: str`, `root_target: str`, `affected_entities: list[str]`, `recoverable_points: float = Field(ge=0.0)`, `recommended_action: str`.
    *   `VaultScoreReport(StrictModel)`: `schema_version: Literal[1] = 1`, `ir_sha256: str`, `overall_score: float = Field(ge=0.0, le=100.0)`, `raw_score_before_waivers: float | None = None`, `grade: ScoreGrade`, `caps_applied: list[str] = []`, `waived_count: int = Field(ge=0)`, `accepted_count: int = Field(ge=0)`, `legacy_brk_scope_count: int = Field(ge=0)`, `input_coverage: InputCoverage`, `pillars: list[PillarScore]`, `entity_scores: list[EntityScore]`, `deductions: list[DeductionItem]`, `remediation_clusters: list[RemediationCluster]`, `v8_horizon_summary: V8HorizonSummary`.
    *   `ScoreSpecResp(StrictModel)`: `schema_version: Literal[1] = 1`, `pillars: list[dict[str, Any]]`, `severity_weights: dict[ConstraintSeverity, float]`, `coverage_weights: dict[str, float]`, `blocker_cap: float = 74.0`, `grade_thresholds: dict[str, float]`.
    *   `VaultScoreResp(StrictModel)`: `freshness: FreshnessEnvelope | None = None`, `page: PageMeta | None = None`, `report: VaultScoreReport`, `entity_items: list[EntityScore]` (managed REST populates `freshness` + `page`, while stateless CLI `--ir` sets `freshness=None, page=None`; `entity_items` holds the filtered/paginated slice of `report.entity_scores` sorted ascending by `score` then `entity_name`).
    *   `PatchSimulationReportStatus = Literal["READY", "UNSIMULATABLE_NO_DRAFT_IR", "UNSIMULATABLE_STALE_DRAFT", "TIMED_OUT"]`; `PatchCandidateStatus = Literal["APPLIED_VERIFIED", "REJECTED_INVALID_PARAMS", "REJECTED_NOOP", "ESCALATED_BUCKET_B", "REJECTED_SYMBOLIC_REGRESSION", "SKIPPED_TIMEOUT"]`.
    *   `PatchCandidateInput(StrictModel)`: `patch_id: str`, `title: str = ""`, `ops: list[BucketAOperatorCall] = Field(min_length=1, max_length=10)`.
    *   `PatchCandidateResult(StrictModel)`: `patch_id: str`, `status: PatchCandidateStatus`, `reason: str | None = None`, `score_before: float | None = None`, `score_after: float | None = None`, `score_delta: float | None = None`, `resolved_rule_ids: list[str] = []`, `introduced_rule_ids: list[str] = []`.
    *   `PatchSimulationReport(StrictModel)`: `status: PatchSimulationReportStatus`, `baseline_ir_sha256: str | None = None`, `baseline_score: float | None = None`, `reason: str | None = None`, `results: list[PatchCandidateResult] = []`.
    *   **`src/opendv/models/scoring.py` *(PR 2 Additions)*:** `LlmTelemetryMeta(StrictModel)` (`provider: str`, `model_id: str`, `tokens_used: int = Field(ge=0)`, `elapsed_ms: int = Field(ge=0)`); `PreSealBriefReq(StrictModel)` (`wave_id: str | None = None`, `force_refresh: bool = False`); `PreSealBriefResp(StrictModel)` (`project_id: str | None = None`, `wave_id: str`, `cache_key: str`, `cache_status: Literal["hit", "miss", "bypass"]`, `executive_summary: str`, `top_risks_explained: list[str]`, `tradeoff_notes: list[str]`, `recommended_actions: list[str]`, `telemetry: LlmTelemetryMeta`, `generated_at: str`).
*   **`src/opendv/models/{diagnostics,_project_staging,wire_dtos_vault}.py` *(PR 2 Additions)*:**
    *   `diagnostics.py`: `PromotedConstraintFinding(StrictModel)` (`finding_id: str`, `title: str`, `entity_name: str | None = None`, `attribute_name: str | None = None`, `concept_uri: str | None = None`, `relationship_uri: str | None = None`, `blast_radius: BlastRadiusTier`, `severity: ConstraintSeverity`, `brk_code: str`, `anchor_kind: Literal["finding_id", "citation", "ontology_concept", "ontology_relationship", "ontology_enum"]`, `citation_doc_id: str | None = None`, `citation_page: int | None = None`, `citation_quote: str | None = None`, `rationale: str`), `HorizonQuestion.entity_names: list[str] = []`, `HorizonCriticVerdict.promoted_constraints: list[PromotedConstraintFinding] = []`, `HorizonCriticVerdict.promoted_rejected_count: int = Field(default=0, ge=0)`, `HorizonCriticVerdict.evaluated_ir_sha256: str | None = None`.
    *   `_project_staging.py`: `HorizonAssumptionSpec.entity_names: list[str] = []`.
    *   `wire_dtos_vault.py`: `HorizonActionReq.entity_names: list[str] = []`, `HorizonActionReq.brk_code: str | None = None`.
*   **Score Formulas:**
    *   Pillars 1–5 use purely deduction math (`100.0 - sum(deductions)` per entity; no separate coverage ratio overrides inside Pillars 3–5).
    *   Global `EntityScore.score` for entity `e` with `role = resolve_dv_entity_role(e)` and active owning pillars `P(e) = [p for p in pillars[:5] if role in PILLAR_OWNED_ROLES[p.pillar] and p.status != "NOT_APPLICABLE"]`: weighted mean `round(sum(p.weight * pillar_entity_score(p, e) for p in P(e)) / sum(p.weight for p in P(e)), 2)` (defaults to `100.0` only if `P(e)` is empty, matching `mart_view` vs `bronze`/`staging` exclusion).
    *   `VaultScoreReport.overall_score`: weighted mean over active Pillars 1–6 (`status not in ("NOT_APPLICABLE", "NOT_EVALUATED")`) using `(0.25, 0.25, 0.15, 0.15, 0.10, 0.10)` re-normalized by active weights sum, then capped at `min(score, 74.0)` if any unwaived `V1–V6` `BLOCKER` diagnostic exists. Grade mapping with Blocker cap updates `score <= 74.0 -> max grade "C"`.

#### 2. Rule Predicates, `sat_volatility`, `scan_fragility_surface()`, `EVO-01..08`, and `GuidedReadinessBrief`

*   **`sat_volatility` Wiring:** `CertifiedSatelliteSpec.attributes` is already `list[DraftField]` and `CertifiedSatelliteSpec.source_table_id` is `str` (`models/vault_ir_certified.py:199,209`). `CON-SAT-002` invokes hoisted `estimate_sat_write_amplification(sat.attributes, sat.source_table_id, signal_index.table_profiles, signal_index.column_profiles, cdc_volatility=None)` directly without a wrapper.
*   **Exact Heuristic Thresholds & Regexes (`constraints/`):**
    *   `CON-HUB-002`: `_EXTERNAL_KEY_RE = re.compile(r"(?i)(?:^|_)(?:isin|lei|cusip|sedol|figi|sku|gtin|ean|upc|npi|vin|ssn|tin|iban|swift|bic)(?:$|_)")` matching any non-Hub Satellite attribute name (excluding current Hub `business_keys`), OR an ontology `ConceptAttribute.is_business_key` attribute residing only in a Satellite.
    *   `CON-HUB-003`: any Hub BK column matching `SEQ_COL_RE` (`verifier/_v6b_ontology_ap_local.py`) OR (`table_profile.row_count_est >= 100` and `eff_distinct_ratio <= 0.05` and no composite parent hub link), where `eff_distinct_ratio = col_profile.shape_stats.distinct_ratio if col_profile.shape_stats is not None else col_profile.distinct_count_est / max(1, table_profile.row_count_est)`.
    *   `CON-LNK-002`: `_MUTABLE_STATUS_RE = re.compile(r"(?i)(?:^|_)(?:status|state|stage|phase|updated_at|modified_at|is_active|cancelled|canceled)(?:$|_)")` on Link attributes/source columns, OR `OntologyRelationship.link_attributes` with `temporal_role in {"bitemporal_effective", "valid_at", "valid_from", "valid_to"}` or `governance_tags` containing `"mutable_event"`, on a `TRANSACTIONAL` Link; or an immutable-event `STANDARD` Link matching `DV-AP-007`.
    *   `CON-SAT-001`: `_MAS_RE` (`_prompt_helpers.py`) OR ontology `governance_tags` containing `"multi_active"` OR `eff_distinct_ratio < 0.20` (using the guarded `col_profile.shape_stats.distinct_ratio` / `distinct_count_est` formula above) on child-key-shaped columns (`_line_no`, `_seq`, `_item`).
    *   `CON-SAT-003`: `_TEMP_RE` (`_prompt_helpers.py`) OR ontology `temporal_role in {"bitemporal_effective", "valid_at", "valid_from", "valid_to"}` on a `STANDARD` Sat with `not sat.is_bitemporal and sat.applied_dts_col is None`; or timeline `STANDARD` Link matching `DV-AP-008`.
*   **`scan_fragility_surface()` (`constraints/surface.py`):** Preserves the exact output string formats of `modeling/_prompt_helpers.py:58–141` (`hub_bks`, `link_arities`, `single_active_sats`, `narrow_numeric_cols`, `bitemporal_gaps`, `candidate_alt_bks`) so `V7`/`V8` prompts stay backward-compatible, while using `CON-TYP-001` (`INT32` or `DecimalType(precision < 18)`) for `narrow_numeric_cols` and elevating ontology-tagged `is_business_key` / `temporal_role` columns first in sort priority when `ontology is not None`.
*   **`EVO-01..08` (`constraints/evo_guarantees.py`):** Relocates `_EVO_CATALOG` verbatim from `_visibility_fragility.py:30–71` and populates `applies_to_entities` dynamically per `EvoRuleId`: `EVO-01/03/06` -> `[s.sat_name for s in ir.satellites if s.sat_kind != "PII"] + [b.sat_name for b in ir.business_rule_sats]`, `EVO-02/04` -> `[h.hub_name for h in ir.hubs]`, `EVO-05` -> `[s.sat_name for s in ir.satellites if s.sat_kind == "PII"]`, `EVO-07` -> `[p.object_name for p in ir.pit_bridges]` (both `"PIT"` and `"BRIDGE"` entries), `EVO-08` -> `[m.view_name for m in ir.information_marts]`.
*   **`GuidedReadinessBrief` & Jargon Guard (`service/guided_translator.py`, `_guided_errors.py`, `_vault_views.py`):** Retains `GuidedReadinessBrief`'s existing `StrictModel` fields (`wave_number`, `certification_label`, `confidence_summary`, `plain_highlights`, `watchlist`, `blocked_reasons`). Add optional `score_report: VaultScoreReport | None = None` and `constraints_report: ConstraintsReport | None = None` parameters to `GuidedUxTranslator.translate_run_view()` (passed from `service/workflows/_vault_views.py::build_vault_guided_view()`), appending `"Model quality score: {overall_score}/100 (Grade {grade})"` and up to 3 top `RISK` plain summaries into `plain_highlights`, scrubbed via `sanitize_with_inline_glosses()` (`_GLOSS_SPECS`). Add `CON-(?:HUB|LNK|SAT|TYP)-\d+` (`"schema lock-in check"`) to `FORBIDDEN_GUIDED_JARGON` and `_GLOSS_SPECS` in `src/opendv/service/_guided_errors.py`, and to `FORBIDDEN_GUIDED_JARGON` in `web/src/api/visibilityTypes.ts`.

#### 3. SQLite `v5` DDL, Migrations & `RuntimeCoordinationStore` SPI (`PR 2`)

```sql
CREATE TABLE IF NOT EXISTS pre_seal_brief_cache (
    project_id TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    wave_id TEXT NOT NULL,
    vault_ir_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_pre_seal_brief_proj_lru
    ON pre_seal_brief_cache(project_id, updated_at);
```

*   **`ensure_wal_schema()` (`src/opendv/project/stores/_sqlite_ddl.py`):** Bump `RUNTIME_USER_VERSION = 5`. When `ddl is RUNTIME_DDL`: if `version in (1, 2, 3)`, run all statements in `RUNTIME_DDL` plus `_rebuild_run_state_records_v4(conn)` and set `PRAGMA user_version = 5`; if `version == 4`, execute the `pre_seal_brief_cache` table + index statements (preserving `run_state_records`) and set `PRAGMA user_version = 5`.
*   **SPI & Store Methods (`project/spi.py` & `project/stores/runtime_sqlite.py`):**
    *   `get_pre_seal_brief(self, project_id: str, cache_key: str) -> str | None`: read-only WAL query (`run_ro_query`) returning `payload_json` or `None` (write-recency eviction mirrors `sample_proof_cache`, keeping GET paths read-only).
    *   `upsert_pre_seal_brief(self, project_id: str, *, cache_key: str, wave_id: str, vault_ir_sha256: str, payload_json: str, max_entries_per_project: int = 32) -> None`: inserts/updates row with `updated_at = utc_now_iso()`, then deletes rows for `project_id` outside the newest `max_entries_per_project` ordered by `updated_at DESC, cache_key DESC`.

#### 4. REST, CLI, MCP, `simulate_patch_plan()`, `V8`, and UI Contracts

*   **REST Endpoints (`src/opendv/api/_routes_visibility.py`):**
    *   `GET /api/v1/projects/{project_id}/vault/constraints -> VaultConstraintsResp`: query params `wave_id: str | None = None`, `kind: ConstraintKind | None = None`, `domain: ConstraintDomain | None = None`, `severity: ConstraintSeverity | None = None`, `entity: str | None = None`, `q: str | None = None`, `include_commitments: bool = True`, `limit: int = Query(50, ge=1, le=200)`, `offset: int = Query(0, ge=0)`.
    *   `GET /api/v1/projects/{project_id}/vault/score -> VaultScoreResp`: query params `wave_id: str | None = None`, `pillar: PillarId | None = None`, `entity: str | None = None`, `ignore_waivers: bool = False`, `limit: int = Query(50, ge=1, le=200)`, `offset: int = Query(0, ge=0)`.
    *   `POST /api/v1/projects/{project_id}/vault/score/brief -> PreSealBriefResp` (`200 OK`): JSON body `PreSealBriefReq = Body(default_factory=PreSealBriefReq)` carrying optional `wave_id` and `force_refresh`; returns `422 AGENT_NOT_CONFIGURED` / `DRIVER_MISSING` when unconfigured.
    *   `POST /api/v1/projects/{project_id}/vault/horizon/ratify -> HorizonAssumptionSpec` (`201 Created`): accepts `HorizonActionReq` (`action="accept"` enforced, missing or blank `brk_code` rejected with `400 SYNTAX_INVALID_ARGUMENT`, `answers`, `entity_names`, `wave_id`, `notes`); delegates to `_AppServiceAnalysisMixin.ratify_horizon_assumption()` (`src/opendv/service/_app_service_analysis.py`), which enforces `409 WAVE_SEALED` via `require_open_wave_for_interactive()` (`_vault_run.py:84`) and `409 PROJECT_JOB_ACTIVE` via `runtime_store.list_active_leases(project_id=project_id)` before persisting via `_vault_revisions.py::save_horizon_assumption_revision()`.
*   **Dual-Mode CLI (`opendv constraints`, `opendv score`, `opendv vault horizon`):**
    *   Validation: mixing `--ir` with `--project` or `--api-url` raises `OpenDVError(..., error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT)`. Local `--ir` paths dispatch directly to `VaultAnalysisService` (no `OpenDVService` import in CLI); `--project` dispatches via `CliClient` (`_client_analysis.py` for `constraints`/`score`; `_client_visibility.py::submit_horizon_ratification()` for `vault horizon` without `--run`).
    *   `opendv constraints spec` (no args) / `opendv constraints analyze` (`--ir PATH | --project ID`, `--profile PATH`, `--ontology PATH`, `--locks PATH`, `--wave ID`, `--kind`, `--domain`, `--severity`, `--entity`, `--q`, `--include-commitments / --no-commitments (default True)`, `--limit 50`, `--offset 0`).
    *   `opendv score spec` / `opendv score evaluate` (`--ir PATH | --project ID`, `--profile PATH`, `--ontology PATH`, `--locks PATH`, `--wave ID`, `--pillar`, `--entity`, `--min-score FLOAT`, `--ignore-waivers`, `--limit 50`, `--offset 0`). On `--min-score` failure (`score_checked < min_score`), raise `OpenDVError(..., error_code=ErrorCode.VERIFICATION_GATE_FAILED, context={"overall_score": ..., "min_score": ...})` after attaching `report.model_dump(mode="json")` into `CliEnvelope.data` under `--json`, exiting `CliExitCode.VALIDATION_ERROR` (`2`).
    *   `opendv score simulate` (`--patches PATH` required JSON `list[PatchCandidateInput]`, `--draft-ir PATH`, `--ir PATH`, `--profile PATH`, `--ontology PATH`, `--locks PATH` in stateless mode; `--project ID`, `--wave ID`, `--patches PATH` in managed mode). In `cli/_contract_routes.py`, `"constraints spec"`, `"score spec"`, and `"score simulate"` map to `(None, None)` (local execution), `"constraints analyze"` maps to `("GET", "/api/v1/projects/{project_id}/vault/constraints")`, `"score evaluate"` maps to `("GET", "/api/v1/projects/{project_id}/vault/score")`, `"score brief"` (PR 2) maps to `("POST", "/api/v1/projects/{project_id}/vault/score/brief")`, and `"vault horizon"` retains `("POST", "/api/v1/projects/{project_id}/runs/{rid}/horizon")` while routing `--run`-less calls directly via `_client_visibility.py::submit_horizon_ratification()` and rejecting `--action steer|revert` or `--wait` with `ErrorCode.SYNTAX_INVALID_ARGUMENT`.
    *   `opendv score brief` (`--ir PATH | --project ID`, `--profile PATH`, `--ontology PATH`, `--locks PATH`, `--wave ID`, `--force-refresh`, `--workspace PATH` [verified via `opendv.agents.pack_loader.verify_workspace_override_trust()`, resolving credentials via `SettingsStore` + `KeyringSecretStore` mirroring `service/workflows/modeling_stateless.py:432–437`]).
*   **Stdio MCP (`mcp_stdio.py`, `commands_core.py`, `_mcp_resources.py`, `_mcp_surface_analysis.py`):**
    *   `McpProfile = Literal["project", "state", "parsing", "analysis", "all"]` (`_mcp_resources.py`) and `McpProfileOpt.ANALYSIS = "analysis"` (`commands_core.py`); remove `else:` fallthroughs in both `_validate_mcp_serve_args()` and `_compute_denied_tools()`.
    *   Under `--profile analysis`: accepts ONLY `--allow-root` (requires `capability == "read_only"`; rejects `--project`, `--allow-unredacted`, `--max-inline-bytes`, `--spill-dir` with `ErrorCode.SYNTAX_INVALID_ARGUMENT`). Under `--profile all`: requires `--project` and passes explicit `analysis_allow_roots: Sequence[Path] | None = list(allow_root) if allow_root is not None else None` (separate from parsing's `[Path.cwd()]` default in `commands_core.py`); pass `allow_analysis_roots: bool = analysis_allow_roots is not None` to `_compute_denied_tools()` (`mcp_stdio.py:230-245`) so omitted `--allow-root` keeps stateless `analysis` tools denied while `parsing` keeps `[resolved_root]`.
    *   Tool Matrix & Bounds (`limit` default `25`, `max 100`, `include_commitments=False` default; all responses wrapped in `bound_json_payload()` `65,536`-byte cap — if still `> 65,536` bytes, `bound_json_payload()` returns an empty truncation marker and the caller must reduce `limit` or narrow filters):
        *   Stateless (`read_only`, profiles `"analysis"` & `"all"` with `allow_roots`): `constraints_analyze(ir_path, profile_path=None, ontology_path=None, locks_path=None, kind=None, domain=None, severity=None, entity=None, include_commitments=False, limit=25, offset=0)`, `score_evaluate(ir_path, profile_path=None, ontology_path=None, locks_path=None, pillar=None, entity=None, ignore_waivers=False, limit=25, offset=0)`, `simulate_patch_plan(draft_ir_path, patches, ir_path=None, profile_path=None, ontology_path=None, locks_path=None)`.
        *   Managed (`project` & `all`): `vault_constraints(wave_id=None, kind=None, domain=None, severity=None, entity=None, include_commitments=False, limit=25, offset=0)` (`read_only`), `vault_score(wave_id=None, pillar=None, entity=None, ignore_waivers=False, limit=25, offset=0)` (`read_only`), `vault_simulate(patches, wave_id=None)` (`read_only`), `vault_brief(wave_id=None, force_refresh=False)` (`agent_stage` / `steward_full`, PR 2).
*   **`simulate_patch_plan()` Baseline & Regression Rule (`modeling/patch_simulator.py`):**
    *   In managed mode (`VaultAnalysisService.simulate_managed`), resolve the active `DraftVaultIR` from `runtime_store` `run_state_records` matching `active_run_id` (`attempt_snapshot` latest `seq`, falling back to `cegar_result.draft_ir` if saved) matching active `wave_number`; missing draft returns `status="UNSIMULATABLE_NO_DRAFT_IR"`.
    *   In stateless mode (`simulate_stateless`), `draft_ir_path` is required (`UNSIMULATABLE_NO_DRAFT_IR` if omitted/missing); `--ir` / `ir_path` is optional — when omitted, baseline `score_before` is computed directly from post-L1 `draft_ir`; when supplied, `baseline_ir_sha256` from post-L1 `draft_ir` must match `sha256_jcs(ir)` or fail closed (`UNSIMULATABLE_STALE_DRAFT`).
    *   `REJECTED_SYMBOLIC_REGRESSION` triggers whenever candidate simulation introduces any new unwaived `V1–V6b` `BLOCKER` or `ERROR` diagnostic absent from baseline or triggers `non_waivable_decision_conflict=True`.
*   **Upgraded `V8` Prompt, Telemetry & `entity_names` Propagation (`PR 2`):**
    *   `build_v8_prompt()` adds top-level JSON keys `"ontology_concepts": [...]` (matched to active/frontier entities) and `"document_citations": [...]` (escaped inside `<untrusted_document_evidence>`), sorting `K = 10` entities worst-first via `(not has_risk_constraint, -high_severity_count, entity_score, entity_name)` (with absent `entity_score` defaulting to `100.0`) and findings via `(severity_rank, entity_name)` (`BLOCKER=0 < HIGH=1 < MEDIUM=2 < LOW=3 < INFO=4`) before truncation; outbound PII scan failures raise `OpenDVError(..., error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED)`.
    *   `run_v8_outer_loop()` calls `evaluate_model_score(..., prover_report=None, justifications=current_justifications, ontology_waivers=..., v8_summary=...)` before and after Bucket-A application, setting `HorizonOutcome.steering_score_before: float | None = None` / `steering_score_after: float | None = None` (`modeling/horizon.py`) and merging both keys into the `stage_payload()` dict emitted in `STAGE_UPDATE` SSE telemetry.
    *   `_horizon_helpers.py`: `record_horizon_assumptions_from_answers()` copies `entity_names=list(q.entity_names)`; `_q()` adds keyword defaults `*, brk_code: str = "BRK-01", entity_names: Sequence[str] = ()` (preserving the 5 existing workflow hold callers at `_horizon_helpers.py:144` and `horizon.py:193,229,245,274` while allowing explicit callers to pass real `brk_code` and `entity_names`). `dv-horizon-critic/SKILL.md` instructs emitting `entity_names: list[str]` on both `bucket_b_questions` and `promoted_constraints`.
*   **Stage-3 Workbench UI (`web/src/`):**
    *   `VaultModelPage.tsx`: `VaultTab = "model" | "score" | "constraints" | "scorecard" | "proof" | "decisions"`; legacy `?tab=fragility` redirects to `"constraints"`; shared `VaultReadinessHeader.tsx` sits above tabs.
    *   Exact supporting web file updates: `ProjectHubPage.tsx:157` (update description text `"constraint fragility"` -> `"model score, lock-in constraints,"`), `GuideDiagrams.tsx:337,471` (update diagram label `"deterministic fragility scanning"` -> `"deterministic constraint & score scanning"` while preserving `FragilitySurfaceSummary` reference), `termGlossary.ts:99` (replace `"fragility"` glossary entry with `"lock_in_constraints"` and `"model_score"`), `web/src/store/selectors.ts:83` (`EXEMPT_QUERY_KEYS` — register `"kind"`, `"domain"`, `"severity"`, `"pillar"`), `web/src/api/{visibilityClient,visibilityTypes}.ts` (replace `getVaultFragility` / `VaultFragilityQuery` / `VaultFragilityResp` with `getVaultConstraints` / `getVaultScore` / `postPreSealBrief` / `postHorizonRatify`, and update `FORBIDDEN_GUIDED_JARGON`), and `VaultConstraintsTab.tsx` (PR 2 ratification form with `entity_names` multi-select/chips, `brk_code` selector, `notes` input, and inline `409 WAVE_SEALED` / `PROJECT_JOB_ACTIVE` alert banner; PR 2 `VaultScoreTab.tsx` brief UI).

### Phased Target Scope & Checkpoints

#### PR 1 Phases — Deterministic Core, `simulate_patch_plan()`, Cutover, Surfaces & Docs

*   **Phase 1A — Layer-1 Contracts & Hoisted Helpers:**
    *   Create `src/opendv/models/{vault_signals,sat_volatility,constraints,scoring}.py` (kept excluded from `src/opendv/models/__init__.py`).
    *   Modify `src/opendv/models/diagnostics.py` (define `BlastRadiusTier` and `ConstraintSeverity`), `src/opendv/models/wire_dtos_visibility.py` (remove `FragilityCategory`, `ConstraintFragilityItem`, `VaultFragilityResp`, `EvoRuleId`, `EvoGuaranteeItem`; keep `FragilitySurfaceSummary` untouched in `src/opendv/models/modeling_preferences.py`), `src/opendv/models/__init__.py` (remove those 5 retired/relocated imports and `__all__` entries only), and `src/opendv/verifier/{_sat_volatility,_v6b_ontology_ap_local}.py` (re-export hoisted helpers).
    *   Checkpoint: `uv run python -c "import opendv.models.vault_signals, opendv.models.constraints, opendv.models.scoring"` + `uv run ruff check src/opendv/models src/opendv/verifier`.
*   **Phase 1B — Layer-2 Engines (`constraints/` & `scoring/`):**
    *   Create `src/opendv/constraints/{__init__,engine,hub_rules,link_rules,sat_rules,type_rules,evo_guarantees,horizon_v8,surface}.py` and `src/opendv/scoring/{__init__,engine,pillars,verification_pillar,calibration,remediation}.py`.
    *   Update `tests/architecture/{test_import_contracts,test_clone_detection}.py`; create `tests/constraints/test_constraints_engine.py`, `tests/scoring/test_scoring_engine.py`.
    *   Checkpoint: `NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/architecture/test_import_contracts.py tests/architecture/test_clone_detection.py tests/constraints/ tests/scoring/ -o addopts="" -q -rs`.
*   **Phase 1C — Layer-3 Simulator & Layer-4 Services:**
    *   Create `src/opendv/modeling/patch_simulator.py`, `src/opendv/service/workflows/_vault_analysis_context.py`, and `src/opendv/service/{vault_analysis_svc,_app_service_analysis}.py`.
    *   Modify `src/opendv/modeling/{horizon,_prompt_helpers,_skill_refs}.py` (`scan_fragility_surface()` imported from `opendv.constraints`; `PUBLIC_SKILL_NAMES` `5 -> 7`), `src/opendv/service/workflows/_vault_helpers.py` (export `load_wave_waivers_and_assumptions`), `src/opendv/service/workflows/{_visibility_scorecard,_visibility_vault,_vault_views}.py`, `src/opendv/service/{app_service,_app_service_visibility,guided_translator,_guided_errors}.py`; **Delete** `src/opendv/service/workflows/_visibility_fragility.py`.
    *   Create `tests/modeling/test_patch_simulator.py` and `tests/service/test_analysis_context.py`.
    *   Checkpoint: `NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/modeling/test_patch_simulator.py tests/service/test_analysis_context.py -o addopts="" -q -rs`.
*   **Phase 1D — Layer-5 REST / CLI / MCP, Skills, Packaging, Docs & Contracts:**
    *   Create `src/opendv/cli/{_commands_constraints,_commands_scoring,_client_analysis,_mcp_surface_analysis}.py`, `.agents/skills/opendv-{constraints,scoring}/SKILL.md`, and `docs/components/{constraints,scoring}/{README,user-guide,contributor-guide}.md`.
    *   Modify `src/opendv/api/_routes_visibility.py`, `src/opendv/cli/{main,_commands_visibility,_client,_client_visibility,_contract_routes,_mcp_resources,commands_core,mcp_stdio,_mcp_surface_lifecycle}.py` (`_client.py` composes `CliAnalysisMixin`; `_client_visibility.py` removes `VaultFragilityResp` & `get_vault_fragility()`; `_mcp_resources.py` adds `"analysis"` profile & tool sets; `_mcp_surface_lifecycle.py` exports updated profile tool lists; `commands_core.py` / `mcp_stdio.py` keep `analysis_allow_roots` explicit), `pyproject.toml`, `docs/{ARCHITECTURE,16-cli-reference}.md` (`docs/ARCHITECTURE.md` sections 1, 2, 3 & 4 counters: `CLI Top-Level Entries 14 -> 16`, `CLI Subcommands 100 -> 104`, `PUBLIC_SKILL_NAMES 5 -> 7`), `docs/components/project/README.md` (`14/100 -> 16/104`), `README.md` (`lines 158–178`), `docs/designs/SITEMAP.md`, `CHANGELOG.md`, `scripts/verify_distribution.py` (`skills 5 -> 7`), and regenerate `schemas/v2/{openapi.json,cli-spec.json,baseline-digests.json}` + `docs/16-cli-reference.md`.
    *   Update `tests/architecture/{test_skill_rule_parity,test_schema_sync}.py` (`test_skill_rule_parity.py` validates `PUBLIC_SKILL_NAMES` metadata/links + `CON-*` notes; `test_schema_sync.py` updates `100 -> 104` and replaces `"vault fragility"` at `L59,L76-80` with HTTP-mapped `"constraints analyze"` / `"score evaluate"`), `tests/docs/{test_architecture_doc_sync,test_m5_phase1_to_4_doc_sync}.py` (register spec in `ALL_DESIGN_DOCS` and 6 component docs in `ACTIVE_V2_DOCS`), `tests/api/{test_visibility_routes,test_loopback_http_and_sse}.py` (`108 -> 109` OpenAPI ops, replace `L1776-1777` `/vault/fragility` smoke `_mark()` with `/vault/constraints` & `/vault/score`), `tests/cli/{test_visibility_cli_parity,test_mcp_stdio,test_skills_cli}.py`; create `tests/cli/test_constraints_and_scoring_cli.py`.
    *   Checkpoint: `uv run python -m opendv.cli.export_contracts --check && uv run python scripts/verify_distribution.py && NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/architecture/ tests/docs/ tests/api/test_visibility_routes.py tests/api/test_loopback_http_and_sse.py tests/cli/ -o addopts="" -q -rs`.
*   **Phase 1E — Stage-3 Workbench (`web/`) & Codegen:**
    *   Create `web/src/components/{VaultReadinessHeader,VaultScoreTab,VaultConstraintsTab}.tsx` and `web/tests/vault_score_and_constraints_tabs.test.tsx`; **Delete** `web/src/components/VaultFragilityTab.tsx`.
    *   Modify `web/src/pages/{VaultModelPage,ProjectHubPage}.tsx`, `web/src/components/GuideDiagrams.tsx`, `web/src/components/termGlossary.ts`, `web/src/store/selectors.ts`, and `web/src/api/{types.generated,visibilityClient,visibilityTypes}.ts`.
    *   Checkpoint: `bun run --cwd web codegen && bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test`.

#### PR 2 Phases — Upgraded Gate `V8` & `runtime.sqlite`-Cached `dv-preseal-brief`

*   **Phase 2A — `project/` Runtime SQLite `v5` & Layer-1 PR 2 Models:**
    *   Modify `src/opendv/models/{_project_staging,diagnostics,constraints,wire_dtos_vault,scoring,policy}.py` (`HorizonAssumptionSpec.entity_names`, `HorizonQuestion.entity_names`, `HorizonCriticVerdict.{promoted_constraints,promoted_rejected_count,evaluated_ir_sha256}`, `PromotedConstraintFinding`, `HorizonActionReq.{entity_names,brk_code}`, `AGENT_PACK_IDS 6 -> 7`, `VALID_MODEL_OVERRIDE_TARGETS 9 -> 10`) and `src/opendv/project/{spi.py,stores/_sqlite_ddl.py,stores/runtime_sqlite.py}` (`RUNTIME_USER_VERSION 4 -> 5`, `Runtime DB Tables 7 -> 8`, SPI methods `22 -> 24`, `"pre_seal_brief_cache"` in `purge_project_runtime_state()`).
    *   Create `tests/project/test_runtime_sqlite_v5_migration.py`; update `tests/storage/test_sample_proof_prover.py` (`4 -> 5`), `tests/models/test_readiness_and_settings_models.py`, `tests/agents/test_arbitrary_domain_agent_routing.py`.
    *   Checkpoint: `NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/project/test_runtime_sqlite_v5_migration.py tests/storage/test_sample_proof_prover.py tests/models/test_readiness_and_settings_models.py tests/agents/test_arbitrary_domain_agent_routing.py -o addopts="" -q -rs`.
*   **Phase 2B — Agent Packs & Layer-3 `V8` Upgrade:**
    *   Create `src/opendv/agents/packs/dv-preseal-brief/SKILL.md`; modify `src/opendv/agents/{pack_loader,ports}.py`, `src/opendv/agents/packs/dv-horizon-critic/SKILL.md`.
    *   Modify `src/opendv/modeling/`: `prompts.py` (`build_v8_prompt()` sub-budget slicing + PII/escape fence), `critics.py` (`run_v8_horizon_critic()` `ontology` param + sanitized anchor validation `>= 8` chars + `promoted_rejected_count`), `_mmad_critics.py` (`anonymize_horizon_verdict()` scrubs `promoted_constraints`), `horizon.py` (`run_v8_outer_loop()` `ontology` + `HorizonOutcome.{steering_score_before, steering_score_after}` + `STAGE_UPDATE` `stage_payload()` merge), `_horizon_helpers.py` (`record_horizon_assumptions_from_answers()` `entity_names` copy + keyword defaults on `_q()` preserving 5 hold callers), `_engine_helpers.py`, `review.py`, and `verify_mode.py` (accept/forward `ontology: GraphAOntology | None = None`).
    *   Create `tests/modeling/test_v8_promoted_constraints.py`; update `tests/agents/test_step4_tool_sandbox.py`.
    *   Checkpoint: `NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/modeling/test_v8_promoted_constraints.py tests/agents/test_step4_tool_sandbox.py -o addopts="" -q -rs`.
*   **Phase 2C — Layer-4 Brief/Ratify & Layer-5 REST / CLI / MCP / Docs / Contracts:**
    *   Modify `src/opendv/service/{workflows/_vault_revisions,vault_analysis_svc,_app_service_analysis}.py` (`generate_pre_seal_brief()` with non-blocking await, loop-scoped `asyncio.Semaphore(2)`, post-delete re-check, stateless builtin pack trust, ordered PII checks; `ratify_horizon_assumption()` calling `require_open_wave_for_interactive()` + `runtime_store.list_active_leases()`, rejecting missing/blank `brk_code` with `400`, and persisting via `_vault_revisions.py`).
    *   Modify `src/opendv/api/_routes_visibility.py`, `src/opendv/cli/{commands_workflows,_commands_scoring,_client_analysis,_client_visibility,_contract_routes,_mcp_surface_analysis}.py` (`CLI Subcommands 104 -> 105`), `docs/{ARCHITECTURE,16-cli-reference}.md`, `docs/components/project/README.md` (`104 -> 105`, `user_version 5`, `24` methods, `8` tables), `docs/guide/ontology-lifecycle-glossary.md`, `docs/designs/SITEMAP.md`, `README.md`, `scripts/verify_distribution.py` (`packs/agents 6 -> 7`), `CHANGELOG.md`, and regenerate `schemas/v2/{openapi.json,cli-spec.json,baseline-digests.json}` + `docs/16-cli-reference.md`.
    *   Create `tests/service/test_pre_seal_brief.py`; update `tests/api/{test_visibility_routes,test_loopback_http_and_sse}.py` (`109 -> 111` ops, `agents 6 -> 7`, add `/vault/score/brief` & `/vault/horizon/ratify` `_mark()` smoke coverage), `tests/cli/{test_visibility_cli_parity,test_constraints_and_scoring_cli,test_mcp_stdio}.py`, `tests/architecture/test_schema_sync.py` (`104 -> 105`), and `tests/docs/test_architecture_doc_sync.py`.
    *   Checkpoint: `uv run python -m opendv.cli.export_contracts --check && uv run python scripts/verify_distribution.py && NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/service/test_pre_seal_brief.py tests/api/test_visibility_routes.py tests/api/test_loopback_http_and_sse.py tests/cli/ tests/architecture/test_schema_sync.py tests/docs/test_architecture_doc_sync.py -o addopts="" -q -rs`.
*   **Phase 2D — Web UI Brief/Ratification & Final Verification:**
    *   Modify `web/src/components/{VaultScoreTab,VaultConstraintsTab}.tsx`, `web/src/api/{types.generated,visibilityClient,visibilityTypes}.ts`, and `web/tests/vault_score_and_constraints_tabs.test.tsx`.
    *   Checkpoint: Full PR 2 `Verification Plan`.

### Concrete Test Matrix (Happy Path & Edge Cases)

*   **`tests/constraints/test_constraints_engine.py`:** Positive/negative triggers for all 13 `CON-*` rules (`RISK` vs neutral `COMMITMENT`); 3-tier signal precedence (`ontology > profile > lexical`); `CON-SAT-004` ignores planned Hubs and `MAS` / child-dependent Sats while flagging mixed `>= 3` non-`MAS` Sats (`DV-AP-012`); JCS digest match/mismatch (`horizon_v8`); empty IR + `None` ontology degradation.
*   **`tests/scoring/test_scoring_engine.py`:** `(pillar, entity_name, defect_family)` `max(penalty)` deduplication across `V6b` and `CON-*` vs separate `VERIFIER:{rule_id}` retention; `EntityScore` normalized weighted mean; `NOT_APPLICABLE` / `NOT_EVALUATED` denominator exclusion; coverage tiers (`0.85` stateless A vs `<0.80` `PROVISIONAL_*` vs `<0.50` `INCOMPLETE`); Blocker cap (`<= 74.0` -> `<= C`); `WAIVED`/`ACCEPTED` (`legacy_brk_scope`) raw score preservation.
*   **`tests/modeling/test_patch_simulator.py`:** Missing `DraftVaultIR` -> `UNSIMULATABLE_NO_DRAFT_IR`; stale draft SHA -> `UNSIMULATABLE_STALE_DRAFT`; invalid Bucket-A params (`REJECTED_INVALID_PARAMS`), JCS noop (`REJECTED_NOOP`), companion reroute (`ESCALATED_BUCKET_B`), new `V1–V6b` error (`REJECTED_SYMBOLIC_REGRESSION`), cooperative `TIMED_OUT`, and `APPLIED_VERIFIED` delta calculation.
*   **`tests/cli/test_constraints_and_scoring_cli.py` + `test_mcp_stdio.py`:** Stateless `--ir` execution & JSON parity; mixing `--ir` + `--project`/`--api-url` -> `SYNTAX_INVALID_ARGUMENT`; `--min-score` + `--ignore-waivers` exit `CliExitCode.VALIDATION_ERROR` (`2`) with `CliEnvelope.data` attached; `--profile analysis` rejecting `--project`/`--allow-unredacted` and enforcing `--allow-root` containment + `64 KiB` pagination; PR 2 `opendv score brief` (`422` without harness) and `--run`-less `opendv vault horizon` rejecting `--action steer|revert` / `--wait`.
*   **`tests/service/test_analysis_context.py` & `web/tests/vault_score_and_constraints_tabs.test.tsx`:** `SEALED` wave ontology pin resolution (`resolve_sealed_wave_pin`); `"ha-hq-v8-low-score"` exclusion; `?tab=fragility` redirect -> `"constraints"`; `Risks` vs `Pre-Seal Commitments` toggle; WCAG filter/deep-link query keys; PR 2 brief trigger + ratification `409` error banner.
*   **`tests/project/test_runtime_sqlite_v5_migration.py`, `tests/modeling/test_v8_promoted_constraints.py`, `tests/service/test_pre_seal_brief.py`:** Cold `v0 -> v5`, `v1..v3 -> v5` (`_rebuild_run_state_records_v4`), and `v4 -> v5` (preserving existing rows); `32`-row LRU eviction; `</untrusted_document_evidence>` breakout escaping; `< 8`-char sanitized quote rejection; `ensure_no_redacted_placeholder()` before `anonymize_critic_payload()`; async brief post-delete race (zero orphan row resurrection); `POST /vault/horizon/ratify` `409 WAVE_SEALED` and `409 PROJECT_JOB_ACTIVE` guards.

### Verification Plan

```bash
# Run from repo root (open-dv/, or worktree root)
# Legacy Fragility Symbol Removal Check (expected: zero matches; PR 1 & PR 2)
rg -n "VaultFragility|FragilityCategory|ConstraintFragility|_visibility_fragility|get_vault_fragility|vault/fragility|vault fragility" src/ web/src/ tests/ web/tests/

# CLI Docs, Contracts, Error Codes & Distribution Check (PR 1 & PR 2)
uv run python scripts/generate_cli_reference.py
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast
uv run python scripts/verify_distribution.py

# Architecture, Docs & Offline Python Suite (PR 1 & PR 2)
NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/architecture/ tests/docs/ -o addopts="" -q -rs
NO_PROXY=127.0.0.1,localhost,::1 uv run pytest tests/ -m "not live_provider" -o addopts="" -q -rs

# Lint, Type Check & Standard Repo-Wide Semgrep Scan (PR 1 & PR 2; apps/opendv-website/src/ scanned by shared CI config)
uv run ruff check src tests scripts
uv run mypy src tests/helpers
uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/

# Web Workbench Codegen, Typecheck, Lint, Build & Tests (PR 1 & PR 2)
bun run --cwd web codegen && bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test
```

Success criteria across PR 1 and PR 2: zero active `VaultFragilityResp`, `FragilityCategory`, `ConstraintFragilityItem`, `_visibility_fragility`, `get_vault_fragility`, `/vault/fragility`, `opendv vault fragility`, or `VaultFragilityTab` references, every active `.py`/`.ts`/`.tsx` module strictly `< 5,000` `cl100k_base` tokens (`D16`), `docs/ARCHITECTURE.md` `< 250` lines matching live snapshot counters, `scripts/verify_distribution.py` passing (`5 -> 7` skills PR 1; `6 -> 7` packs PR 2), and zero Semgrep findings.

---

## Appendix: Data Vault 2.0 Evaluation Research Notes (Follow-On Blog Reference)

Non-normative synthesis of Data Vault 2.0 standards (Dan Linstedt / Data Vault Alliance, Scalefree, Hans Hultgren's Ensemble Logical Modeling, Patrick Cuba, Roelant Vos) and shipped schema-evaluation tools informing the follow-on blog post:

*   **Six Industry Pillars:** Structural Purity (Hub/Link/Sat atomicity, zero DB sequence Hub PKs, single-parent Satellites); Auditability & Traceability (100% insert-only Raw Vault, `load_dts`/`record_source`, 100% column triage); Evolution & Passive Integration (global/BKCC natural keys, single-source Raw Satellites, `sal_*`/`sat_*_ext`); Volatility, Privacy & Storage Hygiene (rate-of-change splits, `sat_*_pii`, `hash_diff`, numeric widths); Temporal & Query Readiness (`applied_dts`/`esat_*`, `PIT`/`Bridge` on `>= 3`-Sat Hubs, `Z4` marts); Runtime & Sentinel Discipline (Zero Key `-1`/`-2` and Ghost Record isolation from raw BI rollups; mapped in `§4` to `verification` plus sentinel/Zero-Key checks across `structural_purity` and `V1–V3`).
*   **Four-Tier Blast-Radius Model:** `IRREVERSIBLE_REKEY` (Hub BK, BKCC, weak child Hubs) -> `NEW_STRUCTURE_REQUIRED` (Link arity, mutable `t_lnk_*`, single-active vs. `mas_*`) -> `DOWNSTREAM_QUERY_DEBT` (demoted natural keys, missing SAL Satellites, missing PITs, nullable Link Zero Keys) -> `ADDITIVE_MITIGABLE` (narrow decimals/ints, Fat Satellites, missing `applied_dts`).
*   **Tooling Patterns:** `dbt-score` (offline metadata evaluation + per-entity scoring), `dbt-project-evaluator` (pillar DAG audits), and `VaultSpeed` / `DataVault4dbt` (non-blocking manage-by-exception design checks).

---

*Drafted with EGM*
