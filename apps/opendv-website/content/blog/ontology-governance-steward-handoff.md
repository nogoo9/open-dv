# Part 4: Overlay Precedence, Contradiction Checks, Steward Control, and Stage-3 Handoff

In Parts 1–3, we learned how to classify [Concepts, Attributes, Enumerations, and Role Links](/blog/ontology-concepts-attributes-enums/), how to profile [structured tables with salted key containment](/blog/ontology-from-structured-tables/), and how [structured-anchored `"document_scan"`](/blog/ontology-enriching-unstructured-docs/) pulls bounded, Gate `V4`-verified spans from custody PDFs and informal clinical notes.

Now the pieces converge at the commit boundary. What happens when a policy PDF claims `mrn` is an enterprise global identifier while `enc_hdr` reveals site-local duplicates? What prevents an over-eager model from flipping `is_pii=True` back to `False` on an email column, or from silently dropping 12 "miscellaneous" columns before Stage 3 (`Vault Model & Proof`) begins? This final part walks through Open-DV `v2.1.0`'s governance layer—from overlay resolution and deterministic contradiction staging down to `_compact_ont()` handoff and Wave-2 evolution.

![Overlay Precedence, Checks 1-5 Contradictions, Steward Control Tiers, CAS Commit, and Stage-3 _compact_ont Handoff](/images/blog/ontology-governance-steward-handoff/governance-contradictions-handoff.svg "Part 4: OverlayKnowledgeSource, Checks 1-5 contradictions, --steward-control gating, CAS 36-op OntologyDelta commits, and _compact_ont().")

## 1. `OverlayKnowledgeSource` Precedence & Receipt Quarantine

Whenever multiple vocabulary sources exist inside the same workspace, Open-DV resolves definitions through **`OverlayKnowledgeSource`** (`src/opendv/grounding/`), strictly in three-layer precedence order:

1. **Pinned Wave Overlay (`core.project_glossary` / Wave Pins):** Highest authority. Decisions confirmed by stewards in prior waves (`v1.0.0`) override generic dictionary terms so deployed Hubs never drift on Day 2.
2. **Custom Enterprise Glossary (`glossary` mode YAML/XLSX):** Organization-specific terminology (`<= 8 MiB` local / `<= 2 MiB` HTTP) vetted before project discovery.
3. **Bundled Reference Pack (`FIBO Pack v2`):** Offline baseline (`2,240` financial classes) grounding standard financial terms when no local override exists.

To keep unverified drafts from impersonating certified evidence, `GroundingReceipt` enforces two **quarantine states**:
- **`origin_kind="draft_glossary"`:** Unapproved Phase-A bootstraps (`arbitrary` cold start during `HOLD_CHECKPOINTED`) produce **`0`** `server_verified` receipts until a human explicitly approves the pinned revision.
- **`provenance="imported_unverified"`:** When a teammate imports a `.opendv.zip` bundle, historical glossary pins remain marked unverified until confirmed via `opendv ontology glossary --project <id> --action confirm --expected-sha256 <sha>`.

## 2. Deterministic Contradictions (Checks 1–5) & `--steward-control`

Policy documents and physical database tables regularly disagree. Rather than silently letting the LLM pick whichever source happened to appear later in context, Stage 2 and Mode-1 `opendv ontology project` run **5 Deterministic Contradiction Checks** across every `EnrichmentDeltaBatch`:

| Check # | Code & Name | Real Example (`SEC 13F` / `Healthcare EHR`) | Steward Outcome |
| :---: | :--- | :--- | :--- |
| **Check 1** | `PROSE_SCHEMA_CONTRADICTION` | Note states *"All encounters require integer discharge timestamps"*, while profiled `enc_hdr` shows nullable ISO strings with `38%` `NULL`. | Staged as a plain-English contradiction card with exact PDF/note span. |
| **Check 2** | `MISSING_ENTITY_CONCEPT` | Custody PDF defines `StewardshipEngagementCase` (`ENG-YYYY-NNNN`), absent from all attached Wave-1 CSV tables. | Stages a planned document-observed Concept instead of crashing Stage 3. |
| **Check 3** | `AMBIGUOUS_BOUNDARY` | Prose mentions `custodian_id` across both `Portfolio` and `Order` clusters with competing anchor candidates. | Staged for steward boundary choice (`HOLD_CHECKPOINTED`). |
| **Check 4** | `KEY_AUTHORITY_CONFLICT` | Policy PDF mandates global `ISO 17442` LEI, whereas Wave-1 CSVs carry local integer `cik` with zero global overlap. | Surfaces Key Tier resolution (`TIER_1_GLOBAL_STANDARD` vs. `TIER_3_LOCAL_SCOPED`). |
| **Check 5** | `PII_DISMISSAL` *(Non-Waivable)* | Physical profiler tagged `stewardship_officer_email` or `pat_mstr.ssn` as PII, while agent prose claims *"internal test identifier, not sensitive"*. | **Hard-blocked in ALL modes** (`--steward-control structural\|all\|off`): agent `is_pii=False` downgrades never apply. |

To match workflow speed with governance rigor, `--steward-control` classifies every verified delta into two risk tiers:
- **`LOW_DESCRIPTIVE`** (synonyms, attribute descriptions, enum labels, verified `source_citations`): enrich documentation without changing keys or Vault structure, so they apply smoothly without noisy interruption.
- **`HIGH_STRUCTURAL`** (new Concepts from wide-table splits, new relationships, key authority upgrades, new enumerations, `is_pii=True`): governed cleanly by `--steward-control structural` (default: single-pass completion with structural + Checks 1–4 items staged for review), `all` (strict checkpoint before commit), or `off` (auto-apply non-conflicting structural deltas while still keeping Check 5 `PII_DISMISSAL` and Gate `V4` hard-blocked). Meanwhile on Wave `N+1`, upgrading an existing non-PII column to `is_pii=True` cleanly surfaces as a Steward advisory so crypto-shredding migrations stay deliberate.

