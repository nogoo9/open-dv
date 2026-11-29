# Open-DV Ontology Grounding User Guide (`opendv.grounding`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Designs:** [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) · [`unstructured-ontology-grounding-and-step4-unification.md`](../../designs/unstructured-ontology-grounding-and-step4-unification.md) · **Full CLI Reference:** [`docs/16-cli-reference.md`](../../16-cli-reference.md)

The Open-DV Ontology Grounding Engine (`src/opendv/grounding/`) maps profiled tabular columns, value shapes, structural checksums, unstructured documents (`.pdf`, `.docx`, `.md`, `.txt`), embedded document tables, and steward notes onto canonical **FIBO Pack v2** (`master_2026Q3`: `2,240` classes, `767` properties, `942` individuals), custom **YAML domain glossaries**, persistent **project glossaries**, and multi-wave overlays (`CompositeKnowledgeSource` / `OverlayKnowledgeSource`)—computing calibrated confidence intervals, distinguishing genuine out-of-vocabulary domain concepts (`Path B1` / `SCEN-04`) from technical surrogates and ETL audit columns (`NO_MATCH`), minting tamper-evident `GroundingReceipt`s, and projecting safe `OntologyDelta`s into `GraphAOntology`.

## Table of Contents

1. [Big Picture: Platform Flow, Modes, Actors & Expected Outcomes](#1-big-picture-platform-flow-modes-actors--expected-outcomes)
2. [Choosing Your Workflow](#2-choosing-your-workflow)
3. [Prerequisites & Setup](#3-prerequisites--setup)
4. [Complete Configuration & Parameter Reference](#4-complete-configuration--parameter-reference)
5. [Step-by-Step Worked Examples (Concrete Inputs & Outputs)](#5-step-by-step-worked-examples-concrete-inputs--outputs)
6. [Privacy, PII Containment & Anti-Tamper Receipt Governance](#6-privacy-pii-containment--anti-tamper-receipt-governance)
7. [Troubleshooting Common Errors & Error Codes](#7-troubleshooting-common-errors--error-codes)

---

## 1. Big Picture: Platform Flow, Modes, Actors & Expected Outcomes

### 1.1 Where `opendv.grounding` Sits & Its Responsibility

Open-DV enforces a strict **5-Layer architecture**:

```text
Layer 5: cli / api           (Typer CLI: opendv ontology ground|fibo-sync|fibo-qa, project settings set --glossary & FastAPI REST)
   │
Layer 4: service             (Agentic Orchestrator, ParsingService Doc Bridge, 4-Step Projection, MCP ground_columns & ground_documents, FiboPackOps)
   │
Layer 3: agents | modeling   (Unified Step-4 MCP harnesses: agy --sandbox, claude-cli, claude, gemini; peer DV 2.0 modeling engine in Step 6)
   │
Layer 2b: sources | parsing  (Tabular connectors capturing ColumnShapeStats; ParsedDocumentIR & DocumentMap from .pdf/.docx/.md/.txt)
   │
Layer 2a: grounding          <── THIS COMPONENT: src/opendv/grounding/ (Structured + Unstructured Engines, Kernel & Providers)
   │
Layer 1: models              (GroundingRequest/Response, DocumentGroundingInput/Result, DocumentCitationRef, GroundingReceipt, OntologyDelta)
```

End-to-end across **Steps 1–7**, `opendv.grounding` bridges structured and unstructured source inspection (`Steps 2–3`) and ontology construction (`Steps 4–5`) before Data Vault 2.0 modeling (`Step 6`):

```mermaid
flowchart LR
    S23["Steps 2-3: Tabular Shapes + ParsedDocumentIR<br/>(ColumnShapeStats, DocumentBlock Tables & PII Spans)"] --> G02["Layer 2a Symbolic Core<br/>(ColumnGroundingEngine & UnstructuredGroundingEngine)"]
    KS["KnowledgeSource SPI<br/>(Composite: Project Glossary + FIBO Pack v2 / Overlay)"] --> G02
    G02 --> FAST{"Tabular Fast-Path or<br/>Doc / MCP Call?"}
    FAST -->|"Tabular fast-path"| FIN["Logit-Normal / document_evidence CI<br/>& <= 3 Choices (k90)"]
    FAST -->|"Ambiguous cols & mode=agentic"| ORCH["Layer-4 Orchestrator<br/>(PII-Safe Batched Rerank + 1-Retry Rescue)"]
    FAST -->|"Document / MCP ground_* /<br/>deterministic_only"| FIN
    ORCH --> FIN
    FIN --> OUT["GroundingResponse + GroundingReceipt<br/>-> GraphAOntology (Steps 4-5) -> Step 6 Modeling"]
```

- **What `opendv.grounding` owns:** Modality-neutral lexical indexing (`LexicalIndex`), Logit-Normal fusion and uncertainty calibration (`calibration.py`), domain-neutral checksum/format validators (`validators.py`), pre-masking column shape profiling (`profiler.py`), synchronous 3-stage tabular grounding (`ColumnGroundingEngine`), PII-safe unstructured document mention & embedded-table extraction/grounding (`UnstructuredGroundingEngine`), ordered provider composition (`CompositeKnowledgeSource`), multi-wave/in-run ontology composition (`OverlayKnowledgeSource`), and reference providers (`FiboKnowledgeSource`, `GlossaryKnowledgeSource`).
- **What collaborating layers own:**
  - **Layer 2b (`src/opendv/sources/` & `src/opendv/parsing/`):** `sources/` extracts `shape_samples=200` before masking across CSV, Parquet, SQLite, DuckDB, Excel, and Databricks UC; `parsing/` extracts `ParsedDocumentIR` and `DocumentMap` across `.pdf`, `.docx`, `.md`, and `.txt`.
  - **Layer 4 (`src/opendv/service/`):** Persists `rev_kind="project_glossary"` revisions in `project.sqlite`, composes `ProjectGraphASource` (including uncommitted in-run `staged_candidate` concepts to prevent `AP-11` duplicates) with project glossaries and FIBO, runs agentic tabular reranking (`_grounding_orchestrator.py`, `_grounding_reranker.py`), enforces `<= 64 KB` Step-4 MCP `ground_columns` & `ground_documents` over `JobMcpBroker`, projects responses into `GraphAOntology`, mints `column`, `table_anchor`, `document_concept`, and `document_table` `GroundingReceipt`s, and executes pure-JSON `fibo_pack_ops.py` sync/repin audits.
  - **Layer 3 (`src/opendv/agents/`):** Connects all four Step-4 harnesses (`agy --sandbox`, `claude-cli`, `claude`, `gemini`) to `JobMcpBroker` over StreamableHTTP so `@ontology-first-mate` calls the same `ground_columns` / `ground_documents` tools regardless of provider.
  - **Build-Time Tooling (`scripts/`):** Compiles upstream EDM Council FIBO OWL/TTL releases (`scripts/vendor_fibo.py`) and runs 5-fold OOF calibration (`scripts/calibrate_fibo_grounding.py`).

---

### 1.2 Internal Grounding Execution Stages (`G0`–`G6`)

| Stage | Where It Runs | What Happens Inside |
| :---: | :--- | :--- |
| **`G0`** | `sources/`, `parsing/` & `grounding/` | Captures `ColumnShapeStats` before masking (sentinels `""`, `"N/A"`, `"NA"`, `"NONE"`, `"NULL"`, `"UNKNOWN"`, `"TBD"`, `"-1"`, `"-2"`; strict code-only `observed_enum_values`; `pii_suppressed=True` min/max clearing on PII); extracts candidate unstructured mentions and `DocumentBlock(kind="table")` headers (`extract_document_candidates`) while excluding raw PII spans detected via shared `find_pii_spans`. |
| **`G1`** | `structured/engine.py` | Evaluates table-level anchor hypotheses (`TableAnchorCandidate`: `entity`, `agreement`, `event_occurrence`, `party_role` — skipped on flat glossaries without penalizing completeness) and provisional intra-table `ColumnPair`s (`amount_currency`, `effective_interval`, `composite_key`, `alternative_keys`). |
| **`G2`** | `structured/`, `unstructured/` & `providers/` | Pre-screens unambiguous ETL/SCD2 metadata (`load_end_dts`, `is_current`, non-PK `batch_id`), recalls lexical hits (`LexicalIndex`) + value/checksum/pattern hits (`match_values_or_mentions`) for columns, mentions, and embedded document table headers, runs backend axiom checks (`evaluate_structured_candidates`) for columns, and reconciles `paired_columns`. |
| **`G3`** | Layer-2a Fast-Path or Layer-4 Orchestrator | Columns passing fast-path gates (`p >= 0.95`, `CI width <= 0.12`, `sigma_eff <= 0.65`, `sigma_disagree <= 0.25`, `0` vetoes, checksum corroboration) finish symbolically (`symbolic_fast_path`). Remaining tabular candidates enter bounded `<= 25`-col LLM batches + at most 1 rescue pass (`agentic`), or skip LLM cleanly under MCP (`symbolic_only`), unstructured-only grounding, or `deterministic_only`. |
| **`G4`** | `kernel/calibration.py` & `unstructured/engine.py` | **Tabular:** Fuses observed channels (`lex`, `surface`, `shape_range`, `anchor`, `agent`) via softmax with null hypothesis $P(\varnothing)$ and computes Logit-Normal $[L_i, U_i]$ bounds + `technical_surrogate` triage. **Unstructured:** Scores via `DocumentCalibrationParams` (`w_lex`, `w_ctx`, `w_corr`, `w_margin`) and `evidence_channel="document_evidence"`, flagging repeating body concepts (`>= 2` pages or headings/tables) as `is_scen04_candidate` without coercing document tables into physical `table_bindings` (`DV-COL-001`). |
| **`G5`** | `service/` (Step 4–5) | For MCP `ground_columns` / `ground_documents` and Discovery runs, mints `server_verified` `GroundingReceipt`s in `project.sqlite` (`column`, `table_anchor`, `document_concept`, `document_table`), validates raw `DocumentCitationRef` substrings against immutable `PageSlice.canonical_text` (`Gate V4`), and executes deterministic projection / delta staging (`GraphAOntology` `OntologyDelta`s + `ClarificationQuestion`s + locked Hub/Link protection). |
| **`G6`** | `service/fibo_pack_ops.py` | At upgrade time (`fibo-sync`), verifies Pack v2 integrity, audits existing project URIs across 3 drift tiers, and safely repins deprecated URIs (`--apply-repin`) preserving receipts strictly on verified matching tuples (`(old_uri, table_id, schema_fingerprint)` or verified document citation digests). |

---

### 1.3 Execution Modes, Actors & Expected Outcomes

| Actor / Mode | `execution_mode_used` | LLM Calls? | Receipt Minting | Best Used For |
| :--- | :--- | :---: | :--- | :--- |
| **Fast-Path Column / Doc Symbolic** (`cusip`, `lei`, strong exact matches, `--doc`) | `symbolic_fast_path` / `deterministic_only` | **0** | Yes (in Step-4 project runs) | Standardized identifiers, custom glossaries, and deterministic mention/table grounding over `.pdf`/`.docx`/`.md`/`.txt`. |
| **Agentic Standalone / REST** (`opendv ontology ground`, `POST /api/v1/ontology/ground`) | `agentic_reranked` *(default on non-fast-path cols)* | Bounded `<= 25`-col batches (+1 rescue max) | Project runs only | Shorthand column names (`maturity_ext_flg`, `cust_nm_full`), ambiguous acronyms, and domain nuances (alongside optional `--doc` paths). |
| **Step-4 Discovery Coordinator** (`@ontology-first-mate` via MCP `ground_columns` & `ground_documents` on `agy --sandbox`, `claude-cli`, `claude`, `gemini`) | `symbolic_fast_path` / `symbolic_only` | **0 nested calls** (caller IS the coordinator LLM) | **Yes** (`grounding_receipt_id` stored in `project.sqlite`) | Full Step-4 -> Step-5 `GraphAOntology` construction with Wave overlays, persistent `project_glossary`, in-run `AP-11` dedupe, and `.opendv.zip` safety. |
| **Audited Deterministic Opt-Out** (`--mode deterministic_only --skip-reason "..."`) | `deterministic_only` | **0** | Optional in project mode | Air-gapped CI checks, reproducible calibration audits, and standalone `--doc` / `--input` runs. |

#### Output Statuses & Expected Outcomes
Every grounded column returns `ColumnGroundingResult` (`status` + `no_match_category` / `review_reason`), and every grounded document returns `DocumentGroundingResult` (`readiness_status`, `unapproved_scan_pages`, `mentions: list[DocumentMentionGroundingResult]`, `embedded_tables: list[DocumentTableGroundingResult]`):
- **`MATCHED`:** High confidence ($p_1 \ge 0.65$, $L_1 \ge 0.45$; for columns also $P(\varnothing) < 0.25$, $n_{\text{eff}} > 0$, $k^* = 1$). Carries `suggested_predicate` (`skos:exactMatch` or `skos:closeMatch`; `skos:relatedMatch` never auto-promotes to `Path A`).
- **`AMBIGUOUS`:** Needs human steward or coordinator review; tabular `review_reason` states why (`unverified_masked_values`, `elevated_null_probability`, `competing_candidates`, `wide_confidence_interval`, or `close_match_nuance`). Includes up to `3` ranked choices (`k90`) and plain-language `steward_summary`.
- **`NO_MATCH`:** Unmatched candidate. For columns, `no_match_category` classifies the reason (`system_audit_metadata`, `technical_surrogate`, `insufficient_evidence`, `below_threshold`, or `out_of_vocabulary_domain`). For unstructured mentions and embedded tables, `is_scen04_candidate=true` marks repeated/heading/table domain terms missing from committed concepts as structured `Path B1` / `SCEN-04` Hub candidates anchored strictly via `source_citations` (`table_bindings=[]`).
- **Document Readiness (`readiness_status`):** Reports `"READY"`, `"PARTIAL_SCAN_UNAPPROVED"` (lists `unapproved_scan_pages`), or `"METADATA_ONLY_BINARY_ABSENT"` (metadata-only summary after `.opendv.zip` import without local binary).

---

## 2. Choosing Your Workflow

| Workflow | Command / Entry Point | Requires Project DB? | Supports Custom Glossaries? | Output Format |
| :--- | :--- | :---: | :---: | :--- |
| **Standalone Ad-Hoc Grounding** | `opendv --json ontology ground --input req.json` | No | Yes (`--knowledge-source glossary`) | `GroundingResponse` JSON or plain-text table |
| **Standalone Document Grounding** | `opendv --json ontology ground --doc policy.pdf` | No | Yes (`--glossary ...`) | `GroundingResponse.documents` mentions, tables & citations |
| **Project Profile & Doc Grounding** | `opendv --json ontology ground --project <id>` | Yes (`.opendv/projects/<id>/`) | Yes (`project settings set --glossary` or `--glossary`) | `GroundingResponse` over `SourceProfile[]` & attached docs |
| **Full Step-4 -> Step-5 Discovery** | `opendv ontology construct --project <id> --wait` | Yes (writes `GraphAOntology` + receipts) | Via `CompositeKnowledgeSource` (project glossary + FIBO) | `GraphAOntology` revision with `GroundingReceipt`s |
| **Read-Only FIBO Concept Search** | `opendv --json ontology fibo-qa --query "..."` | Optional (`--project`) | FIBO Pack v2 only | `FiboQueryResp` (`PATH_A1` / `PATH_A2` scores) |
| **Pack Install & Drift Repin** | `opendv --json ontology fibo-sync --pack-file ... --check-project <id>` | Required for `--check-project` | FIBO Pack v2 only | `FiboSyncResp` + 3-tier `FiboProjectDriftReport` |

### Quick Rule of Thumb
- Use **`opendv ontology ground --input ...`** or **`--doc ...`** (or combine `--input` + `--doc`) to ground ad-hoc JSON table schemas, unstructured documents, or custom YAML glossaries without creating `.opendv/`.
- Use **`opendv project settings set --project <id> --glossary <path>`** + **`opendv ontology construct --project <id> --wait`** when running the full 7-Step Open-DV pipeline (Stage 4 composes your persisted glossary with FIBO, grounds both tables and attached documents, mints server-verified `GroundingReceipt`s, and commits `GraphAOntology` safely).
- Use **`opendv ontology fibo-sync`** whenever installing a newer compiled FIBO Pack v2 file or auditing an older Wave-1/Wave-2 project after upgrading FIBO.

---

## 3. Prerequisites & Setup

### Deterministic / Glossary / Offline Usage (Zero LLM Keys)

```bash
# Install dependencies and verify unified CLI & bundled FIBO Pack v2
uv sync
uv run opendv --json doctor
```

By default, `FiboKnowledgeSource` loads the bundled **FIBO Pack v2** (`src/opendv/grounding/providers/fibo/fibo-core-pack.json`, `master_2026Q3`) and calibrated parameters (`fibo_calibration.json`). To point to an alternative verified local Pack v2 JSON file, pass `--fibo-pack <path>` or set:

```bash
export OPENDV_FIBO_PACK_PATH=/path/to/fibo-master_2026Q3-68a3a1cd.json
```

### Agentic Mode Usage (Default `mode="agentic"`)

Standalone `opendv ontology ground` defaults to `agentic` mode for non-fast-path columns. Configure an agent harness provider and secret before running without `--mode deterministic_only`:

```bash
uv run opendv --json settings set --harness-provider agy
uv run opendv secrets set ANTHROPIC_API_KEY --prompt
```

> **Flag Placement Rule:** Global flags (`--json`, `--api-url`, `--env-first`) always precede the `ontology` group: `uv run opendv --json ontology ground ...`. Notice `opendv ontology fibo-sync` is strictly local/in-process and rejects `--api-url` (`exit 2`).

---

## 4. Complete Configuration & Parameter Reference

### 4.1 CLI Commands & Flags (`opendv ontology` & `project settings set`)

| Subcommand | Flag | Choices / Type | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| **`ontology ground`** | `--project` | `str` | `None` | Project ID whose attached `SourceProfile`s & docs to ground (mutually exclusive with `--input` and `--doc`). |
| | `--input` | Path to JSON | `None` | Serialized `GroundingRequest` JSON file (mutually exclusive with `--project`; combinable with `--doc`). |
| | `--doc` | Repeatable path (`.pdf`, `.docx`, `.md`, `.txt`) | `[]` | Unstructured document path(s) for standalone or mixed `--input` grounding (mutually exclusive with `--project`). |
| | `--knowledge-source` | `fibo \| glossary` | `None` | Selects FIBO Pack v2 or YAML glossary; omitted defaults to `glossary` when `--glossary` is set, else `fibo`. |
| | `--fibo-pack` | Path to JSON | `None` | Custom Pack v2 JSON file (overrides bundled pack). |
| | `--glossary` | Path to YAML | `None` | YAML glossary file (**required** with `--knowledge-source glossary`; **forbidden** with `--knowledge-source fibo`). |
| | `--mode` | `agentic \| deterministic_only` | `None` (`agentic` on `GroundingPolicy`) | Overrides request `policy.mode`. |
| | `--skip-reason` | Non-blank `str` | `None` | **Required** non-blank audit rationale when `--mode deterministic_only`; **forbidden** under `agentic`. |
| **`project settings set`** | `--project` | `str` (**required**) | — | Project ID whose persisted settings or glossary to update. |
| | `--glossary` | Path to YAML | `None` | Workspace-safe YAML glossary file (`<= 2 MB`) persisted via `rev_kind="project_glossary"`. |
| | `--glossary-label` | `str` | `None` | Optional display label stored alongside the project glossary. |
| | `--clear` | Repeatable field choice (incl. `glossary`) | `[]` | Clears nullable project settings fields or removes the active `project_glossary`. |
| **`ontology fibo-sync`** | `--pack-file` | Path to JSON | `None` | Compiles-nothing pure-JSON verification and atomic installation into `<OS_USER_STATE>/opendv/packs/fibo/`. |
| | `--tag` | `str` | `None` | Pack version tag label for `--pack-file` install or pack selection during `--check-project`. |
| | `--check-project` | `str` | `None` | Audits committed FIBO `ExternalMapping`, `ConceptAttribute`, `OntologyRelationship`, and `OntologyEnumeration` URIs against installed pack. |
| | `--apply-repin` | flag | `false` | Applies non-breaking `deprecated_with_replacement` repins cleanly via CAS deltas (requires `--check-project`). |
| **`ontology fibo-qa`** | `--query` | `str` (**required**) | — | Natural-language or term query against `LexicalIndex`. |
| | `--project` | `str` | `None` | Optional project context querying `CompositeKnowledgeSource` (active project glossary + FIBO Pack v2). |
| | `--namespace` | `str` | `None` | Optional module/namespace filter. |
| | `--top-k` | `int` | `10` | Maximum matches returned (`PATH_A1` $\ge 0.65$, `PATH_A2`). |

### 4.2 REST API (`POST /api/v1/ontology/ground`)

When running `opendv serve` (`127.0.0.1:8420`), CLI callers passing `--api-url` or web clients invoke `POST /api/v1/ontology/ground`:
- **Request Body (`OntologyGroundReq`):** Accepts `request` (`GroundingRequest`), `project_id`, `doc_paths` (local document paths for standalone or mixed grounding; invalid when combined with `project_id`), `knowledge_source`, `fibo_pack`, `glossary_path`, and `policy` (`max_tables <= 50`, `max_columns <= 500`).
- **Concurrency & Payload Guards:** Bounded by `asyncio.Semaphore(4)` on FastAPI `app.state`.
- **Path Containment Security:**
  - Non-loopback requests with non-null `fibo_pack`, `glossary_path`, or non-empty `doc_paths` fail closed with **`403 LOOPBACK_ORIGIN_FORBIDDEN`**.
  - Loopback `fibo_pack` / `glossary_path` assets are checked by `enforce_grounding_asset_path` against `[workspace_root, state_dir / "packs" / "fibo"]` (or `OPENDV_WORKSPACE_ROOTS`), rejecting UNC/ADS/reserved/`..`/symlinks (`400 SYNTAX_INVALID_ARGUMENT`), missing files (`404 RESOURCE_NOT_FOUND`), and size limits (`fibo_pack <= 4 MB`, `glossary <= 2 MB`).
  - Loopback `doc_paths` are validated by `enforce_grounding_asset_path` and opened through `ParsingService.parse_document` (`O_NOFOLLOW` and `DEFAULT_MAX_SOURCE_BYTES`).

### 4.3 Step-4 MCP Tools (`ground_columns` & `ground_documents`)

During Step-4 `ontology construct`, `JobMcpBroker` exposes both synchronous grounding tools across all four harnesses (`agy --sandbox` via `.agents/mcp_config.json`, `claude-cli`, `claude` SDK, and `gemini` SDK), with project ID bound server-side on `BrokerToolContext`:
- **`ground_columns`:**
  - **Parameters:** `table_ids: list[str] | None`, `column_offset: int = 0` (single-table scope required if `> 0`), `steward_notes: dict[str, str] | None` (`"global"` / `"table"` / `"table.column"` keys), `max_choices: int = 3`.
  - **5-Stage `<= 64 KB` Payload Cascade:** Preserves budget fit by (1) dropping `runner_ups`, (2) truncating `steward_summary` to 160 chars, (3) omitting `suggested_deltas`, (4) paginating excess tables into `truncated_table_ids`, and (5) paginating wide single tables via `next_column_offset`.
- **`ground_documents`:**
  - **Parameters:** `doc_ids: list[str] | None`, `mention_offset: int = 0` (requires single-document scope when `> 0`), `steward_notes: dict[str, str] | None`, `max_choices: int = 3`.
  - **Same `<= 64 KB` Pagination Contract:** Paginates excess documents via `truncated_doc_ids` and single-document mentions via `next_mention_offset`, strips raw PII before emitting `DocumentCitationRef` spans, and folds candidates against both committed concepts and uncommitted in-run `staged_candidate` concepts to prevent `AP-11` duplicates.
  - **Fail-Closed Auth & Isolation:** Any Step-4 broker turn lacking `role_token` fails closed with `AGENT_NOT_CONFIGURED`; Step 6 (`role_kind="none"`) runs with zero MCP broker tools.

### 4.4 `GroundingRequest` & `GroundingPolicy` Fields (`--input req.json`)

| Object | Field | Type / Bounds | Default | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **`GroundingRequest`** | `tables` | `list[TableEvidence]` | **Required** | Bounded `1..50` tables (`<= 500` total columns; unique `(table_id or table_name)`). |
| | `global_steward_notes` | `list[str]` (`<= 20`, each `<= 4000` chars) | `[]` | Domain hints sanitized inside prompts (raw PII stripped cleanly). |
| | `policy` | `GroundingPolicy` | `GroundingPolicy()` | Mode, threshold, CI level, and context switches. |
| **`TableEvidence`** | `table_name` / `table_id` | `str` / `str \| null` | Required / `null` | Table identifier and optional canonical `src:table` ID. |
| | `columns` | `list[ColumnEvidence]` | **Required** | Column metadata, types, and bounded samples (`<= 200` values per col). |
| **`ColumnEvidence`** | `column_name` / `data_type` | `str` / `str` | **Required** | Physical column name and SQL/logical type. |
| | `sample_values` | `list[Any]` (`<= 200`) | `[]` | Sample literals (or `<MASKED_PII>`/`<PII:16hex>` tokens); masked BEFORE any LLM call. |
| | `precomputed_shape` | `ColumnShapeStats \| null` | `null` | Pre-masking Step-2 shape stats (`profiled_non_null_count`, `structural_patterns`, `pii_suppressed`, `surrogate_kind`). |
| | `is_pk`, `pk_ord`, `fk_ref`, `nullable`, `null_ratio`, `distinct_count_est`, `pii_tags`, `steward_note` | Struct metadata | Defaults | Structural signals; note externally masked columns (`sample_values=["<MASKED_PII>"]` with `precomputed_shape=null`) yield $n_{\text{eff}} = 0$ and block auto-promotion (`review_reason="unverified_masked_values"`). |
| **`GroundingPolicy`** | `mode` | `"agentic" \| "deterministic_only"` | `"agentic"` | Execution mode (`skip_reason` mandatory for `"deterministic_only"`). |
| | `max_choices` | `int >= 1` | `3` | Maximum ranked candidates (`min(max_choices, k90)`). |
| | `cumulative_mass_target` | `float` `(0, 1]` | `0.90` | Posterior mass target for `k90` selection. |
| | `ci_level` | `float` `(0, 1)` | `0.90` | Logit-Normal two-sided confidence interval level. |
| | `no_match_threshold` | `float` `[0, 1]` | `0.65` | Null probability $P(\varnothing)$ cutoff for `NO_MATCH`. |
| | `enable_table_context` | `bool` | `true` | Enables/disables table anchor & sibling `anchor` channel alignment. |

### 4.5 Domain-Neutral YAML Glossary Format (`--knowledge-source glossary`)

YAML glossaries (`<= 2 MB`, YAML aliases/anchors forbidden via `SafeLoader`) support both flat dictionaries (just `label`, `definition`, `aliases`) and structured domain models:

```yaml
version: 1
terms:
  customer:
    label: Customer
    definition: Subscribing commercial organization or individual tenant billed for SaaS services.
    aliases: ["Account Holder", "Tenant"]
    kind: entity                    # entity | event | identifier | attribute | code | relationship
    expected_type: string
  customer_id:
    label: Customer ID
    definition: Canonical enterprise identifier uniquely designating a subscribing customer.
    kind: identifier
    domain_entity: customer
    identifies: customer
    identifier_scope: enterprise_sor  # global_standard | enterprise_sor | local_source
    expected_type: string
    pattern: "^CUST-[0-9]{4,10}$"     # Validated against ReDoS hazards
  iso_currency_code:
    label: Currency Code
    definition: Three-letter ISO 4217 settlement currency code for invoice amounts.
    kind: code
    domain_entity: billing_invoice
    expected_type: string
    allowed_values: ["USD", "EUR", "GBP", "CAD", "JPY"]
  billed_to_customer:
    label: Billed To Customer
    definition: Relationship linking a billing invoice to the responsible customer entity.
    kind: relationship                # Maps to entry_kind="object_property" (not a table anchor)
    domain_entity: billing_invoice
    target_entity: customer
    expected_type: string
```

Optional `pii_category_hint` (e.g., `"EMAIL"`, `"SSN"`) triggers orthogonal `PII_ISOLATION` protection cleanly during projection even on non-FIBO glossaries.

### 4.6 Calibrated FIBO Defaults & Benchmark Verification

[`src/opendv/grounding/providers/fibo/fibo_calibration.json`](../../../src/opendv/grounding/providers/fibo/fibo_calibration.json) stores the empirical scalars fit over `190` public-dataset columns (`seed=20261126`, 5-fold table-grouped `GroupKFold`, `130` dev / `60` held-out across `FDIC`, `FRED/ECB`, `GLEIF`, `ISDA/OTC`, `NO_MATCH`, `OpenFIGI`, and `SEC EDGAR 13F/XBRL`):

| Parameter / Metric | Fitted Value / Verified Result | Meaning |
| :--- | :--- | :--- |
| **`T` / `s_null_base` / `gamma_null` / `c_cal`** | `0.5` / `-1.22` / `0.1` / `2.95` | Softmax temperature, null prior base, channel null slope, and 90% CI scale factor. |
| **`channel_weights`** | `lex=2.2`, `surface=2.4`, `shape_range=1.8`, `anchor=1.1`, `agent=2.0` | Multi-modal log-odds channel weights. |
| **Held-Out Accuracy (`n_heldout=60`)** | `top1_acc=0.9615`, `top3_recall=0.9808`, `overall_acc=0.95` | Positive top-1, top-3 recall, and combined accuracy including abstentions. |
| **Calibration, B1 & Abstention** | `abstain_ECE=0.0332`, `ci90_coverage=0.931`, `path_b1_f1=0.8571`, `no_match_f1=0.875` | 10-bin calibration error, 90% interval coverage, and `NO_MATCH` / `Path B1` F1. |
| **Gate Sanity** | `cusip_fast_path_ok=true`, `starter_packs_ok=true` | Verifies CUSIP fast-path and all `8` Asset Management starter packs score $\ge 0.6500$. |

#### Unstructured Document Grounding Defaults (`DocumentCalibrationParams`)

Unstructured mentions and embedded document table headers use [`DocumentCalibrationParams`](../../../src/opendv/models/grounding_spi.py) (`evidence_channel="document_evidence"`) rather than SQL tabular `shape_range` calibration:

| Parameter | Default | Role |
| :--- | :---: | :--- |
| `w_lex` / `w_ctx` / `w_corr` / `w_margin` | `0.65` / `0.15` / `0.10` / `0.10` | Convex weights combining lexical match, surrounding context overlap, page/section corroboration, and runner-up margin. |
| `exact_threshold` / `exact_margin_min` | `0.85` / `0.15` | Minimum score & top-vs-second margin for `skos:exactMatch` (`close` otherwise). |
| `matched_point_min` / `matched_lower_min` / `ambiguous_point_min` | `0.65` / `0.45` / `0.35` | `MATCHED` and `AMBIGUOUS` classification cutoffs (`NO_MATCH` below `0.35`). |
| `scen04_body_min_occurrences` | `2` | Minimum distinct pages (or heading/table presence) to flag an unmatched domain term as `is_scen04_candidate=true`. |
| `base_half_width` / `corroboration_shrink` | `0.18` / `0.04` | Confidence interval half-width & tightening per corroborating occurrence. |
| `max_mentions_per_doc` / `max_mentions_per_page` / `max_tables_per_doc` | `200` / `40` / `50` | Deterministic extraction caps per document and page. |

---

## 5. Step-by-Step Worked Examples (Concrete Inputs & Outputs)

### 5.1 Standalone FIBO Grounding (`opendv ontology ground --input`)

Save a UTF-8 JSON file (without BOM) named `holdings_req.json`:

```json
{
  "tables": [
    {
      "table_name": "holdings_13f",
      "steward_notes": ["Quarterly institutional 13F securities holdings report."],
      "columns": [
        {
          "column_name": "cusip",
          "data_type": "VARCHAR(9)",
          "is_pk": true,
          "pk_ord": 1,
          "nullable": false,
          "sample_values": ["037833100", "594918104", "02079K305", "67066G104"]
        },
        {
          "column_name": "custodian_lei",
          "data_type": "VARCHAR(20)",
          "nullable": false,
          "sample_values": ["7LTWFZYICNSX8D621K86", "5493006KMX1VFTPYPW14", "851WYGNLUQLFZBSYGB56"]
        },
        {
          "column_name": "market_value_usd",
          "data_type": "DECIMAL(18,2)",
          "nullable": false,
          "sample_values": ["1250000.00", "842150.50", "910200.00"]
        },
        {
          "column_name": "ccy_cd",
          "data_type": "CHAR(3)",
          "nullable": false,
          "sample_values": ["USD", "USD", "EUR", "GBP"]
        },
        {
          "column_name": "customer_email",
          "data_type": "VARCHAR(120)",
          "pii_tags": ["EMAIL"],
          "sample_values": ["<MASKED_PII>", "<MASKED_PII>", "<MASKED_PII>"]
        },
        {
          "column_name": "etl_run_digest",
          "data_type": "VARCHAR(64)",
          "nullable": false,
          "sample_values": ["20261127_run_01", "20261127_run_02"]
        }
      ]
    }
  ]
}
```

Run deterministically (for offline verification) or omit `--mode deterministic_only` to engage agentic reranking on ambiguous columns:

```bash
# Deterministic audit mode (zero LLM calls)
uv run opendv ontology ground \
  --input holdings_req.json \
  --mode deterministic_only \
  --skip-reason "documentation_walkthrough"

# Machine-readable JSON output
uv run opendv --json ontology ground \
  --input holdings_req.json \
  --mode deterministic_only \
  --skip-reason "documentation_walkthrough"

# Agentic mode (default; uses configured harness for shorthand/ambiguous columns)
uv run opendv --json ontology ground --input holdings_req.json --mode agentic
```

**Observed plain-text output (`deterministic_only`):**

```text
source=fibo-core version=2.0.0 mode=deterministic_only
Column                        | Status    | Top Match                                                                                  | Confidence / CI     
------------------------------+-----------+--------------------------------------------------------------------------------------------+---------------------
holdings_13f.cusip            | MATCHED   | Committee on Uniform Securities Identification Procedures (CUSIP) number (skos:exactMatch) | 1.000 [0.985, 1.000]
holdings_13f.custodian_lei    | AMBIGUOUS | legal entity identifier (skos:closeMatch)                                                  | 0.990 [0.367, 1.000]
holdings_13f.market_value_usd | AMBIGUOUS | market value (skos:closeMatch)                                                             | 0.279 [0.002, 0.988]
holdings_13f.ccy_cd           | AMBIGUOUS | currency (skos:closeMatch)                                                                 | 0.921 [0.004, 1.000]
holdings_13f.customer_email   | AMBIGUOUS | customer identifier (skos:closeMatch)                                                      | 0.477 [0.003, 0.997]
holdings_13f.etl_run_digest   | NO_MATCH  | system_audit_metadata                                                                      | null=1.000          
```

Notice what `--json` also reveals on `holdings_13f`:
- `cusip` hits the `cusip: 1.0` structural validator, resolves `identified_entity_uri: .../Security`, `standard_authority: "CUSIP"`, `point=0.9996`, `lower=0.9851`, and selects `MATCHED` (`logit_normal_matched`).
- `paired_columns` automatically groups `[{"kind": "amount_currency", "columns": ["market_value_usd", "ccy_cd"]}]`.
- `customer_email` (`sample_values=["<MASKED_PII>", ...]`, no `precomputed_shape`) keeps $n_{\text{eff}} = 0$ and flags `review_reason: "unverified_masked_values"` so masked values never auto-promote without verification.
- `etl_run_digest` is filtered cleanly as `NO_MATCH` (`system_audit_metadata`, `null=1.000`).

And querying FIBO directly via `fibo-qa`:

```bash
uv run opendv --json ontology fibo-qa --query "CUSIP" --top-k 2
```

Returns deterministic normalized score `0.8816` (`PATH_A1`) for `Committee on Uniform Securities Identification Procedures (CUSIP) number` and `0.6104` (`PATH_A2`) for `CUSIP International Numbering System (CINS) number`.

---

### 5.2 Domain-Neutral Custom YAML Glossary Grounding

Ground a non-financial SaaS table (`billing_records.json`) against the bundled [`example_glossary.yaml`](../../../src/opendv/grounding/providers/glossary/example_glossary.yaml):

```json
{
  "tables": [
    {
      "table_name": "billing_records",
      "columns": [
        {
          "column_name": "invoice_id",
          "data_type": "VARCHAR(32)",
          "is_pk": true,
          "pk_ord": 1,
          "nullable": false,
          "sample_values": ["INV-2026-0001", "INV-2026-0002", "INV-2026-0003"]
        },
        {
          "column_name": "customer_id",
          "data_type": "VARCHAR(16)",
          "nullable": false,
          "fk_ref": "customers.customer_id",
          "sample_values": ["CUST-1001", "CUST-1002", "CUST-1003"]
        },
        {
          "column_name": "order_total_amount",
          "data_type": "DECIMAL(12,2)",
          "nullable": false,
          "sample_values": ["199.00", "450.50", "1299.99"]
        },
        {
          "column_name": "iso_currency_code",
          "data_type": "CHAR(3)",
          "nullable": false,
          "sample_values": ["USD", "EUR", "GBP"]
        },
        {
          "column_name": "subscription_status",
          "data_type": "VARCHAR(16)",
          "nullable": false,
          "sample_values": ["ACTIVE", "TRIALING", "PAST_DUE"]
        },
        {
          "column_name": "etl_run_digest",
          "data_type": "VARCHAR(64)",
          "nullable": false,
          "sample_values": ["run_001", "run_002"]
        }
      ]
    }
  ]
}
```

```bash
uv run opendv ontology ground \
  --input billing_records.json \
  --knowledge-source glossary \
  --glossary src/opendv/grounding/providers/glossary/example_glossary.yaml \
  --mode deterministic_only \
  --skip-reason "documentation_walkthrough"
```

**Observed plain-text output:**

```text
source=glossary version=1.0.0 mode=deterministic_only
Column                              | Status   | Top Match                             | Confidence / CI     
------------------------------------+----------+---------------------------------------+---------------------
billing_records.invoice_id          | MATCHED  | Invoice ID (skos:closeMatch)          | 0.989 [0.963, 0.997]
billing_records.customer_id         | MATCHED  | Customer ID (skos:closeMatch)         | 0.967 [0.895, 0.990]
billing_records.order_total_amount  | MATCHED  | Order Total Amount (skos:exactMatch)  | 0.950 [0.853, 0.984]
billing_records.iso_currency_code   | MATCHED  | Currency Code (skos:closeMatch)       | 0.994 [0.981, 0.998]
billing_records.subscription_status | MATCHED  | Subscription Status (skos:exactMatch) | 0.981 [0.941, 0.994]
billing_records.etl_run_digest      | NO_MATCH | system_audit_metadata                 | null=1.000          
```

---

### 5.3 Standalone & Mixed Document Grounding (`opendv ontology ground --doc`)

Ground an unstructured document directly with zero `.opendv/` project creation, or combine `--input` + `--doc` + `--glossary`:

```bash
# Standalone document grounding against FIBO Pack v2
uv run opendv ontology ground \
  --doc data/public_am/am_stewardship_domain_notes.md \
  --mode deterministic_only \
  --skip-reason "documentation_walkthrough"

# Mixed schema + document grounding against a custom YAML glossary (inferred)
uv run opendv --json ontology ground \
  --input billing_records.json \
  --doc policy.pdf \
  --glossary src/opendv/grounding/providers/glossary/example_glossary.yaml \
  --mode deterministic_only \
  --skip-reason "documentation_walkthrough"
```

**Observed plain-text output on `am_stewardship_domain_notes.md` (excerpt):**

```text
source=fibo-core version=2.0.0 mode=deterministic_only
document=doc-0-adf288b2 file=am_stewardship_domain_notes.md status=READY
  mention: Issuer | MATCHED | issuer | p1
  mention: policy | MATCHED | policy | p1
  mention: Investment Committee | AMBIGUOUS | managed investment | p1
  mention: ProxyBallot | NO_MATCH | - | p1
  mention: YieldCurve | AMBIGUOUS | share yield | p1
  mention: FinancialInstrument | MATCHED | financial instrument | p1
  mention: Security | MATCHED | security | p1
  mention: isin | MATCHED | international securities identification number | p1
  mention: cusip | AMBIGUOUS | Committee on Uniform Securities Identification Procedures (CUSIP) number | p1
  mention: exchange | MATCHED | exchange | p1
```

In `--json` output, each `DocumentGroundingResult` returns `readiness_status`, `unapproved_scan_pages`, normalized `mentions` (with exact page/char `DocumentCitationRef` spans filtered against PII), and `embedded_tables` (capturing caption, headers, and `is_scen04_candidate` without injecting physical `table_bindings`).

---

### 5.4 Project Grounding, Persistent Glossaries & Step-4 Discovery

Inside a project workspace, Step 2/3 profiling captures pre-masking tabular `ColumnShapeStats` and document `DocumentMap` indices once on attach. You can persist a project YAML glossary (`rev_kind="project_glossary"`) and compose it cleanly with FIBO Pack v2 (`CompositeKnowledgeSource`) plus prior/in-run concepts (`OverlayKnowledgeSource`):

```bash
# 1. Initialize project, persist a project glossary, and attach tabular + document sources
uv run opendv project init --project am_demo --namespace asset_management --starter-pack multi_asset_ibor
uv run opendv project settings set --project am_demo --glossary domain_glossary.yaml --glossary-label "AM Domain"
uv run opendv source attach --project am_demo --kind csv --uri data/public_am/sec_13f_holdings.csv
uv run opendv source attach --project am_demo --kind markdown --uri data/public_am/am_stewardship_domain_notes.md

# 2. Ground both attached tables and documents via standalone project preview or Step-4 Discovery
uv run opendv --json ontology ground --project am_demo
uv run opendv ontology construct --project am_demo --discovery-mode incremental_new --wait
```

Across **same-run and multi-wave (`incremental_new`) Discovery**:
- **`CompositeKnowledgeSource` composition:** Searches and scores against committed/in-run `GraphAOntology` -> persisted `project_glossary` -> FIBO Pack v2 (`fibo-qa --project am_demo` uses this same composite source). Clear the project glossary anytime with `opendv project settings set --project am_demo --clear glossary`.
- **Same-run `AP-11` deduplication (`staged_candidate`):** Calling MCP `ground_columns` followed by `ground_documents` in the same Step-4 run hydrates uncommitted staged tabular Hub concepts so matching document entities propose `AddSourceCitation` / `AddSynonym` on the staged concept rather than duplicate Hubs.
- **Wave-2 continuity & `ConceptMemorySpec`:** Indexes committed concepts (including `SCEN-04` doc-only concepts with `table_bindings=[]`), respects `PINNED` / `MUTED` memory directives, and bypasses Wave-1 folding cleanly on `--discovery-mode full_rebuild`.

---

### 5.5 FIBO Pack v2 Compilation, Local Installation & 3-Tier Drift Audit

Build-time (`scripts/vendor_fibo.py` — the sole script using `rdflib`) compiles EDM Council's `prod.ttl.zip` into canonical JCS Pack v2 JSON:

```bash
# Maintainer build-time update (downloads prod.ttl.zip or reads --offline-archive / --source-dir)
uv run python scripts/vendor_fibo.py --update-repo

# Or compile a standalone release artifact to custom output path
uv run python scripts/vendor_fibo.py --tag master_2026Q3 --out dist/fibo-master_2026Q3.json
```

At runtime (zero `rdflib`), operators install a precompiled Pack v2 JSON into user state and audit committed projects:

```bash
# 1. Verify JCS SHA-256 & Pack v2 schema, and install atomically into user packs dir
uv run opendv --json ontology fibo-sync --pack-file dist/fibo-master_2026Q3.json --tag master_2026Q3

# 2. Audit committed FIBO URIs in a project (read-only 3-tier report)
uv run opendv --json ontology fibo-sync --check-project am_demo

# 3. Auto-repin safe deprecated_with_replacement URIs (concepts, attributes, relationships, enumerations)
uv run opendv --json ontology fibo-sync --check-project am_demo --apply-repin
```

The 3 drift tiers in `FiboProjectDriftReport` are:
1. **`deprecated_with_replacement`:** Older FIBO URI is marked `deprecated=true` and appears in `replaces_uris` of an active target. `--apply-repin` emits `RepinExternalMapping`, `UpdateAttributeMetadata`, `UpdateRelationshipMetadata`, and `UpdateEnumerationMetadata` deltas—preserving server-verified receipt confidence only when the prior receipt matches `(old_standard_uri, table_id, schema_fingerprint)` and `concept.table_bindings`, else falling back to `lexical_score` (`grounding_receipt_id=null`).
2. **`removed_or_split`:** Bound FIBO URI is absent from the newer pack without a 1:1 replacement; flagged for steward review.
3. **`pack_sha256_mismatch`:** Active pack SHA-256 differs from the pack digest recorded at prior commit time (reported cleanly without silently rewriting project history).

---

### 5.6 Programmatic Python API (`opendv.grounding` & Layer-4 Orchestrator)

In-process callers can run purely synchronous symbolic grounding (`ColumnGroundingEngine` / `UnstructuredGroundingEngine`) or Layer-4 orchestration (`ground_columns_orchestrated`):

```python
from pathlib import Path
from opendv.grounding.kernel.composite import CompositeKnowledgeSource
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models import GraphAOntology
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    TableEvidence,
)
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.service.parsing_svc import ParsingService


def ground_synchronously_with_fibo() -> None:
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="sec_positions",
                columns=[
                    ColumnEvidence(
                        column_name="cusip",
                        data_type="VARCHAR(9)",
                        is_pk=True,
                        nullable=False,
                        sample_values=["037833100", "594918104"],
                    )
                ],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="sdk_example"),
    )
    engine = ColumnGroundingEngine(FiboKnowledgeSource())
    response = engine.ground(req)
    print(response.tables[0].columns[0].status)


def ground_with_glossary_and_overlay(glossary_path: Path, wave1_ont: GraphAOntology) -> None:
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="invoices",
                columns=[ColumnEvidence(column_name="cust_id", data_type="VARCHAR(16)")],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="overlay_example"),
    )
    overlay = OverlayKnowledgeSource(GlossaryKnowledgeSource(glossary_path), ontology=wave1_ont)
    engine = ColumnGroundingEngine(overlay)
    draft = engine.ground_symbolic(req)
    response = engine.finalize(req, draft, rerank_results=None)
    print(len(response.tables))


def ground_document_with_composite(doc_path: Path, glossary_path: Path) -> None:
    ir = ParsingService(allowed_roots=[doc_path.parent]).parse_document(doc_path)
    source = CompositeKnowledgeSource(
        [GlossaryKnowledgeSource(glossary_path), FiboKnowledgeSource()]
    )
    doc_engine = UnstructuredGroundingEngine(source)
    doc_results = doc_engine.ground(
        [DocumentGroundingInput(doc_id="doc-policy", filename=doc_path.name, parsed_ir=ir)]
    )
    print(len(doc_results[0].mentions), len(doc_results[0].embedded_tables))
```

---

## 6. Privacy, PII Containment & Anti-Tamper Receipt Governance

1. **Pre-Masking Shape Stats (`ColumnShapeStats`):** Step-2 profiling computes regex checksum hit-ratios and bounded length/min/max stats *in memory* before masking, clearing `length_min`/`length_max`/`numeric_min`/`numeric_max` to `None` and keeping `observed_enum_values == []` whenever PII is detected (`pii_suppressed=True`).
2. **PII-Safe Document Citation Spans (`Gate V4`):** Unstructured grounding inspects unredacted `ParsedDocumentIR` text only to compute exact `DocumentCitationRef` spans verified against `PageSlice.canonical_text_sha256` (`Gate V4`), excluding any mention or excerpt overlapping raw PII spans detected via shared [`models/_pii_spans.py`](../../../src/opendv/models/_pii_spans.py) and rejecting `<MASKED_PII>` placeholders.
3. **Sample-Free, URI-Free Agent Packets (`RerankColumnPacket`):** Agentic reranking never receives raw `sample_values`, `observed_enum_values`, or raw ontology URIs—only stripped type/shape metadata, integer candidate indices, and labels/definitions.
4. **Zero Placeholder Leaks (`REDACTED_PLACEHOLDER_LEAK`):** Raw PII literals detected inside steward notes and Delta `description` fields are stripped cleanly by `pii_core.strip_pii_spans()` without emitting `<MASKED_PII>` or `[REDACTED_PII]`, and `_grounding_reranker.py` / `coord_propose_ontology_delta` guard against `<MASKED_PII>` leaks before calling `AgentHarnessPort` or mutating `GraphAOntology`.
5. **Externally Pre-Masked Safety Gate:** When external callers pass `<MASKED_PII>` samples without `precomputed_shape`, `CalibrationOutcome` records $n_{\text{eff}} = 0$, widens CIs, blocks `MATCHED`, and emits `AMBIGUOUS` with `review_reason="unverified_masked_values"`.
6. **`GroundingReceipt`, Project Glossaries & `.opendv.zip` Anti-Laundering (`SCEN-07`):**
   - Step-4 commits verify that non-null `grounding_receipt_id`s belong to `server_verified` receipts across all target kinds (`column`, `table_anchor`, `document_concept`, `document_table`), matching target URI, table or document citation digests, and profile `schema_fingerprint`.
   - Exporting and importing a `.opendv.zip` archive preserves valid active `project_glossary` receipts (while keeping cleared glossaries excluded), marks imported receipts `provenance="imported_unverified"`, records unverified/binary-absent items in `ImportReadinessReport.unverified_receipt_ids`, preserves existing unchanged base mappings on unrelated commits, and blocks laundering for net-new mutations or confidence inflation with `ONT_EVO_CONTRACT_VIOLATION`.

---

## 7. Troubleshooting Common Errors & Error Codes

| Symptom / Error Code | HTTP / Exit | Why It Triggered | Exact Fix |
| :--- | :---: | :--- | :--- |
| **`AGENT_NOT_CONFIGURED`** | `422` / `2` | Standalone `ground` ran in default `mode="agentic"` without a configured harness provider/secret, or a Step-4 broker turn lacked `role_token`. | Configure a harness (`opendv settings set --harness-provider ...` + API key), pass `--mode deterministic_only --skip-reason "..."` offline, or run Step 4 through `DiscoveryService`. |
| **`SYNTAX_INVALID_ARGUMENT`** (`Invalid JSON` / mutually exclusive flags) | `400` / `2` | `--input` JSON has a UTF-8 BOM (`\ufeff` — common in PowerShell), `--project` was combined with `--input` or `--doc`, blank `--skip-reason` in `deterministic_only`, `--glossary` passed with `--knowledge-source fibo`, `mention_offset > 0` with multiple docs, or invalid YAML glossary regex. | Re-save JSON as UTF-8 **without BOM**, separate `--project` from `--input`/`--doc`, pass single `doc_ids` when paging mentions, or fix the YAML `pattern`. |
| **`SYNTAX_INVALID_ARGUMENT`** (`--api-url` on `fibo-sync`) | `400` / `2` | `opendv ontology fibo-sync` was called with `--api-url` / `OPENDV_API_URL`. | Run `fibo-sync` locally against the local project/state directory without `--api-url`. |
| **`LOOPBACK_ORIGIN_FORBIDDEN`** | `403` / `2` | Remote HTTP request supplied a local `fibo_pack`/`glossary_path`/`doc_paths`, or loopback path escaped allowed workspace/pack roots. | Keep custom asset and `--doc` paths inside `OPENDV_WORKSPACE_ROOTS` / workspace root on loopback, or pass inline `GroundingRequest` without local file paths remotely. |
| **`REDACTED_PLACEHOLDER_LEAK`** | `422` / `2` | A `<MASKED_PII>` or `[REDACTED_*` literal appeared inside a serialized LLM rerank prompt, steward note, or Delta `description`. | Remove redaction placeholders from static text or rely on pre-masking Step-2 profiling / raw citation extraction. |
| **`ONT_EVO_CONTRACT_VIOLATION`** | `422` / `2` | Proposal cited a tampered, wrong-table/doc/URI, `skos:relatedMatch`, or `imported_unverified` `grounding_receipt_id`, or `repin` lacked `replaces_uris` provenance. | Re-run MCP `ground_columns` / `ground_documents` or `ontology construct` in the active workspace to mint fresh `server_verified` receipts. |
| **`REFERENCE_PACK_INTEGRITY_FAILURE`** | `500` / `1` | FIBO Pack v2 JSON failed schema validation (`pack_schema_version="2.0.0"`) or SHA-256 verification. | Re-download/recompile via `scripts/vendor_fibo.py` and verify via `opendv ontology fibo-sync --pack-file ...`. |
| **`ARCHIVE_SECURITY_VIOLATION`** | `422` / `2` | `vendor_fibo.py` or `ParsingService` detected traversal, symlinks/reparse points, ADS, BOM/`b"\x00"`/`DOCTYPE`/`ENTITY`, or zip-bomb ratio limits. | Use clean regular files/archives within workspace roots without symlinks or XML entity expansion. |
| **PowerShell `cusip` / `email` stays `AMBIGUOUS` (`unverified_masked_values`)** | Exit `0` | Passed `"<MASKED_PII>"` without Step-2 `precomputed_shape` or ran `deterministic_only` with too few non-null samples. | Attach/profile source through `opendv source attach` or populate `precomputed_shape`, and run `mode="agentic"` on ambiguous shorthands. |
