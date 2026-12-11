# Generalize Unstructured Document Enrichment Across Domains & Casual Prose (GH Issue #269)

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-12-10
*   **Component Docs:** [`docs/components/grounding/README.md`](../components/grounding/README.md) · [`docs/components/parsing/README.md`](../components/parsing/README.md) · [`docs/16-cli-reference.md`](../16-cli-reference.md)

--------------------------------------------------------------------------------

## Overview

`open-dv` V2 compiles five-zone Data Vault 2.0 (`DV 2.0`) models from a committed business ontology (`GraphAOntology`) grounded in structured database schemas (`SourceProfile`) and uploaded unstructured documents (`.pdf`, `.docx`, `.md`, `.txt`). Release `2.1.0` introduced structured-anchored document retrieval (`_anchors.py` -> `_retriever.py` -> `_doc_enrichment.py`) and unified Gate `V4` citation verification, which work on formal financial schemas with structural blind spots (missing foreign keys, wide tables, competing business keys, multi-character code columns).

Outside that narrow financial case, unstructured enrichment breaks down on non-financial domains (healthcare, logistics, retail, SaaS), cryptic or convention-less legacy schemas (`enc_hdr`, `KUNNR`, `cdStat`, `col_04`), clean tables that lack structural blind spots, and casual human writing (informal wikis, meeting notes, Slack/Confluence dumps, noisy PDFs).

This design generalizes unstructured enrichment on a CPU-only laptop (`5–50` tables, `1–20` documents, up to `~300` pages) around one shared Layer-2a/Layer-4 PII-safe retrieval, metadata, and verification engine serving two product surfaces:

1. **Mode 2 (Opinionated Managed App — `opendv ontology construct` & Workbench Stage 2):**
   * Adds a dynamically gated, cached `"document_scan"` progress phase before Phase A (or before Phase B when Phase A is skipped) using a **Knowledge-First Precedence Ladder** (committed ontology -> Financial Industry Business Ontology (`FIBO`) / pinned glossary -> database catalog / sidecar descriptions -> LLM decode for residual cryptic tables only).
   * Forms soft table-to-document pools with a shared register of global cross-cutting policies surfaced in Stage 2 and Run Explorer, and feeds pooled excerpts into both Phase-A glossary drafting and Phase-B column enrichment.
   * Adds one bounded `browse_documents` MCP tool (plus atomic block-level digest parity for single-turn non-MCP Antigravity (`agy`) runs via `build_post_pin_projection_digest()` (`post_pin_digest`)), and stages casual-prose vs. schema contradictions deterministically as `HIGH_STRUCTURAL` Steward review items.
2. **Mode 1 (Stateless Composable External-Agent CLI — Zero Internal LLM):**
   * Retains Mode 1 as a local-only composable toolkit for external coding agents (Claude Code, Codex, Antigravity) by adding `opendv ontology docs sections|search|read` accepting `--doc` or cached Intermediate Representation (`--ir`) JSON from `opendv parse extract`.
   * Adds repeatable `--query-terms` on `opendv ontology ground`, defaults `include_catalog_comments=True` across Mode-1 profiling and Mode-2 source attachment, and enforces identical PII-scrubbed egress, Gate `V4` verification, and deterministic `ONT-AP-001..003` concept/attribute/enumeration checks.

### Domain & Lifecycle Map

| Term | Plain-English Meaning in `open-dv` V2 |
| :--- | :--- |
| **Mode 1 (Composable Stateless CLI)** | Local, zero-internal-LLM `opendv` commands used by external coding agents without `.opendv/` SQLite writes or Open-DV LLM keys. |
| **Mode 2 (Opinionated Managed App)** | Project-backed discovery (`opendv ontology construct` and Workbench Stage 2), orchestrating internal LLM phases, Steward holds, and Run Explorer telemetry. |
| **Workflow Vocabulary (Stages, Steps, Phases, Waves)** | Per [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md), `Stage 2` (Business Concepts) encompasses internal engine `Steps 4–5` (`Step-4` ontology discovery & `Step-5` Steward review/commit), while `Stage 3` encompasses `Step 6` (Vault Model & Gate `V6b`/`V7` verification). Inside `Step-4` / `Stage 2`, sub-phases run sequentially (`"document_scan"` -> `Phase A` -> `Phase B`). **Waves** (`Wave-1`, `Wave-2`) denote committed project iterations where locked Hubs/Links from earlier waves cannot break on later runs. |
| **`"document_scan"` Phase** | New Stage-2 progress phase (`DiscoveryProgressPayload.phase`) that resolves known table semantics deterministically, decodes only residual cryptic tables, digests PII-scrubbed document sections/windows, and builds soft table-to-document pools before Phase A / Phase B. |
| **Phase A (Glossary Bootstrap)** | Stage-2 sub-phase for non-financial projects that drafts a domain glossary from profiled schemas (enriched in this design with pooled document excerpts) and pauses for human approval (`HOLD_CHECKPOINTED`). |
| **Phase B (Grounding & Discovery)** | Stage-2 sub-phase that maps columns to the active knowledge source (`FIBO` or confirmed `PinnedGlossaryRevision`, rejecting unconfirmed `imported_unverified` glossaries) and stages document-backed enrichments for Step-5 Steward commit. |
| **Soft Table-to-Document Pool** | Ranked pairing of each table cluster with its relevant document sections/windows plus a shared register (`cross_cutting_blocks`) of global cross-cutting policies (PII rules, enterprise key hierarchies, shared code appendices) that are never excluded from any cluster. |
| **`Layer-2a` vs. `Layer 1..5` DAG** | `Layer 1`–`Layer 5` denote the strict downward import DAG (`src/opendv/{models -> grounding/verifier/project -> agents -> service -> cli/api}`). `Layer-2a` denotes specifically the pure unstructured retrieval & lexical kernel packages (`src/opendv/grounding/{unstructured,kernel,providers}/`). |
| **Gate `V4` (Citation Verification)** | Pure Layer-2 check verifying every quoted claim resolves to an exact canonical substring on an approved page with zero raw PII or `<MASKED_PII>` overlap. |
| **`DocumentBlockIndex`** | Single-pass Layer-2a index over intact `ParsedDocumentIR` structural blocks (`heading`, `paragraph`, `list`, `table`) supporting BM25 lexical search, identifier/acronym lookup, and structured code matching. |
| **Business Key (`BK`), `PkContainmentOverlap`, & `EvolutionLockSpec`** | A `BK` is the semantic natural identifier of a Concept/Hub. `PkContainmentOverlap` measures foreign-key-to-primary-key value inclusion across tables. `EvolutionLockSpec` seals committed `Wave-1` Hub BKs and Link endpoints against incompatible mutations in `Wave-2`. |
| **`DF-cleaned` & Sidecar Descriptions** | `DF-cleaned` means stripping high-document-frequency (`DF`) template boilerplate tokens from table/column comments before prompting/seeding. Sidecar descriptions come from user-supplied CSV/XLSX/Markdown data-dictionary files (`--sidecar`) rather than DB `COMMENT ON` metadata. |
| **`AP-12` & `ONT-AP-001..005` (`Gate V6b`)** | `AP-12` classifies reference/lookup tables (`ref_*`) whose bounded code sets belong in `OntologyEnumeration` rather than separate Hub Concepts. `ONT-AP-001..005` (`Gate V6b`) is the deterministic Stage-3 ontology anti-pattern verifier checking wide-table splits, lookup/attribute wrappers, keyless/fragile BKs, and PII isolation. |
| **Service Provider Interface (`SPI`)** | Internal Python abstract boundary (`grounding/spi.py`, `models/project_spi.py`) separating pluggable knowledge providers or runtime storage implementations from callers. |
| **`D16` Module Ceiling** | Repository architecture limit (`tests/architecture/`) keeping every active file in `src/opendv/` and `web/src/` under `5,000` `cl100k_base` tokens. |

## The Problem

Ten verified limitations and live bugs in `release/v2.1.0` prevent unstructured documents and schema metadata from reliably improving Data Vault 2.0 modeling across arbitrary domains and casual prose:

1. **Finance-hardcoded retrieval lexicons and duplicated anchor logic:** `_DDL_STEM_EXPANSIONS` and `_BLIND_SPOT_LEXICONS` (`_anchors.py:28-70`), `_BK_ID_STEMS` and blind-spot hints (`_doc_enrichment.py:42-92`), and `_SEC_CONTEXT_TRIGGERS` (`kernel/lexical.py:34-39`) hardcode financial terms (`isin`, `cusip`, `lei`, `cik`, `issuer`, `security`, `collateral`, `filer`, `custody`) while leaving cross-domain stems unexpanded. Safe-enum (`collect_safe_enums`) and blind-spot logic is also duplicated between Layer 2a (`_anchors.py`) and Layer 4 (`_doc_enrichment.py`).
2. **Zero-overlap vocabulary gap between cryptic DDL and casual human prose:** People describe business domains in informal wikis, meeting notes, and Slack/Confluence dumps without formal headings or DDL terms (e.g., `enc_hdr(enc_id, pat_nbr, svc_cd, rx_flg, loc_id)` with `svc_cd` in `{1, 2, 3}` paired with *"Hospital stays are billed by intake setting: acute inpatient (1), ambulatory surgery (2), or same-day clinic (3)... pharmacy orders are recorded whenever medication is dispensed"*). Pure lexical matching scores `0.0` and sends zero blocks to the LLM, while single-character enum codes (`1/2/3`, `Y/N`, `A/B/C`) are dropped by the `2 <= len(val) <= 24` filter.
3. **Clean tables starved and cross-cutting policies consumed by the first cluster:** `summarize_blind_spot_hints()` (`_doc_enrichment.py:473-515`) drops all retrieved document blocks when `pkt.blind_spots` is empty—starving clean tables of descriptions, aliases, units, grain, and governance tags. Run-wide `seen_enrichment_blocks` (`_mcp_doc_grounding_tool.py:248`, `seen_block_keys=seen` in `grounding_stateless.py:300`) consumes shared policy blocks on the first cluster and hides them from all later clusters.
4. **Phase A ignores uploaded documents and existing ontologies:** In non-financial projects, Phase A (`_glossary_bootstrap.py`) drafts the glossary from cryptic table names without inspecting uploaded documents. Meanwhile, `should_trigger_phase_a()` (`_discovery_run_phases.py:105-134`) ignores existing committed `GraphAOntology` coverage, and `_doc_enrichment.py:277-281` drops pinned glossary aliases unless raw column tokens literally intersect the glossary label.
5. **Document noise, heading-less prose, and four live OCR/scrubbing bugs:**
   * `LiteParsePdfParser` runs with `keep_headers_footers=True` (`parsing/parsers/liteparse_pdf.py:142`), leaving repeating PDF headers, footers, and page numbers in indexed blocks.
   * Heading-less casual documents collapse into a single giant section (`p1`), breaking bounded browsing and stalling pure-Python `Decimal(28)` BM25 (`top_k=blocks_scanned`, linear scan per cluster) on 300-page corpora.
   * `_retriever.py:407` silently drops an entire block and misreports it as `blocks_dropped_pii += 1` whenever `not had_pii and n_scrubbed > 0`—a single benign zero-width space from copy-pasted Slack/Confluence text deletes valid evidence.
   * `_keep_clean_line_segments()` splits only on `.!?`, so inline speaker attribution (`"From: Dr. Lee <lee@hosp.org> - rx_flg=1 means active."`) causes `_keep_clean_line_segments()` to drop the entire rule, while joining non-contiguous surviving lines breaks Gate `V4` verbatim lookup.
   * Mode-2 OCR hydration (`_ocr_hydration.py:80-135`) appends synthetic OCR blocks at `max(reading_order) + 1` (corrupting `heading_stack`), omits OCR receipt digests from `DocBlockIndexCacheKey`, flips `needs_ocr=False` (bypassing revoked `approved_scan_pages`), and injects `<MASKED_PII>` tokens that cause `_retriever.py:389-408` to drop valid sibling OCR sentences.
6. **Table and column metadata dropped at four handoffs:** Mode-1 `opendv model profile` (`cli/commands_model.py:380-386`) and Mode-2 source attachment (`SourceAttachReq.include_catalog_comments` in `models/wire_dtos_discovery.py:151` and `cli/_commands_sources.py:104-110`) default `include_catalog_comments=False` (`modeling_stateless.py:115`, `_vault_proving.py:275`), `project_grounding_to_deltas()` never accepts `catalog_metadata` to seed `Concept.description` or `ConceptAttribute.description` (emitting placeholder `f"{nm} business concept."` strings so Stage-3 `_compact_ont()` loses DB/sidecar comments), and `format_step4_prompt()` (`_discovery_run_ctx.py:310-322`) omits catalog/sidecar descriptions from non-MCP `agy` runs.
7. **Mode-1 external-agent missing doc browse and non-MCP `agy` truncation risk:** Mode-1 `opendv ontology ground --profile --doc` is one-shot with no way for external coding agents to list document sections, search with agent-chosen plain-English terms, read a section without re-parsing PDFs, or inspect `EnrichmentDeltaBatch` schemas in `spec_stateless`. In Mode 2, `@ontology-first-mate` has no bounded document-browsing tool, `format_step4_prompt()` omits several additive enrichment ops, and `build_post_pin_projection_digest()` slices raw strings at `12,000` characters (capable of cutting mid-`<untrusted_document_evidence>` XML tag).
8. **Inconsistent Concept vs. Attribute vs. Enumeration enforcement and English-suffix bias:** Bottom-up extraction over-promotes prose nouns to Concepts while wide tables under-split. `_v6b_ontology_ap.py` misses keyless table-backed Concepts (`0` business keys), misses cryptic code suffixes (`_cd`, `_flg`, `_sts`) and 1-attribute descriptive wrappers, hardcodes finance `ID_GROUP_RE`, relies on English suffix regexes that fail on prefix (`cd_status`), camelCase (`customerId`), spaced (`"Order Status"`), or ERP (`KUNNR`, `col_04`) columns, and runs only late in Stage 3 rather than synchronously during Stage-2 staging and Mode-1 projection.
9. **Casual-prose vs. schema contradictions lack deterministic staging:** Casual notes routinely contradict physical data (extra observed enum codes, non-unique claimed BKs, *"ignore `legacy_tier`"* on populated columns, keyless value objects like billing/shipping addresses, or PII dismissals). `classify_delta_risk()` does not inspect `TableProfile` stats, and `--steward-control=structural` (`_mcp_tools.py:371-385`) raises Steward review questions only on `EvolutionLockSpec` collisions—not Wave-1 contradictions.
10. **Broken run-level telemetry and silent drops:** `_mcp_tools.py:386-390` overwrites `ctx.enrichment_verification_metrics` on every batch; `_discovery_run_phases.py:379-382` emits an unvalidated raw dict for `phase_b_doc_enrichment`; raw search queries are logged without `redact_telemetry_text()`; `trim_enrichment_packets_to_budget()` drops blocks with no counter; and `GuidedRunView.technical_drawer` omits retrieval/verification metrics.

## Goals

### Phase 1 — Shared Foundation, Metadata Propagation, Mode-1 Composable CLI, Enforcement & Benchmarks
* **Clean, Noise-Tolerant Layer-2a Block Indexing (Zero `canonical_text` Mutation):**
  * Filter repeating PDF running headers/footers/page numbers solely inside `DocumentBlockIndex.build()` with table/bbox/length safety guards, leaving `PageSlice.canonical_text` and `canonical_text_sha256` byte-identical.
  * Fix all 4 Mode-2 OCR hydration bugs (`reading_order`, `ocr_receipts_sha256` cache key, scan-revocation enforcement, `<MASKED_PII>` segmentation) and the benign control-char drop bug (`_retriever.py:407`).
  * Group heading-less casual blocks into bounded topical windows preserving real constituent `block_id`s and `PageSpan` offsets, use inverted posting maps + lazy memoized per-block `find_pii_spans` caching, and achieve `< 3s` CPU index + retrieve latency on a synthetic 300-page / 50-table corpus.
