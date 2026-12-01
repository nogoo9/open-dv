# Open-DV Ontology Grounding User Guide (`opendv.grounding`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Designs:** [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) · [`arbitrary-domain-grounding-and-glossary-bootstrap.md`](../../designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · **Mode-1 Agent Skill:** [`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md) · **Full CLI Reference:** [`docs/16-cli-reference.md`](../../16-cli-reference.md)

The Open-DV Ontology Grounding Engine (`src/opendv/grounding/`) maps profiled tabular columns, catalog/sidecar descriptions, observed value shapes, structural checksums, composite containment overlaps, and steward notes onto canonical **FIBO Pack v2** (`master_2026Q3`: `2,240` classes, `767` properties, `942` individuals) or custom/bootstrapped **YAML domain glossaries**—computing Logit-Normal confidence intervals, distinguishing genuine out-of-vocabulary domain concepts (`Path B1`) from technical surrogates and ETL audit columns (`NO_MATCH`), minting tamper-evident `GroundingReceipt`s, and projecting safe single/composite `OntologyDelta`s into `GraphAOntology`.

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
Layer 5: cli / api           (Typer CLI: opendv ontology spec|glossary|ground|project|construct|fibo-sync|fibo-qa & FastAPI REST)
   │
Layer 4: service             (Phase A/B Bootstrap & Steward Gate, Orchestrator, 4-Step Composite Projection, MCP tools, ontology_stateless)
   │
Layer 3: agents | modeling   (Agent harnesses for bootstrap/reranking + agy Phase-B parity; peer DV 2.0 modeling engine in Step 6)
   │
Layer 2b: sources            (Connectors, descriptions.py, sidecar_dict.py, _zip_xml_guard.py, inverted containment.py, grounding_adapter)
   │
Layer 2a: grounding          <── THIS COMPONENT: src/opendv/grounding/ (pii_core, _desc_cleaner, _desc_recall, Engine & Providers)
   │
Layer 1: models              (grounding.py, grounding_ext.py, grounding_packets.py, grounding_spi.py, GroundingReceipt, OntologyDelta)
```

End-to-end across **Steps 1–7**, `opendv.grounding` bridges raw source inspection (`Steps 2–3`) and ontology construction (`Steps 4–5`) before Data Vault 2.0 modeling (`Step 6`):

```mermaid
flowchart LR
    S23["Steps 2-3: Sources, Descriptions & Containment<br/>(ColumnShapeStats + CatalogDescriptionBundle + Composite Overlaps)"] --> G02["Layer 2a Symbolic Core<br/>(DF Cleaning + Lexical + Opacity-Gated Desc BM25 + Shape + Anchor)"]
    KS["KnowledgeSource SPI<br/>(FIBO Pack v2 / Pinned YAML Glossary / Draft Quarantine / Overlay)"] --> G02
    G02 --> FAST{"Fast-Path Gate?<br/>(p>=0.95, CI<=0.12, 0 vetoes)"}
    FAST -->|"Yes"| FIN["Calibrate Logit-Normal CI<br/>& Select <= 3 Choices (k90)"]
    FAST -->|"Ambiguous & mode=agentic"| ORCH["Layer-4 Orchestrator / Mode-1 Packets<br/>(PII-Safe Multi-Table Rerank + 1-Retry Rescue)"]
    FAST -->|"MCP ground_columns or<br/>deterministic_only"| FIN
    ORCH --> FIN
    FIN --> OUT["GroundingResponse + GroundingReceipt<br/>-> Composite GraphAOntology (Steps 4-5) -> Step 6 Modeling"]
