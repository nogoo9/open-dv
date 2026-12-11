# Stage 2 Business Concepts: Progressive Discovery Feedback, Hold Clarity, Unified Explorer, Visual Glossary & Table-Binding Integrity

*   **Author:** Eterna2
*   **Status:** Implemented (v2.1.0)
*   **Date:** 2026-12-07
*   **Living Architecture:** Historical feature design record; see [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) for current system topology.

--------------------------------------------------------------------------------

## Overview

Open-DV V2 models business semantics in **Stage 2 (`Business Concepts`, `/projects/:id/concepts`)** before synthesizing and proving a Data Vault 2.0 schema in Stage 3. Stage 2 turns attached structured tables and unstructured documents into a verified `GraphAOntology` (`graph_a.json`) grounded against FIBO Pack v2 or a domain glossary.

This design covers a five-workstream Stage 2 upgrade spanning the React 19 Workbench (`web/`) and Python Layers 1–5 (`src/opendv/`), scoped to merge cleanly with the parallel Stage 1 branch (`fix/ontology-data-vault-bugs`):

1. **WS1 — Live Progressive Discovery Feedback:** Stream structured, PII-free `STAGE_UPDATE` progress events across Phase A glossary bootstrap, Phase B grounding/reranking, and candidate staging, surfaced in a collapsible **Live Discovery Progress** panel under `MilestoneNarratorBar`.
2. **WS2 — Non-Disruptive Hold Guidance & Glossary-Approval Bug Fixes:** Keep users on their active tab when a run pauses for review, surface an inline top **Action Required** banner with plain-English guidance, a jump button, and a tab badge, and fix confirmed state-desynchronization and Wave N+1 patch-approval bugs.
3. **WS3 — Unified Committed + Uncommitted Explorer, Hierarchical Extracted Evidence & Concept/Attribute Descriptions:** Display both committed and uncommitted concepts in `Ontology Explorer` with explicit status badges, reorganize `Extracted Evidence` into a `Concept -> Attributes` tree with clickable source, operation, and quoted-passage inspection synced through one Zustand slice, and allow stewards to add or edit descriptions on both concepts and attributes for downstream matching and Data Vault 2.0 modeling.
4. **WS4 — Side-by-Side Visual Glossary & All-YAML Syntax Highlighting:** Adopt lazy-loaded CodeMirror 6 YAML syntax highlighting across all Stage 2 YAML views and pair the raw Glossary YAML editor with a live read-only structured visual view (Entity/Event cards with click-to-jump line sync and Wave N+1 patch diff support).
5. **WS5 — Table-Binding, Ordered Composite Primary Key & 100% Column-Accountability Fixes:** Bind all mapped columns (not only primary keys) with attribute links, preserve declared primary keys and ordered composite primary keys (`pk_ord`), fix silent column drops and normalizer truncations, surface explicit Steward holds for PII-in-PK (`AP-09`) and unresolved junction tables, and require explicit user confirmation of suggested system exclusions before unlocking ontology commit.

## The Problem

Real end-to-end use of Stage 2 uncovered five compounding usability and correctness defects:

1. **Opaque discovery runs:** Clicking **Discover Business Concepts** shows only a single-line status pill (`MilestoneNarratorBar`) while Phase A glossary sharding (`_glossary_bootstrap.py`) and Phase B reranking (`AgentHarnessReranker`, which currently passes `_NOOP_SINK`) emit zero granular progress. Checkpoints also record hardcoded `0` turns and `0` tokens, and every `STAGE_UPDATE` triggers an unthrottled `GET /runs` call.
2. **Broken and confusing `HOLD_CHECKPOINTED` flow:**
   - In non-FIBO (`arbitrary`) mode without a pinned glossary, Phase A intentionally pauses at `HOLD_CHECKPOINTED` (`phase="glossary_approval"`) so a steward can review and pin the draft glossary before Phase B runs. The UI stays silent on the `Ontology Explorer` tab without explaining whether the draft glossary is an expected stage or where to act.
   - `BusinessConceptsPage` renders `HoldQuestionCard` ("Approve staged glossary draft") directly above `DraftGlossaryPanel` ("Approve & Pin Glossary"). Clicking `HoldQuestionCard` always fails (`ONT_EVO_CONTRACT_VIOLATION` before approval, or `SYNTAX_INVALID_ARGUMENT: Run '...' is in status 'RUNNING', not HOLD_CHECKPOINTED` after approval) because `DraftGlossaryPanel.approve()` discards `GlossaryApproveResp.resumed_run_id` and never refreshes `activeStep4Run` or reconnects SSE.
   - On Wave N+1, `get_ontology_glossary()` fails to filter `approval_status == "PENDING_STEWARD_APPROVAL"`, so Wave 1's already-approved draft shadows the pending Wave N+1 `GlossaryPatchProposal`, while `DraftGlossaryPanel.approve()` hardcodes `approve_patch: false` and sends serialized patch YAML to an endpoint expecting either `null` or a full `GlossaryDocument`.
   - `runActions.ts` refreshes `glossaryState` only on `COMPLETED`, not `HOLD_CHECKPOINTED`; `HoldQuestionCard` toggles `dirtyFlags.step6Decisions` in Stage 2; and Genesis `v0.0.0` commits silently no-op when `active_ontology_rev_id` is `null`.
3. **Fragmented ontology visibility and flat evidence:** `Ontology Explorer` hardcodes `layer="committed"`, appearing empty after discovery finishes before commit. Meanwhile, `coord_propose_ontology_delta` stores one `STAGED_CANDIDATE` artifact per delta op without aggregating by `concept_uri`, so staged attributes (`attr_count=0`) and Wave N+1 staged updates on committed concepts disappear. `Extracted Evidence` displays only raw citation buttons with local React accept/dismiss state that resets on tab switch and never retires `STAGED_CANDIDATE` artifacts on commit. Attributes also have no `description` field, preventing stewards from enriching column meaning for future grounding and Stage 3 modeling.
4. **Raw, unhighlighted YAML and unreadable glossaries:** Draft glossaries render inside an 8-row plain `<textarea>`, active glossaries and concept `YAML Slice` views render inside unhighlighted `<pre>` blocks, and stewards have no structured visual overview of entities, attributes, identifiers, codes, or relationships while reviewing or editing a glossary.
5. **Silent column drops, missing non-key bindings, and broken primary/composite keys:**
   - `ProjectionState.put_attr()` never emits `AddTableBinding`, leaving `table_bindings` with only primary-key columns (and `_step4_op_normalizer.py` strips `table_bindings` from `AddAttribute` and truncates multi-column `col_names` to `cols[0]`).
   - `triage_phase_a_tables()` auto-drops detected surrogates and audit columns (`r10`) without explicit user consent, withholds ambiguous (`r8`) columns from Step 3, and silently drops `skos:broadMatch` / uncategorized `NO_MATCH` columns via a missing `else` branch.
   - `_pick_keys()` drops entire composite primary keys when any part is ambiguous (`r8`) or PII (sending PII-in-PK tables to `held_table_ids` with zero `ClarificationQuestion`s), does not sort PKs by `pk_ord`, drops `is_business_key=True` on temporal/datatype/project-overlay PK parts, overwrites `SetConceptKeyAuthority` per key column, and `emit_junction_relationships()` silently drops all-FK junction tables when fewer than 2 targets resolve.
   - Stage 2 has no column-accountability coverage view or commit gate ensuring every attached source column is mapped or explicitly excluded by a human.

## Goals

*   **G1 — Transparent Live Progress (WS1):** Stream delta-only, PII-free `STAGE_UPDATE` progress payloads at shard, file, table-batch, and candidate-staging boundaries (with real reranker telemetry and accurate checkpoint turn/token counts) into a collapsible **Live Discovery Progress** panel without triggering HTTP polling storms.
*   **G2 — Unambiguous Hold & Glossary Approval Flow (WS2):** Keep users on their current tab during a review pause, display a plain-English **Action Required** banner with a jump button and tab badge, eliminate the broken `glossary_approval` `HoldQuestionCard`, reconnect SSE automatically via `resumed_run_id` upon glossary approval, fix Wave N+1 `approve_patch` shadowing/submission and Genesis commit bugs, and surface Stage 1 `409 PROJECT_JOB_ACTIVE` (`stage1_queue_active`) with a link back to Stage 1.
*   **G3 — Unified Ontology Authoring & Hierarchical Provenance (WS3):** Support `layer="all"` in `Ontology Explorer` (merging committed concepts, aggregated staged candidates, and local unsaved edits with explicit status badges while preserving `layer="committed"` as the API default and adding `--layer all` CLI parity), organize `Extracted Evidence` into a `Concept -> Attributes` hierarchy with clickable source/operation/quoted-passage details synced via one Zustand slice, and support editable concept and attribute descriptions (`ConceptAttribute.description` + `UpdateAttributeMetadata.description`) wired into Wave N+1 grounding recall.
*   **G4 — Side-by-Side Visual Glossary & All-YAML Syntax Highlighting (WS4):** Render lazy-loaded CodeMirror 6 syntax-highlighted YAML across all Stage 2 YAML surfaces (`DraftGlossaryPanel`, `OntologyExplorerTab` `YAML Slice`, and `YamlCstEditor`) and pair the Glossary editor with a live read-only CST-parsed visual view (Entity/Event cards, click-to-jump line sync, Wave N+1 patch diff view, Last-Known-Good error retention, and responsive stacking below `1024px`).
*   **G5 — Full Table Bindings, Ordered Composite PKs & 100% Column Accountability (WS5):** Bind every mapped column with an explicit `attribute_name` link (updating `ONT-AP-002` to inspect key/anchor bindings only), eliminate normalizer truncation and triage fallthrough drops, preserve declared single and composite PKs in `pk_ord` order (most conservative key-authority tier, explicit Steward holds for PII-in-PK and `< 2`-slot junctions, all-FK composite PKs modeled as Links with `link_attributes`), surface detected system columns as pre-selected suggested exclusions behind an explicit **Confirm Selected Exclusions (N)** action, and hard-block ontology commit (`ONT_EVO_CONTRACT_VIOLATION`) while any active-wave source column remains unmapped or unconfirmed.
*   **G6 — Clean Contracts, `D16` Compliance & Parallel Merge Hygiene:** Keep every active `.py`/`.ts`/`.tsx` module strictly below `5,000` `cl100k_base` tokens (`D16`), preserve the closed `36`-code `ErrorCode` catalog and `22`-kind `ArtifactKind` enum, regenerate `schemas/v2/*` and `tests/golden_v2/` via canonical exporters (`D1`), translate internal jargon to plain-English UI labels (`D6`), and keep a clean merge boundary with `fix/ontology-data-vault-bugs` (`D3`).

## Non-Goals

*   Bidirectional inline form editing inside the visual Glossary cards (raw YAML remains the single edit surface).
*   Stage 1 multi-file upload queue, eager local Tesseract OCR, `OcrPageReceipt` visibility fixes, or `SetupDataPage` refactoring (owned by parallel branch `fix/ontology-data-vault-bugs`).
*   Adding a 37th `ErrorCode`, a 23rd `ArtifactKind`, or new `RunEventType` enum values.
*   Replacing `MilestoneNarratorBar` or `RunExplorerPage`.
*   Maintaining legacy backward-compatibility JCS serializer shims for pre-launch `.opendv.zip` or `starter_packs` digests (`D1`: pre-launch app; regenerate baselines canonically).

## Open Questions

None — all six architectural decisions (`D1–D6`) from `.dev/docs/concepts_brief.md` are resolved and locked:
*   **D1:** Standard `StrictModel` fields (`ConceptAttribute.description`, `ConceptTableBinding.attribute_name`, `OntologyEnumeration.source_table_bindings`, `GraphAOntology.column_exclusions`) with canonical contract export via `python -m opendv.cli.export_contracts`, starter-pack digest refresh via `compute_starter_pack_sha256()`, and golden bundle rebuild via `build_v2_golden_bundle()`.
*   **D2:** Four-state column exclusion lifecycle (`UNMAPPED` / `SUGGESTED_EXCLUSION` / `CONFIRMED_EXCLUSION` / `MAPPED`) with pre-selected suggestions behind an explicit **Confirm Selected Exclusions (N)** action and CLI parity.
*   **D3:** Unified design implemented in two phases (Phase 1: WS2 + WS5 correctness; Phase 2: WS1 + WS3 + WS4 UX), rebasing after Stage 1 (`fix/ontology-data-vault-bugs`) merges before regenerating contracts and static bundles.
*   **D4:** Most conservative (lowest) key-authority tier across composite PK parts while preserving ordered `pk_ord` column patterns.
*   **D5:** Lazy-loaded CodeMirror 6 behind one shared `<YamlCodeEditor>` component with a `happy-dom` mount guard.
*   **D6:** Synced two-tab roles (`Ontology Explorer` for authoring/commit, `Extracted Evidence` for provenance/triage) backed by one Zustand slice, plus a plain-English UI terminology map.

## Critical User Journeys (CUJs)

### CUJ 1: Cold-Start Discovery Through Glossary Review Gate to Concept Extraction

*   **Given**: A project in non-FIBO domain mode with structured tables and unstructured policy documents attached in Stage 1, and no pinned domain glossary yet.
*   **When**: The steward opens Stage 2 (`Business Concepts`) and clicks **Discover Business Concepts**.
*   **Then**:
    1. A collapsible **Live Discovery Progress** panel opens beneath `MilestoneNarratorBar` showing the four-step workflow (`Draft Glossary -> Review & Pin Glossary -> Discover Concepts -> Review & Commit`), the active file/table/shard (`k/N`), and newly drafted terms as shards complete.
    2. When Phase A completes and pauses for glossary review, the user stays on their current tab; a prominent top **Action Required** banner explains in plain English that a draft glossary is ready for review before concept discovery can run, alongside a badge on the `Draft Glossary & Holds` tab and a one-click jump button.
    3. Jumping to `Draft Glossary & Holds` shows only the Glossary review workspace (no broken duplicate question card): syntax-highlighted raw YAML on the left and live Entity/Event cards on the right. Clicking a term card jumps to its line in the YAML editor; editing YAML updates the visual cards cleanly while retaining Last-Known-Good cards on transient syntax errors.
    4. Clicking **Approve & Pin Glossary** pins the glossary, captures `resumed_run_id` (`HTTP 202`), updates `activeStep4Run` to `RUNNING`, closes the prior SSE stream, and reconnects SSE to stream Phase B grounding, reranking, and candidate-staging progress until discovery finishes.

