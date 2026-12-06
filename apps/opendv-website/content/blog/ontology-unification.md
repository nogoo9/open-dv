# Unifying Structured and Unstructured Data into One Shared Ontology

Discovering tabular concepts in isolation from policy documents recreates organizational silos inside the semantic layer. A holding table reports `cusip`, `custodian_id`, and `haircut_bps`, while an institutional custody PDF defines tier-1 Legal Entity Identifier (`LEI`) authority rules, intraday collateral haircut schedules (`IntradayMarginHaircutSchedule`), and stewardship escalation cases (`StewardshipEngagementCase`) that do not exist in any database table yet.

In `open-dv` V2, Step 4 brings Module 1A (tabular schemas) and Module 1B (documents and inline notes) onto one deterministic coordination plane—ensuring `GraphAOntology` merges cross-modal attributes onto shared concepts (`SCEN-05`), surfaces genuine document-only rules (`SCEN-04`), and preserves locked `Wave 1` business keys when new data arrives (`SCEN-09`).

## Step-4 Broker Ordering and Mixed-Run Deduplication

All four supported agent harnesses—`agy --sandbox`, `claude-cli`, Claude SDK, and Gemini SDK—connect through the same Step-4 Model Context Protocol (`MCP`) broker (`JobMcpBroker` in `src/opendv/service/mcp_broker.py`). Regardless of harness, Step 4 executes in a strict staged sequence inside `DiscoveryRunHelper`:

1. **Tabular Grounding First (`ground_columns`):** Structured SQLite, DuckDB, Parquet, CSV, and Databricks Unity Catalog tables are inspected via isolated `dispatch_scout` sub-agents and grounded first via Module 1A (`ground_columns`) to stage candidate Hubs, Links, attributes, and enumerations.
2. **In-Run Hydration (`OverlayKnowledgeSource`):** Before document grounding runs, Layer 4 builds an `OverlayKnowledgeSource` combining committed `GraphAOntology` revisions, steward `PINNED` concept memory, uncommitted in-run `staged_candidate` tabular deltas, and the base `CompositeKnowledgeSource[Glossary, FIBO]` pack.
3. **Document Grounding Second (`ground_documents`):** Module 1B scores headings, definition clauses, and embedded tables against the hydrated overlay—so policy references to `Issuer` or `ComplianceBreachAlert` enrich the already-staged Hub instead of minting duplicate `AP-11` Hubs.

![Step-4 Unification architecture showing Module 1A tabular grounding and Module 1B document grounding converging through OverlayKnowledgeSource, Step-5 receipts, and Day-2 multi-wave evolution](/images/blog/ontology-unification/step4-unification-overlay.svg "OverlayKnowledgeSource stacks committed concepts, PINNED memory, in-run staged candidates, and Glossary/FIBO packs before Step-5 OCC receipt verification.")

## Three-Layer Precedence Inside `OverlayKnowledgeSource`

`OverlayKnowledgeSource` (`src/opendv/grounding/kernel/overlay.py`) resolves competing vocabulary definitions through strict downward precedence while keeping base packs domain-neutral:

| Layer | Precedence | Behavior During Step 4 |
| :--- | :--- | :--- |
| **1. Project & Steward State** | Highest | Supplies committed Hubs, attributes, relationships, `PINNED` URIs, and filters out `MUTED` entries |
| **2. In-Run Staged Tabular Candidates** | Middle | Exposes Hubs/Links staged earlier in the current Step-4 run (even under `full_rebuild`) |
| **3. Base Pack (`Composite[Glossary, FIBO]`)** | Baseline | Scores columns/mentions against `PinnedGlossaryRevision` and FIBO Pack v2 (`2,240` classes) |

Two guardrails keep this overlay non-destructive. First, `AddSynonym` and `reconcile_yaml_ontology` preserve verified `grounding_receipt_id` bindings instead of wiping them with `0.0000` FIBO scores. Second, `SetDescription` permits coordinator enrichment only over empty or auto-generated placeholder text while locking steward-authored descriptions against overwrite.

## Interactive Step-4 Decision & Evolution Lanes

Trace how a single run moves concepts across exact standard matches (`SCEN-01`), nuanced close matches (`SCEN-02`), empirical structured concepts (`SCEN-03`), `1x` document rules (`SCEN-04`), hybrid merges (`SCEN-05`), clarification holds (`SCEN-06`), PII satellite splits (`SCEN-08`), and additive waves (`SCEN-09`):

[diagram:ontology-grounding]

## Receipts, Conflict Resolution, and the 9-Scenario Matrix

Every `ExternalMapping` claiming compliance with a standard pack or pinned glossary must resolve to a server-minted `GroundingReceipt` persisted in `project.sqlite` (and exported cleanly in `.opendv.zip`). Each receipt records the owning child source's `reference_pack_id`, `reference_pack_sha256`, confidence interval, and source target (`column`, `table_anchor`, `document_concept`, or `document_table`):

- **`SCEN-04` (`1x` Document Admission):** A regulatory or policy entity appearing once in an approved heading or definition (`MacroRegimeSignal`, `StewardshipEngagementCase`) is admitted cleanly with `table_bindings = []` and non-PII `DocumentCitationRef` spans (`char_start`, `char_end`, `canonical_text_sha256`).
- **`SCEN-05` (Cross-Modal Merging & Key Authority):** Policy tiering (`Tier-1 LEI > Tier-2 CUSIP/CIK > Tier-3 Local`) and attributes discovered in documents attach onto matching tabular Hubs alongside SQL-backed columns in a single unified concept.
- **`SCEN-06` & `SCEN-07` (Quarantine & Clarification):** Overloaded terms pause via `ask_domain_clarification` (stopping the turn immediately so `HOLD_CHECKPOINTED` blocks speculative writes). Under `.opendv.zip` bundle import (`SCEN-07`), foreign receipts arrive marked `provenance = "imported_unverified"` and require explicit steward confirmation (`opendv ontology glossary --action confirm`) before minting local receipts.

Watch the Stage 2 tutorial below to see clarification holds and cross-modal concept grounding inside the Workbench UI:

[youtube:tut-02-ontology-holds]

## Feeding Step-6 CEGAR Synthesis and Multi-Wave Evolution

Once Step 5 commits `GraphAOntology` under optimistic concurrency control (`36` typed `OntologyDelta` ops split across `19` human-only and `17` agent-safe operations), Step 6 takes over without touching locked ontology decisions:

- **Zero Mutating `ALTER` Rewrites (`SCEN-09`):** `EvolutionLockSpec` freezes `Wave 1` Hub business keys and existing Links at commit time. When `Wave 2` introduces new ESG metrics Parquet files or updated custody policies, additive concepts and nullable satellite attributes emit `MINOR` extensions (`EXT` satellites and `sal_*` Same-As Links across alternate business keys), while any delta attempting to drop or break a deployed Hub/Link is rejected (`422 ONT_EVO_CONTRACT_VIOLATION`).
- **Proof-Carrying `V1`–`V8` Verification:** Step 6 `@ship-vault` and deterministic critics verify structural completeness (`V1`–`V3`), Gate `V4` verbatim raw-page citation parity with zero `<MASKED_PII>` leaks, PII satellite splitting (`sat_*_pii`, `SCEN-08`), and DuckDB sample compilation (`V7`) before Step 7 emits targets for Postgres, DuckDB, Snowflake, BigQuery, Databricks, and dbt.

Read the complete 7-step architecture specification in the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/), or explore all [7 narrated Workbench tutorials](/tutorials/).