* **Domain-Neutral Retrieval & Casual-Prose PII Segmentation:**
  * Remove finance-hardcoded lexicons from core `_anchors.py`, `_doc_enrichment.py`, and shared `kernel/lexical.py`; inject FIBO/glossary stems dynamically via `KnowledgeSource.expand_query_terms` / `LexicalIndex(acronyms=...)` while maintaining Asset Management `recall@8 >= 0.85` and bit-exact held-out FIBO calibration.
  * Add contextual 1-char enum code matching (never fed into BM25) and capped corpus `Full Term (ABBR)` mining; fix per-cluster dedup with a shared `cross_cutting_blocks` register; unblock clean tables (`blind_spots == []`) with priority-tiered budgets.
  * Split PII spans and casual attribution prefixes (`From:/To:/Cc:/Author:/Owner:`, `Name <email>`, `@handle`) into disjoint contiguous raw verbatim sub-spans coalesced to `>= 12` chars (zero raw PII or `<MASKED_PII>` egress; `raw_char_start`/`raw_char_end` set to `None` when shrunk unless byte-verified against `norm_page`), scrub table/caption content into sanitized egress text, and add context/Mod-97 guards in `pii_core.py`/`models/_pii_spans.py`/`pii_tokenizer.py` shared with Gate `V4`.
* **End-to-End Table & Column Metadata Propagation:**
  * Default `include_catalog_comments=True` across both Mode-1 `opendv model profile` (`cli/commands_model.py`, with `--no-include-catalog-comments`) and Mode-2 `opendv source attach` (`cli/_commands_sources.py` / `SourceAttachReq`).
  * Thread `catalog_metadata` + `active_glossary_labels` through `project_grounding_to_deltas()`, `ProjectionState`, `build_projected_attribute()`, and callers to seed blank or placeholder (`f"{nm} business concept."`) descriptions (including `SetDescription` for matched existing concepts) and surface bounded descriptions in `format_step4_prompt()` for non-MCP `agy` runs.
* **Data-First 4-Gate Concept vs. Attribute vs. Enumeration Enforcement:**
  * Enforce the DV 2.0 Concept/Attribute/Enum identity-and-lifecycle rubric via Tier-1 name-independent `ColumnShapeStats`/`PkContainmentOverlap` signals + Tier-2 position-independent prefix/suffix tokenizer (`split_identifier_tokens()` placed in Layer 1 `models/`).
  * Separate Layer-2 pure `TableProfile` shape classification (`Gate 1`, used by `_v6b_ontology_ap.py`) from Layer-4 `detect_ap12_tables()` `TableRoleHint` emission.
  * Tighten Layer-2 `ONT-AP-001..003` (`Gate 2`: keyless Concept guard, lookup/attribute wrapper guard, domain-neutral wide-table groups), and run synchronous local op-level staging checks (`Gate 3`: `_doc_enrichment_verify.py` across Mode-1 `opendv ontology project` + `--ontology-waivers` and Mode-2 `coord_propose_ontology_delta`) plus whole-graph checks at turn end / Stage-3 Gate `V6b` (`Gate 4`), without expanding closed `ErrorCode`s, `OntologyDelta` ops, or `VALID_V6B_RULE_IDS`.
* **Mode-1 Composable External-Agent CLI:**
  * Ship local-only stateless `opendv ontology docs sections|search|read` accepting `--doc` or cached `--ir` (deriving `doc_id` from `binary_sha256`, segmenting `--redact` IRs, enforcing `--approved-scan-pages`, and emitting Gate `V4` block metadata).
  * Add repeatable `--query-terms` on local stateless `opendv ontology ground`, add `"enrichment"` to `spec_stateless`, and list all missing additive enrichment ops in `format_step4_prompt()`.
* **Quantitative Non-Financial, Contradiction & Opaque-Naming Test Suite:**
  * Land 4 offline deterministic test suites covering Healthcare EHR, Logistics/WMS, Retail/SaaS contradictions, and Non-Regression + Opaque-Naming + 300-page CPU timing.
  * Verify `D16` (`< 5,000` `cl100k_base` tokens/module) and `V2_LAYER_BANS` import contracts across all edited modules.

### Phase 2 — Mode-2 `"document_scan"` Phase, Soft Pooling, Bounded Browsing & Contradictions
* **Visible, Dynamically Gated `"document_scan"` Phase & Soft Pooling:**
  * Add the `"document_scan"` phase to `DiscoveryProgressPayload.phase` (regenerating `schemas/v2/openapi.json` and `web/src/api/types.generated.ts`) with an expandable read-only Stage-2 / Run Explorer card (`DocumentScanSummaryCard.tsx`: *"Decoded Table Guesses"*, *"Matched Documents -> Table Groups"*, *"Global Policy Sections & Gating Counts"*).
  * Enforce the **Knowledge-First Precedence Ladder** (committed ontology -> FIBO/pinned glossary -> catalog/sidecar descriptions -> LLM decode for residual cryptic tables via valid `ModelTier="STANDARD_WORKER"` + `agy` fast-model override, fixing `should_trigger_phase_a(ontology=...)` when a committed ontology already has bound concepts).
  * Bound scan turns/tokens (`~15%` of `STEP4_DEFAULT_BUDGET` clamped to remaining `HarnessBudget`, with deterministic fallback if exhausted), preserve scan + Phase-A `Step4RunMetrics` across `HOLD_CHECKPOINTED` checkpoints without double-subtracting, and cache `'document_scan_pool'` in volatile `runtime.sqlite` (`latest 10` per project, sparing active runs).
* **Phase-A Doc Context, Shared `browse_documents` MCP & `agy` Digest Parity:**
  * Feed pooled `doc_excerpts` into Phase-A Glossary Bootstrap and Phase-B enrichment.
  * Add one `browse_documents(action="sections"|"search"|"read", ...)` MCP tool on `coord_server` and `SdkHarnessRunner._COORD_TOOL_NAMES` (listed in `ontology-first-mate/SKILL.md` YAML `allowed_tools` + amended `Hard Rule 1`, capped at `<= 4` calls/run preserved across MCP holds in `resume_payload`, `<= 64 KiB` payload, pre-seeded `ctx.doc_block_index`, and `redact_telemetry_text()` telemetry).
  * Replace raw string slicing in `build_post_pin_projection_digest()` with atomic block-level budgeting so non-MCP `agy` runs never break `<untrusted_document_evidence>` XML fences.
* **Deterministic Server-Side Contradiction Staging & Run-Level Telemetry:**
  * Implement the 5 deterministic schema-vs.-prose contradiction checks in `_doc_contradictions.py` against `TableProfile`, `PkContainmentOverlap`, and `EvolutionLockSpec` (Check 5 `is_pii=False` -> per-claim quarantine `REJECTED` `ONT_EVO_CONTRACT_VIOLATION` + `ContradictionProvenance`; Checks 1–4 -> `"PROSE_SCHEMA_CONTRADICTION"` + `ContradictionProvenance` + `HIGH_STRUCTURAL` + `requires_confirmation=True` while preserving `derive_batch_grounding_paths()` inheritance).
  * Accumulate `EnrichmentVerificationMetrics` across batches, route `phase_b_doc_enrichment` through validated `emit_discovery_progress()`, and expose flat scalar retrieval/verification/contradiction counts in Stage 2, Run Explorer, and `GuidedRunView.technical_drawer`.

## Non-Goals

* **Bundling Micro-Embedding Models or Native ML Runtimes:** Defer `Model2Vec` (`potion-base-2M`/`8M`), quantized ONNX micro-transformers (`arctic-embed-xs`/`bge-micro`), `onnxruntime`, and `torch`, and expose zero premature public scorer SPI flags or CLI options until benchmarks on `>= 100`-page heading-less corpora demonstrate a recall gap.
* **Retiring Mode 1 or Adding Internal LLM Calls to Mode 1:** Mode 1 remains local and zero-internal-LLM.
* **Mode-1 Pool Manifest Import/Export (`opendv ontology pool --import`):** Deferred; external agents already have their own LLM and drive `opendv ontology docs`, `ground --query-terms`, and `project`.
* **Interactive Pre-Run Pool Pinning / Third Blocking Approval Gate in Stage 2:** `"document_scan"` is non-blocking and read-only in this design; users steer via Phase-A Glossary Hold or Stage-2 `--hint`.
* **Expanding Closed Contract Catalogs:** No new `ErrorCode` (`36` codes), `CliExitCode` (`8` codes), `OntologyDelta` (`36` ops), `ArtifactKind` (`23` kinds), `RunEventType` (`12` types), `ModelTier` (`2` tiers), or `VALID_V6B_RULE_IDS` (note: `RunRecordKind` in `runtime.sqlite` and `ReviewFlagKind` in staging metadata are extensible non-frozen catalogs).
* **Mutating `PageSlice.canonical_text` Inside `src/opendv/parsing/`:** Preserves existing Gate `V4` digests, Wave-1 -> Wave-2 citations, and parser goldens.
* **General-Purpose ML Person-Name NER on CPU:** Stick to deterministic structured PII (`find_pii_spans`) plus deterministic attribution/header prefix stripping (`From:/To:/Owner:`, `Name <email>`, `@handle`).
* **Runtime Instance-Level Document ETL (`docs/04`):** `hub_document`, `lnk_document_entity_mention`, and vector satellites remain out of scope.
* **Companion Engineering Blog Article (`apps/opendv-website/`):** Publishing the plain-English DV 2.0 guide on Concept vs. Attribute vs. Enumeration vs. Role-Playing Link is tracked as a separate website-only follow-up outside this core engine change.

## Open Questions

None. All architectural, UX, metadata, and enforcement decisions are captured in this specification and documented in Alternatives Considered below.

## Critical User Journeys (CUJs)

### CUJ 1: Non-Financial Casual-Prose Discovery with Visible `"document_scan"` & Phase-A Grounding (Healthcare EHR)

*   **Given**: A Mode-2 project has 3 cryptic Healthcare EHR tables (`enc_hdr`, `pat_mstr`, `rx_ord`) containing 1-character enum codes (`svc_cd` in `{1, 2, 3}`, `rx_flg` in `{Y, N}`), a keyed `loc_id`, and an unkeyed `approver_name`, paired with casual Slack/meeting notes containing inline speaker attribution (`"From: Dr. Lee <lee@hosp.org> - Hospital stays are billed by intake setting: acute inpatient (1), ambulatory surgery (2), or same-day clinic (3)..."`) and medical codes (`ICD-10 E11.9`, `CPT 99213`, `NDC 00093-3109-05`, 10-digit NPI). No glossary is pinned yet.
*   **When**: The user runs Stage 2 (`opendv ontology construct` or Workbench Stage 2). `"document_scan"` runs first (`1` fused LLM call for this small corpus, debited within the scan slice and persisted in `runtime.sqlite`), decodes the cryptic tables, strips the inline attribution into an unbroken contiguous raw verbatim slice `>= 12` chars, pools the notes with the tables, and feeds pooled excerpts into Phase-A Glossary Bootstrap before pausing at `HOLD_CHECKPOINTED`. After Steward approval, Phase B resumes, restores scan + Phase-A `Step4RunMetrics` from `RunCheckpointRecord.resume_payload`, reuses the cached pools at zero extra scan cost, and runs enrichment with bounded `browse_documents` (`<= 4` calls across holds).
*   **Then**: Stage 2 displays the `"document_scan"` progress step and expandable read-only summary card (*"Decoded Table Guesses"*, *"Matched Documents -> Table Groups"*, *"Global Policy Sections & Gating Counts"*). Zero raw PII or `<MASKED_PII>` leaks into prompts or citations; medical IDs do not trigger false-positive PII blocks; Phase A includes the healthcare domain terms, `{1, 2, 3} / {Y, N}` enum definitions, and campus location concept from the pooled notes in the drafted glossary; `svc_cd` lowers to `OntologyEnumeration` (`ref_*`, `AP-12`), `loc_id` ("campus") promotes to a Concept, `approver_name` remains a PII-tagged Attribute, and agents quoting any surviving clause pass Gate `V4` (`100%`).

### CUJ 2: Mode-1 Composable External-Agent Workflow with `--ir` Reuse & Catalog Metadata (Zero Internal LLM)

*   **Given**: An external coding agent (Claude Code, Codex, or Antigravity) has a local DuckDB database with table/column `COMMENT ON` metadata and a 150-page policy PDF, with no `.opendv/` SQLite database and no Open-DV LLM API key.
*   **When**: The external agent profiles via `opendv model profile --source duckdb:ops.db --out profile.json` (`include_catalog_comments=True`), extracts `opendv parse extract policy.pdf --out policy_ir.json` once, browses with `opendv ontology docs {sections,search,read} --ir policy_ir.json --json`, optionally runs `opendv ontology ground --query-terms ... --json`, and submits proposals to `opendv ontology project --profile profile.json --doc policy.pdf --enrichment-deltas deltas.json --json`.
*   **Then**: Every `opendv ontology docs` call executes locally without re-parsing the PDF, emits PII-scrubbed JSON (`FR-INT-02` PII egress isolation: zero raw PII or `<MASKED_PII>` in outbound strings) with `doc_id`, `readiness_status`, `unapproved_scan_pages`, retrieval/PII counters, pagination cursors, and exact Gate `V4` block metadata. `opendv ontology project` seeds blank or placeholder concept/attribute descriptions from `catalog_metadata`, enforces Gate `V4` citation snap-back and synchronous `ONT-AP-001..003` checks, quarantines any unresolved citation into `rejected_claims` with a `fix_hint` without dropping valid claims, and returns risk-tiered `auto_staged_deltas` and `steward_review_deltas`.

### CUJ 3: Knowledge-First Precedence Across Existing Committed Ontology, FIBO Pack, and User-Supplied Pinned Glossary

*   **Given**: Three distinct Mode-2 projects attach new casual policy documents: (a) a Wave-2 project with a committed `GraphAOntology` (covering existing tables with sealed `EvolutionLockSpec` Hub BKs) plus 1 newly added unbound cryptic table; (b) a Financial project grounded by FIBO (`>= 10%` table match via lexical + schema label scoring); and (c) an Operations project with a confirmed user-uploaded `PinnedGlossaryRevision` containing populated `aliases` and `allowed_values`.
*   **When**: Stage 2 runs `"document_scan"` before Phase B (`should_trigger_phase_a(ontology=...)` skips Phase A in all three cases—including Wave-2 projects where a committed `GraphAOntology` already has bound concepts, using `"document_scan"` + `OverlayKnowledgeSource` to decode and pool the newly added residual table).
*   **Then**: `"document_scan"` skips LLM table decode for already-bound committed tables, FIBO-matched tables (`>= 0.6500` match score), and glossary-covered tables (reusing FIBO/glossary stems and aliases via `KnowledgeSource.expand_query_terms`), decoding only residual unmapped cryptic tables while soft-pooling the uploaded documents across all clusters. Non-blank human descriptions, Wave-1 `EvolutionLockSpec` locks, `server_verified` FIBO provenance receipts, and immutable pinned glossary revisions are never silently overwritten; any doc conflict downgrades to a Steward advisory or `HIGH_STRUCTURAL` contradiction item. An unconfirmed `imported_unverified` glossary still fails closed before `"document_scan"`.

### CUJ 4: Schema-vs.-Prose Contradictions & Data-First Convention-Agnostic Enforcement (Retail / SaaS & Opaque ERP Schemas)

*   **Given**: A project contains retail/ERP tables with mixed and opaque column names (`KUNNR`, `cdStat`, `"Order Status"`, `col_04` in `{1, 2, 3}`, populated `legacy_tier`, wide `bill_addr_*/ship_addr_*` without an `address_id` key, and a value-tagged PII column) alongside casual notes claiming: (1) allowed codes are `{1, 2}` (missing observed `3`), (2) a non-unique column is the canonical BK, (3) *"ignore `legacy_tier`"*, (4) *"billing and shipping addresses are separate"*, and (5) *"that contact column isn't sensitive."*
*   **When**: Mode-1 `opendv ontology project` and Mode-2 `propose_ontology_delta` evaluate proposed enrichments, including an agent attempting to create a keyless `BillingAddress` Concept or wrap `col_04` as a Concept.
*   **Then**:
    * Tier-1 data/shape/containment signals (`ColumnShapeStats.looks_like_enum`, `distinct_ratio`, `PkContainmentOverlap`, `pii_tags`) classify `KUNNR` and `col_04` correctly without relying on English column suffixes.
    * Synchronous `ONT-AP-001..003` enforcement blocks keyless `BillingAddress` (`ONT-AP-003`) and `col_04` Concept wrappers (`ONT-AP-002`) from auto-staging (emitting actionable fix hints or requiring `HIGH_STRUCTURAL` confirmation / `--ontology-waivers` in Mode 1).
    * Server-side deterministic checks detect Checks 1–4 against `TableProfile` + `EvolutionLockSpec`, tagging `PROSE_SCHEMA_CONTRADICTION` + `ContradictionProvenance` and staging as `HIGH_STRUCTURAL` (`requires_confirmation=True` without mid-run double-gating), while Check 5 (`is_pii=False` on `pii_tags`) quarantines per-claim as `REJECTED` (`ONT_EVO_CONTRACT_VIOLATION`) + `ContradictionProvenance`, and domain coverage guards (`FR-DOM-01`: every profiled column must map or carry an explicit exclusion) prevent silent column drops at commit.

