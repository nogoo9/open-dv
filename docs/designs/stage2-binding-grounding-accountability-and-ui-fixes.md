# Stage 2 Discovery-to-Commit Column Binding, Grounding-Path Acceptance, and UI Fixes (`release/v2.0.1`)

*   **Author:** Antigravity Agent
*   **Status:** Implemented (v2.1.0)
*   **Date:** 2026-12-08
*   **Living Architecture:** Historical feature design record (promoted from `release/v2.0.1` to `v2.1.0`); see [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) for current system topology.

--------------------------------------------------------------------------------

## Overview

OpenDV Stage 2 turns profiled source tables and uploaded domain documents into a governed Business Ontology (`GraphAOntology`) that feeds Stage 3 Data Vault modeling. Live user acceptance testing (`demo-v201`) on `release/v2.0.1` showed that a data steward cannot complete a standard Stage 2 workflow—discovering concepts across small CSV tables, resolving a Business Key hold, accepting grounded concepts, and clicking **Validate & Save**—because discovery drops or misclassifies physical column bindings, acceptance strips grounded structural operations, and the Coverage panel disagrees with server validation.

This design fixes those failures through two independent tracks that can be implemented, reviewed, and shipped separately:

*   **Track A — Stage 2 Discovery, Acceptance, and Column Accountability Contract (+ Steward Safety Valve):** Aligns grounding projection, LLM concept authoring, tentative ambiguous-column review, grounding-path classification, `Column Coverage` commit-readiness, and manual steward remediation so every physical source column follows one consistent path from discovery to commit.
*   **Track B — Independent Stage 2 Workbench UI Fixes (Frontend-Only):** Fixes immediate Glossary `Live Preview` rendering after `Bootstrap Glossary Draft` (along with mobile pane toggle and rejection feedback prompt bugs in the same panel) and eliminates `Focused Concept Graph` MiniMap node occlusion and framing drift on narrow viewports.

## The Problem

Stage 2 enforces strict 100% physical column accountability (`ONT-ACCOUNTABILITY`) before any ontology revision can commit: every source column must be bound to a concept, relationship, or reference enumeration, or explicitly excluded by a steward. Today, five interacting defects break that contract before commit, and two workbench UI defects erode steward trust during Stage 2 review:

1.  **Small unkeyed entity tables are misclassified as reference code lists (Track A · A1):** CSV files do not declare SQL primary keys. On `demo-v201`, `sample_accounts.csv` (3 rows, 4 columns, matched to the `Account` entity glossary term at `0.985` confidence) was reclassified as a reference enumeration (`ref_sample_accounts`) instead of a Business Concept because low row count (`<= 25`) triggered lookup heuristics on its `lei_code` column.
2.  **LLM-authored concepts on held tables omit non-key column bindings (Track A · A2):** When a table has no declared primary key and pauses for a Business Key hold (such as `custodians.csv` -> `custodian_bic`), resolving the hold leaves the LLM coordinator to author the `AddConcept` operation directly. The coordinator emitted all four attributes (`custodian_bic`, `custodian_name`, `domicile_country`, `lei_code`) but only one physical `table_binding` (`custodian_bic`), leaving three columns unmapped at commit.
3.  **Ambiguous columns vanish without asking or binding (Track A · A3):** Columns whose grounding match is uncertain (such as `trades.settlement_currency` -> `Currency` at `64%` confidence) are skipped by deterministic projection because it expects a clarification question, yet the MCP grounding tool omits those questions from its response. The column disappears silently until `Validate & Save` fails.
4.  **`Accept All Grounded` strips valid operations and disagrees with `Column Coverage` (Track A · A4):** Follow-on operations (`AddAttribute`, `AddRelationship`, `AddEnumeration`, key-authority, and governance tags) are mislabeled as ungrounded (`PATH_B2`) because grounding classification evaluates each operation without checking its backing table bindings or parent concept. Clicking **Accept All Grounded** silently drops those operations, and `Extracted Evidence` hides `AddEnumeration` items completely. Meanwhile, `Column Coverage` evaluates all active staged candidates—even unaccepted or `PATH_B2` ones—so Coverage reports green commit-readiness while **Validate & Save** fails with `ONT-ACCOUNTABILITY`.
5.  **Stewards have no UI escape hatch for unmapped columns (Track A · A5):** When any business column remains unmapped, `Column Coverage` renders it as a read-only bullet list and directs the steward to map it in `Ontology Explorer`, which has no column-mapping controls. The steward is deadlocked from committing.
6.  **Glossary `Live Preview` lags behind bootstrap (Track B · B1):** Clicking **Bootstrap Glossary Draft** mounts the visual preview with empty YAML (`0 terms`) before local state syncs, making bootstrap appear broken until a later refresh or pin action. In the same panel, the mobile `Visual | YAML` toggle uses a mismatched CSS class and does nothing, and the reject-draft input says `"Optional"` even though the button requires text.
7.  **`Focused Concept Graph` MiniMap obscures nodes (Track B · B2):** On narrow inspector viewports, the embedded `420px` 1-hop concept graph renders a `200x150px` MiniMap on top of nodes (such as `sample_accounts`) and does not re-fit the viewport after asynchronous ELK layout finishes.

## Goals

### Track A — Stage 2 Discovery, Acceptance, and Accountability Contract

*   **Goal A1 (Accurate Entity vs. Reference Classification):** Prevent small unkeyed entity tables with qualifying entity/agreement/event/party-role anchors or identifier keys from being misclassified as reference enumerations, while preserving detection of genuine reference lookup tables and descriptive enum columns, and keeping verifier warnings (`ONT-AP-002`) consistent.
*   **Goal A2 (Complete Physical Bindings on Held & LLM-Authored Concepts):** Allow standard Business Key hold answers to re-enter deterministic column projection automatically, keep the LLM free to author `AddConcept` operations on held or custom tables, backfill unambiguous exact column matches across both MCP and structured-output paths, exempt document-only (`SCEN-04`) concepts, and attach explicit `review_flags` when inline attributes remain unmatched or ambiguous across tables.
*   **Goal A3 (Visible Steward Confirmation for Ambiguous Columns):** Never silently drop ambiguous (`r8`) columns; stage tentative candidate-linked bindings with top candidate, confidence interval, plain-English reason, and sample values so stewards can confirm, rebind, or exclude them in one click across `Extracted Evidence` and `Column Coverage`, while preventing silent acceptance via `Accept All Grounded`, parent-concept `Accept`, or Mode-1 CLI auto-commit.
*   **Goal A4 (Truthful Grounding Paths, Enumeration Visibility, and 1:1 Coverage Parity):** Classify all 16 additive delta operations by actual physical/document evidence at write time so grounded attributes, relationships, enumerations, and parent metadata accept atomically in valid topological order; surface staged enumerations clearly as Code Lists / Reference Tables in `Extracted Evidence`; and compute `Column Coverage` commit-readiness strictly over `committed + pendingOps + confirmedExclusions` so `Column Coverage` and `POST /ontology/validate` never disagree.
*   **Goal A5 (Steward Safety Valve & Plain-English Ergonomics):** Give stewards inline **Map to Concept** (creating properly typed non-Business-Key attribute bindings and handling staged concept dependencies safely) and **Exclude** (with inline `>= 15`-character rationale validation) actions directly inside `Column Coverage`, plus **Undo** for queued edits, a direct **Validate & Save** action in the drawer, and plain-English status labels with zero internal code jargon in primary UI copy.

### Track B — Independent Stage 2 Workbench UI Fixes

*   **Goal B1 (Immediate Glossary Preview & Panel Consistency):** Render Glossary `Live Preview` immediately (0ms) after `Bootstrap Glossary Draft` and any server draft revision change while keeping debounced parsing during manual YAML typing and protecting unsaved edits on same-revision refreshes; fix the mobile `Visual | YAML` pane toggle class mismatch, bootstrap busy button label, and required-feedback placeholder copy.
*   **Goal B2 (Unoccluded Focused Concept Graph):** Eliminate MiniMap overlap on `FocusedConceptGraphPanel` and re-fit the graph after async ELK layout finishes, without regressing full-width Stage 3 Vault lineage graphs.

## Non-Goals

*   **Backward compatibility with pre-existing `v2.0.0` staged SQLite rows:** Existing projects such as `demo-v201` will re-run Stage 2 discovery after upgrade; no read-time legacy `PATH_B2` healing or SQLite migration scripts will be added.
*   **Committed `GraphAOntology` or 36-op delta schema changes:** Committed `ConceptTableBinding`, `ConceptAttribute`, and the 36 `OntologyDelta` operation types stay unchanged so Stage 3/4 Data Vault modeling, CEGAR proving, and Turtle exports remain decoupled from pre-commit review state.
*   **Stage 3/4 modeling or grounding calibration changes:** Data Vault 2.0 modeling, CEGAR prover rules, Step-7 emitters, and Layer-2a `fibo_calibration.json` parameters are out of scope.
*   **New mutating write endpoints for manual remediation:** Manual bind and manual exclusion in `Column Coverage` reuse existing `OntologyDelta`, `OntologyValidateReq`, and `OntologyCommitReq` optimistic-concurrency flows.
*   **Forbidding LLM concept authoring on held tables:** The LLM coordinator remains able to author `AddConcept` operations for custom, multi-table, or free-text hold scenarios.
*   **Full schema editing inside `Column Coverage` or Stage 3 graph changes:** `Column Coverage` remediation is limited to confirming tentative matches, mapping to a concept, or excluding a column; Stage 3 `VaultZoneExplorerTab` MiniMap defaults stay unchanged.

## Open Questions

None — all three Step 2 questions (structural PK `r8` hold boundary, commit waiver semantics for confirmed items, and `> 512 KiB` glossary bootstrap behavior) are resolved in the **Technical Plan (Architecture)** below.

## Critical User Journeys (CUJs)

### CUJ 1: Small Unkeyed CSV Entity Table Discovery (`sample_accounts.csv` — Track A1, A4)

*   **Given:** A project in Arbitrary Cold Start mode has a pinned glossary containing entity `Account` and code terms `Currency` and `Legal Entity Identifier`, plus an unkeyed 3-row CSV `sample_accounts.csv` (`account_id`, `lei_code`, `account_name`, `currency`).
*   **When:** The steward runs Stage 2 discovery and opens `Extracted Evidence` and `Column Coverage`.
*   **Then:** `sample_accounts.csv` is discovered as a grounded `Account` Business Concept (not an `AddEnumeration` reference table), all four columns carry physical `table_bindings`, and clicking **Accept All Ready** queues the concept and all of its attributes and bindings without silent drops.

### CUJ 2: Held Table Business Key Resolution & LLM-Authored Concept (`custodians.csv` — Track A2)

*   **Given:** A project attaches `custodians.csv` (`custodian_bic`, `custodian_name`, `domicile_country`, `lei_code`) with no declared SQL primary key, and Stage 2 discovery pauses on a primary Hub Business Key hold.
*   **When:** The steward resolves the hold with `custodian_bic` (or provides free-text guidance that leads the LLM coordinator to author an `AddConcept` operation directly).
*   **Then:** Either deterministic re-entry projects and binds all four columns, or the LLM-authored `AddConcept` has exact column matches on `custodians.csv` backfilled into `table_bindings` across both MCP and JSON staging paths; any inline attribute that cannot be matched unambiguously is stamped with a `review_flags` badge visible in the UI rather than failing silently.

### CUJ 3: Ambiguous Column Confirmation (`trades.settlement_currency` — Track A3, A4)

*   **Given:** Stage 2 discovery profiles `trades.csv` and scores `trades.settlement_currency` as `AMBIGUOUS` (`Currency` at `64%` confidence).
*   **When:** Discovery finishes and the steward clicks **Accept All Ready** in `Extracted Evidence` and inspects `Column Coverage`.
*   **Then:** The six grounded `trades` columns queue for commit, while `trades.settlement_currency` is NOT silently dropped and NOT silently accepted; it appears under **Needs Confirmation** in both `Extracted Evidence` and `Column Coverage` showing `Currency (64%)`, the uncertainty reason, and sample values (`USD, EUR`), and `commit_allowed` remains `false` until the steward explicitly clicks **Confirm**, **Map to Concept**, or **Exclude**.

### CUJ 4: Truthful Coverage Parity, Staged Enumerations, and Commit (Track A4)

*   **Given:** Stage 2 discovery has staged grounded concepts, relationships, and a genuine lookup table (`AddEnumeration`), and the steward has not yet accepted them.
*   **When:** The steward opens `Column Coverage`, reviews staged items (including Code List / Reference Table rows in `Extracted Evidence`), clicks **Accept All Ready**, confirms any pending items, and clicks **Validate & Save**.
*   **Then:** Before acceptance, `Column Coverage` shows unaccepted grounded columns as **Staged — Not Yet Accepted** with `commit_allowed: false` (never false-green). After acceptance, operations queue in valid topological order (`AddConcept` and `AddEnumeration` before child ops and relationships), `Column Coverage` matches `POST /ontology/validate` 1:1, and `POST /ontology/commit` persists the new ontology revision cleanly.

### CUJ 5: Manual Steward Remediation Safety Valve (Track A5)