```

- **What `opendv.grounding` owns:** Modality-neutral posting-list lexical indexing (`LexicalIndex`), unified PII/untrusted-text sanitization (`pii_core.sanitize_untrusted_text`), one-pass multi-word DF boilerplate cleaning (`_desc_cleaner.py`), opacity-gated secondary BM25 (`_desc_recall.py`), Logit-Normal fusion and uncertainty calibration (`calibration.py`), domain-neutral checksum/format validators (`validators.py`), 3-stage synchronous grounding (`ColumnGroundingEngine`), multi-wave ontology/memory composition and `"draft_glossary"` quarantine (`OverlayKnowledgeSource`), and reference providers (`FiboKnowledgeSource`, `GlossaryKnowledgeSource`).
- **What collaborating layers own:**
  - **Layer 2b (`src/opendv/sources/`):** Extracts `shape_samples=200` before masking across CSV, Parquet, SQLite, DuckDB, Excel, and Databricks UC; extracts raw PII-stripped DB comments (`descriptions.py`) and hardened tabular sidecar dictionaries (`sidecar_dict.py`, `_zip_xml_guard.py`); computes pure in-memory inverted-index single and composite (`arity 2..4`) containment + local `target_key_digests` (`containment.py`, `profiler.py`); and converts `SourceProfile` / `ProfileBundle` into `GroundingRequest`s (`grounding_adapter.py`).
  - **Layer 4 (`src/opendv/service/`):** Orchestrates sequential Mode-2 cold-start Phase A (`_glossary_bootstrap.py`) -> zero-LLM symbolic preview (`0` receipts) -> `HOLD_CHECKPOINTED` steward gate (`_glossary_approval.py`) -> Phase B post-pin `ground_columns_orchestrated()` (`_grounding_orchestrator.py`, `_grounding_reranker.py`), serving paginated cached MCP `ground_columns` (`_mcp_grounding_tool.py`) and enriched `scout_inspect_table_cluster` (`_mcp_scout_tools.py`) on MCP harnesses while auto-staging receipt-backed `grounded_projection` deltas + Post-Pin Projection Digest + PK/FK-first column selection on non-MCP `agy` runs (`_discovery_run_phases.py`, `_discovery_run_ctx.py`); exposes Mode-1 stateless facades (`ontology_stateless.py`); projects single/composite `GraphAOntology` (`_grounding_projection.py`, `_containment_projection.py`); persists `pinned_glossary` / `catalog_descriptions` in `project.sqlite` and `.opendv.zip`; and runs `fibo_pack_ops.py`.
  - **Build-Time Tooling (`scripts/`):** Compiles upstream EDM Council FIBO OWL/TTL releases (`scripts/vendor_fibo.py`) and runs 5-fold OOF calibration (`scripts/calibrate_fibo_grounding.py`).

---

### 1.2 Internal Grounding Execution Stages (`G0`–`G6`)

| Stage | Where It Runs | What Happens Inside |
| :---: | :--- | :--- |
| **`G0`** | `sources/` + `structured/` | Captures `ColumnShapeStats` before masking (sentinels `""`, `"N/A"`, `"NA"`, `"NONE"`, `"NULL"`, `"UNKNOWN"`, `"TBD"`, `"-1"`, `"-2"`; strict code-only `observed_enum_values`; `pii_suppressed=True` min/max clearing on PII) and strips raw PII spans from steward notes without emitting `[REDACTED_PII]`. |
| **`G1`** | `structured/engine.py` | Evaluates table-level anchor hypotheses (`TableAnchorCandidate`: `entity`, `agreement`, `event_occurrence`, `party_role` — skipped on flat glossaries without penalizing completeness) and provisional intra-table `ColumnPair`s (`amount_currency`, `effective_interval`, `composite_key`, `alternative_keys`). |
| **`G2`** | `structured/` + `providers/` | Pre-screens unambiguous ETL/SCD2 metadata (`load_end_dts`, `is_current`, non-PK `batch_id`), recalls lexical hits (`LexicalIndex`) + value/checksum/pattern hits (`match_values_or_mentions`), runs backend axiom checks (`evaluate_structured_candidates`: reified ranges, `inverse_of` direction, `rdfs:domain` `disjoint_with`, hard range vetoes), and reconciles `paired_columns`. |
| **`G3`** | Layer-2a Fast-Path or Layer-4 Orchestrator | Columns passing fast-path gates (`p >= 0.95`, `CI width <= 0.12`, `sigma_eff <= 0.65`, `sigma_disagree <= 0.25`, `0` vetoes, checksum corroboration) finish symbolically (`symbolic_fast_path`). Remaining candidates either enter bounded `<= 25`-col LLM batches + at most 1 `suggested_search_terms` rescue pass (`agentic`), or skip LLM cleanly under MCP (`symbolic_only`) or explicit opt-out (`deterministic_only`). |
| **`G4`** | `kernel/calibration.py` | Fuses observed modality channels (`lex`, `surface`, `shape_range`, `anchor`, `agent`) via softmax with null hypothesis $P(\varnothing)$, computes Logit-Normal $[L_i, U_i]$ bounds clamped to $[10^{-6}, 1 - 10^{-6}]$, selects $\min(\text{max\_choices}, k_{90})$, emits `MATCHED` / `AMBIGUOUS` / `NO_MATCH`, assigns `suggested_predicate`, and finalizes `AND`-gated `technical_surrogate` triage. |
| **`G5`** | `service/` (Step 4–5) | For MCP `ground_columns` and Discovery runs, mints `server_verified` `GroundingReceipt`s in `project.sqlite` and executes the 4-step deterministic `project_grounding_to_deltas` sequence (`GraphAOntology` `OntologyDelta`s + `ClarificationQuestion`s + locked Hub/Link protection). |
| **`G6`** | `service/fibo_pack_ops.py` | At upgrade time (`fibo-sync`), verifies Pack v2 integrity, audits existing project URIs across 3 drift tiers, and safely repins deprecated URIs (`--apply-repin`) preserving receipts strictly on verified matching `(old_uri, table_id, schema_fingerprint)` tuples. |

---

### 1.3 Execution Modes, Actors & Expected Outcomes

| Actor / Mode | `execution_mode_used` | LLM Calls? | Receipt Minting | Best Used For |
| :--- | :--- | :---: | :--- | :--- |
| **Mode-1 Stateless External Agent** (`opendv ontology {spec, glossary, ground --profile, project}` + [SKILL.md](../../../.agents/skills/opendv-grounding/SKILL.md)) | `agentic_reranked` *(via external Work Packets)* or `deterministic_only` | **0 internal LLM calls** (external agent solves Work Packets) | **0** `.opendv/` writes | External coding agents (`agy`, Claude Code, Codex) grounding up to `1,000` tables / `20,000` columns with zero internal API keys. |
| **Mode-2 Cold-Start Arbitrary-Domain Managed Step 4** (`domain_mode=arbitrary`, `ontology construct --wait`) | Phase A (`BootstrapDraftOutput`) -> `HOLD_CHECKPOINTED` -> Phase B post-pin | Phase A bootstrap + Phase B single post-pin `ground_columns_orchestrated()` | `0` during `HOLD_CHECKPOINTED` (`draft_glossary`); **`>= 1` `server_verified` post-pin** | Non-financial or legacy catalogs without a pre-authored glossary. MCP harnesses (`claude-cli`) use `scout_inspect_table_cluster` + paginated `ground_columns`; non-MCP `agy` auto-stages receipt-backed `grounded_projection` deltas + Post-Pin Projection Digest + PK/FK-first column selection. |
| **Fast-Path Column** (`cusip`, `lei`, `isin`, `sedol`, `iban`, `figi`, strong exact glossary codes) | `symbolic_fast_path` | **0** | Yes (in Step-4 project runs) | Unambiguous standardized identifiers & codes meeting all fast-path calibration bounds (vetoed for `desc_only_rescue`). |
| **Agentic Standalone / REST** (`opendv ontology ground`, `POST /api/v1/ontology/ground`) | `agentic_reranked` *(default on non-fast-path cols)* | Bounded `<= 25`-col multi-table signature batches (+1 rescue max) | Project runs only | Shorthand column names (`maturity_ext_flg`, `cust_nm_full`), ambiguous acronyms, and domain nuances. |
| **Step-4 Discovery Coordinator** (`@ontology-first-mate` via MCP `ground_columns`) | `symbolic_fast_path` / `symbolic_only` | **0 nested calls** (caller IS the coordinator LLM) | **Yes** (`grounding_receipt_id` stored in `project.sqlite`) | Full Step-4 -> Step-5 `GraphAOntology` construction with Wave-1 `OverlayKnowledgeSource` & `.opendv.zip` safety (Hard Rule 1 preserved). |
| **Audited Deterministic Opt-Out** (`--mode deterministic_only --skip-reason "..."`) | `deterministic_only` | **0** | Optional in project mode | Air-gapped CI checks, reproducible calibration audits, and deterministic dry runs. |

#### Output Statuses & Expected Outcomes
Every grounded column returns a `ColumnGroundingResult` (`status` + `no_match_category` / `review_reason`):
- **`MATCHED`:** High confidence ($p_1 \ge 0.65$, $L_1 \ge 0.45$, $P(\varnothing) < 0.25$, $n_{\text{eff}} > 0$, single surviving choice $k^* = 1$). Carries `suggested_predicate` (`skos:exactMatch` or `skos:closeMatch`; `skos:relatedMatch` never auto-promotes to `Path A`).
- **`AMBIGUOUS`:** Needs human steward or coordinator review; `review_reason` states why (`unverified_masked_values`, `elevated_null_probability`, `competing_candidates`, `wide_confidence_interval`, or `close_match_nuance`). Includes up to `3` ranked choices (`k90`) and plain-language `steward_summary`.
- **`NO_MATCH`:** Classified cleanly via `no_match_category`:
  - `system_audit_metadata` — ETL/CDC/SCD2 operational columns (`etl_run_digest`, `load_end_dts`, `is_current`).
  - `technical_surrogate` — Auto-increment/UUID surrogates *only* when the same table already holds a validated natural business key (`AND`-gated so legacy `id`-only tables are not blindly discarded).
  - `insufficient_evidence` — Zero usable non-null values ($n_{\text{eff}} = 0$) or opaque headers (`col_1`, `f2`, `attr_3`).
  - `below_threshold` — Plausible hits exist ($p_1 \ge 0.20$) but null probability stayed above threshold ($\ge 0.65$).
  - `out_of_vocabulary_domain` — Legitimate domain concept missing from the reference pack (`Path B1` candidate).

---

## 2. Choosing Your Workflow

| Workflow | Command / Entry Point | Requires Project DB? | Supports Custom Glossaries? | Output Format |
| :--- | :--- | :---: | :---: | :--- |
| **Mode-1 Stateless External-Agent Grounding & Projection** | `opendv model profile --sidecar ...` -> `opendv ontology {spec, glossary, ground --profile, project}` | **No (`0` `.opendv/` writes)** | Yes (emit-packet / validate / approve) | `ProfileBundle`, `GlossaryDocument` YAML, `GroundingResponse`, `GraphAOntology` YAML |
| **Standalone Document Grounding** | `opendv --json ontology ground --doc policy.pdf` | No | Yes (`--glossary ...`) | `GroundingResponse.documents` mentions, tables & citations |
| **Cold-Start Arbitrary-Domain Managed Bootstrap** | `opendv project init --domain-mode arbitrary` -> `ontology construct --wait` -> `ontology glossary --project <id> --action approve\|reject --wait` | Yes (`.opendv/projects/<id>/`) | **Auto-bootstrapped & steward-pinned** | `GlossaryDraftBundle` (`HOLD_CHECKPOINTED`) -> `PinnedGlossaryRevision` (`v0001..`) -> `GraphAOntology` |
| **Imported `.opendv.zip` Glossary Confirmation** | `opendv ontology glossary --project <id> --action confirm --expected-sha256 <sha>` | Yes | Re-attests `imported_unverified` pin | Immutable `PinnedGlossaryRevision` (`v{N+1:04d}`, `local_steward_pinned`) |
| **Standalone Ad-Hoc Grounding** | `opendv --json ontology ground --input req.json` | No | Yes (`--knowledge-source auto\|glossary`) | `GroundingResponse` JSON or plain-text table |
| **Project Profile & Doc Grounding** | `opendv --json ontology ground --project <id>` | Yes (`.opendv/projects/<id>/`) | Yes (`pinned_glossary`, `project_glossary`, or `--glossary`) | `GroundingResponse` over `SourceProfile[]` & attached docs |
| **Full Step-4 -> Step-5 Discovery** | `opendv ontology construct --project <id> --wait` | Yes (writes `GraphAOntology` + receipts) | Via `domain_mode`, pinned/project glossary, & overlay | `GraphAOntology` revision with `GroundingReceipt`s |
| **Read-Only FIBO Concept Search** | `opendv --json ontology fibo-qa --query "..."` | Optional (`--project`) | FIBO Pack v2 only | `FiboQueryResp` (`PATH_A1` / `PATH_A2` scores) |
| **Pack Install & Drift Repin** | `opendv --json ontology fibo-sync --pack-file ... --check-project <id>` | Required for `--check-project` | FIBO Pack v2 only | `FiboSyncResp` + 3-tier `FiboProjectDriftReport` |

### Quick Rule of Thumb
- Use **Mode 1 (`opendv ontology {spec, glossary, ground --profile, project}`)** when an external coding agent drives grounding and DV 2.0 modeling without `.opendv/` state or internal LLM keys (follow [`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md)).
- Use **`opendv project init --domain-mode arbitrary`** + **`opendv ontology construct --wait`** for non-financial or legacy catalogs without a pre-authored glossary (Mode 2 Phase A pauses at `HOLD_CHECKPOINTED` for steward approval before Phase B runs).
- Use **`opendv ontology ground --input ...`** to test column grounding on ad-hoc JSON schemas or custom YAML glossaries in seconds.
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