### CUJ 5: Messy PDFs, Approved Scanned OCR Pages, Clean Tables, Non-MCP `agy` Parity & Explicit Failure Signals (Logistics / WMS)

*   **Given**: A Logistics project has a clean FK-connected table (`wh_loc`, `blind_spots == []`) and `ship_hdr`, attached to a heading-less 12-page casual SOP PDF with repeating running headers/footers, copy-pasted zero-width spaces, one unapproved scanned page, and one approved scanned page whose `OcrPageReceipt` contains `<MASKED_PII>` next to a shipping rule—run under both MCP (`claude`/`gemini`) and single-turn non-MCP (`agy`) harnesses.
*   **When**: Stage 2 indexes the PDF, builds pools, and runs enrichment (with `browse_documents` hitting its `4`-call cap in MCP mode, and `post_pin_digest` feeding `agy`).
*   **Then**:
    * Repeating PDF headers/footers are filtered solely inside `DocumentBlockIndex.build()` while `PageSlice.canonical_text_sha256` stays unchanged, and benign zero-width spaces never drop blocks.
    * The approved OCR page is ordered on its true page (`heading_stack` intact), hashed into `DocBlockIndexCacheKey`, and stripped of `<MASKED_PII>` without losing the adjacent shipping rule.
    * Clean table `wh_loc` receives matched SOP rules and shared `cross_cutting_blocks`; `post_pin_digest` packs pooled evidence and DB/sidecar descriptions atomically without breaking `<untrusted_document_evidence>` XML fences.
    * Unapproved scan page numbers, `blocks_stripped_boilerplate`, `blocks_shrunk_pii`, `zero_match_clusters`, `cap_reached`, and accumulated verification metrics appear in Stage 2 and Run Explorer (with flat scalar counts in `GuidedRunView.technical_drawer`).

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

The design keeps `open-dv`'s 5-layer downward DAG (`L5 -> L4 -> L3 -> L2 -> L1`, statically checked by `tests/architecture/test_import_contracts.py` and `V2_LAYER_BANS`) and splits new capabilities into dedicated sibling modules so every active file in `src/opendv/` and `web/src/` remains below `D16`.

```mermaid
flowchart TD
    subgraph L5["Layer 5: CLI & Workbench UI"]
        CLI["cli/{commands_workflows,_commands_docs_cli,_commands_grounding,_commands_glossary_cli,_commands_sources,commands_model}.py"]
        STOR["web/src/{api/visibilityTypes,store/visibilitySelectors,store/runActions}.ts"]
        WEB["web/src/components/{LiveDiscoveryProgressPanel,DocumentScanSummaryCard,OntologyExplorerTab,ExtractedEvidenceTab,ExtractedEvidenceInspectorPane,Step4HoldPanels}.tsx, components/ontologyQueueHelpers.ts & pages/{BusinessConceptsPage,RunExplorerPage}.tsx"]
    end

    subgraph L4["Layer 4: Service, Workflow Orchestration, MCP & Prompt Handoff"]
        RUN["service/workflows/{_discovery_run,_discovery_run_post,_run_adapters,_discovery_run_phases,_discovery_progress}.py"]
        SCAN["service/workflows/_semantic_scan.py & _glossary_{packets,bootstrap}.py"]
        ENR["service/workflows/_doc_enrichment.py (cache, priority trimmer, cross-cutting hoist)"]
        OCR["service/workflows/_ocr_hydration.py (page-order OCR hydration & ocr_receipts_sha256)"]
        PROJ["service/workflows/{_grounding_projection,_grounding_projection_helpers,_grounding_orchestrator_helpers,_grounding_reranker_helpers,_grounding_tentative_helpers}.py"]
        VER4["service/workflows/{_doc_enrichment_verify,_doc_contradictions}.py"]
        VIEW["service/workflows/{_vault_views,_visibility_ontology,_visibility_ontology_staged}.py & service/guided_translator.py"]
        RUNC["service/workflows/_discovery_run_ctx.py (atomic post_pin_digest, build_eff_ont_and_attrs)"]
        MCPB["service/{_mcp_doc_browse_tools,_mcp_doc_grounding_tool,_mcp_tools,_mcp_tool_helpers,mcp_broker}.py"]
        STAT["service/workflows/{ontology_stateless,grounding_stateless,modeling_stateless,_vault_proving}.py"]
    end

    subgraph L3["Layer 3: Agent Packs & Harness Runners"]
        PACK["agents/{packs/ontology-first-mate/SKILL.md,sdk_runner.py,subprocess_runner.py}"]
    end

    subgraph L2["Layer 2: Pure Retrieval, Verifier & Runtime Store"]
        UNST["grounding/unstructured/{__init__,_index_prep,_pii_egress,_browse,_anchors,_retriever}.py"]
        KERN["grounding/kernel/{lexical,pii_core}.py & providers/{fibo,glossary}/"]
        V6B["verifier/{_v6b_ontology_ap,_citation_verify}.py"]
        RUNT["project/stores/{_sqlite_ddl,runtime_sqlite,_runtime_queries}.py"]
    end

    subgraph L1["Layer 1: StrictModel DTOs, Tokenizers, PII Spans & Store SPIs"]
        M1["models/{enrichment,events,grounding,grounding_packets,pii_tokenizer,_pii_spans,policy,project,project_spi,_project_staging,wire_dtos_discovery,wire_dtos_vault,wire_dtos_visibility}.py"]
    end

    CLI --> STAT & M1
    WEB --> STOR --> M1
    RUN --> SCAN & ENR & VER4 & RUNC & PACK & M1
    SCAN --> PACK & UNST & ENR & M1
    ENR --> UNST & M1
    OCR --> M1
    PROJ --> V6B & M1
    VER4 --> V6B & RUNC & M1
    VIEW --> M1
    RUNC --> M1
    MCPB --> UNST & ENR & VER4 & RUNC & PACK & M1
    STAT --> UNST & ENR & VER4 & PROJ & RUNC & M1
    PACK --> M1
    UNST --> KERN & M1
    KERN --> M1
    V6B --> M1
    RUNT --> M1
```

---

### 1. Phase 1 — Shared Layer-2a Noise Filtering, OCR Hydration & Casual-Prose PII Segmentation

*   **Non-Mutating Repeating PDF Header/Footer Suppression (`grounding/unstructured/_index_prep.py`):**
    *   `LiteParsePdfParser` (`keep_headers_footers=True`) and `PageSlice.canonical_text` / `canonical_text_sha256` remain byte-identical, preserving existing Gate `V4` spans, Wave-1 -> Wave-2 citations, and parser goldens.
    *   `detect_boilerplate_block_ids()` suppresses repeating headers, footers, and `"Page X of Y"` lines (`y0 <= 0.12` or `y1 >= 0.88`, `block.kind != "table"`, `bbox is not None`, single short line `<= 120` chars, `page_count >= 3`, `freq >= max(3, int(0.5 * page_count))`) from BM25, windows, and browsing hits while incrementing `EnrichmentRetrievalMetrics.blocks_stripped_boilerplate`.
*   **Heading-Less Topical Windowing Preserving Real `block_id`s (`grounding/unstructured/_index_prep.py` & `_retriever.py`):**
    *   When `heading_path == ()` (common in Slack/Confluence dumps, meeting notes, and `.txt` files where an entire file parses as `p1`), `build_topical_windows()` coalesces consecutive intact `DocumentBlock`s into bounded windows (`~800–1,500` chars, `6–10` blocks max, splitting on blank lines, date/speaker transitions, list/table boundaries, or sharp lexical drops) under deterministic overlay keys (`{doc_id}:p{page_no}:win_{idx:03d}`).
    *   Each window acts only as an indexing/browsing overlay: retrieved `RetrievedDocumentBlock`s and Gate `V4` citations reference real constituent `DocumentBlock.block_id`s and `PageSpan` offsets (`_citation_verify.py` unchanged), and `_collect_sibling_expansions` groups by `section_key` (`win_*`) when `heading_path == ()`.
    *   `LexicalIndex` caps `top_k <= 256`; `DocumentBlockIndex.build()` builds inverted posting maps (`ident_raw`, `ident_subtokens`, `upper_codes`, `literal_codes`) so `retrieve_for_cluster` evaluates only the union of BM25 + exact-channel posting hits; and per-block `find_pii_spans` results are memoized lazily on first block access—keeping 300-page / 50-table laptop indexing + retrieval under `3s` on CPU.
*   **4-Bug OCR Hydration Fix (`service/workflows/_ocr_hydration.py` & `_doc_enrichment.py`):**
    1. *True Page Ordering:* `hydrate_parsed_ir_with_ocr()` inserts synthetic `ocr-p{page}-b{idx}` blocks sorted by `(page_number, in_page_order)` rather than `max(reading_order) + 1`, preventing e.g. page-2 OCR blocks from inheriting page-20's `heading_stack`.
    2. *Cache Invalidation:* `DocBlockIndexCacheKey` (`_doc_enrichment.py`) hashes `(doc.doc_id, doc.binary_sha256, tuple(sorted(doc.approved_scan_pages)), ocr_receipts_sha256)` so running OCR after scan approval rebuilds the index.
    3. *Revocation Preservation:* In `PageSlice` (`models/document_ir.py`), use `(page.needs_ocr or page.extracted_via == "ocr_text")` in both `DocumentBlockIndex.build()` and Gate `V4` (`verifier/_citation_verify.py:320-323`) so revoked `approved_scan_pages` fail closed even when `document_map` is `None` and `_ocr_hydration.py` keeps `needs_ocr=False` on `extracted_via == "ocr_text"` pages; report `ocr_pages_hydrated` and `ocr_pages_approved_missing_receipt` separately from `pages_skipped_unapproved_scan`.
    4. *Pre-Masked OCR Segmentation:* Treat `<MASKED_PII>` tokens already present on `extracted_via == "ocr_text"` pages (or `--redact` `--ir` inputs) via clause segmentation below instead of dropping the whole block.
*   **Clause-Level PII Segmentation, Table Text Scrubbing & Medical/Logistics Safeguards (`_pii_egress.py`, `pii_core.py`, `models/_pii_spans.py`, `models/pii_tokenizer.py`):**
    *   Fix `_retriever.py:407`: add `sanitize_untrusted_text_detailed()` in `pii_core.py` returning `(cleaned, pii_or_placeholder_count, control_char_count)` (`control_char_count` counts `_ZERO_WIDTH_BIDI_RE.subn` + `_CTRL_CHARS_RE.subn`, separating benign control characters from revealed PII/placeholders such as `123\u200b-45-6789`). Strip benign control chars first (`control_chars_scrubbed`), and route `pii_or_placeholder_count > 0` through clause segmentation or `blocks_dropped_pii += 1`.
    *   When PII (`find_pii_spans(..., include_redacted_leaks=True)`) or casual attribution headers (`From:`, `To:`, `Cc:`, `Author:`, `Owner:`, `Name <email>`, `@handle`, `Name (email)`) appear inside a block: split `norm_page`-normalized clause text at those PII/attribution boundaries *before* egress HTML/whitespace normalization; coalesce adjacent clean text so surviving prose clauses stay `>= 12` chars (`_MIN_PROSE_QUOTE_LEN`); join multi-clause blocks with an explicit non-quotable separator (` [...] `); increment `blocks_shrunk_pii`; and set `span_modified_by_pii_shrink = True` with `raw_char_start = raw_char_end = None` (unless a single unbroken surviving clause is byte-verified inside `norm_page[start:end]` post-sanitization).
    *   Scrub `block.caption`, `block.table_headers`, and `block.table_rows` lines via `_pii_egress` when rendering `text_sanitized` on `RetrievedDocumentBlock` and `DocumentBrowseHit`, always setting `raw_char_start = raw_char_end = None` on rendered table blocks whose formatted text differs from `norm_page[start:end]`.
    *   Unify `_replace_pii_spans_with_count()` (`pii_core.py`), `detect_pii_in_value()`, and `_replace_pii_spans()` (`pii_tokenizer.py`) to delegate span detection to shared `find_pii_spans()` (`models/_pii_spans.py`), adding shared `±32`-char context-window exemptions for medical/logistics codes (`ICD-10`, `CPT`, `NDC`, 10-digit `NPI`, tracking numbers) and ISO-13616 Mod-97 + length validation on `RE_IBAN`. Add a 1-line rule in `SKILL.md` and `format_step4_prompt()` forbidding agents from including `[...]` inside `verbatim_quote`.

---

### 2. Phase 1 — Domain-Neutral Retrieval, 1-Char Enums, Corpus Abbreviations & Clean-Table Unblocking

*   **Decouple Finance Lexicons Behind Existing SPI (`_anchors.py`, `kernel/lexical.py`, `providers/fibo/`):**
    *   Remove finance-hardcoded terms from `_DDL_STEM_EXPANSIONS` and `_BLIND_SPOT_LEXICONS` (`_anchors.py`), `_BK_ID_STEMS` (`_doc_enrichment.py`), and `_SEC_CONTEXT_TRIGGERS` (`kernel/lexical.py`). Replace core defaults with compact generic SQL/data-modeling shorthand (`cust`, `ord`, `qty`, `amt`, `loc`, `emp`, `dept`, `lvl`, `stat`, `txn`, `inv`, `acct`, `addr`, `nbr`, `flg`, `sts`, `cat`) plus domain-neutral blind-spot lexicons.
    *   Inject FIBO and pinned-glossary expansions dynamically via `KnowledgeSource.expand_query_terms()` and `LexicalIndex(acronyms=...)` (`grounding/spi.py:35-42`, `providers/fibo/knowledge_source.py:113`), preserving bit-exact FIBO calibration (`top1_acc=0.9615`, `no_match_f1=0.875`) and Asset Management benchmark `recall@8 >= 0.85`.
    *   Consolidate blind-spot and safe-enum detection into Layer 2a (`_anchors.py`), removing duplicate logic from `_doc_enrichment.py`.
*   **Contextual 1-Char Enum Matching & Capped Corpus Abbreviations (`grounding/unstructured/_index_prep.py`):**
    *   **1-char enum codes (`1/2/3`, `Y/N`, `A/B/C`):** Never feed 1-char literals into global BM25 queries or bare substring matching. During `DocumentBlockIndex.build()`, `extract_structured_one_char_codes()` indexes `(code, label)` pairs solely from table rows (`| 1 | Inpatient |`) and explicit code grammar (`(1) Inpatient`, `1 = Inpatient`, `1: Inpatient`, `A - Approved`), scoring 1-char enum hits only when co-occurring with at least one table, column, or semantic anchor in the same block or window.
    *   **Corpus `Full Term (ABBR)` mining:** `mine_corpus_abbreviations()` extracts parenthetical definitions (`Full Term (ABBR)`) and inline definition phrases (`ABBR means ...`), filtering stopwords, dates, numbers, and boilerplate (`e.g.`, `i.e.`, `TBD`), capping at `<= 3` distinct expansions per acronym, and preferring same-document expansions before cross-document expansions.
*   **Per-Cluster Dedup, Cross-Cutting Policy Hoisting & Clean Tables (`_doc_enrichment.py`):**
    *   Scope block deduplication **per cluster** (eliminating cross-cluster starvation). Expose `StructuredEnrichmentPacket.cross_cutting_block_ids: list[str]` referencing a shared `GroundingResponse.cross_cutting_blocks: list[RetrievedDocumentBlock]` register (and `"cross_cutting_blocks"` key in `coord_ground_documents` + shared XML section in `post_pin_digest`) for blocks matched by `>= 2` clusters or tagged cross-cutting in `"document_scan"`, avoiding duplicated policy text across 50 tables.
    *   Fix `summarize_blind_spot_hints()` (`_doc_enrichment.py:473-515`) to emit retrieved blocks even when `pkt.blind_spots == []` (unblocking clean tables), using priority-tiered trimming inside `ENRICHMENT_PACKET_MAX_BYTES` (`49_152`) and `post_pin_digest` (`blind_spots` first, reserved slots for top clean-table matches, plus `blocks_trimmed_budget` and `zero_match_clusters` telemetry).

