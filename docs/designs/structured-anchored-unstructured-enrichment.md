# Structured-Anchored Unstructured Enrichment for Ontology & Data Vault 2.0

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-12-09
*   **Component README:** [`docs/components/grounding/README.md`](../components/grounding/README.md) · **User Guide:** [`docs/components/grounding/user-guide.md`](../components/grounding/user-guide.md) · **Contributor Guide:** [`docs/components/grounding/contributor-guide.md`](../components/grounding/contributor-guide.md) · **CLI Reference:** [`docs/16-cli-reference.md`](../16-cli-reference.md)

--------------------------------------------------------------------------------

## Overview

`open-dv` V2 compiles five-zone Data Vault 2.0 (`DV 2.0`) models from a committed domain ontology (`GraphAOntology`). Today, unstructured enterprise documents (`.pdf`, `.docx`, `.md`, `.txt`) are mined bottom-up for standalone concept mentions and embedded table headers (`src/opendv/grounding/unstructured/`), while `@page-range-scout` returns a flat `ScoutDigest` that drops attributes, relationships, enumerations, and business-key rules. In practice, attached policy documents capture few useful concepts, capture zero attributes or relationships, and barely influence Stage 3 Data Vault modeling.

This design reframes unstructured document processing around **structured-anchored enrichment**. Rather than mining prose blindly, the system starts from the profiled structured catalog — tables, columns, data types, primary/foreign key flags, safe non-PII enum sample literals, catalog and sidecar comments, preliminary structured concepts (including `AMBIGUOUS` and `NO_MATCH` columns), explicit structural blind spots (wide tables `>= 10` columns, FK-less or disconnected tables, competing business-key candidates, and coded columns), and compact cross-cluster table stubs. Using that structured anchor, a shared deterministic layer retrieves relevant, PII-safe structural blocks from `ParsedDocumentIR` and verifies every proposed enrichment against raw document text so `GraphAOntology` gains:

1. **Concept and attribute descriptions and `synonyms`** (decoding cryptic physical column and table names such as `c_int_tco2`, `hc_bps`, `f_cik`, and `pb_id`).
2. **Relationships invisible in structured schemas** (missing foreign keys, wide-table entity splits, cardinality, role, and unit-of-work grain).
3. **Canonical business-key authority rules** (`KeyAuthorityPattern` and `key_authority_tier` resolving competing keys such as ISO 6166 `isin` ahead of `cusip`/`ticker` and ISO 17442 `lei_code` ahead of SEC `cik`).
4. **PII flags, governance/temporality clues, and reference code enumerations** (`OntologyEnumeration` lowering to Zone Z0 `ref_*`, PII attributes isolating to `sat_*_pii`).

Stage 3 (`@ship-vault`) then consumes a citation-stripped, cluster-scoped projection of this enriched ontology through `_compact_ont()`, turning unstructured policy knowledge into concrete Data Vault 2.0 Hub splits, Links, Business Keys, `ref_*` tables, and `sat_*_pii` satellites.

### Domain & Lifecycle Map

| Term | Meaning in `open-dv` V2 |
| :--- | :--- |
| **Mode 1 (Stateless CLI)** | Zero-internal-LLM `opendv ontology ...` commands used by external agents (Claude Code, Antigravity, Codex) and offline CI to run deterministic retrieval, Gate `V4` citation verification, and `OntologyDelta` projection. |
| **Mode 2 (Managed Step 4 -> Stage 2)** | Managed project discovery (`opendv ontology construct` / Workbench Stage 2 `Business Concepts`), where `@ontology-first-mate` stages `StagedCandidateSpec` deltas (`QUARANTINED`) for Steward review and commit at Step 5. |
| **Stage 3 (`@ship-vault`)** | Vault Model & Proof stage that compiles committed `GraphAOntology` + structured `SourceProfile`s into `CertifiedVaultIR` (`VaultSchemaIR v2.0`) under deterministic Gates `V1–V6b` and critics `V7`/`V8`. |
| **Gate `V4` (Citation Grounding)** | Deterministic verification that every `DocumentCitationRef` maps to an exact canonical substring `(char_start, char_end, occurrence, content_sha256)` on approved normalized page text with zero raw PII or `<MASKED_PII>` overlap. |
| **Confirmed Flow B (`REQ-35`)** | Reading intact structural `DocumentBlock`s (`heading`, `paragraph`, `list`, `table`) from `ParsedDocumentIR` rather than fixed 800-character sliding chunks. |
| **`SCEN-04` vs. `docs/04`** | `SCEN-04`: existing Module 1B path for standalone doc-only planned concepts (`table_bindings=[]`). `docs/04`: runtime instance-level document ETL (`hub_document`, `lnk_document_entity_mention`, vector satellites) — out of scope here. |

## The Problem

Six concrete limitations in the current codebase prevent unstructured documents from improving structured Data Vault 2.0 modeling:

1. **Bottom-up extraction misses structured blind spots and captures zero attributes or relationships:**
   Layer-2a Module 1B (`src/opendv/grounding/unstructured/extract.py`) only extracts headings, regex definitions, capitalized noun phrases, vocabulary n-grams, and embedded table headers, while `src/opendv/service/_mcp_doc_grounding_tool.py` emits only concept-level deltas (`AddConcept`, `AddSourceCitation`, `AddSynonym`, `AddExternalMapping`). Meanwhile, `@ontology-first-mate` cannot read pages directly (`Hard Rule 1`), and `@page-range-scout` returns `ScoutDigest` (`src/opendv/models/wire_dtos_discovery.py`), whose 6 coarse fields (`candidate_concepts`, `key_columns`, `citations`, `mcp_receipt_ids`, `pii_columns`) drop attributes, descriptions, relationships, cardinalities, key-authority rules, and code enumerations.
2. **Cryptic physical schemas and FK-less tables cannot bridge to prose:**
   Legacy and multi-source feeds routinely contain cryptic names (`c_int_tco2`, `hc_bps`, `f_cik`, `liq_t`), flattened multi-entity wide tables (`sec_master` combining `Security` and `Issuer`), competing unique keys (`isin` vs. `cusip` vs. `ticker`), and zero declared foreign keys. Today, `opendv ontology ground` explicitly forbids combining `--profile` with `--doc` (`src/opendv/cli/_commands_grounding.py:136`), and `ground_documents` accepts no structured cluster context — so documents are never queried using table/column inventories, safe enum literals, or structural blind spots.
3. **Ontology schema, `OntologyDelta` algebra, and Step-4 normalizer block attribute and relationship enrichment:**
   `ConceptAttribute` (`src/opendv/models/ontology.py`) has no `description`, `synonyms`, or `source_citations` fields; `OntologyRelationship` and `OntologyEnumeration` have no `source_citations`. In `src/opendv/models/ontology_deltas.py`, `UpdateAttributeMetadata` cannot patch descriptions, synonyms, or citations; `AddSourceCitation` targets concepts only; `UpdateRelationshipMetadata` is restricted to `HUMAN_ONLY_OPS`; `_step4_op_normalizer.py` actively strips `description`, `synonyms`, and `source_citations` from attributes and relationships; `merge_staged_candidates()` (`_staged_merge.py`) ignores staged ops where `op_type != "AddConcept"`; and splitting an already-bound wide table deadlocks because `RemoveTableBinding` and `RemoveAttribute` are `HUMAN_ONLY_OPS`.
4. **Stage 3 (`@ship-vault`) drops enriched concept metadata while risking citation bloat:**
   `_compact_ont()` (`src/opendv/modeling/_prompt_helpers.py:135-162`) strips `c.description`, `c.key_authority_patterns`, `c.governance_tags`, `c.governance_constraints`, and all `c.attributes` before `@ship-vault` and `V7` run — rendering attribute and key-rule enrichment invisible to Data Vault modeling. At the same time, line 153 dumps `"relationships": _jl(ont.relationships)` verbatim, so adding `source_citations` to `OntologyRelationship` would inject raw verbatim quotes and 64-char SHA-256 hashes into every shard prompt and breach `DEFAULT_CONTEXT_SOFT_CEILING_TOKENS` (`40,000`).
5. **Split citation verifiers leave PII, PDF wrap, and multi-wave lock holes:**
   Stage 2 `_verify_citations()` (`_discovery_ontology.py`) verifies only `concept.source_citations` via `service/citations.py:resolve_citation()`, while Stage 3 `verify_v4_unstructured()` (`verifier/_v4_unstructured.py`) inspects only `CertifiedVaultIR` citations. `resolve_citation()` checks `<MASKED_PII>` placeholders but does not run `find_pii_spans()` to block raw PII inside `verbatim_quote`; PDF line wraps and hyphenation (`\n`, `-\n`) break exact substring lookup; Mode-1 stateless parsing (`grounding_stateless.py`) parses with `redaction="off"` without `approved_scan_pages` gating; `coord_propose_ontology_delta()` skips leak checks on attributes and relationships; and `UpdateAttributeMetadata(is_pii=True)` lacks an `EvolutionLockSpec` check (`_ontology_deltas.py:266-295`), allowing a Wave-2 enrichment to pass Stage 2 and crash Stage 3 Gate `V5`.
6. **Unclear Steward control granularity risks review fatigue or double-gating:**
   Enrichments vary widely in blast radius (adding a column description vs. splitting a wide table or overriding a Tier-1 Business Key). Pausing Step 4 mid-run on every structural proposal double-gates Stewards alongside Step 5 commit, while treating all enrichments identically buries high-risk structural changes among dozens of low-risk prose edits.

## Goals

*   **Structured-Anchored PII-Safe Block Retrieval:** Retrieve intact `ParsedDocumentIR` structural blocks (`REQ-35`) keyed by full per-cluster structured inventories (tables, columns, types, PK/FK flags, safe non-PII low-cardinality enum literals, catalog/sidecar comments, preliminary concepts, structural blind spots, and compact cross-cluster table stubs), parsing and indexing each document once per run/CLI invocation.
*   **Clean Symmetric Ontology Cutover & 36-Op Delta Parity:** Add `description`, `synonyms`, and `source_citations` to `ConceptAttribute` and `source_citations` to `OntologyRelationship` and `OntologyEnumeration` (standardizing on `synonyms` and regenerating all 8 pinned starter packs plus `schemas/v2/` contracts via `export_contracts`). Extend existing `OntologyDelta` ops (`UpdateAttributeMetadata`, `AddSourceCitation`, additive relationship metadata) while keeping the closed `36`-op count, fixing `_step4_op_normalizer.py`, `_staged_merge.py`, and `_mcp_tools.py` leak checks, and solving wide-table splits via pre-projection enrichment ordering without weakening `HUMAN_ONLY_OPS`.
*   **Unified Layer-2 Gate `V4` Citation & Privacy Verification:** Consolidate span verification into one pure Layer-2 verifier shared by Mode-1 CLI, Stage 2 commit, and Stage 3 Gate `V4` across concepts, attributes, relationships, and enumerations. Resolve `(doc_id, page_number, block_id, verbatim_quote)` to exact canonical raw `(char_start, char_end, occurrence, content_sha256)` with PDF newline/hyphen snap-back, `find_pii_spans()` overlap rejection, `approved_scan_pages` gating in both Mode 1 and Mode 2, `<untrusted_document_evidence>` prompt fencing, and zero `metadata_only_binary_absent` bypass for new claims.
*   **Multi-Wave Lock Safety & Fail-Closed Privacy:** Enforce `EvolutionLockSpec` on `UpdateAttributeMetadata(is_pii=True)` (downgrading Wave N+1 lock collisions into Steward advisories / `sal_*` crosswalk proposals instead of crashing batches or Gate `V5`) and hard-block agent `is_pii=False` downgrades in all modes.
*   **Reuse Existing Surfaces with Per-Run Steward Control:** Lift the `--profile` + `--doc` ban in `opendv ontology ground` (paired with `opendv ontology project` for Mode-1 zero-LLM verification/projection, keeping `84` CLI subcommands), extend `ground_documents(cluster_id/table_ids)` for Mode 2 (`@page-range-scout` reserved for scanned OCR), and add per-run `--steward-control=structural|all|off` (default `structural`, single-pass Step-5 risk-tiered staging) on `OntologyConstructReq`, `opendv ontology construct`, and Mode-1 verify.
*   **Actionable, Citation-Stripped Stage-3 Handoff & Telemetry:** Update `_compact_ont()` to strip `source_citations` and `external_mappings`, project truncated concept descriptions, `key_authority_patterns`, governance metadata, and modeling-significant attributes scoped to `cluster_tables` + 1-hop neighbors when sharded, and emit retrieval/verification audit counters in Mode-1 JSON and Mode-2 `RunStreamEvent` / `TOOL_RESULT` payloads.
*   **Quantitative Benchmark & Architecture Verification:** Deliver an intentionally cryptic, FK-less 4-table Asset Management fixture under `tests/fixtures/` paired with existing `data/public_am/` documents proving deterministic blind-spot retrieval recall@K `>= 0.85`, `100%` Gate `V4` citation pass rate, `0` PII/placeholder leaks, A/B Stage-3 modeling improvement (Tier-1 BK selection, wide-table split, hidden Links, `sat_*_pii`, `ref_*` enums), `SCEN-04` and Wave-1 -> Wave-2 lock non-regression, 5-layer DAG compliance (`REQ-CORE-01`), and `< 5,000` `cl100k_base` tokens per module (`D16`).