### CUJ 2: Inspecting Committed & Uncommitted Concepts, Evidence Passages & Editing Descriptions

*   **Given**: Phase B discovery has staged new concepts, attributes, table bindings, and document citations (on either a Genesis `v0.0.0` project or a Wave N+1 project with previously committed concepts).
*   **When**: The steward inspects concepts in `Ontology Explorer` and `Extracted Evidence`, edits descriptions on a concept and an attribute, and accepts/dismisses staged candidates.
*   **Then**:
    1. `Ontology Explorer` (`layer="all"` by default) displays both committed and uncommitted concepts with explicit status tags (`Committed`, `Staged`, `Committed + Staged`, `Unsaved Edit`, `Queued Accept`, `Queued Dismiss`) and syntax-highlighted `YAML Slice` output.
    2. `Extracted Evidence` displays a `Concept -> Attributes` hierarchy with synchronized status tags. Clicking a concept or attribute shows its source table/column bindings, proposed operations, grounding metadata, and—for unstructured sources—the verbatim quoted passage in `EvidencePreviewPane`, visually separating Steward-edited descriptions from original source evidence.
    3. Editing a description on a staged-only concept or attribute automatically prepends the candidate's staging ops (`AddConcept` / `AddAttribute`) before queuing `SetDescription` / `UpdateAttributeMetadata` so **Validate & Save** commits cleanly in one atomic revision and retires accepted/dismissed staged candidates.

### CUJ 3: Wave N+1 Incremental Glossary Patch & Stage 1 Concurrency Guard

*   **Given**: A project with a pinned Wave 1 glossary where Wave 2 attaches a new source table (or where a Stage 1 upload/OCR job is currently active).
*   **When**: The steward starts discovery in Wave 2—either while Stage 1 is busy, or once Wave 2 generates an incremental glossary patch.
*   **Then**:
    1. If Stage 1 jobs are active (`409 PROJECT_JOB_ACTIVE`, `context.reason = "stage1_queue_active"`), Stage 2 displays a plain-English amber banner stating that Stage 1 upload/OCR is still running with a direct link back to Stage 1 (`Setup & Data`).
    2. When Wave 2 pauses with a pending `GlossaryPatchProposal`, `get_ontology_glossary()` surfaces the pending patch (not the historical approved Wave 1 draft) with `draft_kind="patch"`, renders structured **Add Term / Add Alias / Add Allowed Values** patch cards alongside the YAML editor (plus full merged preview), and submits `approve_patch: true` (`draft_yaml: null` when unedited, or edited full glossary YAML) cleanly to resume Phase B.

### CUJ 4: Full Table Bindings, Ordered Composite PKs, PII-in-PK Hold & 100% Column Accountability Commit Gate

*   **Given**: Attached tables containing descriptive attributes, a composite primary key (`(account_id, as_of_date)`), an all-FK composite PK junction table (`order_items(order_id, product_id, quantity, unit_price)`), a table whose declared PK is PII (`ssn`), and system audit columns (`etl_batch_id`, `updated_at`).
*   **When**: Discovery projects the schema into staged ontology ops and the steward prepares to commit via **Validate & Save**.
*   **Then**:
    1. Every descriptive attribute receives an explicit `ConceptTableBinding` with `attribute_name` set (without triggering false-positive `ONT-AP-002` hub lint warnings), `(account_id, as_of_date)` preserves both columns as `is_business_key=True` in `pk_ord` order under the most conservative key-authority tier, and `order_items` projects as a Link with `link_attributes` whose key and payload columns count as mapped.
    2. The PII-in-PK table emits a plain-English Steward review hold explaining why personal data cannot serve as a permanent business key (rather than silently vanishing), and any junction table with fewer than 2 resolved participant slots likewise emits a Steward hold.
    3. Detected system columns (`etl_batch_id`, `updated_at`) appear pre-selected inside a **"Pending Your Confirmation"** panel; clicking **Validate & Save** before confirming them (or while any unmapped column remains) warns and hard-blocks with `ONT_EVO_CONTRACT_VIOLATION` listing every unaccounted `table_id.col_name`. Once the steward explicitly clicks **Confirm Selected Exclusions (N)** (or maps unmapped columns), **Validate & Save** succeeds and persists confirmed exclusions on `GraphAOntology` for Stage 3 reuse.


## Technical Plan (Architecture)

### 1. System Architecture & 5-Layer DAG Placement

All changes honor Open-DV V2's strict downward 5-layer DAG (`models -> project/grounding/parsing/sources/verifier/storage -> agents/modeling -> service -> api/cli`), preserve the closed `36`-code `ErrorCode` catalog and `22`-kind `ArtifactKind` enum, and isolate new logic into focused modules so every active `.py`, `.ts`, and `.tsx` file remains strictly below `5,000` `cl100k_base` tokens (`D16`).

```mermaid
flowchart TD
    subgraph Web["React 19 Workbench (web/src/)"]
        BCP["BusinessConceptsPage"]
        LDP["LiveDiscoveryProgressPanel (WS1)"]
        HAB["HoldActionBanner (WS2)"]
        OET["OntologyExplorerTab layer=all (WS3)"]
        EET["ExtractedEvidenceTab + ExtractedEvidenceTree (WS3)"]
        DGP["DraftGlossaryPanel + GlossaryVisualView (WS4)"]
        YCE["YamlCodeEditor (Lazy CodeMirror 6, WS4)"]
        CAP["ColumnAccountabilityPanel (WS5)"]
        ZST["Zustand Store (runActions + visibilitySlice + ontologyState)"]
    end

    subgraph L5["Layer 5: FastAPI REST/SSE & Unified CLI"]
        API["routes_workflows / _routes_visibility / sse"]
        CLI["opendv ontology {concepts, commit, glossary}"]
    end

    subgraph L4["Layer 4: OpenDVService Workflows"]
        PROG["_discovery_progress.py (WS1)"]
        BOOT["_glossary_bootstrap + _discovery_run_phases (WS1/WS2)"]
        APPR["_glossary_approval + _discovery_wave_ops (WS2/WS3)"]
        VIS["_visibility_ontology + _visibility_ontology_staged (WS2/WS3)"]
        PROJ["_grounding_projection* + _grounding_orchestrator_helpers + _step4_op_normalizer (WS5)"]
        GATE["_discovery_ontology + _discovery_ontology_gates (WS5)"]
    end

    subgraph L23["Layers 2–3: Grounding, Verifier & Modeling"]
        ACC["verifier/_ontology_accountability.py (WS5)"]
        AP["verifier/_v6b_ontology_ap.py (WS5)"]
        OVL["grounding/kernel/_project_source.py (WS3)"]
        MOD["modeling/_prompt_helpers.py (WS3/WS5)"]
    end

    subgraph L1["Layer 1: StrictModel Contracts (src/opendv/models/)"]
        MDL["ontology.py · ontology_deltas.py · events.py · project.py · wire_dtos_{discovery,visibility}.py"]
    end

    Web -->|REST + Single SSE| L5
    L5 --> L4
    L4 --> L23
    L4 --> L1
    L23 --> L1
```

---

### 2. Workstream 1 — Live Progressive Discovery Feedback & SSE Telemetry

1. **Typed `STAGE_UPDATE` Payload (`models/events.py` + `service/workflows/_discovery_progress.py`):**
   - Keep `RunEventType = "STAGE_UPDATE"` unchanged. Define a Layer-1 `DiscoveryProgressPayload(StrictModel)` serialized into `RunStreamEvent.payload`:
     - `phase`: `"phase_a_glossary" | "steward_glossary_gate" | "phase_b_grounding" | "phase_b_reranking" | "phase_b_discovery" | "review_commit"`
     - `stage`: plain-English step summary (passed through `scrub_jargon_and_pii` and `redact_telemetry_text`)
     - `item_kind`: `"shard" | "table" | "document" | "batch" | "concept"`
     - `item_label`: active file, table, or shard identifier (e.g., `"orders (3/8)"`)
     - `completed: int`, `total: int`
     - `extracted_terms_count: int`, `staged_concepts_count: int`
     - `recent_items: list[str]` (delta-only newly extracted term/concept names, capped at `<= 50` entries, `<= 8 KiB` serialized frame)
     - `turns_used: int`, `tokens_used: int`
     - `refresh_explorer: bool`
   - Emit strictly at file, shard, rerank-batch, and candidate-staging boundaries (never per column, capped at `<= 250` progress frames per run) to stay well within SQLite WAL throughput and the `10,000`-row `run_events` cap.
2. **Closing Backend Observability Blind Spots:**
   - Thread an optional `event_sink` + `run_id` into `ground_columns_orchestrated()` (`_grounding_orchestrator.py`) and `AgentHarnessReranker` (`_grounding_reranker.py`), replacing hardcoded `_NOOP_SINK` whenever a live sink is attached.
   - Emit per-shard progress inside `bootstrap_glossary_phase_a()` (`_glossary_bootstrap.py`) and per-table/document grounding + staging milestones inside `_discovery_run_phases.py` and `_mcp_tools.py`.
   - Persist actual accumulated `budget_turns_used` and `budget_tokens_used` on Phase A and Phase B `RunCheckpointRecord` writes instead of hardcoded `0`.
3. **Throttled Frontend Consumption (`web/src/store/runActions.ts` + `LiveDiscoveryProgressPanel.tsx`):**
   - On incoming `STAGE_UPDATE` frames, update a bounded Zustand progress ring buffer (`<= 200` items + overflow counter) directly from the SSE payload without firing `api.getRun()`. Only call `api.getRun()` on phase changes or terminal/hold transitions (`HOLD_CHECKPOINTED`, `COMPLETED`, `FAILED`, `UNCERTIFIED_DRAFT`).
   - When `payload.refresh_explorer === true`, trigger a trailing-edge debounced (`1200 ms`) `bumpVisibilityRefresh()` so Explorer refreshes smoothly without HTTP storms on `127.0.0.1:8420`.
   - Render `LiveDiscoveryProgressPanel` directly below `MilestoneNarratorBar` (preserving `MilestoneNarratorBar` intact): expanded while `RUNNING`, collapsed by default once paused or completed, displaying a mode-aware stepper (4 steps in cold-start custom-domain mode; 2 steps in FIBO / pinned-glossary mode), active target, and read-only recent discoveries with a handoff cue to the review tabs.

---

### 3. Workstream 2 — Non-Disruptive Hold Guidance, Glossary Approval Fixes & Stage 1 Interop

```mermaid
sequenceDiagram
    participant UI as BusinessConceptsPage / DraftGlossaryPanel
    participant Store as Zustand (runActions + visibilitySlice)
    participant API as FastAPI (/api/v1/projects/{id}/...)
    participant WF as _glossary_approval + _discovery_run_phases

    WF->>API: Emit HOLD_CHECKPOINTED (phase="glossary_approval")
    API-->>Store: SSE HOLD_CHECKPOINTED frame
    Store->>API: refreshGlossary(pid) + getRun(pid, run_id)
    Store-->>UI: Stay on current tab; show HoldActionBanner + tab badge
    Note over UI: Suppress HoldQuestionCard when phase == "glossary_approval"
    UI->>API: POST /ontology/glossary/approve (approve_patch, draft_yaml)
    API->>WF: ensure_project_idle -> pin glossary -> launch Phase B
    API-->>UI: HTTP 202 GlossaryApproveResp(pinned_revision, resumed_run_id)
    UI->>Store: close prior SSE -> getRun(resumed_run_id) -> setActiveStep4Run -> startRunSse(since_seq=0)
    API-->>Store: SSE Phase B STAGE_UPDATE frames (RUNNING)
```

1. **Glossary State & Wave N+1 Patch Contract (`wire_dtos_visibility.py`, `_visibility_ontology.py`, `_glossary_approval.py`):**
   - Extend `OntologyGlossaryResp` with additive fields:
     - `draft_kind: Literal["draft", "patch"] | None = None`
     - `draft_approval_status: Literal["PENDING_STEWARD_APPROVAL", "APPROVED", "REJECTED"] | None = None`
     - `patch_operations: list[GlossaryPatchOp] = Field(default_factory=list)`
     - `draft_merged_preview_yaml: str | None = None`
   - Fix `get_ontology_glossary()` to inspect only drafts and patches whose `approval_status == "PENDING_STEWARD_APPROVAL"` (preferring a pending Wave N+1 patch over a historical approved Wave 1 draft), and compute `draft_merged_preview_yaml` via `apply_glossary_patch_ops` when `draft_kind == "patch"`.
   - In `DraftGlossaryPanel.approve()`: pass `approve_patch: glossary.draft_kind === "patch"`. When approving an unedited Wave N+1 patch, send `draft_yaml: null`; when the steward edits the merged preview YAML, send the edited full `GlossaryDocument` YAML.