---

### 3. Phase 1 — Table/Column Metadata Propagation & Data-First 4-Gate Enforcement

*   **End-to-End Catalog & Sidecar Metadata (`commands_model.py`, `_commands_sources.py`, `wire_dtos_discovery.py`, `modeling_stateless.py`, `_vault_proving.py`, `_grounding_projection.py`, `_grounding_orchestrator_helpers.py`, `_discovery_run_ctx.py`):**
    *   Default `include_catalog_comments=True` across both Mode-1 (`cli/commands_model.py:380-386`, `modeling_stateless.py:115`) and Mode-2 (`SourceAttachReq.include_catalog_comments` in `models/wire_dtos_discovery.py:151`, `cli/_commands_sources.py:104-110`, `_vault_proving.py:275`), keeping `--no-include-catalog-comments` opt-out on both CLIs.
    *   Thread `catalog_metadata` and `active_glossary_labels` into `project_grounding_to_deltas()`, `ProjectionState` (`_grounding_orchestrator_helpers.py`), `build_projected_attribute()` (`_grounding_reranker_helpers.py`), and both Mode-1/Mode-2 callers (`grounding_stateless.py`, `_discovery_run_phases.py`). Seed blank or placeholder (`is_auto_generated_description()` / `f"{nm} business concept."`) `Concept.description` and `ConceptAttribute.description` from PII-scrubbed, DF-cleaned `catalog_metadata` (including emitting `SetDescription` in `ProjectionState.fold_or_new()` when an existing concept has a blank/placeholder description).
    *   Include bounded, PII-scrubbed table/column descriptions in `format_step4_prompt()` for non-MCP `agy` runs.
*   **Data-First Signal Hierarchy & 4-Gate Enforcement (`models/`, `verifier/_v6b_ontology_ap.py`, `_grounding_tentative_helpers.py`, `_doc_enrichment_verify.py`):**
    *   Define pure `split_identifier_tokens(identifier: str, *, drop_stopwords: bool = False, stopwords: AbstractSet[str] = DDL_STOPWORDS) -> list[str]` (splitting `camelCase`, `PascalCase`, `snake_case`, `kebab-case`, spaces, and dots) in Layer 1 (`models/pii_tokenizer.py`) so Layer 2 `verifier` and `grounding` satisfy `V2_LAYER_BANS`. Pass `drop_stopwords=True` in Layer-2a retrieval (`_anchors.py`, `_retriever.py`, `_doc_enrichment.py`) and `drop_stopwords=False` in `_v6b_ontology_ap.py` and `_grounding_reranker_helpers.py` behind `Tier 1` data signals (`is_pk`, `ColumnShapeStats.distinct_ratio`, `null_ratio`, `surrogate_kind`, `looks_like_enum`, `length_max`, `sql_type`, `PkContainmentOverlap`, `pii_tags`).
    *   **Gate 1 (Pre-classification):** Keep pure `classify_table_role_hint(tbl, overlaps) -> TableRoleHint` inside `verifier/_v6b_ontology_ap.py` (Layer 2) while keeping `detect_ap12_tables()` in Layer 4 (`_grounding_tentative_helpers.py`), emitting `TableRoleHint` (`entity_table | wide_multi_entity_candidate | lookup_enum_table | junction_link_table`) for `"document_scan"`, Phase A, Phase B, and Mode-1 `ontology ground`.
    *   **Gate 2 (`ONT-AP-001..003` tightening):** Add keyless Concept detection (`ONT-AP-003` when `table_bindings != []` and `0` `is_business_key` / `key_authority_patterns`), expand `ONT-AP-002` to `looks_like_enum`, cryptic prefix/suffix code tokens (`_cd/_flg/_sts/_cat/_lvl/_ind`), and `<= 2`-attribute unlinked text wrappers (`table_bindings != []`, preserving `SCEN-04` doc-only exemptions), and generalize `ONT-AP-001` wide-table key-group checks beyond finance `ID_GROUP_RE`.
    *   **Gates 3 & 4 (Split Synchronous Staging + Turn-End / Stage-3 Backstop):** Extend `build_eff_ont_and_attrs()` (`_discovery_run_ctx.py`) to absorb `AddConcept.table_bindings`, `AddTableBinding`, `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, and `external_mappings`, and update `derive_batch_grounding_paths()` (`_mcp_tool_helpers.py:225`: skip only when `cand.requires_confirmation and cand.tentative_match is not None`) so `ONT-AP`/contradiction review flags preserve parent path inheritance. Run local op-level `lint_local_op_antipatterns()` (`Gate 3`) synchronously in Mode-1 `grounding_stateless.py:apply_stateless_enrichment_deltas()` (accepting `--ontology-waivers` JSON/YAML list and blocking `steward_control == "off"` auto-apply of unwaived flagged deltas into `blocked_review_deltas`) and Mode-2 `coord_propose_ontology_delta` (`HIGH_STRUCTURAL` + `requires_confirmation=True` + `VerifierDiagnostic` fix hint). Run whole-graph relational checks at turn end and Stage-3 Gate `V6b` (`apply_v6b_governance`).

---

### 4. Phase 1 — Mode-1 Composable External-Agent CLI (`opendv ontology docs`, `--query-terms`, `spec_stateless`)

*   **Stateless Local Browse Subcommands (`cli/{commands_workflows,_commands_docs_cli}.py` + `grounding/unstructured/_browse.py`):**
    *   Register `opendv ontology docs` on `ontology_app` (`commands_workflows.py`) with three local-only subcommands (rejecting `--api-url`, matching `opendv parse` and `opendv ontology spec`):
        *   `sections (--doc <path> | --ir <ir.json>) [--approved-scan-pages ...] [--limit ...] [--cursor ...] --json`
        *   `search --query "<plain english>" (--doc <path> | --ir <ir.json>) [--approved-scan-pages ...] [--limit 8] [--cursor ...] --json`
        *   `read --section <section_key> (--doc <path> | --ir <ir.json>) [--approved-scan-pages ...] [--cursor ...] --json`
    *   When `--ir` (`ParsedDocumentIR` from `opendv parse extract`) is passed: derive `doc_id = f"doc-{ir.provenance.binary_sha256[:12]}"`, apply `_pii_egress` `<MASKED_PII>` clause segmentation if `ir.provenance.redacted == True`, and enforce `--approved-scan-pages` against `ir.pages`—avoiding repeated PDF parsing across sequential tool calls.
    *   All stdout payloads pass `_pii_egress` (zero raw PII, zero `<MASKED_PII>`, sanitized table/caption lines, `[...]` disjoint raw sub-spans) and return `doc_id`, `readiness_status`, `unapproved_scan_pages`, `truncated` / `next_cursor`, expanded `EnrichmentRetrievalMetrics`, and per-block Gate `V4` metadata (`block_id`, `page_number`, `page_content_sha256`, `raw_char_start`, `raw_char_end`, `span_modified_by_pii_shrink`).
*   **`opendv ontology ground --query-terms`, `--ontology-waivers` & `spec_stateless` Parity (`_commands_grounding.py`, `_commands_glossary_cli.py`, `ontology_stateless.py`, `grounding_stateless.py`, `_discovery_run_ctx.py`):**
    *   Add repeatable `--query-terms "<phrase>"` solely along the local stateless `cli/_commands_grounding.py` -> `ontology_stateless.ground_stateless()` -> `grounding_stateless.build_stateless_enrichment_packets()` call chain (avoiding dead `HttpOntologyGroundReq` / HTTP fields; project-backed `_discovery_ground_ops.py` remains unchanged), appending sanitized terms (`find_pii_spans` / `REDACTED_LEAK_RE` checked) to structural anchors; add `--ontology-waivers <path>` on `opendv ontology project`.
    *   Add `"enrichment"` (and include in `"all"`) to `_VALID_SPEC_PARTS` (`cli/_commands_glossary_cli.py`) and `spec_stateless(part=...)` exposing `EnrichmentDeltaBatch`, `StructuredEnrichmentPacket`, `EnrichmentProjectionResult`, and `DocumentBrowseResp`. Update `format_step4_prompt()` (`catalog_metadata` bounded at `120`/table, `80`/col, `<= 2,400` chars total) to list missing additive ops (`AddExternalMapping`, `SetDescription`, `AddSynonym`, `AddEnumerationCode`, `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `SetConceptGovernanceTags`, `SetParentConcept`) and forbid quoting `[...]`.

---

### 5. Phase 2 — Mode-2 `"document_scan"` Phase, `RunRecordKind` Persistence, Soft Pooling, `browse_documents` & Contradictions

*   **Dynamically Gated Knowledge-First `"document_scan"` Orchestrator (`service/workflows/_semantic_scan.py`):**
    *   Runs at Step-4 entry in `_discovery_run.py` before `should_trigger_phase_a()` / Phase A (and before Phase B when Phase A is skipped—passing `ontology: GraphAOntology | None = None` into `should_trigger_phase_a()` so it returns `False` whenever a committed `GraphAOntology` already has bound concepts, using `"document_scan"` + `OverlayKnowledgeSource` to decode and pool any newly added residual tables).
    *   Resolves table semantics in precedence order: (1) committed `GraphAOntology`, (2) `FiboKnowledgeSource` via `ColumnGroundingEngine(base_src).ground_symbolic(req)` (`>= 0.6500`) or confirmed `PinnedGlossaryRevision` (`expand_query_terms`), (3) DF-cleaned `catalog_metadata` + corpus `Full Term (ABBR)`, (4) LLM decode for residual unmapped/opaque tables only using valid `AgentTurnRequest(agent_id="document_scan", model_tier="STANDARD_WORKER", allowed_tools=[], output_schema=DocumentScanDecodeResp)` with `"document_scan"` registered in `subprocess_runner.py` fast-model overrides and `VALID_MODEL_OVERRIDE_TARGETS` (`models/policy.py`, NOT `AGENT_PACK_IDS`).
    *   **Dynamic Gating, Laptop Budget & Hold Accounting:**
        *   `0` LLM calls when `docs == []`; skips table LLM decode when all tables resolve deterministically in Steps 1–3; fuses small corpora (`<= 15` tables, `<= 30` pages) into `1` batched LLM call; bounds scan prompts using `<= 16 KiB` extractive leads and caps scan spend at `~15%` of `STEP4_DEFAULT_BUDGET` (`<= 3` turns / `<= 45k` tokens, clamped to remaining user `HarnessBudget`).
        *   On scan slice exhaustion mid-corpus, remaining unmapped tables fall back deterministically to lexical/stem/shape soft pooling without aborting Stage 2.
        *   Seed `BrokerToolContext` with `prior_resume_payload`, `doc_browse_calls_used`, and flat scalar `Step4RunMetrics` (`prior_turns_used`, `prior_tokens_used`, `prior_reported_turns`, `prior_estimated_turns`) across `_discovery_run.py` / `_discovery_run_post.py` / `_run_adapters.py`; clamp remaining turns/tokens (`max(1, budget.max_turns - metrics.turns_used)` / `max(1, budget.max_tokens - metrics.tokens_used)`) across `"document_scan"` -> Phase A -> Phase B -> coordinator using single-deduction accounting (never double-subtracting `coalesce_prior_state_budget()`).
*   **Volatile Persistence & Migration (`RunRecordKind` `'document_scan_pool'` in `runtime.sqlite`):**
    *   Extend `RunRecordKind` (`models/project_spi.py`) with `'document_scan_pool'` and bump `RUNTIME_USER_VERSION` (`3 -> 4` in `_sqlite_ddl.py`) with an atomic SQLite migration step-migrating existing `version in (1, 2, 3)` DBs through the `run_state_records` table rebuild (recreating `idx_run_state_proj_kind` and pruning `"document_scan_pool"` rows at `(project_id, run_id, "document_scan_pool", seq=0)` to the latest 10 manifests per project while excluding manifests referenced by active `RUNNING`, `HOLD_CHECKPOINTED`, or `QUEUED` `run_id`s via latest `seq` on `record_kind = 'run_state'`).
    *   Key `DocumentScanPoolManifest` via canonical `sha256_jcs(...)` over the 11 inputs (`sources_fingerprint`, `docs_sha256`, `approved_scan_pages`, `ocr_receipts_sha256`, `active_ontology_rev_id`, `knowledge_source_sha256`, `catalog_descriptions_sha256`, `discovery_mode`, `domain_mode`, `containment_overlaps_sha256`, sorted `model_overrides`).
*   **Progress Phase & Non-Blocking Stage-2 Card (`events.py`, `_discovery_progress.py`, `guided_translator.py`, `_vault_views.py`, `web/src/`):**
    *   Add `"document_scan"` (and `"phase_b_doc_enrichment"` + optional `enrichment_retrieval_metrics`) to `DiscoveryProgressPayload` (`models/events.py`) and `DiscoveryProgressPhase` (`_discovery_progress.py` & `web/src/api/visibilityTypes.ts`), route `_discovery_run_phases.py:379-382` through validated `emit_discovery_progress()` with `redact_telemetry_text()`, wire `visibilitySelectors.ts` (`DISCOVERY_PHASES`) and `runActions.ts` (`getGuidedView` for `step4`), and render an expandable read-only `"Document & Table Scan"` panel (`DocumentScanSummaryCard.tsx` in `LiveDiscoveryProgressPanel.tsx`, `BusinessConceptsPage.tsx`, and `RunExplorerPage.tsx`) backed by `GET /api/v1/projects/{project_id}/runs/{rid}/guided-view` (`_vault_views.py`).
*   **Phase-A Excerpt Injection, Shared `browse_documents` MCP & `agy` Digest Parity:**
    *   Extend `GlossaryBootstrapPacket` (`models/grounding_packets.py`) with bounded `doc_excerpts` (`<= 4` x `<= 600` chars) and `table_role_hints` (omitted from `packet_sha256` when both are empty) so Phase A decodes cryptic DDL and extracts domain enums/entities in one pass.
    *   Add one `browse_documents(action="sections"|"search"|"read", ...)` MCP tool on `coord_server` and module-level `_COORD_TOOL_NAMES` (`mcp_broker.py`, `sdk_runner.py`, `subprocess_runner.py`), backed by `_mcp_doc_browse_tools.py`:
        *   Pre-seed `ctx.doc_block_index` inside `initialize_step4_broker()` / `JobMcpBroker.__init__` so `browse_documents` never parses PDFs lazily (even when Phase B is skipped).
        *   Cap at `<= 4` calls/run and `<= 64 KiB` payload (`cap_reached=True` + empty hits when reached); preserve `doc_browse_calls_used`, flat `Step4RunMetrics` keys, and `steward_answers` inside `coord_ask_domain_clarification()` checkpoint `resume_payload` so `finalize_discovery_turn_records()` (`_run_adapters.py`) retains them across MCP holds.
        *   Apply `redact_telemetry_text()` on `TOOL_CALL`/`TOOL_RESULT`; add `browse_documents` to `ontology-first-mate/SKILL.md` YAML `allowed_tools` + amend `Hard Rule 1` (which currently forbids calling raw page-reading tools directly, extended here to allow bounded `browse_documents` alongside `ground_documents`; if workspace-overridden `SKILL.md` omits `browse_documents`, fall back to pooled `ground_documents` packets and the `@page-range-scout` subagent with a diagnostic warning).
    *   Replace raw string slicing in `build_post_pin_projection_digest()` (`_discovery_run_ctx.py`) with atomic block-level packing (Priority 1 header/concepts/held tables -> Priority 2 `cross_cutting_blocks` -> Priority 3 blind spots -> Priority 4 clean-table excerpts; truncating `text_sanitized` before XML wrapping) so non-MCP `agy` runs never cut mid-`<untrusted_document_evidence>` XML tag.