## Non-Goals

*   **Greenfield Document-Only Ontology / Glossary Bootstrapping:** Out of scope as a separate feature. Existing Module 1B `SCEN-04` doc-only extraction remains intact when no structured tables are attached (`tables=[]`), but this design does not optimize unanchored doc-only concept invention.
*   **Runtime Instance-Level Document ETL (`docs/04`):** `hub_document`, `hub_document_chunk`, `lnk_document_entity_mention`, vector satellites (`sat_doc_chunk_vec_<model>`), and `Tier-U1/U2/U3` runtime row-level entity resolution are out of scope.
*   **Internal LLM Calls in Mode-1 Stateless CLI:** Mode-1 `opendv ontology ...` remains strictly zero-internal-LLM; semantic synthesis is performed by external agents (Mode 1) or Step-4 managed agents (Mode 2).
*   **Global Settings / Workbench Settings UI for `--steward-control`:** Persisting `--steward-control` in `WorkspaceSettings`, `ProjectSettingsSnapshot`, `.opendv.zip` settings snapshots, or custom React Settings forms is deferred from V1 (per-run request/CLI flag only; `web/src/api/types.generated.ts` is regenerated for OpenAPI sync).
*   **Backwards-Compatibility Shims for Pre-Cutover Digests:** Custom empty-field JCS serializers or dual-version digest fallback shims for pre-cutover starter packs and `.opendv.zip` bundles are explicitly out of scope; contracts and starter packs cut over cleanly via `export_contracts`.
*   **Contract Surface Expansion:** No new `ErrorCode` entries beyond the closed `36`-code catalog (`schemas/v2/error-codes.json`), no new `ArtifactKind` entries, no new `RunEventType` entries beyond the closed `12`-value `Literal`, no new `ScoutDigest` fields, and no new `OntologyDelta` op classes beyond `36`.
*   **RDF Turtle Export Expansion (`turtle_writer.py`):** Serializing new attribute, relationship, and enumeration descriptions, `synonyms`, and `source_citations` into RDF/Turtle output (`src/opendv/service/turtle_writer.py`) is deferred from V1.

## Open Questions

None. All ideation decisions were resolved and locked in `.dev/docs/concepts_brief.md`.

## Critical User Journeys (CUJs)

### CUJ 1: Mode-2 Structured-Anchored Enrichment with Wide-Table Split, Hidden Links & Single-Pass Steward Review

*   **Given**: A project contains 4 intentionally cryptic, FK-less Asset Management tables (`sec_master`, `pos_holdings`, `proxy_votes`, `otc_coll_sched`) alongside approved policy documents (`am_custody_and_voting_guide.pdf`, `am_stewardship_domain_notes.md`), using default `--steward-control=structural`.
*   **When**: The user runs Stage 2 (Step 4) discovery (`opendv ontology construct` or Workbench Stage 2). Each document is parsed and block-indexed once. Before final Phase-B structured binding projection, `@ontology-first-mate` calls `ground_documents(cluster_id=..., table_ids=...)` (`<= 64 KiB`), receiving PII-safe `<untrusted_document_evidence>` structural blocks ranked by the cluster's full inventory, safe enum literals (`CLIMATE_TRANSITION`, `AI_GOVERNANCE`, `FOR`, `AGAINST`, `ABSTAIN`, `HARD_BREACH`, `DIALOGUE`), blind spots, and cross-cluster table stubs. The coordinator proposes additive `OntologyDelta`s citing `(doc_id, page_number, block_id, verbatim_quote)`. The server deterministically snaps each quote to canonical normalized spans via the unified Layer-2 Gate `V4` verifier and tags deltas by server-side risk tier (`LOW_DESCRIPTIVE` vs. `HIGH_STRUCTURAL`).
*   **Then**: Stage 2 (Step 4) completes in one pass without mid-run double-gating. At Step 5 review, low-risk verified descriptions (`c_int_tco2`, `hc_bps`, `f_cik`, `pb_id`), `synonyms`, and citations are eligible for one-click bulk approval, while high-risk structural enrichments (`sec_master` split into `Security` + `Issuer` + `issued_by`, Tier-1 BK `isin_cd`/`iss_lei` authority rules, hidden links `proxy_votes -> Issuer` and `otc_coll_sched -> Security`, `off_contact` `is_pii=True`, and `prop_cat`/`v_cast`/`esc_t`/`bch_sev` enumerations) require explicit per-item Steward sign-off before committing `GraphAOntology`.

### CUJ 2: Mode-1 Stateless Deterministic Retrieval & Verification by an External Agent (Zero Internal LLM)

*   **Given**: An external coding/data agent (Claude Code, Antigravity, or Codex) has a structured `ProfileBundle` (`profile.json`) and one or more local policy documents (`guide.pdf`, `notes.md`), with no `.opendv/` SQLite database and no internal LLM configured.
*   **When**: The external agent runs `opendv ontology ground --profile profile.json --doc guide.pdf --doc notes.md --json` to obtain deterministic, PII-safe structured-anchored enrichment packets (including blind-spot manifests, retrieved `block_id`s, and audit drop counters). The external agent inspects those packets, produces a typed enrichment delta batch citing `(doc_id, page_number, block_id, verbatim_quote)` (even with PDF line breaks collapsed to spaces), and passes it to `opendv ontology project --profile profile.json --doc guide.pdf --doc notes.md --enrichment-deltas deltas.json --steward-control structural --json`.
*   **Then**: `opendv` executes with zero internal LLM calls, enforces `approved_scan_pages` gating identically to Mode 2, snaps wrapped PDF quotes to canonical raw `(char_start, char_end, occurrence, content_sha256)`, rejects any raw PII or `<MASKED_PII>` overlap, returns per-claim diagnostics on unresolved quotes without aborting valid claims, splits verified output cleanly into `auto_staged_deltas` (`LOW_DESCRIPTIVE`) vs. `steward_review_deltas` (`HIGH_STRUCTURAL`), and emits a valid projected `GraphAOntology` plus audit counters.

### CUJ 3: Stage 3 (`@ship-vault`) Modeling Improvement via Citation-Stripped, Cluster-Scoped `_compact_ont()`

*   **Given**: The enriched `GraphAOntology` from CUJ 1 or CUJ 2 is committed with concept/attribute descriptions, `synonyms`, `KeyAuthorityPattern`s, hidden `OntologyRelationship`s, `is_pii=True` flags, `OntologyEnumeration`s, and Gate-`V4`-verified `source_citations` across all four node types.
*   **When**: Stage 3 (`opendv vault build` / `@ship-vault` + `V7` critic) builds prompts for sharded table clusters using `_compact_ont()`.
*   **Then**: `_compact_ont()` strips all `source_citations` and `external_mappings`, scopes concepts and relationships to active `cluster_tables` + 1-hop neighbors, and projects truncated descriptions, `key_authority_patterns`, governance metadata, and modeling-significant attributes (`is_business_key`, `is_pii`, `pii_category`, `enum_uri`, decoded cryptic attributes) within `DEFAULT_CONTEXT_SOFT_CEILING_TOKENS` (`40,000`). Compared against an unenriched baseline on the same 4 tables, Stage 3 selects `isin_cd` / `iss_lei` as canonical Hub BKs, splits `sec_master` into `hub_security` + `hub_issuer` + `lnk_security_issuer`, models `lnk_*` for hidden relationships, isolates `off_contact` into `sat_proxy_ballot_pii`, and lowers `prop_cat` / `v_cast` / `esc_t` / `bch_sev` into Zone Z0 `ref_*` tables.

### CUJ 4: Multi-Wave Evolution Locks, Fail-Closed Privacy & Strict Steward Control

*   **Given**: Wave 1 is sealed with an active `EvolutionLockSpec` locking `hub_issuer` on `cik` and `sat_proxy_ballot` `hash_diff` columns, and a Wave-2 run attaches a policy document recommending `lei_code` as primary BK and marking a locked Wave-1 column as PII, plus an unapproved scanned PDF page.
*   **When**: Discovery runs under `--steward-control=structural` (and again under `--steward-control=all`), and an agent also attempts to propose `UpdateAttributeMetadata(is_pii=False)` on an existing PII column or cite an unapproved scanned page.
*   **Then**: Unapproved scanned pages are excluded in both Mode 1 and Mode 2 (`pages_skipped_unapproved_scan > 0`); `UpdateAttributeMetadata(is_pii=False)` is hard-blocked (`ONT_EVO_CONTRACT_VIOLATION`) in all modes (`off`, `structural`, `all`); lock-conflicting BK overrides and Wave-1 `is_pii=True` mutations downgrade to Steward advisories / `sal_*` crosswalk proposals instead of aborting unlocked enrichments or crashing Stage 3 Gate `V5`; and under `--steward-control=all`, `HIGH_STRUCTURAL` enrichments pause mid-run (`HOLD_CHECKPOINTED`) before Step 4 continues.

### CUJ 5: Architectural Invariants, `SCEN-04` Non-Regression & Contract Parity

*   **Given**: New retrieval, anchor-query, and citation-verification logic is split into dedicated Layer-1/Layer-2a/Layer-4 sibling modules.
*   **When**: Architecture tests (`tests/architecture/`), contract checks (`export_contracts --check`, `check_error_codes.py --check-ast`), static checks (`ruff`, `mypy`, `semgrep`), doc-sync tests (`tests/docs/`), doc-only `SCEN-04` tests, and the cryptic 4-table benchmark suite execute.
*   **Then**: Every active module stays strictly under `5,000` `cl100k_base` tokens (`D16`), `V2_LAYER_BANS` passes (`grounding/unstructured/` imports zero `parsing`/`sources`/`grounding.structured`/`providers`), CLI subcommands remain `84`, `OntologyDelta` ops remain `36`, `ErrorCode`s remain `36`, regenerated `schemas/v2/` and `web/src/api/types.generated.ts` match cleanly, doc-only `SCEN-04` runs behave unchanged when `tables=[]`, and all benchmark acceptance thresholds pass.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

The architecture reuses `open-dv`'s strict downward 5-layer DAG (`L5 -> L4 -> L3 -> L2 -> L1`, verified statically by `tests/architecture/test_import_contracts.py`) and builds a single deterministic **Retrieve -> Propose -> Verify -> Project** rail shared by Mode-1 external agents and Mode-2 Step-4 agents. New models, anchor-query builders, block retrieval, and citation verification live in dedicated sibling modules so every active module remains strictly below the `5,000` `cl100k_base` token ceiling (`D16`).