### 4.1 CLI Commands & Flags (`opendv ontology`, `model profile`, `source attach`, `project`)

| Subcommand | Flag | Choices / Type | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| **`ontology spec`** | `--part` | `all \| glossary \| packets \| descriptions \| containment` | `"all"` | Emits Layer-1 JSON Schemas & minimal payload examples for Mode-1 external agents (local/in-process). |
| **`ontology glossary`** | `--action` | Mode 1: `emit-packet \| validate \| approve`<br/>Mode 2: `bootstrap \| approve \| reject \| confirm` | **Required** | Mode 1 omits `--project` (`0` SQLite writes); Mode 2 passes `--project` and enforces CAS `--expected-sha256` on `approve\|reject\|confirm`. |
| | `--project` | `str` | `None` | Project ID for Mode-2 managed glossary operations (forbidden with `--profile` / `--existing-glossary`). |
| | `--mode` | `cold_start \| additive_patch` | `"cold_start"` | Bootstrap mode (`emit-packet` / `bootstrap`). |
| | `--profile` | Path to `ProfileBundle` JSON | `None` | Mode-1 `ProfileBundle` input (`emit-packet` and `validate` coverage preview). |
| | `--existing-glossary` | Path to YAML | `None` | Mode-1 base glossary YAML for Wave-2 `additive_patch` shard emission. |
| | `--draft-in` | Path to YAML or JSON | `None` | Draft glossary YAML or `GlossaryDraftBundle` JSON (optional edited override on Mode-2 `approve`). |
| | `--expected-sha256` | `str` | `None` | Required non-blank `draft_sha256` / `patch_sha256` / `glossary_sha256` for Mode-2 `approve\|reject\|confirm`. |
| | `--feedback` | `str` | `None` | Required non-blank steward rejection feedback for Mode-2 `--action reject`. |
| | `--approved-by` | `str` | `"steward"` | Steward actor identifier stamped on pinned `PinnedGlossaryRevision`. |
| | `--approve-patch` | flag | `false` | Approves staged Wave-2 `GlossaryPatchProposal` in Mode 2. |
| | `--out` | Path | `None` | Output file path (e.g., `boot_pkts.json` or canonical `glossary.yaml`). |
| | `--wait` | flag | `false` | Mode-2 `approve` waits for resumed Phase-B Step-4 completion. |
| **`ontology ground`** | `--project` | `str` | `None` | Project ID whose attached `SourceProfile`s to ground (exactly one of `--project`, `--input`, or `--profile`). |
| | `--input` | Path to JSON | `None` | Serialized `GroundingRequest` JSON file (mutually exclusive with `--project`/`--profile`). |
| | `--profile` | Path to `ProfileBundle` JSON | `None` | Mode-1 stateless `ProfileBundle` input (local-only; rejects `--api-url`). |
| | `--knowledge-source` | `auto \| fibo \| glossary` | `"auto"` | Selects FIBO Pack v2, YAML glossary, or automatic project/flag resolution (`--glossary` resolves `PinnedGlossaryRevision` in `--project` mode). |
| | `--fibo-pack` | Path to JSON | `None` | Custom Pack v2 JSON file (mutually exclusive with `--glossary`). |
| | `--glossary` | Path to YAML | `None` | Pinned YAML glossary file (forbidden with `fibo`; required when `--knowledge-source glossary` without `--project`). |
| | `--mode` | `agentic \| deterministic_only` | `None` (`agentic` on `GroundingPolicy`) | Overrides request `policy.mode`. |
| | `--skip-reason` | Non-blank `str` | `None` | **Required** non-blank audit rationale when `--mode deterministic_only`; **forbidden** under `agentic`. |
| | `--emit-rerank-packets` | Path to JSON | `None` | Mode-1: writes packed `RerankPacketBundle` JSON with zero internal LLM calls (exclusive of `--rerank-results`, `--project`, `--api-url`). |
| | `--rerank-results` | Path to JSON | `None` | Mode-1: consumes external `RerankResultBundle` JSON and finalizes `GroundingResponse` (exclusive of `--emit-rerank-packets`, `--project`, `--api-url`). |
| | `--out` | Path to JSON | `None` | Writes `GroundingResponse` JSON to disk. |
| **`ontology project`** | `--grounding` | Path to JSON | **Required** | Path to `GroundingResponse` JSON (`ontology ground --out`). |
| | `--profile` | Path to JSON | **Required** | Path to `ProfileBundle` JSON (`model profile --out`). |
| | `--existing-ontology` | Path to YAML | `None` | Optional prior `GraphAOntology` YAML for additive Wave-2 projection. |
| | `--glossary` / `--fibo-pack` | Path | `None` | Optional knowledge source (mutually exclusive) for deterministic projection provenance. |
| | `--out` | Path to YAML | `None` | Writes projected `GraphAOntology` YAML cleanly (`0` `.opendv/` writes). |
| **`ontology construct`** | `--project` | `str` | **Required** | Launches Mode-2 Step-4 discovery (`--discovery-mode incremental_new\|incremental_reverify\|full_rebuild`, `--hint`, `--wait`). |
| **`ontology fibo-sync`** | `--pack-file` | Path to JSON | `None` | Pure-JSON verification and atomic installation into `<OS_USER_STATE>/opendv/packs/fibo/`. |
| | `--tag` | `str` | `None` | Pack version tag label for `--pack-file` install or `--check-project`. |
| | `--check-project` | `str` | `None` | Audits committed FIBO `ExternalMapping`, `ConceptAttribute`, `OntologyRelationship`, and `OntologyEnumeration` URIs against installed pack. |
| | `--apply-repin` | flag | `false` | Applies non-breaking `deprecated_with_replacement` repins cleanly via CAS deltas (requires `--check-project`). |
| **`ontology fibo-qa`** | `--query` | `str` (**required**) | — | Natural-language or term query against `LexicalIndex` (`--project`, `--namespace`, `--top-k 10`). |
| **`model profile`** / **`source attach`** | `--sidecar` | `str` (repeatable) | `[]` | Attaches `.csv`/`.tsv`, `.xlsx`/`.xlsm` (`<= 10 MiB` & `<= 50,000` cells), or strict GFM `.md` data dictionaries. |
| | `--include-catalog-comments` | flag | `false` | Extracts raw PII-stripped DB comments (`databricks_uc`, `duckdb`, `sqlite`, `parquet`) into `CatalogDescriptionBundle`. |
| **`project init`** / **`settings project-set`** / **`project settings set`** | `--domain-mode` | `fibo \| glossary \| arbitrary` | `"fibo"` (`init`) | Controls Step-4 knowledge source resolution and Phase-A cold-start glossary bootstrap. |