*   **Given:** One or more physical columns remain **Unmapped** (or a steward unchecks a false-positive suggested system exclusion) in `Column Coverage`.
*   **When:** The steward either clicks **Map to Concept** (choosing a committed or staged concept and confirming a non-Business-Key attribute binding) or clicks **Exclude** (entering a `>= 15`-character rationale), optionally clicks **Undo** to revert, and then clicks **Validate & Save** from the drawer.
*   **Then:** Mapping to a staged concept automatically prepends the concept's staged `AddConcept` op without a `404` error, descriptive columns are never silently promoted to Business Keys, manual exclusions validate rationale length inline, `Column Coverage` updates immediately to `commit_allowed: true`, and `POST /ontology/commit` succeeds.

### CUJ 6: Immediate Glossary Preview After Bootstrap (Track B1)

*   **Given:** A project in Arbitrary Cold Start mode has an empty glossary (`EMPTY` state).
*   **When:** The steward clicks **Bootstrap Glossary Draft** on desktop or mobile (`< 1024px`).
*   **Then:** The button shows busy feedback while running, `Live Preview` immediately renders all bootstrapped glossary terms on arrival with zero `"0 terms"` flash, manual edits in the YAML editor stay debounced without clobbering on same-SHA refreshes, the mobile `Visual | YAML` switcher toggles panes, and the reject-draft input accurately states that feedback is required.

### CUJ 7: Unoccluded Focused Concept Graph on Narrow Viewports (Track B2)

*   **Given:** A steward opens `Ontology Explorer` -> `Focused Concept Graph` on a split-screen desktop or narrow viewport (`768px–1100px`).
*   **When:** The 1-hop neighborhood graph finishes asynchronous ELK layout.
*   **Then:** All concept and source-table nodes are framed inside the visible canvas with padding (`fitView` runs post-ELK), no MiniMap covers bottom-right nodes, and Stage 3's full-width `VaultZoneExplorerTab` retains its existing MiniMap behavior.

## Technical Plan (Architecture)

The architecture preserves OpenDV's 5-layer DAG (`models` -> `grounding`/`verifier` -> `project`/`storage` -> `service` -> `api`/`web`) and leaves committed `GraphAOntology`, `ConceptTableBinding`, `ConceptAttribute`, and the 36 `OntologyDelta` operation types unchanged. All pre-commit review state lives strictly in the staging (`StagedCandidateSpec`) and visibility (`wire_dtos_visibility.py`) layers.

### End-to-End Stage 2 Data Flow (Track A)

```mermaid
flowchart TD
    S["Source TableProfiles + Pinned Glossary"] --> G["ColumnGroundingEngine"]
    G --> P["project_grounding_to_deltas (A1 AP-12 Guard + A2 BK Re-Entry + A3 r8 Split)"]
    P -->|"suggested_deltas (grounded)"| CP["coord_propose_ontology_delta (Single Choke Point)"]
    P -->|"tentative_deltas (non-BK r8)"| CP
    P -->|"structural holds (PK r8 / PII-PK / <2-slot junc)"| H["build_final_hold_inputs -> HOLD_CHECKPOINTED"]
    LLM["LLM Coordinator (MCP or Step4CoordinatorOutput JSON)"] --> CP
    CP -->|"A2: Backfill + review_flags + SCEN-04 exempt"| SC["SQLite STAGED_CANDIDATE (A4 Write-Time Grounding Path)"]
    CP -->|"A3: requires_confirmation=true + tentative_match"| SC
    SC --> VIS["Visibility Overlay (Concepts + Code Lists + Needs Confirmation)"]
    VIS --> EE["ExtractedEvidenceTab (Accept All Ready + Topological Sort + Undo)"]
    EE -->|"pendingOps + confirmedExclusions"| PRE["POST /ontology/accountability (Debounced Compiled-Draft Preview)"]
    PRE --> COV["ColumnAccountabilityPanel (A5 Bind / Confirm / Exclude Safety Valve)"]
    COV --> VAL["POST /ontology/validate -> POST /ontology/commit (OCC)"]
```

### Track A — Architectural Components & Contracts

#### A1. Format-Agnostic AP-12 Guard & Verifier Parity
*   **Anchor & Identifier Veto (`_grounding_projection.py`, `_detect_ap12_tables`):** Before classifying any table as an AP-12 reference enumeration (`AddEnumeration`), veto AP-12 if:
    1.  `tbl.inferred_table_anchors` contains a qualifying anchor (`>= GROUNDING_MIN_CONFIDENCE`, `skos:exactMatch` or `skos:closeMatch`) whose archetype is in `_ANC` (`entity`, `agreement`, `event_occurrence`, `party_role`), OR
    2.  The candidate key column has `archetype == "identifier"`.
*   **Unkeyed-Table Positive Evidence Rule:** When a table has no declared SQL primary key (`not declared_pks`), synthesize an AP-12 code key only when the table has positive lookup evidence: `tid in incoming_tids` (referenced by a larger table), or the key column has `entry_kind == "enumeration"` / `archetype == "code_classifier"`, or explicit `_ENUM_SUF` / `ref_`/`lookup_` naming.
*   **Small-Sample Enum Guard (`_grounding_reranker_helpers.py`, `looks_like_enum_column`):** Add `row_count_est: int | None = None` to `looks_like_enum_column(c, cp, *, allow_pk=False, row_count_est: int | None = None)` and pass `tp.row_count_est` from `_detect_ap12_tables`; when `allow_pk=True`, stop treating `len(observed_enum_values) <= 25` alone as enum proof when `distinct_ratio >= 0.99` and `row_count_est is not None and row_count_est <= 25`, while keeping `allow_pk=False` behavior intact so Step-3 descriptive enum columns (`_grounding_projection_helpers.py:420, 453`) do not regress.
*   **Verifier Alignment (`_v6b_ontology_ap.py`, `ONT-AP-002`):** Align `ONT-AP-002` using Layer-2 inputs only so `is_small_lookup` is exempt when `bool(c.external_mappings)` or (`tp is not None and tp.row_count_est <= 25` and (`cp.shape_stats.distinct_ratio >= 0.99` when `cp.shape_stats is not None` else `cp.distinct_count_est >= tp.row_count_est`)).
*   **Observability:** Emit structured per-table AP-12 decision attributes (`table_id`, `classified_as_ap12`, `reason_code`, `declared_pk_count`, `incoming_fk_count`, `anchor_archetype`, `row_count_est`) and summary counts (`ap12_vetoed_count`, `ap12_classified_count`, `tentative_r8_count`) in a `TOOL_RESULT` event (`tool="phase_b_grounding_snapshot"`) during Stage 2 discovery.

#### A2. Canonical LLM `AddConcept` Binding Enforcement, BK-Hold Re-Entry, & `review_flags`
*   **Deterministic Non-PII BK-Hold Re-Entry (`_grounding_projection.py`):** Extend `override_bk_col` resolution beyond `q-pii-pk-*` holds by scoping non-PII `steward_answers` to keys matching both raw `tid` and `slugify_identifier(tid)` (`f"q-{tid}-"`, `f"q-{_slug(tid)}-"`, `f"q-pk-{tid}"`, `f"q-pk-{_slug(tid)}"`, `tid`, `_slug(tid)`), explicitly excluding `q-pii-pk-*` and `q-junc-*` keys, matching trimmed answers case-insensitively against non-excluded columns of `tid`, feeding `override_bk_col[tid]` to `_pick_keys`, and removing the resolved column from `r8m[tid]` before Step-3 tentative projection so all columns project deterministically (0 extra LLM turns).
*   **Prompt & Digest Parity (`_discovery_run_ctx.py` & `ontology-first-mate/SKILL.md`):**
    *   Update `format_step4_prompt()` and `SKILL.md` in lockstep to show multi-column `table_bindings` with explicit `attribute_name` for every mapped attribute on `AddConcept`.
    *   Add a `Held / Unbound Tables` residual manifest to `build_post_pin_projection_digest()` listing each `held_table_id` with its full column list (bypassing the 12-column truncation cap for held tables) so the coordinator sees every column it must bind.
*   **Single Choke-Point Backfill & Review-Flag Stamping (`coord_propose_ontology_delta` in `_mcp_tools.py`):**
    *   Both ingestion paths—live MCP `propose_ontology_delta` (`mcp_broker.py:218-221`) and post-turn JSON `stage_coordinator_proposed_ops` (`_discovery_run.py:594`)—converge at `coord_propose_ontology_delta`.
    *   Cache `table_profiles_by_id` once on `BrokerToolContext` (loaded via `load_source_profiles_for_wave`).
    *   For any non-`grounded_projection` `AddConcept` op with inline `attributes`:
        1.  **`SCEN-04` Exemption:** Skip binding enforcement if `op.source_citations` or `op.mcp_evidence` is non-empty and `op.table_bindings` is empty.
        2.  **Scoped Exact-Match Backfill:** Determine the candidate physical table(s) strictly from tables already referenced in `op.table_bindings` (or a single unambiguous `held_table_id` if none are bound). For each inline attribute lacking a binding, if an exact (case-insensitive) column name exists unambiguously on that anchored table, append `ConceptTableBinding(source_id, table_id, col_name, attribute_name=attr.name)`—and if an existing binding matches `col_name` with `attribute_name=None`, upgrade `attribute_name` in place.
        3.  **Ambiguous / Unmatched Flagging (No Hard Abort):** If an inline attribute matches columns across multiple unanchored tables, stamp `AMBIGUOUS_TABLE_MATCH`; if it matches no physical column on the anchored table, stamp `UNMATCHED_INLINE_ATTRIBUTE`. Never hard-fail post-turn staging (which has no retry loop); populate `DeltaStageResp.diagnostics` (`_mcp_tools.py:412`) and log `llm_backfill_bound_count`, `llm_ambiguous_attr_count`, `llm_unmatched_attr_count`, and `entry_path` in `TOOL_RESULT`.

#### A3. Tentative `AMBIGUOUS` (`r8`) Confirmation Flow
*   **Structural vs. Non-Key Split (Resolves Open Question 1):**
    *   Structural ambiguities (PII-in-PK, missing or `r8` primary business key putting a table in `held_table_ids`, or `< 2`-slot junction) continue to emit `ClarificationQuestion`s and pause for a Steward Hold. In `project_grounding_to_deltas`, filter emitted non-BK `r8` question IDs matching `f"q-{_slug(tid)}-{_slug(col)}"` out of `proj_res.clarification_questions`, retain held-table PK `r8` questions (`not pks` or `col in pk_names`), and emit `ClarificationQuestion(question_id=f"q-pk-{_slug(tid)}", ...)` when `tid in hld` has no other structural hold question so `build_final_hold_inputs()` (`_discovery_run_post.py`) merges only structural holds without pausing discovery on non-BK `r8` columns.
    *   Non-key `r8` columns on anchored tables (`tid in st.tc`) that have candidate matches (such as `trades.settlement_currency -> Currency`, `0.643`) are not dropped and do not block discovery completion. Instead, `_project_step3_table` emits a grouped tentative pair (`AddAttribute(is_business_key=False, standard_property_uri=None)` + `AddTableBinding(attribute_name=col_name)`) inside a typed `TentativeDeltaGroup(StrictModel)` (`concept_uri`, `concept_name`, `ops: list[OntologyDelta]`, `tentative_match: TentativeMatchSpec`) into **`GroundingProjectionResult.tentative_deltas: list[TentativeDeltaGroup]`** (separate from `suggested_deltas`, so Mode-1 CLI `ontology_stateless.py:557` never auto-commits them).
*   **Staging Isolation & MCP Parity:**
    *   `coord_ground_columns` (`_mcp_grounding_tool.py`) normalizes `ctx.steward_answers` into `dict[str, str]`, passes `answered_question_ids` and normalized answers to `project_grounding_to_deltas`, and includes `clarification_questions`, `held_table_ids`, and `tentative_count` in its response (bounded by the 64 KB Stage-6 cascade).
    *   `run_phase_b_grounding_snapshot` stages each `TentativeDeltaGroup` as ONE `StagedCandidateSpec(staged_ops=group.ops, requires_confirmation=True, tentative_match=group.tentative_match)` via `stage_tentative_candidate_groups` in `_mcp_tools.py`.
    *   `merge_staged_candidates` (`_staged_merge.py`) **skips** all candidates where `requires_confirmation is True`, ensuring unconfirmed tentative bindings never count as `MAPPED`, never leak into Turtle exports, and never enter `OverlayKnowledgeSource`.
    *   `StagedConceptAggregate` (`_visibility_ontology_staged.py`) segregates `requires_confirmation=True` candidates into `tentative_items: list[TentativeConceptItem]` (`candidate_id`, `ops`, `match`) so neither **Accept All Ready** nor parent-concept **Accept** silently queues them.

