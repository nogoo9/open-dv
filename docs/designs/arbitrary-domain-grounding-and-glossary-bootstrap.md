# Arbitrary-Domain Grounding, Cold-Start Glossary Bootstrap & Schema Description Support

*   **Author:** Eterna2
*   **Status:** Implemented (v2.0.0)
*   **Date:** 2026-11-28
*   **Living Architecture:** Historical feature design record; see [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) for current system topology.

--------------------------------------------------------------------------------

## Overview

`open-dv` V2 runs a seven-step pipeline (Steps 1–3 source attachment and profiling; Step 4 semantic discovery and ontology grounding into `GraphAOntology`; Step 5 ontology commit; Step 6 Data Vault 2.0 synthesis and verification into `CertifiedVaultIR`; Step 7 five-zone `Z0`–`Z4` DDL/DML and dbt compilation). The existing Layer-2a grounding engine (`src/opendv/grounding/`) maps financial schemas against the bundled Financial Industry Business Ontology (`FIBO`) Pack v2 (`2,240` classes, `767` properties, `942` individuals). However, it fails on **cold start** for non-financial domains (healthcare, e-commerce, manufacturing, SaaS) and legacy warehouses lacking a pre-authored `glossary.yaml` or declared SQL foreign keys.

This design resolves arbitrary-domain and legacy-table cold start across Steps 2–6 along `open-dv`'s 5-layer DAG:

*   **Non-destructive description and containment extraction (Steps 2–3, Layer 2b):** Extracts raw table and column comments from structured catalogs (`databricks_uc`, `duckdb`, `sqlite`, `parquet`) and tabular sidecar dictionaries (`CSV`, `XLSX <= 10 MiB`, strict GFM pipe-table `Markdown`). All descriptions pass extraction-time PII stripping into `CatalogDescriptionBundle` with a bounded `SidecarMatchReport`, while physical `SourceProfile` and `schema_fingerprint` stay byte-identical. Pure in-memory `containment.py` switches to an inverted target index supporting cross-table, cross-source, composite PK/FK (`arity 2..4`), local-only post-profile `target_key_digests`, and same-table self-referencing hierarchies without integer-collision false positives.
*   **On-the-fly multi-word boilerplate removal and secondary BM25 recall (Layer 2a):** Persists raw PII-stripped `CatalogDescriptionBundle` entries per source (`src:{source_id}`) and computes a multi-word Document Frequency (`DF`) stoplist once per catalog inside Layer 2a (`_desc_cleaner.py`). Runs opacity-gated secondary BM25 recall (`_desc_recall.py`) that rescues opaque headers (`f_042`, `matnr`) with strictly positive `phi_lex` log-odds while blocking fast-path and `skos:exactMatch` promotion and preserving bit-exact clean FIBO calibration.
*   **Sequential glossary bootstrap, multi-key projection, and Mode-1 parity (Layers 3–5):** Replaces hardcoded Step-4 FIBO defaults and finance-only prefixes with a containment-backed `GlossaryDocument` (`+played_by`, `+role`), auto-pruned against `Row 10` and trivial single-table attributes (`<= 8 MiB` local YAML ceiling). Separates control-plane `glossary/{approve,reject,confirm}` endpoints from async Step-4 `DiscoveryRunHelper` runs (Phase A bootstrap + zero-LLM symbolic preview -> `HOLD_CHECKPOINTED` -> approve/pin -> Phase B single post-pin `ground_columns_orchestrated()` + `@table-cluster-scout`/`@ontology-first-mate` MCP discovery). Wires composite PK/FK projection (`arity 2..4`) atomically through `_grounding_projection.py` and `modeling/prompts.py`, and adds Mode-1 CLI parity (`61 -> 64` subcommands).

Structurally, this feature remains part of the **Ontology Grounding component** (`src/opendv/grounding/` and `docs/components/grounding/`, Steps 2–5)—mirroring `modeling` (`src/opendv/modeling/` and `docs/components/modeling/`, Step 6)—rather than introducing a third component; its Layer-2b (`sources/`), Layer-4 (`service/`), and Layer-5 (`cli/`/`api/`) extensions are documented in the Grounding 4-doc suite with a brief cross-reference in `modeling` for composite keys. Because `open-dv` V2 is pre-release, no legacy backward-compatibility shims are required. Strict downward layer boundaries (`V2_LAYER_BANS`), `< 5,000`-token modules (`D16`), cross-surface OpenAPI/runtime parity, zero seeded PII leaks, and zero FIBO calibration regression take priority.

### Plain-English Term Reference

| Term | Meaning in This Design |
| :--- | :--- |
| **`SourceProfile` & `schema_fingerprint`** | Immutable physical schema snapshot of a source (table names, column names, SQL types, PK/FK constraints, shape stats). Its hash anchors Step-6 proving caches and Step-5 `GroundingReceipt`s, so metadata never mutates it. |
| **`CatalogDescriptionBundle` & `SidecarMatchReport`** | Per-source artifact holding PII-stripped raw descriptions (from DB catalogs or sidecars) plus matched counts, unmatched/ambiguous totals, and `coverage_pct`. Precedence: `steward_note > sidecar_description (DF-cleaned) > raw_catalog_comment (DF-cleaned)`. Stewards author `steward_note` via CLI/UI ontology note edits. |
| **`Document Frequency (DF)` & `steward_note`** | `DF` counts how often 2–3 word phrases repeat across catalog descriptions (`> 35%` across `>= 2` tables signals boilerplate). `steward_note` is trusted human guidance attached to a column or concept in the workbench/CLI. |
| **`PkContainmentOverlap` & `target_key_digests`** | Data-proven single- or multi-column value containment (`left_cols ⊆ right_cols`) over salted hashes. For incomplete local tables (`is_complete_table=False`), `profiler.py` computes up to `10,000` sorted `uint64` `target_key_digests` post-`TableProfile` (`<= 1,000,000` global). |
| **`PROVING_SALT` & `cluster_id`** | `PROVING_SALT` is the project-scoped HMAC salt (or Mode-1 batch salt) used for reproducible PII tokenization and containment digests. `cluster_id` is the profiler's connected-component/domain cluster ID used to partition oversized catalogs into `<= 40`-table / `<= 300`-column shards. |
| **`Wave-1` / `Wave-2` & `EvolutionLockSpec`** | Multi-wave onboarding (`SCEN-09`): `Wave 1` locks initial Hub BKs and Links inside `EvolutionLockSpec` at commit time. `Wave 2+` attaches new tables additively, adding `sal_*` crosswalks (`DV-EVO-003`) or `GlossaryPatchProposal` terms without mutating locked Wave-1 Hub BKs. |
| **`draft_glossary` vs. `PinnedGlossaryRevision`** | Unpinned draft glossaries (`origin_kind="draft_glossary"`) drive a zero-LLM symbolic preview during `HOLD_CHECKPOINTED` while blocking `server_verified` receipts until steward approval pins `PinnedGlossaryRevision` (`glossary_sha256` + `parent_sha256`). |
| **`OverlayKnowledgeSource`** | Wave-2+ multi-wave adapter (`grounding/kernel/overlay.py`) composing committed `GraphAOntology` terms and steward pins over the active base `KnowledgeSource` (FIBO or `PinnedGlossaryRevision`). |
| **Steps 2–7, `Z0–Z4`, `V1–V6`, `CERTIFIED_FAST`, `@ship-vault`** | Steps 2–3 extract/profile sources; Step 4 builds `GraphAOntology`; Step 5 commits it; Step 6 runs `@ship-vault` (Data Vault modeling agent) and deterministic `V1–V6` verifiers into five zones (`Z0`–`Z4`), reaching `CERTIFIED_FAST` (zero verification errors) or `CERTIFIED` (with critics); Step 7 compiles target SQL/dbt. |
| **Path A / Path B1 / Rows 4, 6, 8, 9, 10** | Grounding/projection routes: `Path A` = grounded standard mapping (receipt-backed); `Path B1` = `NO_MATCH(out_of_vocabulary_domain)`; `Row 4` = enumeration (`AP-12`/code); `Row 6` = relationship/FK (`lnk_*`/`hal_*`); `Row 8` = conflict hold; `Row 9` = `Path B1` fallback; `Row 10` = `technical_surrogate`/`system_audit_metadata` exclusion. |
| **`AP-12`, `MAS`, `CDK`, `BK`, `BKCC`, `hal_*`, `sal_*`, `TMP-03`** | DV 2.0 constructs: `AP-12` = lookup reference table (`ref_*`, no Hub); `MAS` = Multi-Active Satellite keyed by Hub BK + Child Dependent Key (`CDK`, e.g., `seq_no`, `line_no`); `BK`/`BKCC` = Business Key / Collision Code; `hal_*` = Hierarchical Link; `sal_*` = Same-As Link; `TMP-03` = unresolved FK stub. |
| **Calibration Terms (`phi_lex`, `hit_gate_cap`, `m_obs`, `w_sum_obs`, `REDACTED_PLACEHOLDER_LEAK`)** | Internal scoring terms (`calibration.py`, `lexical.py`): `phi_lex = 2 * lex_score - 1` (lexical log-odds evidence); `hit_gate_cap = 0.6400` (ceiling on definition-only matches); `m_obs`/`w_sum_obs` (observed evidence count and weight sum); `REDACTED_PLACEHOLDER_LEAK` (`422` error when `<MASKED_PII>`/`[REDACTED_*]` leaks into prompts). |
| **Work-Packet Phases & Repo Rules (`FR-INT-02`, `REQ-DOC-01`, `SCEN-07`, `D16`, `T14`, `V2_LAYER_BANS`, `JCS`, `@ontology-first-mate`, `@table-cluster-scout`)** | Work Packets represent conceptual `prepare` -> `solve` -> `apply` stages realized by CLI flags (`--emit-packet`/`--emit-rerank-packets`, external agent edit, `--action validate`/`--rerank-results`). `FR-INT-02` = security/PII controls; `REQ-DOC-01` = doc sync requirement; `D16` = `< 5,000` `cl100k_base` tokens/module; `T14` = architecture gate tests; `V2_LAYER_BANS` = DAG import rules; `JCS` = RFC 8785 canonical JSON; `@ontology-first-mate` = Step-4 coordinator; `@table-cluster-scout` = cluster inspector. |

--------------------------------------------------------------------------------

## The Problem

Codebase inspection of `feat/arbitrary-domain-grounding` (`67d2cdd`) identified five structural gaps blocking arbitrary-domain and legacy-warehouse adoption:

1.  **Cold-Start Edge Collapse & Hardcoded FIBO Assumptions in Step 4:**
    *   Without a glossary or declared SQL `fk_ref`s, grounding abstains as `NO_MATCH(out_of_vocabulary_domain)` (`Path B1`), and `_grounding_projection.py` (`Row 9`) maps every `Path B1` column to an attribute—losing Links, `MAS` child tables, junctions, and self-referencing hierarchies.
    *   `coord_ground_columns` (`_mcp_grounding_tool.py:390`) hardcodes `FiboKnowledgeSource`, `_discovery_run_ctx.py:115-128` defaults missing `reference_pack_id` to `"fibo-core"`, `_ontology_human_ops.py:67-97` and `_ontology_deltas.py:319` hardcode `FiboPackQueryAdapter()` in `rescore_mapping()` (zeroing confidence to `0.0000` on glossary edits), and `opendv ontology ground` defaults `--knowledge-source` to `"fibo"`.
2.  **Computed Containment Overlaps Are Unwired, Quadratic, Single-Source Only, Single-Column Only & Collision-Prone:**
    *   `profiler.py:448-453` computes `PkContainmentOverlap`s, yet `grounding_adapter.py`, `engine.py`, and `_grounding_projection.py` never consume them—leaving Step 4 dependent on finance-only `FOREIGN_ROLE_PREFIXES`. Existing projection helpers (`_grounding_projection.py:64-192`), `modeling_stateless.py:193-198`, `verifier/hint_survey.py:110-116`, `_discovery_run_ctx.py:86-97`, and `OntologyRelationship` assume single-column PK/FK edges, even though Step-6 `LinkParticipantSpec` (`models/vault_ir.py:153-159`) already supports multi-column `source_col_names`.
    *   `_discovery_sources.py` profiles one source at a time, omitting cross-source containment across separate attaches.
    *   `src/opendv/sources/containment.py` runs an all-pairs intersection ($O(C^2)$ across columns), skips same-table edges (`containment.py:96`) and 1-table sources (`profiler.py:448`), ignores `table_sample_flags` (`containment.py:69`), drops low-cardinality hierarchies via `min_hashes=10`, misses `"101.0" != "101"` normalization, ignores DuckDB `FOREIGN KEY` constraints (`duckdb_constraints()`), and falsely matches small-integer measures or unrelated auto-increment `id (1..200)` PKs.
3.  **Catalog & Sidecar Descriptions Are Unextracted and Unsafe for Direct Recall:**
    *   None of the four metadata-bearing structured connectors (`databricks_uc`, `duckdb`, `sqlite`, `parquet`) extract database comments, and no deterministic tabular sidecar reader exists for Excel/CSV/Markdown data dictionaries. (`_extractors.py:133-168` also queries UC columns in per-table loops.)
    *   `engine.py:279-284` ignores sanitized descriptions during lexical recall, leaving opaque headers (`f_042`, `matnr`, `dx_cd`) at zero recall in deterministic and MCP runs. Concatenating raw descriptions directly into BM25 dilutes `query_self_score`, trips `has_name_or_syn_hit`, risks raw PII leaks or `REDACTED_PLACEHOLDER_LEAK`, and breaks FIBO calibration.
4.  **Draft-Glossary Quarantine Gaps & Missing Project Persistence:**
    *   `GlossaryKnowledgeSource` hardcodes `origin_kind="reference_standard"`. Loading an unapproved draft glossary without Layer-4/Layer-2a quarantine and commit holds risks minting `server_verified` receipts without steward approval (`SCEN-07`).
    *   `project.sqlite` (`VALID_REV_KINDS`) and `.opendv.zip` do not persist pinned glossaries or raw catalog description bundles, breaking Wave-2 reproducibility and `rescore_mapping()` across machines.
5.  **Scale Ceilings, Non-Resumable Budgets & Mode-1 External-Agent Parity Gaps:**
    *   `GroundingRequest` (`models/grounding.py:134-135`), `grounding_adapter.py:70-71`, and `discovery_svc.py:411-417` cap `50` tables / `500` columns; `STEP4_DEFAULT_BUDGET` caps `24` turns; `MAX_GLOSSARY_BYTES` caps YAML at `2 MiB`; and `LexicalIndex` runs a linear Python scan.
    *   Unlike `opendv model {spec, profile, verify, run}`, `opendv ontology` lacks `spec`, `glossary`, and `project` stateless commands, cannot consume `ProfileBundle` directly without `project.sqlite` writes, and lacks external-agent Work-Packet seams.

--------------------------------------------------------------------------------

## Goals

*   **Immutable Physical Profiles & Non-Destructive Description Extraction:** Extract raw comments from `databricks_uc` (3 bulk schema-wide queries), `duckdb` (plus single/composite `FOREIGN KEY`s via `duckdb_constraints()`), `sqlite` (trailing `--` DDL comments), and `parquet` (Arrow/Spark KV metadata), plus structured sidecars (`CSV`, shared zip/XXE-hardened single-pass `XLSX <= 10 MiB`, strict GFM `Markdown`). Normalize schema-qualified names (`Sales.SalesOrderDetail`), spaces (`[Order Details]`), and mixed casing consistently across `sidecar_dict.py`, `_grounding_projection.py` Vault slugs, and Step-7 double-quoted DuckDB identifiers (`"Order Details"`). Store PII-stripped raw text in `CatalogDescriptionBundle` with `SidecarMatchReport` (`steward_note > sidecar_description > raw_catalog_comment`), keeping `SourceProfile` and `schema_fingerprint` byte-identical.
*   **In-Memory Multi-Key & Cross-Source Containment:** Replace all-pairs scans in `containment.py` with an inverted target index over cached proving samples plus post-profile local-only `target_key_digests` (`<= 10,000`/key, `<= 1,000,000` global, `pk_ord`-ordered keys, derived on local sources using `PROVING_SALT` in `profiler.py`). Compute `overlap_ratio = |non_null_non_sentinel_left ∩ right| / |non_null_non_sentinel_left|` with `>= min_hashes` distinct non-null values so nullable real FKs (e.g., 85%-NULL `SalesPersonID`) and small real self-hierarchies (e.g., 9-row `Employees.ReportsTo`, `min_hashes >= 2`, `non_self_ratio >= 0.25`) evaluate accurately, while lookups exceeding `10,000` distinct keys (`d_icd_diagnoses`) log `target_digests_tables_capped` / `sampled_mismatch` and fall back to glossary/description recall. Support composite PK/FK (`arity 2..4`) wired end-to-end across Steps 2–6, small lookup tables (`min_hashes >= 2` for `right.row_count_est <= 25`), `CanonicalSentinel` skipping, and `INT_SEQ` collision suppression routed solely to `ContainmentDiagnostics`.
*   **On-the-Fly Multi-Word DF Cleaning & Positive-Log-Odds Secondary BM25:** Persist raw `CatalogDescriptionBundle`s per source and compute a multi-word DF boilerplate stoplist (`>= 2`-word n-grams across `>= 2` tables, `> 35%` DF) once per catalog. Run posting-list secondary BM25 (`_desc_recall.py`) only when `primary_top1_name_score < 0.55` or (`calibration._OPAQUE_RE` matches with `< 0.80`), mapping qualifying hits (`>= 0.35`) monotonically into `[0.52, 0.62]` so `phi_lex in [+0.04, +0.24]` strictly under `hit_gate_cap = 0.6400`, with hard fast-path/`skos:exactMatch` vetoes, domain-neutral `GlossaryKnowledgeSource` calibration, and bit-exact FIBO held-out invariance.
*   **Unified Sequential Step-4 Bootstrap, Multi-Key Projection, `agy` Parity & Quarantine:** Extend `GlossaryTermSpec` (`played_by`, `role`, `"party_role"`, `"agreement"`, `"temporal"`, `"quantity_measure"`), prune `Row 10` / trivial single-table attributes during auto-bootstrap, and raise local `MAX_GLOSSARY_BYTES` to `8 MiB`. Have `_glossary_bootstrap.py` request a compact flat-list `BootstrapDraftOutput(terms: list[BootstrapTermItem])` (`< 4,096`-byte JSON Schema, zero `additionalProperties` dict maps so `agy --json-schema` stays in constrained decoding), assemble sorted `GlossaryDocument` YAML deterministically in Python (`yaml.safe_dump(..., sort_keys=False)`), run a bounded `max_validation_retries=2` repair loop, and register `"glossary-bootstrapper"` on `gemini-3.8-flash-low` in `subprocess_runner.py`. Run Step 4 sequentially inside `DiscoveryRunHelper`: Phase A -> zero-LLM symbolic preview (`origin_kind="draft_glossary"`, `0` receipts) -> `HOLD_CHECKPOINTED` -> approve/edit/reject/confirm -> `PinnedGlossaryRevision` pin (`v0001`, `parent_sha256`) -> Phase B (one post-pin `ground_columns_orchestrated()` pass). For MCP-capable harnesses (`claude-cli`, SDKs), `@table-cluster-scout` consumes enriched `scout_inspect_table_cluster` (`<= 64 KiB`) and `@ontology-first-mate` reads cached paginated `ground_columns`; for non-MCP `agy` subprocess runs (`provider_name == "agy"`), Phase B auto-stages receipt-backed deterministic `project_grounding_to_deltas()` proposals (`origin="grounded_projection"`), injects a compact **Post-Pin Projection Digest** into `format_step4_prompt()`, and replaces the `tbl.columns[:12]` clip (`_discovery_run_ctx.py:285`) with PK/FK-first column selection + overflow count.
*   **Cross-Surface Parity, Checkpointed Scale & Self-Contained Bundles:** Enforce `50/500` via dedicated `HttpOntologyGroundReq` at the HTTP edge while lifting `GroundingRequest`, `grounding_adapter.py`, and `discovery_svc.py` to `1,000` tables / `20,000` columns; pack multi-table rerank batches with `table_id`/`signature_id`; separate Phase-A and Phase-B budgets with `UNCERTIFIED_DRAFT` checkpoint resume; export full `pinned_glossary` history + `catalog_descriptions` in `.opendv.zip` with `imported_unverified` confirmation; and expose Mode-1 CLI parity (`61 -> 64` subcommands).
*   **Falsifiable Multi-Domain & Real-Data `agy` UAT Evaluation:** Verify on 4 synthetic domains plus the 6-dataset real-data + real-`agy` live UAT matrix (`UAT-ARB-01..06`, covering Mode-2 managed `agy`, Mode-1 external `agy` driving the stateless CLI, zero-FK clone FK F1 oracles, and Step-7 DuckDB `compile`/`migrate`/`SELECT COUNT(*) >= 1` proof) alongside noisy-comment FIBO perturbation and clean held-out FIBO (`top1_acc=0.9615`, `no_match_f1=0.875`, `ECE=0.0332`, `cusip_fast_path_ok=true`, `<= 0.02` noisy delta across `top1_acc`/`no_match_f1`/`ECE`; FK F1 `>= 0.85`; self-hierarchy Precision `>= 0.90` / Recall `>= 0.80`; surrogate-int FP `<= 5%`; projection role accuracy `>= 0.88`; `Row 6` vs `Row 9`/`AP-12` accuracy `>= 0.95`; opaque-header Top-1 lift `>= +15 pp` / Top-3 `>= +20 pp`; `100%` glossary validity; `0` draft `server_verified` receipts; 250-table local containment + BM25 `< 5 s` / `< 512 MiB` RSS; Mode-1 & Mode-2 UAT passing `CERTIFIED_FAST` and Step-7 SQL row counts).