```mermaid
flowchart TD
    subgraph L5["Layer 5: CLI & HTTP Surfaces"]
        CLI["cli/_commands_grounding.py (ground --profile --doc, project --enrichment-deltas) & commands_workflows.py (--steward-control)"]
        API["api/routes_workflows.py (OntologyConstructReq.steward_control)"]
    end

    subgraph L4["Layer 4: Service, Broker, Staging & Orchestration"]
        ENR["service/workflows/_doc_enrichment.py (block index cache, risk classifier, lock downgrade)"]
        MCP["service/_mcp_doc_grounding_tool.py (extended ground_documents with cluster_id/table_ids)"]
        STAT["service/workflows/ontology_stateless.py (Mode-1 anchored retrieval & verify/project)"]
        PHB["service/workflows/_discovery_run_phases.py (Phase-B index build & post_pin_digest)"]
        DELT["service/workflows/{_ontology_deltas, _discovery_ontology, _staged_merge, _step4_op_normalizer}.py"]
        CIT["service/citations.py (thin delegate to Layer-2 verifier)"]
    end

    subgraph L3["Layer 3: Modeling Prompt Handoff & Agent Pack"]
        MODP["modeling/{_prompt_helpers.py (_compact_ont), prompts.py}"]
        PACK["agents/packs/ontology-first-mate/SKILL.md"]
    end

    subgraph L2B["Layer 2b: Parsing & Sources"]
        PARS["parsing/ (ParsedDocumentIR blocks, once per run)"]
        SRCS["sources/clustering.py (cluster_tables)"]
    end

    subgraph L2A["Layer 2a: Grounding (Pure over Layer-1 DTOs)"]
        ANCH["grounding/unstructured/_anchors.py (4-signal query & blind-spot synthesis)"]
        RETR["grounding/unstructured/_retriever.py (multi-channel block index & PII egress filter)"]
        KERN["grounding/kernel/{lexical.py, pii_core.py}"]
    end

    subgraph L2V["Layer 2: Unified Citation Verifier"]
        VER["verifier/_citation_verify.py (block-scoped snap-back + find_pii_spans + OCR gate)"]
        V4["verifier/_v4_unstructured.py (VaultIR + GraphAOntology V4 check)"]
    end

    subgraph L1["Layer 1: StrictModel DTOs & PII Primitives"]
        M1["models/{ontology.py, ontology_deltas.py, enrichment.py, project.py, grounding.py, wire_dtos_discovery.py, wire_dtos_visibility.py, _pii_spans.py}"]
    end

    CLI --> STAT & ENR & M1
    API --> ENR & PHB & M1
    ENR --> ANCH & RETR & VER & PARS & SRCS & DELT & M1
    MCP --> ENR & RETR & M1
    STAT --> ENR & ANCH & RETR & VER & PARS & DELT & M1
    PHB --> ENR & MCP & DELT & M1
    DELT --> VER & M1
    CIT --> VER & M1
    V4 --> VER & M1
    MODP --> M1
    ANCH --> KERN & M1
    RETR --> ANCH & KERN & M1
    VER --> M1
    PARS --> M1
    SRCS --> M1
```

### 1. Clean Symmetric Layer-1 Schema Cutover & 36-Op `OntologyDelta` Algebra

*   **`GraphAOntology` Symmetric Provenance Cutover (`src/opendv/models/ontology.py`):**
    *   `ConceptAttribute`: add `description: str = ""`, `synonyms: list[str] = Field(default_factory=list)`, and `source_citations: list[DocumentCitationRef] = Field(default_factory=list)`.
    *   `OntologyRelationship`: add `source_citations: list[DocumentCitationRef] = Field(default_factory=list)`.
    *   `OntologyEnumeration`: add `source_citations: list[DocumentCitationRef] = Field(default_factory=list)`.
    *   Standardize on `synonyms` across DTOs, CLI flags, and documentation (avoid mixing "aliases" and "synonyms").
    *   Because backwards compatibility is not required, serialize all new fields directly via standard Pydantic `model_dump(mode="json")` (zero custom empty-field JCS serializers) and regenerate all contracts cleanly in three ordered steps: (1) run `uv run python -m opendv.cli.export_contracts` to regenerate `schemas/v2/{openapi,cli-spec,error-codes,vault-schema-ir-v2.schema,project-bundle-v2.schema}.json`, (2) recompute all 8 pinned Asset Management starter-pack digests in `schemas/v2/baseline-digests.json` `starter_packs.*.sha256` via `opendv.sources.starter_packs.compute_starter_pack_sha256`, and (3) run `uv run python scripts/generate_cli_reference.py` to regenerate `docs/16-cli-reference.md`.
*   **Dedicated Layer-1 Enrichment DTO Module (`src/opendv/models/enrichment.py`):**
    Placed in its own module (not re-exported from 801-line `src/opendv/models/__init__.py` to preserve `D16` headroom):
    *   `StewardControlLevel = Literal["structural", "all", "off"]`
    *   `EnrichmentRiskTier = Literal["LOW_DESCRIPTIVE", "HIGH_STRUCTURAL"]`
    *   `BlindSpotKind = Literal["wide_table", "fk_less_table", "competing_bks", "coded_column", "cryptic_unmapped"]`
    *   `BlindSpotSignal`: `kind: BlindSpotKind`, `table_id: str`, `col_names: list[str]`, `hint_terms: list[str]`.
    *   `CrossClusterTableStub`: `table_id: str`, `table_name: str`, `pk_cols: list[str]`, `concept_names: list[str]`.
    *   `ClusterAnchorInventory`: `cluster_id: str`, `tables: list[TableProfile]`, `descriptions_by_table: dict[str, dict[str, str]]`, `preliminary_concepts: list[str]`, `blind_spots: list[BlindSpotSignal]`, `cross_cluster_stubs: list[CrossClusterTableStub]`, `safe_enum_literals: dict[str, list[str]]`.
    *   `RetrievedDocumentBlock`: `doc_id: str`, `filename: str`, `page_number: int`, `block_id: str`, `block_kind: str`, `heading_path: list[str]`, `text_sanitized: str`, `matched_anchors: list[str]`, `score: float`, `raw_char_start: int | None`, `raw_char_end: int | None`, `page_content_sha256: str`.
    *   `EnrichmentRetrievalMetrics`: `docs_indexed: int`, `blocks_scanned: int`, `blocks_returned: int`, `blocks_dropped_pii: int`, `pages_skipped_unapproved_scan: int`.
    *   `StructuredEnrichmentPacket`: `cluster_id: str`, `blind_spots: list[BlindSpotSignal]`, `blocks: list[RetrievedDocumentBlock]`, `metrics: EnrichmentRetrievalMetrics`.
    *   `EnrichmentCitationProposal`: `doc_id: str`, `page_number: int`, `block_id: str | None = None`, `verbatim_quote: str`, `occurrence: int | None = None`.
    *   `EnrichmentProposedOp`: `op: OntologyDelta`, `citation_proposals: list[EnrichmentCitationProposal] = Field(default_factory=list)`.
    *   `EnrichmentDeltaBatch`: `ops: list[EnrichmentProposedOp]`.
    *   `RejectedEnrichmentClaim`: `op_index: int`, `op_type: str`, `target_pointer: str`, `error_code: str`, `message: str`, `fix_hint: str`.
    *   `EnrichmentVerificationMetrics`: `citations_verified: int`, `citations_rejected_v4: int`, `deltas_low_descriptive: int`, `deltas_high_structural: int`, `deltas_lock_downgraded: int`, `deltas_rejected: int`.
    *   `EnrichmentProjectionResult`: `auto_staged_deltas: list[OntologyDelta]`, `steward_review_deltas: list[OntologyDelta]`, `lock_advisories: list[str]`, `rejected_claims: list[RejectedEnrichmentClaim]`, `metrics: EnrichmentVerificationMetrics`.
*   **`StagedCandidateSpec` Risk & Origin Metadata (`src/opendv/models/project.py`):**
    Add two defaulted fields without adding a new `ArtifactKind`: `risk_tier: EnrichmentRiskTier = "LOW_DESCRIPTIVE"` and `origin: Literal["agent_delta", "grounded_projection", "doc_enrichment"] = "agent_delta"`.
*   **Preserving the Closed 36-Op `OntologyDelta` Catalog (`src/opendv/models/ontology_deltas.py`, `_ontology_deltas.py`, `_ontology_human_ops.py`):**
    *   `UpdateAttributeMetadata`: add `description: str | None = None`, `synonyms_add: list[str] = Field(default_factory=list)`, `source_citations_add: list[DocumentCitationRef] = Field(default_factory=list)`. Overwrite guard: `actor="agent"` sets `description` only when current `attr.description` is blank or auto-generated; `synonyms_add` and `source_citations_add` append and deduplicate without deleting existing entries.
    *   `AddSourceCitation` & `RemoveSourceCitation`: make `concept_uri: str | None = None` and add optional `attribute_name: str | None = None`, `relationship_uri: str | None = None`, `enum_uri: str | None = None` on **both** ops, guarded by a `@model_validator(mode="after")` permitting only one target shape: `(concept_uri)`, `(concept_uri, attribute_name)`, `(relationship_uri)`, or `(enum_uri)`.
    *   `UpdateRelationshipMetadata` Conditional Agent Routing: add `description: str | None = None`, `grain_semantics: str | None = None`, `source_citations_add: list[DocumentCitationRef] = Field(default_factory=list)`. Keep `AGENT_ADDITIVE_OPS` (`16`) and `HUMAN_ONLY_OPS` (`19`) intact and add `AGENT_CONDITIONAL_ADDITIVE_OPS: frozenset[str] = frozenset({"UpdateRelationshipMetadata"})` plus `is_agent_op_permitted(op_type: str) -> bool`. Update all four agent guard sites (`_step4_op_normalizer.py`, `_mcp_tools.py`, `_ontology_deltas.py`, `_discovery_run_phases.py`) to check `is_agent_op_permitted()`. Inside `_ontology_human_ops.py`, restrict `actor="agent"` on `UpdateRelationshipMetadata` to unlocked relationships only (rejecting `locked_links` collisions or non-blank overwrites with `ONT_EVO_CONTRACT_VIOLATION`) and to additive fields: `description` when blank/auto-generated, `grain_semantics` when blank, unset `standard_property_uri`/`role_uri`/`played_by_uri`, and `source_citations_add`.
    *   `SetDescription`: extend `is_auto_generated_description()` (`_ontology_grounding.py`) to include both `"Document concept extracted from "` and `"Document table concept extracted from "` placeholder prefixes.
    *   **Pipeline Hygiene Fixes:** Update `_step4_op_normalizer.py` flat `AddAttribute` (`("description", "synonyms", "source_citations")`), flat `AddRelationship` (`"source_citations"` in `rel_fields`), `_ALLOWED_ATTR_KEYS`, and `_normalize_relationship_dict()`; update `merge_staged_candidates()` (`_staged_merge.py`) to use deterministic 3-pass replay order and tolerate missing targets on read-only overlay merges (`empty_ont`); extend `_check_quote_no_leaks()` (`_mcp_tool_helpers.py`) to attribute, relationship, and enumeration fields; update candidate URI/name extraction in `_mcp_tools.py` and `_mcp_receipt_helpers.py` for non-concept citations (`concept_uri is None` -> derive from `relationship_uri` / `enum_uri`); extend `reconcile_yaml_ontology()` and `RemoveSourceCitation` receipt checks symmetrically.

### 2. Layer-2a Structured-Anchored Multi-Signal Block Retriever (`src/opendv/grounding/unstructured/`)

```mermaid
flowchart LR
    SP["ClusterAnchorInventory (tables, safe enums, blind spots, cross-cluster stubs)"] --> Q["1. _anchors.py (4-signal query synthesis)"]
    IR["ParsedDocumentIR (cached once/run, scan-gated)"] --> IDX["2. _retriever.py (3-channel block index: BM25 + identifiers/acronyms + code literals)"]
    Q --> MATCH["3. Score & expand enclosing heading/table blocks"]
    IDX --> MATCH
    MATCH --> PII["4. find_pii_spans + sanitize_untrusted_text + drop/redact metrics"]
    PII --> PKT["5. StructuredEnrichmentPacket (<= 48 KiB inside <= 64 KiB MCP envelope)"]
```

*   **Single-Pass Cached `DocumentBlockIndex`:** Built once per Step-4 run or Mode-1 CLI call (cached in Layer 4 keyed by `(doc_id, binary_sha256, tuple(sorted(approved_scan_pages)))`) directly over intact `ParsedDocumentIR.blocks` (`REQ-35`, zero fixed 800-char chunk queues). Any page with `page.needs_ocr and page.page_number not in approved_scan_pages` is skipped up front (`pages_skipped_unapproved_scan += 1`).
*   **Three Pre-Indexed Document Channels (Zero LLM, Zero External Dependencies):**
    1. *Lexical BM25 channel:* Reuses `LexicalIndex` (`grounding/kernel/lexical.py`) over `heading_path + block.text + table_headers`.
    2. *Identifier & Acronym channel:* Normalized snake_case/camelCase/ALL_CAPS tokens, parenthetical definition patterns (`"Carbon Intensity (c_int_tco2)"`), and embedded table header tokens.
    3. *Code-Literal channel:* Exact normalized enum/code tokens extracted from embedded tables and bulleted code definitions (`HARD_BREACH`, `CLIMATE_TRANSITION`, `AI_GOVERNANCE`, `FOR`, `AGAINST`, `ABSTAIN`, `DIALOGUE`, `BOARD_LETTER`).