### 4.2 REST API (`POST /api/v1/ontology/ground` & `/ontology/glossary/*`)

When running `opendv serve` (`127.0.0.1:8420`), CLI callers passing `--api-url` or web clients invoke:
- **`POST /api/v1/ontology/ground` (`HttpOntologyGroundReq`):** Accepts `request` XOR `project_id`, `knowledge_source` (`"auto" | "fibo" | "glossary"`), `fibo_pack`, `glossary_path`, `policy`. Enforces **`len(tables) <= 50` and total columns `<= 500`** on both inline `body.request` and attached `body.project_id` (`400 SYNTAX_INVALID_ARGUMENT` via `enforce_http_project_ground_bounds`), whereas local CLI/service `GroundingRequest` scales to **`1,000` tables / `20,000` columns**.
- **`POST /api/v1/projects/{project_id}/ontology/glossary/bootstrap` (`GlossaryBootstrapReq`):** Runs Phase A bootstrap/patch draft (`200` `GlossaryDraftBundle`/`GlossaryPatchProposal`, or `202 UNCERTIFIED_DRAFT` if budget-paused). Enforces `ensure_project_idle` (`409 PROJECT_JOB_ACTIVE`).
- **`POST /api/v1/projects/{project_id}/ontology/glossary/approve` (`GlossaryApproveReq` -> `GlossaryApproveResp`):** Requires `If-Match` matching `expected_sha256` (`409 REVISION_CONFLICT` via `enforce_if_match_sha256`, failing closed on empty/weak-empty/`"*"`), enforces `<= 2 MiB` UTF-8 `draft_yaml` (`400`), pins `PinnedGlossaryRevision`, and launches `RunTaskManager.launch_run(..., resume_glossary_approved_run)` returning `202` with `resumed_run_id` (or `200` with `None` if no Step-4 run is waiting).
- **`POST /api/v1/projects/{project_id}/ontology/glossary/reject` (`GlossaryRejectReq`):** Enforces `If-Match` (`409`), `ensure_project_idle` (`409`), non-blank feedback, and persists `REJECTED` state (`200`).
- **`POST /api/v1/projects/{project_id}/ontology/glossary/confirm` (`GlossaryConfirmReq`):** Enforces `If-Match` (`409`) and `ensure_project_idle` (`409`), appending an immutable `v{N+1:04d}` `local_steward_pinned` revision from an `imported_unverified` `.opendv.zip` pin (`200` `PinnedGlossaryRevision`).
- **Concurrency & Path Containment Security:** Grounding routes guard with `asyncio.Semaphore(4)`. Non-loopback requests with non-null `fibo_pack`, `glossary_path`, or `sidecar_paths` fail closed with **`403 LOOPBACK_ORIGIN_FORBIDDEN`**. Loopback asset paths are checked by `enforce_grounding_asset_path` against `[workspace_root, state_dir / "packs" / "fibo"]` (or `OPENDV_WORKSPACE_ROOTS`), rejecting UNC/ADS/reserved/`..`/symlinks (`400 SYNTAX_INVALID_ARGUMENT`), missing files (`404 RESOURCE_NOT_FOUND`), and HTTP size caps (`fibo_pack <= 4 MB`, `glossary <= 2 MiB` at HTTP edge vs **`8 MiB` local**).