--------------------------------------------------------------------------------

## Non-Goals

*   **Separate Runtime LLM Edge/Role Classifier Pass:** Avoids redundant LLM passes over every column, Step-4 budget exhaustion on 100+ tables, and conflicting classifications outside `glossary.yaml`.
*   **Internal LLM Description Cleaner or Persisted Cleaned-Description Pipeline in v1:** Persisting only raw `CatalogDescriptionBundle` records and stripping multi-word DF boilerplate once per catalog avoids extra persistence and token burn; an internal LLM cleaner waits for noisy-description ablation.
*   **Partial Rerank-Assignment Cache Replay Across Steward Edits:** Zero-LLM symbolic preview (`< 1 s`) plus one post-pin agentic grounding pass avoids positional `selected_index` IDF drift and rescue-mutation amnesia.
*   **Coordinator Raw Schema MCP Tools Violating `@ontology-first-mate` Hard Rule 1:** Cluster descriptions and containment enrich `@table-cluster-scout` (`scout_inspect_table_cluster`) and cached `ground_columns`, without exposing raw table inspection directly to `@ontology-first-mate`.
*   **Dynamic Third-Party Plugin Loader:** Stateless CLI/service Work Packets deliver external-agent decoupling without plugin-discovery or sandboxing overhead.
*   **Mutating Physical `SourceProfile`, Auto-Approving Drafts, or Glossary Deprecation Repinning:** Physical schemas stay immutable; drafts never mint `server_verified` receipts; Wave-2 patches are additive; base `KnowledgeSource` remains single-pack (`fibo` or `pinned_glossary`).
*   **Free-Form Prose Scraping (Module 1B), React Workbench UI & V2 Compatibility Shims:** Sidecars stay tabular (`CSV`/`XLSX`/`Markdown`); UI approval drawers and backward-compatibility shims are out of scope.

--------------------------------------------------------------------------------

## Open Questions

None. All architectural decisions are locked:
1. **Preview vs. Pin:** Zero-LLM symbolic preview during `HOLD_CHECKPOINTED` + one authoritative post-pin `ground_columns_orchestrated()` pass.
2. **Multi-Key Composite PK/FK (`arity 2..4`):** Wired end-to-end across DuckDB/in-memory containment, `_pick_keys()`, composite `OntologyRelationship` projection, `_discovery_run_ctx.py` allowlists, `modeling/prompts.py`, and `LinkParticipantSpec`.
3. **Description Storage & Cleaning (`2A`):** Per-source raw `CatalogDescriptionBundle` persistence (`src:{source_id}`), one-pass multi-word DF cleaning in Layer 2a, auto-bootstrap pruning of `Row 10`/trivial attributes, and `8 MiB` local `MAX_GLOSSARY_BYTES`.
4. **Local-Only `target_key_digests` & Shared Security Guards:** Post-`TableProfile` local-only `target_key_digests` (`<= 10,000`/key, `<= 1,000,000` global, `pk_ord`-ordered) inside `profiler.py`, shared Layer-2b `_zip_xml_guard.py` across `extract_xlsx` and `sidecar_dict.py`, and trailing `--` SQLite DDL scanning.
5. **Sequential Step-4 Orchestration & Cross-Surface Parity:** Control-plane `glossary/{bootstrap,approve,reject,confirm}` paired with `DiscoveryRunHelper`, enriched `@table-cluster-scout` + cached `ground_columns` (`<= 64 KiB`), retained `"draft_glossary"` quarantine + `GlossaryPatchProposal`, and `HttpOntologyGroundReq` (`50/500`) alongside lifted internal/CLI `GroundingRequest` (`1,000/20,000`).
6. **`agy` Non-MCP Parity, Real-Data Containment & Live UAT:** Non-MCP `agy` print runs receive Phase-B auto-staged receipt-backed projection deltas, a Post-Pin Projection Digest, and PK/FK-first column selection; Phase A uses `< 4,096`-byte flat-list `BootstrapDraftOutput` with deterministic Python YAML assembly and `max_validation_retries=2`; real-data containment uses non-null/non-sentinel denominators (`SalesPersonID`, 9-row `Employees`), quoted identifiers (`"Order Details"`), and Step-7 DuckDB verification across `UAT-ARB-01..06`.

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### Critical Path Coverage Matrix

| CUJ | Critical Path Covered | Primary Failure Modes Guarded |
| :--- | :--- | :--- |
| **CUJ 1** | Managed `agy` cold-start `construct` -> zero-LLM preview -> **reject/re-draft, edit & approve** -> Phase-B digest -> **Step-7 DuckDB SQL** | Unapproved Path A receipts, non-MCP `agy` zero-receipt drop, `> 4096` byte `--json-schema` failure, quoted SQL table-name breakage |
| **CUJ 2** | Multi-source attach -> Layer-4 cross-source containment -> Wave-2 `GlossaryPatchProposal` & `sal_*` (`SCEN-09` / `DV-EVO-003`) | Missing cross-source joins, human `RenameConcept` blocked by receipt checks, `0.0000` `rescore_mapping()` wipe |
| **CUJ 3** | Live external `agy` driving zero-LLM stateless CLI E2E (Mode-1 parity with composite PK/FK on TPC-DS) | Hidden `.opendv/` writes, Mode-1 multi-shard packet loss, composite Hub/Link/`MAS` column loss |
| **CUJ 4** | Precedence across multi-tenant composite PK/FKs (`tenant_id`), `AP-12` lookup, `played_by`/`role`, conflicts & `hal_*` | Stripping shared PKs from composite Hubs, colliding relationship URIs, `Row 9` leaking trailing FK cols, small self-hierarchy drop |
| **CUJ 5** | Step-4 Phase-B parity: MCP discovery (`claude-cli`) + auto-staged projection digest & PK/FK-first prompts (`agy`) | Hardcoded `FiboKnowledgeSource`, Hard Rule 1 violation, `tbl.columns[:12]` key clipping on `agy`, dual receipts |
| **CUJ 6** | Catalog comments + real multi-sheet sidecars (`.xlsx` codebook, identifier normalization) & opaque-header recall | Silent sidecar drops on `schema.table`/spaces, UTF-16/OOM Excel failures, negative `phi_lex`, FIBO calibration drift |
| **CUJ 7** | Real nullable FKs, `> 10k` lookup caps, 71-table AdventureWorks / 250-table scale, `8 MiB` ceiling & `UNCERTIFIED_DRAFT` resume | Nullable FK denominator underflow, `d_icd_diagnoses` missing diagnostics, Wave-2 size exhaustion, HTTP `50/500` parity mismatch |
| **CUJ 8** | Adversarial PII-in-comments, prompt injection & `.opendv.zip` anti-laundering (`SCEN-07`) | Pre-truncation `[REDACTED_` leaks, UTF-16 XXE bypass, missing historical glossary receipts, `imported_unverified` dead-end |

### CUJ 1: Managed `agy` Cold-Start `construct`, Reject/Edit/Approve Branches & Step-7 DuckDB SQL

*   **Given**: A steward initializes a non-financial project (`opendv project init --domain-mode arbitrary`) on a real zero-FK-stripped relational catalog (e.g., Northwind with space-named `[Order Details]` and 9-row `Employees.ReportsTo`, or a 50+ table warehouse) and runs `opendv ontology construct --project <id> --wait` with `harness_provider="agy"`.
*   **When**: Phase A short-circuits FIBO reranking, calls `BootstrapDraftOutput` (`< 4,096`-byte JSON Schema) with `max_validation_retries=2` to assemble an auto-pruned `GlossaryDraftBundle`, runs a zero-LLM symbolic preview (`< 1 s`, `origin_kind="draft_glossary"`, `0` receipts), and pauses at `HOLD_CHECKPOINTED`. The steward then exercises these branches:
    1. **Invalid Edit or Reject -> Re-Draft:** Submits YAML with an anchor (`&a`), ReDoS regex, or dangling `target_entity` (testing fail-closed hold preservation), OR runs `--action reject --expected-sha256 <draft_sha> --feedback "..."` followed by bounded Phase-A re-drafting.
    2. **Edit & Approve (or Clean Approve):** Modifies terms via `--draft-in edited.yaml --expected-sha256 <draft_sha> --approved-by steward --wait`, then commits Step-5 `GraphAOntology`, builds Step-6 `VaultSchemaIR`, and runs Step-7 `storage compile --target duckdb_local` -> `storage migrate` -> `SELECT COUNT(*)`.
*   **Then**:
    *   While in `HOLD_CHECKPOINTED`, **0** `server_verified` receipts exist and `commit_ontology()` fails closed (`HOLD_CHECKPOINTED`, exit `5`).
    *   On **Invalid Edit**, approval fails closed with `SYNTAX_INVALID_ARGUMENT` (`400`) or `ONT_EVO_CONTRACT_VIOLATION` (`422`); on **Reject**, `approval_status="REJECTED"` and feedback persist inside `GLOSSARY_AUDIT_EVENT_TYPES` and guide the re-draft.
    *   On valid **Approve**, `PinnedGlossaryRevision` (`v0001`, `parent_sha256`) pins atomically and Layer-5 `RunTaskManager` returns `GlossaryApproveResp` (`202`, `resumed_run_id`). Phase B runs `ground_columns_orchestrated()` once post-pin; under non-MCP `agy`, it auto-stages receipt-backed `project_grounding_to_deltas()` proposals (`origin="grounded_projection"`) and supplies a Post-Pin Projection Digest + PK/FK-first schema summary to `format_step4_prompt()`. Step-5 commits, Step-6 verifies `CERTIFIED` / `CERTIFIED_FAST`, and Step-7 double-quoted DuckDB compilation loads `>= 1` real rows across composite/space-named tables (`[Order Details]`).

### CUJ 2: Multi-Source Cold Start, Cross-Source Containment, Wave-2 `GlossaryPatchProposal` & Human Edits (`SCEN-09`)

*   **Given**: A Wave-1 arbitrary-domain project attaches `erp_orders.parquet` and `crm_customers.csv` separately (sharing project `PROVING_SALT`), where `erp_orders.cust_code` matches `crm_customers.customer_id` and `erp_orders.contact_ref` matches PII-tagged `crm_customers.email`. After Wave 1 pins `PinnedGlossaryRevision` (`v0001`) and locks Hub BKs (`EvolutionLockSpec`), Wave 2 attaches 3 new tables adding entities, aliases, and an alternate customer identifier.
*   **When**: Layer 4 computes project-wide cross-source containment over cached tokenized samples and `target_key_digests`, Wave 2 drafts an additive `GlossaryPatchProposal`, the steward approves (`v0002`), and then runs human `RenameConcept` / `AddSynonym` edits.
*   **Then**:
    *   Cross-source containment detects `erp_orders.cust_code -> crm_customers.customer_id` and logs `pii_asymmetry` / `sampled_mismatch` in `ContainmentDiagnostics`.
    *   Wave 2 quarantines unapproved patch previews under `"draft_glossary"` (`0` new receipts until `v0002` pins with `parent_sha256 == v0001.glossary_sha256`), emits `sal_*` (`DV-EVO-003`) for locked Hubs, composes `OverlayKnowledgeSource`, rescores steward edits via `KnowledgeSource.score()` (`spi.py`), and lets human-edited mappings (`actor == "human"`, `clear_receipts=True`) commit cleanly via `commit_ontology()`.

### CUJ 3: Zero-Internal-LLM External Coding Agent (`agy`) End-to-End Flow (Mode-1 Parity + Composite PK/FK)

*   **Given**: An external coding agent (verified live with `agy` reading `.agents/skills/opendv-grounding/SKILL.md` and `OPENAI_*`/`ANTHROPIC_*`/`GEMINI_*` unset on `opendv`) runs on composite-key Fulfillment or DuckDB TPC-DS (`store_sales(ss_item_sk, ss_ticket_number)`, `inventory(inv_date_sk, inv_item_sk, inv_warehouse_sk)`) schemas with zero declared SQL FKs.
*   **When**: The agent executes this stateless Mode-1 pipeline:
    1. `opendv model profile --sources-file manifest.json --sidecar dict.xlsx --include-catalog-comments --out profile_bundle.json`
    2. `opendv ontology spec --part all`
    3. `opendv ontology glossary --action emit-packet --profile profile_bundle.json --out boot_pkts.json` (outputs `GlossaryBootstrapPacketBundle`)
    4. Author raw `draft.yaml` (`GlossaryDocument`) or `GlossaryDraftBundle` JSON, validate via `--action validate --draft-in <file>` (which computes `coverage_preview` dynamically for raw YAML), and steward-approve via `--action approve --draft-in <file> --out glossary.yaml`
    5. `opendv ontology ground --profile profile_bundle.json --glossary glossary.yaml --emit-rerank-packets rerank_pkts.json`
    6. Author `rerank_res.json` (`RerankResultBundle` JSON), then run `--rerank-results rerank_res.json --out grounding_resp.json`, `opendv ontology project --grounding grounding_resp.json --profile profile_bundle.json --out graph_a.yaml`, `opendv model verify`, and DuckDB Step-7 verification.
*   **Then**: Every command exits `0` with `0` bytes written to `.opendv/` or `project.sqlite`; passing a `GlossaryDraftBundle` JSON to `ground --glossary` fails closed (`ONT_EVO_CONTRACT_VIOLATION`); Hub `Order` / `StoreSale` binds composite keys atomically alongside composite FK Links (`source_col_names`/`target_col_names`) and `MAS` children; and `opendv model verify` achieves `CERTIFIED_FAST`.

### CUJ 4: Structural Precedence on Multi-Tenant Composite Keys, Lookups, Roles (`played_by`), Conflicts & Self-Hierarchies

*   **Given**: A zero-DDL schema containing five cases:
    1. `orders.status_code` matching 3-row `ref_order_status(status_code PK, status_label, sort_ord)`;
    2. Composite PK `orders(tenant_id, order_id)` with composite FKs `orders(tenant_id, customer_id) -> customers(tenant_id, customer_id)` and `orders(tenant_id, product_id) -> products(tenant_id, product_id)` arriving via `Row 9` (`Path B1`);
    3. `account_owner` carrying a `party_role` glossary term with `played_by: Customer` and `role: OwnerRole`;
    4. `orders.region_id` with uncorroborated `MEDIUM` containment (`0.74`) conflicting with a glossary `code` entry;
    5. `employees.supervisor_id -> employees.emp_id` (6 distinct managers across 200 rows, plus 9-row real Northwind `Employees.ReportsTo`) paired with `orders.priority_level` (`1..5`) and `orders.seq_num (1..200)` vs `products.id (1..200)` traps.
*   **Then**:
    *   `orders.status_code` routes to `Row 4` (`ref_order_status`), binding `ap12` enumeration.
    *   `tenant_id` stays in Hub `Order`'s composite `table_bindings` (`_pick_keys`), while unified Step-3 `r9m`+`pbm` precedence emits **two distinct** atomic `AddRelationship` deltas keyed by `(tid, left_cols, right_table_id)` (`source_col_names=["tenant_id", "customer_id"]` and `["tenant_id", "product_id"]`) and suppresses trailing `customer_id`/`product_id` from leaking as `Row 9` attributes.
    *   `account_owner` populates `role_uri` and `played_by_uri`; `orders.region_id` emits a `ClarificationQuestion` hold; `employees.supervisor_id` emits `hal_supervisor_id` via `edge_kind == "self_table_hierarchy"`; and integer traps route solely to `ContainmentDiagnostics` (`<= 5%` FP).

### CUJ 5: Step-4 Phase-B Parity Across MCP (`claude-cli`) and Non-MCP Print (`agy`) Harnesses

*   **Given**: A project with `PinnedGlossaryRevision` enters Phase B after the single post-pin `ground_columns_orchestrated()` pass caches its authoritative grounding snapshot.
*   **When**:
    *   On MCP-capable harnesses (`claude-cli`, SDKs), `@table-cluster-scout` inspects clusters via enriched `scout_inspect_table_cluster` (`<= 64 KiB`) and `@ontology-first-mate` calls paginated `ground_columns` (`cursor` / `column_offset`, `<= 64 KiB`) before calling `propose_ontology_delta` (respecting Hard Rule 1).
    *   On non-MCP `agy` subprocess runs (`harness.provider_name == "agy"`), Phase B auto-stages deterministic receipt-backed `project_grounding_to_deltas()` proposals (`origin="grounded_projection"`) and supplies a compact **Post-Pin Projection Digest** plus PK/FK-first column selection (no `tbl.columns[:12]` key clipping) in `format_step4_prompt()`.
*   **Then**: Both paths resolve `PinnedGlossaryRevision` (never hardcoded FIBO), generate `>= 1` `server_verified` receipts post-pin with zero duplicate grounding calls, and preserve active glossary `reference_pack_id`/`sha256` and composite `source_col_names`/`target_col_names`.

### CUJ 6: Catalog Comments, Multi-Sheet Sidecar Precedence & Opaque-Header Recall (FIBO Non-Regression)

*   **Given**: Legacy and real-world catalogs (`databricks_uc`, `duckdb`, `sqlite`, `parquet`) with opaque column headers (`matnr`, `UNITID`, `MD_EARN_WNE_P10`), repeating 2–3 word boilerplate phrases across `>= 15` columns, multi-sheet Excel codebooks (`CollegeScorecardDataDictionary.xlsx` + test workbooks with cover sheets, merged cells, `schema.table` names, and spaces), and human `steward_note` overrides—paired with clean (`190` cols) and noisy-comment (`30` cols) FIBO Pack v2 benchmarks.
*   **Then**: `SidecarMatchReport` normalizes `schema.table`, spaces, and mixed casing to report `matched_tables`, `matched_columns`, `unmatched_total`, `ambiguous_total`, and `coverage_pct`; precedence resolves `steward_note > sidecar_description > raw_catalog_comment`; monotonic secondary BM25 (`[0.52, 0.62]`, `phi_lex in [+0.04, +0.24]`) with `GlossaryKnowledgeSource` calibrated defaults lifts opaque headers by `>= +15 pp` Top-1 / `>= +20 pp` Top-3 (`desc_only_rescue` vetoing fast-path and `skos:exactMatch`); clean FIBO stays bit-identical and noisy FIBO shifts `<= 0.02` across `top1_acc`, `no_match_f1`, and `ECE`.

### CUJ 7: Wide Legacy Catalog (71–250 Tables / 5,000 Columns), Nullable Real FKs, Lookup Caps & Resume

*   **Given**: Both a real 71-table AdventureWorks + nullable-FK (`85%` NULL `SalesPersonID`) / `> 10k`-key (`d_icd_diagnoses`) workload and a 250-table / 5,000-column legacy catalog (`50%` repeated signatures, composite keys, local `target_key_digests`) with simulated Phase-A/Phase-B budget pauses and subsequent Wave-2 growth.
*   **Then**: Pure in-memory containment + posting-list `LexicalIndex` finishes in `< 5 s` / `< 512 MiB` RSS; non-null/non-sentinel containment captures nullable FKs cleanly while `> 10k`-row lookup caps increment `target_digests_tables_capped` / `sampled_mismatch`; Phase A short-circuits FIBO (`< 10%` anchor relevance), prunes `Row 10`/trivial attributes, resumes interrupted `cluster_id` shards cleanly via `UNCERTIFIED_DRAFT`, stays well under the raised `8 MiB` local YAML cap through Wave 2, Phase B packs multi-table rerank batches with `table_id`/`signature_id` under `phase_b_budget`, and local CLI runs project all `71` / `250` tables in one pass while `HttpOntologyGroundReq` enforces `50/500` (`400`) at the HTTP edge.