*   **Four-Signal Structured Query Synthesis (`_anchors.py`):**
    1. *Physical identifiers + compact DDL expansion:* Table/column tokens minus schema stopwords (`id`, `cd`, `dt`, `flg`, `num`, `ts`) plus deterministic suffix expansions (`_bps` -> `basis points`, `_tco2` -> `carbon intensity`, `_cik` -> `CIK`, `_lei` -> `LEI`, `_isin` -> `ISIN`, `_cusip` -> `CUSIP`, `_nav` -> `NAV`).
    2. *Safe non-PII enum literals:* Restricted strictly to columns satisfying `shape_stats.looks_like_enum=True`, `shape_stats.pii_suppressed=False`, `not col.pii_tags`, length `2..24`, regex `^[A-Za-z0-9_\-./]+$`, and `find_pii_spans(val) == []`.
    3. *Semantic & cross-cluster anchors:* Preliminary structured concepts, FIBO/glossary labels and synonyms, DF-cleaned catalog/sidecar comments, and compact `CrossClusterTableStub`s so FK-less tables assigned to separate clusters still surface cross-cluster relationship sentences.
    4. *Blind-spot trigger lexicons:* Wide tables (`len(cols) >= 10`) boost entity-definition/split headings; competing unique non-surrogate key candidates (`>= 2`) inject `canonical`, `primary`, `identifier`, `authority`, `hierarchy`; FK-less tables (`0` declared FKs and `0` high-confidence containment overlaps) inject cross-cluster entity names; coded columns boost enum-table blocks.
*   **Enclosing-Block Expansion & PII-Safe Egress (`_retriever.py`):** When sibling columns or enum literals hit a block, include its enclosing heading and adjacent table/list block within hard caps (`max_blocks_per_cluster = 8`, `max_chars_per_block = 1_200`, run-wide dedup by `(doc_id, page_number, block_id)`). Every block passes `find_pii_spans(..., include_redacted_leaks=True)`: blocks whose matched core overlaps PII are dropped (`blocks_dropped_pii += 1`), peripheral PII spans are boundary-shrunk or masked on egress, untrusted bidi/control/delimiter-spoof characters are scrubbed via `pii_core.sanitize_untrusted_text()`, and prompt egress fences every block in `<untrusted_document_evidence doc_id="..." page="..." block_id="...">`.

### 3. Unified Layer-2 Gate `V4` Citation Verifier (`src/opendv/verifier/_citation_verify.py`)

A single pure Layer-2 module (`opendv.verifier._citation_verify`, importing only `opendv.models.*`) replaces duplicated span-matching logic and serves all four verification choke points: `service/citations.py:resolve_citation()` (thin delegate), Stage 2 `_discovery_ontology.py:_verify_citations()` (concepts, attributes, relationships, enumerations), Mode-1 `ontology_stateless.py` + Mode-2 `coord_propose_ontology_delta()` staging, and Stage 3 `verifier/_v4_unstructured.py:verify_v4_unstructured()` (`CertifiedVaultIR` + `ctx.ontology`).

1. **Pre-checks:** Reject blank quotes (`SYNTAX_INVALID_ARGUMENT`), reject `<MASKED_PII>` / `[REDACTED_*]` placeholders (`ensure_no_redacted_placeholder` -> `REDACTED_PLACEHOLDER_LEAK`), and reject unapproved scanned pages (`UNREDACTED_SCAN_BLOCKED`) identically in Mode 1 and Mode 2. For new claim verification (`allow_absent_binary=False`), forbid `metadata_only_binary_absent` bypass.
2. **Block-Scoped Canonical Snap-Back:** Normalize raw page text (`normalize_page_text`) and compute `page_sha`. When `block_id` and `parsed_ir` are supplied, look up the matching `PageSpan` for `req.page_number` inside `block.spans`; if `span.char_start is not None and span.char_end is not None`, search `norm_page[span.char_start:span.char_end]` first, otherwise fall back to `norm_page` directly (requiring `len(quote) >= 12` unless exact heading/table-cell match `>= 4` chars to prevent short-token collisions). Attempt exact `haystack.find()` first; if not found and `req.allow_newline_snap=True` (passed `True` by Mode-1/Mode-2 enrichment claim verification and `workflows/discovery_svc.py` when `block_id` is set), run a deterministic **newline/hyphen-folded index map** (folding `-\n` and `[ \t]*\n[ \t]*` to a single space while tracking exact raw character offsets) and **snap back** `(char_start, char_end)` and `verbatim_quote = norm_page[char_start:char_end]` to the canonical `norm_page[char_start:char_end]` slice. Compute exact 1-based `occurrence` across `norm_page`, enforcing `allow_absent_binary=False` on new claims and `allow_absent_binary=meta_only` (`_discovery_ontology.py`) / `ctx.metadata_only_binary_absent` (`_v4_unstructured.py`) during committed bundle re-verification.
3. **Raw PII Overlap Rejection:** Run `find_pii_spans(norm_page, include_redacted_leaks=True)` and fail closed with `REDACTED_PLACEHOLDER_LEAK` if `[char_start, char_end)` intersects any detected PII span. Unit tests explicitly verify that 12-char ISINs, 20-char LEIs, 9-char CUSIPs, and SEC CIKs in policy prose do not trigger false-positive PII/secret detections.
4. **Partial-Failure Policy:** Any `REDACTED_PLACEHOLDER_LEAK` or illegal agent `is_pii=False` fails closed immediately; a single `CITATION_SPAN_UNRESOLVED` on one claim quarantines/reports that claim with an actionable per-field fix hint without discarding valid verified enrichments in the same batch.

### 4. Mode-1 CLI, Mode-2 Step-4 Integration, Wide-Table Splits & `--steward-control`

*   **Mode 1 Stateless CLI (Zero Internal LLM, `84` Subcommands Preserved):**
    *   Lift the `--profile` + `--doc` ban in `src/opendv/cli/_commands_grounding.py:_validate_ground_flags()`. Add repeatable `--approved-scan-pages <doc_id_or_filename>:<p1,p2>` (parsed into `dict[str, list[int]]`) to both `OntologyGroundReq` and `HttpOntologyGroundReq` (forwarded in `routes_workflows.py`). Content-address stateless doc IDs via shared `stateless_doc_id(blob)` (`f"doc-{blob.binary_sha256[:12]}"`) so `doc_id` stays stable between `ground` and `project`.
    *   `opendv ontology ground --profile <p> --doc <d> [--approved-scan-pages ...] --json` parses documents once with `approved_scan_pages` gating, builds `ClusterAnchorInventory` + `StructuredEnrichmentPacket` per cluster, and returns `GroundingResponse` with additive `enrichment_packets` and `enrichment_metrics`. Standalone `--input --doc` (`grounding_stateless.py`) stays on Module 1B bottom-up grounding with `approved_scan_pages` gating added; `--doc` without `--profile` runs `SCEN-04` unchanged; project-backed `opendv ontology ground --project` (`_discovery_ground_ops.py`) stays unchanged in V1.
    *   `opendv ontology project` (`src/opendv/cli/_commands_glossary_cli.py`) makes `--grounding: Path | None = None` optional (requiring at least one of `--grounding` or `--enrichment-deltas`, and requiring `--doc` when `--enrichment-deltas` (`EnrichmentDeltaBatch`) is supplied). `project_stateless(response: GroundingResponse | None = None, profile_bundle: ProfileBundle | None = None, ...)` raises `OpenDVError(SYNTAX_INVALID_ARGUMENT)` when `profile_bundle is None`, falls back to `--existing-ontology` or a genesis `GraphAOntology` when `response` is `None`, and keeps its 2-tuple `(GraphAOntology, GroundingProjectionResult)` return type by adding `enrichment_projection: EnrichmentProjectionResult | None = None` to `GroundingProjectionResult` (`src/opendv/service/workflows/_grounding_projection.py`). It verifies every enrichment citation via `_citation_verify.py`, applies server-side risk classification and `EvolutionLockSpec` checks, materializes `auto_staged_deltas` into the returned `ontology` / `--out` YAML (applying both buckets when `--steward-control=off`), and emits `enrichment_projection` (`auto_staged_deltas`, `steward_review_deltas`, `lock_advisories`, `rejected_claims`, `metrics`) alongside existing CLI keys in `--json` output.
*   **Mode 2 Managed Stage 2 (Step 4) Integration & Wide-Table Split Ordering:**
    *   Extend `coord_ground_documents` (`src/opendv/service/_mcp_doc_grounding_tool.py`) with optional `cluster_id: str | None = None` and `table_ids: list[str] | None = None`. When either is supplied and structured profiles exist, serve bounded `StructuredEnrichmentPacket`s from cached `ctx.doc_block_index` alongside `enrichment_metrics`, omit bottom-up `mentions`/`embedded_tables`, and apply a deterministic pre-cascade byte trimmer capping `enrichment_packets` at `<= 48 KiB` (dropping lowest-scored blocks first, then clipping `text_sanitized` to `600` chars) before `check_payload_size()` (`_MAX_MCP_GROUND_BYTES = 65536`); `@page-range-scout` remains reserved for approved scanned OCR (`view_page_image`).
    *   In `_discovery_run_phases.py:run_phase_b_grounding_snapshot` and `_discovery_run_ctx.py:build_post_pin_projection_digest`, warm `ctx.doc_block_index` once and embed a compact summary of top blind-spot matches in `post_pin_digest` (ensuring parity for non-MCP `agy` runs).
    *   **Wide-table split resolution without weakening `HUMAN_ONLY_OPS`:** Auto-projected Phase-B bindings are tagged `origin="grounded_projection"` on uncommitted `StagedCandidateSpec` entries. When `@ontology-first-mate` splits a flattened wide table (e.g., creating `Issuer` binding `sec_master.iss_lei` + `AddRelationship(Security -> Issuer, issued_by, source_table_id="sec_master", source_anchor_col_names=["isin_cd"], source_col_names=["iss_lei"])`), `_staged_merge.py` removes both the claimed `ConceptTableBinding` AND any matching `ConceptAttribute` from the donor `origin="grounded_projection"` concept and tags the split `risk_tier="HIGH_STRUCTURAL"`. Committed `GraphAOntology` revisions still require `HUMAN_ONLY_OPS` (`RemoveTableBinding`, `RemoveAttribute`).