## 3. 100% Column Accountability, 36 `_AOps` & Compare-And-Swap Commits

Before Stage 2 allows a user to commit `GraphAOntology` (in the visual glossary + CodeMirror YAML workbench at `/projects/:id/concepts`):

1. **100% Column Accountability Gate:** Every source column discovered in Stage 1 must be accounted for explicitly—either bound to a Concept/Relationship/Enumeration via `ConceptTableBinding` or documented inside `GraphAOntology.column_exclusions` as a `ColumnExclusionSpec` (`technical_surrogate`, `system_audit_metadata`, or `user_excluded`, requiring human confirmation and a >= 15-character rationale). Silent column drops fail commit cleanly (`ONT_EVO_CONTRACT_VIOLATION`).
2. **36 Typed `OntologyDelta` Operations & CAS Hashing:** Agents never rewrite `ontology.yaml` arbitrarily. Every mutation passes through 36 typed PascalCase operations (`16` `AGENT_ADDITIVE_OPS`, `1` `AGENT_CONDITIONAL_ADDITIVE_OPS`, `19` `HUMAN_ONLY_OPS`, and `1` `SERVER_ONLY_OPS`), verified against an optimistic Compare-And-Swap hash (`base_sha256` over RFC 8785 canonical JSON) so concurrent edits never clobber one another (`409 REVISION_CONFLICT`).

Below is Open-DV's full Stage-2 flow from structured tables and `"document_scan"` through clarification holds to verified `Graph A` (explore the interactive 3-view stepper on the [homepage](/#how-it-works)):

[diagram:ontology-grounding]

## 4. Compact Handoff (`_compact_ont()`) to Stage 3 & Wave-2 Evolution

Once committed, Stage 2 hands `Graph A` off to Stage 3 (`@ship-vault` + 3-Loop CEGAR + `:memory:` DuckDB prover). Crucially, it does **not** dump megabytes of quoted PDF policy prose into Stage 3's synthesis prompt:

- **`_compact_ont()` (`src/opendv/modeling/_prompt_helpers.py`):** Deterministically strips bulky document citation quote strings and internal audit trails from `GraphAOntology` while preserving every **concept name**, **key authority tier & `bkcc_default`**, **business keys**, **`is_pii` governance flags**, **relationships (`target_link`)**, **enumerations (`target_reference_table`)**, and **column exclusions**. Stage 3 keeps the full structural intent at a fraction of the token budget.
- **Wave-2 Evolution (`EvolutionLockSpec` & `ONT-EVO-001..005`):** When Wave 1 seals in Stage 4 and new Wave-2 feeds arrive (`wave2_eu_custody_lei_and_drift.parquet` adding `lei_code`, or HL7 v3 outpatient lab feeds arriving in Healthcare EHR), Stage 2 runs in `incremental_new` mode—reusing `EvolutionLockSpec` pins so existing Hubs never mutate incompatibly (`sat_*_ext_*` and `sal_*` handle additive growth).

Watch our Stage-2 holds and clarification workflow live in this walkthrough (click to load YouTube):

[youtube:tut-02-ontology-holds]

## 5. Under the Hood in Open-DV `v2.1.0`

Every governance invariant in this closing part has a canonical entry in the [Open-DV Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/#8-the-36-ontologydelta-operations-and-stage-3-handoff):

- **Deterministic Contradictions (Checks 1–5) & `--steward-control`:** Full breakdown of `LOW_DESCRIPTIVE` vs. `HIGH_STRUCTURAL`, `PII_DISMISSAL`, and Steward Hold behavior — see [Deterministic Contradictions (Checks 1 to 5)](/blog/ontology-lifecycle-glossary/#deterministic-contradictions-checks-1-to-5) and [Steward Control Tiers (`--steward-control`) and Risk Classification](/blog/ontology-lifecycle-glossary/#steward-control-tiers-steward-control-and-risk-classification).
- **Column Exclusions (`ColumnExclusionSpec`) & Root Fields (`GraphAOntology`):** Schema rules for the 100% accountability gate — see [ColumnExclusionSpec Fields](/blog/ontology-lifecycle-glossary/#columnexclusionspec-fields) and [GraphAOntology Root Fields](/blog/ontology-lifecycle-glossary/#graphaontology-root-fields).
- **The 36 `OntologyDelta` Operations & `_compact_ont()` Handoff:** Authoring vs. human vs. server permissions and Stage-3 serialization — see [Operation Families](/blog/ontology-lifecycle-glossary/#operation-families-agentadditiveops-humanonlyops-serveronlyops) and [Stage-3 Modeling Handoff (`_compact_ont()`)](/blog/ontology-lifecycle-glossary/#stage-3-modeling-handoff-compactont).

With `Graph A` verified and committed, follow your model downstream into physical Data Vault 2.0 synthesis in [Agentic Data Vault 2.0 Modeling (Part 1): Context, Holds, and Declarative Synthesis](/blog/agentic-modeling-context-and-synthesis/) and review the structural invariants checked during Stage 3 in [Data Vault 2.0 Modeling Anti-Patterns](/blog/data-vault-modeling-antipatterns/).