### 4.3 Step-4 MCP Tools (`ground_columns` & `scout_inspect_table_cluster`)

During Mode-2 Step-4 `ontology construct` on MCP-capable harnesses (`claude-cli`, SDKs), `@table-cluster-scout` and `@ontology-first-mate` honor **Hard Rule 1** (coordinator never reads raw unredacted table rows directly):
- **`scout_inspect_table_cluster(cluster_id)`:** Returns `ClusterContextShardResp` (`<= 64 KiB`) containing `tables` (`TableProfile[]`), `descriptions_by_table` (DF-cleaned descriptions), `sidecar_summary` (`SidecarMatchReport`), `containment_overlaps` (single + composite `arity 2..4`), and `suppression_counts`.
- **`ground_columns(...)`:** Synchronous coordinator tool (`BrokerToolContext` caches the Phase-B grounding snapshot across calls; bypassed only when ad-hoc `steward_notes` are passed):
  - **Parameters:** `table_ids: list[str] | None`, `cursor: str | None = None` (cluster-shard cursor pagination returning `next_cursor`), `column_offset: int = 0` (single-table scope required if `> 0`), `steward_notes: dict[str, str] | None` (`"global"` / `"table"` / `"table.column"` keys), `max_choices: int = 3`.
  - **5-Stage `<= 64 KB` Payload Cascade:** Automatically preserves budget fit by (1) dropping `runner_ups`, (2) truncating `steward_summary` to 160 chars, (3) omitting `suggested_deltas` (`suggested_deltas_truncated=true`), (4) paginating excess tables into `truncated_table_ids` / `next_cursor`, and (5) paginating wide single tables via `next_column_offset`.
- **Non-MCP `agy` Phase-B Parity (`harness.provider_name == "agy"`):** When `agy` runs without an MCP server, `_discovery_run_phases.py` runs `ground_columns_orchestrated()` once post-pin, auto-stages receipt-backed `project_grounding_to_deltas()` proposals (`origin="grounded_projection"`), injects a compact **Post-Pin Projection Digest** into `format_step4_prompt()`, and uses PK/FK-first column selection (`_select_pk_fk_first_columns`) instead of naive `tbl.columns[:12]` slicing.

### 4.4 `GroundingRequest`, `GroundingPolicy` & Evidence Fields (`--input req.json`)

| Object | Field | Type / Bounds | Default | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **`GroundingRequest`** | `tables` | `list[TableEvidence]` | **Required** | Local/CLI internal ceiling **`1..1,000` tables (`<= 20,000` total columns)**; HTTP edge `HttpOntologyGroundReq` caps at **`50` tables (`<= 500` cols)**. |
| | `global_steward_notes` | `list[str]` (`<= 20`, each `<= 4000` chars) | `[]` | Domain hints sanitized inside prompts (raw PII stripped cleanly). |
| | `policy` | `GroundingPolicy` | `GroundingPolicy()` | Mode, threshold, CI level, description recall, and context switches. |
| **`TableEvidence`** | `table_name` / `table_id` | `str` / `str \| null` | Required / `null` | Table identifier and optional canonical `src:table` ID. |
| | `columns` | `list[ColumnEvidence]` | **Required** | Column metadata, types, and bounded samples (`<= 200` values per col). |
| | `catalog_description` / `sidecar_description` | `str \| null` (`<= 1,024` chars) | `null` | Raw PII-stripped table descriptions (DF-cleaned in Layer 2a). |
| | `containment_hints` | `list[PkContainmentOverlap]` | `[]` | Top-3 outgoing/self containment overlaps from `sources/containment.py`. |
| **`ColumnEvidence`** | `column_name` / `data_type` | `str` / `str` | **Required** | Physical column name and SQL/logical type. |
| | `sample_values` | `list[Any]` (`<= 200`) | `[]` | Sample literals (or `<MASKED_PII>`/`<PII:16hex>` tokens); masked BEFORE any LLM call. |
| | `precomputed_shape` | `ColumnShapeStats \| null` | `null` | Pre-masking Step-2 shape stats (`profiled_non_null_count`, `structural_patterns`, `pii_suppressed`, `surrogate_kind`). |
| | `catalog_description` / `sidecar_description` | `str \| null` (`<= 512` chars) | `null` | Raw PII-stripped column descriptions (precedence: `steward_note > sidecar_description > catalog_description`). |
| | `is_pk`, `pk_ord`, `fk_ref`, `nullable`, `null_ratio`, `distinct_count_est`, `pii_tags`, `steward_note` | Struct metadata | Defaults | Structural signals; note externally masked columns (`sample_values=["<MASKED_PII>"]` with `precomputed_shape=null`) yield $n_{\text{eff}} = 0$ and block auto-promotion (`review_reason="unverified_masked_values"`). |
| **`GroundingPolicy`** | `mode` | `"agentic" \| "deterministic_only"` | `"agentic"` | Execution mode (`skip_reason` mandatory for `"deterministic_only"`). |
| | `max_choices` | `int >= 1` | `3` | Maximum ranked candidates (`min(max_choices, k90)`). |
| | `cumulative_mass_target` | `float` `(0, 1]` | `0.90` | Posterior mass target for `k90` selection. |
| | `ci_level` | `float` `(0, 1)` | `0.90` | Logit-Normal two-sided confidence interval level. |
| | `no_match_threshold` | `float` `[0, 1]` | `0.65` | Null probability $P(\varnothing)$ cutoff for `NO_MATCH`. |
| | `enable_table_context` | `bool` | `true` | Enables/disables table anchor & sibling `anchor` channel alignment. |
| | `enable_description_recall` | `bool` | `true` | Enables/disables Layer-2a DF boilerplate stripping and opacity-gated secondary BM25 (`_desc_recall.py`). |

### 4.5 Domain-Neutral YAML Glossary Format (`--knowledge-source auto|glossary`)

Local YAML glossaries allow up to **`8 MiB` (`MAX_GLOSSARY_BYTES = 8 * 1024 * 1024`)**, while HTTP uploads cap at **`2 MiB` (`2 * 1024 * 1024`)**. YAML aliases/anchors (`&a`/`*a`) are forbidden via `_NoAliasSafeLoader`. All `10` `GlossaryKind` values (`entity`, `party_role`, `event`, `agreement`, `identifier`, `attribute`, `code`, `temporal`, `quantity_measure`, `relationship`) and `played_by`/`role` role-playing links are supported:

```yaml
version: 1
terms:
  customer:
    label: Customer
    definition: Subscribing commercial organization or individual tenant billed for SaaS services.
    aliases: ["Account Holder", "Tenant"]
    kind: entity                    # entity | party_role | event | agreement | identifier | attribute | code | temporal | quantity_measure | relationship
    expected_type: string
  account_owner:
    label: Account Owner
    definition: Party role designating the customer responsible for an account.
    kind: party_role
    played_by: customer
    role: owner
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
  billing_invoice:
    label: Billing Invoice
    definition: Itemized commercial bill issued to a customer for SaaS charges.
    kind: entity
    expected_type: string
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

### 4.6 Calibrated FIBO & Glossary Defaults + Benchmark Verification

[`src/opendv/grounding/providers/fibo/fibo_calibration.json`](../../../src/opendv/grounding/providers/fibo/fibo_calibration.json) stores the empirical scalars fit over `190` public-dataset columns (`seed=20261126`, 5-fold table-grouped `GroupKFold`, `130` dev / `60` held-out across `FDIC`, `FRED/ECB`, `GLEIF`, `ISDA/OTC`, `NO_MATCH`, `OpenFIGI`, and `SEC EDGAR 13F/XBRL`). `GlossaryKnowledgeSource.calibration_params` uses the matching empirical-calibrated scalars (`T=0.5`, `s_null_base=-1.22`, `gamma_null=0.10`, `c_cal=2.95`, `beta_0=-1.2`, `channel_weights={"lex": 2.2, "surface": 2.4, "shape_range": 1.8, "anchor": 1.1, "agent": 2.0}`):

| Parameter / Metric | Fitted Value / Verified Result | Meaning |
| :--- | :--- | :--- |
| **`T` / `s_null_base` / `gamma_null` / `c_cal`** | `0.5` / `-1.22` / `0.10` / `2.95` | Softmax temperature, null prior base, channel null slope, and 90% CI scale factor (shared by FIBO and `GlossaryKnowledgeSource`). |
| **`channel_weights`** | `lex=2.2`, `surface=2.4`, `shape_range=1.8`, `anchor=1.1`, `agent=2.0` | Multi-modal log-odds channel weights. |
| **Held-Out Accuracy (`n_heldout=60`)** | `top1_acc=0.9615`, `top3_recall=0.9808`, `overall_acc=0.95` | Positive top-1, top-3 recall, and combined accuracy including abstentions. |
| **Calibration, B1 & Abstention** | `abstain_ECE=0.0332`, `ci90_coverage=0.931`, `path_b1_f1=0.8571`, `no_match_f1=0.875` | 10-bin calibration error, 90% interval coverage, and `NO_MATCH` / `Path B1` F1. |
| **Gate Sanity** | `cusip_fast_path_ok=true`, `starter_packs_ok=true` | Verifies CUSIP fast-path and all `8` Asset Management starter packs score $\ge 0.6500$. |

### 4.7 Catalog Comments, Tabular Sidecars & Opacity-Gated Secondary BM25

- **Precedence & Storage:** Raw PII-stripped descriptions persist per source (`src:{source_id}`) as `CatalogDescriptionBundle` (`source_profile` and `schema_fingerprint` stay byte-identical). Precedence resolves **`steward_note > sidecar_description (DF-cleaned) > raw_catalog_comment (DF-cleaned)`**.
- **Supported Sources:**
  - **Catalog comments (`--include-catalog-comments`):** `databricks_uc` (3 schema-wide bulk queries), `duckdb` (comments + `duckdb_constraints()` composite FKs), `sqlite` (trailing `--` DDL comments), and `parquet` (Arrow/Spark KV metadata).
  - **Sidecar dictionaries (`--sidecar`):** `.csv`/`.tsv`, single-pass `.xlsx`/`.xlsm` (`<= 10 MiB` archive, `<= 64 MiB` XML, `<= 100:1` ratio, `<= 50,000` cells, UTF-8/UTF-16 XXE blocked via `_zip_xml_guard.py`), and strict GFM pipe-table `.md`. `SidecarMatchReport` normalizes `schema.table`, spaces (`[Order Details]`), and mixed casing to report `matched_tables`, `matched_columns`, `unmatched_total`, `ambiguous_total`, and `coverage_pct`.
- **One-Pass DF Boilerplate Cleaning & Secondary BM25:** Layer 2a (`_desc_cleaner.py`) computes `2–3` word n-grams appearing in `> 35%` of descriptions across `>= 2` tables and `>= 15` columns (exempting `protected_labels` = table names + active glossary labels). Secondary BM25 (`_desc_recall.py`) runs only when `primary_top1_name_score < 0.55` or opaque header regex `_OPAQUE_RE` matches with `< 0.80`, scaling qualifying hits (`>= 0.35`) monotonically into **`[0.52, 0.62]`** (`phi_lex in [+0.04, +0.24]` strictly below `hit_gate_cap = 0.6400`), while **`desc_only_rescue` vetoes both fast-path promotion and `skos:exactMatch`**.

### 4.8 Multi-Key Containment (`arity 2..4`) & `ContainmentDiagnostics`

- **Inverted Target Index & Local `target_key_digests`:** `sources/containment.py` evaluates single and composite (`arity 2..4`) PK/FK containment across tables and across attached sources using non-null/non-sentinel `overlap_ratio = |non_null_non_sentinel_left ∩ right| / |non_null_non_sentinel_left|`. Local sources derive up to `10,000` sorted `uint64` `target_key_digests` per key (`<= 1,000,000` global) post-`TableProfile` in `profiler.py`; lookups exceeding `10,000` distinct keys log `target_digests_tables_capped` / `sampled_mismatch` and fall back to glossary/description recall.
- **Self-Hierarchies, Small Lookups & Diagnostic Isolation:** Evaluates self-referencing hierarchies (`edge_kind="self_table_hierarchy"`, `min_hashes >= 2`, `non_self_ratio >= 0.25` -> `hal_*` Links) and small lookups (`right.row_count_est <= 25`, `min_hashes >= 2` -> `AP-12` `ref_*`), while `LOW_SUPPRESSED` integer coincidences (`int_seq_coincidence`), `sampled_mismatch`, and `pii_asymmetry` route strictly to `ContainmentDiagnostics` (`<= 5%` surrogate FP).
- **End-to-End Composite Projection & Space-Safe Vault Slugs:** `_grounding_projection.py` preserves composite PKs in `_pick_keys()`, emits atomic multi-column `OntologyRelationship`s (`source_col_names`, `target_col_names`, `source_anchor_col_names`), prevents trailing composite FK columns from leaking as `Row 9` attributes, and produces space-safe Vault slugs (`[Order Details]` -> `hub_order_details`) while keeping raw physical bindings for double-quoted Step-7 DuckDB SQL.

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

### 5.3 Project-Backed Grounding & Multi-Wave Step-4 Discovery

Inside a project workspace, Step 2/3 profiling captures pre-masking `ColumnShapeStats` once on attach, and Step 4 composes `OverlayKnowledgeSource([ProjectGraphASource, FiboKnowledgeSource])`:

```bash
# 1. Initialize project and attach sources (Step 2-3 captures shape_stats before PII masking)
uv run opendv project init --project am_demo --namespace asset_management --starter-pack multi_asset_ibor
uv run opendv source attach --project am_demo --kind csv --uri data/public_am/sec_13f_holdings.csv