*   **Deterministic Server-Side Contradiction Staging & Run-Level Telemetry (`_doc_contradictions.py`, `_doc_enrichment_verify.py`, `_mcp_tools.py`):**
    *   Implement the 5 deterministic schema-vs.-prose contradiction checks in sibling `_doc_contradictions.py` (preserving `D16`) via extended `verify_and_classify_enrichment_deltas(..., profiles, containment_overlaps, retrieved_blocks, ontology_waivers)`:
        *   *Check 1 (Enum Domain):* Proposed `AddEnumerationCode` / allowed-value set omits or conflicts with populated `TableProfile.observed_enum_values` (skipping when `pii_suppressed=True`).
        *   *Check 2 (BK Uniqueness / Lock):* Proposed BK violates `distinct_ratio < 0.99` / `null_ratio > 0.01` on `row_count_est >= 20` or collides with `EvolutionLockSpec`.
        *   *Check 3 (Populated Column Deprecation):* Profile-vs.-eff_ont omission diff or deprecation phrasing in `AddConcept` / `SetDescription` / `UpdateAttributeMetadata` / `AddSourceCitation` targeting a populated `TableProfile` column (`null_ratio < 1.0 and row_count_est > 0`) mentioned in retrieved doc blocks without a waiver.
        *   *Check 4 (Keyless Value-Object Split):* Proposed multi-attribute `AddConcept` splits columns from one table with `0` PK/BK (`table_bindings != []`, exempting doc-only abstract concepts with `table_bindings=[]` per `SCEN-04` and deduplicating with Gate 3 `ONT-AP-003`).
        *   *Check 5 (PII Dismissal):* Proposed `UpdateAttributeMetadata(is_pii=False)` or `AddConcept`/`AddAttribute` with `is_pii=False` on an `attr.is_pii` or `TableProfile.pii_tags`-flagged column is intercepted per-claim *before* `classify_delta_risk()` inside `verify_and_classify_enrichment_deltas()` (`_doc_enrichment_verify.py:375`), quarantining per-claim (`rejected_claims` / `diagnostics`) as `REJECTED` (`ONT_EVO_CONTRACT_VIOLATION`) with `ContradictionProvenance` and surfacing rejections via `coord_propose_ontology_delta()` while keeping the direct `classify_delta_risk()` contract intact.
    *   For Checks 1–4, attach `ReviewFlagKind` `"PROSE_SCHEMA_CONTRADICTION"` + `ContradictionProvenance` onto `StagedCandidateSpec` (and `EnrichmentProjectionResult` / `OntologyBundle.staged_candidates` / `OntologyConceptDetailResp`), forcing `risk_tier="HIGH_STRUCTURAL"` + `requires_confirmation=True` at Step-5 commit (without mid-run double-gating under `--steward-control=structural`).
    *   Accumulate `ctx.enrichment_verification_metrics` across batches in `_mcp_tools.py:386-390`, attach `GuidedRunView.document_scan_summary` + append flat scalar counts alongside existing Step-6 keys in `GuidedRunView.technical_drawer`, and regenerate `schemas/v2/{cli-spec,openapi}.json`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Retire Mode 1 Stateless CLI
*   **Pros:** Removes stateless CLI maintenance, `spec_stateless`, and duplicate parity tests; lets Step 4 focus exclusively on the managed Stage-2 app.
*   **Cons:** External coding agents (Claude Code, Codex, Antigravity) lose stateless composable CLI commands (`opendv ontology docs`, `ground`, `project`) to inspect PII-safe documents and verify citations in their own workflows.
*   **Reason for Rejection:** Rejected: the product requires both an opinionated managed app (Mode 2) and stateless composable CLI commands that external coding agents can invoke during data modeling.

### Alternative B: Bundle Micro-Embedding Models (`Model2Vec` or Quantized ONNX Micro-Transformers)
*   **Pros:** Adds semantic similarity scoring on heading-less prose without extra LLM calls.
*   **Cons:** Static 64-dim models (`Model2Vec` / `potion-base-2M`, ~16 MB) still fail to decode cryptic DDL (`enc_hdr`, `svc_cd`) and dilute on casual filler prose, while quantized ONNX micro-transformers (`arctic-embed-xs` / `bge-micro` + `onnxruntime`) add ~45–65 MB and cross-platform native binary fragility to the base wheel for laptop-scale (`< 300`-page) corpora.
*   **Reason for Rejection:** Rejected for this release: on `5–50` tables and `< 300` pages, LLM schema/document scanning, corpus abbreviation mining, BM25, and bounded document browsing handle casual wording directly without adding ~45–65 MB to the base wheel. Scoring stays separated behind an internal Python callable boundary so an optional `open-dv-py[embed]` extra can be evaluated later only if benchmarks on `>= 100`-page heading-less corpora show a recall gap.

### Alternative C: Formal Public Layer-2a Scorer SPI & CLI Flags Now
*   **Pros:** Exposes pluggable scorer registration and user-facing `--scorer` flags upfront.
*   **Cons:** Premature abstraction with only one concrete scorer (BM25 + identifier/code channels), likely guessing the wrong interface and leaking unused config knobs into `schemas/v2/cli-spec.json`.
*   **Reason for Rejection:** Rejected: keep an internal callable boundary inside Layer 2a with zero user-facing CLI flags until a second concrete scorer is benchmarked.

### Alternative D: Hard Topic Pooling (Partitioning Documents Exclusively to One Cluster)
*   **Pros:** Eliminates duplicate document excerpts across table clusters and simplifies per-cluster prompt sizing.
*   **Cons:** An imperfect initial guess on a cryptic table (`enc_hdr`) drops the only relevant document before column enrichment runs, and cross-cutting documents apply to all clusters.
*   **Reason for Rejection:** Rejected: soft pooling with globally reachable cross-cutting policies hoisted once avoids false exclusions while still bounding prompt size.

### Alternative E: Fold Document Outlines Solely Into Existing Phase A (No `"document_scan"` Phase)
*   **Pros:** Reuses `bootstrap_glossary_phase_a()` without adding a new progress phase or volatile runtime persistence.
*   **Cons:** `should_trigger_phase_a()` skips Phase A on FIBO (`>= 10%` match), user-supplied pinned glossary, and Wave-2 runs—leaving all three paths without document pooling, while Phase-A runs still cannot inspect pooled excerpts if pooling happens only post-Phase A. Users also wanted explicit progress visibility when document scanning runs.
*   **Reason for Rejection:** Rejected: `"document_scan"` must run uniformly across all entry modes (with `0` LLM calls when `docs == []` and 1 fused call for small corpora) and appear as a dedicated `"document_scan"` phase in Stage 2 and Run Explorer.

### Alternative F: Expose `list_sections` / `search_blocks` / `read_section` Under `opendv parse` or Overload `opendv ontology ground` (and Add 3 Separate MCP Tools)
*   **Pros:** Avoids adding a new `opendv ontology docs` subcommand group or updating `cli-spec.json` / `SKILL.md` tool lists.
*   **Cons:** `opendv parse` is strictly a single-file Layer-2 parser without cross-doc grounding alignment; `_commands_grounding.py` (`545` lines) already carries 8 distinct flag modes on `ground`; and adding 3 separate MCP tools (`list_sections`, `search_blocks`, `read_section`) triples coordinator tool schema definitions across 4 harnesses.
*   **Reason for Rejection:** Rejected: grouping `sections`, `search`, and `read` under `opendv ontology docs` (accepting `--ir`) paired with one `browse_documents(action=...)` MCP tool avoids overloading `opendv parse` or adding three separate MCP tool schemas across harnesses.

### Alternative G: Dedicated `doc_scan_cache` Table or Loose `.runtime/` JSON Files for Pre-Scan Persistence
*   **Pros:** `doc_scan_cache` (`CREATE TABLE IF NOT EXISTS`) avoids `CHECK`-constraint migration on `run_state_records`, while loose `.runtime/` JSON files avoid touching `runtime.sqlite` DDL or `RunRecordKind`.
*   **Cons:** `doc_scan_cache` adds an 8th table and new SPI methods to `RuntimeCoordinationStore`; loose JSON files split volatile state across SQLite and the filesystem, requiring custom ACL/locking and SSE replay on UI reload.
*   **Reason for Rejection:** Rejected: extending `RunRecordKind` (`'document_scan_pool'`) in `run_state_records` (with an atomic `RUNTIME_USER_VERSION` `3 -> 4` schema migration) reuses the existing `upsert_run_state` / `get_run_state` SPI without adding a new runtime table or loose filesystem state.

### Alternative H: Mode-1 Pool Manifest Import/Export (`opendv ontology pool --import`)
*   **Pros:** Allows external coding agents to serialize and replay soft-pooling manifests identically to Mode 2.
*   **Cons:** Introduces a new versioned external schema and extra CLI round-trips even though external agents already supply their own LLM reasoning over `opendv ontology docs` and `ground --query-terms`.
*   **Reason for Rejection:** Deferred: external agents compose `opendv ontology docs sections|search|read`, `opendv ontology ground --query-terms`, and `opendv ontology project --enrichment-deltas` directly.

### Alternative I: Strip Repeating PDF Headers/Footers in `LiteParsePdfParser` (`keep_headers_footers=False`)
*   **Pros:** Keeps boilerplate out of `ParsedDocumentIR` at parse time so all downstream consumers see cleaner text.
*   **Cons:** Mutates `PageSlice.canonical_text` and `canonical_text_sha256`, invalidating committed Wave-1 `DocumentMap`s, `DocumentCitationRef` offsets, parser goldens, and policy metadata that real clinical/legal PDFs place in headers/footers.
*   **Reason for Rejection:** Rejected after codebase audit: filtering repeating headers/footers solely inside Layer-2a `DocumentBlockIndex.build()` preserves Gate `V4` hash/offset immutability.

### Alternative J: Typed In-Text Pseudonyms (`<PERSON_1>`, `<EMAIL_1>`) Inside Quotable Blocks
*   **Pros:** Preserves conversational coreference in Slack/meeting dumps when multiple people appear in one block.
*   **Cons:** Synthetic tokens inside quotable block text cause agents to emit quotes containing `<PERSON_1>`, failing Gate `V4` verbatim raw-page matching and risking quasi-identifier leakage if not stripped before logs/exports.
*   **Reason for Rejection:** Rejected for quotable evidence blocks: clause-level splitting around PII/attribution boundaries into disjoint contiguous raw verbatim sub-spans joined with `[...]` lets any unbroken clause pass Gate `V4` with zero `<MASKED_PII>` or synthetic tokens.

### Alternative K: Advisory Stage-2 `ONT-AP` Only vs. Split Synchronous Stage-2 Blocking
*   **Pros:** Keeping `ONT-AP-001..003` strictly inside Stage-3 Gate `V6b` avoids mid-run staging failures during incremental chunked delta submissions.
*   **Cons:** Waiting until Stage 3 lets self-contained local anti-patterns (`AddConcept` wrapping a `looks_like_enum` column or self-contained keyless table-bound `AddConcept`) auto-stage as `LOW_DESCRIPTIVE` and waste an entire Stage-2 -> Stage-3 cycle before feedback reaches Mode-1 external agents or Mode-2 coordinators.
*   **Reason for Rejection:** Rejected full deferral: running only local, self-contained op invariants synchronously (`HIGH_STRUCTURAL` + `requires_confirmation=True` + fix hint) while deferring whole-graph relational rules (`<= 2`-attribute unlinked wrappers, `ONT-AP-004` orphans) to turn end / Stage-3 Gate `V6b` avoids chunk-order false positives while catching bad Concept wrappers immediately.

### Alternative L: LLM-Assisted Contradiction Extraction vs. Deterministic Schema/Delta Checks
*   **Pros:** An extra LLM judge pass could flag contradictory prose claims even when no `OntologyDelta` mentions the contested column or rule.
*   **Cons:** Adds non-deterministic latency, token spend, and false-positive noise without authoritative `TableProfile` / `EvolutionLockSpec` grounding.
*   **Reason for Rejection:** Rejected for this release: deterministic server-side checks against `TableProfile`, `PkContainmentOverlap`, and `EvolutionLockSpec` are zero-token and reproducible, with explicit documented recall bounds (they verify contradictions expressed in proposed deltas or omitted populated columns, leaving unproposed incidental prose comments out of scope).

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy (`FR-INT-02` — PII & Untrusted Evidence Isolation):**
    *   Every string sent to outbound LLM prompts (`"document_scan"`, Phase A, Phase B, `post_pin_digest`), Mode-1 `opendv ontology docs` / `ground` stdout, SSE `STAGE_UPDATE` / `TOOL_CALL` / `TOOL_RESULT` telemetry (`redact_telemetry_text`), and `runtime.sqlite` (`document_scan_pool`) passes `find_pii_spans(..., include_redacted_leaks=True)` + `sanitize_untrusted_text()`, covering rendered `text`, `caption`, `table_headers`, and `table_rows`.
    *   Zero raw PII and zero `<MASKED_PII>` / `[REDACTED_*]` placeholders enter `DocumentCitationRef.verbatim_quote`, `GraphAOntology` descriptions/names, or Stage-2/Run Explorer UI cards.
    *   Unapproved scanned pages (`needs_ocr=True` or `extracted_via == "ocr_text"` absent from `approved_scan_pages`) fail closed identically in Mode 1 and Mode 2 (`UNREDACTED_SCAN_BLOCKED` on citation resolution in `_citation_verify.py`; excluded up front in `DocumentBlockIndex.build()`).
*   **Performance & Latency (CPU-Only Laptop Target):**
    *   Target envelope: `5–50` tables, `1–20` documents, up to `~300` pages on a CPU-only laptop.
    *   Deterministic indexing + retrieval (`DocumentBlockIndex.build` + `retrieve_for_cluster` across 50 tables / 300 pages): `< 3s` CPU wall-clock via coalesced heading-less windows, `top_k <= 256` BM25 cap, inverted posting maps (`ident_raw`, `ident_subtokens`, `upper_codes`, `literal_codes`), and lazy memoized per-block PII scans.
    *   Mode-1 multi-step agent calls accept `--ir` JSON from `opendv parse extract` to avoid repeated PDF parsing across `sections` / `search` / `read`.
    *   Mode-2 LLM spend honors the scan budget slice and `<= 4` `browse_documents` call/run cap persisted in `RunCheckpointRecord.resume_payload`; all active files stay below `D16`.