#### A4. Write-Time Evidence-Closed Grounding Path, Staged Enumerations, & Option B Coverage Parity
*   **Evidence-Closed `derive_batch_grounding_paths` (Write-Time Only):** Inside `coord_propose_ontology_delta`, evaluate each batch against `base_ontology + active existing_staged + current batch` via `derive_batch_grounding_paths`:
    *   `AddConcept`: `PATH_A1`/`PATH_A2` (qualifying `external_mappings` `>= 0.6500`), `PATH_B1` (has `table_bindings`, `source_citations`, or `mcp_evidence`), else `PATH_B2`.
    *   `AddEnumeration`: `PATH_B1` if `enumeration.source_table_bindings` is non-empty (fixing `_row4` in `_grounding_projection_helpers.py:67-70` to always attach `(tid, c.column_name)` to non-AP-12 inline enums as well), else `PATH_B2`; `AddEnumerationCode` inherits its parent `AddEnumeration` path.
    *   `AddRelationship`: `PATH_B1` if `relationship.source_table_id` and (`source_col_name` or `source_col_names`) are present (or receipt-backed standard property), else `PATH_B2`.
    *   `AddAttribute`: `PATH_B1` iff backed by a matching `AddTableBinding` / `ConceptTableBinding` for `(concept_uri, attr.name)` in committed + existing staged + batch state or attached to a citation/MCP-backed concept (`source_citations`/`mcp_evidence`); orphan LLM attributes stay `PATH_B2`.
    *   `AddTableBinding`, `AddSourceCitation`, `AddMcpEvidence`: `PATH_B1` iff parent concept is not `PATH_B2` (preventing dangling child acceptance); else `PATH_B2`.
    *   `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `SetConceptGovernanceTags`, `UpdateAttributeMetadata`, `SetDescription`, `AddSynonym`, `SetParentConcept`, `AddExternalMapping`: inherit parent concept's grounding path (capped at `PATH_B2` if parent is `PATH_B2`).
*   **Staged `AddEnumeration` Visibility & `_staged_merge.py` Completeness:**
    *   Extend `_staged_merge.py:138-240` (`_fold_non_concept_op`) to handle all remaining additive op types (`AddEnumerationCode`, `AddSynonym`, `AddExternalMapping`, `AddMcpEvidence`, `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `SetParentConcept`) and share its fold helper with `_visibility_ontology_staged.py`.
    *   Add a Pass 4 (`_visibility_ontology_enums.py`) called from `_visibility_ontology_staged.py` indexing staged `AddEnumeration` / `AddEnumerationCode` candidates (both linked to concepts referencing `enum_uri` and surfaced as typed **`item_kind: "enumeration"`** entries with `enum_uri`, code count, and `source_table_bindings` so `Extracted Evidence` displays them as **Code List / Reference Table** cards rather than hiding them via `_SKIP_CONCEPT_OPS`).
*   **Deterministic Topological Ordering:** Add a shared op-ordering helper `sort_additive_deltas(ops)` used when queuing from **Accept All Ready** / per-concept **Accept** (and include `op_index` and `op_type` on `400`/`404` failures in `compile_and_apply_deltas`):
    1. `AddConcept` -> 2. `AddEnumeration` -> 3. `AddEnumerationCode` -> 4. `AddAttribute` -> 5. `AddTableBinding` -> 6. `SetParentConcept` / `SetDescription` / `AddSynonym` / `AddExternalMapping` / `AddSourceCitation` / `AddMcpEvidence` / `SetConceptKeyAuthority` / `AddKeyAuthorityPattern` / `SetConceptGovernanceTags` / `UpdateAttributeMetadata` -> 7. `AddRelationship`.
*   **Option B — Server-Evaluated Compiled-Draft Coverage Preview (`/api/v1/projects/{project_id}/ontology/accountability`):**
    *   Keep `GET /api/v1/projects/{project_id}/ontology/accountability` returning committed-only accountability alongside staged summary metadata (`STAGED_UNACCEPTED`, `NEEDS_CONFIRMATION`).
    *   Add a **read-only** preview endpoint `POST /api/v1/projects/{project_id}/ontology/accountability` accepting `OntologyAccountabilityPreviewReq` (`base_revision_id`, `operations: list[OntologyDelta] | None`, `yaml_text: str | None`, `confirmed_exclusions`; returning `409` on stale `base_revision_id` and `400` on invalid YAML/operations or both provided). It runs the shared `compile_ontology_candidate` (or committed `base` directly when both `operations` and `yaml_text` are `None`) + `merge_confirmed_exclusions` + `evaluate_column_accountability` pipeline used by `validate_ontology` and `commit_ontology`, then enriches non-mapped entries with active staged status using strict precedence `MAPPED` > `CONFIRMED_EXCLUSION` > `NEEDS_CONFIRMATION` > `STAGED_UNACCEPTED` > `SUGGESTED_EXCLUSION` > `UNMAPPED` and invariant `mapped_count + confirmed_exclusion_count + staged_unaccepted_count + needs_confirmation_count + suggested_exclusion_count + unmapped_count == total_columns`, where `commit_allowed == (staged_unaccepted_count == 0 and needs_confirmation_count == 0 and suggested_exclusion_count == 0 and unmapped_count == 0)`:
        *   **`MAPPED`**: Covered in `committed + draft` (will satisfy `ONT-ACCOUNTABILITY` on commit).
        *   **`CONFIRMED_EXCLUSION`**: Confirmed in `committed + confirmed_exclusions`.
        *   **`NEEDS_CONFIRMATION`**: Covered by an active `requires_confirmation=True` tentative `r8` candidate (carries `tentative_candidate_id`, `tentative_concept_uri`, `tentative_ops`, and `tentative_match` with top candidate, confidence %, reason, and masked sample values; `commit_allowed` remains `false`).
        *   **`STAGED_UNACCEPTED`**: Covered by an active grounded staged candidate that is not yet in `operations` (`commit_allowed` remains `false`).
        *   **`SUGGESTED_EXCLUSION`**: Heuristic surrogate/audit column awaiting confirmation.
        *   **`UNMAPPED`**: No committed, queued, or staged mapping (`commit_allowed` remains `false`).
    *   **Frontend Debounce & UX Improvements (`ColumnAccountabilityPanel.tsx`):**
        *   Delete the 115-line `applyClientOverlay` heuristic simulation.
        *   Call `POST /ontology/accountability` immediately on drawer open and with a `180ms` debounce (with `AbortController` request cancellation so stale responses never overwrite newer edits) whenever `pendingOps`, `confirmedExclusions`, or `yamlText` changes.
        *   Keep the last valid preview visible (`stale-while-revalidate`) with an `"Updating coverage…"` status indicator during in-flight requests; if raw YAML has an intermediate compile/syntax error, show an inline warning banner without blanking the drawer.
        *   Refresh `useProjectStore.ontologyBundle` after discovery completion (`runActions.ts`) and after `commitOntology` (`BusinessConceptsPage.tsx:182-190`), and reset `ontologyBundle: null` on project switch (`projectStore.ts`).
*   **Commit Waiver Semantics (Resolves Open Question 2):**
    *   Confirming a tentative `r8` column queues `AddAttribute` + `AddTableBinding` onto a physically grounded concept (`PATH_B1`), so it passes `commit_ontology` with zero waiver needed.
    *   When `validateOntology` succeeds on errors (`valid: true`) but returns waivable `ONT-GROUNDING` warnings for genuinely ungrounded (`PATH_B2`) concepts, `BusinessConceptsPage.tsx` prompts an inline waiver confirmation + rationale input validated to `trimmed.length >= 20` and passes `waive_quarantine: false`, `low_confidence_grounding_waiver: true`, `low_confidence_waiver_concepts`, and `grounding_rationale` to `commitOntology` instead of hardcoding `false`.

#### A5. Steward Safety Valve UI & Plain-English Ergonomics
*   **Modular Extraction (`D16` `< 5,000`-token compliance):** Split `ColumnAccountabilityPanel.tsx` (currently 620 lines) into focused subcomponents (`ColumnAccountabilityRowActions.tsx` for inline Confirm Tentative / Map to Concept / Exclude controls, and `ontologyQueueHelpers.ts` sharing `autoPrependStagedConcept`, topological op sorting, and undo helpers across `ExtractedEvidenceTab.tsx`, `ConceptAttributeInspector.tsx`, and `ColumnAccountabilityPanel.tsx`).
*   **Manual Bind Contract (Zero Silent BK Promotion):**
    *   Load both committed and staged target concepts via `GET /ontology/concepts?layer=all&limit=200` (with search input, filtered to `item.item_kind === "concept"`) unconditionally when the drawer opens.
    *   `ColumnAccountabilityEntry` carries `sql_type`, `logical_type` (computed via Layer-1 `map_sql_to_portable_type`), `nullable`, `is_pii`, `tentative_concept_uri`, and `tentative_ops` from `ColumnProfile` / `StagedCandidateSpec`.
    *   Binding an `UNMAPPED` (or unchecked `SUGGESTED_EXCLUSION`) column to target concept `C`:
        1.  If `C` is staged and not yet in `pendingOps`, fetch and cache `getOntologyConceptDetail(projectId, C.concept_uri)` inside `ColumnAccountabilityRowActions` / `ColumnAccountabilityPanel` to obtain `detail.attributes`, `detail.staged_ops`, and `detail.candidate_ids`, and automatically prepend `C`'s grounded `staged_ops` + `candidate_ids` (using shared `autoPrependStagedConcept`).
        2.  If `col_name` does not already exist in `C.attributes` (committed + `pendingOps`), queue `AddAttribute(name=col_name, sql_type_hint=entry.sql_type, logical_type=entry.logical_type, nullable=entry.nullable, is_business_key=False, is_pii=entry.is_pii)`.
        3.  Queue `AddTableBinding(concept_uri=C.concept_uri, binding={source_id, table_id, col_name, attribute_name: col_name})` — NEVER `attribute_name: None`, preventing `_ontology_accountability.py:115` from promoting the column to a Business Key.
        4.  Remove any conflicting `confirmedExclusions` entry for `(source_id, table_id, col_name)`.
*   **Manual Exclude (`user_excluded`) Contract:** Inline rationale input validated client-side (`trimmed.length >= 15`, no auto-filled boilerplate) appending `ColumnExclusionSpec(category="user_excluded", confirmed_by="human", rationale=...)` and clearing any queued manual bind ops for that column.
*   **UX & Copy Cleanup:**
    *   Replace internal codes (`PATH_B1`, `PATH_B2`, `r8`, `AP-12`, `AMBIGUOUS`, `user_excluded`, `HIGH_CONFIDENCE`, `QUARANTINED`) in primary labels with one shared plain-English taxonomy: **Ready to Accept**, **Staged — Not Yet Accepted**, **Needs Confirmation**, **Suggested System Exclusion**, **Unmapped**, **Steward Excluded**, **Mapped**.
    *   Label the bulk button `"Accept All Ready (N)"` with an inline note `"M item(s) need individual confirmation"` whenever tentative or `PATH_B2` items remain.
    *   Fix `ExtractedEvidenceTree.tsx:272, 338` (`accepted = groundedCids.every(...)` for grounded ops + `ExtractedEvidenceTentativeSection.tsx` for per-row **Confirm** / **Dismiss** on tentative ops), add **Undo** on every queued action, replace the broken `"map remaining unmapped columns in Ontology Explorer"` copy, warn with an inline confirmation bar when switching from unsaved `draftChannel === "yaml_text"` edits, and show a direct **Validate & Save Changes** CTA in the Coverage drawer when `commit_allowed` is `true` and unsaved edits exist.

### Layer-1 Schema & Wire DTO Additions (Single Codegen Pass)

All additions live strictly in `models/project.py` (staging) and `models/wire_dtos_visibility.py` (read/preview DTOs), exported via `export_contracts` (`schemas/v2/openapi.json`) and `bun run --cwd web codegen` (`web/src/api/types.generated.ts`):

```text
# src/opendv/models/project.py
ReviewFlagKind = Literal["UNMATCHED_INLINE_ATTRIBUTE", "AMBIGUOUS_TABLE_MATCH"]

class TentativeMatchSpec(StrictModel):
    table_id: str
    col_name: str
    suggested_target_uri: str | None = None
    suggested_label: str
    confidence_point: float
    confidence_lower: float
    confidence_upper: float
    review_reason: str
    sample_values: list[str] = Field(default_factory=list)   # PII-redacted, max 5 values
    runner_ups: list[str] = Field(default_factory=list)      # max 3 labels

class StagedCandidateSpec(StrictModel):
    ... # existing fields unchanged
    review_flags: list[ReviewFlagKind] = Field(default_factory=list)
    requires_confirmation: bool = False
    tentative_match: TentativeMatchSpec | None = None

# src/opendv/models/wire_dtos_visibility.py
ColumnAccountabilityState = Literal[
    "MAPPED", "CONFIRMED_EXCLUSION", "STAGED_UNACCEPTED",
    "NEEDS_CONFIRMATION", "SUGGESTED_EXCLUSION", "UNMAPPED"
]

class ColumnAccountabilityEntry(StrictModel):
    ... # existing fields
    state: ColumnAccountabilityState
    sql_type: str = "VARCHAR"
    logical_type: PortableLogicalType = "UTF8_STRING"
    nullable: bool = True
    is_pii: bool = False
    staged_candidate_ids: list[str] = Field(default_factory=list)
    tentative_candidate_id: str | None = None
    tentative_concept_uri: str | None = None
    tentative_ops: list[dict[str, Any]] = Field(default_factory=list)
    tentative_match: TentativeMatchSpec | None = None

class ColumnAccountabilityResp(StrictModel):
    ... # existing fields
    staged_unaccepted_count: int = 0
    needs_confirmation_count: int = 0

class OntologyAccountabilityPreviewReq(StrictModel):
    base_revision_id: str | None = None
    operations: list[OntologyDelta] | None = None
    yaml_text: str | None = None
    confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)
    # @model_validator(mode="after"): reject if both operations and yaml_text are non-None;
    # if both are None, evaluate committed base directly without compilation.

class TentativeConceptItem(StrictModel):
    candidate_id: str
    ops: list[dict[str, Any]]
    match: TentativeMatchSpec

class OntologyConceptSummary(StrictModel):
    ... # existing fields
    item_kind: Literal["concept", "enumeration"] = "concept"
    code_count: int = Field(default=0, ge=0)
    review_flags: list[ReviewFlagKind] = Field(default_factory=list)
    pending_confirmation_count: int = 0

class OntologyConceptDetailResp(StrictModel):
    ... # existing fields
    item_kind: Literal["concept", "enumeration"] = "concept"
    code_count: int = Field(default=0, ge=0)
    review_flags: list[ReviewFlagKind] = Field(default_factory=list)
    tentative_items: list[TentativeConceptItem] = Field(default_factory=list)
```