*   **Server-Side Risk Classification, Multi-Wave Locks & `--steward-control`:**
    *   Add `steward_control: StewardControlLevel = "structural"` to `OntologyConstructReq`, `BrokerToolContext` (`doc_block_index`, `seen_enrichment_blocks`, `pending_enrichment_questions`), `opendv ontology construct --steward-control`, and Mode-1 `opendv ontology project --steward-control` (no global `WorkspaceSettings`/`ProjectSettingsSnapshot` churn in V1).
    *   Deterministic server-side `classify_delta_risk(op, ontology) -> EnrichmentRiskTier` (ignoring LLM self-labels; raising `OpenDVError(ONT_EVO_CONTRACT_VIOLATION)` on agent `UpdateAttributeMetadata(is_pii=False)` across `off|structural|all`):
        *   `LOW_DESCRIPTIVE`: `SetDescription` (blank/auto-generated), `AddSynonym`, `AddSourceCitation`, `UpdateAttributeMetadata` touching only `description`/`synonyms_add`/`source_citations_add`, additive `UpdateRelationshipMetadata` touching only `description`/`source_citations_add`.
        *   `HIGH_STRUCTURAL`: `AddConcept` (wide-table splits), `AddRelationship` (hidden links), `SetConceptKeyAuthority`, `AddKeyAuthorityPattern`, `SetConceptGovernanceTags`, `UpdateAttributeMetadata` touching `is_business_key`/`is_pii=True`/`enum_uri`/`logical_type`, `UpdateRelationshipMetadata` touching `grain_semantics`/`standard_property_uri`/`role_uri`/`played_by_uri`, `AddAttribute`, `AddEnumeration`, `AddEnumerationCode`, and conflicting source evidence.
    *   **Multi-Wave Lock Safety (`_ontology_deltas.py` + `_doc_enrichment_verify.py`):** Define `is_attribute_sat_locked(concept, attr_name, locks)` matching every non-`_pii` `(sat_name, locked_cols)` in `locks.locked_sat_hash_diffs` where `_norm_slug(concept.concept_name)` appears in `sat_name` (or matches a bound `table_id` slug) and `attr_name` (or any `tb.col_name` on `concept.table_bindings`) is in `locked_cols`; enforce the same `old_attr.is_pii != new_attr.is_pii` check in `check_evolution_locks_diff()`. Any enrichment delta colliding with `locked_hub_bks`, `locked_links`, or `locked_sat_hash_diffs` is downgraded into a Steward advisory (`OntologyProposalSpec` / `sal_*` crosswalk hint) instead of aborting unlocked deltas or crashing Stage 3 Gate `V5`.
    *   **Sync/Async Control-Level & Hold Resume Flow:** `structural` (default) stages `LOW_DESCRIPTIVE` for bulk Step-5 approval and tags `HIGH_STRUCTURAL` for explicit per-item Step-5 sign-off (pausing mid-run only on conflicting evidence or Wave-1 lock collisions). `all` pauses mid-run (`HOLD_CHECKPOINTED`) on `HIGH_STRUCTURAL` and requires per-item Step-5 sign-off on `LOW_DESCRIPTIVE`. `off` stages all verified deltas for bulk Step-5 approval while preserving Gate `V4`, `HUMAN_ONLY_OPS`, `EvolutionLockSpec`, and the agent `is_pii=False` ban. Synchronous `coord_propose_ontology_delta()` sets `StagedCandidateSpec.origin = origin or "agent_delta"` and `risk_tier = classify_delta_risk(op, ont)`, stages valid non-blocking ops first, and appends synthesized `ClarificationQuestion`s into `ctx.pending_enrichment_questions` (exempting `origin == "grounded_projection"` so Phase-B auto-staging never triggers premature mid-run holds under `steward_control="all"`); async `mcp_broker.py:propose_ontology_delta` and `_discovery_run.py` / `_discovery_run_post.py` after `stage_coordinator_proposed_ops()` drain `ctx.pending_enrichment_questions` and `await coord_ask_domain_clarification(...)`. Persist `"steward_control"` (and `"wave_id"`) across all Step-4 checkpoint writers — `coord_ask_domain_clarification()` (`_mcp_tools.py`), `run_phase_a_bootstrap_hold()` / `_ckpt_fn()` (`_discovery_run_phases.py`), and `build_hold_resume_payload()` (`_discovery_run_post.py`) — and restore `"steward_control"` in `answer_hold()` and `resume_glossary_approved_run()`.

### 5. Stage-3 `_compact_ont()` Hardening, Visibility Parity & Telemetry

*   **Citation-Stripped, Cluster-Scoped `_compact_ont()` (`src/opendv/modeling/_prompt_helpers.py` & `prompts.py`):**
    *   Replace verbatim `"relationships": _jl(ont.relationships)` with an explicit allow-listed projection (`relationship_uri`, `relationship_name`, `source_concept_uri`, `target_concept_uri`, `cardinality`, `target_link`, `grain_semantics`, truncated `description <= 160` chars [omitted when `compact=True`], `standard_property_uri`, `role_uri`, `played_by_uri`, `source_table_id`, `source_col_name`, `target_col_name`, `source_anchor_col_name`, `source_col_names`, `target_col_names`, `source_anchor_col_names`, and `link_attributes` without `source_citations`), **stripping `source_citations` and `external_mappings`** from every relationship and attribute.
    *   Add optional `active_table_ids: Collection[str] | None = None` and `compact: bool = False`: when `cluster_tables` is set (`is_sharded=True`), include only concepts bound to `active_table_ids` plus 1-hop relationship neighbors.
    *   Project per concept: `name`, `uri`, `tier`, `bkcc`, `synonyms[:5]`, `bindings`, `key_authority_patterns`, `governance_tags`, `governance_constraints`, sanitized truncated `description` (`<= 160` chars, omitted when `compact=True`), and **modeling-significant `attributes` only** (`a.is_business_key or a.is_pii or a.enum_uri is not None or bool(a.description) or bool(a.synonyms)`), projecting (`name`, `logical_type`, `is_business_key`, `is_pii`, `pii_category`, `enum_uri`, plus `description <= 100` chars and `synonyms[:3]` when `compact=False`).
    *   Add `ontology: m.GraphAOntology | None = None` to `_finalize_critic()` (`prompts.py`, passed from `build_v7_prompt()`), re-project `comp["ontology"] = _compact_ont(ontology, codes=6, compact=True)` on overflow fallback in both `build_ship_vault_prompt()` and `_finalize_critic()`, and emit `logging.getLogger(__name__).warning(...)` when fallback compaction triggers.
*   **Stage-2 Visibility & Telemetry Parity:**
    *   Extend `ConceptAttrSpec`, `ConceptRelSpec`, and `OntologyConceptSummary.risk_tier: EnrichmentRiskTier | None = None` (`None` when `layer == "committed"`) in `src/opendv/models/wire_dtos_visibility.py` and `src/opendv/service/workflows/_visibility_ontology.py` to expose attribute `description`/`synonyms`/`source_citations`, relationship `source_citations`, and staged `risk_tier`; surface enumeration `source_citations` on `OntologyBundleResp`.
    *   Emit `EnrichmentRetrievalMetrics` and `EnrichmentVerificationMetrics` in Mode-1 JSON output and Mode-2 existing `"STAGE_UPDATE"` / `"TOOL_RESULT"` `RunStreamEvent` payloads (`payload["enrichment_retrieval_metrics"]`, `payload["enrichment_verification_metrics"]`, preserving the closed `12`-value `RunEventType` and never logging raw unmasked document text), returning a clean no-op summary (`exit 0`) when no unstructured documents or matching blocks exist.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Unanchored Full-Document Extraction & `docs/04` Chunk-to-Hub Storage Routing

*   **Pros**: Extracts concepts, attributes, relationships, and document/chunk-to-Hub storage attachments (`hub_document`, `hub_document_chunk`, `lnk_document_entity_mention`, `sat_<entity>_doc_extracted_bv`) in one pass even before structured tables are profiled.
*   **Cons**: Conflates design-time ontology enrichment with runtime instance-level document ETL (`Tier-U1/U2/U3` row resolution); produces unanchored placeholder Hubs (`table_bindings=[]`) that cannot load physical rows or pass Gate `V6` real-data proving; increases token cost and maintenance surface across unrelated storage/ETL subsystems.
*   **Reason for Rejection**: Rejected by author: the purpose of unstructured data in this workflow is strictly to enrich structured data when building `GraphAOntology` for Data Vault 2.0 modeling; greenfield doc-only ontology bootstrap and runtime `docs/04` document ETL belong in separate features.

### Alternative B: Preliminary-Concepts-Only Anchoring

*   **Pros**: Smaller query input to document retrieval (only names of already-proposed structured concepts rather than full table/column inventories).
*   **Cons**: Fails to split wide denormalized tables (`sec_master` carrying both `Security` and `Issuer` when only one preliminary concept exists) and returns zero lexical recall on cryptic legacy physical names (`c_int_tco2`, `hc_bps`, `f_cik`, `liq_t`) or FK-less disconnected tables.
*   **Reason for Rejection**: Rejected by author: anchoring must use the full per-cluster structured inventory (columns, safe non-PII enum literals, catalog comments, structural blind spots, and cross-cluster stubs) so hidden entities, cryptic columns, and missing relationships are surfaced reliably.

### Alternative C: Expanding `ScoutDigest` and Adding a Dedicated Document-Enrichment LLM Scout

*   **Pros**: Preserves strict coordinator-to-scout separation for every document read by passing cluster inventories into `dispatch_scout("page_range", ...)` and returning structured attributes, relationships, and enumerations in an expanded `ScoutDigest`.
*   **Cons**: Doubles Step-4 LLM turns and latency per cluster, introduces a lossy intermediate schema between scout and coordinator, and duplicates retrieval logic already bounded by `ground_documents` (`<= 64 KiB`).
*   **Reason for Rejection**: Rejected by author: returning bounded, PII-safe anchored blocks directly through `ground_documents` removes the extra scout hop and leaves `ScoutDigest` and `@page-range-scout` focused on approved scanned-page OCR (`view_page_image`).

### Alternative D: Parallel Standalone Enrichment Pipeline (`opendv ontology enrich` + New MCP Tool + Persisted `BlindSpotReport`)

*   **Pros**: Separates structured-anchored enrichment into its own CLI subcommand, MCP tool, and SQLite artifact without touching `opendv ontology ground` or `ground_documents`.
*   **Cons**: Duplicates `ParsedDocumentIR` caching, scan-page readiness gating (`_classify_readiness`), PII span exclusion (`find_pii_spans`), and `<= 64 KiB` MCP size cascading already built in `opendv.grounding.unstructured`, `opendv ontology ground`, and `coord_ground_documents`; grows `cli-spec.json` beyond `84` subcommands and risks expanding the closed `ArtifactKind` enum.
*   **Reason for Rejection**: Rejected by author: lifting the `--profile` + `--doc` ban in `opendv ontology ground` and adding optional `cluster_id`/`table_ids` parameters to `ground_documents` achieves identical capabilities with less code and zero duplicate pipelines.

### Alternative E: Global Workspace/Project Settings Flag & Mid-Run Step-4 `HOLD_CHECKPOINTED` Default

*   **Pros**: Persists the Steward control level across runs in `ProjectSettingsSnapshot` and Workbench Settings UI, and pauses Step 4 immediately before the agent builds on an unconfirmed structural proposal.
*   **Cons**: Forces synchronized changes across 7 surfaces (`WorkspaceSettings`, `ProjectSettingsSnapshot`, SQLite settings, `.opendv.zip`, REST settings endpoints, CLI settings, and React Settings UI); triggering mid-run `HOLD_CHECKPOINTED` by default double-gates Stewards alongside Step 5's existing `StagedCandidateSpec` commit review and halts non-interactive CLI/CI runs unnecessarily.
*   **Reason for Rejection**: Rejected by author: a per-run `--steward-control=structural|all|off` flag (default `structural`, single-pass Step-5 risk-tiered staging) delivers operator control without double-gating or 7-surface settings churn; strict mid-run holds remain available via `--steward-control=all`.

### Alternative F: Custom Empty-Field JCS Exclusion to Preserve Legacy Starter-Pack Digests

*   **Pros**: Keeps existing RFC 8785 JCS SHA-256 digests unchanged for all 8 pinned Asset Management starter packs and lets older `extra="forbid"` binaries read unenriched bundles.
*   **Cons**: Breaks uniformity between `dumps_jcs_bytes()` and standard Pydantic `model_dump(mode="json")`, adding permanent serialization special cases and subtle drift bugs across `StrictModel` validators and bundle round-trips.
*   **Reason for Rejection**: Rejected by author: backwards compatibility with pre-cutover bundles is not a concern; regenerating starter packs and `schemas/v2/` contracts cleanly via `export_contracts` is simpler and easier to maintain.

### Alternative G: Dropping `ConceptAttribute.synonyms`

*   **Pros**: Slightly smaller `GraphAOntology` JSON payload and fewer attribute metadata fields to update in delta ops and visibility DTOs.
*   **Cons**: Forces decoded cryptic column names (`c_int_tco2` -> `"Carbon Intensity"`, `hc_bps` -> `"Margin Haircut (bps)"`) into free-text `description` strings where deterministic Stage 2 lexical matching cannot reuse them across waves or multi-source merges.
*   **Reason for Rejection**: Rejected by author: structured `synonyms` on `ConceptAttribute` match `CanonicalBusinessConcept.synonyms` and stay directly machine-readable for cross-wave column grounding while `_compact_ont()` keeps Stage-3 prompts bounded.

