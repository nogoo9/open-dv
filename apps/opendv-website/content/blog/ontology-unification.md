# Unifying Structured and Unstructured Data into One Shared Ontology

Discovering tabular concepts in isolation from policy documents recreates organizational silos inside the semantic layer. A holding table reports `cusip`, `custodian_id`, and `haircut_bps`, while an institutional custody PDF defines tier-1 Legal Entity Identifier (`LEI`) authority rules, intraday collateral haircut schedules (`IntradayMarginHaircutSchedule`), and stewardship escalation cases (`StewardshipEngagementCase`) that do not exist in any database table yet.

In `open-dv` V2, Step 4 and Mode-1 stateless pipelines bring Module 1A (tabular schemas) and Module 1B + structured-anchored enrichment (documents and inline notes) onto one deterministic coordination plane—ensuring `GraphAOntology` enriches cryptic columns (`ConceptAttribute` descriptions, `synonyms`, and `source_citations`), reveals hidden cross-table relationships (`SCEN-05`), resolves competing Tier-1 business keys, surfaces genuine document-only rules (`SCEN-04`), and preserves locked `Wave 1` business keys when new data arrives (`SCEN-09`).

## Step-4 Broker Ordering and Mixed-Run Deduplication

All four supported agent harnesses—`agy --sandbox`, `claude-cli`, Claude SDK, and Gemini SDK—connect through the same Step-4 Model Context Protocol (`MCP`) broker (`JobMcpBroker` in `src/opendv/service/mcp_broker.py`). Regardless of harness (or via `Mode 1` zero-LLM commands `opendv ontology ground --profile ... --doc ...` + `opendv ontology project --enrichment-deltas ...`), Step 4 executes in a strict staged sequence inside `DiscoveryRunHelper`:

1. **Tabular Grounding First (`ground_columns`):** Structured SQLite, DuckDB, Parquet, CSV, and Databricks Unity Catalog tables are inspected via isolated `dispatch_scout` sub-agents and grounded first via Module 1A (`ground_columns`) to stage candidate Hubs, Links, attributes, and enumerations—capturing structural blind spots (wide tables `>= 10` cols, FK-less tables, competing BKs, coded columns).
2. **In-Run Hydration (`OverlayKnowledgeSource`):** Before document grounding runs, Layer 4 builds an `OverlayKnowledgeSource` combining committed `GraphAOntology` revisions, steward `PINNED` concept memory, uncommitted in-run `staged_candidate` tabular deltas, and the base `CompositeKnowledgeSource[Glossary, FIBO]` pack.
3. **Structured-Anchored Document Enrichment (`ground_documents`):** Passing `cluster_id` or `table_ids`, `ground_documents` (`<= 64 KB` payload cap) returns both deterministic Module 1B mention/table matches (`SCEN-04`) and a `<= 48 KiB` `StructuredEnrichmentPacket` of PII-safe blocks matched against the cluster's structured inventory and safe enum literals—enriching staged Hubs/attributes (`UpdateAttributeMetadata`, `AddSourceCitation`, hidden `AddRelationship`, `AddEnumeration`) instead of minting duplicate `AP-11` Hubs. `@page-range-scout` stays reserved only for ambiguous visual/OCR scans.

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
- **`SCEN-05` (Cross-Modal Enrichment & Wide-Table Splits):** Policy tiering (`Tier-1 ISIN > Tier-2 CUSIP`, `Tier-1 LEI > Tier-2 CIK`), attribute descriptions and `synonyms` (`hc_bps` -> haircut basis points, `c_int_tco2` -> financed carbon intensity), hidden relationships across FK-less tables, reference code enumerations (`OntologyEnumeration` -> Zone Z0 `ref_*`), and wide-table Hub splits enrich the unified `GraphAOntology` without weakening `HUMAN_ONLY_OPS`.
- **`--steward-control structural|all|off` & `SCEN-06`/`07` Holds:** Default `structural` runs Step 4 in a single pass and partitions Step-5 deltas into `LOW_DESCRIPTIVE` vs. `HIGH_STRUCTURAL` review queues; `all` triggers `HOLD_CHECKPOINTED` mid-run on high-risk structural changes; `off` auto-applies verified non-conflicting deltas (while agent `is_pii=False` downgrades remain hard-blocked in every mode). Overloaded terms pause via `ask_domain_clarification`, and `.opendv.zip` imports (`SCEN-07`) retain `provenance = "imported_unverified"` until confirmed (`opendv ontology glossary --action confirm`).

Watch the Stage 2 tutorial below to see clarification holds and cross-modal concept grounding inside the Workbench UI:

[youtube:tut-02-ontology-holds]

## Feeding Step-6 CEGAR Synthesis and Multi-Wave Evolution

Once Step 5 commits `GraphAOntology` under optimistic concurrency control (`36` typed `OntologyDelta` ops split across `HUMAN_ONLY_OPS` and `AGENT_SAFE_OPS`), Step 6 takes over via a compact, **citation-stripped `_compact_ont()` projection** (`src/opendv/modeling/_prompt_helpers.py`):

- **Compact, Cluster-Scoped Stage-3 Handoff:** `_compact_ont()` strips bulky `source_citations` and `external_mappings` while keeping concept descriptions, `key_authority_patterns`, governance metadata, and modeling-significant attributes scoped to `cluster_tables` plus 1-hop neighbors—turning unstructured policy rules into Data Vault 2.0 Hub splits, Links, `ref_*` tables, and `sat_*_pii` satellites without blowing context budgets.
- **Zero Mutating `ALTER` Rewrites (`SCEN-09`):** `EvolutionLockSpec` freezes `Wave 1` Hub business keys and existing Links at commit time. When `Wave 2` introduces new ESG metrics or custody policies—including late `UpdateAttributeMetadata(is_pii=True)` advisories that route through Steward crosswalk review instead of crashing Gate `V5`—additive concepts and nullable satellite attributes emit `MINOR` extensions (`EXT` satellites and `sal_*` Same-As Links), while breaking mutations fail closed (`422 ONT_EVO_CONTRACT_VIOLATION`).
- **Proof-Carrying `V1`–`V8` Verification:** Step 6 `@ship-vault` and deterministic critics verify structural completeness (`V1`–`V3`), unified Gate `V4` verbatim raw-page citation parity with zero `<MASKED_PII>` leaks across concepts/attributes/relationships/enumerations, PII satellite splitting (`sat_*_pii`, `SCEN-08`), and DuckDB sample compilation (`V7`) before Step 7 emits targets for Postgres, DuckDB, Snowflake, BigQuery, Databricks, and dbt.

Read the complete 7-step architecture specification in the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/), or explore all [7 narrated Workbench tutorials](/tutorials/).