### Track B — Frontend-Only Architecture

#### B1. Immediate Glossary `Live Preview` Sync & Panel Consistency (`Step4HoldPanels.tsx`, `GlossaryVisualView.tsx`, `tokens.css`)
*   **Revision-Keyed Draft State (Resolves Open Question 3):** Key local draft edits in `DraftGlossaryPanel` (`Step4HoldPanels.tsx`) by `revisionKey = glossary?.draft_sha256 ?? glossary?.active_sha256 ?? "empty"`. Derive the active YAML synchronously during render when `revisionKey` changes (preventing the 1-frame empty `""` mount after `Bootstrap Glossary Draft`) while ignoring background refreshes with an identical `revisionKey` so in-progress user edits are never clobbered.
*   **Synchronous Revision Parse + Typing Debounce (`GlossaryVisualView.tsx`):** Pass `syncKey={revisionKey}` to `GlossaryVisualView` and replace the `mountedRef` skip guard with `lastSyncKeyRef`. When `syncKey` changes (bootstrap, regenerate after reject, or pin), parse synchronously (0ms) for drafts `<= 512 KiB` and reset stale search/filter/page state; drafts `> 512 KiB` stay in explicit manual-refresh mode with a clear size-limit banner and **Refresh Visual Preview** button so large files do not freeze the browser. Keep the `280ms` debounce strictly for interactive keystrokes within the same `syncKey`.
*   **Panel Polish Fixes:** Align `Step4HoldPanels.tsx:412, 465` to `.glossary-pane-hidden` matching `tokens.css:1089` so mobile `Visual | YAML` switching works; change the bootstrap button text to `"Bootstrapping Glossary Draft…"` while `busy`; update line `487` placeholder from `"Optional feedback to reject draft..."` to `"Required: describe what to change in this draft..."`.

#### B2. Unoccluded `Focused Concept Graph` (`BipartiteGraphCanvas.tsx`, `ConnectedConceptsPanel.tsx`, `tokens.css`)
*   **Additive Shared-Canvas Props (`BipartiteGraphCanvas.tsx`):** Add optional `showMiniMap?: boolean` (default `true`, preserving Stage 3 `VaultZoneExplorerTab.tsx:355-361`) and `fitViewPadding?: number` (default `0.2`), and set `cursor: default` on non-clickable bronze/source-table nodes in `BipartiteNodeView`.
*   **Post-ELK Framing Fix:** Inside an inner child component with `useReactFlow()`, call `fitView({ padding: fitViewPadding, duration: 150 })` after asynchronous ELK layout finishes (`laidOutNodes` updates) so nodes never sit under `<Controls>` or off-center.
*   **Focused Graph Configuration (`ConnectedConceptsPanel.tsx`):** Pass `showMiniMap={false}`, compute `truncated: boolean` in `buildFocusedConceptGraphSlice`, rename the panel heading from `"1-Hop Neighborhood Graph (≤ 60 nodes)"` to `"Connected Concepts & Source Tables"` (showing a truncation notice only when `truncated === true`), apply `formatKeyTierLabel` at line 210, and add `overflow: hidden` on `.dag-canvas` in `tokens.css`.

## Alternatives Considered

### Alternative A: Store `tentative: bool` on Committed `ConceptTableBinding` or Add a 37th `OntologyDelta` Op (Track A · A3)

*   **Pros**: Avoids adding new staging metadata fields on `StagedCandidateSpec` and lets tentative bindings flow directly through existing `OntologyDelta` handling.
*   **Cons**: Leaks pre-commit review state into committed `GraphAOntology` revisions, Vault IR modeling, Turtle serialization, and the locked 36-op delta contract. Downstream Stage 3/4 compilers and exporters would have to guard against unconfirmed tentative edges.
*   **Reason for Rejection**: Rejected after architectural review: committed `GraphAOntology` must remain a pure, confirmed domain model decoupled from Stage 2 review workflow state.

### Alternative B: Keep `AMBIGUOUS` (`r8`) Columns Unstaged (`UNMAPPED`) with Read-Only `suggested_matches` Only in `Column Coverage` (Track A · A3)

*   **Pros**: Avoids adding `requires_confirmation` and `tentative_match` fields to `StagedCandidateSpec` and eliminates staging-isolation rules in `_staged_merge.py` and `_visibility_ontology_staged.py`.
*   **Cons**: Ambiguous discovery findings (such as `trades.settlement_currency -> Currency`) do not appear in the `Extracted Evidence` inbox; stewards only discover them after opening `Column Coverage`.
*   **Reason for Rejection**: Rejected by author: with `v2.0.0` SQLite backward compatibility out of scope and `StagedCandidateSpec` already updated for Track A2 `review_flags`, persisting `requires_confirmation` and `tentative_match` on `StagedCandidateSpec` gives stewards one consistent **Needs Confirmation** view across both `Extracted Evidence` and `Column Coverage` while preserving strict isolation from `Accept All Ready`, parent-concept `Accept`, and Mode-1 CLI.

### Alternative C: Committed-Base `GET /ontology/accountability` + Thin Client-Side Projection Over `pendingOps` (Track A · A4)

*   **Pros**: Instant client-side updates with zero extra HTTP round-trips and no new `POST` preview route.
*   **Cons**: Cannot accurately evaluate raw YAML edits (`draftChannel === "yaml_text"`) or multi-op mutation sequences (`RemoveTableBinding`, attribute edits) without duplicating server `compile_and_apply_deltas` logic in TypeScript, risking renewed drift between `Column Coverage` and `POST /ontology/validate`.
*   **Reason for Rejection**: Rejected by author: server-evaluated compiled-draft preview (`POST /ontology/accountability` with `180ms` debounce, `AbortController`, and stale-while-revalidate UX) guarantees 1:1 parity with `POST /ontology/validate` across both delta-ops and YAML editing while removing client-side overlay duplication.

### Alternative D: Keep Optimistic `merge_staged_candidates` in `GET /ontology/accountability` + Client `applyClientOverlay` Heuristics (Track A · A4)

*   **Pros**: Requires no changes to `GET /ontology/accountability` or new preview endpoints.
*   **Cons**: Structurally marks unaccepted staged candidates as `MAPPED` and reports `commit_allowed: true` even when `pendingOps` is empty, causing `POST /ontology/validate` to fail with `ONT-ACCOUNTABILITY`.
*   **Reason for Rejection**: Rejected because optimistic staged folding directly causes the false-green Coverage vs. `Validate & Save` split-brain failure observed on `demo-v201`.

### Alternative E: Dual Write-Time + Read-Time Grounding-Path Reclassification or SQLite Migration for Legacy `v2.0.0` Rows (Track A · A4)

*   **Pros**: Automatically heals pre-existing `PATH_B2`-tagged staged rows in older `project.sqlite` databases without re-running discovery.
*   **Cons**: Duplicates grounding-path classification logic on the read path (or adds operational migration complexity) solely to support disposable pre-release staged rows.
*   **Reason for Rejection**: Rejected by author: backward compatibility with pre-existing `v2.0.0` staged rows is out of scope; fixing write-time grounding classification (`derive_batch_grounding_paths` in `coord_propose_ontology_delta`) keeps one single source of truth and existing test projects simply re-run discovery.

### Alternative F: Hard-Fail `stage_coordinator_proposed_ops` on Unmatched LLM Attributes, or Rely Only on `DeltaStageResp.diagnostics` Without UI `review_flags` (Track A · A2)

*   **Pros**: Hard-failing avoids staging incomplete LLM ops; diagnostics-only avoids adding `review_flags` to `StagedCandidateSpec` and visibility DTOs.
*   **Cons**: Post-turn `stage_coordinator_proposed_ops` has no retry loop, so raising a hard error aborts the entire Step 4 discovery run and wastes all Phase B tokens. Relying only on backend `DeltaStageResp.diagnostics` hides uncertain or unmatched LLM inline attributes from stewards in the UI.
*   **Reason for Rejection**: Rejected by author: combining unambiguous exact-column backfill with typed `review_flags` on `StagedCandidateSpec` (plus `DeltaStageResp.diagnostics` telemetry) avoids run aborts while making uncertain LLM attributes directly visible to stewards.

### Alternative G: Forbid LLM-Authored `AddConcept` Operations on Held Tables (Track A · A2)

*   **Pros**: Forces every structured table through deterministic Step-3 projection so incomplete LLM `table_bindings` cannot occur on held tables.
*   **Cons**: Breaks free-text hold answers, custom multi-table concepts, and document-assisted concepts where deterministic heuristics cannot resolve the business model alone.
*   **Reason for Rejection**: Rejected by author: the LLM must remain able to author `AddConcept` operations directly, complemented by deterministic BK-hold re-entry for standard holds and single-choke-point binding backfill + `review_flags` enforcement.

### Alternative H: Remove `<MiniMap>` Globally from `BipartiteGraphCanvas` (Track B · B2)

*   **Pros**: One-line deletion in `BipartiteGraphCanvas.tsx` with no new props.
*   **Cons**: `BipartiteGraphCanvas` is shared with Stage 3's full-width `VaultZoneExplorerTab` (`VaultZoneExplorerTab.tsx:355-361`), where the MiniMap is needed to navigate large Hub/Link/Satellite zone graphs.
*   **Reason for Rejection**: Rejected to preserve Stage 3 Vault lineage ergonomics; adding an optional `showMiniMap?: boolean` prop (default `true`, `false` on `FocusedConceptGraphPanel`) fixes the narrow Stage 2 pane without regressing Stage 3.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:** Sample values surfaced in `TentativeMatchSpec.sample_values` (max 5 values) MUST be omitted (`[]`) whenever `cp.pii_tags` or `inferred_value_profile.shape.pii_suppressed` is set, and all telemetry/diagnostics counters (`TOOL_RESULT`, `DeltaStageResp.diagnostics`, `AuditLogRecord.details`) must remain 100% PII-free and pass `check_quote_no_leaks` / redacted-placeholder checks.
*   **Performance & Latency:**
    *   `BrokerToolContext` caches `table_profiles_by_id` once per discovery run instead of reloading SQLite profiles on every `coord_propose_ontology_delta` chunk.
    *   `POST /ontology/accountability` is debounced (`180ms`) with `AbortController` cancellation and stale-while-revalidate rendering so rapid steward clicks feel responsive without request races.
    *   `coord_ground_columns` continues to enforce the `<= 64 KB` MCP payload cascade (`_apply_size_cascade`) when returning `clarification_questions`, `held_table_ids`, and `tentative_count`.
    *   Glossary drafts `> 512 KiB` remain manual-parse only to protect main-thread responsiveness.
*   **Observability:** Emit structured, PII-free counters at two checkpoints:
    1.  Step 4 (`TOOL_RESULT` events for `phase_b_grounding_snapshot` and `propose_ontology_delta`, plus `DeltaStageResp.diagnostics`): `ap12_vetoed_count`, `ap12_classified_count`, `llm_backfill_bound_count`, `llm_ambiguous_attr_count`, `llm_unmatched_attr_count`, `tentative_r8_count`, `entry_path`.
    2.  Step 5 (`ONTOLOGY_COMMITTED` `AuditLogRecord.details`): `steward_tentative_confirmed_count`, `steward_manual_bind_count`, `steward_user_excluded_count`.
    3.  Delta compiler errors (`compile_and_apply_deltas`): include `op_index` and `op_type` on `400`/`404` failures.
*   **Architectural & Code-Health Invariants:**
    *   Preserve the 5-layer import DAG (`tests/architecture/test_import_contracts.py`).
    *   Keep every modified and newly created module strictly below the `D16` `< 5,000`-token ceiling (`tests/architecture/test_module_token_budget.py`) and zero pylint `duplicate-code` clone violations.
    *   Keep `schemas/v2/openapi.json` and `web/src/api/types.generated.ts` synchronized via `export_contracts --check` and `bun run --cwd web codegen`.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

All paths below are relative to the repository root. Track B files have zero backend or contract overlap with Track A and ship first in Phase 1.

### Target Files & Incremental Phases

#### Phase 1 — Track B: Independent Frontend UI Fixes