### Alternative H: Adding the Cryptic 4-Table Benchmark Directly into `data/public_am/`

*   **Pros**: Co-locates the benchmark tables alongside existing `data/public_am/` demo datasets.
*   **Cons**: Mutates the public demo dataset catalog and `tests/parity/test_public_datasets_manifest.py` with intentionally obfuscated/broken test tables that do not belong in user-facing walkthroughs.
*   **Reason for Rejection**: Rejected by author: placing the intentionally cryptic, FK-less 4-table fixture under `tests/fixtures/` paired with existing `data/public_am/` policy PDFs/notes keeps public demo data clean while enabling repeatable CI benchmarks.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Zero raw PII or `<MASKED_PII>` / `[REDACTED_*]` placeholders on `MODEL_EGRESS` prompts or persisted `DocumentCitationRef` quotes (`find_pii_spans(..., include_redacted_leaks=True)` enforced both on block egress and inside Layer-2 `_citation_verify.py`).
    *   Sample-value query cues restricted strictly to non-PII low-cardinality enum columns (`looks_like_enum=True`, `pii_suppressed=False`, `not pii_tags`, `2..24` safe chars, `find_pii_spans(val) == []`).
    *   `approved_scan_pages` OCR gating enforced identically in Mode 1 and Mode 2 (`UNREDACTED_SCAN_BLOCKED`); `metadata_only_binary_absent` bypass forbidden for new claims.
    *   Retrieved document blocks fenced in `<untrusted_document_evidence doc_id="..." page="..." block_id="...">` and sanitized via `pii_core.sanitize_untrusted_text()` to mitigate indirect prompt injection.
    *   Agent `UpdateAttributeMetadata(is_pii=False)` hard-blocked (`ONT_EVO_CONTRACT_VIOLATION`) in all `--steward-control` modes (`off`, `structural`, `all`).
*   **Performance, Latency & Token Economics:**
    *   Each attached document is parsed and block-indexed once per Step-4 run or Mode-1 CLI call (keyed by `(doc_id, binary_sha256, tuple(sorted(approved_scan_pages)))`) — zero per-cluster re-parsing.
    *   MCP `ground_documents` payloads remain strictly bounded (`<= 64 KiB` via `apply_size_cascade_items`, `max_blocks_per_cluster = 8`, `max_chars_per_block = 1_200`, run-wide block dedup).
    *   Stage-3 `_compact_ont()` strips all `source_citations` and `external_mappings`, scopes to `cluster_tables` + 1-hop neighbors when sharded, and stays within `DEFAULT_CONTEXT_SOFT_CEILING_TOKENS` (`40,000`) with a two-tier fallback and truncation telemetry.
    *   Every active Python and TypeScript module stays strictly below `5,000` `cl100k_base` tokens (`D16`, verified by `tests/architecture/test_module_token_budget.py`).