### CUJ 8: Adversarial Security, Obfuscated PII, Prompt Injection & `.opendv.zip` Anti-Laundering (`SCEN-07`)

*   **Given**: Comments and Excel sidecars seeded with HTML-encoded/zero-width-obfuscated PII (`jane&#64;example.com`), synthetic Synthea SSNs/addresses, literal `[REDACTED_BY_DBA]` markers, UTF-16 `<!ENTITY>` XXE XML payloads, prompt-injection text, and an exported `.opendv.zip` containing `v0001`/`v0002` glossaries, receipts, and `catalog_descriptions.json`.
*   **Then**: Shared `pii_core.py` normalization (HTML entities + zero-width strip -> `strip_pii_spans(..., strip_placeholders=True)` -> `ensure_no_redacted_placeholder()` -> *then* truncate) yields `0` leaks across the seeded and real-synthetic corpora; `_zip_xml_guard.py` blocks UTF-16 XXE and `<dimension>` OOM bombs (`422` / `413`); `_grounding_reranker.py` scans `untrusted_description` inside `<<<UNTRUSTED_TABLE_DATA_{n}>>>`; imported `.opendv.zip` validates full glossary history (`provenance="imported_unverified"`) against historical receipts and requires steward `--action confirm` before minting new local `server_verified` receipts.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. Five-Layer DAG Placement & Module Ownership (`V2_LAYER_BANS` & `D16`)

All modules respect downward `V2_LAYER_BANS` (`models -> grounding / sources / verifier -> modeling / agents -> service -> api / cli`, with `cli` invoking `service` in-process or HTTP REST over the network, never importing `opendv.api`, and `grounding/structured/` never importing `grounding/providers/`). All files stay under `5,000` `cl100k_base` tokens (`D16`) by splitting `grounding_packets.py`, `descriptions.py`, `_zip_xml_guard.py`, `_state_glossary.py`, `_glossary_approval.py`, and `ontology_stateless.py`.

```mermaid
flowchart TD
    subgraph L5["Layer 5: CLI & HTTP Surfaces (opendv.cli / opendv.api)"]
        CLI["cli/_commands_glossary_cli.py + _commands_grounding.py + commands_workflows.py + commands_model.py + commands_core.py + _commands_settings.py + _client_grounding.py + _client_workflows.py + export_contracts.py"]
        API["api/routes_workflows.py + api/_route_helpers.py<br/>HttpOntologyGroundReq (50/500) + glossary bootstrap/approve/reject/confirm + enforce_grounding_asset_path"]
    end

    subgraph L4["Layer 4: Service, Persistence & MCP Broker (opendv.service)"]
        BOOT["workflows/_glossary_bootstrap.py + _glossary_approval.py<br/>Phase A Bootstrap + Zero-LLM Preview + HOLD_CHECKPOINTED + Confirm/Approve/Reject"]
        PROJ["workflows/_grounding_projection.py + _containment_projection.py + _grounding_orchestrator.py + _grounding_reranker.py<br/>LogicalFkEdge + Composite _pick_keys() + Unified Step-3 Loop + Packed Signature Reranks"]
        DISC["workflows/_discovery_run.py + _discovery_run_ctx.py + _discovery_ontology.py + _discovery_sources.py + projects_svc.py<br/>Sequential Phase A->B + Pack Provenance + Human-Aware Commit Gate + domain_mode Init"]
        RESC["workflows/_ontology_human_ops.py + _ontology_deltas.py<br/>KnowledgeSource.score() Rescoring + Pack Dispatch"]
        MCP["service/_mcp_grounding_tool.py + _mcp_scout_tools.py + mcp_broker.py + _mcp_ports.py<br/>Paginated Cached ground_columns + Enriched scout_inspect_table_cluster (<= 64 KiB)"]
        STORE["service/{_state_ddl, _state_glossary, state_store}.py + bundles/{exporter, importer, _bundle_validate}.py<br/>pinned_glossary (v0001..), staged_glossary_*, catalog_descriptions in SQLite & .opendv.zip"]
        STAT["workflows/ontology_stateless.py + discovery_svc.py + modeling_stateless.py + _vault_proving.py + app_service.py<br/>Stateless Mode-1 Facades & Single-Pass Project Grounding"]
    end

    subgraph L3["Layer 3: Agents & Vault Modeling (opendv.agents / opendv.modeling)"]
        MOD["modeling/prompts.py + modeling/_sharding.py + agents/packs/ontology-first-mate/SKILL.md<br/>Multi-Key LinkParticipantSpec Serialization + Containment Shard Pinning + Hard Rule 1"]
        HARN["agents AgentHarnessPort + RunEventSink<br/>Nonce-Fenced Bootstrap / Rerank Solvers"]
    end

    subgraph L2V["Layer 2a/2b & Verifier (opendv.grounding / sources / verifier)"]
        DESC["sources/{descriptions, sidecar_dict, _zip_xml_guard, _extractors, _extractors_files, adapters, __init__}.py<br/>3-Query UC + DuckDB FK/Comments + SQLite '--' + Shared Zip/UTF-16 Guard"]
        CONT["sources/{containment, profiler, proving_cache, grounding_adapter}.py + verifier/hint_survey.py<br/>In-Memory Inverted Index + Composite FKs + Local target_key_digests + Composite Survey Dedup"]
        GKS["grounding/providers/{glossary/loader, glossary/knowledge_source, fibo/loader}.py<br/>played_by/role + Calibrated Defaults + draft_glossary + pack_sha256"]
        CORE["grounding/{structured/_desc_cleaner, structured/_desc_recall, structured/engine, structured/steward_context, kernel/lexical, kernel/calibration, kernel/overlay, kernel/pii_core}.py<br/>Unified pii_core Hygiene + Single-Pass DF Strip + Secondary BM25 + Overlay Quarantine"]
    end

    subgraph L1["Layer 1: Pure StrictModel DTOs (opendv.models)"]
        DTO["models/{grounding, grounding_ext, grounding_packets, grounding_spi, events, project, modeling_preferences, ontology, wire_dtos_vault, wire_dtos_discovery}.py"]
    end

    CLI -.->|"HTTP over network"| API
    CLI --> STAT
    API --> DISC
    API --> BOOT
    STAT --> BOOT
    STAT --> PROJ
    STAT --> CORE
    STAT --> CONT
    STAT --> GKS
    BOOT --> MOD
    BOOT --> HARN
    BOOT --> PROJ
    BOOT --> STORE
    BOOT --> CORE
    BOOT --> GKS
    DISC --> MOD
    DISC --> MCP
    DISC --> BOOT
    DISC --> PROJ
    DISC --> RESC
    DISC --> STORE
    DISC --> DESC
    DISC --> CONT
    PROJ --> RESC
    PROJ --> CORE
    PROJ --> GKS
    RESC --> GKS
    RESC --> STORE
    MCP --> PROJ
    MCP --> CORE
    MCP --> GKS
    MCP --> STORE
    MCP --> CONT
    STORE --> GKS
    STORE --> CORE
    DESC --> CORE
    CONT --> CORE
    CORE --> DTO
    GKS --> DTO
    DESC --> DTO
    CONT --> DTO
    MOD --> DTO
    BOOT --> DTO
    PROJ --> DTO
    DISC --> DTO
    RESC --> DTO
    MCP --> DTO
    STORE --> DTO
    STAT --> DTO
    API --> DTO
    CLI --> DTO
```

#### Layer Import & Ownership Rules
*   **Layer 1 (`src/opendv/models/`):** Pure `StrictModel` DTOs only (`zero yaml`, `zero I/O`), split cleanly across `models/grounding_ext.py` (glossary schema + descriptions + pin/draft bundles) and `models/grounding_packets.py` (Work Packets + containment diagnostics), both excluded from `models/__init__.py` (`D16`).
*   **Layer 2a (`src/opendv/grounding/`):** `grounding/kernel/pii_core.py` owns HTML-entity unescaping, zero-width/bidi control-char stripping, SQL-safe tag removal, `strip_pii_spans(..., strip_placeholders=True)`, and `ensure_no_redacted_placeholder()`. `grounding/structured/` remains strictly decoupled from `grounding/providers/`. `glossary/loader.py` re-exports hoisted `GlossaryDocument` models from `models/grounding_ext.py` and raises local `MAX_GLOSSARY_BYTES` to `8 MiB`.
*   **Layer 2b (`src/opendv/sources/`):** Shared `_zip_xml_guard.py` hardens both `sidecar_dict.py` and `extract_xlsx()` (`_extractors_files.py`). `profiler.py` (`profile_source_with_metadata()`) computes local-only `target_key_digests` post-`TableProfile`. Raw extractors stay free of `pii_salt`.
*   **Layer 3 (`src/opendv/modeling/`, `src/opendv/agents/`):** `modeling/prompts.py` and `_sharding.py` consume multi-column `OntologyRelationship` and `table_bindings`. `agents/` owns generic `AgentHarnessPort` and `@ontology-first-mate` / `@table-cluster-scout` skills.
*   **Layer 4 (`src/opendv/service/`) & Layer 5 (`src/opendv/api/`, `src/opendv/cli/`):** `api/_route_helpers.py` (Layer 5) runs `enforce_grounding_asset_path()` (`2 MiB` HTTP upload limit); CLI/Layer 4 uses `reject_symlinks_on_path_and_ancestors` + `validate_workspace_containment` + `safe_open_no_follow()`. Service configures `AgentHarnessPort` and `RunEventSink` instances from Layer 3.

---

### 2. Artifact Lifecycle, Immutability & Governance State Machine

```mermaid
stateDiagram-v2
    [*] --> PhysicalProfile: Step 2-3 Profiling (immutable SourceProfile + local target_key_digests)
    PhysicalProfile --> RawDescriptionsAndContainment
    state RawDescriptionsAndContainment {
        [*] --> ExtractAndContain
    }

    state fork_inputs <<fork>>
    RawDescriptionsAndContainment --> fork_inputs
    fork_inputs --> RawDescriptions: Per-source CatalogDescriptionBundle (src:source_id)
    fork_inputs --> ContainmentGraph: Project pure in-memory inverted index (single + composite FKs)

    state join_phase_a <<join>>
    RawDescriptions --> join_phase_a
    ContainmentGraph --> join_phase_a

    join_phase_a --> PhaseAColdDraft: Arbitrary cold start (< 10 pct FIBO relevance)
    join_phase_a --> PhaseAPatch: Pinned glossary + Wave-2 additive patch
    PhaseAColdDraft --> UNCERTIFIED_DRAFT_A: Budget pause saves completed_cluster_shards
    UNCERTIFIED_DRAFT_A --> PhaseAColdDraft: Resume from saved shard

    PhaseAColdDraft --> SymbolicPreview: Zero-LLM ground_symbolic() + finalize(rerank=None), origin_kind="draft_glossary"
    PhaseAPatch --> SymbolicPreview: Quarantine Wave-2 patch preview under "draft_glossary"
    SymbolicPreview --> HOLD_CHECKPOINTED: Stage draft/patch + preview deltas (0 server_verified receipts)

    HOLD_CHECKPOINTED --> StewardValidation: approve / edit+approve
    HOLD_CHECKPOINTED --> RejectedHold: reject with feedback
    RejectedHold --> PhaseAColdDraft: Bounded cold-start re-draft
    RejectedHold --> PhaseAPatch: Bounded Wave-2 patch re-draft
    StewardValidation --> HOLD_CHECKPOINTED: Invalid YAML / ReDoS / dangling ref / PII -> ProblemDetails
    StewardValidation --> PinnedGlossary: Atomic pin PinnedGlossaryRevision (v0001, parent_sha256)

    ImportedZip --> ImportedUnverified: .opendv.zip validated (historical v0001..v000N preserved)
    ImportedUnverified --> PinnedGlossary: Steward confirm (--action confirm -> local_steward_pinned)

    PinnedGlossary --> PhaseBGrounding: Async resume (fresh phase_b_budget) -> single ground_columns_orchestrated()
    PhaseBGrounding --> UNCERTIFIED_DRAFT_B: Phase-B rerank shard pause
    UNCERTIFIED_DRAFT_B --> PhaseBGrounding: Resume cached rerank batch
    PhaseBGrounding --> PhaseBScout: Cached slices in ground_columns + enriched scout_inspect_table_cluster
    PhaseBScout --> Step5Commit: Mint server_verified receipts (human edits permitted)
    Step5Commit --> [*]: Commit GraphAOntology (OCC base_revision_id)
```

#### Precedence, Quarantine & Persistence Contracts
1.  **Non-Destructive Precedence & DF Isolation:**
    `steward_note > sidecar_description (DF-cleaned) > raw_catalog_comment (DF-cleaned)`. Physical `SourceProfile` and `_compute_schema_fingerprint()` (`profiler.py:62-71`) never include descriptions, containment edges, or `target_key_digests`.
2.  **Draft Quarantine & Human-Edit Gate (`SCEN-07`):**
    *   Shared `OriginKind = Literal["project_graph_a", "reference_standard", "draft_glossary"]` (`models/grounding.py`) spans all 6 Layer-1/2a sites (`CandidateMapping`, `TableAnchorCandidate`, `KnowledgeSourceMetadata`, `RecallHit`, `CandidateChannelInputs`, `LexicalIndex._IndexedItem`/`index_items`) + `GlossaryKnowledgeSource.match_values_or_mentions()`.
    *   `OverlayKnowledgeSource` (`grounding/kernel/overlay.py:124-163, 286, 332`) never promotes `"draft_glossary"` hits to `"reference_standard"`.
    *   `_mint_receipts_for_response()` and `ProjectionState.ext_map()` allow `server_verified` Path A receipts only when `origin_kind == "reference_standard"` backed by a locally confirmed/pinned SHA-256 (`ext_map()` returns `None` when `a.origin_kind == "draft_glossary"` so previews fall back cleanly to empirical `Path B1` concepts without failing).
    *   `commit_ontology()` (`_discovery_ontology.py:284-319`) rejects commits when any glossary draft/patch hold is open or any non-human mapping carries `draft_glossary` or an `imported_unverified` receipt ID, while permitting steward-edited mappings cleared via `rescore_concept(..., clear_receipts=True)` (`_ontology_human_ops.py:189-191`, `actor == "human"`).
3.  **Per-Source Descriptions, Cross-Source Caching & `.opendv.zip` History:**
    *   `_state_ddl.py`: add `"pinned_glossary"`, `"staged_glossary_draft"`, `"staged_glossary_patch"`, and `"catalog_descriptions"` to `VALID_REV_KINDS`, and the latter three to `MUTABLE_REV_KINDS`.
    *   Exact `rev_key`, deletion & ordering contracts: `"src:{source_id}"` for `catalog_descriptions` (purged on `detach_source` via `delete_revisions_by_key()` in `_state_glossary.py`), `"active"` for `staged_glossary_draft`/`staged_glossary_patch`, and zero-padded `"v0001"`, `"v0002"`, ... (`revision_id` and `rev_key`) for `pinned_glossary` so `_state_records.py:422` `(created_at ASC, revision_id ASC)` orders versions deterministically. Mutations on `MUTABLE_REV_KINDS` require `expected_draft_sha256` (`If-Match`) and `require_no_active_lease`.
    *   Export **all** historical `pinned_glossary` revisions (`pinned_glossaries.json` + `"catalog_descriptions.json"`) inside `.opendv.zip` (`exporter.py:36-43`, `_bundle_validate.py:33-53`, `projects_svc.py:175-232`) so `importer.py:364-384` validates historical `v0001` receipts (`knowledge_source_kind="pinned_glossary"`), leaving imported receipts `"imported_unverified"` (immutable in append-only `events_and_receipts`) and imported glossaries `"imported_unverified"`. Running `--action confirm` appends a new immutable `"pinned_glossary"` revision `v{N+1:04d}` (`parent_rev_id` -> imported `v{N:04d}`, identical `glossary_sha256`/`yaml_text`, `provenance="local_steward_pinned"`, `approved_by=confirmed_by`) without raising `REVISION_CONFLICT`; Wave-1 historical mappings stay intact as committed baseline, while Wave-2 runs after local confirmation mint new `"server_verified"` receipts (`verify_grounding_receipt_binding()` remains strict on all new deltas).
    *   Cross-source containment + `ContainmentDiagnostics` are computed deterministically on read over `ProvingSampleCacheFile` (`< 5 s` at 250 tables) keyed by `compute_profiles_fp(profiles)` inside an in-memory project cache invalidated on `attach_source`, `upload_source`, `reattach_source`, and `detach_source` (keeping per-source `SourceProfile` immutable).

---

### 3. Layer-1 Data Contracts (`src/opendv/models/`)

> **Digest convention:** `draft_sha256` and `glossary_sha256` equal raw UTF-8 YAML SHA-256 (`loader.py:459`); `bundle_sha256`, `packet_sha256`, `packet_bundle_sha256`, and `patch_sha256` use canonical RFC 8785 `sha256_jcs(...)`.

#### A. Glossary & Description Models (`src/opendv/models/grounding_ext.py`, Zero `yaml` Import)
*   `GlossaryKind = Literal["entity", "party_role", "event", "agreement", "identifier", "attribute", "code", "temporal", "quantity_measure", "relationship"]`
*   `GlossaryExpectedType = Literal["string", "integer", "number", "decimal", "boolean", "date", "timestamp"]`
*   `GlossaryTermSpec`: existing fields plus `played_by: str | None = None`, `role: str | None = None`.
*   `GlossaryDocument`: `version: Literal[1]`, `terms: dict[str, GlossaryTermSpec]` (re-exported by `grounding/providers/glossary/loader.py`).
*   `RawDescriptionEntry`: `source_id: str`, `table_id: str`, `column_name: str | None = None`, `raw_text: str` (`<= 512` chars col / `<= 1,024` chars table, sanitized prior to truncation), `origin: Literal["catalog_comment", "sidecar_csv", "sidecar_xlsx", "sidecar_md"]`, `origin_locator: str`, `pii_spans_stripped: int = 0`.
*   `SidecarMatchReport`: `matched_tables: int = 0`, `matched_columns: int = 0`, `unmatched_total: int = 0`, `ambiguous_total: int = 0`, `unmatched_sidecar_entries: list[str] = Field(default_factory=list)` (first 100), `ambiguous_table_matches: list[str] = Field(default_factory=list)` (first 100), `parse_warnings: list[str] = Field(default_factory=list)` (first 100), `coverage_pct: float = 0.0`.
*   `CatalogDescriptionBundle`: `schema_version: Literal[1] = 1`, `bundle_sha256: str`, `entries: list[RawDescriptionEntry] = Field(default_factory=list)`, `sidecar_report: SidecarMatchReport | None = None`.
*   `GlossaryCoverageStats`: `total_tables: int`, `total_columns: int`, `anchored_tables_pct: float`, `covered_columns_pct: float`, `high_conf_fks_wired: int`, `composite_fks_wired: int`, `self_hierarchies_wired: int`, `ap12_tables_detected: int`.
*   `GlossaryPatchOp`: `op: Literal["add_term", "add_alias", "add_allowed_values"]`, `term_id: str`, `term_spec: GlossaryTermSpec | None = None`, `aliases: list[str] = Field(default_factory=list)`, `allowed_values: list[str] = Field(default_factory=list)`.
*   `PinnedGlossaryRevision`: `schema_version: Literal[1] = 1`, `rev_key: str`, `glossary_sha256: str`, `parent_sha256: str | None = None`, `approved_by: str`, `approved_at_utc: str`, `provenance: Literal["local_steward_pinned", "imported_unverified"] = "local_steward_pinned"`, `yaml_text: str`, `term_count: int`.
*   `GlossaryDraftBundle`: `schema_version: Literal[1] = 1`, `draft_sha256: str`, `approval_status: Literal["PENDING_STEWARD_APPROVAL", "REJECTED", "APPROVED"]`, `source_profile_fingerprints: dict[str, str]`, `catalog_bundle_sha256: str | None = None`, `draft_glossary_yaml: str`, `term_evidence: dict[str, list[str]] = Field(default_factory=dict)`, `coverage_preview: GlossaryCoverageStats`, `completed_cluster_shards: list[str] = Field(default_factory=list)`, `rejection_feedback: str | None = None`.
*   `GlossaryPatchProposal`: `schema_version: Literal[1] = 1`, `patch_sha256: str`, `base_glossary_sha256: str`, `approval_status: Literal["PENDING_STEWARD_APPROVAL", "REJECTED", "APPROVED"]`, `operations: list[GlossaryPatchOp] = Field(default_factory=list)`, `coverage_preview: GlossaryCoverageStats`, `rejection_feedback: str | None = None`.