##### 1. `web/src/components/Step4HoldPanels.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Component (Track B1)
*   **Proposed Changes**: Key local glossary draft state inside `DraftGlossaryPanel` by `revisionKey = glossary?.draft_sha256 ?? glossary?.active_sha256 ?? "empty"` so `draftYaml` reflects server bootstrap or regeneration YAML synchronously on first render without waiting for a post-paint `useEffect`, while leaving unsaved edits untouched on identical-SHA refreshes. Pass `syncKey={revisionKey}` to `<GlossaryVisualView>`. Change `"Bootstrap Glossary Draft"` button copy to `"Bootstrapping Glossary Draft…"` while `busy`. Update mobile pane toggle classes on lines 412 and 465 from `glossary-pane-hidden-mobile` to `glossary-pane-hidden` (matching `tokens.css:1089`). Update the rejection input placeholder on line 487 from `"Optional feedback to reject draft..."` to `"Required: describe what to change in this draft..."`.

##### 2. `web/src/components/GlossaryVisualView.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Component (Track B1)
*   **Proposed Changes**: Accept optional `syncKey?: string` prop. Replace the `mountedRef` initial-skip guard (lines 74–86) with `lastSyncKeyRef`: whenever `syncKey` changes (bootstrap, draft regeneration, or pin), synchronously parse drafts `<= 512 KiB` on frame 0 and reset local search, filter, and page state; drafts `> 512 KiB` stay in explicit manual-refresh mode with a size-limit banner and **Refresh Visual Preview** button. Retain the `280ms` debounce for interactive YAML keystrokes within the same `syncKey`.

##### 3. `web/src/components/BipartiteGraphCanvas.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Flow Component (Track B2)
*   **Proposed Changes**: Add optional props `showMiniMap?: boolean` (default `true` so Stage 3 `VaultZoneExplorerTab.tsx:355-361` is unaffected) and `fitViewPadding?: number` (default `0.2`). Render `<MiniMap>` conditionally when `showMiniMap` is `true`. Set `cursor: default` on non-clickable bronze/source-table nodes in `BipartiteNodeView`. Add an inner child component using `useReactFlow()` that calls `fitView({ padding: fitViewPadding, duration: 150 })` whenever asynchronous ELK layout completes (`laidOutNodes` updates).

##### 4. `web/src/components/ConnectedConceptsPanel.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Component (Track B2)
*   **Proposed Changes**: Pass `showMiniMap={false}` and `fitViewPadding={0.22}` to `<BipartiteGraphCanvas>` inside `FocusedConceptGraphPanel`. Add `truncated: boolean` to the return value of `buildFocusedConceptGraphSlice` (`true` only when the 60-node cap drops nodes). Rename the heading from `"1-Hop Neighborhood Graph (≤ 60 nodes)"` to `"Connected Concepts & Source Tables"`, rendering the truncation notice only when `truncated === true`. Apply `formatKeyTierLabel` at line 210 when displaying bound column key tiers.

##### 5. `web/src/styles/tokens.css` (Modify)
*   **Type / Scope**: CSS Design Tokens (Track B1, B2)
*   **Proposed Changes**: Add `overflow: hidden` to `.dag-canvas` (lines 608–617) so rounded corners clip canvas overlays without bleed, and verify `.glossary-pane-hidden` (line 1089) applies below `1024px`.

##### 6. `web/tests/stage2_glossary_and_holds.test.ts` & `web/tests/stage2_explorer_evidence_accountability.test.ts` (Modify — Phase 1)
*   **Type / Scope**: Bun / TypeScript Frontend Unit & Component Tests (Track B1, B2)
*   **Proposed Changes**:
    *   In `stage2_glossary_and_holds.test.ts`: test Track B1 immediate (0ms) `GlossaryVisualView` render on `EMPTY -> DRAFT_PENDING` bootstrap transition, filter/page reset on `Reject Draft` regeneration, unsaved edit preservation on identical-SHA refresh, `> 512 KiB` manual-sync banner (preserving `"Refresh Visual Preview"` at line 750), `.glossary-pane-hidden` mobile class toggle (updating assertions at lines 785 and 793 from `"glossary-pane-hidden-mobile"` to `"glossary-pane-hidden"`), busy bootstrap button copy (`"Bootstrapping Glossary Draft…"`), and required-feedback rejection placeholder (`"Required: describe what to change in this draft..."`).
    *   In `stage2_explorer_evidence_accountability.test.ts`: test `FocusedConceptGraphPanel` passing `showMiniMap={false}` while `VaultZoneExplorerTab` retains `showMiniMap={true}`, and update existing assertions at lines 1488 and 1512 for the renamed `"Connected Concepts & Source Tables"` heading.

##### Phase 1 Checkpoint
*   `bun run --cwd web typecheck`
*   `bun run --cwd web lint`
*   `bun run --cwd web test`
*   `bun run --cwd web build`

#### Phase 2 — Track A: Layer-1 Models & Contract Codegen

##### 7. `src/opendv/models/project.py` (Modify)
*   **Type / Scope**: Python Layer-1 StrictModel Schema (Track A2, A3)
*   **Proposed Changes**: Define `ReviewFlagKind = Literal["UNMATCHED_INLINE_ATTRIBUTE", "AMBIGUOUS_TABLE_MATCH"]` and `TentativeMatchSpec(StrictModel)` (`table_id: str`, `col_name: str`, `suggested_target_uri: str | None = None`, `suggested_label: str`, `confidence_point: float`, `confidence_lower: float`, `confidence_upper: float`, `review_reason: str`, `sample_values: list[str] = Field(default_factory=list)`, `runner_ups: list[str] = Field(default_factory=list)`). Extend `StagedCandidateSpec` with additive default fields `review_flags: list[ReviewFlagKind] = Field(default_factory=list)`, `requires_confirmation: bool = False`, and `tentative_match: TentativeMatchSpec | None = None`.

##### 8. `src/opendv/models/wire_dtos_visibility.py` (Modify)
*   **Type / Scope**: Python Layer-1 Visibility Wire DTOs (Track A2–A5)
*   **Proposed Changes**:
    *   Define `ColumnAccountabilityState = Literal["MAPPED", "CONFIRMED_EXCLUSION", "STAGED_UNACCEPTED", "NEEDS_CONFIRMATION", "SUGGESTED_EXCLUSION", "UNMAPPED"]`.
    *   Extend `ColumnAccountabilityEntry` with `state: ColumnAccountabilityState`, `sql_type: str = "VARCHAR"`, `logical_type: PortableLogicalType = "UTF8_STRING"`, `nullable: bool = True`, `is_pii: bool = False`, `staged_candidate_ids: list[str] = Field(default_factory=list)`, `tentative_candidate_id: str | None = None`, `tentative_concept_uri: str | None = None`, `tentative_ops: list[dict[str, Any]] = Field(default_factory=list)`, and `tentative_match: TentativeMatchSpec | None = None`.
    *   Extend `ColumnAccountabilityResp` with `staged_unaccepted_count: int = 0` and `needs_confirmation_count: int = 0`.
    *   Add `OntologyAccountabilityPreviewReq(StrictModel)` (`base_revision_id: str | None = None`, `operations: list[OntologyDelta] | None = None`, `yaml_text: str | None = None`, `confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)`) with `@model_validator(mode="after")` rejecting `operations is not None and yaml_text is not None` via `ValueError("Provide at most one of yaml_text or operations")` (when both are `None`, preview evaluates the committed base directly).
    *   Define `TentativeConceptItem(StrictModel)` (`candidate_id: str`, `ops: list[dict[str, Any]]`, `match: TentativeMatchSpec`), add `code_count: int = Field(default=0, ge=0)` to `OntologyConceptSummary` and `OntologyConceptDetailResp`, extend `OntologyConceptSummary` with `item_kind: Literal["concept", "enumeration"] = "concept"`, `review_flags: list[ReviewFlagKind] = Field(default_factory=list)`, and `pending_confirmation_count: int = 0`, and extend `OntologyConceptDetailResp` with `item_kind: Literal["concept", "enumeration"] = "concept"`, `review_flags: list[ReviewFlagKind] = Field(default_factory=list)`, and `tentative_items: list[TentativeConceptItem] = Field(default_factory=list)`.

##### 9. `src/opendv/models/__init__.py` (Modify)
*   **Type / Scope**: Python Layer-1 Public Package Exports (Track A2–A5)
*   **Proposed Changes**: Re-export `ReviewFlagKind`, `TentativeMatchSpec`, `TentativeConceptItem`, `ColumnAccountabilityState`, and `OntologyAccountabilityPreviewReq`.

##### 10. `schemas/v2/openapi.json` & `web/src/api/types.generated.ts` (Modify — Generated)
*   **Type / Scope**: OpenAPI Contract & Generated TypeScript Types (Track A2–A5)
*   **Proposed Changes**: Regenerate via `uv run python -m opendv.cli.export_contracts` and `bun run --cwd web codegen` so Layer-1 schemas synchronize before Phase 3–4 backend work (regenerated once more at Phase 4 Checkpoint after registering `POST /api/v1/projects/{project_id}/ontology/accountability`).

##### Phase 2 Checkpoint
*   `uv run python -m opendv.cli.export_contracts`
*   `uv run python -m opendv.cli.export_contracts --check`
*   `bun run --cwd web codegen`
*   `uv run pytest tests/architecture/test_import_contracts.py`
*   `uv run mypy src/opendv/models`

#### Phase 3 — Track A1–A3: Projection, Verifier, & MCP/Orchestration Backend

##### 11. `src/opendv/service/workflows/_grounding_reranker_helpers.py` (Modify)
*   **Type / Scope**: Python Layer-4 Grounding Heuristics (Track A1 — check `D16` `< 5,000`-token ceiling at Phase 3 Checkpoint; module is 510 lines)
*   **Proposed Changes**: Extend `looks_like_enum_column(c, cp, *, allow_pk=False, row_count_est: int | None = None)` (lines 99–116) so that when `allow_pk=True`, `len(observed_enum_values) <= 25` does not return `True` for all-unique small-sample columns (`distinct_ratio >= 0.99` and `row_count_est is not None and row_count_est <= 25` without `enumeration`/`code_classifier` grounding or `_ENUM_SUF`). Keep `allow_pk=False` unchanged to preserve Step-3 descriptive enum columns.

##### 12. `src/opendv/service/workflows/_grounding_tentative_helpers.py` (Create)
*   **Type / Scope**: Python Layer-4 Tentative Grouping & PII Redaction Helper (Track A3 — keeps `_grounding_projection_helpers.py` under `D16` `< 5,000` tokens)
*   **Proposed Changes**: Define `TentativeDeltaGroup(StrictModel)` (`concept_uri: str`, `concept_name: str`, `ops: list[OntologyDelta]`, `tentative_match: TentativeMatchSpec`) and `build_tentative_r8_group(tid, c, cp, target_concept_uri, target_concept_name)`. Skip tentative emission (`return None`, leaving the column `UNMAPPED` for Coverage remediation) when `not c.choices`. Otherwise build `[AddAttribute(name=col_name, is_business_key=False, standard_property_uri=None, ...), AddTableBinding(concept_uri=target_concept_uri, binding=ConceptTableBinding(..., attribute_name=col_name))]` plus `TentativeMatchSpec` from `top = c.choices[0]` (`suggested_target_uri=top.term_uri`, `suggested_label=top.label`, `confidence_point=top.confidence.point`, `confidence_lower=top.confidence.lower`, `confidence_upper=top.confidence.upper`, `review_reason=c.review_reason or c.no_match_category or "competing_candidates"`, setting `sample_values=[]` whenever `cp.pii_tags` or `inferred_value_profile.shape.pii_suppressed` is set, else `observed_enum_values[:5]` or `[str(v) for v in cp.sample_values[:5]]`, and `runner_ups=[cand.label for cand in c.choices[1:4]]`).

##### 13. `src/opendv/service/workflows/_grounding_projection.py` (Modify)
*   **Type / Scope**: Python Layer-4 Deterministic Grounding Projection (Track A1, A2, A3)
*   **Proposed Changes**:
    *   In `_detect_ap12_tables` (lines 79–153): pass `row_count_est=tp.row_count_est` to `looks_like_enum_column(..., allow_pk=True, row_count_est=tp.row_count_est)`; veto AP-12 when `tbl.inferred_table_anchors` contains a qualifying `_ANC` anchor (`>= GROUNDING_MIN_CONFIDENCE`, `skos:exactMatch`/`skos:closeMatch`) or the candidate key has `archetype == "identifier"`; for unkeyed tables (`not declared_pks`), require positive lookup evidence (`tid in incoming_tids`, or `enumeration`/`code_classifier` grounding, or `_ENUM_SUF`/`ref_`/`lookup_` naming); emit structured AP-12 decision records (`ap12_decisions`).
    *   In `project_grounding_to_deltas` (lines 261–294): scope non-PII `steward_answers` keys to both raw `tid` and `slugify_identifier(tid)` (`f"q-{tid}-"`, `f"q-{_slug(tid)}-"`, `f"q-pk-{tid}"`, `f"q-pk-{_slug(tid)}"`, `tid`, `_slug(tid)`), explicitly excluding `q-pii-pk-*` and `q-junc-*` keys; match trimmed answers case-insensitively against non-excluded columns of `tid`; assign `override_bk_col[tid] = matched_col`; and remove `matched_col` from `r8m[tid]` before Step-3 tentative projection.
    *   Filter emitted tentative non-BK `r8` question IDs matching `f"q-{_slug(tid)}-{_slug(col)}"` out of `proj_res.clarification_questions`; for `tid in hld`, retain `f"q-{_slug(tid)}-{_slug(col)}"` when `not pks` or `col in pk_names`, and emit `ClarificationQuestion(question_id=f"q-pk-{_slug(tid)}", ...)` when `tid in hld` has no other structural hold question so `build_final_hold_inputs()` merges only structural holds.
    *   Type `GroundingProjectionResult.tentative_deltas: list[TentativeDeltaGroup]` and `ap12_decisions: list[dict[str, Any]]`, keeping `suggested_deltas` grounded so Mode-1 CLI `ontology_stateless.py:557` never auto-commits `r8` columns.

