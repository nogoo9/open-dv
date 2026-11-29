# Module 1B: Unstructured Ontology Grounding & Step-4 Unification

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-11-28
*   **Component README:** [`docs/components/grounding/README.md`](../components/grounding/README.md) · **User Guide:** [`docs/components/grounding/user-guide.md`](../components/grounding/user-guide.md) · **Contributor Guide:** [`docs/components/grounding/contributor-guide.md`](../components/grounding/contributor-guide.md) · **CLI Reference:** [`docs/16-cli-reference.md`](../16-cli-reference.md)

--------------------------------------------------------------------------------

## Overview

`open-dv` V2 compiles five-zone Data Vault 2.0 (`DV 2.0`) schemas from a single domain ontology (`GraphAOntology`). Today, tabular sources (SQLite, DuckDB, Postgres, CSV, Parquet) and unstructured documents (`.pdf`, `.docx`, `.md`, `.txt`) take divergent paths through ontology grounding:

*   **Structured sources** run through **Module 1A** (`src/opendv/grounding/structured/`), Step-4 Model Context Protocol (`MCP`) tools (`ground_columns`), server-minted `GroundingReceipt` records, `OntologyDelta` staging, Step-5 citation/receipt validation, and Step-6 Data Vault synthesis.
*   **Unstructured documents** are parsed into Layer-1 Intermediate Representation (`ParsedDocumentIR`) and `DocumentMap` structures by `opendv.parsing`, then handed to Step-4 agents as bare metadata lines (`doc_id`, `source`, `file`, `pages`) with no deterministic document grounding engine, no `ground_documents` MCP tool, no persistent project glossary composition, and no `GroundingReceipt` path for document-backed standards mappings.
*   **Harness asymmetry** restricts Step-4 MCP broker access to `claude-cli`. `agy` runs single-turn without an MCP config, and `SdkHarnessRunner` (`claude`, `gemini`) passes static stub dictionaries without executing an MCP client loop against `request.broker_url`.

This design specifies four coordinated deliverables to close that gap:

1.  **All-Harness Step-4 MCP Access:** Wire `agy --sandbox` (via ephemeral `.agents/mcp_config.json` and session `--settings` permissions) and `SdkHarnessRunner` (`claude`, `gemini` via a bounded MCP client tool loop) so all four harnesses invoke the same Step-4 broker tools.
2.  **Layer-2a Module 1B (`src/opendv/grounding/unstructured/`):** Build a synchronous, deterministic document mention and embedded-table grounding engine over `ParsedDocumentIR` and `DocumentBlock(kind="table")`, computing raw `DocumentCitationRef` spans filtered against `pii_tokenizer` detections and querying an `OverlayKnowledgeSource` hydrated in Layer 4 with both committed and uncommitted in-run `staged_candidate` tabular concepts.
3.  **Step-4 Diagnostics, Delta Fixes, Project Glossary Persistence & Receipts:** Persist validated YAML glossaries inside `project.sqlite` (`rev_kind="project_glossary"`) and `.opendv.zip`, compose `ProjectGraphASource`, `GlossaryKnowledgeSource`, and Financial Industry Business Ontology (`FIBO`) `FiboKnowledgeSource`, surface bounded document outlines and status diagnostics in `format_step4_prompt`, fix `AddSynonym` and `SetDescription` enrichment bugs, and validate document and glossary `GroundingReceipt` records through Step 5 and bundle import.
4.  **Additive CLI/REST Parity:** Extend `OntologyGroundReq`, `GroundingResponse`, and `opendv ontology ground` (`--doc`, `--input --doc`, `--project`) with updated `schemas/v2/{openapi,cli-spec}.json` contracts.

### Domain & Architecture Terms Used in This Document

| Term | Meaning |
| :--- | :--- |
| **`GraphAOntology`** | Canonical conceptual domain ontology committed at Step 5 and compiled into five-zone DV 2.0 tables at Step 6. |
| **`ParsedDocumentIR` / `DocumentMap`** | Layer-1 immutable full parse (`ParsedDocumentIR` blocks and raw page text) and persisted metadata index (`DocumentMap`: flat `OutlineNode`, `PageMapSpec.table_headers`, `canonical_text_sha256`). |
| **`OverlayKnowledgeSource` / `CompositeKnowledgeSource`** | Synchronous Layer-2a `KnowledgeSource` wrappers that combine committed/staged `GraphAOntology` concepts (`ProjectGraphASource`), a project `GlossaryKnowledgeSource`, and `FiboKnowledgeSource`. |
| **`GroundingReceipt`** | Server-minted provenance record binding a standard URI (`ExternalMapping`) and confidence score to verified source metadata (`column`, `table_anchor`, `document_concept`, or `document_table`). |
| **`Path B1`** | Grounding path for domain concepts absent from reference standards that are empirically anchored to project table columns (`table_bindings`) or document citations (`source_citations`). |
| **`SCEN-01`–`SCEN-09` & `AP-11`** | V2 grounding evolution scenarios (`SCEN-04`: single-occurrence [`1x`] planned doc-only concept with `table_bindings=[]`; `SCEN-07`: receipt anti-laundering) and anti-pattern `AP-11` (creating duplicate Hub concepts for the same business entity). |
| **Gate `V4` & `DV-COL-001`** | Gate `V4`: deterministic verification that citations match raw `PageSlice.canonical_text` slices without `<MASKED_PII>` placeholders. `DV-COL-001`: invariant requiring physical table columns in `table_bindings` to participate deterministically in vault modeling. |
| **`D16`, `D28`, `V2_LAYER_BANS`, `JCS`** | `D16`: `< 5,000` `cl100k_base` tokens per active module. `D28`: zero silent synthetic fallbacks. `V2_LAYER_BANS`: strict layer isolation (`L1` models, `L2A`/`L2B` grounding/parsing/sources/verifier, `L3` agents, `L4` service, `L5` API/CLI). `JCS`: RFC 8785 JSON Canonicalization Scheme. |

--------------------------------------------------------------------------------

## The Problem

Six codebase issues prevent unstructured documents and glossaries from working end-to-end across all agent harnesses:

1.  **Step-4 MCP Broker Asymmetry Across Harnesses:**
    `claude-cli` receives `--mcp-config`, `--strict-mcp-config`, and `--allowedTools mcp__opendv_broker__*` in `subprocess_runner.py`. `agy` is invoked without MCP configuration, preventing `@page-range-scout` dispatch, `ground_columns`, `search_fibo`, and iterative delta staging. `SdkHarnessRunner` (`claude` and `gemini` in `sdk_runner.py`) emits stub dictionaries from `select_sdk_tools()` and stops after a single model response without opening an MCP client session to `request.broker_url`. Meanwhile, `coord_search_fibo` (`service/_mcp_tools.py`) queries `ctx.bm25_matcher`, which is currently bound to the FIBO-only `FiboPackQueryAdapter` (ignoring project glossaries), and `_discovery_run.py` constructs `JobMcpBroker` without `source_path_resolver`, causing lazy page reads on uploaded files to fail.
2.  **Missing Layer-2a Unstructured Grounding Engine & Calibration Mismatch:**
    No document grounding engine exists in `src/opendv/grounding/`. Module 1A's Logit-Normal calibration (`kernel/calibration.py`) requires tabular effective sample size (`n_eff > 0`) and a `"shape_range"` channel fitted on `190` SQL columns, and strips SQL suffixes (`_id`, `_cd`). Applying SQL column calibration or coercing embedded PDF/DOCX `DocumentBlock(kind="table")` headers into synthetic `table_bindings` (`DV-COL-001`) distorts probabilities and breaks downstream schema invariants.
3.  **Mixed-Run Duplicate Concept Risk (`AP-11`) & Metadata-Only Step-4 Prompt Context:**
    `_hydrate_project_state` (`_mcp_grounding_tool.py`) loads only previously committed `ontology_version` revisions, ignoring uncommitted `staged_candidate` tabular concepts created earlier in the same Step-4 run. Document grounding therefore cannot fold onto in-run staged tabular Hub concepts (`AP-11`). Meanwhile, `_discovery_run_ctx.py` parses every ready document eagerly to emit bare `doc_id`, `source`, `file`, and `pages` lines, skips absent documents, omits readiness and scan warnings on unapproved scanned documents, silently maps unapproved pages to empty strings, and discards `DocumentMap` outlines and table headers.
4.  **PII Redaction vs. Raw Citation Verification Conflict:**
    `ChunksProjector` strips `char_start` / `char_end` offsets under `redaction="on"` and replaces sensitive strings with `<MASKED_PII>`. Step-5 `citations.py` and Step-6 Gate `V4`, however, verify raw substrings and `canonical_text_sha256` against `PageSlice.canonical_text` and reject any citation containing `<MASKED_PII>`. In addition, `find_pii_spans` currently lives in Layer-2b `parsing/redaction.py`, which `src/opendv/grounding/` cannot import under `V2_LAYER_BANS`.
5.  **Delta Enrichment Clashes, Hardcoded Pack IDs & Non-Portable Glossaries:**
    Applying `AddSynonym` in `_ontology_deltas.py` runs `rescore_concept(..., clear_receipts=True)`, which destroys valid tabular `grounding_receipt_id` bindings and overwrites glossary URIs with FIBO BM25 scores (`0.0000`). `reconcile_yaml_ontology` (`_ontology_human_ops.py`) and `rescore_mapping` repeat this same FIBO-only rescoring when `synonyms` change in YAML. `SetDescription` rejects agent updates whenever `description.strip()` is non-empty, blocking enrichment of auto-generated `f"{name} business concept."` default descriptions emitted by the grounding orchestrator, while `coord_propose_ontology_delta` omits `<MASKED_PII>` leak checks on `description`. Project glossaries cannot be persisted inside `project.sqlite` / `.opendv.zip`, and `"fibo-core"` is still hardcoded inside Step-4 normalization and Step-5 receipt helpers.
6.  **Receipt, Import & CLI/REST Parity Gaps:**
    `GroundingReceipt` (`models/events.py`) and `verify_grounding_receipt_binding` (`_ontology_human_ops.py`) enforce tabular `table_id` and `table_bindings`, preventing document-backed `ExternalMapping` claims from holding valid server receipts. On `.opendv.zip` import, `bundles/importer.py:372` stamps `provenance="imported_unverified"` unconditionally (`SCEN-07`), while `importer.py:379-383` checks only bundled FIBO SHA-256 + `table_fp_map`, falsely adding valid glossary receipts to `ImportReadinessReport.unverified_receipt_ids`, and evaluates `None != None` (`False`) on document receipts, thereby bypassing document digest and binary-absence verification. Finally, `OntologyGroundReq` and `opendv ontology ground` cannot accept standalone or mixed document inputs alongside tabular profiles.

--------------------------------------------------------------------------------

## Goals

*   **All-Harness Step-4 MCP Parity:** Enable `agy --sandbox`, `claude-cli`, `claude`, and `gemini` to discover and invoke identical Step-4 broker tools (`ground_columns`, `ground_documents`, `search_concepts`, `search_fibo`, `dispatch_scout`, `propose_ontology_delta`, `ask_domain_clarification`), while relying on `JobMcpBroker`'s existing `404` JSON handler for `GET /.well-known/oauth-protected-resource*` discovery probes.
*   **Document-Native Layer-2a Module 1B (`src/opendv/grounding/unstructured/`):** Deliver a synchronous, zero-LLM engine with zero `opendv.parsing` imports that grounds mentions and `DocumentBlock(kind="table")` headers over `ParsedDocumentIR` using explicit `DocumentCalibrationParams` (`calibration_mode="document_evidence"`, no SQL `n_eff` calibration, no `table_bindings`), while keeping `@page-range-scout` as the Step-4 deep reader.
*   **PII-Safe Citation & Mixed-Run Deduplication:**
    *   Compute exact raw `DocumentCitationRef` anchors (`char_start`, `char_end`, `occurrence`, `content_sha256`) excluding any span intersecting `pii_tokenizer` detections (`find_pii_spans` placed in `models/_pii_spans.py` and re-exported in `grounding/kernel/pii_core.py`).
    *   Guarantee citations satisfy `citations.py` and Gate `V4` with zero `pii_tokenizer`-detected spans or `<MASKED_PII>` placeholders on `MODEL_EGRESS` prompts, headings, and embedded table metadata.
    *   Fold both committed `GraphAOntology` concepts (`project_source`, bypassed under `full_rebuild`) and in-run `staged_candidate` tabular deltas (`in_run_ontology`, kept active even during `full_rebuild`) into `OverlayKnowledgeSource` before evaluating `1x` `SCEN-04` doc-only concepts.