#### B. Work-Packet & Diagnostic Models (`src/opendv/models/grounding_packets.py`, Zero `yaml` Import)
*   `BootstrapShardColumn`: `table_id: str`, `table_name: str`, `signature_hash: str`, `sample_col_names: list[str] = Field(default_factory=list)`, `sql_type: str`, `nullable: bool`, `is_pk: bool`, `cleaned_description: str | None = None`, `containment_targets: list[str] = Field(default_factory=list)`.
*   `BootstrapTermItem` & `BootstrapDraftOutput`: flat wire output DTOs (`BootstrapDraftOutput(terms: list[BootstrapTermItem])`) where `BootstrapTermItem` mirrors `GlossaryTermSpec` scalar fields plus `term_id: str`, keeping its JSON Schema `< 4,096` bytes with zero `additionalProperties` dict maps so `agy --json-schema` stays in constrained decoding before Python assembles `GlossaryDocument` YAML.
*   `GlossaryBootstrapPacket`: `schema_version: Literal[1] = 1`, `packet_sha256: str`, `shard_id: str` (`f"{cluster_id}_s{sub_idx}"`), `total_shards: int`, `mode: Literal["cold_start", "additive_patch"]`, `base_glossary_term_ids: list[str] = Field(default_factory=list)`, `deduplicated_signatures: list[BootstrapShardColumn] = Field(default_factory=list)`, `table_summaries: list[dict[str, str]] = Field(default_factory=list)`, `containment_edges: list[PkContainmentOverlap] = Field(default_factory=list)`.
*   `GlossaryBootstrapPacketBundle`: `schema_version: Literal[1] = 1`, `packet_bundle_sha256: str`, `shards: list[GlossaryBootstrapPacket] = Field(default_factory=list)`.
*   `MultiTableRerankBatch`: `batch_id: str`, `packets: list[RerankColumnPacket] = Field(default_factory=list)`, `table_anchors_by_id: dict[str, list[str]] = Field(default_factory=dict)`, `signature_fanout: dict[str, list[tuple[str, str]]] = Field(default_factory=dict)`.
*   `RerankPacketBundle`: `schema_version: Literal[1] = 1`, `request_sha256: str`, `knowledge_source_sha256: str`, `batches: list[MultiTableRerankBatch] = Field(default_factory=list)`.
*   `RerankResultBundle`: `schema_version: Literal[1] = 1`, `request_sha256: str`, `knowledge_source_sha256: str`, `batch_results: dict[str, TableRerankResult] = Field(default_factory=dict)` (keyed by `batch_id`, each `TableRerankResult.assignments` entry carrying `table_id`/`signature_id` + `column_name`).
*   `ClusterContextShardResp`: `schema_version: Literal[1] = 1`, `cluster_id: str`, `tables: list[TableProfile] = Field(default_factory=list)`, `descriptions_by_table: dict[str, dict[str, str]] = Field(default_factory=dict)`, `sidecar_summary: SidecarMatchReport | None = None`, `containment_overlaps: list[PkContainmentOverlap] = Field(default_factory=list)`, `suppression_counts: dict[str, int] = Field(default_factory=dict)`.
*   `ContainmentDiagnostics`: `schema_version: Literal[1] = 1`, `suppressed_pairs: list[PkContainmentOverlap] = Field(default_factory=list)`, `suppression_counts_by_reason: dict[str, int] = Field(default_factory=dict)`, `pii_asymmetry_pairs: list[str] = Field(default_factory=list)` (`"left_tid.col->right_tid.col"`), `sampled_mismatch_pairs: list[str] = Field(default_factory=list)` (`"left_tid.col->right_tid.col"`), `target_digests_tables_capped: int = 0`.

#### C. Extensions to Existing Layer-1 & Wire Models
*   **`models/grounding_spi.py` (`RerankColumnPacket`, `TableRerankAssignment`, `TableRerankResult`, `KnowledgeSourceMetadata`, `RecallHit`):** Apply shared `OriginKind` on `KnowledgeSourceMetadata`/`RecallHit`; add `table_id: str | None = None`, `table_name: str | None = None`, `signature_id: str | None = None` to `RerankColumnPacket` & `TableRerankAssignment` (updating `TableRerankResult.model_json_schema()` at `grounding_spi.py:218-248` to include optional `table_id` and `signature_id` properties inside `additionalProperties: False`); add `untrusted_description: str | None = None` to `RerankColumnPacket`.
*   **`models/grounding.py`:** Add `OriginKind` (spanning all 6 sites including `CandidateChannelInputs` and `LexicalIndex`); add raw PII-stripped `catalog_description` / `sidecar_description` on `ColumnEvidence` & `TableEvidence` and outgoing top-3 `containment_hints: list[PkContainmentOverlap]` solely on `TableEvidence`; lift `GroundingRequest` internal defaults/caps (`max_tables: int = Field(default=1000, ge=1, le=1000)`, `max_columns: int = Field(default=20000, ge=1, le=20000)`); update `OntologyGroundReq.knowledge_source: Literal["fibo", "glossary", "auto"] = "auto"` and `_validate_request_and_source` (`"auto"` resolves project `PinnedGlossaryRevision` if present else FIBO, and rejects `"auto"`/`"glossary"` when `request is not None` if neither `--glossary` nor pinned glossary exists); add `enable_description_recall: bool = True` to `GroundingPolicy`; add `desc_lex_score` / `desc_only_rescue` / `desc_lex_detail` in `calibration.py` (`CandidateChannelInputs`).
*   **`models/wire_dtos_discovery.py` & `models/project.py`:** Define `HttpOntologyGroundReq` (validating actual `len(request.tables) <= 50` and total column count `<= 500` on `body.request` and `body.project_id`, allowing CLI clients to pass `request.max_tables == 1000` when tables `<= 50`), `GlossaryBootstrapReq(mode: Literal["cold_start", "additive_patch"] = "cold_start")`, `GlossaryApproveReq(draft_yaml: str | None = None, approve_patch: bool = False, expected_draft_sha256: str = Field(min_length=64, max_length=64), approved_by: str = Field(min_length=1))` (HTTP route enforces `<= 2 MiB` on `draft_yaml`), `GlossaryApproveResp(pinned_revision: PinnedGlossaryRevision, resumed_run_id: str | None = None)`, `GlossaryRejectReq(expected_draft_sha256: str = Field(min_length=64, max_length=64), feedback: str = Field(min_length=5, max_length=2000))`, `GlossaryConfirmReq(expected_glossary_sha256: str = Field(min_length=64, max_length=64), confirmed_by: str = Field(min_length=1))`, add `sidecar_paths: list[str] = Field(default_factory=list)` & `include_catalog_comments: bool = False` on `SourceAttachReq`, and add `domain_mode: Literal["fibo", "glossary", "arbitrary"] = "fibo"` onto `ProjectInitReq`, `ProjectSettingsPatchReq` (`domain_mode: ... | None = None` with `extra="forbid"`), and `ProjectSettingsSnapshot`.
*   **`models/modeling_preferences.py` & `models/ontology.py`:** Extend `PkContainmentOverlap` with all 10 optional fields (`edge_scope`, `edge_kind`, `left_cols`, `right_cols`, `reverse_overlap_ratio`, `right_distinct`, `left_is_complete`, `right_is_complete`, `confidence_tier`, `suppression_reasons`), keeping `overlap_ratio` as canonical; add `target_key_digests` to `CachedTableSample`; add `source_col_names: list[str] = Field(default_factory=list)`, `target_col_names: list[str] = Field(default_factory=list)`, `source_anchor_col_names: list[str] = Field(default_factory=list)` to `OntologyRelationship` (single-column FKs populate both singular `source_col_name` and 1-element `source_col_names=[col]`, normalized by `_discovery_run_ctx.py`).
*   **`models/events.py` & `models/wire_dtos_vault.py`:** Add `knowledge_source_kind: Literal["fibo", "pinned_glossary"] = "fibo"` to `GroundingReceipt`; export `GLOSSARY_AUDIT_EVENT_TYPES: Final[frozenset[str]] = frozenset({"GLOSSARY_DRAFT_GENERATED", "GLOSSARY_PATCH_PROPOSED", "GLOSSARY_PINNED", "GLOSSARY_DRAFT_REJECTED", "GLOSSARY_IMPORT_CONFIRMED"})`; add `catalog_metadata: dict[str, CatalogDescriptionBundle] = Field(default_factory=dict)` and `containment_diagnostics: ContainmentDiagnostics | None = None` to `ProfileBundle`.

--------------------------------------------------------------------------------

## Component-by-Component Technical Design (Section 4)

### 4.1 Catalog Comment Extraction & Hardened Sidecars (Layer 2b)
*   **`src/opendv/sources/descriptions.py` & `_extractors*.py`:**
    *   **`databricks_uc` (`_extractors.py`):** Refactor per-table loops into `3` schema-wide bulk queries (`information_schema.tables`, `information_schema.columns` + `column_tags`, `information_schema.table_constraints` / `key_column_usage` / `referential_constraints`), handling minimum column-tuple arities gracefully without mentioning test mocks.
    *   **`duckdb`, `sqlite`, `parquet` (`_extractors_files.py`):** Query `duckdb_tables().comment` and `duckdb_columns().comment`, extract single/multi-column FKs from `duckdb_constraints()` (grouped by `constraint_index`), scan trailing `--` SQLite DDL comments via quote-aware stdlib lexer, and read Arrow/Spark KV comments from Parquet (skipping non-description blobs).
    *   **Shared Sanitization Order (`pii_core.py`):** Unescape HTML entities -> strip zero-width/bidi controls -> strip HTML tags cleanly (preserving SQL `<`/`>`) -> run `strip_pii_spans(..., strip_placeholders=True)` + `ensure_no_redacted_placeholder()` -> *only then* truncate (`512` col / `1,024` table) so `[REDACTED_*]` placeholders are never severed.
*   **`src/opendv/sources/_zip_xml_guard.py` & `sidecar_dict.py`:**
    *   Shared Layer-2b `_zip_xml_guard.py` validates both `sidecar_dict.py` and `extract_xlsx()` (`_extractors_files.py`): streaming-decompression byte counter (`<= 10 MiB` archive, `<= 64 MiB` total XML, `<= 100:1` ratio), zero traversal/encrypted members, UTF-8/UTF-16 `<!DOCTYPE`/`<!ENTITY` scan, and XML `<dimension ref="..."/>` bounds (`<= 50,000` cells) checked *before* `openpyxl` `read_only=False` runs.
    *   Supports CSV (`utf-8-sig`, `,`/`;`/`\t`, duplicate concatenation with warning), single-pass XLSX (vertical merged table-name fill, header row scan across first 15 rows, sheet fallback, cover-sheet skip), and GFM pipe-table Markdown (outside code fences). Normalizes schema-qualified table names (`Sales.SalesOrderDetail`), spaces (`Order Details`), and mixed casing when matching sidecar rows to `TableProfile`s. Multi-`--sidecar` CLI arguments resolve deterministically with later files winning per `(table_id, col_name)` and explicit `SidecarMatchReport` (`unmatched_total`, `ambiguous_total`, first-100 samples, `coverage_pct`).

### 4.2 Pure In-Memory Multi-Key Containment & Post-Profile `target_key_digests` (`profiler.py`, `containment.py`)
1.  **Post-`TableProfile` Local Digest Computation (`profiler.py`, `_extractors_files.py`, `_vault_proving.py`):** After `_to_table_profile()` and `effective_salt` (`PROVING_SALT`), `profile_source_with_metadata()` returns `ProfileWithMetadataResult(profile, rows_by_table, sample_flags, table_target_key_digests, catalog_description_bundle, sidecar_report)` and calls `extract_local_target_key_values()` in `_extractors_files.py`/`adapters.py` **for local sources only** (`sqlite`, `duckdb`, `parquet`, `csv`) when `is_complete_table=False`. `extract_local_target_key_values()` runs bounded `<= 10,000` `SELECT DISTINCT` (or DuckDB/PyArrow column/tuple scan on Parquet/CSV within `profile_timeout_seconds`) over declared PKs (`pk_ord`-ordered) and `best_non_surrogate_bk_candidate_col`, hashing values as `int.from_bytes(hmac[:8], "big")` keyed by `pk_ord`-ordered `",".join(pk_cols)` in `CachedTableSample.target_key_digests` (`<= 1,000,000` global digests, excluded from `.opendv.zip`). When large real lookup tables exceed `10,000` distinct keys (e.g., `d_icd_diagnoses`), capping increments `ContainmentDiagnostics.target_digests_tables_capped` and logs `sampled_mismatch` while falling back to glossary and description recall. `_vault_proving.py:165` exposes `load_cached_proving_samples_with_digests()` passing loaded `target_key_digests` into `_containment_projection.py`. Remote Databricks UC relies on `proving_sample_rows` (`<= 5,000`) plus bulk `information_schema` FKs.
2.  **Pure In-Memory Inverted Index ($O(C^2) \to O(\sum |h|)$) & Non-Null Denominators:** Skip non-key types (`BOOLEAN`, `DATE`, `TIMESTAMP`, `FREE_TEXT`), compute `overlap_ratio = |non_null_non_sentinel_left ∩ right| / |non_null_non_sentinel_left|` with `>= min_hashes` distinct non-null values (so nullable real FKs such as 85%-NULL `SalesPersonID` evaluate accurately), apply `v == floor(v)` -> `"101"` strictly on `FLOAT`/`DECIMAL` portable types (never leading-zero `VARCHAR`), casefold UUIDs, skip all `CanonicalSentinel` values (`""`, `"0"`, `"-1"`, `"N/A"`, `"UNKNOWN"`, etc.) on non-PKs instead of global `> 50` bucket drops, and lower `profiler.py:448` table-count gate to `>= 1`.
3.  **Self-Hierarchies, Lookups & Composite FKs (`arity 2..4`):**
    *   Self-hierarchies: `min_hashes >= 2` and `non_self_ratio >= 0.25` (or `distinct_left <= 0.85 * distinct_right`) across non-null left values (catching 9-row `Employees.ReportsTo`), flagging `identity_alias_copy` otherwise.
    *   Small lookups: `min_hashes >= 2` when `right.row_count_est <= 25` (`min_hashes >= 5` otherwise).
    *   Composite FKs (`arity 2..4`): Candidate tuples require portable type-family vector match, leading/stem affinity, and non-sentinel cardinality (capped at top `K = 16` tuples per table) *before* tuple-hash evaluation against `target_key_digests` (`pk_ord`-ordered). Rank top-3 overlaps by `(left_table_id, tuple(left_cols), right_table_id, tuple(right_cols))` in `containment.py`, `modeling_stateless.py:193-198`, and `hint_survey.py:110-116, 212-228, 380-384` (skipping `same_table` hints).
4.  **Exact Tiers & Clean `SourceProfile` Isolation:**
    *   `LOW_SUPPRESSED` (routed strictly to `ContainmentDiagnostics`): fails `int_seq_coincidence` (`format_shape == "INT_SEQ"` + `distinct_ratio >= 0.95` or `distinct <= 10` hitting surrogate PK without lexical stem match—no automatic bypass for `right <= 50`), `type_family_mismatch`, `below_min_hashes`, `overlap_ratio < 0.70` (`0.50..0.70` diagnostic band), `sampled_mismatch`, `pii_asymmetry`, or `identity_alias_copy`. `SourceProfile.pk_containment_overlaps` receives ONLY valid `HIGH` (`overlap_ratio >= 0.90` or declared FK) and `MEDIUM` (`0.70 <= overlap_ratio < 0.90` or incomplete truncated `>= 0.90`) edges.

### 4.3 One-Pass Multi-Word DF Cleaning, Posting-List BM25 & Positive `phi_lex` Recall (Layer 2a)
*   **On-the-Fly Multi-Word DF Cleaning (`_desc_cleaner.py`):** `grounding_adapter.py` keeps `ColumnEvidence.{catalog_description, sidecar_description}` raw PII-stripped (with `steward_context.py` Stage 0 running `sanitize_untrusted_text()` on ad-hoc HTTP requests). Layer 2a/4 tokenizes lowercase alphanumeric words (`re.findall(r"[a-z0-9]+", text.lower())`), builds 2–3 word n-grams across `>= 2` tables (`>= 15` described columns), computes the `> 35%` DF stoplist **once** per full `CatalogDescriptionBundle` (exempting `protected_labels = table_names | active_glossary_labels`), and strips overlapping spans once without shrinking denominators on HTTP `<= 50` slices. `CleanedDescriptionResult` lives as an internal `@dataclass` inside `_desc_cleaner.py`.
*   **Posting-List BM25 (`lexical.py`) & Secondary Recall (`_desc_recall.py`, `calibration.py`, `engine.py`):**
    *   `LexicalIndex` adds a `dict[str, list[int]]` posting list preserving exact `Decimal(28)` BM25 scores.
    *   `_desc_recall.py` runs strictly when `policy.enable_description_recall` is `True`, a cleaned non-noise description (excluding `steward_note`) exists, and (`primary_top1_name_score < 0.55` or (`calibration._OPAQUE_RE.fullmatch(column_name)` and `< 0.80`)).
    *   Maps qualifying hits (`raw_desc_score >= 0.35`, up to 12 first-appearance tokens) monotonically into `[0.52, 0.62]` (`0.52 + 0.10 * min(1.0, (raw_desc_score - 0.35) / 0.29)`), yielding positive `phi_lex = 2 * scaled_desc - 1 in [+0.04, +0.24]` strictly under `hit_gate_cap = 0.6400` and `0.6500`.
    *   `calibration.py:315` sets `effective_lex = max(c.lex_score, c.desc_lex_score)` in the `"lex"` channel (recording description provenance in `"lex"` `EvidenceContribution.detail`), sets `desc_only_rescue = True` when `c.desc_lex_score > c.lex_score` under the opacity gate, vetoes `fast_path_eligible` in `check_fast_path_eligible()`, caps predicate at `skos:closeMatch` in `determine_suggested_predicate()`, and supplies calibrated defaults on `GlossaryKnowledgeSource.calibration_params` (`CalibrationParams(calibration_mode="empirical_calibrated", T=0.5, s_null_base=-1.22, gamma_null=0.10, c_cal=2.95, beta_0=-1.2, channel_weights={"lex": 2.2, "surface": 2.4, "shape_range": 1.8, "anchor": 1.1, "agent": 2.0})`, replacing `None` -> `analytic_defaults()`).