*   **Rollout, Migration & Rollback:**
    *   `runtime.sqlite` bumps `RUNTIME_USER_VERSION` (`3 -> 4` in `_sqlite_ddl.py`) with an atomic migration rebuilding `run_state_records` across `version in (1, 2, 3)` while keeping `project.sqlite`, closed contracts (`ArtifactKind`), and `.opendv.zip` untouched (`Wave-1 -> Wave-2` compatible).
    *   `schemas/v2/cli-spec.json`, `schemas/v2/openapi.json`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts` regenerate deterministically via `export_contracts` and `bun run --cwd web codegen` (`schemas/v2/error-codes.json` and `schemas/v2/baseline-digests.json` remain frozen and validated by `--check-ast`).
    *   Rollback safety: Phase 1 ships independently of Phase 2. Because `runtime.sqlite` is volatile coordination cache and older `v3` binaries reject `user_version=4` in `ensure_wal_schema()`, rolling back from a Phase-2 `v4` build to Phase 1 requires deleting only volatile workspace-wide `.opendv/.runtime/runtime.sqlite` (zero impact on durable `project.sqlite` or `.opendv.zip`).

--------------------------------------------------------------------------------

## Risks & Mitigations

| Risk / Limit | Failure Mode / Impact | Concrete Mitigation |
| :--- | :--- | :--- |
| **Unformatted Human Names in Casual Prose** | CPU-only deterministic `find_pii_spans` + attribution prefixes do not run full statistical NER, so bare unstructured person names mid-sentence without `@handle` / email / structured PII patterns may survive egress. | Strip structured attribution headers (`From:/To:/Cc:/Author:/Owner:`, `Name <email>`, `@handle`, `Name (email)`) and note in user/operator docs that bare mid-sentence names without attribution markers require Stage-2/Phase-A Steward review. |
| **Short-Document Boilerplate False-Suppression** | Repeating table rows or short appendix disclaimers near `y0 <= 0.12` / `y1 >= 0.88` could be mistaken for headers/footers on short docs. | Require all 5 guards in `_index_prep.py` Section 1 (`page_count >= 3`, `block.kind != "table"`, `bbox is not None`, `<= 120` chars, `freq >= max(3, int(0.5 * page_count))`). |
| **Acronym (`Full Term (ABBR)`) & 1-Char Enum False Positives** | Ambiguous abbreviations (`TBD`, dates) or stray digits (`1`, `2`) could cross-link unrelated clusters. | Filter stopwords/dates/boilerplate, cap `<= 3` expansions/acronym (same-doc first), never feed 1-char literals into BM25, and gate 1-char enum matches on co-occurrence with table/column anchors. |
| **Workspace-Overridden `SKILL.md` Files** | Custom project copies of `ontology-first-mate/SKILL.md` may omit `browse_documents` from `allowed_tools` / `Hard Rule 1`. | Fall back to pooled `ground_documents` packets and the `@page-range-scout` subagent with a diagnostic warning whenever `browse_documents` is absent from active tool declarations. |
| **Scale Beyond 300 Pages / 50 Tables / 20 Docs** | Large enterprise dumps can exhaust `16 KiB` scan leads or the `~15%` scan slice. | On scan budget exhaustion, fall back deterministically to lexical/stem/shape soft pooling for remaining tables; keep `top_k <= 256` and posting-union bounds to bound per-cluster scoring work and avoid full-corpus scans. |
| **`D16` Module-Size Pressure** | Adding retrieval/verification/contradiction logic into existing 450–575 line files risks exceeding `D16`. | Pre-plan extracting dedicated helpers (`_index_prep.py`, `_pii_egress.py`, `_browse.py`, `_semantic_scan.py`, `_doc_contradictions.py`) so every active file stays well under `< 5,000` tokens. |

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation runs in two sequential phases. Phase 1 lands deterministic indexing, metadata propagation, Mode-1 browsing, 4-Gate `ONT-AP` enforcement, and Phase-1 tests; Phase 2 adds `"document_scan"`, `runtime.sqlite` soft-pooling, `browse_documents`, and contradiction staging.

### Layer-1 StrictModel Schema & Signature Appendix

All new/modified DTOs inherit `StrictModel` (`extra="forbid"`) and freeze exact wire names for `export_contracts` and `types.generated.ts`:

*   **`RetrievedDocumentBlock` additions (`src/opendv/models/enrichment.py`):**
    *   `span_modified_by_pii_shrink: bool = False` (true when PII/attribution prefix stripping modified block text; when true, `raw_char_start = raw_char_end = None` unless post-sanitization single clause is byte-verified against `norm_page[start:end]`).
    *   `pool_source: Literal["direct_pool", "cross_cutting_policy", "lexical_fallback"] | None = None`
    *   `matched_channels: list[str] = Field(default_factory=list)`
*   **`EnrichmentRetrievalMetrics` additions & aggregation (`src/opendv/models/enrichment.py`):**
    *   Added fields (all `int = Field(default=0, ge=0)` except `zero_match_clusters`): `blocks_stripped_boilerplate`, `windows_synthesized`, `abbreviations_mined_count`, `ocr_pages_hydrated`, `ocr_pages_approved_missing_receipt`, `blocks_shrunk_pii`, `control_chars_scrubbed`, `blocks_trimmed_budget`, plus `zero_match_clusters: list[str] = Field(default_factory=list)`.
    *   `aggregate_retrieval_metrics()`: take `max()` across index-wide counters (`docs_indexed`, `blocks_stripped_boilerplate`, `windows_synthesized`, `abbreviations_mined_count`, `ocr_pages_hydrated`, `ocr_pages_approved_missing_receipt`, `pages_skipped_unapproved_scan`), `sum()` across per-query counters (`blocks_scanned`, `blocks_returned`, `blocks_dropped_pii`, `blocks_shrunk_pii`, `control_chars_scrubbed`, `blocks_trimmed_budget`), and sorted union for `zero_match_clusters`.
*   **Cross-cutting policy ownership (`enrichment.py`, `grounding.py`, `_mcp_doc_grounding_tool.py`):**
    *   `StructuredEnrichmentPacket.cross_cutting_block_ids: list[str] = Field(default_factory=list)`
    *   `GroundingResponse.cross_cutting_blocks: list[RetrievedDocumentBlock] = Field(default_factory=list)` (`src/opendv/models/grounding.py`) and `"cross_cutting_blocks": list[dict[str, Any]]` key in `coord_ground_documents` response dict (`src/opendv/service/_mcp_doc_grounding_tool.py`, emitting `[]` on non-anchored calls at `L420-446`).
*   **New `StrictModel`s (`src/opendv/models/enrichment.py`):**
    *   `TableRoleHint`: `table_id: str`, `role: Literal["entity_table", "wide_multi_entity_candidate", "lookup_enum_table", "junction_link_table"]`, `reasons: list[str] = Field(default_factory=list)`.
    *   `DocumentBrowseSection`: `doc_id: str`, `filename: str`, `section_key: str`, `title: str`, `heading_path: list[str]`, `page_start: int = Field(ge=1)`, `page_end: int = Field(ge=1)`, `block_count: int = Field(ge=1)`, `char_count: int = Field(ge=0)`, `windowed: bool = False`.
    *   `DocumentBrowseHit`: `doc_id: str`, `filename: str`, `section_key: str`, `block_id: str`, `block_kind: str`, `heading_path: list[str]`, `page_number: int = Field(ge=1)`, `text_sanitized: str`, `score: float = Field(ge=0.0)`, `raw_char_start: int | None = Field(default=None, ge=0)`, `raw_char_end: int | None = Field(default=None, ge=0)`, `page_content_sha256: str`, `span_modified_by_pii_shrink: bool = False`.
    *   `DocumentBrowseResp`: `action: Literal["sections", "search", "read"]`, `doc_ids: list[str]`, `readiness_status: DocumentReadinessStatus` (`models/grounding.py:20-26`), `unapproved_scan_pages: list[int] = Field(default_factory=list)`, `sections: list[DocumentBrowseSection] = Field(default_factory=list)`, `hits: list[DocumentBrowseHit] = Field(default_factory=list)`, `truncated: bool = False`, `next_cursor: str | None = None`, `cap_reached: bool = False`, `metrics: EnrichmentRetrievalMetrics = Field(default_factory=EnrichmentRetrievalMetrics)`, `diagnostics: list[str] = Field(default_factory=list)`.
    *   `ContradictionProvenance`: `op_index: int | None = Field(default=None, ge=0)`, `check_id: Literal["ENUM_DOMAIN_MISMATCH", "BK_UNIQUENESS_OR_LOCK", "POPULATED_COL_DEPRECATION", "KEYLESS_VALUE_OBJECT_SPLIT", "PII_DISMISSAL"]`, `disposition: Literal["STAGED_HIGH_STRUCTURAL", "REJECTED"]`, `table_id: str`, `column_name: str | None = None`, `schema_fact: str`, `prose_claim: str`, `citation: DocumentCitationRef | None = None`.
    *   `EnrichmentProjectionResult` additions: `contradictions: list[ContradictionProvenance] = Field(default_factory=list)`, `blocked_review_deltas: list[OntologyDelta] = Field(default_factory=list)` (never auto-applied under Mode-1 `steward_control == "off"`).
*   **Phase-2 scan, checkpoint, progress & UI DTOs (`events.py`, `_discovery_progress.py`, `grounding_packets.py`, `wire_dtos_vault.py`, `wire_dtos_visibility.py`):**
    *   `GlossaryBootstrapPacket` additions (`src/opendv/models/grounding_packets.py`): `doc_excerpts: list[str] = Field(default_factory=list)` (`<= 4` strings/shard x `<= 600` chars) and `table_role_hints: list[TableRoleHint] = Field(default_factory=list)` — omitted from `packet_sha256` when both are empty, included when non-empty.
    *   `DiscoveryProgressPayload` (`src/opendv/models/events.py`) & `emit_discovery_progress()` (`src/opendv/service/workflows/_discovery_progress.py`): add `"document_scan"` and `"phase_b_doc_enrichment"` to `phase` `Literal[...]`, plus `enrichment_retrieval_metrics: dict[str, int | list[str]] | None = None`; trim `zero_match_clusters` then drop optional metrics if over `_MAX_PROGRESS_PAYLOAD_BYTES`, and for `"phase_b_doc_enrichment"` pin `stage="Retrieved document enrichment packets"`, `item_kind="document"`, `item_label=f"{ret_m.docs_indexed} doc(s)"`, `completed=len(packets)`, `total=len(packets)`.
    *   `RunCheckpointRecord.resume_payload` (`src/opendv/models/events.py:167`): flat scalar keys only — `prior_turns_used: int`, `prior_tokens_used: int`, `prior_reported_turns: int`, `prior_estimated_turns: int`, `doc_browse_calls_used: int` (passed at `_discovery_run.py:440-444` -> `build_final_hold_resume_payload()`, copied in `coord_ask_domain_clarification()` `_mcp_tools.py:430-434`, and restored into `Step4RunMetrics` at `_discovery_run.py:304`).
    *   `DocumentScanTableDecode` / `DocumentScanDecodeResp` (`src/opendv/models/enrichment.py`): flat list LLM output schema `guesses: list[DocumentScanTableDecode]` (`table_id: str`, `plain_english_meaning: str`, `query_terms: list[str]`, `cross_cutting_topics: list[str]`, `confidence: float = Field(ge=0.0, le=1.0)`).
    *   `DocumentScanPoolManifest` & `DocumentScanPoolSummary` (`src/opendv/models/wire_dtos_vault.py`): `DocumentScanPoolManifest` holds `schema_version: Literal[1] = 1`, `cache_key: str`, `table_guesses: list[DocumentScanTableDecode]`, `doc_section_digests: list[str]`, `cluster_pools: dict[str, list[str]]`, `global_policy_section_keys: list[str]`, `gating_counts: dict[str, int] = Field(default_factory=dict)`, `llm_calls_used: int`, `turns_used: int`, `tokens_used: int`, `fallback_triggered: bool = False`; `DocumentScanPoolSummary` projects `decoded_guesses: list[DocumentScanTableDecode] = Field(default_factory=list)`, `table_doc_groups: dict[str, list[str]] = Field(default_factory=dict)`, `global_policy_sections: list[str] = Field(default_factory=list)`, `gating_counts: dict[str, int] = Field(default_factory=dict)`.
    *   `GuidedRunView` (`src/opendv/models/wire_dtos_vault.py`): add `document_scan_summary: DocumentScanPoolSummary | None = None`; append new doc-enrichment keys alongside existing Step-6 keys in `technical_drawer` (`dict[str, str | int | list[str]]`, `"doc_scan_fallback"` encoded as `int` `0`/`1`, never `bool`): `"doc_scan_llm_calls"`, `"doc_scan_fallback"`, `"blocks_stripped_boilerplate"`, `"blocks_shrunk_pii"`, `"control_chars_scrubbed"`, `"citations_verified"`, `"citations_rejected_v4"`, `"contradictions_count"`, `"doc_browse_calls_used"`.
    *   `OntologyConceptDetailResp.contradictions: list[ContradictionProvenance] = Field(default_factory=list)` (`src/opendv/models/wire_dtos_visibility.py`) populated alongside `StagedCandidateSpec.contradictions` by `_visibility_ontology.py` and `_visibility_ontology_staged.py`.
    *   `EnrichmentDocInput.ocr_receipts_sha256: str = ""` (`src/opendv/service/workflows/_doc_enrichment.py`).
*   **Pinned Shared Function Signatures & Deterministic Constants:**
    *   `split_identifier_tokens(identifier: str, *, drop_stopwords: bool = False, stopwords: AbstractSet[str] = DDL_STOPWORDS) -> list[str]` (`src/opendv/models/pii_tokenizer.py`, re-exported alongside `DDL_STOPWORDS` in `src/opendv/grounding/unstructured/_anchors.py::__all__`; `drop_stopwords=True` in Layer-2a retrieval, `False` in `ONT-AP` / reranker helpers).
    *   `sanitize_untrusted_text_detailed(text: str) -> tuple[str, int, int]` (`src/opendv/grounding/kernel/pii_core.py`, returning `(cleaned, pii_or_placeholder_count, control_char_count)`).
    *   `BlockScorerFn = Callable[[DocumentBlockIndex, str, int], Mapping[str, float]]` (`src/opendv/grounding/unstructured/_browse.py`).
    *   `LexicalIndex.__init__(..., conditional_acronyms: Mapping[str, tuple[Sequence[str], AbstractSet[str], AbstractSet[str]]] | None = None)` (`src/opendv/grounding/kernel/lexical.py`).
    *   `retrieve_trimmed_enrichment_packets(..., seen_block_keys: set[tuple[str, str]] | None = None, cross_cutting_out: list[RetrievedDocumentBlock] | None = None)` (`src/opendv/service/workflows/_doc_enrichment.py`: keeps deprecated optional `seen_block_keys` and 3-tuple return in Phase 1 so existing callers remain intact until Phase 2).
    *   `classify_table_role_hint(tbl: TableProfile, overlaps: Sequence[PkContainmentOverlap]) -> TableRoleHint` (`src/opendv/verifier/_v6b_ontology_ap.py`: `"junction_link_table"` if `>= 2` outgoing PK containment FKs cover `>= 80%` of PK/columns; `"lookup_enum_table"` if `row_count_est <= 250` and single/composite PK + `<= 4` non-key cols; `"wide_multi_entity_candidate"` if `>= 12` cols and `>= 2` non-PK identifier groups; else `"entity_table"`).
    *   `lint_local_op_antipatterns(op: OntologyDelta, eff_ont: GraphAOntology, profiles: Sequence[SourceProfile], ontology_waivers: Sequence[OntologyWaiverSpec] = ()) -> list[VerifierDiagnostic]` (`src/opendv/verifier/_v6b_ontology_ap.py`: enforces Gate-3 `ONT-AP-001`, `ONT-AP-002` excluding whole-graph `<= 2`-attr check, `ONT-AP-003`, `ONT-AP-005`, honoring `is_diagnostic_waived()`).
    *   `verify_and_classify_enrichment_deltas(..., profiles: Sequence[SourceProfile] = (), containment_overlaps: Sequence[PkContainmentOverlap] = (), retrieved_blocks: Sequence[RetrievedDocumentBlock] = (), ontology_waivers: Sequence[OntologyWaiverSpec] = ())` (`src/opendv/service/workflows/_doc_enrichment_verify.py`: Phase-1 optional defaults; Phase 2 runs Checks 1–5 and intercepts Check 5 per claim before `classify_delta_risk()`).
    *   `format_step4_prompt(..., catalog_metadata: Mapping[str, TableMetadata] | None = None)` (`src/opendv/service/workflows/_discovery_run_ctx.py:288`: optional default `None` preserves Phase-1 callers) & `should_trigger_phase_a(..., ontology: GraphAOntology | None = None)` (`src/opendv/service/workflows/_discovery_run_phases.py:105`).
    *   `detect_prose_schema_contradictions(ops: Sequence[OntologyDelta], eff_ont: GraphAOntology, profiles: Sequence[SourceProfile], containment_overlaps: Sequence[PkContainmentOverlap], locks: Sequence[EvolutionLockSpec], retrieved_blocks: Sequence[RetrievedDocumentBlock], ontology_waivers: Sequence[OntologyWaiverSpec] = ()) -> tuple[dict[int, list[ContradictionProvenance]], list[int]]` (`src/opendv/service/workflows/_doc_contradictions.py`, returning `(provenance_by_op_index, rejected_op_indices)`).

---

### Target Files to Create/Modify

#### Phase 1 — Layer-1 Contracts, Layer-2a Clean Indexing, Metadata Propagation, 4-Gate Enforcement & Mode-1 CLI

1.  [`src/opendv/models/enrichment.py`](../../src/opendv/models/enrichment.py), [`src/opendv/models/grounding.py`](../../src/opendv/models/grounding.py), [`src/opendv/models/wire_dtos_discovery.py`](../../src/opendv/models/wire_dtos_discovery.py), [`src/opendv/models/_pii_spans.py`](../../src/opendv/models/_pii_spans.py), [`src/opendv/models/pii_tokenizer.py`](../../src/opendv/models/pii_tokenizer.py), [`src/opendv/models/_project_staging.py`](../../src/opendv/models/_project_staging.py) & [`src/opendv/models/project.py`](../../src/opendv/models/project.py) *(Modify)*
    *   In `enrichment.py`: extend `RetrievedDocumentBlock`, `EnrichmentRetrievalMetrics`, `StructuredEnrichmentPacket`, and `EnrichmentProjectionResult`; add `TableRoleHint`, `DocumentBrowse*`, and `ContradictionProvenance` per Schema Appendix.
    *   In `grounding.py`: add `cross_cutting_blocks: list[RetrievedDocumentBlock] = Field(default_factory=list)` onto `GroundingResponse`.
    *   In `wire_dtos_discovery.py`: flip `SourceAttachReq.include_catalog_comments` (`L151`) default from `False` to `True`.
    *   In `pii_tokenizer.py`: define `split_identifier_tokens(..., drop_stopwords=False)` and ISO-13616 Mod-97 length-table check `is_valid_iban()` inside `RE_IBAN`.
    *   In `pii_tokenizer.py` & `_pii_spans.py`: unify `detect_pii_in_value()` and `_replace_pii_spans()` on `find_pii_spans()` with `±32`-char context exemptions (`ICD-10`, `CPT`, `NDC`, `NPI`, tracking IDs).
    *   In `_project_staging.py` & `project.py`: add `"PROSE_SCHEMA_CONTRADICTION"` to `ReviewFlagKind` and `contradictions: list[ContradictionProvenance]` onto `StagedCandidateSpec`.

2.  `src/opendv/grounding/unstructured/_index_prep.py` *(Create)* & [`src/opendv/grounding/unstructured/_anchors.py`](../../src/opendv/grounding/unstructured/_anchors.py) *(Modify)*
    *   In `_index_prep.py`: implement `detect_boilerplate_block_ids()` using lowercased digit-`#` normalization and all five structural boilerplate guards.
    *   In `_index_prep.py`: implement `build_topical_windows()` splitting headingless blocks at `chars >= 800` and Jaccard `< 0.05` (cap `1,500` chars / `10` blocks).
    *   In `_index_prep.py`: implement `mine_corpus_abbreviations()` (`<= 3` expansions/acronym) and `extract_structured_one_char_codes()` from tables and inline code grammar.
    *   In `_anchors.py`: remove finance lexicons (`_DDL_STEM_EXPANSIONS`, `_BLIND_SPOT_LEXICONS`), accept `domain_expansions`/`extra_query_terms`, pass `drop_stopwords=True`, and re-export `split_identifier_tokens`/`DDL_STOPWORDS` in `__all__`.