# 2. Ground attached project profiles directly (standalone preview over project sources)
uv run opendv --json ontology ground --project am_demo

# 3. Run full Step-4 Discovery (mints server_verified GroundingReceipts + projects GraphAOntology)
uv run opendv ontology construct --project am_demo --discovery-mode incremental_new --wait
```

Across **Wave-2 (`incremental_new`)**, `OverlayKnowledgeSource`:
- Indexes committed `Wave-1` concepts (including `SCEN-04` document-only concepts with `table_bindings=[]`), attributes, enumerations, relationships, and `ExternalMapping.standard_uri`s so existing entities are extended via `AddTableBinding` instead of creating duplicate Hubs (`AP-11`).
- Honors `ConceptMemorySpec` directives (`PINNED` boosts/preserves `origin_kind="reference_standard"` when pinning an uncommitted FIBO URI; `MUTED` suppresses rejected candidates).
- Bypasses Wave-1 folding cleanly when running `--discovery-mode full_rebuild`.

---

### 5.4 FIBO Pack v2 Compilation, Local Installation & 3-Tier Drift Audit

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

### 5.5 Programmatic Python API (`opendv.grounding` & Layer-4 Orchestrator)

In-process callers can run purely synchronous symbolic grounding (`ColumnGroundingEngine`) or Layer-4 agentic orchestration (`ground_columns_orchestrated`):

```python
from pathlib import Path
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models import GraphAOntology, GroundingRequest
from opendv.models.grounding import ColumnEvidence, GroundingPolicy, TableEvidence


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
```

---

### 5.6 Mode-1 Stateless External-Agent Grounding & Projection (Zero `.opendv/` Writes)

An external coding agent (or air-gapped script) can profile sources with sidecar dictionaries and catalog comments, bootstrap and approve a glossary, ground columns via packetized reranking, and project `GraphAOntology` YAML with zero SQLite writes:

```bash
# 1. Profile local files + sidecar dictionary + DB catalog comments (single + composite containment)
uv run opendv --json model profile \
  --sources-file manifest.json \
  --sidecar data_dictionary.xlsx \
  --include-catalog-comments \
  --out profile_bundle.json

# 2. Inspect live Layer-1 JSON Schemas and emit cluster-sharded bootstrap packets
uv run opendv --json ontology spec --part all
uv run opendv --json ontology glossary \
  --action emit-packet \
  --profile profile_bundle.json \
  --mode cold_start \
  --out boot_pkts.json

# 3. Validate draft YAML (runs zero-LLM symbolic coverage_preview with 0 receipts) & approve
uv run opendv --json ontology glossary \
  --action validate \
  --draft-in draft_glossary.yaml \
  --profile profile_bundle.json
uv run opendv --json ontology glossary \
  --action approve \
  --draft-in draft_glossary.yaml \
  --approved-by steward \
  --out glossary.yaml

# 4. Emit packed rerank packets (or finalize from RerankResultBundle JSON / deterministic_only)
uv run opendv --json ontology ground \
  --profile profile_bundle.json \
  --glossary glossary.yaml \
  --knowledge-source auto \
  --emit-rerank-packets rerank_pkts.json
uv run opendv --json ontology ground \
  --profile profile_bundle.json \
  --glossary glossary.yaml \
  --knowledge-source auto \
  --rerank-results rerank_res.json \
  --out grounding_resp.json

# 5. Project composite GraphAOntology YAML for Step-6 opendv model verify
uv run opendv --json ontology project \
  --grounding grounding_resp.json \
  --profile profile_bundle.json \
  --glossary glossary.yaml \
  --out graph_a.yaml
```

---

### 5.7 Mode-2 Cold-Start Arbitrary-Domain Managed Flow (`HOLD_CHECKPOINTED` & Wave-2 Confirm)

For managed `.opendv/projects/<id>/` runs without a pre-authored glossary, `domain_mode=arbitrary` executes Phase A -> zero-LLM preview (`0` receipts) -> `HOLD_CHECKPOINTED` steward approval -> Phase B:

```bash
# 1. Initialize arbitrary-domain project and attach sources with sidecar + catalog comments
uv run opendv project init --project northwind_demo --namespace retail_ops --domain-mode arbitrary
uv run opendv source attach \
  --project northwind_demo \
  --kind sqlite \
  --uri northwind.db \
  --sidecar northwind_dict.csv \
  --include-catalog-comments

# 2. Launch Step 4 (Phase A auto-bootstraps draft glossary and pauses at HOLD_CHECKPOINTED, exit 5)
uv run opendv ontology construct --project northwind_demo --wait

# 3. Steward inspects preview, optionally rejects with feedback or edits, and approves -> Phase B resumes
uv run opendv --json ontology glossary \
  --project northwind_demo \
  --action reject \
  --expected-sha256 <draft_sha> \
  --feedback "Include Employees self-hierarchy and Order Details composite key"
uv run opendv --json ontology glossary \
  --project northwind_demo \
  --action approve \
  --draft-in edited_glossary.yaml \
  --expected-sha256 <draft_sha> \
  --approved-by steward \
  --wait

# 4. After importing an exported .opendv.zip on another machine, confirm imported_unverified pin (v{N+1:04d})
uv run opendv --json ontology glossary \
  --project northwind_demo \
  --action confirm \
  --expected-sha256 <imported_sha> \
  --approved-by steward