### 4.4 Sequential Step-4 Orchestration, Multi-Key Projection & Step-6 Continuity (Layers 3–4)
1.  **Fix Hardcoded FIBO Adapters & Fallback Precedence:** Resolve active project `PinnedGlossaryRevision` in `coord_ground_columns`, parameterize `_discovery_run_ctx.py` with active `reference_pack_id`/`sha256` and composite allowlists (`source_col_names`, `target_col_names`, `source_anchor_col_names`), add `.pack_sha256` on `FiboPackQueryAdapter` (`grounding/providers/fibo/loader.py:450-523`), and generalize `rescore_mapping`, `rescore_concept`, `apply_human_delta_op`, `_apply_additive_op` (`_ontology_deltas.py:108-118`), `compile_and_apply_deltas`, `reconcile_yaml_ontology`, and `_discovery_ontology.py:227-319` (`validate_ontology` + `commit_ontology`) to take `KnowledgeSource | FiboPackQueryAdapter` (`spi.py`). Extend `knowledge_source.py` `_KIND_MAP` and `_has_anchors` for `"party_role"`, `"agreement"`, `"temporal"`, and `"quantity_measure"`, setting `domain_uri = uri` and `neighborhood_links["is_played_by"]`. Enforce explicit FK precedence (`declared fk_ref > containment_hints > FOREIGN_ROLE_PREFIXES`) in `engine.py:113-116`, `_grounding_reranker.py:330-342` (`is_foreign_fk_column`), and `_grounding_projection.py`.
2.  **Sequential Phase A -> Hold -> Phase B Resumption (`_discovery_run.py`, `_glossary_bootstrap.py`, `_glossary_approval.py`, `routes_workflows.py`, `subprocess_runner.py`):**
    *   **Phase A Trigger, `agy` Structured Output & Hold State:** Runs when `domain_mode == "arbitrary"`, when `domain_mode == "glossary"` and no `PinnedGlossaryRevision` exists (Mode 1 fails closed with `SYNTAX_INVALID_ARGUMENT` if `--glossary` omitted), or when `< 10%` of tables clear FIBO anchor confidence `>= 0.6500`. `cluster_id` comes from profiler containment connected components (`> 40` tables / `> 300` cols split deterministically by sorted `table_id` into `f"{cluster_id}_s{k}"`). `_glossary_bootstrap.py` requests flat-list `BootstrapDraftOutput` (`< 4,096`-byte JSON Schema, zero `additionalProperties` maps) from `AgentHarnessPort` with a bounded `max_validation_retries=2` repair loop feeding back validation errors (`load_glossary`, `validate_safe_regex`, `validate_glossary_references`), then assembles sorted `GlossaryDocument` YAML deterministically via `yaml.safe_dump(..., sort_keys=False)`. Register `"glossary-bootstrapper"` alongside `"grounding-reranker"` in `subprocess_runner.py:310-315` (`gemini-3.8-flash-low` default unless overridden by `model_overrides` / `OPENDV_AGY_FAST_MODEL`). Phase A prunes `Row 10` and trivial single-table attributes, checkpoints `completed_cluster_shards` under `phase_a_budget` (`UNCERTIFIED_DRAFT`), runs zero-LLM symbolic preview (`origin_kind="draft_glossary"`, `0` receipts), and pauses at `HOLD_CHECKPOINTED` (`RunCheckpointRecord.phase="glossary_approval"`, `pending_questions=[...]`). Invoking generic `answer_hold` on `glossary_approval` fails closed (`ONT_EVO_CONTRACT_VIOLATION`) pointing stewards to `glossary --action approve|reject`.
    *   **Control-Plane Pin, Phase-B Resume & Non-MCP `agy` Parity:** `discovery_svc.approve_glossary()` validates and pins `PinnedGlossaryRevision` (`v0001..`) and returns `(pinned_rev, paused_run_id)`; in Layer 5, `routes_workflows.py` launches `task_mgr.launch_run(..., resume_glossary_approved_run)` via `RunTaskManager` (`api/_tasks.py:67-170`) returning `GlossaryApproveResp(202, resumed_run_id)` (or `200` with `resumed_run_id=None` when no Step-4 run is paused), while CLI `--wait` (`_client_workflows.py`) polls `resumed_run_id`. Under `phase_b_budget`, Phase B runs `ground_columns_orchestrated()` **once** post-pin (packing `<= 25`-col `MultiTableRerankBatch`es keyed by `(signature_id or table_id, column_name)` with checkpoint resume on `UNCERTIFIED_DRAFT`), computes `project_grounding_to_deltas()`, and caches `(GroundingResponse, receipts_by_id, GroundingProjectionResult)` by `(profiles_fp, pack_sha256, overlay_sha256)` on `BrokerToolContext` (`service/_mcp_tools.py`, bypassed if `coord_ground_columns` receives ad-hoc `steward_notes`). On MCP-capable harnesses (`claude-cli`, SDKs), `@ontology-first-mate` + `@table-cluster-scout` inspect `scout_inspect_table_cluster` (`<= 64 KiB`) and paginated `ground_columns` (`<= 64 KiB`). On non-MCP `agy` subprocess runs (`harness.provider_name == "agy"`), `_discovery_run.py` auto-stages the deterministic receipt-backed `suggested_deltas` (`origin="grounded_projection"`) via `coord_propose_ontology_delta`, injects a compact **Post-Pin Projection Digest** (active pinned glossary summary, staged concept URIs + `receipt_id`s, composite `LogicalFkEdge`s, `AP-12` lookups, and open `ClarificationQuestion`s) into `format_step4_prompt()`, and replaces the `tbl.columns[:12]` clip (`_discovery_run_ctx.py:285`) with PK/FK-first column selection + overflow count.
3.  **Multi-Key 4-Step Projection & Step-6 Continuity (`_grounding_projection.py`, `_containment_projection.py`, `_grounding_orchestrator.py`, `modeling/`):**
    *   `build_containment_index()` + `logical_fks_for_table()` (`_containment_projection.py`) group multi-column FKs into `LogicalFkEdge(left_cols, right_table_id, right_cols, target_is_ap12, edge_kind, overlap)`.
    *   `_pick_keys()` retains own-PK columns participating in composite FKs (`cp.is_pk and len(pks) >= 2`) so `(tenant_id, order_id)` binds atomically onto Hub `Order`. Step 2 counts logical `entity_fk_edges` (`MAS` = 1 `LogicalFkEdge` + 1 non-FK `CDK` PK; Junction = `>= 2` edges + `own_keys == []`, updating `_grounding_orchestrator.py:403-443` `emit_junction_relationships()` for composite `source_col_names`/`target_col_names`/`source_anchor_col_names`).
    *   Step 3 unifies Row 9 and Phase B into ONE 7-tier precedence loop with `consumed_composite_fk_cols: set[str]`, safe empty-`ColumnGroundingResult.choices` fallbacks in `_row4`/`_row6`/`ProjectionState.target_of()` (`AP-12` lookup map, `LogicalFkEdge.right_table_id`), `edge_kind == "self_table_hierarchy"` gating for `hal_*`, and distinct atomic Link URIs (`f"...:{tid}_{'_'.join(left_cols)}_{right_table_id}"`). Space/punctuation-safe Vault slugifying (`[Order Details]` -> `hub_order_details` / `lnk_order_details`) preserves exact physical table/column names on bindings for Step-7 double-quoted DuckDB SQL.
    *   Step 6 (`modeling/prompts.py:148`, `modeling/_sharding.py:60-66, 177-184`, and `src/opendv/agents/packs/ship-vault/SKILL.md`) preserves full composite `table_bindings` (removing `[:8]` flat truncation), updates `resolve_cluster_assignments()` to pin containment `left_cols`/`right_cols` across shards, and instructs `@ship-vault` to map multi-column `source_col_names`/`source_anchor_col_names` onto `LinkParticipantSpec` (`models/vault_ir.py:153-159`).

--------------------------------------------------------------------------------

### 5. CLI, REST API, Closed `ErrorCode` & MCP Surface (`61 -> 64` Subcommands)

#### CLI Command Contract (`src/opendv/cli/main.py`: `10` Groups + `2` Root Commands, `61 -> 64` Subcommands)

| Command | Mode-1 Stateless Flags (`0` `project.sqlite` writes) | Mode-2 Managed Flags (`--project <id>`) | Exit Codes |
| :--- | :--- | :--- | :--- |
| `opendv model profile` / `source attach` *(extended)* | `model profile`: `--sources-file`, repeatable `--sidecar <path>`, `--include-catalog-comments` (default `False`), `--out` | `source attach`: repeatable `--sidecar <path>`, `--include-catalog-comments` (default `False`) | `0`, `2` |
| `opendv ontology spec` *(new)* | `--part all\|glossary\|packets\|descriptions\|containment` -> JSON Schemas & examples | Same | `0`, `2` |
| `opendv ontology glossary` *(new)* | `--action emit-packet\|validate\|approve` (`emit-packet --profile --out` -> `GlossaryBootstrapPacketBundle`; `validate --draft-in` accepts raw `GlossaryDocument` or `GlossaryDraftBundle`; `approve --approved-by steward` writes pure `glossary.yaml`) | `--project <id> --action bootstrap\|approve\|reject\|confirm` (`--mode cold_start\|additive_patch`, `--draft-in`, `--expected-sha256`, `--feedback`, `--approved-by steward`, `--wait`) | `0`, `1`, `2`, `4`, `5` |
| `opendv ontology construct` *(documented)* | N/A | `--project <id> --wait` (starts/resumes Discovery Phase A/B & polls SSE) | `0`, `1`, `2`, `4`, `5` |
| `opendv ontology ground` *(extended)* | `--profile <bundle.json>`, `--glossary <yaml>`, `--knowledge-source auto\|fibo\|glossary` (default `"auto"`), `--emit-rerank-packets <pkt.json>`, `--rerank-results <res.json>` (`RerankResultBundle`), `--out` (mutually exclusive with `--project` / `--input`) | `--project <id>` (resolves active pin or FIBO; `1,000/20,000` locally) | `0`, `1`, `2`, `4`, `5` |
| `opendv ontology project` *(new)* | `--grounding <resp.json> --profile <bundle.json> [--existing-ontology <yaml>] --out <graph_a.yaml>` | Internal Step 4->5 projection | `0`, `2` |
| `opendv project init` / `settings project-set` / `project settings set` *(extended)* | N/A | `--domain-mode fibo\|glossary\|arbitrary` (`commands_core.py`, `commands_model.py:162-206, 520-563`, `_commands_settings.py:571-619`) | `0`, `2`, `4` |

*(Exact `_CLI_HTTP_ROUTES` additions in `export_contracts.py:25-90`: `"ontology spec": None`, `"ontology project": None`, `"ontology glossary": ("POST", "/api/v1/projects/{project_id}/ontology/glossary/bootstrap")`.)*

#### REST API Endpoint Contracts (`src/opendv/api/routes_workflows.py`)

| Method & Route | Purpose & Edge Guards | Request DTO / Headers | Response DTO / Status |
| :--- | :--- | :--- | :--- |
| `POST /api/v1/ontology/ground` | Synchronous HTTP ground | `HttpOntologyGroundReq` (`len(tables) <= 50` and total cols `<= 500` on `body.request` and `body.project_id`; `enforce_grounding_asset_path` `2 MiB` upload limit) | `GroundingResponse` (`200`) / `400`, `403`, `422`, `502` |
| `POST /api/v1/projects/{project_id}/ontology/glossary/bootstrap` | Phase A draft or Wave-2 patch | `GlossaryBootstrapReq` (`require_no_active_lease`) | `GlossaryDraftBundle \| GlossaryPatchProposal` (`200`), `ProblemDetails` (`202 UNCERTIFIED_DRAFT`, `400`, `409`, `422`, `502`) |
| `POST /api/v1/projects/{project_id}/ontology/glossary/approve` | Pin YAML/patch & async resume via `RunTaskManager` | `GlossaryApproveReq` (`<= 2 MiB` `draft_yaml`, `If-Match`, `require_no_active_lease`) | `GlossaryApproveResp` (`200` if idle, `202` with `resumed_run_id` if resuming) / `400`, `409`, `422` |
| `POST /api/v1/projects/{project_id}/ontology/glossary/reject` | Reject draft/patch with feedback | `GlossaryRejectReq` (`If-Match`, `require_no_active_lease`) | `GlossaryDraftBundle \| GlossaryPatchProposal` (`approval_status="REJECTED"`, `200`) / `400`, `409`, `422` |
| `POST /api/v1/projects/{project_id}/ontology/glossary/confirm` | Confirm `.opendv.zip` import (`v{N+1:04d}`) | `GlossaryConfirmReq` (`require_no_active_lease`) | `PinnedGlossaryRevision` (`provenance="local_steward_pinned"`, `200`) / `400`, `409`, `422` |

#### Closed 34-Code `ErrorCode` Mapping (`src/opendv/models/errors.py`)

| Failure Condition | `ErrorCode` | HTTP Status | CLI Exit | Recoverability |
| :--- | :--- | :---: | :---: | :--- |
| Sidecar `> 10 MiB` or `> 50,000` cells | `ARCHIVE_SIZE_LIMIT_EXCEEDED` | `413` | `2` | Split/trim sidecar workbook |
| XLSX zip-bomb, UTF-8/UTF-16 `<!ENTITY>`/`<!DOCTYPE>`, ZIP traversal | `ARCHIVE_SECURITY_VIOLATION` | `422` | `2` | Remove malicious archive structures |
| `<MASKED_PII>` or `[REDACTED_*]` placeholder leak in descriptions/packets | `REDACTED_PLACEHOLDER_LEAK` | `422` | `2` | Strip placeholders before retry |
| YAML `&a`/`*a`, `> MAX_GLOSSARY_BYTES` (`8 MiB` local / `2 MiB` HTTP), unsafe regex, HTTP `> 50/500`, `..` path traversal | `SYNTAX_INVALID_ARGUMENT` | `400` | `2` | Fix input arguments or use local CLI for `> 50` tables |
| Loopback origin or containment boundary violation | `LOOPBACK_ORIGIN_FORBIDDEN` | `403` | `2` | Keep asset inside containment root |
| Draft bundle passed to `ground`/Step-5, `answer_hold` on `glossary_approval`, `imported_unverified` receipt mint attempt, dangling ref, cycle | `ONT_EVO_CONTRACT_VIOLATION` | `422` | `2` | Approve/confirm glossary or fix refs |
| `expected_draft_sha256` / `If-Match` or `base_revision_id` mismatch; active lease lock | `REVISION_CONFLICT` / `PROJECT_JOB_ACTIVE` | `409` | `4` | Reload latest revision or wait for job |
| Open glossary/clarification hold blocks `commit_ontology()` | `HOLD_CHECKPOINTED` | `202` | `5` | Run `glossary --action approve\|reject` |
| Phase A/B shard checkpoint pause (`completed_cluster_shards`) | `UNCERTIFIED_DRAFT` | `202` | `5` | Re-run to resume from saved shard |
| Non-resumable harness failure or upstream provider HTTP 429 retry exhaustion | `AGENT_EXECUTION_FAILED` | `502` | `1` | Check provider quota and retry |

#### Bounded Step-4 MCP Surface (`<= 64 KiB`, Zero Nested LLM, Preserving Hard Rule 1)
*   **`scout_inspect_table_cluster`** (`src/opendv/service/_mcp_scout_tools.py:41-69`, `mcp_broker.py:222`): Returns `ClusterContextShardResp` (`<= 64 KiB`) enriched with DF-cleaned descriptions, bounded `SidecarMatchReport` summary, filtered single/composite `PkContainmentOverlap`s, and `ContainmentDiagnostics` counts, called by `@table-cluster-scout`.
*   **`ground_columns`** (`src/opendv/service/_mcp_grounding_tool.py`): Resolves active `PinnedGlossaryRevision` or FIBO; when `table_ids=None`, `cursor: str | None = None` selects the next `cluster_id` shard *before* cache lookup/grounding and `column_offset: int = 0` paginates columns within that cluster, returning `next_cursor: str | None` and serving `BrokerToolContext` cached post-pin `ground_columns_orchestrated()` results (`<= 64 KiB`, bypassing cache only when ad-hoc `steward_notes` are passed).

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Separate Runtime LLM Edge/Role Classifier Alongside Bootstrapper & `@ontology-first-mate`
*   **Pros**: Could synthesize role names dynamically without extending `glossary.yaml`.
*   **Cons**: Adds an extra per-column LLM pass, exhausts `STEP4_DEFAULT_BUDGET` (`24` turns), and introduces conflicting classifications with `glossary.yaml`.
*   **Reason for Rejection**: Rejected: extending `GlossaryTermSpec` with optional `played_by`/`role` and wiring filtered single/composite containment into `_grounding_projection.py` keeps one source of truth with zero duplicate LLM passes.

### Alternative B: Persisting Cleaned Descriptions Separately & Shipping an Internal LLM Description Cleaner in v1
*   **Pros**: Could rewrite abbreviated ERP comments into full prose and cache cleaned entries in SQLite/REST.
*   **Cons**: Burns ~1,000,000+ extra tokens on wide catalogs, doubles CLI/REST maintenance, and risks losing caveats (`"DO NOT USE"`).
*   **Reason for Rejection**: Rejected: persisting raw per-source `CatalogDescriptionBundle`s (`src:{source_id}`) and running one-pass multi-word DF stripping inside Layer 2a keeps storage minimal and prevents corpus denominator skew on HTTP slices.

### Alternative C: Caching Rerank Assignments for Partial Edit Replay vs. Committing Unpinned `Path B1`
*   **Pros**: Avoids pausing at a steward hold or re-running grounding after steward edits.
*   **Cons**: Unpinned `Path B1` commits corrupt Wave-1 Hub locks; partial rerank replay breaks when Pass-2 rescue terms live only in memory or IDF shifts candidate ordering on unedited terms.
*   **Reason for Rejection**: Rejected: zero-LLM symbolic preview (`< 1 s`) during `HOLD_CHECKPOINTED` plus one authoritative post-pin `ground_columns_orchestrated()` pass guarantees consistency.

### Alternative D: Collecting `target_key_digests` Inside Raw Extractors (`_extractors*`) or Dropping Completely
*   **Pros**: Extractor-level collection touches fewer orchestrator lines; dropping `target_key_digests` altogether relies solely on `<= 5,000`-row proving samples.
*   **Cons**: Raw extractors lack `PROVING_SALT`, PK/BK rankings, and global digest budgets, while remote SQL queries blow Databricks UC's 30 s timeout; conversely, dropping `target_key_digests` everywhere loses undeclared FKs on skewed >5,000-row local tables.
*   **Reason for Rejection**: Rejected: computing local-only `target_key_digests` post-`TableProfile` in `profiler.py` keeps cross-source salting accurate, remote UC fast (3 bulk queries), and `containment.py` strictly in-memory.

### Alternative E: Exposing Coordinator Raw Schema Inspection & Glossary-Write MCP Tools to `@ontology-first-mate`
*   **Pros**: Lets the coordinator read raw table descriptions and draft glossaries mid-turn.
*   **Cons**: Violates `@ontology-first-mate` Hard Rule 1 (`SKILL.md:30`), inflates coordinator context with raw metadata, and creates dual cold-start flows.
*   **Reason for Rejection**: Rejected: sequential Phase A -> Phase B orchestration keeps glossary bootstrap/approval in `_glossary_bootstrap.py`/`_glossary_approval.py` and routes cluster metadata through `@table-cluster-scout`.

### Alternative F: Lifting `GroundingRequest` Without an HTTP Edge Wrapper DTO
*   **Pros**: One DTO across CLI and REST.
*   **Cons**: Rejecting `> 50/500` inside FastAPI route handlers while OpenAPI advertises `1,000/20,000` violates `AGENTS.md` §3.1 #8 (*Cross-Surface Contract Parity*).
*   **Reason for Rejection**: Rejected: dedicated `HttpOntologyGroundReq` (`<= 50/500`) keeps HTTP schema and runtime aligned while allowing `1,000/20,000` single-pass local CLI/service runs.

### Alternative G: Concatenating Descriptions Into Primary BM25 Query or Mutating `SourceProfile`
*   **Pros**: Minimal changes in `build_column_query()` and `profiler.py`.
*   **Cons**: Concatenation degrades `query_self_score` and held-out FIBO `ECE`/`no_match_f1`; mutating `SourceProfile` breaks `schema_fingerprint` and Step-6 caches.
*   **Reason for Rejection**: Rejected: positive-log-odds secondary BM25 (`[0.52, 0.62]`) preserves clean FIBO invariance while physical `SourceProfile` remains immutable.

### Alternative H: Dynamic Third-Party Validator Plugin Loader or External-File-Only Glossaries
*   **Pros**: Extensible validator hooks or zero SQLite migration.
*   **Cons**: Plugin sandboxing adds premature attack surface; external-file-only glossaries break cross-machine `.opendv.zip` Wave-2 runs and historical `rescore_mapping()`.
*   **Reason for Rejection**: Rejected: stateless Work-Packet flags decouple external agents without plugin overhead, and versioned `pinned_glossary` / per-source `catalog_descriptions` travel inside `.opendv.zip`.

--------------------------------------------------------------------------------

## Non-Functional Requirements