##### 14. `src/opendv/service/workflows/_grounding_projection_helpers.py` (Modify)
*   **Type / Scope**: Python Layer-4 Step-3 Projection Helpers (Track A3, A4)
*   **Proposed Changes**:
    *   Import `_sid` from `_grounding_orchestrator_helpers`. In `_row4` (lines 44–75): check `ap12_source_bindings` first; when empty/absent and `ap12_enum is None` and `tid` is provided, populate `source_table_bindings=[ConceptTableBinding(source_id=_sid(tid), table_id=tid, col_name=c.column_name)]` on inline `AddEnumeration` ops so `derive_batch_grounding_paths` classifies them as `PATH_B1`.
    *   In `_project_step3_table` (lines 238–461): accept `r8_cols` for non-held anchored tables (`tid in st.tc`); delegate non-BK `r8` columns to `build_tentative_r8_group(...)` and append non-`None` `TentativeDeltaGroup` results into the tentative accumulator (leaving `not c.choices` columns unmapped).

##### 15. `src/opendv/verifier/_v6b_ontology_ap.py` (Modify)
*   **Type / Scope**: Python Layer-2 Ontology Antipattern Verifier (Track A1)
*   **Proposed Changes**: Update `ONT-AP-002` (lines 284–298) using Layer-2 inputs (`GraphAOntology` and `SourceProfile`) so `is_small_lookup` is exempt when `bool(c.external_mappings)` or (`tp is not None and tp.row_count_est <= 25` and (`cp.shape_stats.distinct_ratio >= 0.99` if `cp.shape_stats is not None` else `cp.distinct_count_est >= tp.row_count_est`)).

##### 16. `src/opendv/verifier/_ontology_accountability.py` (Modify)
*   **Type / Scope**: Python Layer-2 Column Accountability Evaluator (Track A5)
*   **Proposed Changes**: Populate `sql_type`, `logical_type=map_sql_to_portable_type(cp.sql_type)` (imported from Layer-1 `opendv.models.vault_ir`), `nullable`, and `is_pii` from each `ColumnProfile` onto every `ColumnAccountabilityEntry` returned by `evaluate_column_accountability`. Preserve Layer-2 purity (no `service` imports).

##### 17. `src/opendv/service/_mcp_concept_binding_guard.py` (Create)
*   **Type / Scope**: Python Layer-4 Helper Module (Track A2 — keeps `_mcp_tools.py` under `D16` `< 5,000` tokens)
*   **Proposed Changes**: Implement `enforce_add_concept_bindings(op, *, table_profiles_by_id, held_table_ids)` receiving `table_profiles_by_id: dict[str, tuple[str, TableProfile]]` for non-`grounded_projection` `AddConcept` ops: exempt documentation-backed (`SCEN-04`) concepts (`source_citations`/`mcp_evidence` non-empty and `table_bindings` empty); perform unambiguous exact (case-insensitive) column backfill scoped to tables already referenced in `op.table_bindings` (or a single unambiguous `held_table_id` when empty) and upgrade `attribute_name=None` bindings in place; stamp `UNMATCHED_INLINE_ATTRIBUTE` / `AMBIGUOUS_TABLE_MATCH` without hard-aborting; and return `(updated_op, review_flags, diagnostics, telemetry_counts)` with `VerifierDiagnostic(gate="ONT", rule_id="ONT-BIND-UNMATCHED"|"ONT-BIND-AMBIGUOUS", severity="WARN", entity_name=op.concept_name, concept_uri=op.concept_uri, message=...)` and keys `llm_backfill_bound_count`, `llm_ambiguous_attr_count`, `llm_unmatched_attr_count`.

##### 18. `src/opendv/service/_mcp_tools.py` (Modify)
*   **Type / Scope**: Python Layer-4 Canonical Staging Choke Point (Track A2, A3, A4)
*   **Proposed Changes**: Add `table_profiles_by_id: dict[str, tuple[str, TableProfile]]`, `held_table_ids: list[str]`, and `answered_question_ids: list[str]` to `BrokerToolContext` (with lazy population of `table_profiles_by_id` via `load_source_profiles_for_wave` inside `_mcp_tools.py` on first call so no `mcp_broker.py` change is needed). In `coord_propose_ontology_delta`, run `enforce_add_concept_bindings` (Track A2) and `derive_batch_grounding_paths(ops, base_ontology=base_ont, existing_staged=existing_staged)` (Track A4). Add `stage_tentative_candidate_groups(ctx, groups: Sequence[TentativeDeltaGroup])` creating ONE `StagedCandidateSpec(staged_ops=group.ops, requires_confirmation=True, tentative_match=group.tentative_match)` per group via `_build_staged_candidate`. Populate `DeltaStageResp.diagnostics` (line 412) and emit PII-free `TOOL_RESULT` telemetry (`llm_backfill_bound_count`, `llm_ambiguous_attr_count`, `llm_unmatched_attr_count`, `entry_path`).

##### 19. `src/opendv/service/_mcp_receipt_helpers.py` (Modify)
*   **Type / Scope**: Python Layer-4 MCP Payload Size Cascade (Track A3)
*   **Proposed Changes**: In `_apply_size_cascade` (lines 348–364), add Stage-6 trimming after `apply_size_cascade_items` when `_json_bytes(payload) > limit`: first replace each question's `sample_rows` list with `[]`, then pop trailing entries from `payload["clarification_questions"]` and set `payload["clarification_questions_truncated"] = True` until within the 64 KB limit.

##### 20. `src/opendv/service/_mcp_grounding_tool.py` (Modify)
*   **Type / Scope**: Python Layer-4 MCP `ground_columns` Tool (Track A3)
*   **Proposed Changes**: Normalize `ctx.steward_answers` into `dict[str, str]` upfront (before `compute_overlay_sha256` at line 153 and `build_project_knowledge_source` at line 180, passing dicts through and pairing sequence answers with `ctx.answered_question_ids`, or deriving `answered_question_ids = list(normalized_answers.keys())` when mapping), pass `answered_question_ids` and normalized answers into `project_grounding_to_deltas` (lines 201–210), and return `clarification_questions`, `clarification_questions_truncated`, `held_table_ids`, and `tentative_count` in the payload (lines 297–303) bounded by `_apply_size_cascade`.

##### 21. `src/opendv/service/workflows/_discovery_run_ctx.py` (Modify)
*   **Type / Scope**: Python Layer-4 Step 4 Coordinator Prompt & Digest (Track A2)
*   **Proposed Changes**: Update `format_step4_prompt()` (lines 335–345) to show multi-column `table_bindings` with explicit `attribute_name` for every mapped attribute on `AddConcept`. Update `build_post_pin_projection_digest()` (lines 218–280) to include a `Held / Unbound Tables` manifest listing each `held_table_id` with its full column list (bypassing the 12-column cap for held tables).

##### 22. `src/opendv/agents/packs/ontology-first-mate/SKILL.md` (Modify)
*   **Type / Scope**: Agent Pack Prompt Instructions (Track A2)
*   **Proposed Changes**: Update line 32 in lockstep with `_discovery_run_ctx.py` so MCP-driven coordinator sessions receive identical multi-column `table_bindings` (`attribute_name`) instructions and the `SCEN-04` documentation-backed exemption.

##### 23. `src/opendv/service/workflows/_discovery_run_phases.py`, `_discovery_run_post.py`, & `_discovery_run.py` (Modify)
*   **Type / Scope**: Python Layer-4 Phase B Orchestration & Hold Resolution (Track A1, A2, A3 — extract Phase-B snapshot helper into `_discovery_run_phase_b_helpers.py` if `_discovery_run_phases.py` exceeds the `D16` `< 5,000`-token ceiling)
*   **Proposed Changes**:
    *   In `_discovery_run_phases.py`: pass `held_table_ids` into `build_post_pin_projection_digest`; stage `proj_res.tentative_deltas` via `stage_tentative_candidate_groups`; emit `ap12_vetoed_count`, `ap12_classified_count`, and `tentative_r8_count` in a `TOOL_RESULT` `RunStreamEvent` (`tool="phase_b_grounding_snapshot"`); return structural `clarification_questions` alongside `post_pin_digest` across all return paths (updating the `if not table_profiles:` early return at line 356 to return the matching 3-tuple).
    *   In `_discovery_run_post.py` and `_discovery_run.py`: update the 3-tuple unpack at `_discovery_run.py:479` and deterministically merge the filtered structural `proj_res.clarification_questions` into `build_final_hold_inputs()` so the LLM cannot drop structural holds.

##### Phase 3 Checkpoint
*   `uv run pytest tests/verifier/test_ontology_accountability.py tests/service/test_step4_harness_mcp_parity.py tests/grounding/test_cli_rest_and_mcp_grounding.py`
*   `uv run ruff check src/opendv/service src/opendv/verifier`
*   `uv run mypy src/opendv/service src/opendv/verifier`

#### Phase 4 — Track A4: Grounding Paths, Staged Visibility, Accountability Preview API, & CLI

##### 24. `src/opendv/service/workflows/_ontology_deltas.py` (Modify)
*   **Type / Scope**: Python Layer-4 Delta Compiler (Track A4, Observability)
*   **Proposed Changes**: Add a shared topological op-ordering helper `sort_additive_deltas(ops)` and include `op_index` and `op_type` (without non-existent `candidate_id`) in `400`/`404` `OpenDVError` messages emitted by `compile_and_apply_deltas`, preserving existing diagnostic substrings asserted by `tests/service/test_ontology_delta_commit.py`.

##### 25. `src/opendv/service/_mcp_tool_helpers.py` (Modify)
*   **Type / Scope**: Python Layer-4 Grounding-Path Classification (Track A4)
*   **Proposed Changes**: Replace isolated `_derive_grounding_path(op)` (lines 109–126) with batch- and history-aware write-time classification `derive_batch_grounding_paths(ops, *, base_ontology, existing_staged=())` covering all 16 `AGENT_ADDITIVE_OPS` (`AddEnumeration` with `source_table_bindings` -> `PATH_B1`, `AddRelationship` with `source_table_id` + cols or receipt-backed standard property -> `PATH_B1`, `AddAttribute` with matching column binding across committed + existing staged + batch or citation/MCP evidence -> `PATH_B1`, orphan `AddAttribute` -> `PATH_B2`, key/governance/metadata ops inherit parent concept path capped at `PATH_B2`).