```

---

## 6. Privacy, PII Containment & Anti-Tamper Receipt Governance

1. **Pre-Masking Shape Stats (`ColumnShapeStats`):** Step-2 profiling computes regex checksum hit-ratios and bounded length/min/max stats *in memory* before masking, clearing `length_min`/`length_max`/`numeric_min`/`numeric_max` to `None` and keeping `observed_enum_values == []` whenever PII is detected (`pii_suppressed=True`).
2. **Sample-Free, URI-Free Agent Packets (`RerankColumnPacket`):** Agentic reranking never receives raw `sample_values`, `observed_enum_values`, or raw ontology URIs—only stripped type/shape metadata, integer candidate indices, `untrusted_description` (nonce-fenced inside `<<<UNTRUSTED_TABLE_DATA_{n}>>>` in `_grounding_reranker.py`), and labels/definitions.
3. **Strict Sanitization Order & Zero Placeholder Leaks (`REDACTED_PLACEHOLDER_LEAK`):** `pii_core.sanitize_untrusted_text()` unescapes HTML entities (`&#64;`), strips zero-width/bidi control chars, removes non-SQL HTML tags, runs `strip_pii_spans(..., strip_placeholders=True)` + `ensure_no_redacted_placeholder()`, and **only then** truncates (`512` col / `1,024` table) so truncated `[REDACTED_` prefixes can never leak. `_grounding_reranker.py` scans every field before calling `AgentHarnessPort`.
4. **Hardened Sidecar & Archive Ingestion (`_zip_xml_guard.py`):** Blocks zip bombs (`> 10 MiB` archive, `> 64 MiB` XML, `> 100:1` ratio, `> 50,000` cells) and UTF-8/UTF-16 `<!ENTITY>` XXE payloads across both `extract_xlsx()` and `sidecar_dict.py` (`413` / `422`).
5. **Externally Pre-Masked Safety Gate:** When external callers pass `<MASKED_PII>` samples without `precomputed_shape`, `CalibrationOutcome` records $n_{\text{eff}} = 0$, widens CIs, blocks `MATCHED`, and emits `AMBIGUOUS` with `review_reason="unverified_masked_values"`.
6. **`draft_glossary` Quarantine, `GroundingReceipt` & `.opendv.zip` Anti-Laundering (`SCEN-07`):**
   - Unapproved Phase-A drafts run with `origin_kind="draft_glossary"`, quarantined by `OverlayKnowledgeSource` and `_grounding_orchestrator.py` so **`0` `server_verified` receipts** are minted during `HOLD_CHECKPOINTED`.
   - Step-5 commits verify that non-null `grounding_receipt_id`s belong to `server_verified` receipts matching the target URI, table binding scope, and profile `schema_fingerprint`.
   - Exporting a `.opendv.zip` archive includes `pinned_glossaries.json` and `catalog_descriptions.json`; importing marks imported receipts and pins as `provenance="imported_unverified"` until `--action confirm` appends an immutable `v{N+1:04d}` `local_steward_pinned` revision (`SCEN-07`).

---

## 7. Troubleshooting Common Errors & Error Codes

| Symptom / Error Code | HTTP / Exit | Why It Triggered | Exact Fix |
| :--- | :---: | :--- | :--- |
| **`AGENT_NOT_CONFIGURED`** | `422` / `2` | Standalone `ground` ran in default `mode="agentic"` without a configured harness provider or secret. | Configure a harness (`opendv settings set --harness-provider ...` + API key) or pass `--mode deterministic_only --skip-reason "..."`. |
| **`SYNTAX_INVALID_ARGUMENT`** (`Invalid JSON` / flags / glossary size / HTTP `> 50/500`) | `400` / `2` | `--input` JSON has a UTF-8 BOM (`\ufeff`), `--api-url` used with Mode 1, `--glossary` passed with `fibo` or draft JSON, YAML `&a`/`*a` aliases or ReDoS `pattern`, glossary exceeded `8 MiB` local (`2 MiB` HTTP), or HTTP `POST /api/v1/ontology/ground` exceeded `50` tables / `500` cols (`HttpOntologyGroundReq`). | Strip UTF-8 BOM, remove `--api-url` on Mode 1, remove YAML anchors, prune trivial (`Row 10`) glossary terms, or use local CLI (`1,000/20,000` ceiling). |
| **`ARCHIVE_SIZE_LIMIT_EXCEEDED`** | `413` / `2` | XLSX/ZIP sidecar exceeded `10 MiB` archive / `64 MiB` XML / `100:1` ratio / `50,000` cells (`_zip_xml_guard.py`). | Prune trivial sheets or split oversized sidecars into CSV/multiple files. |
| **`HOLD_CHECKPOINTED`** | `202` / `5` | Mode-2 `ontology construct` paused at Phase-A `glossary_approval` (`0` receipts minted) or clarification hold. | Review `draft_glossary_yaml` + `coverage_preview` and run `opendv ontology glossary --project <id> --action approve\|reject --expected-sha256 <sha>`. |
| **`UNCERTIFIED_DRAFT`** | `202` / `5` | Phase A or Phase B hit `phase_a_budget`/`phase_b_budget` checkpoint on a wide catalog. | Resume from checkpoint (`ontology construct` / `ontology glossary --action bootstrap`). |
| **`REVISION_CONFLICT`** | `409` / `4` | `If-Match` / `--expected-sha256` was missing, empty, wildcard `"*"`, or did not match the current `draft_sha256`/`patch_sha256`/`glossary_sha256`. | Fetch the latest staged draft/pin SHA-256 and retry with the exact digest. |
| **`LOOPBACK_ORIGIN_FORBIDDEN`** | `403` / `2` | Remote HTTP request supplied a local `fibo_pack`/`glossary_path`/`sidecar_paths`, or loopback path escaped `[workspace_root, packs/fibo]`. | Keep custom asset paths inside `OPENDV_WORKSPACE_ROOTS` / workspace root on loopback, or pass inline `GroundingRequest` remotely. |
| **`REDACTED_PLACEHOLDER_LEAK`** | `422` / `2` | A `<MASKED_PII>` or `[REDACTED_*` literal appeared inside a serialized LLM rerank prompt or `RerankResultBundle`. | Remove redaction placeholders from `steward_notes` or `rerank_res.json`; rely on automatic raw-PII stripping. |
| **`ONT_EVO_CONTRACT_VIOLATION`** | `422` / `2` | Proposal cited a tampered, `draft_glossary`, `skos:relatedMatch`, or `imported_unverified` receipt, or `ground --glossary` received `GlossaryDraftBundle` JSON. | Approve/pin the glossary first (`--action approve` or `--action confirm` for imported bundles) and mint fresh `server_verified` receipts in Phase B. |
| **`REFERENCE_PACK_INTEGRITY_FAILURE`** | `500` / `1` | FIBO Pack v2 JSON failed schema validation (`pack_schema_version="2.0.0"`) or SHA-256 verification. | Re-download/recompile via `scripts/vendor_fibo.py` and verify via `opendv ontology fibo-sync --pack-file ...`. |
| **`ARCHIVE_SECURITY_VIOLATION`** | `422` / `2` | `_zip_xml_guard.py` or `vendor_fibo.py` detected traversal, symlinks, ADS, UTF-8/UTF-16 `<!ENTITY>` XXE, or zip-bomb ratios. | Supply a clean ZIP/XLSX without symlinks, external XML entities, or excessive `<dimension>` spans. |
| **PowerShell `cusip` / `email` stays `AMBIGUOUS` (`unverified_masked_values`)** | Exit `0` | Passed `"<MASKED_PII>"` without Step-2 `precomputed_shape` or ran `deterministic_only` with too few non-null samples. | Attach/profile source through `opendv source attach` or `model profile`, and run `mode="agentic"` on ambiguous shorthands. |