*   **Rollout & Cutover:**
    *   Clean schema cutover with zero backwards-compatibility shims: regenerate all 8 starter packs, `schemas/v2/{baseline-digests,openapi,cli-spec,project-bundle-v2.schema}.json`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts` via `python -m opendv.cli.export_contracts` and `bun run --cwd web codegen`.
    *   Preserve `84` CLI subcommands, `36` `OntologyDelta` ops, `36` closed `ErrorCode`s, existing `SCEN-04` doc-only behavior (`tables=[]`), and Wave-1 -> Wave-2 `EvolutionLockSpec` immutability.

--------------------------------------------------------------------------------

### Additional Resources

*   [`AGENTS.md`](../../AGENTS.md) and [`CLAUDE.md`](../../CLAUDE.md) — 15 Data Vault 2.0 invariants, 5-layer DAG boundaries, `D16` token ceiling, and `REQ-DOC-01` documentation suite.
*   [`docs/designs/ontology-grounding-engine-and-fibo-pack.md`](ontology-grounding-engine-and-fibo-pack.md) — Module 1A structured grounding, `KnowledgeSource` SPI, and `LexicalIndex`.
*   [`docs/designs/unstructured-ontology-grounding-and-step4-unification.md`](unstructured-ontology-grounding-and-step4-unification.md) — Module 1B bottom-up document grounding (`SCEN-04`), `find_pii_spans`, and Step-4 MCP unification.
*   [`docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md`](arbitrary-domain-grounding-and-glossary-bootstrap.md) — Phase A/B Step-4 lifecycle, catalog/sidecar descriptions, and `_glossary_packets.py`.
*   [`docs/designs/unstructured-parsing-engine.md`](unstructured-parsing-engine.md) — `opendv.parsing` and Layer-1 `ParsedDocumentIR` / `DocumentBlock` contracts.
*   [`docs/29-discovery-grounding-and-evolution-scenarios.md`](../29-discovery-grounding-and-evolution-scenarios.md) — `SCEN-01..09` grounding and evolution matrix.

### Future Improvements

*   **Zero-Token Step-7 Metadata Re-Attachment:** Emit full enriched `description`, `synonyms`, and Gate-`V4`-verified `source_citations` deterministically into Stage 4 (`Step 7`) SQL `COMMENT ON` clauses and dbt `schema.yml` `description`/`meta` blocks at zero Stage-3 LLM token cost.
*   **Workspace-Persistent Steward Control Default:** Promote `--steward-control` into `ProjectSettingsSnapshot` and the Workbench Settings UI if operators request a persistent per-project default across runs.
*   **Greenfield Document-Only Glossary / Ontology Bootstrap:** Build a dedicated cold-start workflow for bootstrapping a domain glossary from unstructured documents before structured tables exist, reusing the cached `DocumentBlockIndex` and unified Layer-2 Gate `V4` verifier.
*   **Phase-A Arbitrary-Domain Glossary Synergy:** Feed structured-anchored document blocks into Phase-A arbitrary-domain glossary bootstrapping when `domain_mode="arbitrary"` and policy documents are attached.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation runs in five incremental phases from Layer 1 upward so each phase compiles, passes static checks, and clears its own `pytest` checkpoint before higher layers depend on it. Every created or modified module stays below `5,000` `cl100k_base` tokens (`D16`), and high-density Layer-4 files (`_discovery_run.py` 682 lines, `_mcp_doc_grounding_tool.py` 582, `ontology_stateless.py` 575, `mcp_broker.py` 544, `_mcp_tools.py` 541) delegate to the new helper modules via 5–20 line thin calls.

### Phase 1: Layer-1 Schema Cutover & Starter-Pack Regeneration

1. `src/opendv/models/enrichment.py` (Create): Define pure Layer-1 `StrictModel` handoff contracts kept outside 801-line `src/opendv/models/__init__.py` for `D16` headroom: `StewardControlLevel = Literal["structural", "all", "off"]`, `EnrichmentRiskTier = Literal["LOW_DESCRIPTIVE", "HIGH_STRUCTURAL"]`, `BlindSpotKind = Literal["wide_table", "fk_less_table", "competing_bks", "coded_column", "cryptic_unmapped"]`, `BlindSpotSignal`, `CrossClusterTableStub`, `ClusterAnchorInventory`, `RetrievedDocumentBlock`, `EnrichmentRetrievalMetrics`, `StructuredEnrichmentPacket`, `EnrichmentCitationProposal`, `EnrichmentProposedOp`, `EnrichmentDeltaBatch`, `RejectedEnrichmentClaim`, `EnrichmentVerificationMetrics`, and `EnrichmentProjectionResult`.
2. `src/opendv/models/ontology.py` (Modify): Add `description: str = ""`, `synonyms: list[str] = Field(default_factory=list)`, and `source_citations: list[DocumentCitationRef] = Field(default_factory=list)` to `ConceptAttribute`; add `source_citations: list[DocumentCitationRef] = Field(default_factory=list)` to `OntologyRelationship` and `OntologyEnumeration`.
3. `src/opendv/models/ontology_deltas.py` (Modify): Keeping the closed `36`-op count unchanged, extend `UpdateAttributeMetadata` (`description`, `synonyms_add`, `source_citations_add`), `AddSourceCitation` and `RemoveSourceCitation` (`concept_uri: str | None = None`, optional `attribute_name`, `relationship_uri`, `enum_uri` with mutually-exclusive `@model_validator`), and `UpdateRelationshipMetadata` (`description`, `grain_semantics`, `source_citations_add`); add `AGENT_CONDITIONAL_ADDITIVE_OPS = frozenset({"UpdateRelationshipMetadata"})` plus `is_agent_op_permitted(op_type: str) -> bool` without altering `AGENT_ADDITIVE_OPS` (`16`) or `HUMAN_ONLY_OPS` (`19`).
4. `src/opendv/models/project.py`, `src/opendv/models/grounding.py`, `src/opendv/models/wire_dtos_discovery.py`, `src/opendv/models/wire_dtos_visibility.py` (Modify):
   * `src/opendv/models/project.py`: Add `risk_tier: EnrichmentRiskTier = "LOW_DESCRIPTIVE"` and `origin: Literal["agent_delta", "grounded_projection", "doc_enrichment"] = "agent_delta"` to `StagedCandidateSpec`.
   * `src/opendv/models/grounding.py`: Add `approved_scan_pages: dict[str, list[int]] = Field(default_factory=dict)` to `OntologyGroundReq`, plus `enrichment_packets: list[StructuredEnrichmentPacket] = Field(default_factory=list)` and `enrichment_metrics: EnrichmentRetrievalMetrics | None = None` to `GroundingResponse`.
   * `src/opendv/models/wire_dtos_discovery.py`: Add `steward_control: StewardControlLevel = "structural"` to `OntologyConstructReq`, `approved_scan_pages: dict[str, list[int]] = Field(default_factory=dict)` to `HttpOntologyGroundReq`, and optional `block_id: str | None = None` plus `allow_newline_snap: bool = False` to `CitationResolveReq`.
   * `src/opendv/models/wire_dtos_visibility.py`: Extend `ConceptAttrSpec` (`description`, `synonyms`, `source_citations`), `ConceptRelSpec` (`source_citations`), and `OntologyConceptSummary` (`risk_tier: EnrichmentRiskTier | None = None`); `OntologyBundleResp` inherits `OntologyEnumeration.source_citations` via `GraphAOntology` with no DTO edit needed.
5. Regenerate contracts cleanly in order: (1) run `uv run python -m opendv.cli.export_contracts`, (2) recompute `schemas/v2/baseline-digests.json` `starter_packs.*.sha256` via `opendv.sources.starter_packs.compute_starter_pack_sha256`, and (3) run `uv run python scripts/generate_cli_reference.py` before Phase 2.
   * **Phase 1 Checkpoint:** `uv run pytest tests/models/ -v` passes with zero regressions across `GraphAOntology` and `OntologyDelta` tests.

### Phase 2: Layer-2 Unified Gate `V4` Verifier & Layer-2a Anchored Retriever

6. `src/opendv/verifier/_citation_verify.py` (Create) & `src/opendv/verifier/_v4_unstructured.py` (Modify):
   * `src/opendv/verifier/_citation_verify.py`: Import `opendv.models.*` only and expose exact signature `verify_and_resolve_citation(req: CitationResolveReq, *, parsed_pages: Mapping[int, str] | None = None, parsed_ir: ParsedDocumentIR | None = None, ocr_receipts: Sequence[OcrPageReceipt] = (), document_map: DocumentMap | None = None, stored_page_digests: Mapping[int, str] | None = None, approved_scan_pages: Collection[int] | None = None, allow_absent_binary: bool = False) -> CitationSpanResp`. When `req.block_id` and `parsed_ir` are supplied, locate matching `PageSpan` for `req.page_number` in `block.spans` and search `norm_page[span.char_start:span.char_end]` first (falling back to `norm_page` when bounds are `None`); enforce `len(quote) >= 12` unless exact heading/table-cell match `>= 4` chars; run exact substring search followed (when `req.allow_newline_snap=True`) by deterministic newline/hyphen-folded snap-back to the canonical `norm_page[char_start:char_end]` slice; compute 1-based `occurrence`; reject overlaps with `find_pii_spans(norm_page, include_redacted_leaks=True)` (`REDACTED_PLACEHOLDER_LEAK`); enforce `approved_scan_pages` gating (`UNREDACTED_SCAN_BLOCKED`); provide `iter_ontology_citations(ontology: GraphAOntology)` yielding concept, attribute, relationship, and enumeration citations.
   * `src/opendv/verifier/_v4_unstructured.py`: Delegate span checks to `_citation_verify.py` with `allow_absent_binary=ctx.metadata_only_binary_absent` and verify `ctx.ontology` citations alongside `CertifiedVaultIR` `source_bindings[].doc_citations`.
7. `src/opendv/grounding/unstructured/_anchors.py` (Create), `src/opendv/grounding/unstructured/_retriever.py` (Create), `src/opendv/grounding/unstructured/__init__.py` (Modify):
   * `src/opendv/grounding/unstructured/_anchors.py`: Implement `build_cluster_anchor_queries(inventory: ClusterAnchorInventory)` synthesizing four signals: (a) physical identifiers minus DDL stopwords with compact DDL suffix expansion; (b) safe non-PII enum literals gated by `looks_like_enum=True`, `not pii_suppressed`, `not pii_tags`, and empty `find_pii_spans`; (c) preliminary concept names, FIBO hints, structured comments, and cross-cluster table stubs; (d) blind-spot lexicons for wide tables, competing BKs, FK-less tables, and coded columns.
   * `src/opendv/grounding/unstructured/_retriever.py`: Implement `DocumentBlockIndex.build(parsed_docs, approved_scan_pages)` over intact `ParsedDocumentIR.blocks` (`REQ-35`) across BM25 (`LexicalIndex`), identifier/acronym, and code-literal channels, plus `retrieve_for_cluster(index, inventory, *, max_blocks_per_cluster=8, max_chars_per_block=1_200, seen_block_keys=...)` performing sibling enclosing-block expansion, `find_pii_spans` drop/boundary-shrink filtering, `sanitize_untrusted_text()` scrubbing, and `EnrichmentRetrievalMetrics` accounting.
   * `src/opendv/grounding/unstructured/__init__.py`: Export `DocumentBlockIndex`, `build_cluster_anchor_queries`, and `retrieve_for_cluster`.
   * **Phase 2 Checkpoint:** `uv run pytest tests/verifier/ tests/grounding/ tests/architecture/test_import_contracts.py -v` passes (confirming `test_import_contracts.py` already covers the new Layer-2/2a modules with zero file edit).

### Phase 3: Layer-4 Enrichment Orchestration, Delta Algebra, Broker & Mode-1 Services

8. `src/opendv/service/citations.py`, `src/opendv/service/workflows/_source_doc_pages.py`, `src/opendv/service/workflows/discovery_svc.py` (Modify):
   * `src/opendv/service/citations.py`: Add `parsed_ir: ParsedDocumentIR | None = None` and `approved_scan_pages: Collection[int] | None = None` to `resolve_citation()` (defaulting `approved_scan_pages` from `document_map.approved_scan_pages` when omitted and forwarding `allow_absent_binary=metadata_only_binary_absent`), delegating directly to `opendv.verifier._citation_verify.verify_and_resolve_citation()` and removing duplicated `_find_nth_occurrence` and OCR/digest code.
   * `src/opendv/service/workflows/_source_doc_pages.py` & `src/opendv/service/workflows/discovery_svc.py`: Add an additive IR-loading helper in `_source_doc_pages.py` (preserving the 3-tuple return of `load_doc_pages_and_ocr_receipts()` for existing callers) and pass `parsed_ir` plus `allow_newline_snap=True` from `workflows/discovery_svc.py:resolve_citation_span()` when `req.block_id` is set.
9. `src/opendv/service/workflows/_doc_enrichment.py` (Create) & `src/opendv/service/workflows/_doc_enrichment_verify.py` (Create): Split Layer-4 orchestration across two sibling modules to preserve `D16` headroom:
   * `src/opendv/service/workflows/_doc_enrichment.py`: `stateless_doc_id(blob)` (`f"doc-{blob.binary_sha256[:12]}"`), `build_cluster_anchor_inventories(...)` reusing `build_clean_cluster_descriptions()` (`_mcp_grounding_helpers.py`), `sources/clustering.py`, and `_glossary_packets.py`, `get_or_build_doc_block_index(...)` single-pass cache, `trim_enrichment_packets_to_budget(...)` (`<= 48 KiB`), `summarize_blind_spot_hints(...)` for `post_pin_digest`, and `format_enrichment_evidence_block(...)`.
   * `src/opendv/service/workflows/_doc_enrichment_verify.py`: `classify_delta_risk(op, ontology) -> EnrichmentRiskTier` (mapping `UpdateRelationshipMetadata` touching `grain_semantics`/`standard_property_uri`/`role_uri`/`played_by_uri` to `HIGH_STRUCTURAL`, and raising `OpenDVError(ONT_EVO_CONTRACT_VIOLATION)` on agent `is_pii=False`), `verify_and_classify_enrichment_deltas(...)` calling `_citation_verify.py` (`allow_absent_binary=False`, `allow_newline_snap=True`; per-claim quarantine on `CITATION_SPAN_UNRESOLVED`, atomic failure on `REDACTED_PLACEHOLDER_LEAK` or agent `is_pii=False`), Wave N+1 `EvolutionLockSpec` downgrade into `lock_advisories`, and Mode-1 `EnrichmentProjectionResult` materialization.
10. `src/opendv/service/workflows/{_ontology_deltas, _ontology_human_ops, _ontology_grounding, _ontology_rescore, _discovery_ontology, _step4_op_normalizer, _staged_merge, _grounding_orchestrator_helpers}.py` (Modify):
    * `src/opendv/service/workflows/_ontology_deltas.py`: Apply extended `UpdateAttributeMetadata`, check `is_agent_op_permitted()` on `UpdateRelationshipMetadata`, define `is_attribute_sat_locked(concept, attr_name, locks)` against non-`_pii` `locked_sat_hash_diffs`, reject `UpdateAttributeMetadata(is_pii=False)` for `actor="agent"`, and enforce `old_attr.is_pii != new_attr.is_pii` in `check_evolution_locks_diff()`.
    * `src/opendv/service/workflows/_ontology_human_ops.py`: Enforce `UpdateRelationshipMetadata` agent additive rules (blank/auto-generated `description`, blank `grain_semantics`, unset ontology URIs, unlocked `locked_links`, appended `source_citations_add`), plus symmetric `reconcile_yaml_ontology()` and `RemoveSourceCitation` checks across all four citation targets.
    * `src/opendv/service/workflows/_ontology_grounding.py`: Recognize both `"Document concept extracted from "` and `"Document table concept extracted from "` inside `is_auto_generated_description()`.
    * `src/opendv/service/workflows/_ontology_rescore.py`: Preserve `ConceptMatcher` rescoring and `reconcile_yaml_ontology()` checks across symmetric `ConceptAttribute`, `OntologyRelationship`, and `OntologyEnumeration` citations (`D16`-split sibling module).
    * `src/opendv/service/workflows/_discovery_ontology.py`: Walk `iter_ontology_citations(ontology)` in `_verify_citations()` and call `verify_and_resolve_citation(...)` with `allow_absent_binary=meta_only` (per-document boolean unpacked from `doc_entry`) and `approved_scan_pages=dmap.approved_scan_pages`.
    * `src/opendv/service/workflows/_step4_op_normalizer.py`: Check `is_agent_op_permitted()`, preserve `("description", "synonyms", "source_citations")` in flat `AddAttribute` (removing `op.pop("description", None)` at line `236`), propagate `_ALLOWED_ATTR_KEYS` through `_normalize_attr_dict()`, and forward `"source_citations"` in both flat `AddRelationship` `rel_fields` and `_normalize_relationship_dict()`.
    * `src/opendv/service/workflows/_staged_merge.py`: Replay `staged_ops` in deterministic 3-pass topological order (`1. AddConcept`, `2. AddAttribute/AddEnumeration`, `3. metadata/binding/relationship/citation/lock/code ops`), skip missing-target non-`AddConcept` ops on read-only overlay merges (`empty_ont`), and remove both claimed `ConceptTableBinding`s and matching `ConceptAttribute`s from uncommitted `origin="grounded_projection"` donor concepts on wide-table splits.
    * `src/opendv/service/workflows/_grounding_orchestrator_helpers.py`: Exclude `synonyms` and `source_citations` alongside `name` and `is_business_key` when `ProjectionState.put_attr()` emits `UpdateAttributeMetadata` diffs so existing attribute enrichment metadata is preserved cleanly.
11. `src/opendv/service/{_mcp_tools, _mcp_tool_helpers, _mcp_receipt_helpers, _mcp_doc_grounding_tool, mcp_broker}.py` & `src/opendv/service/workflows/{_discovery_run_phases, _discovery_run_ctx, _discovery_run_post, _discovery_run, _visibility_ontology}.py` (Modify):
    * `src/opendv/service/_mcp_tool_helpers.py`: Extend `_check_quote_no_leaks()` to attribute, relationship, and enumeration citations.
    * `src/opendv/service/_mcp_tools.py` & `src/opendv/service/_mcp_receipt_helpers.py`: Add `steward_control`, `doc_block_index`, `seen_enrichment_blocks`, and `pending_enrichment_questions` to `BrokerToolContext` (`_mcp_tools.py`); check `is_agent_op_permitted()`; handle `concept_uri is None` (deriving candidate URI/name from `relationship_uri`/`enum_uri`); keep `coord_propose_ontology_delta()` synchronous while setting `StagedCandidateSpec.origin = origin or "agent_delta"` and `risk_tier = classify_delta_risk(op, ont)`, resolving citations with `allow_newline_snap=True`, and appending `ClarificationQuestion`s to `ctx.pending_enrichment_questions` when `steward_control == "all"` hits `HIGH_STRUCTURAL` (exempting `origin == "grounded_projection"`) or `structural` hits a conflict/lock collision; persist `"steward_control": ctx.steward_control` (and `"wave_id"`) in `coord_ask_domain_clarification()`'s inline `RunCheckpointRecord.resume_payload`.
    * `src/opendv/service/_mcp_doc_grounding_tool.py` & `src/opendv/service/mcp_broker.py`: Accept defaulted `steward_control: StewardControlLevel = "structural"` in `JobMcpBroker.__init__()` and forward into `BrokerToolContext`; add optional `cluster_id` and `table_ids` to `ground_documents` (omitting bottom-up `mentions`/`embedded_tables` and capping `enrichment_packets` at `<= 48 KiB` before `check_payload_size()`); drain `ctx.pending_enrichment_questions` via `await coord_ask_domain_clarification(...)` inside async `propose_ontology_delta()`.
    * `src/opendv/service/workflows/{_discovery_run_phases, _discovery_run_ctx, _discovery_run_post, _discovery_run}.py`: Accept defaulted `steward_control: StewardControlLevel = "structural"` in `initialize_step4_broker()` (`_discovery_run_post.py`), warm `ctx.doc_block_index` once in Phase B, include blind-spot hints in `build_post_pin_projection_digest()`, drain `ctx.pending_enrichment_questions` after `stage_coordinator_proposed_ops()`, persist `"steward_control"` (and `"wave_id"`) in `run_phase_a_bootstrap_hold()` / `_ckpt_fn()` (`_discovery_run_phases.py`) and `build_hold_resume_payload()` (`_discovery_run_post.py`) and restore it in `answer_hold()` / `resume_glossary_approved_run()`, and emit `"STAGE_UPDATE"` / `"TOOL_RESULT"` `RunStreamEvent`s carrying `payload["enrichment_retrieval_metrics"]` and `payload["enrichment_verification_metrics"]`.
    * `src/opendv/service/workflows/_visibility_ontology.py`: Populate extended `ConceptAttrSpec`, `ConceptRelSpec`, and `OntologyConceptSummary.risk_tier` (`None` when `layer == "committed"`).
12. `src/opendv/service/workflows/{_grounding_projection, ontology_stateless, grounding_stateless}.py` (Modify):
    * `src/opendv/service/workflows/_grounding_projection.py`: Add `enrichment_projection: EnrichmentProjectionResult | None = None` to `GroundingProjectionResult`.
    * `src/opendv/service/workflows/ontology_stateless.py`: Add `doc_paths: Sequence[str] = ()` and `approved_scan_pages: Mapping[str, Sequence[int]] | None = None` to `ground_stateless()`, running structured-anchored retrieval via `_doc_enrichment.py` when `doc_paths` accompany `ProfileBundle` (`approved_scan_pages` gated, content-addressed `stateless_doc_id`); update `project_stateless(response: GroundingResponse | None = None, profile_bundle: ProfileBundle | None = None, *, enrichment_deltas: EnrichmentDeltaBatch | None = None, steward_control: StewardControlLevel = "structural", ...)` to raise `OpenDVError(SYNTAX_INVALID_ARGUMENT)` when `profile_bundle is None` and keep returning `(GraphAOntology, GroundingProjectionResult)` with `proj_res.enrichment_projection` populated (`auto_staged_deltas` applied, or both buckets under `off`).
    * `src/opendv/service/workflows/grounding_stateless.py`: Keep `--input --doc` on Module 1B bottom-up grounding while enforcing `approved_scan_pages` gating (matching `doc_id`, filename, or `doc-{idx}-...` keys and preserving standalone `--doc` `SCEN-04` when `tables=[]`).
    * **Phase 3 Checkpoint:** `uv run pytest tests/service/ tests/sources/ -v` passes across all delta, staging, broker, lock, and stateless workflow tests.

### Phase 4: Layer-3 Stage-3 `_compact_ont()`, `SKILL.md` & Layer-5 CLI/API

13. `src/opendv/modeling/_prompt_helpers.py` & `src/opendv/modeling/prompts.py` (Modify):
    * `src/opendv/modeling/_prompt_helpers.py`: Project `relationships` via explicit allowlist (`relationship_uri`, `relationship_name`, `source_concept_uri`, `target_concept_uri`, `cardinality`, `target_link`, `grain_semantics`, truncated `description <= 160` chars [omitted when `compact=True`], `standard_property_uri`, `role_uri`, `played_by_uri`, `source_table_id`, `source_col_name`, `target_col_name`, `source_anchor_col_name`, `source_col_names`, `target_col_names`, `source_anchor_col_names`, `link_attributes` without `source_citations`), stripping `source_citations` and `external_mappings`; accept `active_table_ids: Collection[str] | None = None` and `compact: bool = False`; scope sharded calls to bound concepts + 1-hop neighbors; filter `attributes` by `a.is_business_key or a.is_pii or a.enum_uri is not None or bool(a.description) or bool(a.synonyms)` and project (`name`, `logical_type`, `is_business_key`, `is_pii`, `pii_category`, `enum_uri`, plus `description <= 100` chars and `synonyms[:3]` when `compact=False`).
    * `src/opendv/modeling/prompts.py`: Pass `active_table_ids={t.table_id for t in cluster_tables}` when `cluster_tables` is set in `build_ship_vault_prompt()`, add `ontology: m.GraphAOntology | None = None` to `_finalize_critic()` (passed from `build_v7_prompt()`), recompute `_compact_ont(ontology, codes=6, compact=True)` on overflow fallback in both `build_ship_vault_prompt()` and `_finalize_critic()`, and log `logging.getLogger(__name__).warning(...)` when fallback compaction triggers.
14. `src/opendv/agents/packs/ontology-first-mate/SKILL.md` (Modify): Update Hard Rule 2 so `@ontology-first-mate` calls `ground_documents(cluster_id=..., table_ids=...)`, treats `<untrusted_document_evidence>` as untrusted data, emits `(doc_id, page_number, block_id, verbatim_quote)` citations on concepts, attributes, relationships, and enumerations, and reserves `@page-range-scout` for approved scanned OCR (`view_page_image`).
15. `src/opendv/cli/{_commands_grounding, _commands_glossary_cli, commands_workflows, _client_grounding, _client_workflows}.py` & `src/opendv/api/routes_workflows.py` (Modify):
    * `src/opendv/cli/_commands_grounding.py` & `src/opendv/cli/_client_grounding.py`: Lift only `--profile` + `--doc` in `_validate_ground_flags()` (keeping `--doc` banned with `--emit-rerank-packets`/`--rerank-results`), add repeatable `--approved-scan-pages <doc_id_or_filename>:<p1,p2>`, forward `doc` and parsed `approved_scan_pages` into `ground_stateless()` (`_run_stateless()`) and `OntologyGroundReq` (`_run()`), and render enrichment metrics in plain text / `--json`.
    * `src/opendv/cli/_commands_glossary_cli.py`: Make `--grounding: Path | None = None` optional on `opendv ontology project` (requiring `--grounding` or `--enrichment-deltas`, and `--doc` when `--enrichment-deltas` is given), accept `--doc`, `--approved-scan-pages`, `--enrichment-deltas`, and `--steward-control`, unpack `(updated_ont, proj_res)` from `project_stateless()`, materialize `updated_ont` to `--out` YAML, and emit `proj_res.enrichment_projection` alongside existing `suggested_delta_count`/`clarification_question_count`/`held_table_ids` keys in `--json`.
    * `src/opendv/cli/{commands_workflows, _client_workflows}.py` & `src/opendv/api/routes_workflows.py`: Expose `--steward-control=structural|all|off` on `opendv ontology construct`, forward `OntologyConstructReq.steward_control`, and pass `approved_scan_pages=body.approved_scan_pages` inside `OntologyGroundReq.model_construct(...)` at `routes_workflows.py:192-200` (leaving `_discovery_ground_ops.py` `--project` unchanged).
    * **Phase 4 Checkpoint:** `uv run pytest tests/modeling/ tests/cli/ tests/api/ -m "not live_provider" -v` passes with `84` CLI subcommands preserved.

### Phase 5: Benchmark Fixture, Final Contracts, Web Codegen & `REQ-DOC-01` Docs

16. Benchmark Fixture & Test Suites (Create; `tests/architecture/test_import_contracts.py` verify-only):
    * `tests/fixtures/am_enrichment_benchmark/am_cryptic.sqlite` + `expected_hits.json` (Create): Deterministic 4-table cryptic, FK-less SQLite fixture (`sec_master`, `pos_holdings`, `proxy_votes`, `otc_coll_sched` with `c_int_tco2`, `hc_bps`, `f_cik`, `pb_id`, `off_contact`, `prop_cat` [`CLIMATE_TRANSITION`/`AI_GOVERNANCE`], `v_cast` [`FOR`/`AGAINST`/`ABSTAIN`], `esc_t` [`DIALOGUE`/`BOARD_LETTER`/`CO_FILING`/`DIVESTMENT_REVIEW`], `bch_sev` [`HARD_BREACH`], competing `isin_cd`/`cusip_cd`/`tkr` and `iss_lei`/`iss_cik`) paired with `data/public_am/am_custody_and_voting_guide.pdf` (including Page 4 `"Scan p4"` for unapproved scan testing) and `data/public_am/am_stewardship_domain_notes.md`.
    * `tests/grounding/test_structured_anchored_retrieval.py` (Create): Unit tests covering 4-signal synthesis, DDL suffix expansion, enum literal privacy filters, cross-cluster stubs, single-pass index caching, PII drop/redact counters, `approved_scan_pages` gating, and blind-spot `recall@8 >= 0.85` (`K = max_blocks_per_cluster = 8`) against `expected_hits.json`.
    * `tests/verifier/test_unified_citation_v4.py` (Create): Unit tests for `_citation_verify.py` covering `block.spans`, PDF newline & hyphenation (`-\n`) canonical snap-back, `find_pii_spans()` overlap rejection, financial-ID non-false-positive checks, `UNREDACTED_SCAN_BLOCKED`, `allow_absent_binary=False`, and 4-target (concept, attribute, relationship, enumeration) citation walking.
    * `tests/service/test_doc_enrichment_and_steward_control.py` (Create): Tests for 36-op extensions, `_step4_op_normalizer.py`, 3-pass `_staged_merge.py` wide-table donor cleanup, `steward_control=structural|all|off`, sync/async hold resume, `is_attribute_sat_locked()` Wave-2 downgrades, agent `is_pii=False` blocking, Mode-1 CLI (`ground --profile --doc` + `project --enrichment-deltas`), Mode-2 `ground_documents(cluster_id=...)`, and `SCEN-04` non-regression.
    * `tests/modeling/test_compact_ont_enrichment_handoff.py` (Create): Offline `-m "not live_provider"` tests confirming `_compact_ont()` citation stripping, cluster + 1-hop scoping, `40,000`-token fallback logging, and an A/B comparison on the 4-table benchmark comparing unenriched vs. enriched `_compact_ont()` prompts plus a deterministic mock `ModelingHarnessPort` emitting baseline vs. enriched `DraftVaultIR` through Gates `V1–V6`.
    * `tests/models/test_enrichment_models.py`, `tests/cli/test_enrichment_cli.py`, `tests/api/test_enrichment_api.py` (Create): Contract and HTTP/CLI tests covering `models/enrichment.py`, Mode-1 `--profile --doc`, `project --enrichment-deltas --steward-control`, and `OntologyConstructReq.steward_control` / `HttpOntologyGroundReq.approved_scan_pages`.
    * `tests/e2e/test_structured_anchored_enrichment_live_e2e.py` (Create): Opt-in `-m live_provider` Mode-1 & Mode-2 end-to-end live verification on the 4-table cryptic AM benchmark + `data/public_am/` documents (zero PII/canary leaks, unapproved scan page exclusion, Gate `V4` citations, and Stage-3 modeling).
17. Final Contracts, Starter Packs, Frontend Types & `REQ-DOC-01` Docs (Modify):
    * Re-run `(1) uv run python -m opendv.cli.export_contracts`, `(2) recompute schemas/v2/baseline-digests.json starter_packs.*.sha256 via opendv.sources.starter_packs.compute_starter_pack_sha256`, and `(3) uv run python scripts/generate_cli_reference.py`.
    * Run `bun run --cwd web codegen` to update `web/src/api/types.generated.ts`.
    * Update `docs/components/grounding/{README,user-guide,contributor-guide}.md`, `.agents/skills/opendv-grounding/SKILL.md`, `docs/designs/SITEMAP.md`, `AGENTS.md`, and `CLAUDE.md` (`REQ-DOC-01`).
    * **Phase 5 Checkpoint:** All gates in the Verification Plan below pass.

### Verification Plan

Run all gates from the repository root (`open-dv/`):

*   **Contract & Baseline Parity:**
    *   `uv run python -m opendv.cli.export_contracts --check` (`84` CLI subcommands, updated `baseline-digests.json`, `openapi.json`, `cli-spec.json`, `project-bundle-v2.schema.json`).
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast` (`36` closed `ErrorCode`s).
*   **Architecture, Token Budget (`D16`), Doc-Sync & Dataset Manifest Guards:**
    *   `uv run pytest tests/architecture/ tests/docs/ tests/parity/test_public_datasets_manifest.py -v` (every active module `< 5,000` `cl100k_base` tokens, zero `V2_LAYER_BANS` violations, zero `>= 8`-line clone violations, `data/public_am/` manifest untouched).