##### 26. `src/opendv/service/workflows/_staged_merge.py` (Modify)
*   **Type / Scope**: Python Layer-4 Staged Overlay Merger (Track A3, A4)
*   **Proposed Changes**: Skip candidates with `requires_confirmation is True` in `merge_staged_candidates()` so unconfirmed tentative `r8` bindings never count as `MAPPED` or leak into Turtle export / `OverlayKnowledgeSource`. Extend `_fold_non_concept_op` (lines 138–240) to fold the 7 previously ignored additive op types (`AddEnumerationCode`, `AddSynonym`, `AddExternalMapping`, `AddMcpEvidence`, `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `SetParentConcept`) and export the shared non-concept fold helper for reuse in `_visibility_ontology_staged.py`.

##### 27. `src/opendv/service/workflows/_visibility_ontology_enums.py` (Create)
*   **Type / Scope**: Python Layer-4 Staged Enumeration Visibility Helper (Track A4 — keeps `_visibility_ontology_staged.py` under `D16` `< 5,000` tokens)
*   **Proposed Changes**: Implement Pass-4 enumeration indexing over active staged `AddEnumeration` / `AddEnumerationCode` candidates, linking code lists to referencing concepts and emitting typed `item_kind="enumeration"` summaries/details using exact `OntologyEnumeration` field mappings: `concept_uri=enum.enum_uri`, `concept_name=enum.enumeration_name`, `item_kind="enumeration"`, `code_count=len(codes)`, `table_bindings=enum.source_table_bindings`, `attributes=[]`, `relationships=[]`, `external_mappings=[]`, `review_flags=[]`, `pending_confirmation_count=0`.

##### 28. `src/opendv/service/workflows/_visibility_ontology_staged.py` & `src/opendv/service/workflows/_visibility_ontology.py` (Modify)
*   **Type / Scope**: Python Layer-4 Visibility Staged Read Models (Track A2, A3, A4 — check `D16` `< 5,000`-token ceiling at Phase 4 Checkpoint; extract enumeration detail merging into `_visibility_ontology_enums.py` if `_visibility_ontology.py` exceeds 5,000 tokens)
*   **Proposed Changes**: Segregate `requires_confirmation=True` candidates out of `StagedConceptAggregate.staged_ops` / `candidate_ids` into `tentative_items: list[TentativeConceptItem]`; surface `review_flags`, `code_count`, and `pending_confirmation_count` on `OntologyConceptSummary` and `OntologyConceptDetailResp`; reuse the shared non-concept fold helper exported from `_staged_merge.py` to avoid duplicate-code clones; call `_visibility_ontology_enums.py` so staged `AddEnumeration` and `AddEnumerationCode` items appear as `item_kind="enumeration"` in `list_ontology_concepts(layer="staged"|"all")` and `get_ontology_concept_detail`.

##### 29. `src/opendv/service/workflows/_discovery_ontology.py` (Modify)
*   **Type / Scope**: Python Layer-4 Ontology Compilation & Commit Telemetry (Track A4, Observability — extract commit telemetry calculation into `_discovery_ontology_telemetry.py` if `_discovery_ontology.py` exceeds the `D16` `< 5,000`-token ceiling)
*   **Proposed Changes**: Extract shared module-level function `compile_ontology_candidate(project_service, *, project_id, base, operations, yaml_text, locks, receipts_by_id, profiles, fibo_loader: FiboReferenceOntologyLoader | None)` called by both `DiscoveryOntologyHelper._compile_candidate` and `preview_ontology_accountability`. In `commit_ontology`, record PII-free counts inside `ONTOLOGY_COMMITTED` `AuditLogRecord.details`:
    *   `steward_tentative_confirmed_count`: count of `req.committed_proposal_ids` whose staged candidate has `requires_confirmation is True`.
    *   `steward_manual_bind_count`: count of `AddTableBinding` ops in `req.operations` whose `(concept_uri, binding.table_id, binding.col_name)` tuple is absent from active staged candidates.
    *   `steward_user_excluded_count`: count of `category == "user_excluded"` entries in `req.confirmed_exclusions` not already present in `base.column_exclusions`.

##### 30. `src/opendv/service/workflows/_visibility_accountability.py` (Modify)
*   **Type / Scope**: Python Layer-4 Accountability Preview Service (Track A4)
*   **Proposed Changes**:
    *   Refactor `get_ontology_accountability()` to evaluate committed `base_ont` and overlay active staged candidate status strictly using precedence `MAPPED` > `CONFIRMED_EXCLUSION` > `NEEDS_CONFIRMATION` > `STAGED_UNACCEPTED` > `SUGGESTED_EXCLUSION` > `UNMAPPED` (never folding unaccepted staged candidates into `MAPPED`).
    *   Add `preview_ontology_accountability(project_service, project_id, req: OntologyAccountabilityPreviewReq, *, fibo_loader: FiboReferenceOntologyLoader | None = None, wave_id: str | None = None)` enforcing `check_base_revision_match` (`409` on stale `base_revision_id`) and raising `400` (`ErrorCode.SYNTAX_INVALID_ARGUMENT`) on invalid YAML/operations; run `compile_ontology_candidate` (or committed `base_ont` when both `operations` and `yaml_text` are `None`) + `merge_confirmed_exclusions` + `evaluate_column_accountability`, then overlay `STAGED_UNACCEPTED` and `NEEDS_CONFIRMATION` (`tentative_candidate_id`, `tentative_concept_uri`, `tentative_ops`, `tentative_match`) while maintaining `mapped_count + confirmed_exclusion_count + staged_unaccepted_count + needs_confirmation_count + suggested_exclusion_count + unmapped_count == total_columns` and `commit_allowed == (staged_unaccepted_count == 0 and needs_confirmation_count == 0 and suggested_exclusion_count == 0 and unmapped_count == 0)`.

##### 31. `src/opendv/service/_app_service_visibility.py` (Modify)
*   **Type / Scope**: Python Layer-4 Service Facade Mixin (Track A4)
*   **Proposed Changes**: Declare `matcher: FiboPackQueryAdapter` on `_AppServiceVisibilityMixin` and add `preview_ontology_accountability(self, project_id: str, req: OntologyAccountabilityPreviewReq, *, wave_id: str | None = None) -> ColumnAccountabilityResp` delegating to `_visibility_accountability.preview_ontology_accountability(..., fibo_loader=self.matcher.loader, wave_id=wave_id)`.

##### 32. `src/opendv/api/_routes_visibility.py` (Modify)
*   **Type / Scope**: Python Layer-5 FastAPI Visibility Router (Track A4)
*   **Proposed Changes**: Register read-only preview route `POST /api/v1/projects/{project_id}/ontology/accountability` accepting `OntologyAccountabilityPreviewReq` and returning `ColumnAccountabilityResp` (matching `GET /api/v1/projects/{project_id}/ontology/accountability`).

##### 33. `src/opendv/cli/_commands_visibility.py` (Modify)
*   **Type / Scope**: Python CLI Accountability Formatting (Track A4)
*   **Proposed Changes**: Include `staged_unaccepted={res.staged_unaccepted_count}` and `needs_confirmation={res.needs_confirmation_count}` in `_fmt_accountability` header (lines 118–152), and format `STAGED_UNACCEPTED` rows (joining `entry.staged_candidate_ids`) and `NEEDS_CONFIRMATION` rows (`entry.tentative_match.suggested_label` + confidence %) rather than falling through to `"unmapped"`.

##### 34. `tests/service/test_stage2_binding_and_accountability_parity.py` (Create)
*   **Type / Scope**: Python Unit & Integration Regression Suite (Track A1–A4)
*   **Proposed Changes**: End-to-end and unit regression suite reproducing exact `demo-v201` scenarios:
    *   `(1)` Track A1: unkeyed 3-row `sample_accounts.csv` with entity anchor -> `AddConcept` (not `AddEnumeration`), genuine lookup CSV -> `AddEnumeration`, Step-3 descriptive enum column -> no regression, Layer-2 `ONT-AP-002` parity.
    *   `(2)` Track A2: non-PII BK-hold deterministic re-entry (`r8m[tid]` cleared across `source_id:table_name` slugified IDs), LLM-authored `AddConcept` backfill on both post-turn JSON and direct MCP `propose_ontology_delta`, multi-table collision -> `AMBIGUOUS_TABLE_MATCH`, unmatched inline attribute -> `UNMATCHED_INLINE_ATTRIBUTE`, documentation-backed (`SCEN-04`) concept -> exempt, `DeltaStageResp.diagnostics` populated (`gate="ONT"`, `severity="WARN"`).
    *   `(3)` Track A3: non-BK `r8` (`trades.settlement_currency`) -> grouped `TentativeDeltaGroup` + single `StagedCandidateSpec(requires_confirmation=True)` filtered out of `clarification_questions`, excluded from `merge_staged_candidates` & Mode-1 CLI `ontology_stateless.py:557`, PII sample-value redaction, empty-`choices` skipped (`UNMAPPED`), structural PK `r8` & unkeyed held table -> merged into `build_final_hold_inputs`, `coord_ground_columns` Stage-6 cascade (`sample_rows` stripped) within 64 KB.
    *   `(4)` Track A4: write-time `derive_batch_grounding_paths` across all 16 `AGENT_ADDITIVE_OPS` (multi-chunk & multi-turn `existing_staged`, `PATH_B2` parent propagation, `_row4` inline enums), `_staged_merge.py` all op types, staged `AddEnumeration` visibility (`code_count`), `sort_additive_deltas`, `409`/`400` preview errors, and 1:1 parity between `POST /api/v1/projects/{project_id}/ontology/accountability`, `POST /api/v1/projects/{project_id}/ontology/validate`, and `POST /api/v1/projects/{project_id}/ontology/commit`.

##### 35. `tests/api/test_visibility_routes.py`, `tests/verifier/test_ontology_accountability.py`, & `tests/service/test_step4_harness_mcp_parity.py` (Modify)
*   **Type / Scope**: Python API, Verifier, & MCP Parity Tests (Track A2–A5)
*   **Proposed Changes**: Add route tests for `POST /api/v1/projects/{project_id}/ontology/accountability` (ops mode, YAML mode, committed-base mode when both `None`, `409` stale revision, `400` invalid YAML/XOR, `STAGED_UNACCEPTED` and `NEEDS_CONFIRMATION` counts), verifier tests asserting `sql_type`/`logical_type`/`nullable`/`is_pii` population and non-BK `AddTableBinding(attribute_name=...)` behavior, and MCP parity assertions for `coord_ground_columns` + `coord_propose_ontology_delta`.

##### Phase 4 Checkpoint
*   `uv run python -m opendv.cli.export_contracts`
*   `uv run python -m opendv.cli.export_contracts --check`
*   `bun run --cwd web codegen`
*   `uv run python scripts/check_error_codes.py`
*   `uv run pytest tests/service/test_stage2_binding_and_accountability_parity.py tests/api/test_visibility_routes.py tests/verifier/test_ontology_accountability.py tests/service/test_ontology_delta_commit.py tests/service/test_step4_harness_mcp_parity.py tests/grounding/test_cli_rest_and_mcp_grounding.py tests/architecture/test_import_contracts.py tests/architecture/test_module_token_budget.py`
*   `uv run ruff check src tests`
*   `uv run mypy src`
*   `uv run pylint --disable=all --enable=duplicate-code --min-similarity-lines=8 src/opendv/service src/opendv/verifier src/opendv/models`

#### Phase 5 — Track A4–A5: Frontend Coverage Safety Valve, Evidence Inbox, & E2E Verification

##### 36. `web/src/api/visibilityTypes.ts` & `web/src/api/visibilityClient.ts` (Modify)
*   **Type / Scope**: TypeScript API Client & Types (Track A2–A5)
*   **Proposed Changes**: Export updated `ColumnAccountabilityEntry`, `ColumnAccountabilityResp`, `OntologyAccountabilityPreviewReq`, `TentativeMatchSpec`, `TentativeConceptItem`, and derived aliases `ColumnAccountabilityState = ColumnAccountabilityEntry["state"]` and `ReviewFlagKind = NonNullable<OntologyConceptSummary["review_flags"]>[number]` (because OpenAPI 3.1 inlines `Literal` aliases). Note OpenAPI 3.1 optionality (`?:`) for defaulted DTO properties: TypeScript consumers must default `(item.item_kind ?? "concept") === "concept"`, `entry.logical_type ?? "UTF8_STRING"`, `entry.sql_type ?? "VARCHAR"`, `entry.nullable ?? true`, `entry.is_pii ?? false`, `summary.code_count ?? 0`, `summary.review_flags ?? []`, and `detail.tentative_items ?? []`. Add `previewOntologyAccountability(projectId, req, signal?: AbortSignal)` to `visibilityClient.ts` calling `POST /api/v1/projects/${projectId}/ontology/accountability` (already exposed automatically via `createVisibilityApi` in `web/src/api/client.ts`).

##### 37. `web/src/store/runActions.ts` & `web/src/store/projectStore.ts` (Modify)
*   **Type / Scope**: Zustand Frontend Store State & Run Refresh (Track A4)
*   **Proposed Changes**: In `runActions.ts` (`refreshStep4PostFinish`, lines 203–222), fetch `api.getOntologyBundle(pid)` alongside glossary/vault status so `useProjectStore.ontologyBundle` refreshes immediately when Step 4 finishes. In `projectStore.ts` (`hydrateProjectShell`, lines 309–322), reset `ontologyBundle: null` when switching projects so stale bundles never linger.

##### 38. `web/src/components/ontologyQueueHelpers.ts` (Create)
*   **Type / Scope**: TypeScript Shared Queue, Ordering, & Label Helper (Track A4, A5 — keeps `ExtractedEvidenceTab.tsx` and `ColumnAccountabilityPanel.tsx` under `D16` `< 5,000` tokens)
*   **Proposed Changes**: Centralize:
    *   `(1)` `sortOntologyDeltasTopologically(ops)` (`AddConcept` -> `AddEnumeration` -> `AddEnumerationCode` -> `AddAttribute` -> `AddTableBinding` -> metadata/key/governance -> `AddRelationship`).
    *   `(2)` Unified `autoPrependStagedConcept(conceptUri, stagedOps, stagedCandidateIds, currentState)` refactored from `ConceptAttributeInspector.tsx:138-191`.
    *   `(3)` `buildManualBindOps(entry, targetConceptDetail, currentOps)` emitting non-BK `AddAttribute` (using server-computed `entry.logical_type ?? "UTF8_STRING"` only if missing from `targetConceptDetail.attributes`) + `AddTableBinding(binding={..., attribute_name: col_name})` and clearing conflicting `confirmedExclusions`.
    *   `(4)` `undoQueuedCandidate` / `undoManualColumnAction` helpers.
    *   `(5)` Complete 1:1 plain-English label formatters for primary UI copy: `PATH_A1` / `PATH_A2` / `PATH_B1` -> `"Ready to Accept"`, `PATH_B2` -> `"Needs Manual Review"`, `HIGH_CONFIDENCE` -> `"High Confidence"`, `MEDIUM_CONFIDENCE` -> `"Medium Confidence"`, `LOW_CONFIDENCE` / `QUARANTINED` -> `"Needs Review"`, `AMBIGUOUS` / `r8` -> `"Needs Confirmation"`, `surrogate_key` -> `"Surrogate Key"`, `audit_metadata` -> `"Audit Metadata"`, `technical_metadata` -> `"Technical Metadata"`, `user_excluded` -> `"Steward Excluded"`, `TIER_1_GLOBAL_STANDARD` / `TIER_1_GLOBAL_STD` -> `"Global Standard Key"`, `TIER_2_ENTERPRISE_SOR` -> `"Enterprise System-of-Record Key"`, `TIER_3_LOCAL_SCOPED` -> `"Local Scoped Key"`.

##### 39. `web/src/components/ontologyEvidenceHelpers.ts` & `web/src/components/ConceptAttributeInspector.tsx` (Modify)
*   **Type / Scope**: TypeScript Helpers & Concept Inspector (Track A2, A4, A5 — check `D16` `< 5,000`-token ceiling on `ConceptAttributeInspector.tsx` and `Step4HoldPanels.tsx`; extract attribute-row subcomponents if near limit)
*   **Proposed Changes**: Align `formatKeyTierLabel` (`TIER_1_GLOBAL_STANDARD`, backward-compatible alias `TIER_1_GLOBAL_STD`, `TIER_2_ENTERPRISE_SOR`, `TIER_3_LOCAL_SCOPED`) with Item 38's 1:1 mapping table while preserving existing `describeGroundingPath` detail strings (keeping `stage2_explorer_evidence_accountability.test.ts:1061–1344` green). Reuse unified `autoPrependStagedConcept` in `ConceptAttributeInspector.tsx` and render `review_flags` warning badges (**No Source Column Bound** / **Uncertain Column Match**) on flagged concepts and attributes.

##### 40. `web/src/components/OntologyExplorerTab.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Concept Inspector Tab Guard (Track A4)
*   **Proposed Changes**: Omit the `"Edit"` tab (`SetDescription`) whenever `detail.item_kind === "enumeration"` (treating `undefined` safely as `"concept"`), and reset `tab` to `"overview"` if `"edit"` was active when switching to an enumeration entry.

##### 41. `web/src/components/ExtractedEvidenceTentativeSection.tsx` (Create)
*   **Type / Scope**: TypeScript / React Subcomponent (Track A3 — keeps `ExtractedEvidenceTree.tsx` under `D16` `< 5,000` tokens)
*   **Proposed Changes**: Render dedicated per-row **Needs Confirmation** cards from `detail.tentative_items ?? []` (each `TentativeConceptItem` directly pairs `candidate_id`, `ops`, and `match`: displaying `table.column`, suggested target label, confidence %, plain-English review reason, and masked sample values with **Confirm** and **Dismiss** buttons plus **Undo** when queued).

##### 42. `web/src/components/ExtractedEvidenceTab.tsx` & `web/src/components/ExtractedEvidenceTree.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Stage 2 Evidence Inbox (Track A2, A3, A4)
*   **Proposed Changes**:
    *   Surface `item_kind === "enumeration"` entries with a distinct **Code List / Reference Table** badge and code-count summary (`summary.code_count ?? 0`).
    *   Update `acceptAllGrounded` to exclude both `PATH_B2` and `requires_confirmation` candidates, sort queued ops with `sortOntologyDeltasTopologically`, label the button `"Accept All Ready (N)"` with inline note `"M item(s) need individual confirmation"`, and enable the button whenever active grounded concepts or enumerations exist.
    *   Fix `ExtractedEvidenceTree.tsx:272, 338` (`accepted = groundedCids.every(...)`), mount `<ExtractedEvidenceTentativeSection>` for tentative rows, render `review_flags` badges, add **Undo** on every queued action, and align inbox header counts with active visible items.

##### 43. `web/src/components/ColumnAccountabilityRowActions.tsx` (Create)
*   **Type / Scope**: TypeScript / React Subcomponent (Track A3, A5 — enforces `D16` `< 5,000`-token ceiling)
*   **Proposed Changes**: Render inline per-column remediation controls inside `Column Coverage`, using a cached `api.getOntologyConceptDetail(projectId, targetConceptUri)` lookup on target selection/bind (and on tentative **Confirm** when `entry.tentative_concept_uri` is staged and absent from `pendingOps`) so `detail.attributes`, `detail.staged_ops`, and `detail.candidate_ids` are available:
    *   `(1)` For `NEEDS_CONFIRMATION` rows: display top candidate, confidence %, reason, and sample values with **Confirm** (consuming `entry.tentative_concept_uri`, `entry.tentative_ops`, and `autoPrependStagedConcept`), **Map to Concept**, and **Exclude**. When overriding a `NEEDS_CONFIRMATION` row via **Map to Concept** or **Exclude**, append `entry.tentative_candidate_id` to `dismissedProposalIds` (and revert on **Undo**) so it does not remain `QUARANTINED` after commit.
    *   `(2)` For `UNMAPPED` and unchecked `SUGGESTED_EXCLUSION` rows: searchable concept picker filtered to `(item.item_kind ?? "concept") === "concept"` (committed + staged concepts) + **Bind** (via `buildManualBindOps`) and **Exclude** (inline rationale input with `trimmed.length >= 15` live validation, labeled `"Steward Excluded"`, clearing conflicting manual binds).
    *   `(3)` **Undo** control for queued manual binds/exclusions.

##### 44. `web/src/components/ColumnAccountabilityPanel.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Column Coverage Drawer (Track A4, A5)
*   **Proposed Changes**: Delete the 115-line `applyClientOverlay` heuristic simulation. Fetch `POST /api/v1/projects/{project_id}/ontology/accountability` via `previewOntologyAccountability` immediately on open and debounced (`180ms`) with `AbortController` + stale-while-revalidate display (`"Updating coverage…"` status indicator, inline warning banner on intermediate YAML compile errors). Fetch target concepts via `listOntologyConcepts(projectId, { layer: "all", limit: 200 })` unconditionally on drawer open, and maintain a URI-keyed `getOntologyConceptDetail` cache passed down to `ColumnAccountabilityRowActions`. Render summary pills and sections for **Mapped**, **Staged — Not Yet Accepted**, **Needs Confirmation**, **Suggested System Exclusion**, **Unmapped**, and **Steward Excluded** using `ColumnAccountabilityRowActions`. Replace `"map remaining unmapped columns in Ontology Explorer"` copy. When `draftChannel === "yaml_text"` has unsaved edits and the steward triggers Confirm/Bind/Exclude, show an inline confirmation bar (`"Unsaved YAML edits will be replaced by queued actions. Continue?"` with **Replace & Apply** / **Cancel**), resetting `yamlText` to `""` and setting `draftChannel: "operations"` on confirmation. Show a direct **Validate & Save Changes** CTA when `commit_allowed` is `true` and unsaved edits exist.

##### 45. `web/src/pages/BusinessConceptsPage.tsx` (Modify)
*   **Type / Scope**: TypeScript / React Stage 2 Page Shell (Track A4)
*   **Proposed Changes**: Compute `hasUnsavedChanges = unsavedCount > 0 || (ontologyState.draftChannel === "yaml_text" && ontologyState.yamlText.trim().length > 0)` and gate both the **Validate & Save** bar (line 284) and `validateAndCommit` (lines 134–137) on `hasUnsavedChanges` (keeping `web/src/store/selectors.ts` unchanged). In `validateAndCommit`, send `yaml_text: ontologyState.yamlText` when `draftChannel === "yaml_text"`, else `operations: ontologyState.pendingOps`. Refresh `useProjectStore.ontologyBundle` after `commitOntology`. When `validateOntology` returns `valid: true` alongside waivable `ONT-GROUNDING` warnings for accepted `PATH_B2` concepts, present an inline waiver confirmation + rationale prompt validated to `trimmed.length >= 20` and send `waive_quarantine: false`, `low_confidence_grounding_waiver: true`, `low_confidence_waiver_concepts`, and `grounding_rationale` to `commitOntology`. Pass `validateAndCommit` into `ColumnAccountabilityPanel` for the drawer CTA.

##### 46. `web/tests/stage2_explorer_evidence_accountability.test.ts` (Modify — Phase 5)
*   **Type / Scope**: Bun / TypeScript Frontend Track A Tests (Track A3–A5)
*   **Proposed Changes**: Test `sortOntologyDeltasTopologically`, `Accept All Ready` excluding `PATH_B2` and `requires_confirmation` while including staged enumerations (`code_count`), `OntologyExplorerTab` omitting `"Edit"` for `detail.item_kind === "enumeration"`, mixed-concept partial acceptance + per-row `TentativeConceptItem` confirmation, `Undo` controls, debounced `POST /ontology/accountability` with `AbortController` cancellation, `draftChannel === "yaml_text"` replace confirmation flow and `hasUnsavedChanges` commit path, manual bind emitting non-BK `AddAttribute` + `AddTableBinding(binding={..., attribute_name: col_name})` filtered to `(item.item_kind ?? "concept") === "concept"` with `getOntologyConceptDetail` caching and `autoPrependStagedConcept` (plus `dismissedProposalIds` override cleanup), `user_excluded` `>= 15`-char rationale validation, inline `ONT-GROUNDING` `>= 20`-char waiver commit flow, and updated section-heading assertions at lines 802 and 835 (`"Suggested System Exclusion"`, `"Steward Excluded"`).

##### Phase 5 Checkpoint
*   Run the full **Verification Plan** below.

### Verification Plan

*   **Contract & Schema Parity Gates:**
    *   `uv run python -m opendv.cli.export_contracts`
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `bun run --cwd web codegen` (verify zero uncommitted drift in `schemas/v2/openapi.json` and `web/src/api/types.generated.ts`)
    *   `uv run python scripts/check_error_codes.py`
*   **Architecture & Module Token Budget Gates:**
    *   `uv run pytest tests/architecture/test_import_contracts.py tests/architecture/test_module_token_budget.py` (verifies 5-layer DAG and `D16` `< 5,000`-token ceiling on every modified and newly created file)
*   **Python Unit & Integration Tests:**
    *   `uv run pytest tests/service/test_stage2_binding_and_accountability_parity.py tests/api/test_visibility_routes.py tests/verifier/test_ontology_accountability.py tests/service/test_ontology_delta_commit.py tests/service/test_step4_harness_mcp_parity.py tests/grounding/test_cli_rest_and_mcp_grounding.py`
*   **Frontend Compilation, Build, Lint, & Unit Tests:**
    *   `bun run --cwd web typecheck`
    *   `bun run --cwd web lint`
    *   `bun run --cwd web build` (rebuilds the static frontend bundle served from `src/opendv/api/static/`)
    *   `bun run --cwd web test`
*   **Python Static Analysis & Linting:**
    *   `uv run ruff check src tests`
    *   `uv run mypy src`
    *   `uv run pylint --disable=all --enable=duplicate-code --min-similarity-lines=8 src/opendv/service src/opendv/verifier src/opendv/models`
*   **End-to-End Live Workbench Verification (`demo-v201` Fresh Re-Run at `768px–1100px`):**
    1.  **Track B1 (Glossary Immediate Preview):** Create/reset fresh `demo-v201` project in the running workbench (`http://127.0.0.1:8420`), trigger **Bootstrap Glossary Draft**, and verify `Live Preview` renders all terms immediately (`> 0 terms`, zero empty flash) on desktop and `< 1024px` mobile pane toggle.
    2.  **Track A1 (`sample_accounts.csv` Entity Classification):** Complete Stage 2 discovery and confirm `sample_accounts.csv` is discovered as an `Account` concept (not `AddEnumeration`) with all 4 columns carrying physical `table_bindings`.
    3.  **Track A2 (`custodians.csv` BK Hold & Complete Bindings):** Resolve the `custodians` primary Business Key hold with `custodian_bic` and confirm all 4 `custodians` columns bind without silent attribute drops.
    4.  **Track A3 (`trades.settlement_currency` Tentative Flow):** Verify `trades.settlement_currency` appears under **Needs Confirmation** (`Currency`, `64%`, `review_reason`, sample values) in both `Extracted Evidence` and `Column Coverage`, `commit_allowed` stays `false`, and clicking **Confirm** queues the attribute binding.
    5.  **Track A4 (`Extracted Evidence` -> `Column Coverage` Parity -> Commit):** Before clicking **Accept All Ready**, verify `Column Coverage` reports unaccepted columns as **Staged — Not Yet Accepted** (`commit_allowed: false`); confirm staged enumerations appear as **Code List / Reference Table** cards; click **Accept All Ready** and **Validate & Save Changes** -> confirm `POST /ontology/commit` succeeds with zero `ONT-ACCOUNTABILITY` failures.
    6.  **Track A5 (Safety Valve & Undo):** On a test unmapped/unchecked exclusion column, exercise **Map to Concept** (non-BK attribute onto a staged concept via `autoPrependStagedConcept`), **Exclude** (`>= 15`-char validation), and **Undo**, confirming immediate debounced preview updates.
    7.  **Track B2 (`Focused Concept Graph` Viewport Framing):** Open `Ontology Explorer` -> `Focused Concept Graph` at `768px–1100px` viewport width and confirm `"Connected Concepts & Source Tables"` renders post-ELK `fitView` with zero MiniMap occlusion.

--------------------------------------------------------------------------------

*Drafted with EGM*