### 1. Security & Privacy (`FR-INT-02` & `SCEN-07`)
*   **Unified Sanitization Order (`pii_core.py`):** HTML entity unescaping + zero-width/bidi strip + SQL-safe tag removal -> `strip_pii_spans(..., strip_placeholders=True)` + `ensure_no_redacted_placeholder()` -> character-cap truncation. Target: `0` raw PII leaks and `0` `REDACTED_PLACEHOLDER_LEAK` rejections across the seeded CUJ-8 adversarial corpus (recognizing regex patterns cannot catch arbitrary unformatted secrets; see Risks & Mitigations).
*   **Prompt-Injection Isolation:** Untrusted comments/sidecars enter `RerankColumnPacket.untrusted_description`, are scanned by `scan_rerank_fields_for_pii()`, and stay wrapped in `<<<UNTRUSTED_TABLE_DATA_{n}>>>` (`_grounding_reranker.py:183`), separate from trusted `steward_note`.
*   **Archive & Path Hardening:** Shared Layer-2b `_zip_xml_guard.py` enforces streaming byte counts (`<= 10 MiB` compressed, `<= 64 MiB` XML, `<= 100:1` ratio, `<= 50,000` `<dimension>` cells), zero UTF-8/UTF-16 `<!DOCTYPE`/`<!ENTITY>`, and Layer-5 `enforce_grounding_asset_path()` / Layer-4 `safe_open_no_follow()`. Generated glossaries disable YAML aliases and enforce `load_glossary()` + `validate_safe_regex()` + ref/cycle checks (`<= 8 MiB` local / `<= 2 MiB` HTTP).
*   **Receipt Anti-Laundering:** `draft_glossary` artifacts never mint `server_verified` receipts; `.opendv.zip` imports validate full history and mark imported receipts/glossaries `"imported_unverified"` until steward `--action confirm`.

### 2. Performance, Latency & Token Economics
*   **Containment & BM25 Scale Target (250 Tables / 5,000 Columns):** Pure in-memory inverted containment + local `target_key_digests` + posting-list `LexicalIndex` (`Decimal(28)` bit-exact) finishes in `< 5 s` wall-clock and `< 512 MiB` RSS; zero-LLM symbolic preview finishes in `< 1 s`.
*   **Databricks UC Query Efficiency:** `3` schema-wide SQL round-trips eliminate per-table N+1 metadata loops so extraction can operate within `profile_timeout_seconds = 30`.
*   **Budget & Edge Scale:** Independent `phase_a_budget` and `phase_b_budget` avoid budget starvation; auto-bootstrap pruning + `8 MiB` local ceiling prevents Wave-2 dead-ends; signature deduplication + `MultiTableRerankBatch` (`<= 25` cols/turn) pack reranks; checkpointed `UNCERTIFIED_DRAFT` resumes preserve completed shards; HTTP `HttpOntologyGroundReq` enforces `50/500` while local CLI/service runs project up to `1,000` tables / `20,000` columns; MCP tools stay `<= 64 KiB` with `0` nested LLM calls.

### 3. Observability & Operational Debuggability
*   **Telemetry & Audit Log:** `_glossary_bootstrap.py` and `_glossary_approval.py` emit `RunStreamEvent`s via `RunEventSink` + `HarnessBudget` (`Turns · Tokens · Active Seconds`, zero `_NOOP_SINK` placeholders) and `GLOSSARY_AUDIT_EVENT_TYPES` records in `audit_log`.
*   **Structured Diagnostics:** Always emit `SidecarMatchReport` (`matched_tables`, `unmatched_total`, `ambiguous_total`, `coverage_pct`), `ContainmentDiagnostics` (`suppression_counts_by_reason`, `pii_asymmetry_pairs`, `sampled_mismatch_pairs`), and description provenance details inside `EvidenceContribution.detail`.

### 4. Architecture, Token Caps & Quality Benchmarks
*   **Static Gates:** Zero violations of `V2_LAYER_BANS`, `D16` (`< 5,000` `cl100k_base` tokens/module across all `src/opendv/` and `web/src/` modules), `T14` (`tests/architecture/{test_import_contracts,test_module_token_budget,test_hardening_t14,test_mock_guards,test_ci_and_wheel_packaging}.py`), `export_contracts --check` (`61 -> 64` subcommands), `check_error_codes.py --check-ast` (`34` closed codes), `ruff`, `mypy src`, and `bun run --cwd web {codegen,typecheck,lint,build,test}`.
*   **FIBO & Multi-Domain Accuracy:** Clean FIBO held-out invariance (`top1_acc=0.9615`, `no_match_f1=0.875`, `abstain_ECE=0.0332`, `cusip_fast_path_ok=true`), `<= 0.02` noisy-comment delta (`top1_acc`, `no_match_f1`, `abstain_ECE`), FK F1 `>= 0.85`, self-hierarchy Precision `>= 0.90` / Recall `>= 0.80`, surrogate-int FP `<= 5%`, projection role accuracy `>= 0.88`, `Row 6` vs `Row 9`/`AP-12` accuracy `>= 0.95`, opaque-header Top-1 lift `>= +15 pp` / Top-3 `>= +20 pp`, and `100%` generated glossary validity.

--------------------------------------------------------------------------------

## Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **Catalog exceeds `1,000` tables or `8 MiB` local YAML ceiling** | Single-pass `GroundingRequest` or PyYAML parse exceeds local bounds. | Auto-bootstrap pruning strips `Row 10`/trivial attributes first; `SYNTAX_INVALID_ARGUMENT` / `cluster_id` domain splitting surfaces clear guidance before exceeding `8 MiB` or `1,000` tables. |
| **Skewed remote Databricks UC tables (`> 5,000` rows) without declared FKs** | Local-only `target_key_digests` does not run 10,000-row remote UC queries, leaving skewed tail keys unhashed. | UC extraction fetches declared constraints in bulk (`information_schema.table_constraints`/`referential_constraints`), pairs with `proving_sample_rows <= 5,000`, and logs `sampled_mismatch_pairs` in `ContainmentDiagnostics`. |
| **Composite FK false positives on multi-column enums** | Coincident low-cardinality pairs could mimic composite FKs. | Candidate tuples require portable type-family agreement, stem affinity, and non-sentinel cardinality (`K = 16` cap) prior to tuple matching, followed by `int_seq_coincidence` suppression. |
| **Regex PII blind spots or unformatted sensitive text** | Custom unstructured secrets may not match `strip_pii_spans` patterns. | Pre-normalize HTML entities and zero-width characters before PII stripping/truncation, isolate text inside `untrusted_description` nonce fences, and support `steward_note` overrides. |
| **Uncached formulas in Excel sidecars** | Workbooks saved without cached formula results show lower cell coverage under `data_only=True`. | Surfaced via lower `SidecarMatchReport.coverage_pct` and `parse_warnings` without double-loading untrusted XML formula ASTs. |
| **Step-4 budget exhaustion during Phase A or Phase B** | Partial work lost on wide warehouses. | Independent `phase_a_budget` and `phase_b_budget` checkpoint shards/batches cleanly into `UNCERTIFIED_DRAFT` (`202` / exit `5`) for deterministic resume. |
| **`agy` non-MCP print mode & `> 4,096`-byte `--json-schema` fallback** | Without MCP broker tools, `agy` drops Phase-B receipts and `tbl.columns[:12]` hides keys; nested dict schemas drop out of `agy --json-schema`. | Phase B auto-stages receipt-backed projection deltas on `provider_name == "agy"`, injects a Post-Pin Projection Digest + PK/FK-first column selection, and uses `< 4,096`-byte flat-list `BootstrapDraftOutput` + `max_validation_retries=2`. |
| **Large real lookup tables (`> 10,000` distinct keys) & nullable real FKs** | Skewed >10k-row code tables (`d_icd_diagnoses`) or 85%-NULL FKs (`SalesPersonID`) miss containment thresholds. | Containment computes `overlap_ratio` strictly over non-null/non-sentinel left values and records `target_digests_tables_capped` / `sampled_mismatch` diagnostics with glossary/description fallback. |

--------------------------------------------------------------------------------

## Additional Resources

*   [`docs/designs/ontology-grounding-engine-and-fibo-pack.md`](ontology-grounding-engine-and-fibo-pack.md) — Existing Layer-2a grounding engine, FIBO Pack v2, Logit-Normal calibration, and Step 4–5 projection specification.
*   [`docs/designs/dv2-modeling-engine-and-governance.md`](dv2-modeling-engine-and-governance.md) — Mode-1 stateless CLI (`opendv model {spec, profile, verify, run}`), `ProfileBundle`, `PkContainmentOverlap`, and multi-wave DV 2.0 evolution specification.
*   [`AGENTS.md`](../../AGENTS.md) — Non-negotiable 15 invariants (`V2_LAYER_BANS`, `D16`, `T14`, `REQ-DOC-01`, cross-surface parity, zero raw PII).

--------------------------------------------------------------------------------

## Future Improvements

*   **Benchmark-Gated Internal LLM Description Cleaner:** If ablation on real noisy ERP/mainframe catalogs shows deterministic DF stripping falls short of `+15 pp` Top-1 opaque-header lift, add an optional `AgentHarnessPort` cleaner feeding the same interface.
*   **Glossary Deprecation & Repin Ops (`glossary-sync --apply-repin`):** Add 3-tier drift auditing and `replaces_uris` repinning once Wave-2 additive patches prove stable.
*   **Workbench React UI for Draft Glossary & Sidecar Review:** Add UI drawers inside `web/` to inspect `SidecarMatchReport`, edit/confirm glossaries, and resolve holds.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation proceeds bottom-up across the 5-layer DAG so each layer passes `V2_LAYER_BANS`, `D16` (`< 5,000` `cl100k_base` tokens/module), `ruff`, `mypy src`, and unit tests before upper layers integrate it.