*   **Project YAML Glossary Persistence & `CompositeKnowledgeSource`:** Persist validated YAML glossaries inside `project.sqlite` (`rev_kind="project_glossary"`) and `.opendv.zip`, compose `GlossaryKnowledgeSource` and `FiboKnowledgeSource` via `CompositeKnowledgeSource` (stamping the owning child source's `(reference_pack_id, reference_pack_sha256)` on minted receipts and `ExternalMapping`s, never a composite digest), remove hardcoded `"fibo-core"` fallbacks, and share this stack across Step-4 `search_fibo`, `fibo-qa`, `ground_columns`, and `ground_documents`.
*   **Step-4 Prompt Diagnostics, Delta Fixes & Receipt/Bundle Support:**
    *   Reuse `_summarize_document_map` on persisted `DocumentMap` without upfront re-parsing to emit PII-scrubbed outlines, table headers, and explicit readiness status tags (`READY | PARTIAL_SCAN_UNAPPROVED | BINARY_ABSENT | SCAN_UNAPPROVED | EMPTY_TEXT`) in Step 4.
    *   Preserve valid `grounding_receipt_id` bindings on `AddSynonym`, `RemoveSynonym`, and `reconcile_yaml_ontology`, and permit agent `SetDescription` upgrades over blank or placeholder descriptions.
    *   Verify `document_concept` / `document_table` and glossary `GroundingReceipt` bindings across Step 5, `fibo_pack_ops.py`, and `.opendv.zip` `unverified_receipt_ids` classification (`SCEN-07` preserved).
*   **CLI/REST Contract Parity, Modularity & Verification:** Extend `OntologyGroundReq` with bounded `doc_paths`, extend `GroundingResponse` with `documents`, support `opendv ontology ground` with standalone `--doc`, `--input --doc`, and `--project` (inferring `"glossary"` when `--glossary` is passed without `--knowledge-source`), synchronize `schemas/v2/{openapi,cli-spec}.json` and `docs/`, keep every module below `5,000` `cl100k_base` tokens (`D16`), and pass a held-out real-document benchmark plus mixed-run Step 4–6 E2E Data Vault synthesis tests.

--------------------------------------------------------------------------------

## Non-Goals

The following adjacent items are deferred and out of scope for this change:

*   **Instance-Level Document ETL (`docs/04`):** `hub_document`, `hub_document_chunk`, `lnk_document_chunk`, `lnk_document_entity_mention`, vector satellites (`sat_doc_chunk_vec_<model>`), and runtime entity-to-row resolution.
*   **Workbench UI (`web/`):** React 19 UI panels, settings forms, and hand-authored frontend feature components (`web/src/api/types.generated.ts` is regenerated solely for OpenAPI sync).
*   **Per-Field Citations:** Adding `source_citations` onto `ConceptAttribute`, `OntologyRelationship`, or `OntologyEnumeration` (citations stay at concept level on `CanonicalBusinessConcept.source_citations`).
*   **Stage-2 Managed Parsing Agent (`opendv parse run`):** Interactive document repair via `OverlayPatch` / `--overlay` and `SyntacticCrossRef`.
*   **Step-6 Modeling Doc Context:** Adding a dedicated unstructured document context field on `DVModelingRequest` (distinct from Step-6 modeling waivers).
*   **RDF Turtle Writer Expansion:** Serializing optional `GraphAOntology` metadata (`source_citations`, `grounding_receipt_id`, `role_uri`) in `src/opendv/service/turtle_writer.py`.
*   **Stage-2 Parsing Drivers & Caches:** `HttpObjectStore`, `S3ObjectStore`, `RasterImageParser`, `HtmlParser`, and `parse_cache.sqlite`.

--------------------------------------------------------------------------------

## Open Questions

None.

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### CUJ 1: Mixed Structured + Unstructured Step-4 Discovery Across All Four Harnesses

*   **Given:** A project contains structured source tables alongside approved `.pdf`, `.docx`, or `.md` domain policy documents, configured for any supported harness (`agy`, `claude-cli`, `claude`, or `gemini`) using a project YAML glossary or bundled FIBO Pack v2.
*   **When:** The user starts Step-4 discovery (`opendv ontology construct` or `POST /api/v1/projects/{id}/ontology/construct`). The broker exposes Step-4 MCP tools (`ground_columns`, `ground_documents`, `search_concepts`, `search_fibo`, `dispatch_scout`, `propose_ontology_delta`, `ask_domain_clarification`) over isolated workspace MCP wiring (`agy --sandbox`, `claude-cli`) or the bounded `SdkHarnessRunner` tool loop (`claude`, `gemini`). Structured columns stage tabular candidate concepts first, and `ground_documents` hydrates both committed revisions and uncommitted in-run `staged_candidate` concepts before scoring document mentions and embedded document tables.
*   **Then:** All four harnesses invoke the same MCP tools, enrich existing tabular concepts rather than creating duplicate Hubs (`AP-11`), surface `1x` structurally anchored `SCEN-04` concepts with `table_bindings=[]` based on structural salience and corroboration (attaching `external_mappings` only when match confidence satisfies `MATCHED` thresholds), and allow Step-6 Data Vault synthesis to build from the committed unified `GraphAOntology`.

### CUJ 2: Project YAML Glossary Persistence & Portable `.opendv.zip` Round-Trip

*   **Given:** A domain analyst attaches a custom YAML glossary to a project (via `opendv project settings set --glossary <path>`) alongside FIBO Pack v2.
*   **When:** The glossary is validated and persisted in `project.sqlite` as a monotonic `rev_kind="project_glossary"` revision (with SHA-256 digest), composed with `FiboKnowledgeSource` inside `CompositeKnowledgeSource`, referenced by Step-4 `GroundingReceipt` records (carrying each matched child provider's `reference_pack_id` and `reference_pack_sha256`), exported to `.opendv.zip`, and re-imported on another machine without access to the original local glossary path.
*   **Then:** Step-4 `search_fibo`, `fibo-qa`, `ground_columns`, and `ground_documents` consult the project glossary alongside FIBO; imported receipts retain `provenance="imported_unverified"` (`SCEN-07`) with verified glossary, FIBO, and document digests excluded from `ImportReadinessReport.unverified_receipt_ids`; unchanged committed mappings are preserved by `reconcile_yaml_ontology`; and `AddSynonym` preserves valid receipts and calibrated confidence scores.

### CUJ 3: Standalone & Project-Backed Document Grounding via CLI and REST

*   **Given:** An engineer runs `opendv ontology ground` (or `POST /api/v1/ontology/ground`) with `--doc <path>` alone, mixed `--input <tabular> --doc <path>`, or `--project <id>`, optionally passing `--glossary <yaml_path>`.
*   **When:** CLI/API validates `OntologyGroundReq` (`doc_paths` validated via `enforce_grounding_asset_path` and parsed in Layer 4 without initializing `.opendv/` on standalone calls), infers `knowledge_source="glossary"` when `--glossary` is passed and `--knowledge-source` is omitted (rejecting conflicting explicit `--knowledge-source fibo --glossary ...` with `SYNTAX_INVALID_ARGUMENT`), executes deterministic Module 1B + Module 1A grounding, and returns `GroundingResponse` containing both `tables` and `documents`.
*   **Then:** Standalone document runs execute without a project SQLite database or tabular input, mixed runs return tabular and document groundings in one response, existing Module 1A deterministic tabular fallback behavior (requiring an explicit `skip_reason` under `D28`) is preserved on tabular inputs, and `schemas/v2/{openapi,cli-spec}.json` matches CLI and HTTP behavior.

### CUJ 4: PII-Safe Raw Citation Anchoring, Embedded Tables & Prompt Diagnostics

*   **Given:** Attached documents include sensitive PII spans (`SSN`, account numbers, ABA routing numbers, customer emails), embedded PDF/DOCX tables (`DocumentBlock(kind="table")`), and mixed readiness states (ready text, partial scan, absent binary, unapproved scanned PDF, empty extract).
*   **When:** Step 4 builds prompt context (`format_step4_prompt`) from persisted `DocumentMap` and runs `ground_documents` over `ParsedDocumentIR`. Candidate anchors intersecting `pii_tokenizer` detections (`find_pii_spans` / `find_pipe_table_aba_spans`) are shrunk at token boundaries or skipped, outbound prompts contain zero `pii_tokenizer`-detected spans or `<MASKED_PII>` placeholders, embedded document table citations anchor to verified contiguous substrings in raw page text (projected `suggested_deltas` keep `table_bindings=[]`), and `SetDescription` updates empty or auto-generated placeholder descriptions while keeping steward-authored descriptions locked.
*   **Then:** Prompt context displays explicit per-document readiness tags (`READY | PARTIAL_SCAN_UNAPPROVED | BINARY_ABSENT | SCAN_UNAPPROVED | EMPTY_TEXT`), outlines, and table headers without upfront re-parsing; zero `<MASKED_PII>` strings appear in saved citations; and generated `DocumentCitationRef` anchors satisfy `citations.py` and Step-6 Gate `V4`.

### CUJ 5: Architectural Invariants, Module Size Limits (`D16`) & Held-Out Benchmark

*   **Given:** New and modified modules stay within the 5-layer DAG (`L1`–`L5`) and `V2_LAYER_BANS` (`src/opendv/grounding/unstructured/` isolated from `opendv.parsing`, `providers`, `structured`, network, DB, subprocess, and LLM SDKs).
*   **When:** Repository architecture gates (`tests/architecture/`, `tests/docs/`), contract checks (`export_contracts --check`, `check_error_codes.py`), static checks (`ruff`, `mypy`), and the held-out real-document benchmark run.
*   **Then:** Every module remains under `5,000` `cl100k_base` tokens (`D16`), duplicate-code threshold checks (`>= 8` lines) and doc-sync checks pass, CLI/OpenAPI/`types.generated.ts` contracts match, and the held-out real-document benchmark satisfies `mention_precision >= 0.80`, `mention_recall >= 0.70`, `table_header_recall >= 0.80`, `v4_citation_pass_rate == 1.0`, and `pii_leak_count == 0`.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

The architecture extends `open-dv`'s downward-only DAG (`L5 -> L4 -> L3 -> L2A/L2B -> L1`, verified statically by `tests/architecture/test_import_contracts.py`) without importing `opendv.parsing` inside `src/opendv/grounding/` or duplicating Step-4 agent loops in Layer 2a. Sibling module decomposition keeps every new and modified module strictly under `5,000` `cl100k_base` tokens (`D16`).

```mermaid
flowchart TD
    subgraph L5["Layer 5: CLI & HTTP Surfaces"]
        CLI["cli/{_commands_grounding, _commands_settings, _commands_profiles, _client_grounding}.py"]
        API["api/routes_workflows.py"]
    end

    subgraph L4["Layer 4: Service, Broker, Glossary, Bundles & Orchestration"]
        BROKER["service/{mcp_broker, _mcp_doc_grounding_tool, _mcp_grounding_tool, _mcp_tools, _mcp_scout_tools}.py"]
        DISC["service/workflows/{_discovery_run, _discovery_run_ctx, discovery_svc}.py"]
        CTX["service/workflows/_ontology_knowledge_ctx.py"]
        STATELESS["service/workflows/{grounding_stateless, _grounding_orchestrator, _grounding_projection}.py"]
        DELTA["service/workflows/{_ontology_deltas, _ontology_human_ops, _ontology_grounding, _receipt_verification, _discovery_ontology}.py"]
        SET["service/{settings_svc, fibo_pack_ops, parsing_svc, state_store, _state_records, _state_ddl}.py"]
        BNDL["service/bundles/{exporter, _bundle_validate, importer}.py"]
    end

    subgraph L3["Layer 3: All-Harness MCP Transports"]
        SUB["agents/subprocess_runner.py (claude-cli + agy .agents/mcp_config.json & --settings)"]
        SDK["agents/{sdk_runner, _sdk_mcp_loop}.py"]
    end

    subgraph L2B["Layer 2b: Parsing & Sources"]
        PARS["parsing/redaction.py"]
    end

    subgraph L2A["Layer 2a: src/opendv/grounding/ (Sync, Zero LLM/DB/Network/Parsing)"]
        SPI["spi.py (Service Provider Interface: KnowledgeSource)"]
        KERN["kernel/{overlay, _project_source, composite, lexical, pii_core}.py"]
        PROV["providers/{fibo, glossary}/knowledge_source.py"]
        UNST["unstructured/{extract, engine}.py"]
        STRUCT["structured/engine.py"]
    end

    subgraph L1["Layer 1: StrictModel DTOs & Pure PII Helpers"]
        MOD["models/{_pii_spans, pii_tokenizer, grounding_spi, grounding, events, project}.py"]
    end

    CLI -.->|"HTTP --api-url"| API
    CLI --> DISC & SET & STATELESS & MOD
    API --> DISC & STATELESS & SET
    DISC --> BROKER & CTX & SUB & SDK & SET & UNST & KERN & PROV & DELTA & MOD
    STATELESS --> CTX & UNST & STRUCT & KERN & PROV & SET & DELTA & MOD & SUB & SDK
    BROKER --> UNST & STRUCT & DELTA & CTX & SET & KERN & MOD
    DELTA --> CTX & MOD & KERN & PROV & SET
    CTX --> KERN & PROV & MOD & SET
    BNDL --> SET & MOD & PROV & DELTA
    SET --> PARS & MOD & PROV & DELTA
    SUB & SDK -.->|"MCP StreamableHTTP"| BROKER
    SUB & SDK --> MOD
    PARS --> MOD
    PROV --> SPI
    KERN --> SPI
    UNST --> SPI & KERN
    STRUCT --> SPI & KERN
    UNST & STRUCT & KERN & PROV --> MOD
```

### 1. All-Harness Step-4 MCP Unification (`Layer 3` & `JobMcpBroker`)

*   **`agy --sandbox` Workspace Wiring (`agents/subprocess_runner.py`):**
    Add helper `_prepare_agy_workspace_mcp(temp_cwd, broker_url=..., step=..., role_kind=...)` inside `subprocess_runner.py` (within its `689`-token `D16` headroom), failing closed with `ErrorCode.AGENT_NOT_CONFIGURED` if `request.step == "step4"` and `request.broker_url` is set while `request.role_token is None`. When `request.step == "step4"`, `request.role_kind != "none"`, and `request.broker_url` + `request.role_token` are set, `SubprocessHarnessRunner` writes:
    1.  `<temp_cwd>/.agents/mcp_config.json`: parameterize `build_broker_mcp_config_json` (`subprocess_runner.py:51-67`) to emit `"serverUrl"` format `{"mcpServers": {"opendv_broker": {"serverUrl": request.broker_url, "headers": {"Authorization": f"Bearer ${{{token_env}}}"}}}}`.
    2.  `<temp_cwd>/.opendv_agy_settings.json` passed via `--settings`: `{"permissions": {"allow": ["mcp(opendv_broker/*)"], "deny": ["run_command", "read_file", "write_file", "edit_file", "list_dir", "grep_search", "find_by_name"]}}` to isolate Step-4 turns from built-in filesystem/shell tools (matching Coordinator Hard Rule 1).
    3.  Schema compatibility: when `request.broker_url` is set, inline the `Step4CoordinatorOutput` / `ScoutDigest` JSON schema into the prompt via `inline_agy_schema` and omit the `--json-schema` CLI flag (to be verified via `tests/service/test_step4_harness_mcp_parity.py`). In Step 6 (`role_kind == "none"`), neither `.agents/mcp_config.json` nor MCP settings are written, and `build_isolated_child_env` omits all broker tokens.
*   **`JobMcpBroker` OAuth Discovery Handling (`service/mcp_broker.py`):**
    `mcp_broker.py:411` already returns unauthenticated `404` JSON (`{"detail": "Unknown MCP broker endpoint."}`) on unknown paths, including `GET /.well-known/oauth-protected-resource` and `GET /.well-known/oauth-protected-resource/*` observed in Spike 0 (`agy 1.5.18 --sandbox`). Rely on that existing handler and add regression unit-test coverage in `tests/service/test_step4_harness_mcp_parity.py` without adding a duplicate route branch, while preserving strict constant-time Bearer checks on `self.coord_path` and `self.scout_path`.
    *Scope note on Spike 0:* Spike 0 verified `agy 1.5.18 --sandbox` workspace MCP config discovery and a single-tool broker round-trip against `StreamableHTTPSessionManager`; full 7-tool coordinator/scout flows across all four harnesses (`agy`, `claude-cli`, `claude`, `gemini`) will be verified via mocked and in-process `StreamableHTTP` suites in `tests/service/test_step4_harness_mcp_parity.py`, alongside opt-in live `agy --sandbox` round-trip verification.
*   **`SdkHarnessRunner` Multi-Turn MCP Client Loop (`agents/_sdk_mcp_loop.py` & `sdk_runner.py`):**
    1.  Add `"ground_documents"` to `_COORD_TOOL_NAMES` in `sdk_runner.py` and add `- ground_documents` to `src/opendv/agents/packs/ontology-first-mate/SKILL.md` YAML frontmatter `allowed_tools` (so `_discovery_run.py:326` passes it in `request.allowed_tools`).
    2.  Keep existing `select_sdk_tools(request)` signature/return contract backward-compatible for Step-4 unit callers (`RoleKind = Literal["coord", "scout", "none"]`), and in `SdkHarnessRunner.run_turn` guard tool attachment on `request.broker_url is not None` (`role_kind != "none"` and `step == "step4"`). Fail closed (`ErrorCode.AGENT_NOT_CONFIGURED`) if `request.broker_url` is set while `request.role_token is None`, rather than falling through with stub `select_sdk_tools()` dictionaries.
    3.  When `step == "step4"`, `role_kind != "none"`, and `broker_url` + `role_token` are set, delegate to `_sdk_mcp_loop.run_sdk_mcp_loop(...)` (injectable via optional `mcp_session_factory` on `SdkHarnessRunner.__init__` for offline unit tests alongside in-process `StreamableHTTP` tests):
        *   Construct `httpx.AsyncClient(headers={"Authorization": f"Bearer {role_token}"}, follow_redirects=False, timeout=...)` and connect `mcp.ClientSession` over `streamable_http_client(broker_url, http_client=hc)` yielding `(read_stream, write_stream)` (matching `service/external_mcp.py:144-161`). List tools (`session.list_tools()`) and filter strictly by `effective_allowed = {t["name"] for t in select_sdk_tools(request)}` (which already enforces `"coord"` / `"scout"` scoping and `request.allowed_tools` intersection).
        *   For **Claude** (`anthropic`): translate MCP schemas (`inputSchema`) into Anthropic `tools` declarations (`{"name", "description", "input_schema"}`), append synthetic `emit_structured_output` (using `request.output_schema.model_json_schema()`) with `tool_choice={"type": "auto"}`, and intercept `emit_structured_output` locally without forwarding to `session.call_tool`. If a response contains broker `tool_use` blocks, execute the broker calls first; if `emit_structured_output` is also present in that assistant turn, return a synthetic `tool_result` (`"Deferred until broker tool calls finish."`) for its `tool_use.id` alongside the broker tool results, and accept `emit_structured_output` only on a turn with zero remaining broker `tool_use` blocks.
        *   For **Gemini** (`google-genai`): omit `response_mime_type="application/json"` and `response_schema` on tool-enabled turns (Gemini rejects schema-constrained JSON output alongside `FunctionDeclaration`s). Normalize each MCP `inputSchema` (inline `$defs` `$ref`s up to depth 4, convert `anyOf` unions containing `const`/`type` into Gemini-safe `object` / typed sub-schemas, strip `$schema` and `additionalProperties`), embed the target `output_schema` JSON schema instructions into the system prompt, and validate final text (or run 1 schema-constrained JSON extraction turn with zero tools if final text fails `validate_cli_structured_output` and budget permits).
        *   **Disallowed Tools, `isError`, Holds, Telemetry, Timeouts & Budgets:** Wrap the full multi-turn loop inside `asyncio.timeout(float(request.budget.timeout_seconds))` and unwrap built-in `BaseExceptionGroup` so inner `OpenDVError`s re-raise directly instead of being masked as `AGENT_EXECUTION_FAILED`. Reject any model request for a tool outside `effective_allowed` with `OpenDVError(..., error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION)` (or handle local `emit_structured_output`). Emit `TOOL_CALL` (`args_redacted=redact_telemetry_text(...)`) and `TOOL_RESULT` (`ok=not res.isError`, `summary=redact_telemetry_text(...)`); feed `isError=True` MCP tool payloads back to the model as tool error blocks so it can self-correct, while raising `ErrorCode.AGENT_EXECUTION_FAILED` on transport exceptions. Before each model invocation, raise `OpenDVError(..., error_code=ErrorCode.UNCERTIFIED_DRAFT)` if cumulative `total_tokens > request.budget.max_tokens` or `turns_used >= request.budget.max_turns`. If a single assistant turn emits non-hold broker tool calls alongside `ask_domain_clarification`, execute the non-hold calls first (running `ask_domain_clarification` last), and on `HoldAck` exit the loop immediately with a validated summary built via `request.output_schema.model_validate(...)` (using the submitted clarification questions rather than importing Layer-4 `Step4CoordinatorOutput`) so subsequent turns cannot trigger `HOLD_CHECKPOINTED`.

### 2. Layer-2a Module 1B: Synchronous Document Grounding Engine (`src/opendv/grounding/unstructured/`)

```mermaid
flowchart LR
    DOC["ParsedDocumentIR (raw pages & blocks)"] --> EX["1. extract.py (mentions, embedded tables, raw citations + Layer-1 find_pii_spans filter)"]
    SQL["project.sqlite / Ontology / Glossary / FIBO"] --> HYD["2. OverlayKnowledgeSource (Committed + In-Run Staged -> Composite[Glossary, FIBO])"]
    HYD --> EX
    EX --> SCORE["3. engine.py (DocumentCalibrationParams scoring & SCEN-04 1x structural gate)"]
    HYD --> SCORE
    SCORE --> RES["4. DocumentGroundingResult (mentions + embedded_tables + raw DocumentCitationRef)"]
```

*   **Layer Isolation & Relocated PII Span Scanner:**
    `src/opendv/grounding/unstructured/` is organized as two implementation modules (`extract.py` and `engine.py`, plus `__init__.py`), registered in `tests/architecture/test_import_contracts.py` (`V2_LAYER_BANS` banning `providers`, `structured`, `parsing`, network, DB, subprocess, and LLM imports inside `grounding/unstructured`, and banning `unstructured` inside `grounding/kernel` and `grounding/structured`).
    *   Create an `~50`-line Layer-1 sibling `src/opendv/models/_pii_spans.py` importing existing `pii_tokenizer.py` primitives (`RE_ABA_DIGITS`, `RE_ABA_CONTEXT`, `RE_SSN`, `RE_EIN`, `RE_EMAIL`, `RE_PHONE`, `RE_IBAN`, `RE_CC_PAN`, `RE_HEX_64`, `is_valid_aba_routing`, `is_valid_luhn`, `is_non_credential_digest_column`, `find_high_entropy_tokens`, `find_pipe_table_aba_spans`, `REDACTED_LEAK_RE`; zero edits to `models/pii_tokenizer.py`). Relocate `_TOKEN_STRIP_CHARS` and `_merge_spans` from `parsing/redaction.py:53, 115` into `models/_pii_spans.py`, expose `find_pii_spans(text: str, *, col_name: str | None = None, exempt_high_entropy: bool = False, include_redacted_leaks: bool = False) -> list[tuple[int, int]]`, re-import `_merge_spans` and `find_pii_spans` into `parsing/redaction.py`, and re-export `find_pii_spans`, `find_pipe_table_aba_spans`, and `REDACTED_LEAK_RE` via `grounding/kernel/pii_core.py`.
    *   For embedded tables, scan cells using existing `table_has_aba_context` + `find_pipe_table_aba_spans` (`models/pii_tokenizer.py`) alongside `find_pii_spans(..., include_redacted_leaks=True)` on `table_caption` and `headers`.
*   **Mention & Embedded-Table Extraction (`extract.py`) & PII-Safe Citation Shrink Rule:**
    *   Use Layer-1 `opendv.models.document_ir.{normalize_page_text, compute_canonical_text_sha256}` (never Layer-4 `citations.py`), skipping unapproved Optical Character Recognition (`OCR`) pages (`page.needs_ocr and page.page_number not in approved_scan_pages`).
    *   Extract up to `max_mentions_per_doc = 200` candidate mentions per document (`<= 40` per page) from three deterministic structural sources on raw `ParsedDocumentIR` (filtering generic boilerplate headings like `Introduction`, `Scope`, `Overview`, `Table of Contents`, `Revision History`, and `Appendix` via a deterministic stop-list):
        1. `block.kind == "heading"` texts (`is_structural_anchor=True`; scrub or drop any PII-tainted segments in `section_heading_path` via `find_pii_spans(..., include_redacted_leaks=True)` before emitting `DocumentMentionGroundingResult`).
        2. Definition / policy clauses (`"<Subject> is defined as ..."`, `"<Term> (ABBR)"`, capitalized noun phrases of `1..5` tokens inside `paragraph` / `list` blocks; `is_structural_anchor=True` when matching `<Term> (ABBR)` or leading bold/definition sentence, else `False`).
        3. Exact vocabulary n-grams (`1..4` tokens, normalized/lemmatized) matched in O(1) against a cached normalized vocabulary set populated from `KnowledgeSource.vocabulary_terms() -> tuple[str, ...]` (centralized via `LexicalIndex.vocabulary_terms(entry_kinds=...)` in `kernel/lexical.py` and exposed across `FiboKnowledgeSource`, `GlossaryKnowledgeSource`, `ProjectGraphASource`, `OverlayKnowledgeSource`, and `CompositeKnowledgeSource` so `extract.py` stays isolated behind `spi.py` and runs under `500 ms` per 10-page document).
    *   **Citation Resolution & PII Shrink Rule:** For every candidate mention (`surface_form`) on raw page text `norm_page = normalize_page_text(page.canonical_text)` with `page_sha = compute_canonical_text_sha256(page.canonical_text)`:
        1. Select a contiguous quote window `[q_start, q_end)` around `surface_form` (`<= 240` chars, expanded to sentence/line boundaries where possible).
        2. Check `find_pii_spans(norm_page, include_redacted_leaks=True)`: discard the mention if any PII span intersects `surface_form` itself, or shrink/trim any PII spans touching outer quote context while keeping `len(quote) >= max(len(surface_form), 12)` (falling back to `len(surface_form) >= 4`) and resolving 1-based Gate `V4` `occurrence`.
    *   **Embedded Tables (`DocumentBlock(kind="table")`):** Extract up to `max_tables_per_doc = 50` table blocks (`table_caption` from preceding short heading/caption line or `block.text` title line, `headers = block.table_headers`), scrubbing or dropping any PII-tainted segments in `table_caption` and `headers` (`find_pii_spans(..., include_redacted_leaks=True)`) prior to `MODEL_EGRESS` emission. Anchor `DocumentTableGroundingResult.citation` strictly to a verified contiguous non-PII substring present in `norm_page` (preferring a non-PII caption line, else the longest contiguous header substring of `>= 4` chars matched inside `norm_page`), verified against Gate `V4` rules before emission (drop the table candidate if no verified non-PII page span exists). Never fabricate `table_bindings` (`DV-COL-001`). Recall and score `table_caption` as the primary lexical query when present (computing `s_ctx` over `headers` against item aliases/descriptions), and when `table_caption` is absent take the maximum per-header recall score across the first `8` headers rather than passing one long concatenated string to `LexicalIndex` (`lexical.py:441-442` denominator normalization; `status == "MATCHED"` at `point >= 0.65, lower >= 0.45`).
*   **`DocumentCalibrationParams` Scoring Equations & `SCEN-04` (`1x`) Admission (`engine.py`):**
    Define `DocumentCalibrationParams(StrictModel)` in `models/grounding_spi.py` (satisfying `test_no_hardcoded_literals.py`):
    *   Defaults: `w_lex=0.65`, `w_ctx=0.15`, `w_corr=0.10`, `w_margin=0.10`, `exact_threshold=0.85`, `exact_margin_min=0.15`, `matched_point_min=0.65` (aligned with `GROUNDING_MIN_CONFIDENCE`), `matched_lower_min=0.45`, `ambiguous_point_min=0.35`, `scen04_body_min_occurrences=2`, `base_half_width=0.18`, `corroboration_shrink=0.04`, `max_mentions_per_doc=200`, `max_mentions_per_page=40`, `max_tables_per_doc=50`.
    *   For candidate mention or embedded table query $m$, rank `RecallHit` choices by pre-margin composite $w_{\text{lex}} s_i + w_{\text{ctx}} s_{\text{ctx},i}$: let $s_i \in [0, 1]$ be choice $i$'s lexical score (with $s_1$ the top choice), $s_{\text{ctx},i} \in [0, 1]$ be choice $i$'s local-context token Jaccard against the item's definition and aliases, $s_{\text{alt}} \in [0, 1]$ be the highest lexical score among choices with a distinct normalized label ($s_{\text{alt}} = 0.0$ if no distinct-label choice exists, preventing Glossary + FIBO identical-label agreement from collapsing margin to zero), $\text{margin}_1 = \max(0, s_1 - s_{\text{alt}})$ (with $\text{margin}_i = 0$ for $i \ge 2$ in `choices[1:]` so rank order cannot invert, and exact pre-margin ties between distinct labels forced to `AMBIGUOUS`), and $c \ge 1$ be the distinct section/table corroboration count ($s_{\text{corr}} = \min(1.0, (c - 1) / 2.0)$):
        $$\text{point} = \text{clamp}_{[0,1]}(w_{\text{lex}} s_i + w_{\text{ctx}} s_{\text{ctx},i} + w_{\text{corr}} s_{\text{corr}} + w_{\text{margin}}\, \text{margin}_i)$$
        $$h = \max\left(0.05,\; \text{base\_half\_width} - \text{corroboration\_shrink} \cdot \min(3, c - 1) - 0.05 \cdot \mathbb{I}[\text{margin}_i \ge 0.25]\right)$$
        $$\text{lower} = \max(0.0,\; \text{point} - h), \quad \text{upper} = \min(1.0,\; \text{point} + h)$$
        All candidates carry `calibration_mode="document_evidence"` and `ConfidenceInterval.level = ci_level` (default `0.90`).
    *   **Selection Status & Predicate:** `point` governs reference/existing-concept match confidence: `MATCHED` when $\text{point} \ge 0.65$ and $\text{lower} \ge 0.45$; `AMBIGUOUS` when $\text{point} \ge 0.35$ (not `MATCHED`); else `NO_MATCH`. On `MATCHED`, `suggested_predicate` is `"skos:exactMatch"` when $\text{point} \ge 0.85$ and $\text{margin}_i \ge 0.15$, else `"skos:closeMatch"`; on `AMBIGUOUS` it is `"skos:relatedMatch"` (excluded from receipt minting).
    *   **`SCEN-04` (`1x`) Doc-Only Admission (Decoupled from Match Score `point`):** Matches to existing/staged concepts (`existing_concept_uri is not None`) enrich those concepts at any occurrence count once `status == "MATCHED"` (or surface as candidate at `AMBIGUOUS`). New doc-only concepts (`existing_concept_uri is None`, `is_scen04_candidate=True`, `table_bindings=[]`) are admitted purely on structural salience and corroboration: at `1x` (`c >= 1`) when `is_structural_anchor=True` (non-boilerplate heading, definition clause, or embedded table), or at `c >= scen04_body_min_occurrences` (`2`) distinct sections/pages for unanchored body-text mentions, attaching `external_mappings=[...]` when `status == "MATCHED"` or `[]` for out-of-vocabulary `Path B1` concepts (`docs/29:61, 107`).
    *   Keep `@page-range-scout` as the Step-4 deep reader for scanned-image pages and ambiguous multi-page reading (zero separate Step-4 document LLM reranker stack).
*   **Mixed-Run `AP-11` Deduplication & `full_rebuild` Separation:**
    1.  Extract `_merge_staged_candidates` (plus `_safe_staged_uri` and `_dedupe_models`) from `discovery_svc.py:89-152` into `_ontology_knowledge_ctx.py`.
    2.  Extend `StagedCandidateSpec` (`models/project.py`) with optional additive fields `run_id: str | None = None`, `op_type: str = "AddConcept"`, `synonyms: list[str] = []`, and `external_mappings: list[ExternalMapping] = []`:
        *   `coord_propose_ontology_delta` sets `run_id=ctx.run_id` and `op_type=op.op_type` across both `AddConcept` and `else:` non-concept delta branches, plus `synonyms=list(op.synonyms)` and `external_mappings=list(op.external_mappings)` on `AddConcept`.
        *   Scope cross-run `staged_candidate` `revision_id` / `rev_key` with a short `ctx.run_id` suffix (and guard against overwriting `"PROMOTED"` revisions at `_discovery_ontology.py:495-507`) so two runs proposing the same concept slug never collide or downgrade a promoted revision.
        *   `_merge_staged_candidates` filters by `run_id` when building active-run `in_run_ontology` (leaving `export_ontology(include_staged=True)` unfiltered), drops non-concept delta stub rows (`op_type != "AddConcept"`), and preserves `external_mappings`/`synonyms` so `ProjectGraphASource.standard_to_project_uri` folds FIBO/glossary hits onto in-run staged tabular concepts.
    3.  Update `OverlayKnowledgeSource` (`grounding/kernel/overlay.py`) with optional `in_run_ontology: GraphAOntology | None = None`, computing `has_in_run = in_run_ontology is not None`, collapsing prior committed `ontology` (skipped with `concept_memory=()` under `full_rebuild`) and `in_run_ontology` once inside `OverlayKnowledgeSource.__init__` into a single `self.project_source` (`self.is_bypassed = (discovery_mode == "full_rebuild" and not has_in_run)`), so `full_rebuild` bypasses only prior committed `GraphAOntology` concepts while keeping `in_run_ontology` active without duplicating dual-source methods across `overlay.py`.
*   **Step-4 `ground_documents` MCP Wire Contract (`service/_mcp_doc_grounding_tool.py`):**
    *   Tool signature on `_build_coord_server`:
        `ground_documents(doc_ids: list[str] | None = None, mention_offset: int = 0, steward_notes: dict[str, str] | None = None, max_choices: int = 3) -> dict[str, Any]`
        (validates `mention_offset >= 0` and `max_choices >= 1` via `ErrorCode.SYNTAX_INVALID_ARGUMENT`, requires single-document scope when `mention_offset > 0`, and retains `embedded_tables` only on `mention_offset == 0`, clearing them to `[]` on continuation pages).
    *   Output JSON schema mirrors `ground_columns`: `{"knowledge_source_version": str, "knowledge_source_sha256": str, "documents": [{"doc_id": str, "filename": str, "readiness_status": str, "unapproved_scan_pages": list[int], "mentions": list[dict], "embedded_tables": list[dict], "suggested_deltas": list[dict], "suggested_deltas_truncated": bool, "next_mention_offset": int | None}], "truncated_doc_ids": list[str]}`.
    *   Look up `steward_notes` inside `_mcp_doc_grounding_tool.py` via a flat `dict[str, str]` map (`doc_id`, `filename`, `"global"`, `"*"`) instead of tabular `_parse_steward_notes` (so dotted filenames such as `policy.pdf` are never split on `"."`). Share `_json_bytes` and the parameterized 5-stage `<= 64 KB` size cascade with `_mcp_grounding_tool.py`: (1) clear `runner_ups` on mentions/tables, (2) truncate `mention["steward_summary"]` `<= 160` chars (never `citation.verbatim_quote`), (3) omit `suggested_deltas` in reverse document order, (4) pop trailing documents into `truncated_doc_ids`, and (5) slice single-document `mentions` from `mention_offset` and set `next_mention_offset`.
    *   **Deterministic Document-to-Delta Projection (Concept-Level):**
        *   Mint `document_concept` / `document_table` `GroundingReceipt` rows only when `status == "MATCHED"` and the top hit has `origin_kind == "reference_standard"` (never mint receipts for folded `urn:opendv:...` project URIs). Deduplicate `suggested_deltas` by `concept_uri`, merging `source_citations` when distinct mentions collide on the same normalized `PascalCaseSlug`.
        *   Matched existing or in-run staged concept (`existing_concept_uri != None`): emit `AddSourceCitation(concept_uri=..., citation=...)`, `AddSynonym` if `surface_form` is not yet in `concept_name`/`synonyms`, and `AddExternalMapping` (attaching minted `document_concept` / `document_table` `grounding_receipt_id`) if `status == "MATCHED"`, `top_hit.origin_kind == "reference_standard"`, and the standard URI is not yet present. (`@ontology-first-mate` inspects `embedded_tables[].headers` directly rather than auto-emitting `AddAttribute` from noisy document table headers.)
        *   New qualifying `SCEN-04` concept (`existing_concept_uri is None`, `table_bindings=[]`): emit `AddConcept(concept_uri=f"urn:opendv:{ns}:{PascalCaseSlug}", concept_name=..., description=..., key_authority_tier="TIER_2_ENTERPRISE_SOR", table_bindings=[], source_citations=[citation], external_mappings=[...] if status == "MATCHED" with server receipt else [])`..

### 3. Project YAML Glossaries, `CompositeKnowledgeSource`, Step-4 Prompt Diagnostics & Delta Fixes

*   **`CompositeKnowledgeSource` (`grounding/kernel/composite.py`):**
    Combines an ordered non-empty tuple of `KnowledgeSource` providers (e.g., `(GlossaryKnowledgeSource(...), FiboKnowledgeSource(...))`):
    *   `metadata`: computes deterministic composite `source_id = "+".join(s.metadata.source_id for s in sources)`, `version = "+".join(s.metadata.version for s in sources)`, `sha256 = sha256_jcs([(s.metadata.source_id, s.metadata.version, s.metadata.sha256) for s in sources])`, union of `anchor_entry_kinds`, and `origin_kind = sources[0].metadata.origin_kind`.
    *   `calibration_params`: returns the first non-`None` child `calibration_params` (preserving FIBO empirical calibration when `GlossaryKnowledgeSource` returns `None`).
    *   SPI delegation (concise single/short methods avoiding `>= 8`-line clones): `expand_query_terms` returns deduplicated union; `recall_by_text` merges/dedupes hits by `entry_id` with higher-priority children breaking ties; `match_values_or_mentions` merges child hits; `get_item` returns first match in priority order; `get_ancestors` delegates to owning child; `score` delegates to owning child (or max across children); `vocabulary_terms` returns deduplicated union (leveraging shared `LexicalIndex.vocabulary_terms(entry_kinds=...)` in `kernel/lexical.py`).
    *   `resolve_entry_source(entry_id: str) -> KnowledgeSourceMetadata | None`: returns the owning child source's `KnowledgeSourceMetadata` (first source in priority order where `get_item(entry_id) is not None`). Add helper `OverlayKnowledgeSource.resolve_entry_source(entry_id)` that recursively delegates to `base_source.resolve_entry_source(entry_id)` when defined on `base_source` (falling back to `base_source.metadata` if `get_item(entry_id) is not None`), and checks `project_source` (`resolve_entry_source` if defined, else `metadata` when `get_item(entry_id) is not None`) only when `not self.is_bypassed`.
    *   `evaluate_structured_candidates`: partition `candidates` strictly by owning child source (`s.get_item(hit.entry_id) is not None`) before delegating so glossary hits are never passed to `FiboKnowledgeSource.evaluate_structured_candidates` (which emits `hard_veto=True, veto_reason="deprecated_or_unknown"` on non-FIBO URIs).
    *   **Per-URI Receipt & Mapping Stamp:** Update `_mcp_grounding_tool.py` (`_mint_receipts_for_response`), `_mcp_doc_grounding_tool.py`, `_grounding_projection.py` (`project_grounding_to_deltas` threading optional `source: KnowledgeSource | None = None`), and `_grounding_orchestrator.py:ProjectionState.ext_map` to stamp `(child_meta.source_id, child_meta.sha256)` resolved from receipt `r` or `source.resolve_entry_source(entry_id)` rather than the composite top-level metadata.
    *   **Shared `search_fibo` & `fibo-qa` Adapter (`_discovery_run.py`, `discovery_svc.py`):** Add `KnowledgeSourceQueryAdapter(Bm25MatcherPort)` in `_ontology_knowledge_ctx.py` wrapping a `CompositeKnowledgeSource` / `KnowledgeSource` over reference standards (`origin_kind == "reference_standard"`).
        *   `KnowledgeSourceQueryAdapter.query` calls `self._source.recall_by_text(..., entry_kinds={"class", "glossary_term"})` and looks up `item = self._source.get_item(hit.entry_id)` (`definition = item.definition`, `parent_uri = item.parent_ids[0] or None`, `raw_bm25 = f"{hit.raw_score:.4f}"`).
        *   Because `KnowledgeItem` (`models/grounding_spi.py:79-91`) has no `suggested_path` field, compute `FiboMatchSpec.suggested_path: Literal["PATH_A1", "PATH_A2"]` from `hit.raw_score >= GROUNDING_MIN_CONFIDENCE` and normalized query match against `item.label` or `item.aliases` (matching `fibo/loader.py:506-510`), and retain all `top_k` recalled hits (including `< 0.65` scores).
        *   Wire the adapter into `JobMcpBroker(..., bm25_matcher=...)` (`coord_search_fibo` in `service/_mcp_tools.py` queries `ctx.bm25_matcher`) and `DiscoveryService.fibo_qa(..., project_id=...)` so glossary terms appear alongside FIBO in Step-4 search and Q&A.
*   **Persistent Project Glossaries (`project.sqlite` & `.opendv.zip`):**
    *   Add `"project_glossary"` to `VALID_REV_KINDS` in `service/_state_ddl.py`.
    *   `ProjectGlossarySpec(StrictModel)` in `models/project.py`: `glossary_yaml: str`, `sha256: str`, `label: str | None = None`, `active: bool = True` (with model validator requiring matching raw UTF-8 `hashlib.sha256(self.glossary_yaml.encode("utf-8")).hexdigest()` and non-empty YAML when `active=True`, and empty `glossary_yaml=""` / `sha256=""` when `active=False`; relies on existing `revisions.created_at` without adding an unused `updated_at` field).
    *   Use RFC 7396 nullable `glossary_yaml: str | None = None` (`_PATCH_NULLABLE_FIELDS`, `max_length=2_097_152`) and `glossary_label: str | None = None` (also in `_PATCH_NULLABLE_FIELDS`) on `ProjectSettingsPatchReq`. Validator rejects `"glossary_label" in self.model_fields_set` whenever `glossary_yaml` is unset or `None` (including `{"glossary_label": null}` alone), and rejects empty/whitespace-only `glossary_yaml` when non-null.
    *   In `service/settings_svc.py` (`apply_project_settings_update`): validate non-null glossary YAML (`load_glossary`) before writing (`settings_svc.py` stays SQL-free), then pass optional `glossary_spec: ProjectGlossarySpec | None = None` to `ProjectStateManager.update_project_pointers` (`state_store.py`). Inside its existing `begin_immediate` transaction, `update_project_pointers` enforces the active lease, applies pointer/snapshot updates, and calls `_state_records.py` helpers to append an immutable monotonic revision (`rev_key = f"gloss-{seq:06d}-{sha[:8]|cleared}"`, `revision_id = f"rev-{rev_key}"`) before calling `_build_project_state` (`ORDER BY rev_key DESC LIMIT 1`). Export and validate `project_glossary.json` in `bundles/exporter.py` and `bundles/_bundle_validate.py`.
    *   Expose read-only `active_glossary_sha256: str | None = None` and `active_glossary_label: str | None = None` on `ProjectState` (`state_store.py:_build_project_state`).
    *   In `cli/_commands_settings.py`: extract `profile_app` into `cli/_commands_profiles.py` for `D16` headroom; separate `ProjectClearFieldOpt` (adding `GLOSSARY = "glossary"`) from workspace `ClearFieldOpt`; define `--clear all` on `opendv project settings set` as clearing all nullable snapshot settings (`max-turns`, `max-tokens`, `timeout-seconds`, `model-overrides`) plus `glossary`, and add `--glossary <path>` (importing `read_workspace_safe_text(..., max_bytes=2_097_152)` directly from `opendv.cli.commands_model`) and `--glossary-label` only on `opendv project settings set`.
*   **Step-4 Prompt Context & Lazy `parsed_irs` Cache (`_discovery_run_ctx.py`, `_discovery_run.py`, `_mcp_scout_tools.py`):**
    1.  In `_discovery_run_ctx.py`: remove upfront `psvc.parse_document` from `build_source_and_doc_context` and reuse extended `_summarize_document_map(dmap, status=..., unapproved_pages=...)` (`parsing_svc.py:259-286`) directly over persisted `DocumentMap` (`OutlineNode`, `PageMapSpec.table_headers`), emitting explicit readiness status (`SCAN_UNAPPROVED` when zero readable pages exist vs. `PARTIAL_SCAN_UNAPPROVED` when `>= 1` readable page exists alongside unapproved scans, in addition to `READY | BINARY_ABSENT | EMPTY_TEXT`), unapproved page numbers, and `<= 1,500`-char / `truncated_bytes` indicator for every attached document source. Update `format_step4_prompt` to list `ground_documents` alongside `ground_columns`.
    2.  In `_discovery_run.py`: pass a two-argument `(project_id, doc_or_source_id)` wrapper around `resolve_readable_source_path` into `JobMcpBroker(...)` alongside a per-run `parsed_irs: dict[str, ParsedDocumentIR]` cache on `BrokerToolContext` (`_mcp_tools.py`). Restrict `ctx.parsed_irs` writes to full-document (`options=None`) parses (`coord_ground_documents`); in `_mcp_scout_tools.py`, support `DocumentMap.doc_id` → `source_id` fallback in `_load_doc_record_and_path`, project raw `ctx.parsed_irs[doc_id]` cache hits through `export_ir(..., sink_class="MODEL_EGRESS", redaction="on")` before populating `masked_doc_pages` / returning `PageTextView`, and cache partial `ParseOptions(pages=missing)` slices only in `ctx.parsed_pages` / `ctx.masked_doc_pages`.
*   **Delta Enrichment & Placeholder Fixes (`_ontology_deltas.py`, `_ontology_human_ops.py`, `_ontology_grounding.py`, `_mcp_tools.py`):**
    1.  Place shared placeholder-detection helper `is_auto_generated_description(concept_name: str, description: str) -> bool` in `_ontology_grounding.py` (imported by both `_grounding_orchestrator.py` and `_ontology_deltas.py`, avoiding circular imports).
    2.  `AddSynonym` (`_ontology_deltas.py`) and `RemoveSynonym` (`_ontology_human_ops.py`): call `rescore_concept(..., active_source, clear_receipts=False)` (preserving receipted mappings and scores while rescoring unreceipted mappings against active `KnowledgeSource`). In `reconcile_yaml_ontology` and `AddExternalMapping`, unconditionally rescore all new or modified unreceipted mappings (`grounding_receipt_id is None`) against active `KnowledgeSource` (requiring synonym-list equality only when matching unreceipted mappings, preserving unchanged committed mappings whose existing receipt remains valid, returning `Decimal("0.0000")` without stamping a FIBO SHA when the URI is absent from `source`, and building the active project `KnowledgeSource` dynamically per call inside `DiscoveryOntologyHelper` via `build_project_knowledge_source`).
    3.  `SetDescription`: permit `actor == "agent"` updates when `not c.description.strip()` or `is_auto_generated_description(c.concept_name, c.description)`, while enforcing `ensure_no_redacted_placeholder` for both `actor == "agent"` and `actor == "human"` and locking steward-authored descriptions (`ONT_EVO_CONTRACT_VIOLATION`). Add `_check_quote_no_leaks` on `SetDescription.description` and `AddConcept.description` at staging time inside `_mcp_tools.py:coord_propose_ontology_delta`.
    4.  `normalize_step4_raw_op` (`_discovery_run_ctx.py`): accept active `KnowledgeSource` (`OverlayKnowledgeSource` / `CompositeKnowledgeSource`), resolve per-URI `(reference_pack_id, reference_pack_sha256)` via `resolve_entry_source` (requiring `meta.origin_kind == "reference_standard"` before stamping `ExternalMapping` pack metadata), reject `urn:opendv:glossary:*` URIs when no active glossary exists (`ErrorCode.SYNTAX_INVALID_ARGUMENT`), and drop implicit `"fibo-core"` coercion on non-FIBO URIs.

### 4. Extended `GroundingReceipt`, Bundle Verification & Additive CLI/REST Parity

*   **Document & Glossary `GroundingReceipt` Verification (`models/events.py`, `_receipt_verification.py`, `fibo_pack_ops.py`, `bundles/exporter.py`, `bundles/_bundle_validate.py`, `bundles/importer.py`):**
    1.  Extend `GroundingReceipt.target_kind` to `Literal["table_anchor", "column", "document_concept", "document_table"]`. Enforce `reference_pack_sha256: str = Field(min_length=1)`, make `table_id: str | None = None` and `schema_fingerprint: str | None = None`, and add `doc_id: str | None = None`, `doc_sha256: str | None = None`, and `page_number: int | None = Field(default=None, ge=1)`. Define `doc_sha256` as `PageMapSpec.canonical_text_sha256` (always non-blank, including `domain_note`, matching `DocumentCitationRef.content_sha256` and `OcrPageReceipt.content_sha256`) resolved by canonical `doc_id` (`DocumentMap.doc_id`, with `source_id` aliasing). Enforce tabular vs. document required fields via `@model_validator`.
    2.  When document mentions or embedded tables (`status == "MATCHED"`) match a reference standard (`origin_kind == "reference_standard"`), `coord_ground_documents` mints a server `document_concept` or `document_table` receipt stamped with the child pack `(reference_pack_id, reference_pack_sha256)`. `Path B1` document concepts (`table_bindings=[]`, `external_mappings=[]`) remain anchored by `DocumentCitationRef` without requiring a `GroundingReceipt`.
    3.  In `_receipt_verification.py`:
        *   Share pack-digest and target-scope helpers across `_ontology_human_ops.py`, `fibo_pack_ops.py`, and `bundles/importer.py`. Validate document receipts against project `DocumentMap` (`pages[page_number].canonical_text_sha256 == rcpt.doc_sha256` plus a matching `DocumentCitationRef` in `concept.source_citations`), scoping glossary digest checks strictly to `rcpt.reference_pack_id == "glossary"` (Step-5 verification accepts only the latest active glossary revision's SHA—empty when `active=False`—whereas `.opendv.zip` import checks all historical `spec.active and bool(spec.sha256)` revisions).
        *   Thread `doc_maps_by_id` and `active_glossary_digests` through `compile_and_apply_deltas`, `reconcile_yaml_ontology`, and `apply_fibo_repin`; update `plan_repin_with_receipt_verification` (`fibo_pack_ops.py`) with optional `doc_maps_by_id`, branching by `target_kind` and copying `doc_id`/`doc_sha256`/`page_number` (`table_anchor_uri=None`) onto `fresh_receipt`.
        *   Scope receipt invalidation per mapping by `rcpt.target_kind` across `RemoveTableBinding` (tabular receipts only), `RemoveSourceCitation` (orphaned document receipts only), and `reconcile_yaml_ontology` (drop unconditional synonym-equality clearing on receipted mappings, preserving hybrid tabular/document receipts independently).
    4.  In `bundles/`: export and validate `project_glossary.json` (`exporter.py`, `_bundle_validate.py`), preserve `importer.py:372` (`provenance="imported_unverified"` unconditionally on all imported receipts per `SCEN-07`), and call shared `_receipt_verification.py` helpers checking valid pack SHA (`bundled_sha` for FIBO or any historical `spec.active and bool(spec.sha256)` digest when `reference_pack_id == "glossary"`) plus valid target scope (tabular fingerprint match, or non-absent document source resolving `source_id`/`DocumentMap.doc_id` aliases against absent-binary sources and matching `PageMapSpec.canonical_text_sha256`, flagging `METADATA_ONLY_BINARY_ABSENT`). Matching receipts are omitted from `ImportReadinessReport.unverified_receipt_ids`.
*   **Additive CLI & REST Contracts (`models/grounding.py`, `models/grounding_spi.py`, `cli/_commands_grounding.py`, `cli/_client_grounding.py`, `routes_workflows.py`):**
    *   Public `OntologyGroundReq` gains `doc_paths: list[str] = Field(default_factory=list, max_length=20)` (mutually exclusive with `project_id`; allowed with or without `request`), while `DocumentGroundingInput` stays internal to `models/grounding_spi.py` (omitted from `models/__init__.py`).
    *   Place `DocumentMentionGroundingResult`, `DocumentTableGroundingResult`, and `DocumentGroundingResult` directly inside public `models/grounding.py` (preventing circular imports with `SelectionStatus`/`CandidateMapping`/`GroundingResponse`):
        *   `DocumentMentionGroundingResult`: `choices: list[CandidateMapping]`, `status: SelectionStatus`, `surface_form: str`, `section_heading_path: list[str]`, `corroborating_occurrences: int`, `citation: DocumentCitationRef`, `existing_concept_uri: str | None = None`, `is_scen04_candidate: bool = False`, `steward_summary: str = ""`, and `grounding_receipt_id: str | None = None`.
        *   `DocumentTableGroundingResult`: `status: SelectionStatus`, `existing_concept_uri: str | None = None`, `is_scen04_candidate: bool = False`, `table_caption: str | None = None`, `headers: list[str]`, `concept_choices: list[CandidateMapping]`, `suggested_concept_name: str | None = None`, `citation: DocumentCitationRef` (`citation.page_number` holds page index), and `grounding_receipt_id: str | None = None` (omitting tabular `table_bindings`).
        *   `DocumentGroundingResult`: `doc_id: str`, `filename: str`, `readiness_status: Literal["READY", "PARTIAL_SCAN_UNAPPROVED", "BINARY_ABSENT", "SCAN_UNAPPROVED", "EMPTY_TEXT"]`, `unapproved_scan_pages: list[int]`, `mentions: list[DocumentMentionGroundingResult]`, and `embedded_tables: list[DocumentTableGroundingResult]`.
    *   `GroundingResponse.documents: list[DocumentGroundingResult] = []`; when both `tables` and `documents` run, `GroundingResponse.mode_used` reflects tabular execution (`agentic_reranked` / `symbolic_fast_path` / `symbolic_only` / `deterministic_only`); on document-only runs, `mode_used` is `"symbolic_only"` when a `KnowledgeSource` runs under default/agentic policy, or `"deterministic_only"` when `policy.mode == "deterministic_only"`.
    *   CLI & REST wiring:
        *   In `api/routes_workflows.py`: validate `body.doc_paths` via `enforce_grounding_asset_path(..., default_roots=tuple(dict.fromkeys((svc.raw_workspace_root, svc.workspace_root))))` (guarding remote requests and workspace containment) and forward `doc_paths=resolved_doc_paths` inside `OntologyGroundReq.model_construct(...)`; `ParsingService.parse_document` (`parsing_svc.py:213-218`) enforces `O_NOFOLLOW` and `fstat` `DEFAULT_MAX_SOURCE_BYTES`.
        *   In `cli/_commands_grounding.py`: remove the eager Layer-5 `ParsingService` `--doc` block (`lines 167-186`), forward `doc_paths=list(doc or ())`, default `--knowledge-source` to `None` (omitting it when `None` so `--glossary` infers `"glossary"` and `--knowledge-source fibo --glossary ...` raises `SYNTAX_INVALID_ARGUMENT`), and extend `format_grounding_response` to render document mentions and embedded tables alongside columns.
        *   In `discovery_svc.py`, `grounding_stateless.py`, and `cli/_client_grounding.py`: derive mixed-run `global_steward_notes` once inside Layer 4 from already-parsed `ParsedDocumentIR` / `DocumentMap` (avoiding duplicate parsing), bypass `resolve_harness(...)` and `ground_columns_orchestrated(...)` when no tables are supplied, skip `.opendv/` creation on standalone document calls, and compose active `project_glossary` via `build_project_knowledge_source` in `discovery_svc.ground_ontology`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Keeping `agy` Single-Turn Prompt-Only & `SdkHarnessRunner` Stubs

*   **Pros:** Zero changes to `subprocess_runner.py`, `sdk_runner.py`, or `JobMcpBroker`; simpler child-process setup.
*   **Cons:** Blocks `agy`, `claude` SDK, and `gemini` SDK from invoking `@page-range-scout`, `ground_documents`, `ground_columns`, `search_concepts`, `search_fibo`, or `ask_domain_clarification`, leaving only `claude-cli` able to run iterative Step-4 discovery or scanned-page inspection.
*   **Reason for Rejection:** Step 4 requires identical MCP broker tool access across all four configured harnesses; Spike 0 verified `agy 1.5.18 --sandbox` executes workspace MCP config discovery and a single-tool broker round-trip via ephemeral `.agents/mcp_config.json` and `--settings` without touching host `~/.gemini/` state, and a bounded MCP client loop brings `claude` and `gemini` SDK runners into parity.

### Alternative B: Thin Step-4 Prompt/Delta Glue Only

*   **Pros:** Minimal immediate diff touching only `_discovery_run_ctx.py` and `_ontology_deltas.py`.
*   **Cons:** Leaves `opendv ontology ground --doc` without document mention/table grounding, omits deterministic `OverlayKnowledgeSource` deduplication between committed/staged tabular hubs and documents (`AP-11`), and provides no reproducible precision/recall benchmark.
*   **Reason for Rejection:** End-to-end document grounding requires a synchronous Layer-2a engine (`src/opendv/grounding/unstructured/`) compliant with `V2_LAYER_BANS` alongside `@page-range-scout` rather than ad-hoc prompt injection alone.

### Alternative C: Reusing Module 1A `calibration.py` & Tabular `table_bindings` for Document Evidence

*   **Pros:** Reuses `select_and_calibrate` (`calibration.py`) and tabular `GroundingReceipt` fields without new scoring math or receipt fields.
*   **Cons:** `calibration.py` is fitted on `190` SQL columns and enforces SQL `n_eff > 0` plus `"shape_range"`, which distorts confidence intervals on prose and embedded document tables. Forcing PDF/DOCX `DocumentBlock(kind="table")` headers into SQL `ConceptTableBinding` rows also violates downstream Data Vault column triage (`DV-COL-001`).
*   **Reason for Rejection:** Calibration math and schema bindings must match the data modality (`DocumentCalibrationParams` + `document_concept` / `document_table` receipts anchored by raw `DocumentCitationRef`, keeping `table_bindings=[]`).

### Alternative D: Freezing `schemas/v2/openapi.json`

*   **Pros:** Avoids regenerating `schemas/v2/{openapi,cli-spec}.json`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts`.
*   **Cons:** Prevents `POST /api/v1/ontology/ground` from accepting `doc_paths` and returning `GroundingResponse.documents`, breaking CLI/API contract parity under `--api-url`.
*   **Reason for Rejection:** Maintaining contract parity across CLI, OpenAPI, and DTOs requires additive `schemas/v2/{openapi,cli-spec}.json` updates (`doc_paths` + `GroundingResponse.documents`).

### Alternative E: Storing Host Glossary File Paths in `ProjectSettingsSnapshot`

*   **Pros:** Smaller `settings_snapshot_json` payload without storing YAML text inside SQLite.
*   **Cons:** Machine-local filesystem paths break portable `.opendv.zip` exports across environments and provide no content SHA-256 binding for `GroundingReceipt` verification on import.
*   **Reason for Rejection:** Persisting validated YAML glossaries as monotonic `rev_kind="project_glossary"` revisions in `project.sqlite` keeps `.opendv.zip` bundles self-contained and verifiable across machines without exposing host paths.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:** Raw document text is processed strictly inside synchronous local layers (`redaction="off"` in memory only to compute raw `DocumentCitationRef` spans). Candidate spans, `section_heading_path`, and `DocumentTableGroundingResult.{table_caption, headers}` overlapping `find_pii_spans(..., include_redacted_leaks=True)` or `find_pipe_table_aba_spans` are shrunk at token boundaries or dropped; outbound `MODEL_EGRESS` prompts exclude `pii_tokenizer`-detected spans and `<MASKED_PII>` placeholders (`ensure_no_redacted_placeholder` enforced at staging and commit). Ephemeral `agy` MCP configs run inside `IsolatedTempCwd` with built-in tool deny settings and minimal allowlisted env vars without modifying host `~/.gemini/`. `JobMcpBroker` enforces constant-time role-scoped Bearer token checks on `/mcp/<nonce>/{coord,scout}`, and `bundles/importer.py` maintains unconditional `provenance="imported_unverified"` (`SCEN-07`) on unkeyed `.opendv.zip` imports.
*   **Performance & Latency:** Layer-2a `src/opendv/grounding/unstructured/` runs synchronously with zero LLM, network, or DB calls under bounded extraction limits (`<= 20` documents per request, `<= 200` mentions and `<= 50` embedded tables per document, target `< 500 ms` deterministic scoring per 10-page document). `format_step4_prompt` reads persisted `DocumentMap` without upfront parsing, `BrokerToolContext.parsed_irs` caches IR per document per run, `ground_documents` enforces `<= 64 KB` payloads via 5-stage pagination, and `SdkHarnessRunner` enforces `request.budget.max_turns`, `max_tokens`, and `timeout_seconds`.
*   **Rollout & Rollback:** Schema changes to `GroundingReceipt`, `OntologyGroundReq`, `GroundingResponse`, `ProjectSettingsPatchReq`, `StagedCandidateSpec`, `ProjectState`, and `VALID_REV_KINDS` (`project_glossary`) are additive: new binaries read existing `project.sqlite` databases and legacy `.opendv.zip` bundles with no migration required. Once a project persists `project_glossary` revisions or `document_concept` / `document_table` receipts, rolling back to older binaries whose `VALID_REV_KINDS` and `GroundingReceipt` validators reject those records requires pruning or migrating those rows before downgrade.

--------------------------------------------------------------------------------

## Risks & Mitigations

| Risk / Limit | Impact | Mitigation |
| :--- | :--- | :--- |
| **PII regex/entropy recall limits on free-text prose or non-standard identifiers (e.g., material non-public information [`MNPI`] or custom IDs)** | Unstructured quotes outside `pii_tokenizer` patterns might surface in citations or `MODEL_EGRESS` summaries. | Scan all extracted quotes, headings, table captions/headers/cells, and Step-4 descriptions through `find_pii_spans(..., include_redacted_leaks=True)` and `find_pipe_table_aba_spans`; shrink/drop overlapping spans and treat non-tokenizer domain privacy rules as Steward review scope. |
| **Analytical `document_evidence` scoring variance across unseen prose layouts** | Over- or under-confident Step-4 suggestions before empirical calibration. | Keep `calibration_mode="document_evidence"` explicit in DTOs, enforce `1x` structural-anchor gating for `SCEN-04` (`table_bindings=[]`), preserve `@page-range-scout` human/Steward inspection, and enforce the held-out real-document benchmark (`tests/grounding/test_unstructured_benchmark.py`). |
| **Gemini `FunctionDeclaration` rejection of complex 36-op `propose_ontology_delta` unions** | Runtime 400 errors on `gemini` SDK Step-4 turns. | Inline `$defs`, flatten `anyOf` unions, strip `$schema`/`additionalProperties` inside `_sdk_mcp_loop.py`, omit `response_schema` on tool turns, and verify against mock + real-schema unit tests (`test_step4_harness_mcp_parity.py`). |
| **Append-only `project_glossary` revision growth in `project.sqlite`** | Repeated glossary uploads increase DB and `.opendv.zip` size. | Enforce `MAX_GLOSSARY_BYTES = 2_097_152` per revision and retain append-only history so historical `GroundingReceipt` digests remain verifiable during bundle export/import. |
| **`D16` (`< 5,000` token) ceiling pressure on near-limit files (`_grounding_orchestrator.py`, `_ontology_human_ops.py`, `sdk_runner.py`, `_commands_settings.py`, `fibo/knowledge_source.py`, `state_store.py`)** | Adding code directly causes `test_module_token_budget.py` CI failure. | Route new functionality into sibling modules (`models/_pii_spans.py`, `models/grounding_spi.py`, `agents/_sdk_mcp_loop.py`, `service/_mcp_doc_grounding_tool.py`, `service/_state_records.py`, `service/workflows/_ontology_knowledge_ctx.py`, `service/workflows/_receipt_verification.py`, `cli/_commands_profiles.py`), leave `pii_tokenizer.py` untouched (`models/_pii_spans.py` imports primitives from it), and verify `tests/architecture/` after each phase. |

--------------------------------------------------------------------------------

## Additional Resources

*   Module 1A grounding specification: [`ontology-grounding-engine-and-fibo-pack.md`](ontology-grounding-engine-and-fibo-pack.md)
*   Stage-1 unstructured parsing specification: [`unstructured-parsing-engine.md`](unstructured-parsing-engine.md)
*   Clean-sheet V2 architecture & scenarios: [`v2-clean-sheet-architecture.md`](v2-clean-sheet-architecture.md) and [`docs/29-discovery-grounding-and-evolution-scenarios.md`](../29-discovery-grounding-and-evolution-scenarios.md)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Work is split into four sequential, independently verifiable phases. All new and modified Python modules remain strictly below `5,000` `cl100k_base` tokens (`D16`) with zero duplicate code blocks `>= 8` lines (`tests/architecture/test_clone_detection.py`).

### Target Files by Implementation Phase

---

#### Phase 1: Layer-1 DTOs, Layer-1 `find_pii_spans`, & `CompositeKnowledgeSource`

##### 1.1 `src/opendv/models/_pii_spans.py` (Create), `src/opendv/parsing/redaction.py` (Modify), & `src/opendv/grounding/kernel/pii_core.py` (Modify)

*   **Type / Scope:** `~50`-line Layer-1 PII span helper, Layer-2b parsing consumer, and Layer-2a kernel re-export (`D16`-safe; zero edits to `models/pii_tokenizer.py`).
*   **Proposed Changes:**
    *   Create an `~50`-line sibling `src/opendv/models/_pii_spans.py` importing existing `pii_tokenizer.py` primitives (`RE_ABA_DIGITS`, `RE_ABA_CONTEXT`, `RE_SSN`, `RE_EIN`, `RE_EMAIL`, `RE_PHONE`, `RE_IBAN`, `RE_CC_PAN`, `RE_HEX_64`, `is_valid_aba_routing`, `is_valid_luhn`, `is_non_credential_digest_column`, `find_high_entropy_tokens`, `find_pipe_table_aba_spans`, `REDACTED_LEAK_RE`), relocating `_TOKEN_STRIP_CHARS` and `_merge_spans` from `parsing/redaction.py:53, 115` into `models/_pii_spans.py`, and exposing `find_pii_spans(text: str, *, col_name: str | None = None, exempt_high_entropy: bool = False, include_redacted_leaks: bool = False) -> list[tuple[int, int]]`.
    *   Re-import `_merge_spans` and `find_pii_spans` from `opendv.models._pii_spans` inside `parsing/redaction.py` (leaving `align_pii_spans_to_boxes` scan behavior unchanged via default `include_redacted_leaks=False`) and re-export `find_pii_spans`, `find_pipe_table_aba_spans`, and `REDACTED_LEAK_RE` from `grounding/kernel/pii_core.py`.

##### 1.2 `src/opendv/models/grounding_spi.py`, `events.py`, `grounding.py`, `project.py`, & `__init__.py` (Modify)

*   **Type / Scope:** Layer-1 internal calibration/input DTOs & public/shared DTO extensions (`models/__init__.py` exports `ProjectGlossarySpec` and re-exports `DocumentGroundingResult` from `models/grounding.py`, while `DocumentCalibrationParams` and `DocumentGroundingInput` stay omitted from `models/__init__.py` inside `models/grounding_spi.py`).
*   **Proposed Changes:**
    *   `grounding_spi.py`: Add `DocumentCalibrationParams(StrictModel)` (`w_lex: float = 0.65`, `w_ctx: float = 0.15`, `w_corr: float = 0.10`, `w_margin: float = 0.10`, `exact_threshold: float = 0.85`, `exact_margin_min: float = 0.15`, `matched_point_min: float = 0.65`, `matched_lower_min: float = 0.45`, `ambiguous_point_min: float = 0.35`, `scen04_body_min_occurrences: int = 2`, `base_half_width: float = 0.18`, `corroboration_shrink: float = 0.04`, `max_mentions_per_doc: int = 200`, `max_mentions_per_page: int = 40`, `max_tables_per_doc: int = 50`) and `DocumentGroundingInput` (`doc_id: str = Field(min_length=1)`, `filename: str = Field(min_length=1)`, `parsed_ir: ParsedDocumentIR | None = None`, `approved_scan_pages: list[int] = Field(default_factory=list)`, `metadata_only_binary_absent: bool = False`, validated so `parsed_ir is not None` unless `metadata_only_binary_absent=True`).
    *   `events.py`: Extend `GroundingReceipt.target_kind` to `Literal["table_anchor", "column", "document_concept", "document_table"]`; enforce strip-checked `reference_pack_sha256: str = Field(min_length=1)` (rejecting whitespace-only strings); make `table_id: str | None = None` and `schema_fingerprint: str | None = None`; add `doc_id: str | None = None`, `doc_sha256: str | None = None` (`PageMapSpec.canonical_text_sha256`), and `page_number: int | None = Field(default=None, ge=1)`. Enforce symmetric validation: tabular targets (`"table_anchor"`, `"column"`) require non-blank `table_id` + `schema_fingerprint` (`source_column` non-blank for `"column"`, `None` for `"table_anchor"`) and reject any non-`None` `doc_id`, `doc_sha256`, or `page_number`; document targets (`"document_concept"`, `"document_table"`) require non-blank `doc_id`, `doc_sha256`, and `page_number >= 1` and reject any non-`None` `table_id`, `schema_fingerprint`, `source_column`, or `table_anchor_uri`.
    *   `grounding.py`: Add `"document_evidence"` to `ConfidenceInterval.calibration_mode`; define `DocumentMentionGroundingResult` (`status`, `surface_form`, `section_heading_path`, `corroborating_occurrences`, `choices: list[CandidateMapping]`, `citation`, `existing_concept_uri`, `is_scen04_candidate`, `steward_summary`, `grounding_receipt_id: str | None = None` — callers use `CandidateMapping.to_quantized_confidence()`), `DocumentTableGroundingResult` (`status`, `existing_concept_uri: str | None = None`, `is_scen04_candidate: bool = False`, `table_caption: str | None = None`, `headers: list[str]`, `concept_choices: list[CandidateMapping]`, `suggested_concept_name: str | None = None`, `citation` [page index read from `citation.page_number`], `grounding_receipt_id: str | None = None`), and `DocumentGroundingResult` (`doc_id`, `filename`, `readiness_status: Literal["READY", "PARTIAL_SCAN_UNAPPROVED", "BINARY_ABSENT", "SCAN_UNAPPROVED", "EMPTY_TEXT"]`, `unapproved_scan_pages`, `mentions`, `embedded_tables`) inside `models/grounding.py` (acyclic with `SelectionStatus` / `CandidateMapping`); add `doc_paths: list[str] = Field(default_factory=list, max_length=20)` to `OntologyGroundReq` (mutually exclusive with `project_id`; allowed with or without `request`; non-blank path entries; infer `knowledge_source="glossary"` when `glossary_path` is provided and `"knowledge_source" not in self.model_fields_set`); add `documents: list[DocumentGroundingResult] = Field(default_factory=list)` to `GroundingResponse`.
    *   `project.py`: Add `ProjectGlossarySpec(StrictModel)` (`glossary_yaml`, `sha256` validated against raw UTF-8 `hashlib.sha256(glossary_yaml.encode("utf-8")).hexdigest()`, `label`, `active`); add `glossary_yaml: str | None = Field(default=None, max_length=2_097_152)` and `glossary_label: str | None = None` (both in `_PATCH_NULLABLE_FIELDS`) to `ProjectSettingsPatchReq` (validator rejects `"glossary_label" in self.model_fields_set` whenever `glossary_yaml` is unset or `None`, and rejects empty/whitespace-only non-null `glossary_yaml`); add read-only `active_glossary_sha256: str | None = None` and `active_glossary_label: str | None = None` to `ProjectState`; add optional `run_id: str | None = None`, `op_type: str = "AddConcept"`, `synonyms: list[str] = Field(default_factory=list)`, and `external_mappings: list[ExternalMapping] = Field(default_factory=list)` on `StagedCandidateSpec`.

##### 1.3 `src/opendv/grounding/spi.py` (Modify), `providers/{fibo, glossary}/knowledge_source.py` (Modify), `kernel/composite.py` (Create), `kernel/{_project_source, lexical, overlay, __init__}.py` (Modify), & `tests/grounding/{test_grounding_dtos_and_spi, test_overlay_and_step4_projection}.py` (Modify)

*   **Type / Scope:** Layer-2a Service Provider Interface (`SPI`) `KnowledgeSource.vocabulary_terms()`, `CompositeKnowledgeSource`, `OverlayKnowledgeSource`, and test doubles.
*   **Proposed Changes:**
    *   Add `vocabulary_terms(self) -> tuple[str, ...]` on `KnowledgeSource` (`spi.py`), backed by a shared `LexicalIndex.vocabulary_terms(entry_kinds=...)` helper in `kernel/lexical.py` (avoiding duplicated token/stopword loops across providers) and pinned per provider (`FiboKnowledgeSource`: `entry_kind == "class"` only, excluding object/data properties, `< 3`-char tokens, and stopwords; `GlossaryKnowledgeSource`: `entry_kind == "glossary_term"`; `ProjectGraphASource`: `entry_kind == "class"`; `OverlayKnowledgeSource`: unmuted union across `base_source` and `project_source` unless `is_bypassed`; `CompositeKnowledgeSource`: union across children) plus `tests/grounding/` test doubles.
    *   Implement `CompositeKnowledgeSource` over a non-empty tuple of `KnowledgeSource`s with deterministic `metadata`, `calibration_params` (first non-`None` child `calibration_params`), concise SPI delegation methods (keeping wrappers `< 8` lines to satisfy `test_clone_detection.py`: `expand_query_terms` deduplicated union, `recall_by_text` merged/deduped with higher-priority tie-break, `match_values_or_mentions` merged hits, `get_item` priority order, `get_ancestors` owning child, `score` owning child/max, `vocabulary_terms` union), `resolve_entry_source(entry_id) -> KnowledgeSourceMetadata | None`, and per-child partitioned `evaluate_structured_candidates` (preventing `FiboKnowledgeSource` hard vetoes on glossary URIs).
    *   Add `in_run_ontology: GraphAOntology | None = None` and `resolve_entry_source(entry_id)` (delegating recursively to `base_source.resolve_entry_source(entry_id)` when defined on `base_source`—falling back to `base_source.metadata` if `get_item(entry_id) is not None`—before checking `project_source` when `not self.is_bypassed`) on `OverlayKnowledgeSource.__init__`, computing `has_in_run = in_run_ontology is not None` and passing `concept_memory=()` under `full_rebuild` while collapsing committed `ontology` and `in_run_ontology` once into a single `self.project_source` (`self.is_bypassed = (discovery_mode == "full_rebuild" and not has_in_run)`) so `full_rebuild` bypasses only prior committed `GraphAOntology` concepts without duplicating SPI methods.

**Phase 1 Checkpoint:** `uv run pytest tests/architecture/test_import_contracts.py tests/architecture/test_module_token_budget.py tests/grounding/test_grounding_dtos_and_spi.py tests/grounding/test_overlay_and_step4_projection.py -q` and `uv run mypy src/opendv/models src/opendv/parsing/redaction.py src/opendv/grounding/spi.py src/opendv/grounding/kernel src/opendv/grounding/providers`.

---

#### Phase 2: Layer-2a Module 1B Engine & Step-4 `ground_documents` / Prompt / Delta / Receipt Fixes

##### 2.1 `src/opendv/grounding/unstructured/` (`__init__.py`, `extract.py`, `engine.py` — Create), `tests/architecture/test_import_contracts.py` (Modify), & `tests/grounding/test_unstructured_engine.py` (Create)

*   **Type / Scope:** Layer-2a Module 1B synchronous unstructured grounding engine, `V2_LAYER_BANS` isolation, and unit suite.
*   **Proposed Changes:**
    *   Register `src/opendv/grounding/unstructured` in `V2_LAYER_BANS` (`tests/architecture/test_import_contracts.py`: bans `opendv.grounding.providers`, `opendv.grounding.structured`, and `opendv.parsing`; add `opendv.grounding.unstructured` to `kernel/` and `structured/` bans).
    *   `extract.py`: Skip unapproved OCR pages (`page.needs_ocr and page.page_number not in approved_scan_pages`), parse raw `ParsedDocumentIR` headings (filtering generic boilerplate headings via deterministic stop-list), structural definitions, cached `KnowledgeSource.vocabulary_terms()` n-grams (`1..4` tokens), and `DocumentBlock(kind="table")` headers/captions. Scrub or drop any PII-tainted segments (`find_pii_spans(..., include_redacted_leaks=True)`) on `section_heading_path`, `table_caption`, and `headers` prior to `MODEL_EGRESS` construction. Resolve verbatim substring `DocumentCitationRef` anchors using `opendv.models.document_ir.{normalize_page_text, compute_canonical_text_sha256}` with token-boundary shrink/skip around `find_pii_spans(..., include_redacted_leaks=True)` and `find_pipe_table_aba_spans`, ensuring embedded table citations match contiguous non-PII raw page text (dropping the table candidate if none exists) (`Gate V4`-compliant).
    *   `engine.py`: `UnstructuredGroundingEngine(source: KnowledgeSource)` implementing `ground(documents, *, max_choices: int = 3, ci_level: float = 0.90, calibration: DocumentCalibrationParams | None = None) -> list[DocumentGroundingResult]` using `DocumentCalibrationParams` equations (`calibration_mode="document_evidence"`, `ConfidenceInterval.level = ci_level`), pre-margin ranking (`w_lex * s_i + w_ctx * s_ctx_i`), `s_alt` distinct-label margin (`margin_i = 0.0` for `choices[1:]`, forcing exact pre-margin distinct-label ties to `AMBIGUOUS`), decoupled `SCEN-04` structural salience (`1x` `is_structural_anchor=True` vs. `>= 2` body mentions, `external_mappings=[]` when `NO_MATCH`/`AMBIGUOUS`), and `DocumentTableGroundingResult` caption-primary scoring (taking maximum per-header recall across the first `8` headers when `table_caption` is absent), matching committed + in-run staged concepts via `OverlayKnowledgeSource` before generating `SCEN-04` candidates.
    *   `tests/grounding/test_unstructured_engine.py`: Verify `DocumentCitationRef` generation, token-boundary PII shrink/skip plus `section_heading_path`/`table_caption`/`headers` scrubbing, embedded `DocumentBlock(kind="table")` citation anchoring against `resolve_citation` + `verify_v4_unstructured` on real `.pdf`/`.docx`/`.md` fixtures, decoupled `SCEN-04` `1x` structural (excluding boilerplate headings) vs. `>= 2` body admission, caption-primary / max-8-header table scoring, pre-margin tie -> `AMBIGUOUS`, and `DocumentCalibrationParams` boundaries.

##### 2.2 `src/opendv/service/_state_ddl.py` (Modify), `_state_records.py` (Modify), `workflows/discovery_svc.py` (Modify), `workflows/_ontology_knowledge_ctx.py` (Create), & `workflows/_receipt_verification.py` (Create)

*   **Type / Scope:** Glossary revision schema/helpers, deduplicated Layer-4 hydration, composite provenance, `Bm25MatcherPort` adapter, and multi-modality receipt checks.
*   **Proposed Changes:**
    *   `_state_ddl.py` & `_state_records.py`: Add `"project_glossary"` to `VALID_REV_KINDS`, add monotonic glossary write (`gloss-{seq:06d}-{sha8|cleared}`, `revision_id = f"rev-{rev_key}"`) and `ORDER BY rev_key DESC LIMIT 1` lookup helpers in `_state_records.py`.
    *   `discovery_svc.py` & `_ontology_knowledge_ctx.py`:
        *   Move `_merge_staged_candidates` (plus `_safe_staged_uri`, `_dedupe_models`) out of `discovery_svc.py:89-152` into `_ontology_knowledge_ctx.py`, filtering by `run_id` when building active-run `in_run_ontology` (unfiltered in `export_ontology`), filtering `op_type == "AddConcept"`, and mapping `synonyms` / `external_mappings`.
        *   Provide `build_project_knowledge_source(state_store, project_id, base_fibo=..., glossary_bytes=...)` (honoring per-request `req.fibo_pack` / `req.glossary_path` overrides ahead of persisted project defaults) and `resolve_pack_metadata_for_uri(uri, source)`.
        *   Implement `KnowledgeSourceQueryAdapter(Bm25MatcherPort)` wrapping a `CompositeKnowledgeSource` / `KnowledgeSource` (`origin_kind == "reference_standard"`) via `recall_by_text(..., entry_kinds={"class", "glossary_term"})`, reading `definition` and `parent_uri = item.parent_ids[0] or None` from `get_item(hit.entry_id)`, formatting `raw_bm25 = f"{hit.raw_score:.4f}"`, computing `suggested_path: Literal["PATH_A1", "PATH_A2"]` from `hit.raw_score >= GROUNDING_MIN_CONFIDENCE` and label/alias match (`fibo/loader.py:506-510`), and retaining all `top_k` hits including `< 0.65` scores.
    *   `_receipt_verification.py`: Provide shared pack-digest and target-scope helpers reused across `_ontology_human_ops.py`, `fibo_pack_ops.py`, and `bundles/importer.py`. Validate `document_concept` / `document_table` receipts (`doc_sha256 == PageMapSpec.canonical_text_sha256` plus matching `DocumentCitationRef` in `concept.source_citations`) and scope glossary digest verification strictly to `rcpt.reference_pack_id == "glossary"` (Step-5 commit checks only the latest active glossary revision's SHA—empty set when `active=False`—whereas `.opendv.zip` bundle import checks all historical `spec.active and bool(spec.sha256)` revisions).

##### 2.3 `src/opendv/service/_mcp_doc_grounding_tool.py` (Create), `_mcp_grounding_tool.py`, `_mcp_tools.py`, `_mcp_scout_tools.py`, & `mcp_broker.py` (Modify)

*   **Type / Scope:** Step-4 MCP tools (`ground_documents`, `ground_columns`, `search_fibo`, `scout_read_document_pages`) and OAuth discovery behavior.
*   **Proposed Changes:**
    *   `_mcp_doc_grounding_tool.py`:
        *   Implement `coord_ground_documents(ctx, doc_ids=None, mention_offset=0, steward_notes=None, max_choices=3)`, validating `mention_offset >= 0` / `max_choices >= 1` (`SYNTAX_INVALID_ARGUMENT`), enforcing single-doc scope when `mention_offset > 0`, and retaining `embedded_tables` only on `mention_offset == 0`.
        *   Read/cache full-document `ParsedDocumentIR` in `ctx.parsed_irs` via `ctx.source_path_resolver`, reuse `ctx.fibo_source` directly when non-`None` (calling `build_project_knowledge_source` only when `ctx.fibo_source is None`), run `UnstructuredGroundingEngine.ground(..., max_choices=max_choices)`, and mint `document_concept` / `document_table` `GroundingReceipt` rows strictly when `status == "MATCHED"` and `top_hit.origin_kind == "reference_standard"` with child `(reference_pack_id, reference_pack_sha256)`.
        *   Emit deduplicated concept-level `suggested_deltas` (`AddSourceCitation`, `AddSynonym`, `AddExternalMapping`, and `SCEN-04` `AddConcept` with `urn:opendv:{ns}:{PascalCaseSlug}`—merging `source_citations` on colliding slugs, without auto-emitting `AddAttribute`). Look up `steward_notes` via a flat `dict[str, str]` map (`doc_id` / `filename` / `"global"` / `"*"`) rather than tabular `_parse_steward_notes`, while sharing `_json_bytes` and the parameterized 5-stage `<= 64 KB` cascade (Stage 2 truncating `mention["steward_summary"]` only, never `citation.verbatim_quote`) with `_mcp_grounding_tool.py`.
    *   `_mcp_grounding_tool.py`: Delegate hydration and knowledge-source building to `_ontology_knowledge_ctx.py` (reusing `ctx.fibo_source` when non-`None`); resolve per-URI child `(reference_pack_id, reference_pack_sha256)` on minted tabular `GroundingReceipt`s.
    *   `_mcp_tools.py`: Add `parsed_irs: dict[str, ParsedDocumentIR]` cache on `BrokerToolContext` (written only for full-document parses); `coord_search_fibo` already queries `ctx.bm25_matcher` (no change needed when `_discovery_run.py` supplies `KnowledgeSourceQueryAdapter`). In `coord_propose_ontology_delta`, set `run_id=ctx.run_id`, `op_type=op.op_type` across both `AddConcept` and `else:` branches, scope cross-run `revision_id` / `rev_key` with a `run_id` suffix (guarding against overwriting `"PROMOTED"` revisions), add `synonyms=list(op.synonyms)` and `external_mappings=list(op.external_mappings)` on `AddConcept`, and run `_check_quote_no_leaks` on `SetDescription.description` and `AddConcept.description`.
    *   `_mcp_scout_tools.py`: Support `DocumentMap.doc_id` → `source_id` fallback inside `_load_doc_record_and_path`, project raw `ctx.parsed_irs[doc_id]` cache hits through `export_ir(..., sink_class="MODEL_EGRESS", redaction="on")` before populating `masked_doc_pages` / returning `PageTextView`, and never write partial `ParseOptions(pages=missing)` parses into `ctx.parsed_irs`.
    *   `mcp_broker.py`: Expose `ground_documents` on `_build_coord_server(ctx)` and rely on the existing `:411` unauthenticated `404` JSON handler for `GET /.well-known/oauth-protected-resource*` probes (no duplicate route branch).

##### 2.4 `src/opendv/service/workflows/{_discovery_run_ctx, _discovery_run, _ontology_deltas, _ontology_human_ops, _ontology_grounding, _discovery_ontology, _grounding_orchestrator, _grounding_projection}.py`, `service/parsing_svc.py`, & `service/fibo_pack_ops.py` (Modify)

*   **Type / Scope:** Step-4 diagnostics, delta enrichment fixes, and per-URI receipt stamping.
*   **Proposed Changes:**
    *   `parsing_svc.py` & `_discovery_run_ctx.py`: Extend `_summarize_document_map` to scrub PII spans inside `OutlineNode` titles and `PageMapSpec.table_headers` and emit readiness status (`SCAN_UNAPPROVED` when zero readable pages exist vs. `PARTIAL_SCAN_UNAPPROVED` when `>= 1` readable page exists alongside unapproved scans, in addition to `READY | BINARY_ABSENT | EMPTY_TEXT`), unapproved scan page list, and `truncated_bytes`; remove upfront `psvc.parse_document` from `build_source_and_doc_context`; list `ground_documents` in `format_step4_prompt`; update `normalize_step4_raw_op` to use active `KnowledgeSource` (resolve per-URI pack ID/SHA via `resolve_entry_source` requiring `meta.origin_kind == "reference_standard"`, reject `urn:opendv:glossary:*` when no glossary is active).
    *   `_discovery_run.py`: Pass a two-argument `(project_id, doc_or_source_id)` wrapper around `resolve_readable_source_path`, composite `KnowledgeSource`, and `KnowledgeSourceQueryAdapter` into `JobMcpBroker`; pass active `KnowledgeSource` to `normalize_step4_raw_op`.
    *   `_ontology_grounding.py`, `_ontology_deltas.py`, `_ontology_human_ops.py`, & `_discovery_ontology.py`:
        *   Complete `KnowledgeSource | FiboPackQueryAdapter` migration across shared helpers (guarding `get_item()` before metadata reads) and place `is_auto_generated_description` in `_ontology_grounding.py` (shared without import cycles).
        *   Call `rescore_concept(..., active_source, clear_receipts=False)` on `AddSynonym` and `RemoveSynonym`, and unconditionally rescore new/modified unreceipted mappings in `AddExternalMapping` and `reconcile_yaml_ontology` against active `KnowledgeSource` (requiring synonym-list equality only for unreceipted mappings, preserving unchanged `m == pm` mappings and their `imported_unverified` / valid receipts, returning `Decimal("0.0000")` without stamping a FIBO SHA when absent from `source`, and passing `FiboKnowledgeSource(loader=loader)` from `apply_fibo_repin` while preserving `replaces_uris` on `RepinExternalMapping`).
        *   Allow agent `SetDescription` over blank/auto-generated default descriptions while enforcing `ensure_no_redacted_placeholder` for both actors; construct active project `KnowledgeSource` dynamically per call inside `DiscoveryOntologyHelper` via `build_project_knowledge_source`; delegate verification to `_receipt_verification.py`.
        *   Scope receipt invalidation per mapping by `rcpt.target_kind` across `RemoveTableBinding` (tabular only), `RemoveSourceCitation` (orphaned document only), and `reconcile_yaml_ontology` without wiping hybrid receipts; thread `doc_maps_by_id` + `active_glossary_digests` through `compile_and_apply_deltas`, `reconcile_yaml_ontology`, and `apply_fibo_repin` (including `DiscoveryOntologyHelper`).
    *   `_grounding_orchestrator.py` & `_grounding_projection.py`: Thread optional `source: KnowledgeSource | None = None` through `project_grounding_to_deltas` so `ProjectionState.ext_map` stamps per-URI child `(reference_pack_id, reference_pack_sha256)` even on unreceipted composite entries (leaving `_grounding_reranker.py` untouched).
    *   `fibo_pack_ops.py`: Add optional `doc_maps_by_id: Mapping[str, DocumentMap] | None = None` to `plan_repin_with_receipt_verification`, share `_receipt_verification.py` helper, type-check `table_id: str | None` under `mypy --strict`, copy `doc_id`/`doc_sha256`/`page_number` (`table_anchor_uri=None`) onto `fresh_receipt`, and preserve document-backed FIBO receipts during `--apply-repin`.

**Phase 2 Checkpoint:** `uv run pytest tests/grounding/test_unstructured_engine.py tests/architecture/test_import_contracts.py tests/architecture/test_module_token_budget.py tests/architecture/test_no_hardcoded_literals.py tests/architecture/test_clone_detection.py -q` and `uv run mypy src/opendv/grounding src/opendv/service/workflows src/opendv/service/mcp_broker.py src/opendv/service/_mcp_tools.py src/opendv/service/_mcp_scout_tools.py src/opendv/service/_mcp_grounding_tool.py src/opendv/service/_mcp_doc_grounding_tool.py src/opendv/service/fibo_pack_ops.py src/opendv/service/parsing_svc.py src/opendv/service/_state_ddl.py src/opendv/service/_state_records.py`.

---

#### Phase 3: Project Glossary Persistence, Bundle Verification, CLI/REST Parity & Documentation

##### 3.1 `src/opendv/service/state_store.py`, `settings_svc.py`, `workflows/discovery_svc.py`, & `workflows/grounding_stateless.py` (Modify)

*   **Type / Scope:** SQLite glossary revision persistence, project settings patch, `fibo-qa`, and stateless/project doc grounding.
*   **Proposed Changes:**
    *   `state_store.py` & `settings_svc.py`: In `settings_svc.py` (`apply_project_settings_update`, staying SQL-free), validate non-null YAML (`load_glossary`) before mutating, pop `glossary_yaml` / `glossary_label` before `ProjectSettingsSnapshot.model_validate`, and pass optional `glossary_spec: ProjectGlossarySpec | None = None` to `ProjectStateManager.update_project_pointers` (`state_store.py`), which inside its existing `begin_immediate` transaction enforces the active lease, updates snapshot/pointer rows, and invokes `_state_records.py` helpers to persist the monotonic `project_glossary` revision before `_build_project_state` resolves `active_glossary_sha256` and `active_glossary_label` (`ORDER BY rev_key DESC LIMIT 1`).
    *   `discovery_svc.py` & `grounding_stateless.py`:
        *   Call `_ontology_knowledge_ctx.py` helpers (`build_project_knowledge_source` in `discovery_svc.ground_ontology`, applying per-request `--glossary` / `--fibo-pack` overrides ahead of persisted project defaults on `--project` runs, and populating `GroundingResponse.documents` from attached `DOC_SOURCE_KINDS`).
        *   Branch `if req.project_id is None:` in `discovery_svc.py:411` and guard `if req.request is None and not req.doc_paths:` in `grounding_stateless.py:63`; invoke `resolve_harness(...)` and `ground_columns_orchestrated(...)` only when `ground_req is not None and bool(ground_req.tables)` (with `mode != "deterministic_only"` gating `resolve_harness`), and populate `engine_version="2.0.0"` and `skip_reason=eff_policy.skip_reason` on document-only runs.
        *   Parse `req.doc_paths` via `ParsingService`, derive mixed-run tabular `global_steward_notes` once from already-parsed `ParsedDocumentIR` / persisted `DocumentMap` (avoiding double-parsing in `discovery_svc.ground_ontology`), run `UnstructuredGroundingEngine` (+ Module 1A when tables are present), and compose persisted `project_glossary` + FIBO in `discovery_svc.fibo_qa(..., project_id=...)`.

##### 3.2 `src/opendv/service/bundles/exporter.py`, `_bundle_validate.py`, & `importer.py` (Modify)

*   **Type / Scope:** `.opendv.zip` bundle portability & `SCEN-07` provenance checks.
*   **Proposed Changes:**
    *   `exporter.py` & `_bundle_validate.py`: Export/validate `rev_kind="project_glossary"` (`ProjectGlossarySpec`) via `project_glossary.json`.
    *   `importer.py`: Retain `provenance="imported_unverified"` on all imported receipts (`importer.py:372`); reuse shared `_receipt_verification.py` helpers (`mypy`-safe by `target_kind`) checking valid pack SHA (`bundled_sha` for FIBO or all historical `spec.active and bool(spec.sha256)` digests when `reference_pack_id == "glossary"`) plus tabular fingerprint or non-absent `doc_maps_by_id` (`PageMapSpec.canonical_text_sha256`, checking both `source_id` and `DocumentMap.doc_id` against absent-binary sources), appending only mismatches or absent-binary doc receipts to `unverified_receipt_ids`.

##### 3.3 `src/opendv/api/routes_workflows.py` (Modify), `cli/_commands_profiles.py` (Create), `cli/{_commands_settings, _commands_grounding, _client_grounding}.py` (Modify), & `tests/cli/` (Modify)

*   **Type / Scope:** Layer-5 CLI & REST contract parity and CLI `--doc` regression updates.
*   **Proposed Changes:**
    *   `routes_workflows.py`: Validate `body.doc_paths` via `enforce_grounding_asset_path(..., default_roots=tuple(dict.fromkeys((svc.raw_workspace_root, svc.workspace_root))))` and forward `doc_paths=resolved_doc_paths` inside `OntologyGroundReq.model_construct(..., doc_paths=resolved_doc_paths)`, letting `ParsingService.parse_document` (`parsing_svc.py:213-218`) enforce `O_NOFOLLOW` and `fstat` `DEFAULT_MAX_SOURCE_BYTES`.
    *   `cli/_commands_profiles.py` & `cli/_commands_settings.py`: Extract `profile_app` from `_commands_settings.py` into `_commands_profiles.py` (`D16`); split `ProjectClearFieldOpt` (`GLOSSARY`) from workspace `ClearFieldOpt`; import `read_workspace_safe_text(..., max_bytes=2_097_152)` directly from `opendv.cli.commands_model` (verified acyclic) and add `--glossary`, `--glossary-label`, and `--clear glossary` on `opendv project settings set`.
    *   `cli/_commands_grounding.py`, `_client_grounding.py`, & `tests/cli/`:
        *   Allow `--doc` standalone (without `--input`, keeping `--project --doc` rejected), update legacy `--doc requires --input` assertions in `tests/cli/` while preserving `--project --doc` rejection, remove the eager Layer-5 `ParsingService` `--doc` block (`lines 167-186`), and forward `doc_paths=list(doc or ())` in `OntologyGroundReq`.
        *   Default `--knowledge-source` to `None` and omit `knowledge_source` from `OntologyGroundReq(...)` kwargs when `None` (so `--glossary` infers `"glossary"` and explicit `--knowledge-source fibo --glossary ...` fails fast).
        *   Branch on `req.project_id is None` in `_client_grounding.py:89` to avoid `.opendv/` creation on doc-only CLI calls, and extend `format_grounding_response` to render grounded document mentions and embedded tables.

##### 3.4 Agent Pack, Generated Contracts, Docs, & Glossary/Delta Test Suite

*   **Type / Scope:** Step-4 skill permissions, Layer-5/UI generated contracts, `REQ-DOC-01` (component documentation sync requirement), and project glossary/delta verification.
*   **Proposed Changes:**
    *   `src/opendv/agents/packs/ontology-first-mate/SKILL.md` (Modify): Add `- ground_documents` to YAML frontmatter `allowed_tools:` and update instructions for mixed-run `staged_candidate` reuse, `SCEN-04` gate discipline, and `AddSynonym` / `SetDescription`.
    *   `schemas/v2/{openapi,cli-spec}.json`, `docs/16-cli-reference.md`, `web/src/api/types.generated.ts` (Regenerate only — no hand-written `web/` UI edits): Run `export_contracts`, `scripts/generate_cli_reference.py`, and `bun run --cwd web codegen` (`tests/architecture/test_schema_sync.py`).
    *   `docs/components/grounding/{README.md, user-guide.md, contributor-guide.md}` & `tests/docs/test_m5_phase1_to_4_doc_sync.py` (Modify): Update Module 1B component documentation per `REQ-DOC-01` and register `docs/designs/unstructured-ontology-grounding-and-step4-unification.md` in `ACTIVE_V2_DOCS`.
    *   `tests/service/test_project_glossary_and_deltas.py` (Create): Verify atomic monotonic `project_glossary` set/clear/re-set, `.opendv.zip` `SCEN-07` provenance (`imported_unverified` retained + active verified receipts excluded from `unverified_receipt_ids` + cleared glossary `sha256=""` never whitelisted), `CompositeKnowledgeSource` per-URI child receipt digests & hard-veto partitioning, `run_id`-scoped mixed-run `staged_candidate` `AP-11` deduplication (including `full_rebuild`), `AddSynonym`/`RemoveSynonym`/`SetDescription`/`RemoveTableBinding`/`RemoveSourceCitation`/`fibo_pack_ops --apply-repin` behavior.

**Phase 3 Checkpoint:** `uv run python -m opendv.cli.export_contracts --check`, `bun run --cwd web typecheck`, `uv run mypy src/opendv/service src/opendv/api src/opendv/cli`, and `uv run pytest tests/architecture/ tests/docs/ tests/cli/ tests/service/test_project_glossary_and_deltas.py -q`.

---

#### Phase 4: All-Harness Step-4 MCP Transport & Full Verification / Benchmark Suite

##### 4.1 `src/opendv/agents/subprocess_runner.py` (Modify), `agents/_sdk_mcp_loop.py` (Create), & `agents/sdk_runner.py` (Modify)

*   **Type / Scope:** Layer-3 Step-4 MCP wiring for `agy --sandbox` and `SdkHarnessRunner` (`claude`, `gemini`).
*   **Proposed Changes:**
    *   `subprocess_runner.py`: Fail closed with `ErrorCode.AGENT_NOT_CONFIGURED` if `request.step == "step4"` and `request.broker_url` is set while `request.role_token is None`; implement `_prepare_agy_workspace_mcp` parameterizing `build_broker_mcp_config_json` for `agy`'s `"serverUrl"` format (`<temp_cwd>/.agents/mcp_config.json`, `<temp_cwd>/.opendv_agy_settings.json` with built-in tool deny list, `--settings`, and omit `--json-schema` whenever `request.broker_url` is set alongside `inline_agy_schema`).
    *   `_sdk_mcp_loop.py` & `sdk_runner.py`:
        *   Add `"ground_documents"` to `_COORD_TOOL_NAMES`, guard `tools` on `request.broker_url is not None` (failing closed with `AGENT_NOT_CONFIGURED` if `role_token is None`), compute `effective_allowed = {t["name"] for t in select_sdk_tools(request)}` (`RoleKind = Literal["coord", "scout", "none"]`), and extract SDK helpers as needed so `sdk_runner.py` stays `< 5,000` tokens.
        *   Connect `ClientSession` via `httpx.AsyncClient(headers=..., follow_redirects=False)` + `streamable_http_client(..., http_client=hc)`, wrap loop execution in `asyncio.timeout(float(request.budget.timeout_seconds))` with built-in `BaseExceptionGroup` unwrapping, and execute non-hold calls before `ask_domain_clarification`.
        *   Handle Claude `emit_structured_output` (with synthetic `tool_result` deferral when combined with broker calls), Gemini schema normalization + terminal extraction, `HoldAck` loop termination (built via `request.output_schema.model_validate(...)`), `ErrorCode.UNCERTIFIED_DRAFT`, `isError`, and `redact_telemetry_text`.

##### 4.2 Benchmark, Parity, & Mixed E2E Tests

*   **Type / Scope:** Held-out accuracy benchmark, cross-harness MCP parity, and mixed-modality Step 4–6 E2E suite.
*   **Proposed Changes:**
    *   `tests/grounding/test_unstructured_benchmark.py` (Create): Held-out real-document benchmark across `>= 3` `.pdf`, `.docx`, and `.md` documents with glossary + FIBO Pack v2 (`mention_precision >= 0.80`, `mention_recall >= 0.70`, `table_header_recall >= 0.80`, `v4_citation_pass_rate == 1.0`, `pii_leak_count == 0`).
    *   `tests/service/test_step4_harness_mcp_parity.py` (Create): Verify `agy --sandbox` `.agents/mcp_config.json` + `--settings` deny list + `mcp_broker.py:411` `404` JSON response (`{"detail": "Unknown MCP broker endpoint."}`) on `GET /.well-known/oauth-protected-resource*`, `SdkHarnessRunner` (`claude`, `gemini`) mocked + in-process `StreamableHTTP` multi-turn tool loop (`ground_documents`, `HoldAck` exit, `ErrorCode.UNCERTIFIED_DRAFT`, Gemini 36-op schema flattening), `coord_search_fibo` composite search, and Step-6 zero-tool isolation.
    *   `tests/e2e/test_mixed_grounding_to_vault_e2e.py` (Create): Run mixed `SQLite + .pdf/.docx/.md + YAML glossary` discovery through Step-5 commit and Step-6 Data Vault synthesis.

**Phase 4 Checkpoint:** `uv run pytest tests/grounding/ tests/service/test_step4_harness_mcp_parity.py tests/service/test_project_glossary_and_deltas.py tests/e2e/test_mixed_grounding_to_vault_e2e.py -q` and `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast`.

---

### Verification Plan

Run all gates inside `open-dv/` before completing implementation:

*   **Module Budget, Architecture & Contract Parity:**
    *   `uv run python -m opendv.cli.export_contracts` then `uv run python -m opendv.cli.export_contracts --check`
    *   `uv run python scripts/generate_cli_reference.py`
    *   `bun run --cwd web codegen`
    *   `bun run --cwd web typecheck`
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast`
    *   `uv run pytest tests/architecture/ tests/docs/ -q` (enforces `D16` `< 5,000` tokens, `V2_LAYER_BANS`, `pylint` duplicate-code threshold `< 8` lines, doc sync, and schema/TS sync)
*   **Static Analysis & Type Checking:**
    *   `uv run ruff check src tests scripts`
    *   `uv run mypy src tests/helpers`
*   **Unit, Grounding Benchmark & Mixed E2E Suites:**
    *   `uv run pytest tests/grounding/ tests/service/test_step4_harness_mcp_parity.py tests/service/test_project_glossary_and_deltas.py tests/e2e/test_mixed_grounding_to_vault_e2e.py -q`
    *   `uv run pytest -q` (full offline suite)
    *   Opt-in live verification (when `agy` is installed): `OPENDV_LIVE_AGY=1 uv run pytest -m live_agy -q`

--------------------------------------------------------------------------------

*Drafted with EGM*