3.  `src/opendv/grounding/unstructured/_pii_egress.py` *(Create)* & [`src/opendv/grounding/kernel/pii_core.py`](../../src/opendv/grounding/kernel/pii_core.py) *(Modify)*
    *   In `pii_core.py`: add `sanitize_untrusted_text_detailed()` counting `_ZERO_WIDTH_BIDI_RE`/`_CTRL_CHARS_RE` separately, and delegate `_replace_pii_spans_with_count()` to `find_pii_spans()`.
    *   In `_pii_egress.py`: scrub control chars, split `norm_page` at attribution/email regexes before normalization, and coalesce clean clauses `>= 12` chars.
    *   In `_pii_egress.py`: sanitize `caption`, `table_headers`, and `table_rows` into `text_sanitized` (`raw_char_* = None`) and segment `<MASKED_PII>` blocks without dropping them.

4.  `src/opendv/grounding/unstructured/_browse.py` *(Create)* & [`src/opendv/grounding/unstructured/_retriever.py`](../../src/opendv/grounding/unstructured/_retriever.py), [`src/opendv/grounding/unstructured/__init__.py`](../../src/opendv/grounding/unstructured/__init__.py) *(Modify)*
    *   In `_browse.py`: implement `list_index_sections()`, `search_index_blocks()`, and `read_index_section()` with `BlockScorerFn`, `"0"`-based cursor pagination, and `DocumentBrowseResp`.
    *   In `_retriever.py`: wire `_index_prep.py` + `_pii_egress.py`, build inverted posting maps, and sanitize `heading_path` via `sanitize_untrusted_text_detailed()` (`L411-415`).
    *   In `_retriever.py`: memoize `find_pii_spans()` lazily (`top_k <= 256`), gate unapproved OCR pages, and scope sibling expansions by `section_key` (`win_*`).
    *   In `__init__.py`: re-export `list_index_sections`, `search_index_blocks`, `read_index_section`, `DocumentBrowseResp`, and `BlockScorerFn` from `_browse.py`.

5.  [`src/opendv/grounding/kernel/lexical.py`](../../src/opendv/grounding/kernel/lexical.py), [`src/opendv/grounding/providers/fibo/knowledge_source.py`](../../src/opendv/grounding/providers/fibo/knowledge_source.py) & [`src/opendv/grounding/providers/glossary/knowledge_source.py`](../../src/opendv/grounding/providers/glossary/knowledge_source.py) *(Modify)*
    *   In `lexical.py`: remove global `_SEC_CONTEXT_TRIGGERS`/`_SEC_EXCLUSION_TOKENS` and accept `conditional_acronyms` on `LexicalIndex.__init__()`.
    *   In `fibo/knowledge_source.py`: pass `SEC_CONTEXT_TRIGGERS` and `SEC_EXCLUSION_TOKENS` from `fibo/acronyms.py` into `conditional_acronyms`.
    *   In `glossary/knowledge_source.py`: implement `expand_query_terms()` returning up to `16` deduplicated `label`, `aliases`, and `allowed_values` tokens.

6.  [`src/opendv/verifier/_v6b_ontology_ap.py`](../../src/opendv/verifier/_v6b_ontology_ap.py), [`src/opendv/verifier/_citation_verify.py`](../../src/opendv/verifier/_citation_verify.py) & [`src/opendv/service/workflows/_grounding_tentative_helpers.py`](../../src/opendv/service/workflows/_grounding_tentative_helpers.py) *(Modify)*
    *   In `_v6b_ontology_ap.py`: implement `classify_table_role_hint()` (`Gate 1`), tighten `ONT-AP-001..003` (`Gate 2`), and call `split_identifier_tokens(..., drop_stopwords=False)`.
    *   In `_v6b_ontology_ap.py`: implement Gate-3 `lint_local_op_antipatterns()` (`ONT-AP-001` wide-table, `ONT-AP-002` seq/metric/enum/code, `ONT-AP-003` keyless/fragile BK, `ONT-AP-005` `PII_ISOLATION`, `is_diagnostic_waived`).
    *   In `_citation_verify.py`: enforce OCR page approval on hydrated Mode-1 IRs without `DocumentMap` (`L320-323`).
    *   In `_grounding_tentative_helpers.py`: align `detect_ap12_tables()` and tentative table-role classification with Gate-1 `classify_table_role_hint()`.

7.  [`src/opendv/service/workflows/_ocr_hydration.py`](../../src/opendv/service/workflows/_ocr_hydration.py) & [`src/opendv/service/workflows/_doc_enrichment.py`](../../src/opendv/service/workflows/_doc_enrichment.py) *(Modify)*
    *   In `_ocr_hydration.py`: sort hydrated OCR blocks by `(page_number, in_page_order)` before `reading_order`, and compute canonical `ocr_receipts_sha256`.
    *   In `_doc_enrichment.py`: add `ocr_receipts_sha256` to `EnrichmentDocInput` and `DocBlockIndexCacheKey`, and remove duplicate `_BK_ID_STEMS` and safe-enum logic.
    *   In `_doc_enrichment.py`: keep optional `seen_block_keys` and 3-tuple return with `cross_cutting_out` while disabling cross-cluster drops via `cross_cutting_blocks`.
    *   In `_doc_enrichment.py`: implement `aggregate_retrieval_metrics()`, unblock clean tables (`blind_spots == []`), and pass `KnowledgeSource` stems and `extra_query_terms`.

8.  [`src/opendv/service/workflows/_grounding_projection.py`](../../src/opendv/service/workflows/_grounding_projection.py), [`src/opendv/service/workflows/_grounding_projection_helpers.py`](../../src/opendv/service/workflows/_grounding_projection_helpers.py), [`src/opendv/service/workflows/_grounding_orchestrator_helpers.py`](../../src/opendv/service/workflows/_grounding_orchestrator_helpers.py), [`src/opendv/service/workflows/_grounding_reranker_helpers.py`](../../src/opendv/service/workflows/_grounding_reranker_helpers.py), [`src/opendv/service/workflows/modeling_stateless.py`](../../src/opendv/service/workflows/modeling_stateless.py), [`src/opendv/service/workflows/_vault_proving.py`](../../src/opendv/service/workflows/_vault_proving.py), [`src/opendv/cli/commands_model.py`](../../src/opendv/cli/commands_model.py) & [`src/opendv/cli/_commands_sources.py`](../../src/opendv/cli/_commands_sources.py) *(Modify)*
    *   In `commands_model.py` (`L380-386`) and `_commands_sources.py` (`L104-110`): flip `--include-catalog-comments` default from `False` to `True`.
    *   In `modeling_stateless.py` (`L115`) and `_vault_proving.py` (`L275`): flip `include_catalog_comments` parameter default from `False` to `True`.
    *   In `_grounding_projection.py` & `_grounding_orchestrator_helpers.py`: thread `catalog_metadata` and `active_glossary_labels` into `fold_or_new()`, seeding blank descriptions with `SetDescription`.
    *   In `_grounding_projection_helpers.py` & `_grounding_reranker_helpers.py`: accept `catalog_metadata` descriptions during projection/reranking and call `split_identifier_tokens(..., drop_stopwords=False)`.