2. **SSE Reconnection, Cold-Reload Hydration & Broken-Control Removal:**
   - Capture `GlossaryApproveResp.resumed_run_id` in `DraftGlossaryPanel.approve()` via a store action (`resumeAfterGlossaryApproval(pid, resumedRunId)`) that unconditionally aborts the prior SSE `AbortController`, fetches `api.getRun(pid, resumedRunId)`, updates `activeStep4Run`, refreshes `glossaryState`, and calls `startRunSse(pid, resumedRunId, "step4", { backfillLogs: true, initialLastSeq: 0 })`.
   - In `runActions.ts`, run `refreshGlossary(pid)` and `bumpVisibilityRefresh()` on `step4` `HOLD_CHECKPOINTED` (matching `COMPLETED`), and hydrate active `HOLD_CHECKPOINTED` runs on cold page reload in `hydrateProjectShell`.
   - Suppress `<HoldQuestionCard>` in `BusinessConceptsPage.tsx` whenever `activeStep4Run.phase === "glossary_approval"` or `q.question_id === "glossary_approval"`, leaving `HoldQuestionCard` exclusively for real Phase B clarification holds (ambiguous fields, PII-in-PK holds, unresolved junctions).
   - Fix `HoldQuestionCard` (`Step4HoldPanels.tsx`) to use a step-scoped dirty flag (`step4HoldAnswers`) instead of `step6Decisions`, and fix `BusinessConceptsPage.tsx:validateAndCommit` so Genesis `v0.0.0` commits resolve `base_revision_id` cleanly (`proj.active_ontology_rev_id ?? ontologyState.base_revision_id ?? "genesis"` aligned with backend Genesis acceptance).
3. **Non-Disruptive Top Banner & Stage 1 `409` Handling (`HoldActionBanner.tsx`):**
   - Stay on the user's current tab when a hold activates; display `HoldActionBanner` directly under `LiveDiscoveryProgressPanel` with plain-English explanation of the hold reason, what happens upon resolution, an unsaved-edit safeguard warning if local edits are dirty, and a one-click jump button to `Draft Glossary & Holds` (plus a count/status pill on the tab).
   - When `startDiscovery` or `approveGlossary` receives `409 PROJECT_JOB_ACTIVE` with `context.reason === "stage1_queue_active"` (from parallel branch `fix/ontology-data-vault-bugs`), store it in `visibilitySlice.stage1QueueActiveDetail` (not global `lastProblem`) and render an amber coordination banner in `HoldActionBanner` explaining that Stage 1 upload or OCR processing is still active with a direct navigation link to `/projects/:id/setup`.

---

### 4. Workstream 3 — Unified Explorer, Hierarchical Extracted Evidence & Concept/Attribute Descriptions

1. **Layer-1 Schema Extensions (`D1` — Standard `StrictModel` Fields + Canonical Baseline Regen):**
   - `ConceptAttribute` (`models/ontology.py`): add `description: str | None = Field(default=None, max_length=512)`.
   - `UpdateAttributeMetadata` (`models/ontology_deltas.py`): add `description: str | None = Field(default=None, max_length=512)`.
   - `StagedCandidateSpec.status` (`models/project.py`): extend literal to include `"DISMISSED"` alongside existing values.
   - `ConceptAttrSpec` (`models/wire_dtos_visibility.py`): add `description: str | None = None` and `origin: Literal["committed", "staged"] = "committed"`.
   - Sanitization & Downstream Recall: apply `ensure_no_redacted_placeholder` and untrusted-text PII checks on attribute descriptions in `_ontology_deltas.py`, `_ontology_human_ops.py`, and `_mcp_tools.py`; add `"description"` to `_ALLOWED_ATTR_KEYS` and preserve it during `AddAttribute` normalization in `_step4_op_normalizer.py`; append non-empty `ConceptAttribute.description` in `ProjectGraphASource._index_ontology()` (delegated from `OverlayKnowledgeSource`, preserving `hit_gate_cap = 0.6400`) for Wave N+1 grounding recall, and expose budgeted steward descriptions (`<= 4,000` tokens total, prioritizing BKs and steward-edited attributes) in Stage 3 `_compact_ont()`.
2. **Aggregated Staged Overlay & `layer="all"` Parity (`_visibility_ontology.py`, `_visibility_ontology_staged.py`, `_mcp_tools.py`, `_discovery_wave_ops.py`):**
   - Fix `_mcp_tools.py:coord_propose_ontology_delta` so `uri_to_name` indexes in-run `AddConcept` operations in addition to committed Graph A, eliminating bogus `"AddAttribute"` candidate names.
   - Extract `_visibility_ontology_staged.py` to aggregate all active non-`PROMOTED`, non-`DISMISSED` `STAGED_CANDIDATE` artifacts by `concept_uri`, folding `staged_ops` (`AddConcept`, `AddAttribute`, `AddTableBinding`, `AddRelationship`, `UpdateAttributeMetadata`, `SetDescription`, `AddSourceCitation`) into unified attribute, binding, operation, and citation projections.
   - Extend `list_ontology_concepts()` across service, REST (`GET /api/v1/projects/{id}/ontology/concepts`), CLI (`opendv ontology concepts list --layer committed|staged|all`), and `visibilityClient.ts` to support `layer="all"` (preserving `"committed"` as the API/CLI default; `OntologyExplorerTab` passes `layer="all"`).
   - Merge committed + staged concepts by `concept_uri` in `layer="all"` (never duplicating React keys), exposing `has_staged_updates: bool`, `candidate_ids: list[str]`, `staged_ops`, `grounding_path`, `bm25_score`, `external_mappings`, and `mcp_evidence` on `OntologyConceptDetailResp` (fetched lazily on selection; list rows remain lightweight summaries).
   - Update `build_ontology_commit_writes()` (`_discovery_wave_ops.py`) to transition `STAGED_CANDIDATE` artifacts matching `dismissed_proposal_ids` to `status="DISMISSED"` (mirroring existing `"PROMOTED"` handling for `committed_proposal_ids`).