*   **Targeted Enrichment & Benchmark Suites:**
    *   `uv run pytest tests/grounding/test_structured_anchored_retrieval.py tests/verifier/test_unified_citation_v4.py tests/service/test_doc_enrichment_and_steward_control.py tests/modeling/test_compact_ont_enrichment_handoff.py -v`
    *   Quantitative acceptance bars: blind-spot retrieval `recall@8 >= 0.85`, Gate `V4` citation pass rate `== 1.0`, PII/placeholder leak count `== 0`, offline A/B Stage-3 structural checks passing (`isin_cd`/`iss_lei` Tier-1 BKs, `Security`/`Issuer` split, hidden Links, `sat_proxy_ballot_pii`, `ref_*` enums), `SCEN-04` and Wave-1 -> Wave-2 lock tests green.
*   **Full Python Test Suite:**
    *   `uv run pytest tests/ -m "not live_provider" -v`
*   **Static Analysis, Linting & Security Scan:**
    *   `uv run ruff check src tests scripts`
    *   `uv run mypy src`
    *   `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/`
*   **Web Workbench Contract & Build Verification:**
    *   `bun run --cwd web codegen; git diff --exit-code web/src/api/types.generated.ts`
    *   `bun run --cwd web typecheck`
    *   `bun run --cwd web lint`
    *   `bun run --cwd web build`
    *   `bun run --cwd web test`

--------------------------------------------------------------------------------

*Drafted with EGM*