### Chronological Execution Phases
1.  **Phase 1 — Layer 1 Contracts (`src/opendv/models/`):** Add `grounding_ext.py` and `grounding_packets.py` (`D16` split); extend `grounding.py`, `grounding_spi.py`, `events.py`, `project.py`, `ontology.py`, `modeling_preferences.py`, `wire_dtos_vault.py`, `wire_dtos_discovery.py`, and `__init__.py` (updating callers alongside default shifts before PR verification).
2.  **Phase 2 — Layer 2a, Layer 2b & Verifier Core (`src/opendv/grounding/`, `src/opendv/sources/`, `src/opendv/verifier/`):** Consolidate `pii_core.py` text sanitization; implement shared `_zip_xml_guard.py`, `descriptions.py`, `sidecar_dict.py`, bulk UC/DuckDB/SQLite `--`/Parquet extraction, local-only post-profile `target_key_digests` (`extract_local_target_key_values` + `profiler.py`), signature-preserving containment + composite `hint_survey.py` updates, one-pass DF cleaner `_desc_cleaner.py`, posting-list index in `lexical.py`, calibrated positive-`phi_lex` `_desc_recall.py`/`calibration.py`, overlay guard, and glossary/FIBO SPI extensions (`pack_sha256`, `_KIND_MAP`).
3.  **Phase 3 — Layer 3 Modeling & Agent Skill Updates (`src/opendv/modeling/`, `src/opendv/agents/`):** Preserve full multi-key `table_bindings` in `modeling/prompts.py`, instruct `@ship-vault` via `ship-vault/SKILL.md`, pin containment FKs across `modeling/_sharding.py` shards, and keep `@ontology-first-mate` Hard Rule 1 aligned with enriched `scout_inspect_table_cluster`.
4.  **Phase 4 — Layer 4 Service, Persistence, Bootstrap, Projection & MCP (`src/opendv/service/`):** Extract `_state_glossary.py`, `_glossary_approval.py`, and `ontology_stateless.py` (`D16`); add per-source `"catalog_descriptions"` + zero-padded `pinned_glossary` history + `.opendv.zip` confirmation; separate Phase A (`_glossary_bootstrap.py`) from async Phase B resume + single post-pin `ground_columns_orchestrated()` snapshot; wire multi-key `_pick_keys()` + unified Step-3 loop in `_grounding_projection.py`; generalize `rescore_mapping`, `rescore_concept`, `apply_human_delta_op`, `compile_and_apply_deltas`, and `reconcile_yaml_ontology` via `KnowledgeSource`; enrich `scout_inspect_table_cluster` & paginated cached `coord_ground_columns`.
5.  **Phase 5 — Layer 5 CLI, REST API & Contracts (`src/opendv/cli/`, `src/opendv/api/`, `schemas/v2/`, `docs/`, `web/`):** Add `opendv ontology {spec, glossary, project}`, update `ontology ground`, `ontology construct`, `model profile`, `source attach`, `project init`, `settings project-set` (`commands_model.py`), and `project settings set` (`_commands_settings.py`), add `HttpOntologyGroundReq` + `RunTaskManager` resume + REST endpoints, and regenerate `cli-spec.json`, `openapi.json`, `project-bundle-v2.schema.json`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts`.
6.  **Phase 6 — Root README, Component & Platform User Guides, Architecture Designs, Skill & Doc-Sync (`README.md`, `CLAUDE.md`, `AGENTS.md`, `docs/`, `.agents/skills/`, `tests/docs/`):** Update the root `README.md`, `CLAUDE.md`, and `AGENTS.md` (`61 -> 64` subcommands, Two-Mode grounding, `.agents/skills/opendv-grounding/`), the Grounding 4-doc suite + `modeling/contributor-guide.md` cross-reference, top-level V2 architecture designs (`ontology-grounding-engine-and-fibo-pack.md`, `v2-clean-sheet-architecture.md`, `SITEMAP.md`), V2 user/scenario guides (`docs/29`, `docs/32`), Mode-1 agent skill (`.agents/skills/opendv-grounding/SKILL.md`), and doc-sync test registries.
7.  **Phase 7 — Benchmarks, Calibration & Verification (`scripts/`, `tests/`):** Align `scripts/calibrate_fibo_grounding.py`, generate deterministic synthetic 4-domain corpus (with composite keys), and execute all non-live, frontend, and live-provider gates.

---

### Target Files to Create / Modify

#### Phase 1: Layer 1 Contracts (`src/opendv/models/`)

1.  **`src/opendv/models/grounding_ext.py`** (`Create`), **`src/opendv/models/grounding_packets.py`** (`Create`), & **`src/opendv/models/__init__.py`** (`Modify`)
    *   **Type / Scope**: Layer-1 Pure `StrictModel` DTOs (zero `yaml`, excluded from `models/__init__.py` for `D16`).
    *   **Proposed Changes**: Put hoisted `GlossaryKind`, `GlossaryExpectedType`, `GlossaryTermSpec` (`+played_by`, `+role`), `GlossaryDocument`, `RawDescriptionEntry`, `SidecarMatchReport`, `CatalogDescriptionBundle`, `GlossaryCoverageStats`, `GlossaryPatchOp`, `PinnedGlossaryRevision`, `GlossaryDraftBundle`, and `GlossaryPatchProposal` in `grounding_ext.py`; put `BootstrapShardColumn`, `BootstrapTermItem`, `BootstrapDraftOutput`, `GlossaryBootstrapPacket`, `GlossaryBootstrapPacketBundle`, `MultiTableRerankBatch`, `RerankPacketBundle`, `RerankResultBundle`, `ClusterContextShardResp`, and `ContainmentDiagnostics` in `grounding_packets.py`; keep `__init__.py` exports invariant for `D16`.

2.  **`src/opendv/models/grounding.py`** (`Modify`) & **`src/opendv/models/grounding_spi.py`** (`Modify`)
    *   **Type / Scope**: Layer-1 Public & SPI Grounding DTOs.
    *   **Proposed Changes**: Define `OriginKind = Literal["project_graph_a", "reference_standard", "draft_glossary"]` across `CandidateMapping`, `TableAnchorCandidate`, `KnowledgeSourceMetadata`, `RecallHit`, `CandidateChannelInputs`, and `LexicalIndex`; add raw `catalog_description` / `sidecar_description` on `ColumnEvidence` & `TableEvidence` and outgoing top-3 `containment_hints` solely on `TableEvidence`; lift `GroundingRequest` defaults & limits (`max_tables=1000`, `max_columns=20000` with total-column validator); extend `OntologyGroundReq.knowledge_source` (`"auto"` + `_validate_request_and_source` allowing `project_id` with `glossary_path=None`) and `GroundingPolicy.enable_description_recall`; add `table_id`, `table_name`, `signature_id` on `RerankColumnPacket`, `TableRerankAssignment`, and `TableRerankResult.model_json_schema()` (`grounding_spi.py:218-248`), plus `untrusted_description` on `RerankColumnPacket`.

3.  **`src/opendv/models/events.py`** (`Modify`), **`src/opendv/models/project.py`** (`Modify`), **`src/opendv/models/ontology.py`** (`Modify`), **`src/opendv/models/modeling_preferences.py`** (`Modify`), **`src/opendv/models/wire_dtos_vault.py`** (`Modify`), & **`src/opendv/models/wire_dtos_discovery.py`** (`Modify`)
    *   **Type / Scope**: Layer-1 Receipts, Settings, Composite Keys & REST DTOs.
    *   **Proposed Changes**: Add `knowledge_source_kind` to `GroundingReceipt` & export `GLOSSARY_AUDIT_EVENT_TYPES = frozenset({"GLOSSARY_DRAFT_GENERATED", "GLOSSARY_PATCH_PROPOSED", "GLOSSARY_PINNED", "GLOSSARY_DRAFT_REJECTED", "GLOSSARY_IMPORT_CONFIRMED"})` (`events.py`); add `domain_mode` to `ProjectSettingsSnapshot` and `ProjectSettingsPatchReq` (`project.py`, `extra="forbid"`) plus `ProjectInitReq` and `SourceAttachReq` (`sidecar_paths`, `include_catalog_comments` in `wire_dtos_discovery.py`); define `HttpOntologyGroundReq` (`len(tables) <= 50` and total cols `<= 500`), `GlossaryBootstrapReq`, `GlossaryApproveReq`, `GlossaryApproveResp`, `GlossaryRejectReq`, and `GlossaryConfirmReq` (`wire_dtos_discovery.py`); add `source_col_names: list[str] = Field(default_factory=list)`, `target_col_names: list[str] = Field(default_factory=list)`, `source_anchor_col_names: list[str] = Field(default_factory=list)` to `OntologyRelationship` (`ontology.py`, populated even for 1-column FKs); extend `PkContainmentOverlap` with the 10 metadata/composite fields (`overlap_ratio` canonical) and add `target_key_digests` to `CachedTableSample` (`modeling_preferences.py`); add `catalog_metadata: dict[str, CatalogDescriptionBundle]` and `containment_diagnostics` to `ProfileBundle` (`wire_dtos_vault.py`).

#### Phase 2: Layer 2a, Layer 2b & Verifier (`src/opendv/grounding/`, `src/opendv/sources/`, `src/opendv/verifier/`)

4.  **`src/opendv/grounding/kernel/pii_core.py`** (`Modify`)
    *   **Type / Scope**: Layer-2a Shared Sanitization Helper.
    *   **Proposed Changes**: Add shared `sanitize_untrusted_text()` unescaping HTML entities, removing zero-width/bidi control characters and HTML tags while preserving SQL `<`/`>`, and running `strip_pii_spans(..., strip_placeholders=True)` + `ensure_no_redacted_placeholder()` before length truncation.

5.  **`src/opendv/sources/_zip_xml_guard.py`** (`Create`), **`src/opendv/sources/descriptions.py`** (`Create`), & **`src/opendv/sources/sidecar_dict.py`** (`Create`)
    *   **Type / Scope**: Layer-2b Archive Hardening, Catalog Comment Extraction & Sidecars.
    *   **Proposed Changes**: Implement streaming byte-counted zip/UTF-8+UTF-16 XXE/`<dimension>` pre-checks in `_zip_xml_guard.py`; extract bulk UC comments, DuckDB comments/constraints, trailing `--` SQLite DDL comments, and Parquet Arrow/Spark metadata through `pii_core.sanitize_untrusted_text()` in `descriptions.py`; parse `CSV`, single-pass `XLSX` (`<= 10 MiB`, merged cells, first-15-row headers), and GFM `Markdown` into `(CatalogDescriptionBundle, SidecarMatchReport)` in `sidecar_dict.py` (`parse_sidecar_dictionaries(sources_or_bytes, tables)`).

6.  **`src/opendv/sources/_extractors.py`** (`Modify`), **`src/opendv/sources/_extractors_files.py`** (`Modify`), **`src/opendv/sources/proving_cache.py`** (`Modify`), **`src/opendv/sources/adapters.py`** (`Modify`), & **`src/opendv/sources/__init__.py`** (`Modify`)
    *   **Type / Scope**: Layer-2b Connectors, Zip Guarding, Local Digest Fetching & Companion Outputs.
    *   **Proposed Changes**: Refactor Databricks UC metadata & constraint queries into `3` schema-wide bulk queries tolerating varying column-tuple arity (`_extractors.py`); share `_zip_xml_guard.py` in `extract_xlsx()`, extract DuckDB single/composite `duckdb_constraints()` + SQLite `--` + Parquet KV comments, and add `extract_local_target_key_values()` (bounded `<= 10,000` distinct local keys per single/composite key tuple with timeout guard) in `_extractors_files.py`/`adapters.py`; preserve `target_key_digests` inside `build_proving_cache_file()` (`proving_cache.py`); export `profile_source_with_metadata` and `compute_pk_containment_overlaps_with_diagnostics` from `sources/__init__.py`.

7.  **`src/opendv/sources/profiler.py`** (`Modify`), **`src/opendv/sources/containment.py`** (`Modify`), **`src/opendv/sources/grounding_adapter.py`** (`Modify`), & **`src/opendv/verifier/hint_survey.py`** (`Modify`)
    *   **Type / Scope**: Layer-2b Pure In-Memory Containment, Local Post-Profile Digests & Survey Deduplication.
    *   **Proposed Changes**: Add signature-preserving `profile_source_with_metadata() -> ProfileWithMetadataResult` (`profiler.py`) calling `extract_local_target_key_values()` post-`TableProfile` on local sources (`<= 10,000`/key, `<= 1,000,000` global, `pk_ord`-ordered `",".join(pk_cols)`) and lowering the containment trigger at line 448 from `>= 2` to `>= 1` table; upgrade `containment.py` (`compute_pk_containment_overlaps_with_diagnostics()`) with inverted indexing, numeric-only `v == floor(v)`, `CanonicalSentinel` skipping, composite FKs (`arity 2..4`, `K = 16` candidate tuples), `min_hashes >= 2` lookup/hierarchy thresholds, and isolated `ContainmentDiagnostics` suppression records; lift `grounding_adapter.py:70-71, 121-122` defaults to `1,000/20,000`, inject raw PII-stripped descriptions + top-3 outgoing/self `containment_hints`, and add `profile_bundle_to_grounding_request()`; update `hint_survey.py:110-116, 212-228, 380-384` for composite `(left_cols, right_cols)` keying.

8.  **`src/opendv/grounding/structured/_desc_cleaner.py`** (`Create`), **`src/opendv/grounding/structured/_desc_recall.py`** (`Create`), **`src/opendv/grounding/kernel/lexical.py`** (`Modify`), **`src/opendv/grounding/kernel/calibration.py`** (`Modify`), **`src/opendv/grounding/kernel/overlay.py`** (`Modify`), **`src/opendv/grounding/structured/engine.py`** (`Modify`), & **`src/opendv/grounding/structured/steward_context.py`** (`Modify`)
    *   **Type / Scope**: Layer-2a One-Pass Multi-Word DF Cleaning, Posting-List BM25, Secondary Recall & Quarantine.
    *   **Proposed Changes**: Implement internal `@dataclass CleanedDescriptionResult` + one-pass multi-word (`[a-z0-9]+` 2–3 word n-grams) DF stoplist builder with `protected_labels = table_names | active_glossary_labels` (`_desc_cleaner.py`); implement `_desc_recall.py` (`calibration._OPAQUE_RE`, `[0.52, 0.62]` monotonic scaling for `raw >= 0.35`, excluding `steward_note`); add posting-list index in `lexical.py`; wire `effective_lex = max(lex_score, desc_lex_score)`, `desc_only_rescue`, `OriginKind`, and fast-path/`skos:exactMatch` vetoes in `calibration.py` (`determine_suggested_predicate`, `check_fast_path_eligible`); guard `OverlayKnowledgeSource` (`overlay.py:124-163, 286, 332`) against promoting `"draft_glossary"`; share stage-1 recall helper, containment `_is_fk()`, and FK-precedence (`declared fk_ref > containment_hints > FOREIGN_ROLE_PREFIXES`) in `engine.py:113-116`; normalize `ColumnEvidence`/`TableEvidence` descriptions via `sanitize_untrusted_text()` and populate `RerankColumnPacket.untrusted_description` separately from `steward_notes` in `steward_context.py`.

9.  **`src/opendv/grounding/providers/glossary/loader.py`** (`Modify`), **`src/opendv/grounding/providers/glossary/knowledge_source.py`** (`Modify`), & **`src/opendv/grounding/providers/fibo/loader.py`** (`Modify`)
    *   **Type / Scope**: Layer-2a Glossary & FIBO Knowledge Source SPI.
    *   **Proposed Changes**: Re-export hoisted glossary models, raise local `MAX_GLOSSARY_BYTES` to `8 MiB`, keep `SYNTAX_INVALID_ARGUMENT` on anchor/size violations, and add `validate_glossary_references()` (`loader.py`); support `"party_role"`, `"agreement"`, `"temporal"`, `"quantity_measure"` in `_KIND_MAP` & `_has_anchors`, `played_by`/`role` neighborhood links, `approval_state`, `CalibrationParams(calibration_mode="empirical_calibrated", T=0.5, s_null_base=-1.22, gamma_null=0.10, c_cal=2.95, beta_0=-1.2, channel_weights={"lex": 2.2, "surface": 2.4, "shape_range": 1.8, "anchor": 1.1, "agent": 2.0})`, and `.pack_sha256` (`knowledge_source.py`); expose `.pack_sha256` property on `FiboPackQueryAdapter` (`fibo/loader.py:450-523`).

#### Phase 3: Layer 3 Modeling & Agent Skill Updates (`src/opendv/modeling/`, `src/opendv/agents/`)

10. **`src/opendv/modeling/prompts.py`** (`Modify`), **`src/opendv/modeling/_sharding.py`** (`Modify`), **`src/opendv/agents/subprocess_runner.py`** (`Modify`), **`src/opendv/agents/packs/ship-vault/SKILL.md`** (`Modify`), & **`src/opendv/agents/packs/ontology-first-mate/SKILL.md`** (`Modify`)
    *   **Type / Scope**: Layer-3 Vault Modeling Prompts, Sharding, `agy` Model Routing & Coordinator/Vault Skills.
    *   **Proposed Changes**: Update `_compact_ont()` in `prompts.py:148` to preserve full composite `table_bindings` (removing `[:8]` flat truncation); update `resolve_cluster_assignments()` in `_sharding.py:60-66, 177-184` to extract containment `left_col`/`left_cols`/`right_col`/`right_cols` alongside `c.fk_ref` when pinning columns across shards; include `"glossary-bootstrapper"` alongside `"grounding-reranker"` in `subprocess_runner.py:310-315` (`gemini-3.8-flash-low` default for `agy`); instruct `@ship-vault` in `ship-vault/SKILL.md` to map multi-column `source_col_names`/`source_anchor_col_names` onto `LinkParticipantSpec`; keep `ontology-first-mate/SKILL.md` Hard Rule 1 aligned with enriched `scout_inspect_table_cluster` and paginated `ground_columns`.

#### Phase 4: Layer 4 Service, Persistence, Bootstrap, Projection & MCP (`src/opendv/service/`)

11. **`src/opendv/service/_state_ddl.py`** (`Modify`), **`src/opendv/service/_state_glossary.py`** (`Create`), **`src/opendv/service/state_store.py`** (`Modify`), **`src/opendv/service/bundles/exporter.py`** (`Modify`), **`src/opendv/service/bundles/importer.py`** (`Modify`), **`src/opendv/service/bundles/_bundle_validate.py`** (`Modify`), & **`src/opendv/service/workflows/projects_svc.py`** (`Modify`)
    *   **Type / Scope**: Layer-4 SQLite Revisions, `.opendv.zip` History & `domain_mode` Init (`D16` Split).
    *   **Proposed Changes**: Add `"pinned_glossary"`, `"staged_glossary_draft"`, `"staged_glossary_patch"`, `"catalog_descriptions"` to `VALID_REV_KINDS`; implement zero-padded `"v0001"` pin ordering, `delete_revisions_by_key()` for `"src:{source_id}"` detach cleanup, `expected_draft_sha256`/lease guards, and immutable `v{N+1:04d}` append on `--action confirm` in `_state_glossary.py` (`state_store.py` delegates); export `pinned_glossaries.json` (all versions) + `catalog_descriptions.json` (`exporter.py`, `projects_svc.py:175-232`); validate imported glossaries/descriptions & verify historical receipt hashes while keeping `"imported_unverified"` provenance on imported records (`importer.py:364-384`, `_bundle_validate.py`); wire `domain_mode` in `projects_svc.py:90-145`.

12. **`src/opendv/service/workflows/_glossary_bootstrap.py`** (`Create`), **`src/opendv/service/workflows/_glossary_approval.py`** (`Create`), & **`src/opendv/service/workflows/_containment_projection.py`** (`Create`)
    *   **Type / Scope**: Layer-4 Phase A Bootstrapper, Symbolic Preview, Steward Gate & Multi-Key Containment Grouping (`D16` Split).
    *   **Proposed Changes**: Implement auto-pruned (`Row 10`/trivial attr exclusion) cluster-sharded Phase A bootstrapper (`BootstrapDraftOutput` `< 4,096`-byte schema + deterministic Python `yaml.safe_dump(..., sort_keys=False)` assembly + `max_validation_retries=2`) & Wave-2 `GlossaryPatchProposal` drafter with `phase_a_budget` checkpointing (`_glossary_bootstrap.py`); implement zero-LLM symbolic preview (`< 1 s`, `0` receipts), `validate`/`approve`/`reject`/`confirm`, and `GLOSSARY_AUDIT_EVENT_TYPES` (`_glossary_approval.py`); implement `build_containment_index()`, `logical_fks_for_table()` (`LogicalFkEdge`), and deterministic cross-source containment cache in `_containment_projection.py`.

13. **`src/opendv/service/workflows/_grounding_projection.py`** (`Modify`), **`src/opendv/service/workflows/_grounding_orchestrator.py`** (`Modify`), & **`src/opendv/service/workflows/_grounding_reranker.py`** (`Modify`)
    *   **Type / Scope**: Layer-4 Composite 4-Step Projection & Multi-Table Reranker.
    *   **Proposed Changes**: Implement composite `_pick_keys()`, unified Step-3 Row 9 / Phase B 7-tier loop with `consumed_composite_fk_cols`, space-safe Vault slugifying (`[Order Details]` -> `hub_order_details` while keeping exact physical bindings for quoted Step-7 SQL), safe empty-`choices` fallbacks, `AP-12` lookup map, `edge_kind == "self_table_hierarchy"` `hal_*` naming, and collision-free composite Link URIs (`_grounding_projection.py`, demoting `FOREIGN_ROLE_PREFIXES`); add `ground_columns_orchestrated()` Phase-B checkpointing, `MultiTableRerankBatch` packing/signature fan-out (`signature_fanout` -> `engine.finalize()`), `ext_map()` `draft_glossary` -> `None`, `ProjectionState.target_of()` `LogicalFkEdge` lookup, and multi-column `emit_junction_relationships()` (`_grounding_orchestrator.py:403-443`); update `_grounding_reranker.py:102-214, 330-342` for multi-table `(signature_id | table_id, column_name)` prompts/validation, `untrusted_description` PII scanning + fencing, and containment-first `is_foreign_fk_column` precedence.

14. **`src/opendv/service/workflows/_ontology_human_ops.py`** (`Modify`), **`src/opendv/service/workflows/_ontology_deltas.py`** (`Modify`), **`src/opendv/service/workflows/_discovery_run_ctx.py`** (`Modify`), **`src/opendv/service/workflows/_discovery_run.py`** (`Modify`), **`src/opendv/service/workflows/_discovery_ontology.py`** (`Modify`), & **`src/opendv/service/workflows/_discovery_sources.py`** (`Modify`)
    *   **Type / Scope**: Layer-4 Step 4–5 Orchestration, `agy` Phase-B Parity, Commit Gate & Human Rescoring.
    *   **Proposed Changes**: Generalize `rescore_mapping`, `rescore_concept`, `apply_human_delta_op`, `_apply_additive_op` (`_ontology_deltas.py:108-118`), `compile_and_apply_deltas`, and `reconcile_yaml_ontology` to use `KnowledgeSource | FiboPackQueryAdapter` (`_ontology_human_ops.py`, `_ontology_deltas.py`); add dynamic pack provenance, composite allowlists (`source_col_names`/`target_col_names`/`source_anchor_col_names`), PK/FK-first column selection replacing `tbl.columns[:12]` (`:285`), and compact Post-Pin Projection Digest injection (`_discovery_run_ctx.py`); orchestrate sequential Phase A (`HOLD_CHECKPOINTED` `glossary_approval`, rejected by `answer_hold`) -> `resume_glossary_approved_run` async Phase B single grounding snapshot -> auto-staged receipt-backed `project_grounding_to_deltas()` proposals when `harness.provider_name == "agy"` or MCP scout/coordinator on MCP-capable harnesses (`_discovery_run.py`); enforce open-hold & draft/`imported_unverified` blocking in `commit_ontology()` while permitting human-rescorable mappings and passing active pack adapters in BOTH `validate_ontology()` (`_discovery_ontology.py:227-261`) and `commit_ontology()` (`284-319`); capture per-source descriptions and invalidate project containment cache on `attach_source`, `upload_source`, `reattach_source`, and `detach_source` (`_discovery_sources.py`).

15. **`src/opendv/service/_mcp_grounding_tool.py`** (`Modify`), **`src/opendv/service/_mcp_scout_tools.py`** (`Modify`), **`src/opendv/service/_mcp_tools.py`** (`Modify`), **`src/opendv/service/mcp_broker.py`** (`Modify`), **`src/opendv/service/_mcp_ports.py`** (`Modify`), **`src/opendv/service/workflows/ontology_stateless.py`** (`Create`), **`src/opendv/service/workflows/discovery_svc.py`** (`Modify`), **`src/opendv/service/workflows/modeling_stateless.py`** (`Modify`), **`src/opendv/service/workflows/_vault_proving.py`** (`Modify`), & **`src/opendv/service/app_service.py`** (`Modify`)
    *   **Type / Scope**: Layer-4 MCP Tools, Stateless Facades (`D16` Split) & Services.
    *   **Proposed Changes**: Serve paginated `cluster_id`-sliced cached grounding snapshots (`cursor` + `column_offset` + `next_cursor`) in `coord_ground_columns` (`_mcp_grounding_tool.py`); store Phase-B grounding snapshot cache on `BrokerToolContext` (`_mcp_tools.py`); return `ClusterContextShardResp` (`<= 64 KiB`) from `scout_inspect_table_cluster` (`_mcp_scout_tools.py`, `mcp_broker.py:222`) and add `get_revision_by_key` on `ProjectStatePort` (`_mcp_ports.py:101-170`); put stateless Mode-1 facades including `RerankResultBundle` `signature_fanout` unpacking in `ontology_stateless.py`; update `discovery_svc.py:386-475` (`"auto"` / `project_id` / `1,000/20,000` + `approve_glossary`, `reject_glossary`, `confirm_imported_glossary`, `resume_glossary_approved_run` delegated via `OpenDVService` in `app_service.py`); update `modeling_stateless.py:193-198` (`(left_cols, right_cols)` deduplication + `profile_sources_stateless(sidecar_paths=..., include_catalog_comments=...)`); wire `load_cached_proving_samples_with_digests()` and `profile_source_with_metadata()` in `_vault_proving.py:165, 257`.

#### Phase 5: Layer 5 CLI, REST API & Contracts (`src/opendv/cli/`, `src/opendv/api/`, `schemas/v2/`, `docs/`, `web/`)

16. **`src/opendv/cli/_commands_glossary_cli.py`** (`Create`), **`src/opendv/cli/_commands_grounding.py`** (`Modify`), **`src/opendv/cli/commands_workflows.py`** (`Modify`), **`src/opendv/cli/commands_model.py`** (`Modify`), **`src/opendv/cli/commands_core.py`** (`Modify`), **`src/opendv/cli/_commands_settings.py`** (`Modify`), **`src/opendv/cli/_commands_sources.py`** (`Modify`), **`src/opendv/cli/_client_grounding.py`** (`Modify`), **`src/opendv/cli/_client_workflows.py`** (`Modify`), **`src/opendv/cli/export_contracts.py`** (`Modify`), **`src/opendv/api/routes_workflows.py`** (`Modify`), & **`src/opendv/api/_route_helpers.py`** (`Modify`)
    *   **Type / Scope**: Layer-5 CLI (`61 -> 64`), HTTP Client & REST API.
    *   **Proposed Changes**: Implement `opendv ontology {spec, glossary, project}` (`_commands_glossary_cli.py`, registered onto `ontology_app` inside `commands_workflows.py` while keeping `ontology construct` `--project --wait`); update `opendv ontology ground` (`--profile`, `--knowledge-source auto`, `--emit-rerank-packets`, `--rerank-results`, `--out` in `_commands_grounding.py`), `opendv model profile` (`--sidecar`, `--include-catalog-comments` in `commands_model.py`), `opendv settings project-set --domain-mode` (`commands_model.py:162-206, 520-563`), `opendv project settings set --domain-mode` (`_commands_settings.py:571-619`), `opendv project init --domain-mode` (`commands_core.py`), and `opendv source attach --sidecar --include-catalog-comments` (`_commands_sources.py`); add `_CLI_HTTP_ROUTES` entries (`"ontology spec": None`, `"ontology project": None`, `"ontology glossary": ("POST", "/api/v1/projects/{project_id}/ontology/glossary/bootstrap")` in `export_contracts.py`); enforce `HttpOntologyGroundReq` `50/500`, `<= 2 MiB` cap on `GlossaryApproveReq.draft_yaml` & `glossary_path` (`_route_helpers.py`), `RunTaskManager.launch_run(..., resume_glossary_approved_run)` on `/glossary/approve`, and REST `bootstrap`/`approve`/`reject`/`confirm` (`routes_workflows.py`, `_client_grounding.py`, `_client_workflows.py` polling `resumed_run_id` under `--wait`).

17. **`schemas/v2/cli-spec.json`** (`Modify`), **`schemas/v2/openapi.json`** (`Modify`), **`schemas/v2/project-bundle-v2.schema.json`** (`Modify`), **`docs/16-cli-reference.md`** (`Modify`), & **`web/src/api/types.generated.ts`** (`Modify`)
    *   **Type / Scope**: Regenerated V2 Contracts & TypeScript Bindings.
    *   **Proposed Changes**: Regenerate via `python -m opendv.cli.export_contracts`, `scripts/generate_cli_reference.py`, and `bun run --cwd web codegen`.

#### Phase 6: Root README, User Guides, Architecture Designs, Agent Skill & Doc-Sync (`README.md`, `AGENTS.md`, `CLAUDE.md`, `docs/`, `.agents/skills/`, `tests/docs/`)

> Live documentation files (`README.md`, `user-guide.md`, architecture designs, `docs/29`, `docs/32`) are updated here in Phase 6 *after* Phase 5 regenerates `schemas/v2/cli-spec.json`, because `tests/docs/test_doc_code_snippets.py` checks every fenced `opendv` CLI command in `ACTIVE_SNIPPET_DOCS` against `cli-spec.json`.

18. **`docs/components/grounding/README.md`** (`Modify`), **`docs/components/grounding/user-guide.md`** (`Modify`), **`docs/components/grounding/contributor-guide.md`** (`Modify`), **`docs/components/modeling/contributor-guide.md`** (`Modify`), & **`.agents/skills/opendv-grounding/SKILL.md`** (`Create`)
    *   **Type / Scope**: Ontology Grounding Component 4-Doc Suite (`REQ-DOC-01`), Mode-1 Agent Skill & Modeling Composite-Key Cross-Reference.
    *   **Proposed Changes**:
        *   `docs/components/grounding/README.md`: expand scope to Two-Mode Grounding (Mode 1 `opendv ontology {spec, glossary, ground, project}` + `.agents/skills/opendv-grounding/SKILL.md`; Mode 2 Phase A -> Pin -> Phase B cold-start bootstrap), catalog/sidecar descriptions, composite PK/FK containment, and link both `ontology-grounding-engine-and-fibo-pack.md` and `arbitrary-domain-grounding-and-glossary-bootstrap.md`.
        *   `docs/components/grounding/user-guide.md`: add Mode-1 external-agent workflow, Mode-2 cold-start `domain_mode=arbitrary` / `HOLD_CHECKPOINTED` approve/edit/reject/confirm lifecycle, `--sidecar` / `--include-catalog-comments` / `SidecarMatchReport`, `played_by`/`role` + `8 MiB` local glossary YAML schema, multi-key containment & `ContainmentDiagnostics`, non-MCP `agy` Phase-B behavior, and worked examples.
        *   `docs/components/grounding/contributor-guide.md`: update module map (`_desc_cleaner.py`, `_desc_recall.py`, `pii_core.py`, plus collaborating `sources/{descriptions,sidecar_dict,_zip_xml_guard,containment}.py` and `service/workflows/{_glossary_bootstrap,_glossary_approval,_containment_projection,ontology_stateless}.py`), Layer-2a/2b boundaries, `BootstrapDraftOutput` `< 4,096`-byte schema rule, and real-data `agy` UAT recipes.
        *   `docs/components/modeling/contributor-guide.md`: add brief cross-reference for multi-column composite `OntologyRelationship` / `LinkParticipantSpec` handoff in `modeling/prompts.py`, `modeling/_sharding.py`, and `ship-vault/SKILL.md`.
        *   `.agents/skills/opendv-grounding/SKILL.md`: author normative Mode-1 external-agent protocol (`model profile` -> `ontology spec` -> `glossary` -> `ground` -> `project` -> `model verify`), matching `.agents/skills/opendv-modeling/SKILL.md`.

18b. **`README.md`** (`Modify`), **`AGENTS.md`** (`Modify`), **`CLAUDE.md`** (`Modify`), **`docs/designs/ontology-grounding-engine-and-fibo-pack.md`** (`Modify`), **`docs/designs/v2-clean-sheet-architecture.md`** (`Modify`), **`docs/29-discovery-grounding-and-evolution-scenarios.md`** (`Modify`), **`docs/32-v2-user-experience-and-scenario-guide.md`** (`Modify`), **`docs/designs/SITEMAP.md`** (`Modify`), **`tests/docs/test_doc_code_snippets.py`** (`Modify`), & **`tests/docs/test_m5_phase1_to_4_doc_sync.py`** (`Modify`)
    *   **Type / Scope**: Root README, Platform User Guides, V2 Architecture Designs & Doc-Sync Tests.
    *   **Proposed Changes**:
        *   `README.md`: update `61 -> 64` subcommands (`:50`, `:158`, `:189`), add `spec`, `glossary`, `project` to `opendv ontology` (`:165`), add arbitrary-domain cold-start bootstrap, sidecars, and Mode-1 grounding to §1 Capabilities (`:42-44`) & §2 Quick Start (`:103-114`), list `.agents/skills/opendv-grounding/` in the repo tree (`:190`), and add `arbitrary-domain-grounding-and-glossary-bootstrap.md` + `.agents/skills/opendv-grounding/SKILL.md` under §8 Ontology Grounding Component & Architecture (`:225-229`).
        *   `AGENTS.md` & `CLAUDE.md`: update `61 -> 64` subcommands and add `.agents/skills/opendv-grounding/SKILL.md` / `grounding` two-mode parity references.
        *   `docs/designs/ontology-grounding-engine-and-fibo-pack.md`: add top `> [!NOTE]` Amendment banner linking to `arbitrary-domain-grounding-and-glossary-bootstrap.md` (arbitrary-domain cold start, description extraction/secondary BM25, composite PK/FK containment, Phase A -> Pin -> Phase B, `agy` parity, and `61 -> 64` subcommands).
        *   `docs/designs/v2-clean-sheet-architecture.md`: add top `> [!NOTE]` Amendment entry alongside the `2026-11-26` harness amendment linking to `ontology-grounding-engine-and-fibo-pack.md`, `dv2-modeling-engine-and-governance.md`, and `arbitrary-domain-grounding-and-glossary-bootstrap.md` (`61 -> 64` subcommands, Steps 2–5 arbitrary-domain cold start).
        *   `docs/29-discovery-grounding-and-evolution-scenarios.md` & `docs/32-v2-user-experience-and-scenario-guide.md`: document `domain_mode`, `--sidecar`, `--include-catalog-comments`, Phase A `HOLD_CHECKPOINTED` glossary approval, Wave-2 `GlossaryPatchProposal`, `.opendv.zip` `--action confirm`, and Mode-1 `opendv ontology {spec, glossary, ground, project}`.
        *   `docs/designs/SITEMAP.md`: update `61 -> 64` subcommands and set status to `Implemented` upon merge.
        *   `tests/docs/test_doc_code_snippets.py` & `tests/docs/test_m5_phase1_to_4_doc_sync.py`: add `.agents/skills/opendv-grounding/SKILL.md` to `ACTIVE_SNIPPET_DOCS` and `docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md` to `ACTIVE_V2_DOCS`.

#### Phase 7: Benchmarks, Calibration & Real-Data `agy` UAT (`scripts/`, `tests/`)

19. **`scripts/calibrate_fibo_grounding.py`** (`Modify`) & **`tests/grounding/benchmarks/arbitrary_domain_v1.py`** (`Create`)
    *   **Type / Scope**: Calibration Pipeline Alignment & 4-Domain Corpus Generator.
    *   **Proposed Changes**: Reuse shared `engine.py` stage-1 recall helper and add `--verify-noisy-notes` (`<= 0.02` delta on `top1_acc`, `no_match_f1`, `abstain_ECE`); deterministically generate synthetic zero-PII DBs, Excel/CSV/Markdown sidecars, composite-key schemas (`tenant_id, order_id`), and gold Graph A topologies into `tmp_path`.

20. **`tests/fixtures/arbitrary_real/real_dataset_manifest.yaml`** (`Create`), **`tests/fixtures/arbitrary_real/fetch_real_datasets.py`** (`Create`), & **`tests/grounding/test_arbitrary_domain_real_agy_uat.py`** (`Create`)
    *   **Type / Scope**: Real-Data Fetcher (`D1`–`D6` outside Git binaries) & Live-Provider `agy` UAT Suite (`UAT-ARB-01..06`).
    *   **Proposed Changes**:
        *   **Real-Data Fetcher (`real_dataset_manifest.yaml`, `fetch_real_datasets.py`):** Mirrors [`tests/fixtures/public_am/fetch_public_datasets.py`](../../tests/fixtures/public_am/fetch_public_datasets.py) with SHA-256 verification, gitignored `.dev/uat_cache/` (or `$OPENDV_UAT_CACHE_DIR`), `--mode auto|live|offline` (DuckDB TPC-DS, `public_am`, and Northwind/Chinook offline fixtures run without network), and paired variant builders (original DDL oracle, zero-FK stripped clone, Wave-1/Wave-2 cross-format splits). Covers 6 open-licensed, zero-real-PII public datasets:
            *   **D1:** Northwind SQLite (MIT, `https://raw.githubusercontent.com/jpwhite3/northwind-SQLite3/master/dist/northwind.db`, `13` tables, `[Order Details]` composite PK, `9`-row `Employees.ReportsTo`, zero-FK clone oracle).
            *   **D2:** Synthea EHR CSVs (Apache 2.0, `https://storage.googleapis.com/synthea-public/synthea_sample_data_csv_apr2020.zip`, deterministic 100-patient slice with synthetic PII) + OHDSI OMOP CDM v5.4 CSV Dictionary (Apache 2.0, `https://raw.githubusercontent.com/OHDSI/CommonDataModel/main/inst/csv/OMOP_CDMv5.4_Field_Level.csv`).
            *   **D3:** U.S. Dept. of Education College Scorecard (Public Domain, `https://collegescorecard.ed.gov/assets/CollegeScorecardDataDictionary.xlsx` + institution CSV slice) + optional MIMIC-IV Clinical Demo v2.2 (ODbL 1.0, `https://physionet.org/files/mimic-iv-demo/2.2/`, composite `(icd_code, icd_version)` PK, `> 100k`-row `d_icd_diagnoses`).
            *   **D4:** DuckDB native TPC-DS (`CALL dsdgen(sf=0.01, keys=TRUE)`, MIT/synthetic, `24` tables, composite PKs, zero download) + zero-FK Parquet/DuckDB export.
            *   **D5:** AdventureWorks OLTP (MIT, `microsoft/sql-server-samples` / `martinandersen3d/AdventureWorks-for-SQLite`, `71` tables across `5` schemas, `SalesOrderDetail` composite `MAS`, `BillOfMaterials`, nullable `SalesPersonID` FK, SQL comments) + Chinook SQLite (MIT, `https://raw.githubusercontent.com/lerocha/chinook-database/master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite`).
            *   **D6:** Existing `data/public_am/` (Public Domain SEC/FRED + checked-in fixtures) + seeded adversarial comment/sidecar copy.
        *   **Real-Data & Real-`agy` UAT Matrix (`test_arbitrary_domain_real_agy_uat.py`, `@pytest.mark.live_provider`):** Preflights `resolve_cli_binary("agy")` + `probe_agy()`, runs under `setup_isolated_env(..., preserve_live_auth=True)` + `snapshot_dir_mtimes(env.host_local_opendv)` + `OPENDV_TEST_CANARY`, pins fast `agy` models (`gemini-3.8-flash-low` rerank/bootstrap, `gemini-3.8-flash-high` coordinator/vault) with explicit `HarnessBudget` ceilings, and asserts structural/oracle invariants:

| Test ID | Dataset & Variant | Harness Mode | Scenario Exercised & Structural Pass Assertions |
| :--- | :--- | :--- | :--- |
| **UAT-ARB-01** | `D1` Northwind (zero-FK clone vs original DDL) | Mode-2 managed `agy` | Phase A -> `HOLD_CHECKPOINTED` (`0` receipts) -> reject with feedback -> re-draft -> edit+approve -> Phase-B digest (`>= 1` `server_verified` receipts) -> Step 5 -> Step 6 -> **Step-7 DuckDB `compile`/`migrate`/`SELECT COUNT(*) >= 1`**; FK F1 `>= 0.85`, `[Order Details]` composite PK, 9-row `Employees.ReportsTo` `hal_*`, `Categories`/`Regions` `AP-12`, `0` FIBO URIs. |
| **UAT-ARB-02** | `D2` Synthea (SQLite + Parquet W1 -> CSV W2) + OMOP CSV sidecar | Mode-2 managed `agy` | Cross-source containment, synthetic PII excluded from BKs & `0` leaks in `agy` prompts/logs, Wave-1 lock -> Wave-2 `GlossaryPatchProposal` (`v0002`, `parent_sha256`), human `RenameConcept`, `.opendv.zip` export/import -> `--action confirm` -> Wave-2 `agy` run. |
| **UAT-ARB-03** | `D3` College Scorecard `.xlsx` + optional MIMIC-IV Demo | Mode-2 managed `agy` | `_zip_xml_guard.py` + `sidecar_dict.py` on real multi-sheet `.xlsx` with cover/merged cells; opaque-header recall lift (`>= +15 pp` Top-1 / `>= +20 pp` Top-3 vs header-only baseline); composite `(icd_code, icd_version)` + `> 10k` `d_icd_diagnoses` logging `target_digests_tables_capped` / `sampled_mismatch`. |
| **UAT-ARB-04** | `D4` DuckDB TPC-DS `sf=0.01` (zero-FK Parquet/DuckDB export) | Mode-1 external `agy` | External `agy` reads `.agents/skills/opendv-grounding/SKILL.md` with internal `opendv` LLM keys unset; drives `model profile` -> `ontology spec` -> `glossary` -> `ground` -> `project` -> `model verify` -> Step-7 DuckDB; `0` bytes in `.opendv/`, composite Hubs (`store_sales`, `inventory`) & Links preserved, `CERTIFIED_FAST`. |
| **UAT-ARB-05** | `D5` AdventureWorks (`71` tables) + Chinook | Mode-2 managed `agy` + HTTP edge | `HttpOntologyGroundReq` returns `400` (`> 50` tables) while local CLI / Step-4 multi-cluster `agy` projects all 71 tables; validates schema-prefixed sidecar normalization, `SalesOrderDetail` `MAS`, nullable `SalesPersonID` FK, `BillOfMaterials` hierarchy, and `UNCERTIFIED_DRAFT` checkpoint resume. |
| **UAT-ARB-06** | `D6` `data/public_am/` + adversarial comments/sidecar | Mode-2 managed `agy` | `domain_mode="fibo"` and `--knowledge-source auto` hit FIBO fast-path (`cusip`, `isin`) without arbitrary bootstrap; `0` PII/canary/prompt-injection leaks across `agy` turns and SSE logs. |

21. **`tests/grounding/test_descriptions_and_sidecars.py`** (`Create`), **`tests/grounding/test_containment_v2_and_hierarchies.py`** (`Create`), **`tests/grounding/test_desc_cleaner_and_secondary_bm25.py`** (`Create`), **`tests/grounding/test_glossary_bootstrap_and_steward_gate.py`** (`Create`), **`tests/grounding/test_arbitrary_domain_benchmark_and_scale.py`** (`Create`), & **`tests/grounding/test_mode1_grounding_e2e_uat.py`** (`Create`)
    *   **Type / Scope**: Unit, Security, Multi-Key, Scale, Benchmark, Mode-1 & Synthetic Live Verification Suites.
    *   **Proposed Changes**:
        *   `test_descriptions_and_sidecars.py`: 4 connector extractors (`3`-query UC check), DuckDB single/composite FKs, schema/space/case sidecar normalization, UTF-16 XXE / `<dimension>` OOM rejection (`422` / `413`), entity-obfuscated PII (`REDACTED_PLACEHOLDER_LEAK`), multi-sidecar precedence, and `SidecarMatchReport.coverage_pct`.
        *   `test_containment_v2_and_hierarchies.py`: local-only `target_key_digests` (`pk_ord` ordering, UC skip & `> 10k` lookup cap -> `sampled_mismatch`), non-null/non-sentinel `overlap_ratio` on 85%-NULL FKs, composite FK (`arity 2..4`), 6-manager & 9-row self-referencing `hal_*`, small-lookup matching (`<= 25` rows), `CanonicalSentinel` + `int_seq_coincidence` suppression isolated to `ContainmentDiagnostics`.
        *   `test_desc_cleaner_and_secondary_bm25.py`: one-pass multi-word DF stoplist, HTTP-slice denominator consistency, positive `phi_lex` (`[+0.04, +0.24]`) under `hit_gate_cap`, fast-path/`skos:exactMatch` vetoes, and held-out FIBO exact invariance.
        *   `test_glossary_bootstrap_and_steward_gate.py`: `< 4,096`-byte `BootstrapDraftOutput` schema check + `max_validation_retries=2`, zero-LLM symbolic preview (`0` receipts), `HOLD_CHECKPOINTED` exit `5`, invalid YAML `400`/`422`, approve/edit/reject transitions, non-MCP `agy` Phase-B auto-staging + Post-Pin Projection Digest + PK/FK-first column selection, Wave-2 `GlossaryPatchProposal` + `RenameConcept` human commit, historical `.opendv.zip` receipts + `--action confirm` (`v{N+1:04d}`), multi-tenant `(tenant_id, order_id)` / `(tenant_id, customer_id)` composite projection, `scout_inspect_table_cluster`, and cached `ground_columns` (`<= 64 KiB`).
        *   `test_arbitrary_domain_benchmark_and_scale.py`: 4-domain accuracy gates, 250-table `< 5 s` / `< 512 MiB` RSS scale, `UNCERTIFIED_DRAFT` Phase A/B checkpoint resume, auto-pruned `<= 8 MiB` Wave-2 growth, `HttpOntologyGroundReq` `50/500` enforcement, and `@pytest.mark.live_provider` UAT executing `construct` + Step-6 `vault build` + Step-7 DuckDB SQL.
        *   `test_mode1_grounding_e2e_uat.py`: zero-API-key Mode-1 E2E pipeline with composite PK/FK + multi-shard `GlossaryBootstrapPacketBundle` + `RerankResultBundle` `signature_fanout` convergence to `CERTIFIED_FAST` (`0` bytes in `.opendv/`).

---

### Verification Plan

Run all gates from the active repository/worktree root:

1.  **Unit, Multi-Domain Benchmark, Multi-Key, Security & Local Scale Tests (Non-Live):**
    ```bash
    uv run pytest tests/grounding/ tests/sources/ tests/service/ -m "not live_provider" -o addopts="" -rs -q
    ```
    *Pass criterion:* `0` failed, `0` skipped; meets all CUJ 1–8 and NFR §4 quantitative thresholds (`<= 5%` surrogate FP, `>= 0.85` FK F1, self-hierarchy Precision `>= 0.90` / Recall `>= 0.80`, projection role accuracy `>= 0.88`, `Row 6` vs `Row 9`/`AP-12` accuracy `>= 0.95`, `>= +15 pp` Top-1 / `>= +20 pp` Top-3 opaque lift, `100%` glossary validity, `0` draft `server_verified` receipts, `0` seeded PII leaks, `< 5 s` / `< 512 MiB` 250-table RSS, and Mode-1 `CERTIFIED_FAST`).

2.  **FIBO Calibration & Noisy-Comment Non-Regression Gate:**
    ```bash
    uv run python scripts/calibrate_fibo_grounding.py --verify-heldout --verify-noisy-notes
    ```
    *Pass criterion:* Matches baseline held-out FIBO metrics (`top1_acc=0.9615`, `no_match_f1=0.875`, `abstain_ECE=0.0332`, `cusip_fast_path_ok=true`) and keeps the 30-row noisy-comment delta `<= 0.02` across `top1_acc`, `no_match_f1`, and `abstain_ECE`.

3.  **Architecture (`V2_LAYER_BANS`, `D16`, `T14`) & Docs Sync:**
    ```bash
    uv run pytest tests/architecture/ tests/docs/ -m "not live_provider" -o addopts="" -rs -q
    ```
    *Pass criterion:* `0` failed, `0` skipped across `test_import_contracts.py`, `test_module_token_budget.py`, `test_hardening_t14.py`, `test_mock_guards.py`, `test_ci_and_wheel_packaging.py`, `test_doc_code_snippets.py`, and `test_m5_phase1_to_4_doc_sync.py` (every `src/opendv/` and `web/src/` module `< 5,000` tokens, zero import-ban violations, and zero active-doc stale-token or broken-link failures).

4.  **Backend Static Analysis, Error Codes, Contracts & Read-Only CLI Reference Drift Check:**
    ```bash
    uv run ruff check src tests scripts
    uv run mypy src
    uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast
    uv run python -m opendv.cli.export_contracts --check
    uv run python -c "from opendv.cli.export_contracts import find_repo_root, generate_cli_reference_markdown; assert (find_repo_root() / 'docs/16-cli-reference.md').read_text(encoding='utf-8') == generate_cli_reference_markdown(), 'docs/16-cli-reference.md out of sync'"
    uv run pytest tests/ -m "not live_provider" -o addopts="" -rs -q
    ```
    *Pass criterion:* Every command exits `0` (`34` closed error codes, `64` exported CLI subcommands, `docs/16-cli-reference.md` matches live generation without mutating files, `0` non-live test failures).

5.  **Frontend Typecheck, Lint, Build & Tests (`web/src/api/types.generated.ts`):**
    ```bash
    bun run --cwd web typecheck
    bun run --cwd web lint
    bun run --cwd web build
    bun run --cwd web test
    ```
    *Pass criterion:* Exit `0` across TypeScript typecheck, lint, `Bun.build` static bundle, and `bun test tests` suite after regenerating TypeScript bindings.

6.  **Live Harness & Real-Data `agy` UAT (`-m live_provider`):**
    ```bash
    uv run opendv doctor
    uv run python tests/fixtures/arbitrary_real/fetch_real_datasets.py --mode auto
    uv run pytest tests/grounding/test_arbitrary_domain_benchmark_and_scale.py tests/grounding/test_arbitrary_domain_real_agy_uat.py -m live_provider -o addopts="" -rs -v
    ```
    *Pass criterion:* `agy` preflight succeeds and `UAT-ARB-01..06` plus synthetic live-provider UAT pass (`0` failed) across Mode-2 managed `agy` and Mode-1 external `agy`: `0` FIBO URI leaks across `D1`–`D5`, `0` PII/canary leaks, `0` receipts during `HOLD_CHECKPOINTED`, `>= 1` post-pin `server_verified` receipts on `agy`, zero-FK clone FK F1 `>= 0.85` (`D1`), opaque-header lift `>= +15 pp` Top-1 / `>= +20 pp` Top-3 (`D3`), Mode-1 `D4` `0` bytes in `.opendv/` + `CERTIFIED_FAST`, Step-6 `vault build` + Step-7 DuckDB `migrate` loading `>= 1` real rows (`D1` including quoted `[Order Details]`), and host `.opendv/` mtimes untouched.

--------------------------------------------------------------------------------

*Revised v3 with EGM (Critical-Path Hardening & Real-Data `agy` UAT)*