3. **Synchronized Two-Tab Workspace & Plain-English Terminology (`D6`):**
   - Store Stage 2 active selection (`selectedConceptUri`, `selectedAttributeName`), candidate accept/dismiss queues (`committedProposalIds`, `dismissedProposalIds`), and confirmed column exclusions inside Zustand `ontologyState` so `OntologyExplorerTab`, `ExtractedEvidenceTab`, and the top `Validate & Save` bar share one source of truth.
   - **Auto-Prepend on Staged Edit:** When a steward edits a concept or attribute description on a staged-only concept in `Ontology Explorer` or `Extracted Evidence`, automatically prepend that candidate's staging ops (`AddConcept` / `AddAttribute`) before `SetDescription` / `UpdateAttributeMetadata` and enqueue its `candidate_id`s in `committedProposalIds` so `Validate & Save` validates and commits atomically without `RESOURCE_NOT_FOUND`.
   - **Hierarchical `ExtractedEvidenceTree.tsx`:** Display expandable `Concept -> Attributes` trees with synchronized status badges (`Committed`, `Staged`, `Committed + Staged`, `Queued Accept`, `Queued Dismiss`, `Unsaved Edit`). Clicking a concept or attribute opens a detail inspector showing matched source table/column bindings, parameterized **Proposed Extraction Operations** pills covering all 36 `OntologyDelta` operation types (e.g., `AddRelationship`, `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `AddEnumeration`, `AddExternalMapping`, `UpdateAttributeMetadata`) with hover tooltips showing full parameters and rationale, plain-English **Grounding Metadata** tags with explanatory hover tooltips replacing opaque `PATH_A1` / `PATH_A2` / `PATH_B1` / `PATH_B2` labels, verbatim quoted passages (`EvidencePreviewPane`, cleanly omitted when structured-only), individual concept **Attributes** and **Connected Concepts** (directed relationships, cardinality, and clickable concept navigation shared across `Ontology Explorer` `Overview` and `Extracted Evidence`), and an inline description editor that visually distinguishes **Steward-Edited Description** from **Original Source Evidence**.
   - **User-Facing Terminology Map:**

| Internal Term / Code | Plain-English UI Copy |
| :--- | :--- |
| `HOLD_CHECKPOINTED` | `Paused for Review` |
| `arbitrary` domain mode | `Custom Domain (Glossary-Guided)` |
| `Wave N+1` / `GlossaryPatch` | `Incremental Glossary Update` |
| `AP-09` PII-in-PK | `Personal Data in Primary Key` |
| `r8` / `r10` columns | `Needs Clarification` / `Suggested System Column` |
| `pk_ord` / composite PK | `Composite Business Key (ordered)` |
| `BKCC` | `Collision Scope (BKCC)` with tooltip |
| `PATH_A1` | `Direct Standard Match` (hover tooltip explaining high-confidence FIBO/glossary match) |
| `PATH_A2` | `Close Standard Match (Review)` (hover tooltip explaining semantic/reranked close match) |
| `PATH_B1` | `Empirical Source Concept` (hover tooltip explaining schema/glossary/document-grounded custom concept) |
| `PATH_B2` | `Low-Confidence Inference (Quarantined)` (hover tooltip explaining unverified/conflicting inference excluded from Accept All Grounded) |

---

### 5. Workstream 4 — Side-by-Side Visual Glossary & Lazy-Loaded CodeMirror 6 YAML Editor (`D5`)

1. **Shared `<YamlCodeEditor>` Wrapper (`web/src/components/YamlCodeEditor.tsx`):**
   - Add CodeMirror 6 packages (`@codemirror/state`, `@codemirror/view`, `@codemirror/language`, `@codemirror/lang-yaml`, `@codemirror/commands`, `@lezer/highlight`) to `web/package.json` with single-version `@codemirror/state` pinning in `bun.lock`.
   - Load CodeMirror 6 lazily via dynamic `import()` so Stage 1 and Project Hub bundles pay zero initial overhead.
   - Props: `value`, `readOnly`, `onChange`, `jumpToLine`, `errorLine`, `ariaLabel`, `onSave`, `minHeight`, `maxHeight` (when set, bounds `"&"` / `".cm-scroller"` height so CodeMirror 6 virtualizes multi-thousand-line glossaries cleanly and keeps action buttons visible without multi-page scrolling).
   - Apply a custom theme built strictly on `DESIGN.md` obsidian dark tokens (`#181715` background, `#faf9f5` foreground, coral/sage/amber syntax accents achieving `>= 4.5:1` WCAG 2.1 AA contrast), preserving `Escape` stop-propagation, `Ctrl/Cmd+S` save callback, and a clean `<textarea>`/`<pre>` mount guard under `happy-dom` unit tests.
   - Wire `<YamlCodeEditor>` into all three Stage 2 YAML surfaces: `DraftGlossaryPanel` (draft + active, viewport-bounded via `maxHeight="min(68vh, 680px)"`), `OntologyExplorerTab` (`YAML Slice`, read-only), and `YamlCstEditor` (Full Ontology YAML Editor).
2. **Live CST Visual Glossary (`web/src/components/glossaryParser.ts` + `GlossaryVisualView.tsx`):**
   - Parse `draftYaml` / `active_yaml` using the already-installed `yaml` (`^2.9.1`) CST parser (`parseDocument(..., { keepSourceTokens: true, lineCounter })`), debounced `>= 250 ms`.
   - Retain the **Last-Known-Good** parsed tree during mid-keystroke syntax errors with a non-blocking inline line/column error banner (`Line X, Col Y: ...`). Above `512 KiB` (`MAX_GLOSSARY_BYTES` is `8 MiB`), switch visual sync to an explicit **Refresh Visual Preview** button to prevent UI thread stalls.
   - Group terms into `Entity` / `Event` / `Party Role` / `Agreement` cards containing child `Identifiers` (scope, regex pattern), `Attributes` (expected type, PII badge), `Codes` (allowed values, inline chip display capped at `8` with `+N more` tooltip), and `Relationships` (target entity links) via `domain_entity`, plus an **Unassigned Terms** card for standalone/orphan entries.
   - Scale smoothly to large enterprise glossaries (hundreds to thousands of terms) via: an independent `.glossary-visual-scroll` container bounded side-by-side with CodeMirror (`max-height: min(68vh, 680px)`), live search across term IDs/labels/aliases/definitions/allowed values, kind filter chips (`Entity` / `Event` / `Party Role` / `Agreement` / `Unassigned`), collapsible cards (expanded by default up to `40` terms; auto-collapsed above `40` terms with compact child-count summaries and a page-level **Expand Page / Collapse Page** toggle), and **25-card / 25-patch** pagination.
   - Each card and child item stores its 1-based YAML start line from `LineCounter`; clicking jumps and highlights that line in `<YamlCodeEditor>` (framed clearly as *"Live Preview — click any term to edit in YAML"*).
   - When `glossary.draft_kind === "patch"`, render structured **Add Term / Add Alias / Add Allowed Values** patch cards alongside a toggle to inspect the full `draft_merged_preview_yaml`.
   - Layout: 2-column side-by-side split at `>= 1024px`; vertical stack with a sticky `Visual | YAML` jump toggle below `1024px` (`390×844` `D26`).

---

### 6. Workstream 5 — Full Table Bindings, Ordered Composite PKs & 100% Column Accountability

1. **Full-Column `ConceptTableBinding`, `OntologyEnumeration` Bindings & `ONT-AP-002` Fix:**
   - Extend `ConceptTableBinding` (`models/ontology.py`) with `attribute_name: str | None = None` (mirrored on `TableBindingSpec` and handled in `RemoveTableBinding` / `reconcile_yaml_ontology`).
   - Extend `OntologyEnumeration` (`models/ontology.py`) with `source_table_bindings: list[ConceptTableBinding] = Field(default_factory=list)` so `AP-12` lookup tables record both their PK code and label source columns.
   - Update `ProjectionState.put_attr()` (`_grounding_orchestrator_helpers.py`) and `_row4` / `_detect_ap12_tables` to emit `AddTableBinding(binding=ConceptTableBinding(..., attribute_name=a.name))` for every mapped descriptive, enum, and PII column.
   - Scope `ONT-AP-002` in `verifier/_v6b_ontology_ap.py:274-305` strictly to concept-key/anchor bindings (`tb.attribute_name is None` or matching an attribute with `is_business_key=True`), aligning with `ONT-AP-003`.
   - Aggregate 1-hop graph edges in `ConnectedConceptsPanel.tsx:buildFocusedConceptGraphSlice()` per `(table_id, concept_uri)` pair (e.g., `"customer_id (+11 cols)"`, rendered inside the `Focused Concept Graph` tab of `OntologyExplorerTab`'s Concept Detail Inspector) and separate `bk_bindings` from compact attribute-binding summaries in `modeling/_prompt_helpers.py:_compact_ont()`.
2. **Normalizer Composite Expansion & Exhaustive Triage:**
   - Introduce `normalize_step4_raw_ops(raw, ...) -> list[dict[str, Any]]` in `_step4_op_normalizer.py` (updating `_discovery_run_post.py` and callers) so multi-column `col_names` / `source_anchor_col_names` expand into one `AddTableBinding` per column and `AddAttribute` carrying `table_bindings` splits into `[AddAttribute, AddTableBinding...]` while preserving `description`.
   - Close `triage_phase_a_tables()` (`_grounding_reranker_helpers.py:187-228`) with an explicit `else:` catch-all routing `skos:broadMatch` / uncategorized `NO_MATCH` into `r9`, guarded by a column-conservation assertion (`|r8|+|r9|+|pb|+|r10s|+|r10m| == |table.columns|`).
3. **Ordered Composite PKs (`pk_ord`), PII-in-PK Holds & All-FK Junction Links (`D4`):**
   - Sort declared PKs in `_grounding_projection.py` using total order `(cp.pk_ord is None, cp.pk_ord or 0, col_idx)`.
   - Update `_pick_keys()` so declared single and composite PKs are preserved even if a component landed in `r8`, and fix party-role tables (`_grounding_projection.py:325`) to pass sorted `pks=`.
   - Evaluate PII-in-PK **before** junction routing: emit a jargon-scrubbed `ClarificationQuestion` (`q-pii-pk-<tid>`) explaining why personal data cannot serve as a permanent business key (`AP-09`) with concrete resolution options, rather than silently appending `tid` to `hld`.
   - Coalesce `SetConceptKeyAuthority` once per concept using the **most conservative tier** across composite PK parts (`TIER_3_LOCAL_SCOPED` > `TIER_2_ENTERPRISE_SOR` > `TIER_1_GLOBAL_STANDARD` in conservatism, `D4`) and one ordered `AddKeyAuthorityPattern(column_patterns=[...])` in `pk_ord` order. Honor `is_bk=is_own_bk` across all Step 3 attribute branches (including `temporal`, `datatype_property`, and `project_graph_a`).
   - Keep all-FK composite PK tables as Links (`lnk_*` / `t_lnk_*`) with `link_attributes`. In `emit_junction_relationships()`, check resolved **FK participant slots** (preserving valid self-referencing `hal_*` tables where 2 FKs target 1 Hub); if `< 2` slots resolve, emit `ClarificationQuestion` (`q-junc-<tid>`) and hold the table instead of executing `continue`.
4. **Four-State Column Accountability & Commit Hard-Block (`D2`):**
   - Add Layer-1 `ColumnExclusionSpec(StrictModel)` (`source_id`, `table_id`, `col_name`, `category: Literal["technical_surrogate", "system_audit_metadata", "user_excluded"]`, `rationale: str`, `confirmed_by: Literal["human"] = "human"`) and `GraphAOntology.column_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)`.
   - Add `confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)` to `OntologyValidateReq` and `OntologyCommitReq` (keeping `36` `ErrorCode`s, `22` `ArtifactKind`s, and `36` `OntologyDelta` ops unchanged).
   - Implement pure Layer-2 `evaluate_column_accountability(ontology, table_profiles, suggested_exclusions)` in `src/opendv/verifier/_ontology_accountability.py`:
     - Accounted set = `concept.table_bindings ∪ relationship (source_col_names, source_anchor_col_names, link_attributes) ∪ enumeration.source_table_bindings ∪ ontology.column_exclusions`.
     - Vacuously passes when zero relational `TableProfile` columns exist in the active wave (doc-only or starter-pack projects).
     - Distinguishes four states per source column: `MAPPED`, `CONFIRMED_EXCLUSION`, `SUGGESTED_EXCLUSION` (detected `r10` surrogates/audit columns stored in concept/project suggestions), and `UNMAPPED`.
   - Wire into `validate_ontology()` (returning `VerifierDiagnostic(gate="ONT", rule_id="ONT-ACCOUNTABILITY", severity="ERROR")`) and `enforce_ontology_commit_gates()` (hard-blocking commit with closed-catalog `ErrorCode.ONT_EVO_CONTRACT_VIOLATION` HTTP `422`, scalar `ProblemDetails.context` fields `gate="column_accountability"`, `unmapped_count`, `unconfirmed_suggested_count`, `unmapped_columns_csv`, and `unconfirmed_suggested_columns_csv`, plus per-column `VerifierDiagnostic` entries).
   - Expose `GET /api/v1/projects/{id}/ontology/accountability` (`ColumnAccountabilityResp`) + `ColumnAccountabilityPanel.tsx` drawer anchored to the Stage 2 `Validate & Save` bar, displaying pre-selected suggested exclusions inside a **"Pending Your Confirmation"** section that only promotes selections into `confirmed_exclusions` when the user clicks **Confirm Selected Exclusions (N)** (or lets them uncheck any false positive to map it).
   - Provide CLI parity (`opendv ontology commit --confirm-suggested-exclusions` / `--exclude-column <table_id>.<col_name>=<rationale>`) and pass `GraphAOntology.column_exclusions` into Stage 3's `column_triage` (`SYSTEM_SURROGATE_DROPPED` / `OMITTED_INTENTIONALLY`).

---

### 7. Delivery Phasing & Parallel Merge Boundary (`D3`)

*   **Phase 1 (P0 Correctness):** WS2 (`HoldActionBanner`, `DraftGlossaryPanel` `resumed_run_id`/`approve_patch`, `get_ontology_glossary` filter, `HoldQuestionCard` gating, Genesis commit fix) + WS5 (full-column `ConceptTableBinding`, `ONT-AP-002` fix, normalizer expansion, exhaustive triage, ordered composite PKs, PII-in-PK/`< 2`-slot junction holds, `ColumnExclusionSpec`, `_ontology_accountability.py`, commit hard-block, `ColumnAccountabilityPanel`).
*   **Phase 2 (P1 UX):** WS1 (`_discovery_progress.py`, reranker sink, throttled `runActions.ts`, `LiveDiscoveryProgressPanel`) + WS3 (aggregated `_visibility_ontology_staged.py`, `layer="all"`, `ExtractedEvidenceTree`, `ConceptAttribute.description` + recall wiring) + WS4 (lazy CodeMirror 6 `<YamlCodeEditor>`, `glossaryParser.ts`, `GlossaryVisualView`).
*   **Merge Hygiene with `fix/ontology-data-vault-bugs`:** Frontend files are disjoint; backend edits avoid Stage 1's OCR/upload modules (`_source_doc_pages.py`, `_discovery_ground_ops.py`, `grounding/unstructured/extract.py`, `_mcp_scout_tools.py`, `_ext_mcp_guards.py`), with only a 3-line wrapper change in `_discovery_run_ctx.py:build_step4_wrapped_ops()` rebased cleanly onto Stage 1. Rebase onto `main` after Stage 1 merges, then run `python -m opendv.cli.export_contracts`, `scripts/generate_cli_reference.py`, `bun run --cwd web codegen`, and `bun run --cwd web build` to regenerate all derived contracts and static bundles cleanly.


## Alternatives Considered

### Alternative A: Custom `@model_serializer(mode="wrap")` `None`/Empty Omission to Preserve Legacy JCS Digests

*   **Pros**: Keeps Genesis `0.0.0`, all 8 pinned `starter_packs` SHA-256 digests in `schemas/v2/baseline-digests.json`, and pre-existing `.opendv.zip` archives bit-identical whenever new optional fields are `None` or empty.
*   **Cons**: Adds custom Pydantic serializer maintenance across `ConceptAttribute`, `ConceptTableBinding`, `OntologyEnumeration`, and `GraphAOntology`, and risks divergence between serialized output and generated OpenAPI schemas.
*   **Reason for Rejection**: Rejected by author: Open-DV is pre-launch and backward compatibility with pre-launch digests is not required; standard `StrictModel` fields with canonical schema export (`python -m opendv.cli.export_contracts`), starter-pack digest regeneration (`compute_starter_pack_sha256()`), and golden bundle rebuild (`build_v2_golden_bundle()`) avoid custom serializer complexity (`D1`).

### Alternative B: Zero-Dependency Custom `<pre>` YAML Highlighter + Plain `<textarea>` Instead of CodeMirror 6

*   **Pros**: Adds zero npm packages to `web/package.json`, avoids `bun.lock` pinning and `happy-dom` editor mount guards, and minimizes static bundle size.
*   **Cons**: Leaves editable YAML surfaces (`DraftGlossaryPanel` and `YamlCstEditor`) unhighlighted or forces a transparent-textarea overlay prone to scroll, caret, and line-wrap desynchronization bugs.
*   **Reason for Rejection**: Rejected by author: accurate syntax highlighting, undo/redo, and click-to-jump line scrolling across all editable and read-only Stage 2 YAML surfaces justify lazy-loaded CodeMirror 6 behind one shared `<YamlCodeEditor>` wrapper (`D5`).

### Alternative C: Advisory-Only Stage 2 Column Coverage Warning (Leaving Hard-Blocking Strictly to Stage 3 `DV-G4-002`)

*   **Pros**: Avoids adding `ColumnExclusionSpec` and a Stage 2 commit gate; zero changes needed to existing partial-ontology tests.
*   **Cons**: Permits unmapped source columns and unconfirmed AI-dropped system columns into committed `GraphAOntology` revisions, deferring discovery of omissions until Stage 3 vault synthesis.
*   **Reason for Rejection**: Rejected by author: Stage 2 must warn and hard-block ontology commit (`ONT_EVO_CONTRACT_VIOLATION`) until every active-wave source column is mapped or explicitly confirmed for exclusion (`D2`), while vacuously passing on doc-only or zero-table projects.

### Alternative D: Concept-Only Descriptions (Omitting Editable `ConceptAttribute.description`)

*   **Pros**: Avoids touching `ConceptAttribute`, `UpdateAttributeMetadata`, `ConceptAttrSpec`, normalizer whitelists, and Stage 3 prompt budgeting.
*   **Cons**: Prevents stewards from recording column-level business meaning for future grounding matching and downstream Data Vault 2.0 modeling.
*   **Reason for Rejection**: Rejected by author: both concepts and attributes require editable descriptions so future matching and Stage 3 modeling can leverage them.

### Alternative E: Modeling All-FK Composite PK Tables as Composite-BK Hub Concepts

*   **Pros**: Projects every table carrying a declared composite PK uniformly as a `CanonicalBusinessConcept`.
*   **Cons**: Violates Data Vault 2.0 anti-pattern `AP-01` (Hub-less Junction / Unit-of-Work Link) by creating synthetic Hubs for associative tables with no independent business key.
*   **Reason for Rejection**: Rejected per Data Vault 2.0 `AP-01` architecture invariant: keep all-FK composite PK tables as Links (`lnk_*` / `t_lnk_*`) with `link_attributes`, count their key and payload columns in Stage 2 column accountability, and emit a Steward hold when fewer than 2 participant slots resolve.

### Alternative F: Auto-Switching Tabs on `HOLD_CHECKPOINTED` & Two-Way Editable Visual Glossary Cards

*   **Pros**: Auto-switching forces immediate hold focus; two-way visual forms allow glossary edits without typing YAML.
*   **Cons**: Auto-switching interrupts users mid-edit on other tabs; two-way form-to-YAML mutation risks stripping YAML comments and ordering during CST round-trips and inflating modules past the `D16` `< 5,000`-token ceiling.
*   **Reason for Rejection**: Rejected by author: stay on the active tab with a top `HoldActionBanner` and jump button, and keep visual Glossary cards read-only with click-to-jump into raw YAML.

### Alternative G: Collapsing `Extracted Evidence` into a Filter Preset Inside `Ontology Explorer`

*   **Pros**: Removes a second master-detail UI tab (~300 lines of UI code) and eliminates cross-tab navigation.
*   **Cons**: Crowds the authoring workspace with provenance/citation triage controls and removes the dedicated `Extracted Evidence` view.
*   **Reason for Rejection**: Rejected by author: retain both `Ontology Explorer` (`layer="all"`, authoring/commit) and `Extracted Evidence` (`layer="staged"`, `Concept -> Attributes` provenance & triage) backed by one shared Zustand state slice (`D6`).

### Alternative H: Mutating `STAGED_CANDIDATE` Artifacts In Place on Description Edit

*   **Pros**: Stores steward edits directly on staged candidate rows before commit.
*   **Cons**: Bypasses `GraphAOntology` OCC validation (`If-Match` / `base_revision_id`) and creates two competing write paths for ontology edits.
*   **Reason for Rejection**: Rejected to preserve single-path OCC governance: description edits queue standard `OntologyDelta` operations (auto-prepending staged candidate ops for staged-only concepts) committed atomically through **Validate & Save**.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy (`FR-INT-02`, Semgrep OSS):**
    *   All `DiscoveryProgressPayload` fields (`stage`, `item_label`, `recent_items`) pass through `scrub_jargon_and_pii` and `redact_telemetry_text` so raw PII and `[MASKED_PII]` placeholders never enter `runtime.sqlite` `run_events` or SSE streams.
    *   All `ConceptAttribute.description` and `UpdateAttributeMetadata.description` writes enforce `max_length=512`, `ensure_no_redacted_placeholder`, and untrusted-text PII checks; Step-7 emitters must escape attribute descriptions cleanly if emitted into comments or `schema.yml`.
    *   `<YamlCodeEditor>` and `<GlossaryVisualView>` use pure React / CodeMirror 6 DOM rendering with zero `dangerouslySetInnerHTML`, passing `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off`.
*   **Performance, Quotas & Memory:**
    *   `STAGE_UPDATE` progress frames are emitted only at file, shard, rerank-batch, and candidate-staging boundaries (`<= 50` recent items, `<= 8 KiB`/frame, `<= 250` frames/run), avoiding SQLite WAL contention and `run_events` (`10,000`-row cap) eviction.
    *   Frontend SSE handling avoids `api.getRun()` on intermediate progress ticks, caps the Zustand progress buffer at `<= 200` items, debounces `visibilityRefreshTick` at `1200 ms`, and loads heavy concept evidence (`staged_ops`, citations, `EvidencePreviewPane`) lazily on click.
    *   CodeMirror 6 loads lazily via dynamic `import()` (zero bundle cost on Stage 1 / Project Hub) with `maxHeight` vertical virtualization on bounded split panes (`min(68vh, 680px)`); visual Glossary CST parsing uses zero-allocation UTF-8 byte counting, debounces at `>= 250 ms`, switches to on-demand refresh above `512 KiB` (`MAX_GLOSSARY_BYTES = 8 MiB`), auto-collapses cards above `40` terms, and paginates visual cards and patch summaries at `25` per page.
    *   Stage 3 `_compact_ont()` caps injected attribute descriptions at `<= 4,000` tokens total (prioritizing BKs and steward-edited attributes) so wide schemas stay within `HarnessBudget`.
*   **Accessibility, Responsive Layout & Module Caps (`DESIGN.md`, `D26`, `D16`):**
    *   `<YamlCodeEditor>` syntax colors meet WCAG 2.1 AA contrast (`>= 4.5:1`) on `#181715`, expose `aria-label`, preserve `Escape` stop-propagation, and support `Ctrl/Cmd+S`.
    *   Glossary side-by-side split degrades cleanly below `1024px` (`390×844` mobile target) into a vertical stack with a `Visual | YAML` jump toggle.
    *   Every active `.py`/`.ts`/`.tsx` file stays strictly `< 5,000` `cl100k_base` tokens (`tests/architecture/test_module_token_budget.py`).
*   **Rollout, Phasing & Parallel Merge Strategy (`D3`):**
    *   Implement in two phases (Phase 1: WS2 + WS5 correctness; Phase 2: WS1 + WS3 + WS4 UX) on `feat/stage-two-business-concepts`.
    *   Rebase onto `main` after parallel Stage 1 branch `fix/ontology-data-vault-bugs` merges, then canonically regenerate `schemas/v2/*`, `tests/golden_v2/`, `docs/16-cli-reference.md`, `web/src/api/types.generated.ts`, and `src/opendv/api/static/`.

--------------------------------------------------------------------------------

### Additional Resources

*   [`AGENTS.md`](../../AGENTS.md) and [`CLAUDE.md`](../../CLAUDE.md) — 15 Data Vault 2.0 invariants, 5-layer DAG rules, `< 5,000`-token ceiling (`D16`), and pre-commit/Semgrep gates.
*   [`DESIGN.md`](../../DESIGN.md) — WCAG 2.1 AA palette, typography, and `1024×768` / `390×844` responsive breakpoints.
*   [`docs/designs/app-e2e-experience-redesign.md`](app-e2e-experience-redesign.md) — Track 1 Stage 1–4 workbench and visibility read-model architecture.
*   [`docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md`](arbitrary-domain-grounding-and-glossary-bootstrap.md) — Two-phase glossary bootstrap, `HOLD_CHECKPOINTED`, and composite PK/FK containment design.
*   Parallel Stage 1 brief: `worktrees/fix-ontology-data-vault-bugs/.dev/docs/concepts_brief.md` — Stage 1 upload queue, eager local OCR, and `409 PROJECT_JOB_ACTIVE` (`stage1_queue_active`) mutual exclusion contract.

### Future Improvements

*   **Direct Stage 3 DDL / dbt `schema.yml` Description Emission:** Propagate `ConceptAttribute.description` into Step-7 SQL `COMMENT ON COLUMN` and dbt `schema.yml` column descriptions across all 11 emitters after verifying per-dialect identifier/comment escaping.
*   **Inline Column-to-Concept Mapping Actions in `ColumnAccountabilityPanel`:** Allow stewards to assign an `UNMAPPED` column directly to an existing concept as a descriptive attribute from inside the accountability drawer rather than jumping to `Ontology Explorer`.
*   **Cross-Tab SSE Multiplexing (`BroadcastChannel`):** Share one origin-scoped SSE connection across multiple open browser tabs of the same project if multi-tab concurrent Stage 2 usage becomes common.


--------------------------------------------------------------------------------

## Detailed Implementation Plan

All changes execute in one unified file inventory sequenced into **Phase 1 (P0 Correctness: WS2 + WS5)** and **Phase 2 (P1 UX: WS1 + WS3 + WS4)**, followed by post-Stage-1 rebase onto `main` and canonical contract regeneration (`D3`).

### Target Files to Create/Modify

#### Phase 1 — P0 Correctness (WS2 Hold/Glossary Bug Fixes & WS5 Table-Binding, PK & Column Accountability)

##### 1. `src/opendv/models/ontology.py` (Modify)
*   **Type / Scope**: Layer-1 Pydantic `StrictModel` schema
*   **Proposed Changes**: Add `description: str | None = Field(default=None, max_length=512)` on `ConceptAttribute`; add `attribute_name: str | None = None` on `ConceptTableBinding`; add `source_table_bindings: list[ConceptTableBinding] = Field(default_factory=list)` on `OntologyEnumeration`; add `ColumnExclusionSpec(StrictModel)` (`source_id: str`, `table_id: str`, `col_name: str`, `category: Literal["technical_surrogate", "system_audit_metadata", "user_excluded"]`, `rationale: str = Field(min_length=15)`, `confirmed_by: Literal["human"] = "human"` — UI and CLI pre-populate `>= 15`-character rationales for system categories); add `column_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)` on `GraphAOntology`.

##### 2. `src/opendv/models/ontology_deltas.py` (Modify)
*   **Type / Scope**: Layer-1 `OntologyDelta` DTOs
*   **Proposed Changes**: Add `description: str | None = Field(default=None, max_length=512)` on `UpdateAttributeMetadata` and optional `attribute_name: str | None = None` on `RemoveTableBinding` while keeping the `36`-op union count unchanged.

##### 3. `src/opendv/models/project.py` (Modify)
*   **Type / Scope**: Layer-1 project artifact DTO
*   **Proposed Changes**: Extend `StagedCandidateSpec.status` literal to include `"DISMISSED"` so dismissed staged candidates transition to `status="DISMISSED"` on commit.

##### 4. `src/opendv/models/wire_dtos_discovery.py` (Modify)
*   **Type / Scope**: Layer-1 REST/CLI discovery request DTOs
*   **Proposed Changes**: Add `confirmed_exclusions: list[ColumnExclusionSpec] = Field(default_factory=list)` to `OntologyValidateReq` and `OntologyCommitReq` for REST API and CLI exclusion confirmation parity, and accept `"genesis"` in `base_revision_id` for Genesis `v0.0.0` validation and commit requests.

##### 5. `src/opendv/models/wire_dtos_visibility.py` (Modify)
*   **Type / Scope**: Layer-1 visibility response DTOs
*   **Proposed Changes**: Add `draft_kind: Literal["draft", "patch"] | None = None`, `draft_approval_status: Literal["PENDING_STEWARD_APPROVAL", "APPROVED", "REJECTED"] | None = None`, `patch_operations: list[GlossaryPatchOp] = Field(default_factory=list)`, and `draft_merged_preview_yaml: str | None = None` to `OntologyGlossaryResp`; add `attribute_name: str | None = None` to `TableBindingSpec`; define `ColumnAccountabilityEntry(StrictModel)` (`source_id: str`, `table_id: str`, `col_name: str`, `state: Literal["MAPPED", "CONFIRMED_EXCLUSION", "SUGGESTED_EXCLUSION", "UNMAPPED"]`, `mapped_concept_uris: list[str] = Field(default_factory=list)`, `mapped_relationship_uris: list[str] = Field(default_factory=list)`, `mapped_enum_uris: list[str] = Field(default_factory=list)`, `suggested_category: Literal["technical_surrogate", "system_audit_metadata"] | None = None`, `suggested_rationale: str | None = None`, `exclusion: ColumnExclusionSpec | None = None`) and `ColumnAccountabilityResp(StrictModel)` (`freshness: FreshnessEnvelope`, `commit_allowed: bool`, `total_columns: int = Field(ge=0)`, `mapped_count: int = Field(ge=0)`, `confirmed_exclusion_count: int = Field(ge=0)`, `suggested_exclusion_count: int = Field(ge=0)`, `unmapped_count: int = Field(ge=0)`, `entries: list[ColumnAccountabilityEntry] = Field(default_factory=list)`).

##### 6. `src/opendv/verifier/_ontology_accountability.py` (Create)
*   **Type / Scope**: Layer-2 pure verifier module
*   **Proposed Changes**: Implement deterministic `detect_suggested_system_exclusions(table_profiles, candidate)` reusing Layer-2 `technical_surrogate` and `system_audit_metadata` column heuristics plus `governance_constraints["system_surrogate_cols" | "system_metadata_cols"]` with pre-populated `>= 15`-character rationales; implement `evaluate_column_accountability(ontology, table_profiles, suggested_exclusions)` classifying every active-wave profiled source column into `MAPPED` (concept `table_bindings` ∪ relationship `source_col_names`/`source_anchor_col_names`/`link_attributes` ∪ `OntologyEnumeration.source_table_bindings`), `CONFIRMED_EXCLUSION` (`ontology.column_exclusions`), `SUGGESTED_EXCLUSION`, or `UNMAPPED`, setting `commit_allowed = (unmapped_count == 0 and suggested_exclusion_count == 0)` and vacuously passing (`commit_allowed=True`, `total_columns=0`) when zero relational tables exist.

##### 7. `src/opendv/verifier/_v6b_ontology_ap.py` (Modify)
*   **Type / Scope**: Layer-2 ontology anti-pattern linter
*   **Proposed Changes**: Restrict `ONT-AP-002` checks to concept-key and anchor bindings (`tb.attribute_name is None` or matching an attribute with `is_business_key=True`), aligning with `ONT-AP-003` so binding descriptive, metric, and enum columns does not trigger false-positive hub warnings.

##### 8. `src/opendv/verifier/_l1_shard_triage.py` & `src/opendv/verifier/l1_codemods.py` (Modify)
*   **Type / Scope**: Layer-2 Stage 3 column triage initializer
*   **Proposed Changes**: Update `run_l1_codemods()` in `src/opendv/verifier/l1_codemods.py` to pass `ontology=ontology` into `inject_unresolved_triage(draft, profiles, ontology=ontology)`; in `_l1_shard_triage.py`, seed Stage 3 `column_triage` entries from `GraphAOntology.column_exclusions` mapping `category == "technical_surrogate"` -> `"SYSTEM_SURROGATE_DROPPED"` and `category in ("system_audit_metadata", "user_excluded")` -> `"OMITTED_INTENTIONALLY"`, normalizing rationales to `>= 15` characters (`DV-COL-001` parity).

##### 9. `src/opendv/modeling/_prompt_helpers.py` (Modify)
*   **Type / Scope**: Layer-3 Stage 3 prompt builder
*   **Proposed Changes**: Separate ordered `bk_bindings` from descriptive attribute-binding summaries in `_compact_ont()`, and inject `ConceptAttribute.description` under an explicit `<= 4,000`-token budget (prioritizing business keys and steward-edited attributes).

##### 10. `src/opendv/service/workflows/_grounding_projection.py` (Modify)
*   **Type / Scope**: Layer-4 deterministic grounding projection
*   **Proposed Changes**: Add `steward_answers: Mapping[str, str] | None = None` on `project_grounding_to_deltas()`; sort declared PKs by `(cp.pk_ord is None, cp.pk_ord or 0, col_idx)`; preserve declared single and composite PKs in `_pick_keys()` even when a component lands in `r8`; pass sorted `pks=` into `_pick_keys()` for party-role tables; evaluate PII-in-PK before junction routing and emit a jargon-scrubbed `ClarificationQuestion` `q-pii-pk-<slug(tid)>` (recommended option `"isolate_pii_use_non_pii_bk"`, plus alternate BK selection and explicit `"waive_pii_pk"` options) instead of appending `tid` to `held_table_ids (hld)` without a question; when `q-pii-pk-<slug(tid)>` is in `answered_question_ids`, suppress re-emitting it, exclude `tid` from `held_table_ids (hld)`, and branch on `ans = (steward_answers or {}).get(f"q-pii-pk-{_slug(tid)}")`: `"isolate_pii_use_non_pii_bk"` bypasses the early `return []` in `_pick_keys()` to scan non-PII fallback candidates (or folds `st.fold_or_new(tid, _pascal(ct), None)` if none qualifies), an explicit column name binds that column as `own_keys`, and `"waive_pii_pk"` retains declared PKs as `own_keys` with `is_pii=True`; in `_detect_ap12_tables`, bind all active non-excluded (`act`) columns of detected `AP-12` lookup tables into `OntologyEnumeration.source_table_bindings` (covering PK, label, and auxiliary lookup columns) and forward `ap12_source_bindings` into `_row4()` call sites inside `_project_step3_table`.

##### 11. `src/opendv/service/workflows/_grounding_projection_helpers.py` (Modify)
*   **Type / Scope**: Layer-4 Step-3 projection helpers
*   **Proposed Changes**: Add optional `tid: str | None = None, ap12_source_bindings: Sequence[ConceptTableBinding] = ()` kwargs on `_row4()` and pass them from `_project_step3_table` call sites; sort `own_bk` columns per concept in `pk_ord` order before emitting coalesced `SetConceptKeyAuthority` and one `AddKeyAuthorityPattern(column_patterns=[...])`, selecting the governing tier by conservatism (`TIER_3_LOCAL_SCOPED > TIER_2_ENTERPRISE_SOR > TIER_1_GLOBAL_STANDARD`, `D4`) and taking `authority_name`/`bkcc_policy` from the first ordered PK column at that governing tier; honor `is_bk=is_own_bk` across all projection attribute branches (`temporal`, `datatype_property`, `project_graph_a`); forward `tid`, `col_name`, and `ap12_source_bindings` into `ProjectionState.put_attr()` / `put_enum()` so every descriptive, enum, and PII attribute projection emits `AddTableBinding(..., attribute_name=a.name)`.

##### 12. `src/opendv/service/workflows/_grounding_orchestrator_helpers.py` (Modify)
*   **Type / Scope**: Layer-4 projection state and junction emitter
*   **Proposed Changes**: Annotate `ProjectionState.bds: set[tuple[str, str, str, str, str | None]]`; emit `(u, _sid(tid), tid, kc, None)` in `fold_or_new()`; unpack all 5 tuple fields in `_resolve_target_table_concept()` using `sorted(self.bds, key=lambda x: (x[0], x[1], x[2], x[3], x[4] or ""))`; extend `ProjectionState.bind(u, tid, col, attribute_name=None)` (keying `st.bds` on `(u, sid, tid, col, attribute_name)` and updating matching `attribute_name=None` entries in both inline `AddConcept.table_bindings` from `fold_or_new()` and `AddTableBinding.binding` in `st.dl` when `put_attr()` supplies `tid`/`col_name`), add `tid: str | None = None, col_name: str | None = None` optional kwargs to `ProjectionState.put_attr()`, and add `source_table_bindings: Sequence[ConceptTableBinding] = ()` to `ProjectionState.put_enum()`; update `emit_junction_relationships()` to count resolved FK participant slots (preserving self-referencing `hal_*` tables), return `(qs_junc, hld_junc)` to `project_grounding_to_deltas()`, and emit `ClarificationQuestion` `q-junc-<slug(tid)>` (listing unresolved FK columns and skipping `hld` once answered in `answered_question_ids`) instead of executing `continue`.

##### 13. `src/opendv/service/workflows/_grounding_reranker_helpers.py` (Modify)
*   **Type / Scope**: Layer-4 Phase A column triage
*   **Proposed Changes**: Add an explicit `else:` catch-all in `triage_phase_a_tables()` routing `skos:broadMatch` and uncategorized `NO_MATCH` columns into `r9`, enforced by a per-table conservation assertion (`|r8|+|r9|+|pb|+|r10s|+|r10m| == |table.columns|`).

##### 14. `src/opendv/service/workflows/_step4_op_normalizer.py`, `src/opendv/service/workflows/_discovery_run_post.py`, & `src/opendv/service/workflows/_discovery_run_ctx.py` (Modify)
*   **Type / Scope**: Layer-4 Step 4 raw delta normalization
*   **Proposed Changes**: Add `normalize_step4_raw_ops(raw, ...) -> list[dict[str, Any]]` (keeping `normalize_step4_raw_op` as a compatibility wrapper returning the first normalized dict) preserving `"attribute_name"` in `_normalize_table_binding()`, expanding `col_names`/`source_anchor_col_names` inline inside `AddConcept.table_bindings` and as `[AddTableBinding, ...]` ops for `AddTableBinding`, splitting `table_bindings` on flat and nested `AddAttribute` into `[AddAttribute, AddTableBinding, ...]`, and adding `"description"` to `_ALLOWED_ATTR_KEYS`; iterate `normalize_step4_raw_ops()` directly inside `_discovery_run_post.py` and re-export/iterate `normalize_step4_raw_ops()` inside `_discovery_run_ctx.py:build_step4_wrapped_ops(..., reference_pack_id: str | None = None, reference_pack_sha256: str | None = None)`.

##### 15. `src/opendv/service/workflows/_ontology_deltas.py` & `src/opendv/service/workflows/_ontology_human_ops.py` (Modify)
*   **Type / Scope**: Layer-4 delta application and YAML reconciliation
*   **Proposed Changes**: Preserve `column_exclusions=list(base.column_exclusions)` inside `compile_and_apply_deltas()`; update `index_existing_ontology_for_projection()` in `_ontology_deltas.py` to return 5-tuples `(u, b.source_id, b.table_id, b.col_name, b.attribute_name)` matching `ProjectionState.bds`; add `"description"` to `_apply_additive_op`'s explicit `UpdateAttributeMetadata` field tuple; import `detect_pii_in_value` (`opendv.grounding.kernel.pii_core`) and run `ensure_no_redacted_placeholder` and untrusted-text PII checks on `attr.description` across `AddConcept.attributes`, `AddAttribute.attribute`, `UpdateAttributeMetadata`, and `reconcile_yaml_ontology()`; support optional `attribute_name` in `RemoveTableBinding` and `reconcile_yaml_ontology()`.

##### 16. `src/opendv/service/workflows/_discovery_ontology.py`, `src/opendv/service/workflows/_discovery_ontology_gates.py`, & `src/opendv/service/workflows/_ontology_grounding.py` (Modify)
*   **Type / Scope**: Layer-4 ontology validation, Genesis handling, commit gates, and semver bump spec
*   **Proposed Changes**: In `_discovery_ontology.py` (keeping gating helpers inside `_discovery_ontology_gates.py` to preserve `D16` `< 5,000`-token headroom on the `500`-line `_discovery_ontology.py`), treat `active_rev is None and req.base_revision_id == "genesis"` as matching Genesis `v0.0.0` in `validate_ontology()` and `commit_ontology()` (rejecting other mismatched IDs with `409 REVISION_CONFLICT`), merge and deduplicate `req.confirmed_exclusions` by `(table_id, col_name)` into `candidate.column_exclusions` before gating and `sha256_jcs()`, pass `wave_id=target_wave_id` to `self._load_source_profiles()`, derive `table_profiles` from loaded `profiles` in `commit_ontology()`, pass `table_profiles=table_profiles` into `self._enforce_commit_gates(project_id, candidate, table_profiles=table_profiles)`, and execute column-accountability gating unconditionally even when `self._runtime is None` (gating only run-hold checks on `runtime_store is not None`); keep `runtime_store: RuntimeCoordinationStore | None` (without a default value before required positional parameters) as the 2nd positional-or-keyword parameter in `enforce_ontology_commit_gates(project_service: ProjectService, runtime_store: RuntimeCoordinationStore | None, project_id: str, candidate: GraphAOntology, *, table_profiles: Sequence[TableProfile] = ())` inside `_discovery_ontology_gates.py` (passing `self._runtime` from `_enforce_commit_gates`), calling `evaluate_column_accountability(candidate, table_profiles, detect_suggested_system_exclusions(table_profiles, candidate))` alongside `validate_ontology()`, returning `VerifierDiagnostic(gate="ONT", rule_id="ONT-ACCOUNTABILITY", severity="ERROR")` on validation failure and raising `OpenDVError(..., error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION)` (`422`) on commit with scalar `ProblemDetails.context` (`{"gate": "column_accountability", "unmapped_count": int, "unconfirmed_suggested_count": int, "unmapped_columns_csv": str, "unconfirmed_suggested_columns_csv": str}` with CSV column lists capped at `50` `"table_id.col_name"` items) and per-column `VerifierDiagnostic` entries in `diagnostics`; in `_ontology_grounding.py:compute_bump_spec()`, treat `column_exclusions` additions/removals as `"PATCH"`.

##### 17. `src/opendv/service/workflows/_discovery_wave_ops.py` (Modify)
*   **Type / Scope**: Layer-4 atomic commit writes
*   **Proposed Changes**: Update `build_ontology_commit_writes()` so `STAGED_CANDIDATE` artifacts listed in `dismissed_proposal_ids` transition to `status="DISMISSED"` alongside existing `"PROMOTED"` handling.

##### 18. `src/opendv/service/workflows/_visibility_accountability.py` (Create), `src/opendv/service/workflows/_staged_merge.py`, `src/opendv/service/workflows/_visibility_ontology.py`, & `src/opendv/service/_app_service_visibility.py` (Modify)
*   **Type / Scope**: Layer-4 visibility service facade, staged-delta merge, and accountability read model
*   **Proposed Changes**: Update `_staged_merge.py` in Phase 1 to skip `cand.status in ("PROMOTED", "DISMISSED")` and fold active non-`AddConcept` staged delta ops (`AddAttribute`, `AddTableBinding`, `AddRelationship`, `AddEnumeration`, `UpdateAttributeMetadata`, `SetDescription`, `SetConceptGovernanceTags`, `AddSourceCitation`) onto the transient `GraphAOntology` overlay via idempotent, exception-safe overlay merging (mapping target URIs via `safe_staged_uri()`, `dedupe_models()` on bindings/citations/mappings/evidence, merging attributes by `name`, merging relationships by `(relationship_uri, source_concept_uri, target_concept_uri)`, merging `AddEnumeration.source_table_bindings`, applying non-empty `SetDescription` updates, merging `governance_constraints` dict keys + deduplicating `governance_tags` additively without overwriting Wave 1 keys, and skipping ops targeting missing concepts instead of raising `OpenDVError`); filter `get_ontology_glossary()` strictly to `approval_status == "PENDING_STEWARD_APPROVAL"` (preferring a pending Wave N+1 patch over an approved Wave 1 draft), populating `draft_kind`, `draft_approval_status`, `patch_operations`, and `draft_merged_preview_yaml` via `apply_glossary_patch_ops`; preserve `attribute_name` on `TableBindingSpec`; widen `OpenDVService.list_ontology_concepts(..., layer: Literal["committed", "staged", "all"] = "committed")` in `_app_service_visibility.py`; implement `get_ontology_accountability(project_service, project_id, *, wave_id: str | None = None)` in new `_visibility_accountability.py` (loading committed `GraphAOntology` or an empty Genesis shell when `None`, applying the `_staged_merge.py` overlay so separately-staged columns and governance tags count pre-commit, and running `evaluate_column_accountability()` + `detect_suggested_system_exclusions()`), delegated via `_visibility_ontology.py` and exposed on `OpenDVService.get_ontology_accountability(project_id, *, wave_id: str | None = None)` in `_app_service_visibility.py` (keeping existing modules below `D16` `5,000` tokens).

##### 19. `src/opendv/api/_routes_visibility.py` & `src/opendv/api/routes_workflows.py` (Modify)
*   **Type / Scope**: Layer-5 FastAPI visibility and workflow routers
*   **Proposed Changes**: Add `GET /api/v1/projects/{project_id}/ontology/accountability` with optional `wave_id: str | None = Query(default=None)` (`ColumnAccountabilityResp`) and widen `layer` on `GET /api/v1/projects/{project_id}/ontology/concepts` to `Literal["committed", "staged", "all"]` (default `"committed"`) in `_routes_visibility.py`; update `_MAX_GLOSSARY_BYTES = 8 * 1024 * 1024` in `routes_workflows.py` to match `loader.py` (`8 MiB`).

##### 20. `src/opendv/cli/_commands_visibility.py`, `src/opendv/cli/commands_workflows.py`, `src/opendv/cli/_client_visibility.py`, `src/opendv/cli/_client_workflows.py`, & `src/opendv/cli/export_contracts.py` (Modify)
*   **Type / Scope**: Layer-5 unified `opendv` CLI, HTTP client, and CLI contract table
*   **Proposed Changes**: Validate `--layer` strictly against `("committed", "staged", "all")` on `opendv ontology concepts list`; add `opendv ontology accountability --project <id> [--wave <wave_id>]` calling `CliVisibilityMixin.get_ontology_accountability(project_id, wave_id=...)` and register `"ontology accountability"` in `export_contracts.py:_CLI_HTTP_ROUTES`; add `--confirm-suggested-exclusions` (fetching `get_ontology_accountability` first to build `ColumnExclusionSpec` entries for all `SUGGESTED_EXCLUSION` rows) and repeatable `--exclude-column <table_id>.<col_name>=<rationale>` (creating `ColumnExclusionSpec(category="user_excluded", ...)` with `len(rationale.strip()) >= 15`, parsed via `partition("=")` then `rsplit(".", 1)` so `:` in `<source_id>:<table>` parses unambiguously, and resolving `source_id` from `get_ontology_accountability()` entries or `table_id` `:` prefix) on `opendv ontology commit`.

##### 21. `web/src/api/visibilityTypes.ts`, `web/src/api/visibilityClient.ts`, & `web/src/api/openapi.ts` (Modify)
*   **Type / Scope**: Frontend Phase 1 API routes and TypeScript contracts
*   **Proposed Changes**: Add `VISIBILITY_ROUTES.ontologyAccountability` and re-export codegen `OntologyGlossaryResp`, `PinnedGlossaryRevision`, `ColumnAccountabilityResp`, `ColumnAccountabilityEntry`, `GlossaryPatchOp`, and `GlossaryPatchProposal` from `types.generated.ts` in `visibilityTypes.ts`; add `api.getOntologyAccountability(projectId, waveId?)`, align `confirmGlossary` return typing with `PinnedGlossaryRevision`, and update `bootstrapGlossary` / `rejectGlossary` response types in `visibilityClient.ts`; re-export `ColumnExclusionSpec` and updated `OntologyValidateReq` / `OntologyCommitReq` in `openapi.ts`.

##### 22. `web/src/components/HoldActionBanner.tsx` (Create)
*   **Type / Scope**: Frontend Stage 2 hold and concurrency banner
*   **Proposed Changes**: Render a non-disruptive top **Action Required** banner for active `HOLD_CHECKPOINTED` states (plain-English reason, unsaved-edit warning, jump button to `Draft Glossary & Holds`) and read `visibilitySlice.stage1QueueActiveDetail` to render an amber coordination banner for Stage 1 `409 PROJECT_JOB_ACTIVE` (`context.reason === "stage1_queue_active"`) with a direct link to `/projects/:id/setup` and dismissal button (without triggering `App.tsx`'s global red `banner-danger`).

##### 23. `web/src/components/ColumnAccountabilityPanel.tsx` (Create)
*   **Type / Scope**: Frontend Stage 2 column-accountability drawer
*   **Proposed Changes**: Slide-over drawer controlled by `visibilitySlice.accountabilityDrawerOpen` overlaying client-side `ontologyState.confirmedExclusions` and queued accept/dismiss state onto `ColumnAccountabilityResp`, rendering unmapped columns and pre-selected suggested system exclusions inside a **"Pending Your Confirmation"** section that promotes checked items to `ontologyState.confirmedExclusions` when the steward clicks **Confirm Selected Exclusions (N)**, while allowing false positives to be unchecked to map them before commit.

##### 24. `web/src/components/Step4HoldPanels.tsx` (Modify)
*   **Type / Scope**: Frontend Stage 2 hold and glossary approval controls
*   **Proposed Changes**: Initialize `DraftGlossaryPanel` `draftYaml` from `glossary.draft_kind === "patch" ? (glossary.draft_merged_preview_yaml ?? "") : (glossary.draft_yaml ?? "")` (including `glossary?.draft_kind` and `glossary?.draft_merged_preview_yaml` in `useEffect` dependencies); on `approve()`, pass `approve_patch: glossary.draft_kind === "patch"` and `draft_yaml: glossary.draft_kind === "patch" && draftYaml === (glossary.draft_merged_preview_yaml ?? "") ? null : draftYaml`, call `resumeAfterGlossaryApproval(pid, res.resumed_run_id)` when `res.resumed_run_id` is present, and store `409 PROJECT_JOB_ACTIVE` (`stage1_queue_active`) in `visibilitySlice.stage1QueueActiveDetail` (clear on retry/dismiss); change `HoldQuestionCard` dirty flag from `step6Decisions` to `step4HoldAnswers`; remove unused `GroundingMatrix` and `GroundingMatrixProps` exports.

##### 25. `web/src/store/selectors.ts`, `web/src/store/runActions.ts`, `web/src/store/projectStore.ts`, & `web/src/store/visibilitySlice.ts` (Modify)
*   **Type / Scope**: Frontend Phase 1 Zustand run, dirty-state, and exclusion slice
*   **Proposed Changes**: Add `DirtyFlags.step4HoldAnswers: boolean` (initial `false`) and `OntologyEditorState` fields (`confirmedExclusions: ColumnExclusionSpec[]`, `selectedConceptUri: string | null`, `selectedAttributeName: string | null`) in `selectors.ts`; update `isDirty()` (checking `dirtyFlags.step4HoldAnswers` and `o.confirmedExclusions.length > 0`) and `applyDiscardReset()` inside `projectStore.ts`, keeping exclusion/selection/drawer helper mutations in `visibilitySlice.ts` to preserve `D16` `< 5,000`-token headroom on `projectStore.ts`; add `visibilitySlice.stage1QueueActiveDetail: ProblemDetails | null` (initial `null`, cleared on retry/dismiss/project switch) and `visibilitySlice.accountabilityDrawerOpen: boolean` (initial `false`); add `resumeAfterGlossaryApproval(pid, resumedRunId)` in `runActions.ts` (abort prior SSE, fetch `getRun()`, update `activeStep4Run`, refresh `glossaryState`, reconnect `startRunSse(..., { backfillLogs: true, initialLastSeq: 0 })`) and trigger `refreshGlossary(pid)` + `bumpVisibilityRefresh()` on `step4` `HOLD_CHECKPOINTED`; in `projectStore.ts:hydrateProjectShell()`, initialize `ontologyState.base_revision_id` as `proj.active_ontology_rev_id ?? "genesis"` and call `startRunSse(pid, step4Run.run_id, "step4", { backfillLogs: true, initialLastSeq: 0 })` whenever `isRunLiveStatus(step4Run.status)`.

##### 26. `web/src/pages/BusinessConceptsPage.tsx` & `web/src/components/YamlCstEditor.tsx` (Modify)
*   **Type / Scope**: Frontend Stage 2 container page and Full Ontology YAML Editor Genesis commit alignment
*   **Proposed Changes**: In `BusinessConceptsPage.tsx` (keeping helper logic in `visibilitySlice.ts` / components for `D16` headroom), mount `HoldActionBanner`, place a persistent `Column Coverage` trigger button in the Stage 2 top action toolbar (always reachable even when `unsavedCount === 0`, plus a link inside the accountability callout when blockers exist) controlling `ColumnAccountabilityPanel`, add a status badge pill on `Draft Glossary & Holds`, suppress `HoldQuestionCard` when `activeStep4Run.phase === "glossary_approval"` or `question_id === "glossary_approval"`, route `409 PROJECT_JOB_ACTIVE` (`stage1_queue_active`) from `startDiscovery` into `stage1QueueActiveDetail` (clear on retry/dismiss), count `confirmedExclusions.length` in `unsavedCount`, resolve `base_revision_id` as `proj.active_ontology_rev_id ?? ontologyState.base_revision_id ?? "genesis"` inside `validateAndCommit`, pass `confirmed_exclusions` on validate/commit, and aggregate `graphSlice` edges per `(table_id, concept_uri)` pair; apply the matching `"genesis"` fallback when `active_ontology_rev_id` is `null` in `YamlCstEditor.tsx`.

---

#### Phase 2 — P1 UX (WS1 Live Progress, WS3 Unified Explorer/Evidence/Descriptions & WS4 CodeMirror 6 & Visual Glossary)

##### 27. `src/opendv/models/events.py` (Modify)
*   **Type / Scope**: Layer-1 SSE payload contract
*   **Proposed Changes**: Define `DiscoveryProgressPayload(StrictModel)` (`phase: Literal["phase_a_glossary", "steward_glossary_gate", "phase_b_grounding", "phase_b_reranking", "phase_b_discovery", "review_commit"]`, `stage: str = Field(max_length=240)`, `item_kind: Literal["shard", "table", "document", "batch", "concept"]`, `item_label: str = Field(max_length=160)`, `completed: int = Field(ge=0)`, `total: int = Field(ge=0)`, `extracted_terms_count: int = Field(default=0, ge=0)`, `staged_concepts_count: int = Field(default=0, ge=0)`, `recent_items: list[str] = Field(default_factory=list, max_length=50)`, `turns_used: int = Field(default=0, ge=0)`, `tokens_used: int = Field(default=0, ge=0)`, `refresh_explorer: bool = False`) serialized into `RunStreamEvent(event_type="STAGE_UPDATE")`.

##### 28. `src/opendv/models/wire_dtos_visibility.py` (Modify)
*   **Type / Scope**: Layer-1 visibility detail DTOs
*   **Proposed Changes**: Add `description: str | None = None` and `origin: Literal["committed", "staged"] = "committed"` to `ConceptAttrSpec`; add `has_staged_updates: bool = False` and `candidate_ids: list[str] = Field(default_factory=list)` to `OntologyConceptSummary`; add `has_staged_updates: bool = False`, `candidate_ids: list[str] = Field(default_factory=list)`, `staged_ops: list[dict[str, Any]] = Field(default_factory=list)`, `grounding_path: Literal["PATH_A1", "PATH_A2", "PATH_B1", "PATH_B2"] | None = None`, `bm25_score: float | None = None`, `external_mappings: list[ExternalMapping] = Field(default_factory=list)`, and `mcp_evidence: list[ExternalMcpEvidenceRef] = Field(default_factory=list)` to `OntologyConceptDetailResp`.

##### 29. `src/opendv/service/workflows/_discovery_progress.py` (Create) & `src/opendv/service/workflows/_run_adapters.py` (Modify)
*   **Type / Scope**: Layer-4 progress emitter helper and run sink counter
*   **Proposed Changes**: Define `Step4RunMetrics` dataclass (`turns_used: int = 0`, `tokens_used: int = 0`, `token_count_source: Literal["reported", "estimated"] = "estimated"`, setting `"reported"` only when all metered turns report `turn_res.token_count_source == "reported"` and `turns_used > 0`) and `emit_discovery_progress()` in `_discovery_progress.py`, sanitizing strings through `scrub_jargon_and_pii` and `opendv.agents._pii_redact.redact_telemetry_text` while enforcing `<= 50` `recent_items`, `<= 8 KiB` serialized frame size, and a `<= 250` progress-frame ceiling tracked in `ServiceRunEventSink._progress_counts: dict[str, int]` inside `_run_adapters.py`.

##### 30. `src/opendv/service/workflows/_glossary_bootstrap.py`, `src/opendv/service/workflows/_discovery_run_phases.py`, `src/opendv/service/workflows/_discovery_run.py`, `src/opendv/service/workflows/_discovery_run_post.py`, `src/opendv/service/workflows/_grounding_orchestrator.py`, & `src/opendv/service/workflows/_grounding_reranker.py` (Modify)
*   **Type / Scope**: Layer-4 Phase A/B discovery workflows
*   **Proposed Changes**: Emit shard, file, table-batch, and candidate-staging `DiscoveryProgressPayload` frames via `_discovery_progress.py`; add optional keyword args `event_sink: RunEventSink | None = None, run_id: str | None = None` on `ground_columns_orchestrated()` and `AgentHarnessReranker.__init__()`, passing `run_id=self._run_id or f"ground-{uuid4().hex[:12]}"` into `AgentTurnRequest` inside `_grounding_reranker.py` (replacing hardcoded `_NOOP_SINK` when live) and extending `token_charge_fn` (or adding a usage-source callback) so `(res.total_tokens, res.token_count_source)` updates `Step4RunMetrics`; add `metrics: Step4RunMetrics | None = None` on `bootstrap_glossary_phase_a()`, `ground_columns_orchestrated()`, `_discovery_run_phases.py` (`run_phase_a_bootstrap_hold()` and `run_phase_b_grounding_snapshot()`), and `_discovery_run_post.py:finalize_phase_b_uncertified_draft()` (wired from `_discovery_run.py` so the same `metrics` instance survives `UNCERTIFIED_DRAFT`), pass `steward_answers=answers` into `project_grounding_to_deltas()`, and update `_discovery_run_phases.py` call sites (`bootstrap_glossary_phase_a(..., metrics=metrics)` and `ground_columns_orchestrated(..., event_sink=sink, run_id=run_id, metrics=metrics)`) so Phase A and Phase B `RunCheckpointRecord` entries persist `(turns_used, tokens_used, token_count_source: Literal["reported", "estimated"])` while Phase A `draft_state`/`hold_state` and Phase B `UNCERTIFIED_DRAFT` `RunStateResp` objects persist `(budget_turns_used, budget_tokens_used)`.

##### 31. `src/opendv/service/_mcp_tools.py` & `src/opendv/service/_mcp_ports.py` (Modify)
*   **Type / Scope**: Layer-4 MCP staging tool and hold-coordinator port
*   **Proposed Changes**: Expose a read-only `event_sink` property on `BrokerHoldCoordinator` (`return self._sink`) in `_mcp_ports.py` so `coord_propose_ontology_delta` in `_mcp_tools.py` calls `emit_discovery_progress(ctx.coord().event_sink, ctx.run_id, ...)` during candidate staging; index `uri_to_name` across active prior `STAGED_CANDIDATE` `AddConcept` rows plus in-call `ops` so follow-on `AddAttribute` and `AddTableBinding` staged candidates inherit the staged concept name rather than `"AddAttribute"`; run `ensure_no_redacted_placeholder` and untrusted-text PII checks across all three staged attribute `description` paths (`AddConcept.attributes[*].description`, `AddAttribute.attribute.description`, and `UpdateAttributeMetadata.description`).

##### 32. `src/opendv/service/workflows/_visibility_ontology_staged.py` (Create) & `src/opendv/service/workflows/_visibility_ontology.py` (Modify)
*   **Type / Scope**: Layer-4 staged-overlay explorer & detail read model
*   **Proposed Changes**: Aggregate active non-`PROMOTED`, non-`DISMISSED` `STAGED_CANDIDATE` rows by `concept_uri` in `_visibility_ontology_staged.py` (folding `staged_ops` into attributes, bindings, citations, and operations); merge committed + staged views in `_visibility_ontology.py` so `list_ontology_concepts(layer="all")` retains `layer="committed"` on `Committed + Staged` concepts with `has_staged_updates=True` and combined `attr_count`/`binding_count` (never duplicating `concept_uri`), while `get_ontology_concept_detail()` merges staged `AddAttribute` ops with `origin="staged"`.

##### 33. `src/opendv/grounding/kernel/_project_source.py` (Modify)
*   **Type / Scope**: Layer-2a project-overlay grounding indexer
*   **Proposed Changes**: In `ProjectGraphASource._index_ontology()` (delegated from `OverlayKnowledgeSource`), format each `datatype_property` `KnowledgeItem` `definition` as `f"{attr.description.strip()} — Attribute {attr.name} of {concept.concept_name}"` when `attr.description` is non-empty for Wave N+1 grounding recall, preserving `hit_gate_cap = 0.6400` in `_lexical_config.py`.

##### 34. `web/package.json` & `web/bun.lock` (Modify)
*   **Type / Scope**: Frontend dependency manifest
*   **Proposed Changes**: Add pinned CodeMirror 6 packages (`@codemirror/state`, `@codemirror/view`, `@codemirror/language`, `@codemirror/lang-yaml`, `@codemirror/commands`, `@lezer/highlight`) with single-version `@codemirror/state` resolution.

##### 35. `web/src/components/YamlCodeEditor.tsx` (Create)
*   **Type / Scope**: Frontend shared YAML editor component
*   **Proposed Changes**: Lazy-load CodeMirror 6 YAML mode via dynamic `import()` behind one reusable component supporting `readOnly`, `jumpToLine?: { line: number; seq: number } | null`, `errorLine?: number | null`, `ariaLabel`, `Escape` stop-propagation, `Ctrl/Cmd+S`, WCAG 2.1 AA syntax colors (`>= 4.5:1` contrast against `DESIGN.md` `#181715`), and a `<textarea>`/`<pre>` fallback when `"happyDOM" in window` (mounting CodeMirror 6 only when `typeof window !== "undefined" && !("happyDOM" in window)`).

##### 36. `web/src/components/glossaryParser.ts`, `web/src/components/GlossaryVisualCards.tsx` & `web/src/components/GlossaryVisualView.tsx` (Create)
*   **Type / Scope**: Frontend CST glossary parser and visual cards
*   **Proposed Changes**: Parse glossary YAML via `yaml` (`^2.9.1`) `parseDocument(..., { keepSourceTokens: true, lineCounter })` (debounced `>= 250 ms`, Last-Known-Good error retention, `512 KiB` manual-sync threshold); render `Entity` / `Event` / `Party Role` / `Agreement` cards grouping `Identifiers`, `Attributes`, `Codes`, and `Relationships` plus an `Unassigned Terms` card, click-to-jump line navigation, Wave N+1 **Add Term / Add Alias / Add Allowed Values** patch cards plus merged preview toggle, and `< 1024px` vertical stack with `Visual | YAML` jump pill.

##### 37. `web/src/components/LiveDiscoveryProgressPanel.tsx` (Create)
*   **Type / Scope**: Frontend Stage 2 live progress panel
*   **Proposed Changes**: Collapsible panel below `MilestoneNarratorBar` (expanded while `RUNNING`, collapsed by default when paused or completed) reading `RunSlice.discoveryProgress` (`runId`, `activePhase`, `itemKind`, `itemLabel`, `completed`, `total`, `extractedTermsCount`, `stagedConceptsCount`, `recentItems` capped at `200` + `overflowCount`) to render mode-aware stepper, active target (`k/N`), and newly discovered terms/concepts.

##### 38. `web/src/components/ontologyEvidenceHelpers.ts` (Create), `web/src/components/ConnectedConceptsPanel.tsx` (Create), `web/src/components/ExtractedEvidenceTree.tsx` (Create), `web/src/components/ExtractedEvidenceTab.tsx` (Modify), & `web/src/components/AskFiboDrawer.tsx` (Modify)
*   **Type / Scope**: Frontend Stage 2 hierarchical provenance inbox, operation summaries, grounding tags, and concept connections (`D16`)
*   **Proposed Changes**: Filter out `PROMOTED` and `DISMISSED` candidates; replace local React `acceptedUris`/`dismissedUris` state with Zustand `ontologyState.{committed,dismissed}ProposalIds`; lazy-fetch `getOntologyConceptDetail(projectId, concept_uri)` on node expansion (caching by URI per `visibilityRefreshTick`); render an expandable `Concept -> Attributes` tree displaying matched bindings, parameterized 36-op **Proposed Extraction Operations** pills with `title` tooltips (`ontologyEvidenceHelpers.ts`), plain-English **Grounding Metadata** tags with explanatory tooltips (shared with `AskFiboDrawer.tsx`), individual concept **Attributes** and **Connected Concepts** (`ConnectedConceptsPanel.tsx`), verbatim quoted passages (`EvidencePreviewPane`, omitted when structured-only), and an inline Steward description editor visually distinct from original source evidence (deduplicating auto-prepended `staged_ops` against `pendingOps` by canonical JSON equality).

##### 39. `web/src/components/ConceptAttributeInspector.tsx` (Create), `web/src/components/OntologyExplorerTab.tsx`, & `web/src/pages/BusinessConceptsPage.tsx` (Modify)
*   **Type / Scope**: Frontend Stage 2 explorer authoring, attribute/connection inspector, and inline Focused Concept Graph (`D16`)
*   **Proposed Changes**: Extract the attribute list and description editor into `ConceptAttributeInspector.tsx` (`D16`), rendering `<ConnectedConceptsPanel>` below the attributes table in `mode="overview"` with clickable concept navigation via `OntologyExplorerTab.tsx`; update `OntologyExplorerTab.tsx` to query `layer="all"` by default with explicit status badges (`Committed`, `Staged`, `Committed + Staged`, `Unsaved Edit`, `Queued Accept`, `Queued Dismiss`), embed `Focused Concept Graph` (`FocusedConceptGraphPanel` from `ConnectedConceptsPanel.tsx`) as a 5th tab inside the Concept Detail Inspector (`Overview`, `Bindings & Citations`, `Focused Concept Graph`, `YAML Slice`, `Edit`) while consolidating `BusinessConceptsPage.tsx` to 3 top-level Stage 2 tabs (`Ontology Explorer`, `Extracted Evidence`, `Draft Glossary & Holds`) with `?tab=graph` deep-linking directly to the inspector's graph tab, auto-prepend `staged_ops` deduplicated against `pendingOps` by canonical JSON equality on staged-only concept/attribute description edits, and replace the `YAML Slice` `<pre>` block with `<YamlCodeEditor readOnly>`.

##### 40. `web/src/components/ontologyYamlHelpers.ts` (Create), `web/src/components/Step4HoldPanels.tsx`, & `web/src/components/YamlCstEditor.tsx` (Modify)
*   **Type / Scope**: Frontend glossary split view and Full Ontology YAML Editor (`D16`)
*   **Proposed Changes**: Mount side-by-side `<YamlCodeEditor>` + `<GlossaryVisualView>` in `DraftGlossaryPanel` (`Step4HoldPanels.tsx`) for both `draftYaml` and the read-only `glossary?.active_yaml` viewer branch; extract `applyOntologyPreviewOp` (`UpdateAttributeMetadata.description` handling) and conflict-rebase helpers from `YamlCstEditor.tsx` into `ontologyYamlHelpers.ts` (`D16`), filter `"DISMISSED"` out of `pendingStagedCandidateIds`, and swap `<YamlCodeEditor>` into `YamlCstEditor.tsx`.

##### 41. `web/src/api/visibilityClient.ts`, `web/src/store/runActions.ts`, `web/src/store/visibilitySlice.ts`, `web/src/store/visibilitySelectors.ts`, & `web/src/styles/tokens.css` (Modify)
*   **Type / Scope**: Frontend Phase 2 SSE progress store, `layer="all"` client query, and styles
*   **Proposed Changes**: Widen `listOntologyConcepts` `layer` parameter typing to `"committed" | "staged" | "all"` in `visibilityClient.ts`; add `RunSlice.discoveryProgress` (reset on `runId` change, capped at `200` `recentItems` + `overflowCount`), exclude telemetry-only `STAGE_UPDATE` frames matching `ev.event_type === "STAGE_UPDATE" && "item_kind" in ev.payload && !("status" in ev.payload)` from `milestoneEvents` inside `visibilitySelectors.ts:mergeMilestoneEvents`, call `api.getRun()` only when `payload.phase !== prevPhase` or on `HOLD_CHECKPOINTED` / `COMPLETED` / `FAILED` / `UNCERTIFIED_DRAFT`, trigger `refreshGlossary(pid)` + `bumpVisibilityRefresh()` inside `onReconciledState` when `step === "step4"` transitions to `HOLD_CHECKPOINTED` / `COMPLETED`, and trailing-debounce `visibilityRefreshTick` at `1200 ms` when `payload.refresh_explorer === true` in `runActions.ts` + `visibilitySlice.ts`; add `< 1024px` glossary stack / `Visual | YAML` toggle styles and CodeMirror 6 `#181715` WCAG 2.1 AA theme tokens in `tokens.css`.

---

#### Derived Contracts, Documentation & Test Files

##### 42. Derived Contract, Baseline & Static Assets (Regenerate)
*   **Type / Scope**: Generated v2 JSON schemas, baseline digests, golden bundle, OpenAPI TS types, CLI docs, and built UI bundle
*   **Proposed Changes**:
    *   `schemas/v2/{cli-spec,error-codes,openapi,project-bundle-v2.schema,vault-schema-ir-v2.schema}.json` via `uv run python -m opendv.cli.export_contracts` (`D1`, `D3`).
    *   `schemas/v2/baseline-digests.json` (`starter_packs` SHA-256 digests) refreshed via `opendv.sources.starter_packs.compute_starter_pack_sha256()` (matching `scripts/vendor_fibo.py`), and `tests/golden_v2/am_core_bundle.core.opendv.zip` rebuilt via `tests/parity/_v2_parity_helpers.py:build_v2_golden_bundle(GOLDEN_BUNDLE_PATH)`.
    *   `docs/16-cli-reference.md` via `uv run python scripts/generate_cli_reference.py`.
    *   `web/src/api/types.generated.ts` via `bun run --cwd web codegen`.
    *   `src/opendv/api/static/` via `bun run --cwd web build`.

##### 43. Backend Unit & Integration Tests (Create / Modify)
*   **Type / Scope**: Layer 1–5 Python unit, contract, and integration test suites
*   **Proposed Changes**:
    *   `tests/models/test_stage2_contracts.py` (Create): Verify `ColumnExclusionSpec`, `ConceptAttribute.description` (`max_length=512`), `ConceptTableBinding.attribute_name`, `OntologyEnumeration.source_table_bindings`, `DiscoveryProgressPayload`, and `ColumnAccountabilityResp` (`extra="forbid"`).
    *   `tests/verifier/test_ontology_accountability.py` (Create): Verify all four column states (`MAPPED`, `CONFIRMED_EXCLUSION`, `SUGGESTED_EXCLUSION`, `UNMAPPED`), `AP-12` enumeration bindings, Link `link_attributes`, doc-only vacuous pass, `ONT-AP-002` key-only scoping, and Stage 3 `column_triage` exclusion handoff (`>= 15`-character rationales).
    *   `tests/grounding/test_table_binding_and_composite_pk.py` (Create): Verify full-column `attribute_name` bindings, `pk_ord` ordering, conservative composite key-authority tier (`D4`), PII-in-PK `AP-09` hold question, `< 2`-slot junction hold vs self-referencing `hal_*`, `triage_phase_a_tables` exhaustiveness, and `normalize_step4_raw_ops` composite expansion.
    *   `tests/service/test_stage2_progress_and_glossary_resume.py` (Create): Verify `DiscoveryProgressPayload` PII redaction and byte/frame quotas, `AgentHarnessReranker` sink forwarding, checkpoint turn/token persistence, Genesis `v0.0.0` `base_revision_id="genesis"` validate/commit, Wave N+1 `get_ontology_glossary` + edited `draft_merged_preview_yaml` `approve_patch`, `layer="all"` staged aggregation, `STAGED_CANDIDATE` `DISMISSED` retirement, and `ConceptAttribute.description` Wave N+1 recall.
    *   `tests/sources/test_fibo_and_starter_packs.py`, `tests/api/test_loopback_http_and_sse.py`, `tests/cli/test_visibility_cli_parity.py`, & `tests/cli/test_model_cli_and_governance.py` (Modify): Align starter-pack baselines (`D1`), update partial-commit test fixtures to satisfy column accountability, and verify `GET /api/v1/projects/{project_id}/ontology/accountability`, `--layer all`, `--exclude-column <table_id>.<col_name>=<rationale>`, and `opendv ontology commit --confirm-suggested-exclusions`.

##### 44. Frontend Unit & Playwright E2E Tests (Create / Modify)
*   **Type / Scope**: React Workbench unit specs and Playwright UI journeys
*   **Proposed Changes**:
    *   `web/tests/stage2_glossary_and_holds.test.ts` (Create): Verify `HoldActionBanner`, `glossary_approval` `HoldQuestionCard` suppression, `resumed_run_id` SSE handoff, Genesis `v0.0.0` commit, Wave N+1 edited/unedited `approve_patch`, `glossaryParser` CST line-mapping and Last-Known-Good fallback, `<YamlCodeEditor>` `HappyDOM` guard, and Stage 1 `409` banner.
    *   `web/tests/stage2_explorer_evidence_accountability.test.ts` (Create): Verify `layer="all"` status badges, auto-prepend on staged description edits, `ExtractedEvidenceTree` `Concept -> Attributes` click inspection, Zustand-synced accept/dismiss state, and `ColumnAccountabilityPanel` confirmation gate.
    *   `web/tests/visibility_and_redesign.test.ts`, `web/tests/yaml_cst.test.ts`, `web/tests/store.test.ts`, & `web/e2e/uat_89.pw.ts` (Modify): Update partial-commit test fixtures, swap `<YamlCodeEditor>` selectors, and add Playwright assertions for CUJ 1–4 across `1440×920`, `1024×768`, and `390×844` viewports.

---

### Verification Plan

Run every check below from `open-dv/worktrees/stage-two-business-concepts/` after Phase 1, after Phase 2, and after rebasing onto `main` once `fix/ontology-data-vault-bugs` merges:

*   **Contracts, Error Catalog & CLI Docs:**
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast`
    *   `uv run opendv --help` and `uv run opendv --json doctor`
*   **Architecture, `D16` Token Budget (`< 5,000`), Clone & Doc-Sync Guards:**
    *   `uv run pytest tests/architecture/ tests/docs/ tests/parity/test_public_datasets_manifest.py -v`
*   **Python Unit & Integration Suites:**
    *   `uv run pytest tests/models/ tests/grounding/ tests/sources/ tests/verifier/ tests/storage/ tests/service/ tests/api/ tests/cli/ tests/parity/ -m "not live_provider" -v`
*   **Python Lint, Strict Typecheck & Semgrep Security Scan:**
    *   `uv run ruff check src tests scripts`
    *   `uv run mypy src`
    *   `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/`
*   **Web Workbench (`web/`) Codegen, Typecheck, Lint, Build, Unit & Playwright E2E:**
    *   `bun run --cwd web codegen`
    *   `bun run --cwd web typecheck`
    *   `bun run --cwd web lint`
    *   `bun run --cwd web build`
    *   `bun run --cwd web test`
    *   `bun run --cwd web test:e2e` (CUJ 1–4 across `1440×920`, `1024×768`, and `390×844`, plus WCAG 2.1 AA contrast checks)

--------------------------------------------------------------------------------

*Drafted with EGM*