9.  `src/opendv/cli/_commands_docs_cli.py` *(Create)* & [`src/opendv/cli/commands_workflows.py`](../../src/opendv/cli/commands_workflows.py), [`src/opendv/cli/_commands_grounding.py`](../../src/opendv/cli/_commands_grounding.py), [`src/opendv/cli/_commands_glossary_cli.py`](../../src/opendv/cli/_commands_glossary_cli.py), [`src/opendv/service/workflows/ontology_stateless.py`](../../src/opendv/service/workflows/ontology_stateless.py), [`src/opendv/service/workflows/grounding_stateless.py`](../../src/opendv/service/workflows/grounding_stateless.py), [`src/opendv/service/workflows/_discovery_run_ctx.py`](../../src/opendv/service/workflows/_discovery_run_ctx.py), [`src/opendv/service/workflows/_doc_enrichment_verify.py`](../../src/opendv/service/workflows/_doc_enrichment_verify.py), [`src/opendv/service/_mcp_tools.py`](../../src/opendv/service/_mcp_tools.py), [`src/opendv/service/_mcp_tool_helpers.py`](../../src/opendv/service/_mcp_tool_helpers.py) & [`src/opendv/service/workflows/_visibility_ontology_staged.py`](../../src/opendv/service/workflows/_visibility_ontology_staged.py) *(Modify)*
    *   In `_commands_docs_cli.py` & `commands_workflows.py`: add `opendv ontology docs {sections|search|read}` with mutually exclusive single `Path | None` `--doc`/`--ir` and root `--json`.
    *   In `_commands_docs_cli.py`: enforce `"0"`-based cursor, `SYNTAX_INVALID_ARGUMENT`/`RESOURCE_NOT_FOUND` errors, `--ir` `doc_id` derivation, `--redact` `<MASKED_PII>`, and `--approved-scan-pages` matching.
    *   In `_commands_grounding.py`: add repeatable `--query-terms` option, rejecting it on `--project`, `--emit-rerank-packets`, or `--rerank-results` in `_validate_ground_flags()`.
    *   In `_commands_glossary_cli.py`: add `--ontology-waivers Path | None` (raising `SYNTAX_INVALID_ARGUMENT` on bare lists) and `"enrichment"` in `_VALID_SPEC_PARTS` (`L64` `Literal` cast).
    *   In `grounding_stateless.py` (`L112, 275, 399`): accept `extra_query_terms`, `catalog_metadata`, and `ontology_waivers`; forward `cross_cutting_blocks` without modifying `_discovery_ground_ops.py`.
    *   In `ontology_stateless.py`: accept `ontology_waivers`/`catalog_metadata`, extend `spec_stateless()` `schema_groups["enrichment"]` DTOs, and forward waivers to `apply_stateless_enrichment_deltas()`.
    *   In `_discovery_run_ctx.py`: fold `AddConcept` bindings/synonyms/citations, `AddTableBinding`, `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `AddExternalMapping`, `AddSynonym`, and `AddSourceCitation` in `build_eff_ont_and_attrs()`.
    *   In `_discovery_run_ctx.py`: update `format_step4_prompt(..., catalog_metadata=None)` (`120`/table, `80`/col, `<= 2,400` total), listing additive ops and `"[...]"` redaction/elision markers.
    *   In `_doc_enrichment_verify.py`: add optional schema/prose args, run Gate-3 `lint_local_op_antipatterns()`, and route `"off"` unwaived blocks to `blocked_review_deltas` (`"structural"`/`"all"` -> `steward_review_deltas`).
    *   In `_mcp_tools.py` (`coord_propose_ontology_delta`): load `ArtifactKind.ONTOLOGY_WAIVER` specs and surface Mode-1 blocked deltas alongside blocking diagnostics.
    *   In `_mcp_tool_helpers.py` (`L225`) & `_visibility_ontology_staged.py` (`L363`): guard tentative promotion and Pass 0 with `cand.requires_confirmation and cand.tentative_match is not None`.

10. **Phase-1 Checkpoint (Contracts, Docs & Regression Gate):**
    *   In contract & web generators: run `uv run python -m opendv.cli.export_contracts`, `uv run python scripts/generate_cli_reference.py`, and `bun run --cwd web codegen`.
    *   In [`tests/docs/test_m5_phase1_to_4_doc_sync.py`](../../tests/docs/test_m5_phase1_to_4_doc_sync.py) & [`docs/designs/SITEMAP.md`](SITEMAP.md) (`L14`): register this design spec in `ALL_DESIGN_DOCS` and update subcommand count `97 -> 100`.
    *   Run Phase-1 pytest suites in Verification Plan (including `test_non_financial_enrichment_and_casual_prose.py` Phase-1 cases and `test_enrichment_cli.py` subcommand count `100`).

#### Phase 2 — `"document_scan"` Phase, `RunRecordKind` Persistence, `browse_documents`, `agy` Parity & Contradictions

11. [`src/opendv/models/enrichment.py`](../../src/opendv/models/enrichment.py), [`src/opendv/models/events.py`](../../src/opendv/models/events.py), [`src/opendv/models/project_spi.py`](../../src/opendv/models/project_spi.py), [`src/opendv/models/policy.py`](../../src/opendv/models/policy.py), [`src/opendv/models/grounding_packets.py`](../../src/opendv/models/grounding_packets.py), [`src/opendv/models/wire_dtos_vault.py`](../../src/opendv/models/wire_dtos_vault.py) & [`src/opendv/models/wire_dtos_visibility.py`](../../src/opendv/models/wire_dtos_visibility.py) *(Modify)*
    *   In `enrichment.py`: add `DocumentScanTableDecode` and `DocumentScanDecodeResp` strict schemas.
    *   In `events.py`: extend `DiscoveryProgressPayload` (`"document_scan"`, `"phase_b_doc_enrichment"`, `enrichment_retrieval_metrics`) and pin flat scalar `resume_payload` keys.
    *   In `project_spi.py` & `policy.py`: add `"document_scan_pool"` to `RunRecordKind` and `"document_scan"` to `VALID_MODEL_OVERRIDE_TARGETS` only (not `AGENT_PACK_IDS`).
    *   In `grounding_packets.py`: add `doc_excerpts` and `table_role_hints` to `GlossaryBootstrapPacket`, omitting both from `packet_sha256` when empty.
    *   In `wire_dtos_vault.py` & `wire_dtos_visibility.py`: add `DocumentScanPoolManifest`/`Summary`, `GuidedRunView.document_scan_summary`, `technical_drawer` scalar keys, and `OntologyConceptDetailResp.contradictions`.

12. [`src/opendv/project/stores/_sqlite_ddl.py`](../../src/opendv/project/stores/_sqlite_ddl.py), [`src/opendv/project/stores/runtime_sqlite.py`](../../src/opendv/project/stores/runtime_sqlite.py) & [`src/opendv/project/stores/_runtime_queries.py`](../../src/opendv/project/stores/_runtime_queries.py) *(Modify)*
    *   In `_sqlite_ddl.py`: bump `RUNTIME_USER_VERSION` (`3 -> 4`) and atomically rebuild `run_state_records` (`RUNTIME_DDL` -> copy -> recreate `idx_run_state_proj_kind`).
    *   In `runtime_sqlite.py` & `_runtime_queries.py`: save `"document_scan_pool"` at `seq=0` and look up manifests via `list_run_states()`.
    *   In `_runtime_queries.py` (`upsert_run_state`): prune old `"document_scan_pool"` rows past 10 per project, sparing latest-`seq` `run_state` active runs (`RUNNING`/`HOLD_CHECKPOINTED`/`QUEUED`).

13. `src/opendv/service/workflows/_semantic_scan.py` *(Create)* & [`src/opendv/service/workflows/_discovery_run.py`](../../src/opendv/service/workflows/_discovery_run.py), [`src/opendv/service/workflows/_discovery_run_post.py`](../../src/opendv/service/workflows/_discovery_run_post.py), [`src/opendv/service/workflows/_run_adapters.py`](../../src/opendv/service/workflows/_run_adapters.py), [`src/opendv/service/workflows/_discovery_run_phases.py`](../../src/opendv/service/workflows/_discovery_run_phases.py), [`src/opendv/service/workflows/_discovery_progress.py`](../../src/opendv/service/workflows/_discovery_progress.py), [`src/opendv/service/workflows/_glossary_packets.py`](../../src/opendv/service/workflows/_glossary_packets.py) & [`src/opendv/service/workflows/_glossary_bootstrap.py`](../../src/opendv/service/workflows/_glossary_bootstrap.py) *(Modify)*
    *   In `_semantic_scan.py`: implement `run_document_scan_and_pool()` with `0`-call `docs == []` fast-path, `ground_symbolic()` (`>= 0.6500`), and `<= 15`-table / `<= 30`-page fusion.
    *   In `_semantic_scan.py`: run `AgentTurnRequest(agent_id="document_scan", model_tier="STANDARD_WORKER", allowed_tools=[], output_schema=DocumentScanDecodeResp)`, falling back to lexical pooling on budget exhaustion.
    *   In `_semantic_scan.py`: compute 11-input canonical `sha256_jcs` cache key and pool `<= 8` doc blocks/cluster into `DocumentScanPoolManifest`.
    *   In `_discovery_run.py` (`L304-444`): run `run_document_scan_and_pool()` before `should_trigger_phase_a()`, restore `Step4RunMetrics`, clamp budgets, and pass hold scalars to `build_final_hold_resume_payload()`.
    *   In `_discovery_run_post.py` & `_run_adapters.py`: persist `doc_browse_calls_used` and flat `Step4RunMetrics` scalars in `finalize_discovery_turn_records()` using single-deduction accounting.
    *   In `_discovery_run_phases.py`: add `ontology: GraphAOntology | None = None` to `should_trigger_phase_a()` (`L105`), pass `catalog_metadata`, and call `emit_discovery_progress()` (`L379-382`).
    *   In `_discovery_progress.py`: extend `DiscoveryProgressPhase`, add `enrichment_retrieval_metrics` trimming (`_MAX_PROGRESS_PAYLOAD_BYTES`), and pin `"phase_b_doc_enrichment"` progress stage fields.
    *   In `_glossary_bootstrap.py` & `_glossary_packets.py`: thread scan pool `doc_excerpts` and `table_role_hints` via `run_phase_a_bootstrap_hold()` -> `bootstrap_glossary_phase_a()` -> `build_bootstrap_packets()`.

14. `src/opendv/service/_mcp_doc_browse_tools.py` *(Create)* & [`src/opendv/service/mcp_broker.py`](../../src/opendv/service/mcp_broker.py), [`src/opendv/service/_mcp_tools.py`](../../src/opendv/service/_mcp_tools.py), [`src/opendv/service/_mcp_doc_grounding_tool.py`](../../src/opendv/service/_mcp_doc_grounding_tool.py), [`src/opendv/agents/sdk_runner.py`](../../src/opendv/agents/sdk_runner.py), [`src/opendv/agents/subprocess_runner.py`](../../src/opendv/agents/subprocess_runner.py) & [`src/opendv/agents/packs/ontology-first-mate/SKILL.md`](../../src/opendv/agents/packs/ontology-first-mate/SKILL.md) *(Modify)*
    *   In `_mcp_doc_browse_tools.py`: implement `browse_documents(action="sections"|"search"|"read", ...)` capped at `4` calls/run and `<= 64 KiB` payload (`cap_reached=True` on call `5`).
    *   In `mcp_broker.py`: seed `doc_block_index`, `prior_resume_payload`, `doc_browse_calls_used`, and `Step4RunMetrics` scalars on `BrokerToolContext` in `JobMcpBroker.__init__()`, and register `browse_documents`.
    *   In `_mcp_doc_grounding_tool.py`: populate `"cross_cutting_blocks"` (returning `[]` on non-anchored calls, `L420-446`) without consuming blocks across tables.
    *   In `_mcp_tools.py`: hold `BrokerToolContext` fields and `args_redacted`, preserve hold scalars in `coord_ask_domain_clarification()` (`L430-434`), and accumulate `ctx.enrichment_verification_metrics`.
    *   In `sdk_runner.py` & `subprocess_runner.py`: add `"browse_documents"` to `_COORD_TOOL_NAMES` (`L55-63`) and `"document_scan"` to `request.agent_id` fast-model tuple (`L293`).
    *   In `ontology-first-mate/SKILL.md`: allow `browse_documents`, amend `Hard Rule 1` + `"[...]"` non-quotable rule, and fall back to `ground_documents`/`@page-range-scout` on override.

15. `src/opendv/service/workflows/_doc_contradictions.py` *(Create)* & [`src/opendv/service/workflows/_doc_enrichment_verify.py`](../../src/opendv/service/workflows/_doc_enrichment_verify.py), [`src/opendv/service/workflows/_discovery_run_ctx.py`](../../src/opendv/service/workflows/_discovery_run_ctx.py), [`src/opendv/service/workflows/_vault_views.py`](../../src/opendv/service/workflows/_vault_views.py), [`src/opendv/service/workflows/_visibility_ontology.py`](../../src/opendv/service/workflows/_visibility_ontology.py), [`src/opendv/service/workflows/_visibility_ontology_staged.py`](../../src/opendv/service/workflows/_visibility_ontology_staged.py) & [`src/opendv/service/guided_translator.py`](../../src/opendv/service/guided_translator.py) *(Modify)*
    *   In `_doc_contradictions.py`: implement Checks 1–5 returning `(provenance_by_op_index, rejected_op_indices)` via `ContradictionProvenance(op_index=...)`.
    *   In `_doc_enrichment_verify.py`: intercept Check 5 before `classify_delta_risk()` (`L375`) for `attr.is_pii`/`TableProfile.pii_tags`, quarantining `RejectedEnrichmentClaim(error_code=ONT_EVO_CONTRACT_VIOLATION)` per claim.
    *   In `_doc_enrichment_verify.py`: attach `"PROSE_SCHEMA_CONTRADICTION"` and `ContradictionProvenance` (Checks 1–4) onto `StagedCandidateSpec`, forcing `HIGH_STRUCTURAL` confirmation at Step-5 commit.
    *   In `_discovery_run_ctx.py`: pack `build_post_pin_projection_digest()` atomically by Priority 1–4, truncating `text_sanitized` before XML wrapping.
    *   In `_vault_views.py` (`build_vault_guided_view`): resolve Step-4 `run_id` (`run_id` or `view.last_step4_run_id`), loading `"document_scan_pool"` and checkpoint/event telemetry counters.
    *   In `guided_translator.py` (`translate_run_view`): forward `document_scan_summary` and append new scalar telemetry keys alongside existing Step-6 keys in `GuidedRunView.technical_drawer`.
    *   In `_visibility_ontology_staged.py` & `_visibility_ontology.py`: add `contradictions` onto `StagedConceptAggregate`, merge `cand.contradictions` in `_attach_candidate_meta()`, and populate `OntologyConceptDetailResp.contradictions`.

16. `web/src/components/DocumentScanSummaryCard.tsx` *(Create)* & [`web/src/api/visibilityTypes.ts`](../../web/src/api/visibilityTypes.ts), [`web/src/store/visibilitySelectors.ts`](../../web/src/store/visibilitySelectors.ts), [`web/src/store/runActions.ts`](../../web/src/store/runActions.ts), [`web/src/components/ontologyQueueHelpers.ts`](../../web/src/components/ontologyQueueHelpers.ts), [`web/src/components/LiveDiscoveryProgressPanel.tsx`](../../web/src/components/LiveDiscoveryProgressPanel.tsx), [`web/src/components/OntologyExplorerTab.tsx`](../../web/src/components/OntologyExplorerTab.tsx), [`web/src/components/ExtractedEvidenceTab.tsx`](../../web/src/components/ExtractedEvidenceTab.tsx), [`web/src/components/ExtractedEvidenceInspectorPane.tsx`](../../web/src/components/ExtractedEvidenceInspectorPane.tsx), [`web/src/components/Step4HoldPanels.tsx`](../../web/src/components/Step4HoldPanels.tsx), [`web/src/pages/BusinessConceptsPage.tsx`](../../web/src/pages/BusinessConceptsPage.tsx) & [`web/src/pages/RunExplorerPage.tsx`](../../web/src/pages/RunExplorerPage.tsx) *(Modify)*
    *   In `visibilityTypes.ts`: extend `DiscoveryProgressPhase` (`"document_scan" | "phase_b_doc_enrichment"`), add `enrichment_retrieval_metrics`, and re-export `DocumentScanPoolSummary` and `ContradictionProvenance`.
    *   In `visibilitySelectors.ts` & `runActions.ts`: add new phases to `DISCOVERY_PHASES` and fetch `api.getGuidedView(pid, runId)` for `step4` runs.
    *   In `ontologyQueueHelpers.ts`: map `"PROSE_SCHEMA_CONTRADICTION"` -> `"Prose / Schema Contradiction"` in `formatReviewFlagLabel()`.
    *   In `DocumentScanSummaryCard.tsx`: render expandable read-only `"Document & Table Scan"` card showing decoded table guesses, table-doc groups, and gating counts.
    *   In `LiveDiscoveryProgressPanel.tsx` & `RunExplorerPage.tsx`: render `"document_scan"` / `"phase_b_doc_enrichment"` telemetry and embed `DocumentScanSummaryCard` + `technical_drawer` doc counters.
    *   In `BusinessConceptsPage.tsx` & `OntologyExplorerTab.tsx`: render `ContradictionProvenance` badges and schema-vs.-prose comparison cards on staged concept views.
    *   In `ExtractedEvidenceTab.tsx` & `ExtractedEvidenceInspectorPane.tsx`: display `ContradictionProvenance` prose excerpts and verified doc span citations inside inspector panes.
    *   In `Step4HoldPanels.tsx`: show Step-4 hold document scan diagnostics, `browse_documents` usage, and single-deduction remaining budget scalars.

#### Contracts, Docs & Test Suites (Both Phases)

17. [`schemas/v2/cli-spec.json`](../../schemas/v2/cli-spec.json), [`schemas/v2/openapi.json`](../../schemas/v2/openapi.json), [`docs/16-cli-reference.md`](../16-cli-reference.md), [`web/src/api/types.generated.ts`](../../web/src/api/types.generated.ts), [`docs/components/grounding/README.md`](../components/grounding/README.md), [`docs/components/grounding/user-guide.md`](../components/grounding/user-guide.md), [`docs/components/grounding/contributor-guide.md`](../components/grounding/contributor-guide.md), [`.agents/skills/opendv-grounding/SKILL.md`](../../.agents/skills/opendv-grounding/SKILL.md) & [`docs/designs/SITEMAP.md`](SITEMAP.md) *(Modify — Phase-2 Final Sync)*
    *   In contract & web generators: re-run `uv run python -m opendv.cli.export_contracts`, `uv run python scripts/generate_cli_reference.py`, and `bun run --cwd web codegen`.
    *   In grounding docs (`docs/components/grounding/`) & `SKILL.md`: document `"document_scan"`, `opendv ontology docs`, `browse_documents`, `include_catalog_comments=True`, and `--ontology-waivers`.
    *   In `docs/designs/SITEMAP.md`: update this design spec status from `Proposed` to `Implemented` upon completion.

18. `tests/grounding/test_non_financial_enrichment_and_casual_prose.py` *(Create)*, `tests/project/test_runtime_sqlite_v4_migration.py` *(Create)* & [`tests/cli/test_enrichment_cli.py`](../../tests/cli/test_enrichment_cli.py), [`tests/verifier/test_v6b_antipatterns.py`](../../tests/verifier/test_v6b_antipatterns.py), [`tests/service/test_doc_enrichment_and_steward_control.py`](../../tests/service/test_doc_enrichment_and_steward_control.py), [`tests/service/test_stage2_progress_and_glossary_resume.py`](../../tests/service/test_stage2_progress_and_glossary_resume.py) *(Modify)*
    *   In `test_non_financial_enrichment_and_casual_prose.py` (Phase 1 & 2): cover all 4 offline benchmark suites, revoked OCR pages, and zero-width PII.
    *   In `test_enrichment_cli.py` & `test_v6b_antipatterns.py` (Phase 1): update subcommand count `97 -> 100` and test `docs` CLI, waivers, and `ONT-AP-001..005`.
    *   In `test_runtime_sqlite_v4_migration.py` (Phase 2): verify `v1..v3 -> v4` rebuild, `> 10` active-run pruning guard, and rollback recovery.
    *   In `test_doc_enrichment_and_steward_control.py` & `test_stage2_progress_and_glossary_resume.py` (Phase 2): verify browse cap, `SKILL.md` fallback, scan budget, Check 5, and `phase_b_doc_enrichment` telemetry.

### Verification Plan

Run from the `open-dv` repository root (or active feature worktree) after each phase checkpoint and before final sign-off:

*   **Contract & Baseline Parity (Phase 1 & Phase 2 Checkpoints):**
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast`
    *   `uv run python scripts/generate_cli_reference.py && git diff --exit-code docs/16-cli-reference.md`
    *   `bun run --cwd web codegen && git diff --exit-code web/src/api/types.generated.ts`
*   **Architecture, `D16` Token Budget (`< 5,000`), & Doc-Sync Gates:**
    *   `uv run pytest tests/architecture/ tests/docs/ tests/parity/test_public_datasets_manifest.py -v`
*   **Targeted Phase Suites:**
    *   `uv run pytest tests/grounding/ tests/verifier/ tests/service/ tests/cli/ tests/project/ -m "not live_provider" -v`
*   **Full Non-Live Python Regression:**
    *   `uv run pytest tests/models/ tests/grounding/ tests/sources/ tests/verifier/ tests/storage/ tests/project/ tests/service/ tests/api/ tests/cli/ tests/parity/ -m "not live_provider" -v`
*   **Quantitative Acceptance Thresholds:**
    *   Asset Management 4-table `recall@8 >= 0.85` (`tests/grounding/test_structured_anchored_retrieval.py::test_am_cryptic_benchmark_recall_at_8_and_zero_leaks`).
    *   Held-out FIBO calibration preserved (`top1_acc=0.9615`, `no_match_f1=0.875` in `tests/grounding/test_grounding_kernel_and_calibration.py:1877-1878`).
    *   Doc-only abstract concepts (`SCEN-04`, empty `table_bindings` with citations) and `Wave-1 -> Wave-2` `EvolutionLockSpec` non-regression (`tests/service/test_doc_enrichment_and_steward_control.py`).
    *   100% Gate `V4` citation pass rate on surviving clauses, 0 raw PII / `<MASKED_PII>` leaks across all 4 offline suites, and `< 3s` CPU wall-clock on 300-page / 50-table indexing + retrieval (`tests/grounding/test_non_financial_enrichment_and_casual_prose.py`).
*   **Lint, Typecheck & Security Scan:**
    *   `uv run ruff check src tests scripts`
    *   `uv run mypy src tests/helpers`
    *   `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/`
*   **Web Workbench Build & Tests (Phase 2 Checkpoint):**
    *   `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test`

--------------------------------------------------------------------------------

*Drafted with EGM*
