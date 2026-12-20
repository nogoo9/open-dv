# Changelog

All notable **application and platform code changes** to `open-dv` (`src/opendv/`, `web/`, `schemas/v2/`, and runtime dependencies or packaging) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to Semantic Versioning / PEP-440 (`X.Y.Z` or prereleases `X.Y.ZaN`, `X.Y.ZbN`, `X.Y.ZrcN`).

> **Scope Note:** This changelog is strictly product-scoped (`src/opendv/`, `web/`, `schemas/v2/`, and runtime packaging). Website-only updates (`apps/opendv-website/`), test-suite refactors, documentation consolidation, and agent-rule updates are recorded separately in [`docs/ENGINEERING_CHANGELOG.md`](docs/ENGINEERING_CHANGELOG.md) and deploy continuously without a product bump or git tag.

## [Unreleased]

## [2.4.0] - 2026-12-20

### Added

- **Phase 1A — In-Place Merkle JCS Persistence & Bounded-RAM Streaming Archives (`df7a2548`):**
  - Replaced monolithic JSON blobs in `project.sqlite` with content-addressed `entity_blobs` and `entity_lookup` (`7` tables, `USER_VERSION = 1`), enabling `O(Δ)` multi-wave storage, canonical `dumps_jcs()` validation, and millisecond SQL `EXCEPT` wave diffs.
  - Added compact `ir_sha256` references inside `.runtime/runtime.sqlite` (`RUNTIME_USER_VERSION = 6`, `9` tables adding `shard_synthesis_cache`, `27` `RuntimeCoordinationStore` SPI methods) and `O(1)` `max_run_event_seq()` event-tail lookups.
  - Expanded `ArtifactKind` to `25` kinds (adding `core.conformance_snapshot` and `core.mounted_contract`) and added 2-pass `O(1)`-RAM streaming `.jsonl` `.opendv.zip` export/import (`<= 32 MiB` Python heap, `<= 64` shards, `1024 MiB` streamed ceiling, keeping `250 MiB` Office XML zip-bomb guards intact).
- **Phase 1B — 5,000-Table Single-Domain Scaling & Incremental Delta Waves (`cfcbeccb`):**
  - Added resumable metadata-first profiling (`--select-pattern`, `--exclude-pattern`, `--tables-manifest`, `ProvingRowStorePort`), indexed `capped_set` FK containment, and `O(V + E)` super-node / IDF clustering (`src/opendv/sources/_clustering_supernode.py`).
  - Added conditional 2-phase `Stage 3A -> Stage 3B` Steiner-sharded synthesis (`src/opendv/modeling/_stage3b_z3.py`), runner semaphores (`<= 12` SDK / `<= 3` CLI) with `HTTP 429` adaptive backoff, `ShardSynthesisCachePort` fault-isolated retries, prefix-cache prompt ordering, dirty-cone Wave-`N+1` overlays (`DeltaSynthesisPlan`, `--explain-scope`, `--full-rebuild`), and partitioned V7/V8 critics.
  - Added God-Hub-split micro-batched `:memory:` DuckDB Gate V6 (`<= 200` tables/batch, `1 GiB` limit, `src/opendv/storage/prover/_micro_batch.py`) with in-memory `SqlAstVerifier` caching, streaming sharded `dbt` emission, paginated `ColumnAccountabilityResp` (`PageMeta`), `max_inline_bytes` guards, and `:8420` Level-of-Detail (`<= 150`-node) canvas virtualization.
- **Phase 1C — Enterprise Conformance Federation & 11-Target Lowering (`7c0ea772`):**
  - Added conflict-free one-file-per-contract Git Enterprise Conformance Packs (`opendv registry {init,status,verify,list,publish,propose,snapshot,diff}`) with per-contract `contract_epoch`, embedded `GlossaryTermSpec` / `LockedHubGrainSpec`, and PII-free synthetic `WitnessVectorSpec` offline `Algorithm A.5` proving (`src/opendv/storage/prover/_witness_prover.py`).
  - Added copy-on-pin `mounted_contracts` (`opendv project mount {add,list,upgrade,diff}`), `DV-CONF-001..004` symbolic gates, `EXTERNAL_READ_ONLY` vs. `HUB_FEEDER` Hub DDL splitting, `TIER_3_LOCAL_SCOPED -> sal_*` crosswalk lowering, backward-compatible `vw_port_*` Logical Port views, and cost-fenced read-only Step-7 `verification/estate_verification_pack.sql` + `dbt` `verification/estate_schema_tests.yml` (`--include-estate-tests`, `--execute-estate-tests` locally on `duckdb_local`).
  - Expanded cross-surface parity to `119` CLI subcommands across `17` top-level entries, `125` OpenAPI operations, and `53` unique stdio MCP tools (adding `9` conformance tools) while keeping `ErrorCode` closed at `36` codes.
  - Added local `opendv project runs --project <id> [--step step4|step6]` run-history listing (`119`th CLI subcommand), optional `--title` on `opendv vault decisions revise` (`ModelingDecisionPatchReq.title`), and `show` documentation in `opendv ontology glossary --action`.
  - Added bundled public skill `opendv-conformance` (`8` wheel-bundled skills total) and updated `opendv-copilot`, `opendv-modeling`, and `open-dv-workflow` skills for `v2.4.0` scaling and federation commands.

### Changed (Pre-GA Breaking Local Workspace Upgrade)

- **In-Place Merkle `project.sqlite` Schema (`USER_VERSION = 1`):** Opening a legacy pre-`2.4.0` local development `project.sqlite` database missing `entity_blobs` fails closed with `INTERNAL_SERVER_ERROR` (`reason="legacy_sqlite_schema_reset_required"`); reset or re-import into a fresh workspace.

### Fixed

- **MCP `artifact_put` for `core.modeling_decision` (`25e9a8f8`):** Mapped `ArtifactKind.MODELING_DECISION` to `ProjectModelingDecision` in `src/opendv/cli/_mcp_surface_project.py` to prevent unhandled `KeyError` crashes under `--capability steward_full`.
- **Workbench Architecture Diagram & Active Docs (`25e9a8f8`):** Updated `web/src/components/GuideDiagrams.tsx` (`100 -> 118 cmds`, now `119 cmds`) and synchronized active design/component docs against live `2.4.0` behavior.
- **Billing Error Classification & Harness Auto-Pairing (`src/opendv/agents/`, `_harness_factory.py`):** Classified HTTP `402` / billing exhaustion cleanly (`is_billing_error`, `CLAUDE_CLI_BILLING_HINT`, transient probe status), prevented `auto` pairing from selecting non-`os_env` depleted keyring keys, buffered `TEXT_DELTA` output, and gated `raw_stdout` fallback when deltas exist.
- **Secondary Critic Circuit Breaker, Revert & Horizon Guards (`src/opendv/modeling/`, `_output_holds.py`):** Added `disabled_secondary_providers` circuit breaker with `STAGE_UPDATE` `FALLBACK` telemetry, preserved waivers and checked `matching_v8_verdict` before sealing reverts, short-circuited exact-SHA terminal `acc_reg` reviews, and added scoped `--action accept|revert` hold hints.
- **Profiler, Enum/PII Verification, Prover & `--json` CLI Fixes:** Tightened enum regexes and removed fabricated `DEFAULT` enum values, gated frequency fallbacks on `looks_like_enum` and Graph A `is_pii`, guarded `val is not None` in `_l1_alg_a2.py`, restricted ESAT micro-batch skips to strict `<` subsets, listed all deduped waiver IDs in scorecard reasons, stripped trailing `` .` `` in `_pii_spans.py`, reconciled orphaned `RUNNING` Step-6 checkpoints, and redirected third-party INFO logs off `stdout` under `--json`.
- **Web Workbench Polish (`web/src/`):** Clarified `domainMode` labels, paused/resuming narrator copy, singular `"1 field"` label, `SKILL.md` row overflow, `"Harness Budget Defaults"` heading, and `TargetDdlPanel` / `projectStore` / `runActions` wave-state handling.

## [2.3.0] - 2026-12-16

### Added

- **Vault Lock-In Constraints, 6-Pillar Model Quality Scoring & Bucket-A Patch Simulation (`#283`):**
  - Added Layer-1 contracts (`src/opendv/models/{vault_signals,sat_volatility,constraints,scoring}.py`) and Layer-2 deterministic engines (`src/opendv/constraints/` across 13 `CON-*` rules and `EVO-01..08`, and `src/opendv/scoring/` across 6 pillars with `(pillar, entity_name, defect_family)` deduplication, coverage-gated grades, Blocker score cap `<= 74.0`, and remediation clusters).
  - Added deterministic Bucket-A patch simulator (`src/opendv/modeling/patch_simulator.py`) and dual-mode Layer-4 `VaultAnalysisService` (`src/opendv/service/vault_analysis_svc.py`, `_app_service_analysis.py`).
  - Added REST routes `GET /api/v1/projects/{project_id}/vault/constraints` and `GET /api/v1/projects/{project_id}/vault/score`, dual-mode CLI groups `opendv constraints {spec, analyze}` and `opendv score {spec, evaluate, simulate}` (with `--min-score` / `--ignore-waivers`), stdio MCP `--profile analysis` (`constraints_analyze`, `score_evaluate`, `simulate_patch_plan`) + managed MCP tools (`vault_constraints`, `vault_score`, `vault_simulate`), plain-English Stage-3 UI Model Score / Pillar explainers, and bundled skills `opendv-constraints` and `opendv-scoring`.
- **Upgraded Gate `V8`, Horizon Ratification & Opt-In Pre-Seal Executive Brief (`#283`):**
  - Upgraded Gate `V8` (`@dv-horizon-critic`) with `GraphAOntology` descriptions, PII/injection-fenced citations (`</untrusted_document_evidence>` escaping + `REDACTED_LEAK_RE`), anchored `promoted_constraints` validation, `M-MAD` anonymization, and deterministic `steering_score_before` / `steering_score_after` telemetry.
  - Added project-scoped Horizon ratification (`POST /api/v1/projects/{project_id}/vault/horizon/ratify` with `409 WAVE_SEALED` / `PROJECT_JOB_ACTIVE` guards) and updated `opendv vault horizon` (`--run` optional, `--entity-names`, `--brk-code`) and `_vault_revisions.py::save_horizon_assumption_revision()`.
  - Added `dv-preseal-brief` agent pack (`src/opendv/agents/packs/dv-preseal-brief/SKILL.md`), `.runtime/runtime.sqlite` schema `v5` (`pre_seal_brief_cache` with `32`-row LRU eviction), `POST /api/v1/projects/{project_id}/vault/score/brief`, `opendv score brief` (`--project` / `--ir`), and `vault_brief` MCP tool (`agent_stage` / `steward_full`).
- **Proactive Multi-Stage Lock-In Defaults & Stage-2 External-Key Prompts (`#284`):**
  - Added `build_sal_esat_specs()` (`auto_sal_esat=True` default) in `src/opendv/verifier/_l1_alg_a1.py` and `apply_alg_a3_esat_and_mas()` (`_l1_rules_alg.py`) to auto-attach Zone-3 `esat_sal_*` provenance/effectivity Satellites on bare `SAME_AS` (`sal_*`) Links (`CON-LNK-004`).
  - Added opt-in `widen_unlocked_narrow_numerics()` (`widen_narrow_numerics=False` default, preserving locked Satellites, `MAS` CDKs, and `AI_PROVENANCE_SATELLITE`) paired with wide-numeric guidance (`CON-TYP-001`) in `dv2-modeling-guide.md` and `ship-vault/SKILL.md`.
  - Updated `ontology-first-mate/SKILL.md` and `table-cluster-scout/SKILL.md` to surface non-PK standard external identifiers (`LEI`, `ISIN`, `CUSIP`, `IBAN`, `SKU`, etc.) for steward confirmation via `Captain Hold` (`CON-HUB-002`).

### Removed (Breaking)

- **Legacy Vault Fragility Surface:** Removed `GET /api/v1/projects/{project_id}/vault/fragility`, `opendv vault fragility`, `OpenDVService.get_vault_fragility()`, `src/opendv/service/workflows/_visibility_fragility.py`, and Layer-1 DTOs `VaultFragilityResp`, `FragilityCategory`, and `ConstraintFragilityItem` in favor of `/vault/constraints`, `/vault/score`, `opendv constraints`, and `opendv score`.

## [2.2.0] - 2026-12-13

### Added

- **Stage 1 Empirical Dependency Discovery, Sidecar Parsers & Query-Log Mining (`#279`, Phase 3):**
  - Added `FastRFD` stripped-partition approximate functional/composite key discovery (`src/opendv/sources/fast_rfd.py`) and `AIND` sentinel-filtered & zero-lexical composite foreign-key containment (`src/opendv/sources/containment.py`, `src/opendv/sources/_containment_composite.py`, `src/opendv/sources/clustering.py`).
  - Added SAP DDIC (`DD02T`/`DD03L`/`DD04T`/`DD07T`/`DD08L`) catalog ingestion (`src/opendv/sources/_sap_ddic_parser.py`) and Oracle/Postgres/Snowflake/JSON/SQL-comment sidecar parsers (`src/opendv/sources/_sidecar_parsers.py`, `src/opendv/sources/sidecar_dict.py`).
  - Added `sqlglot` AST query-log equi-join mining (`src/opendv/storage/query_log_miner.py`, `src/opendv/service/workflows/_query_log_enrichment.py`) feeding empirical join hypotheses into Stage 2 grounding.
- **Stage 2 Pluggable Domain Packs, Multi-Standard Pack Compiler & Glossary Reasoning (`#279`, Phase 2):**
  - Extracted domain-specific role prefixes, UOMs, Tier-1 ID heuristics, and `29` deterministic validators into `6` pluggable `DomainPack`s (`common`, `finance`, `healthcare`, `manufacturing`, `telecom`, `erp_sap`) under `src/opendv/models/domain_packs.py`, `_domain_pack_builtins.py`, `_domain_pack_verticals.py`, and `_domain_validators.py`.
  - Added a unified multi-standard pack compiler (`scripts/vendor_pack.py` and `scripts/_pack_frontends/{_owl_rdfs,_skos,_linkml}.py`) and `5` wheel-bundled JCS reference ontology packs (`FIBO`, `FHIR R4 + OMOP CDM v5.4`, `ISA-95 + GS1 EPCIS`, `TM Forum SID`, `Schema.org B2B`) served by `src/opendv/grounding/providers/pack/` and `src/opendv/service/reference_pack_ops.py`.
  - Added `GlossaryKnowledgeSource` DAG hierarchy, domain/range, disjoint/inverse, and validator reasoning (`src/opendv/grounding/providers/glossary/_reasoning.py`) plus deterministic Check 6 relationship-containment contradiction detection (`src/opendv/service/workflows/_doc_contradictions_rel.py`).
- **Stage 2 Hybrid Recall, Split Conformal Prediction, Active Learning & `CQ2Onto` (`#279`, Phase 3):**
  - Added `HybridRecallIndex` combining character n-gram lexical matching (`src/opendv/grounding/kernel/char_ngram.py`) with `DenseEmbedderPort` embeddings, distribution-free Split Conformal Prediction (`src/opendv/grounding/kernel/_conformal.py`), and structural active-learning hold routing (`src/opendv/service/workflows/_active_learning.py`).
  - Added `CompetencyQuestionSpec` (`src/opendv/models/competency.py`) and deterministic `CQ2Onto` ontology coverage checking (`src/opendv/verifier/_cq_ontology_coverage.py`, `ONT-AP-006`).
- **Stage 3 Forward Ontology Alignment (`Gate V1b`), Hardened `V5` Evolution & `M-MAD` Critics (`#279`, Phase 1):**
  - Added forward ontology alignment `Gate V1b` (`src/opendv/verifier/_v1b_ontology_alignment.py`, `src/opendv/verifier/_v1b_tier_temporal.py`) checking `DV-STR-018..023`, including non-waivable `DV-STR-021` PII isolation (enforced under `gate="V1"`), Concept/Relationship coverage, key-authority tier fidelity, temporal role preservation, and `parent_concept_uri` hierarchy preservation.
  - Hardened `V5` wave evolution locks (`src/opendv/verifier/_v5_evolution.py`, `src/opendv/verifier/_v5_lock_specs.py`, `src/opendv/models/evolution_lock.py`) with ordered composite key tuples, explicit `bkcc_*` and `applied_dts_col` locks, and `Alg A.9a` lossless-widening `EVO-03` type checks (`src/opendv/models/_portable_type_parser.py`).
  - Upgraded `V7`/`V8` critics with `M-MAD` anti-sycophancy panels (`src/opendv/modeling/_mmad_critics.py`, `SemanticCriticSubscores`, deterministic floor gating), `V6b` waiver firewall (`src/opendv/modeling/_waiver_rubric.py`), `>80`-entity 1-hop Hub-cluster partitioning (`src/opendv/modeling/_critic_partitioner.py`), and optional `cross_provider_critics` anonymization (`src/opendv/modeling/prompts.py`).
- **Stage 3–4 Hardened `DuckDBProver`, Nested/BOM IR & Business Rule Satellites (`#279`, Phases 1–3):**
  - Hardened `:memory:` `DuckDBProver` (`src/opendv/storage/prover/duckdb_prover.py`) with `target_key_digests` salted `>5,000`-row RI verification (`_digest_ri_prover.py`, `src/opendv/models/key_digests.py`), retroactive bitemporal restatement probes (`_bitemporal_probes.py`, `DV-DYN-008`/`DV-DYN-015`), dirty-Bronze BK canonicalization (`_dirty_probes.py`), executable `CQ2SQL` competency verification (`_cq_sql_prover.py`), and metamorphic probes `MR-1..MR-3` (`_metamorphic_probes.py`).
  - Added nested/hierarchical Vault IR & 11-target SQL compilation (`StructType` across all 11 targets, declarative Zone-1 `LateralUnnestSpec` & `StructuredExtractSpec` via `src/opendv/storage/sql_compiler/_z1_extract_exprs.py`, `Link-PIT`s `pit_lnk_*`, and cycle-safe bounded recursive `hal_*` BOM Bridges via `_recursive_bridge_dml.py` and `verifier/_v1_bridge_rules.py`).
  - Added declarative Business Vault `BusinessRuleSatSpec` (`src/opendv/models/business_vault.py`, `src/opendv/models/_predicate_eval.py`, `src/opendv/storage/sql_compiler/_business_sat_compiler.py`) compiled across all 11 targets with AST zone-bypass enforcement (`EVAL-AST-01`, `src/opendv/storage/_ast_bv_and_zone_rules.py`).

### Changed

- **Ontology Grounding & Modeling Contracts (`schemas/v2/`):** Updated `schemas/v2/openapi.json`, `schemas/v2/vault-schema-ir-v2.schema.json`, `schemas/v2/baseline-digests.json`, and `web/src/api/types.generated.ts` to cover `DomainPack`s, reference packs, `CompetencyQuestionSpec`, `EvolutionLockSpec`, `KeyDigest`, Zone-1 `LateralUnnestSpec`/`StructuredExtractSpec`, `Link-PIT`s, recursive `hal_*` Bridges, and `BusinessRuleSatSpec`.
- **Stage 1–3 Grounding & Verifier Refactoring:** Replaced hardcoded finance role prefixes and validators in `src/opendv/grounding/structured/validators.py` and `src/opendv/grounding/providers/glossary/knowledge_source.py` with domain-pack-driven resolution and composite scoring; upgraded `src/opendv/grounding/unstructured/_anchors.py` and `src/opendv/sources/profiler.py` for non-ASCII/ERP identifiers (`src/opendv/models/_ident_split.py`) and paired-column detection (`src/opendv/grounding/structured/_paired_columns.py`).
- **Default `agy` Harness Model Tiers (`src/opendv/agents/ports.py`, `src/opendv/modeling/ports.py`, `src/opendv/agents/subprocess_runner.py`):** Updated default `agy` CLI model tiers to target `Gemini 4 Neon (High)` (`FRONTIER_CRITIC`), `Gemini 4 Carbon (Medium)` (`STANDARD_WORKER`), and `Gemini 4 Hydrogen (Low)` (`grounding-reranker`, `glossary-bootstrapper`, `document_scan`), and extended `_MODEL_ANON_RE` in `src/opendv/modeling/_mmad_critics.py` to scrub `Gemini 4` display model names.

### Fixed

- **DuckDB Pass-1 RI Masking & Composite MAS Hints (`src/opendv/storage/prover/`):** Eliminated Pass-1 hub seeding from edges that masked broken keyspaces during RI verification and surfaced composite `MultiActiveSat` `CDK` hints in `_dyn_sat_hints.py`.
- **FIBO & Glossary Knowledge Source Hygiene (`src/opendv/grounding/providers/`):** Deduplicated shared scoring/loading helpers across FIBO and vertical packs while preserving `8 MiB` glossary/pack size caps and `"draft_glossary"` quarantine invariants.
- **Live E2E Grounding, Verifier & Workbench Hardening (`src/opendv/grounding/`, `src/opendv/verifier/`, `src/opendv/modeling/`, `src/opendv/service/`, `web/`):** Eliminated alphabetical tie-break and zero-column anchor score inflation in `ColumnGroundingEngine`, harmonized Gate `V1b` (`DV-STR-018`/`019`) with associative composite-BK Links, Steward-excluded/severed bridges, and `Alg A.2` reference demotion (including dangling PIT/Bridge cleanup), guarded incomplete Horizon `V8` `BucketAOperatorCall` payloads under `v8_regression_ratchet`, normalized column-less Step-4 operations, added an ASCII/LRU fast path in `split_unicode_identifier()`, and refreshed Stage 4 project state on immediate Stage 3 completion in `CompileExportPage.tsx`.

## [2.1.2] - 2026-12-12

### Changed

- **Runtime Dependencies & OpenAPI Contracts (`pyproject.toml`, `web/package.json`, `schemas/v2/openapi.json`):** Upgraded Python runtime floors (`duckdb>=2.0.1`, `sqlglot>=30.38.0`, `pydantic>=2.14.4`, `pyyaml>=6.0.4`, `fastapi>=0.165.1`, `uvicorn>=0.55.0`, `python-multipart>=0.0.34`, `liteparse>=2.22.0,<2.23`, `httpx>=0.29.0`, `typer>=0.29.3`, plus optional `databricks-sql-connector>=4.10.0`, `anthropic>=2.17.0`, and `google-genai>=3.7.0`), upgraded Web Workbench dependencies (`@xyflow/react@^13.0.3`, `elkjs@^0.12.2`), and regenerated `schemas/v2/openapi.json` (`"format": "binary"` on multipart file upload fields) and `web/src/api/types.generated.ts`.

### Fixed

- **Extracted Evidence Detail Cache Race (`web/src/components/ExtractedEvidenceTree.tsx`):** Updated `detailCacheRef.current` synchronously before clearing `inflightRef` so rapid expand/collapse interactions do not trigger duplicate `getOntologyConceptDetail` requests.
- **Web Workbench Accessibility & Lint Compliance (`web/src/`):** Replaced non-semantic labeled containers with `<section>`, added explicit `role="note"` / `role="document"` and roving `tabIndex` on `role="treeitem"` rows, replaced array-index keys with deterministic content-occurrence keys, and simplified the nested attribute guard in `src/opendv/service/_mcp_concept_binding_guard.py`.

## [2.1.1] - 2026-12-12

### Fixed

- **Cold-Start Glossary Isolation (`src/opendv/grounding/providers/glossary/knowledge_source.py`, `src/opendv/service/workflows/_ontology_knowledge_ctx.py`):** Added `GlossaryKnowledgeSource.empty()` and updated `build_reference_knowledge_source()` so unpinned `"arbitrary"` and `"glossary"` projects start with a zero-term knowledge source instead of silently loading the bundled SaaS `example_glossary.yaml`.
- **Semantic Scan Query-Term Tokenization (`src/opendv/service/workflows/_semantic_scan_helpers.py`):** Tokenized multi-word anchor labels via `_extract_subtokens()` before invoking `expand_query_terms()`, eliminating single-character slicing during deterministic table decode.
- **Critic IR Visibility (`src/opendv/modeling/_prompt_helpers.py`):** Extended `_compact_ir()` to surface Hub `bkcc_*` and `survivorship_priority`, Link `participant_details`, `driving_hub`, `degenerate_keys`, and `attributes`, plus `reference_tables` and `pit_bridges` (with `hops`) to Gates `V7` and `V8`.
- **Sharded Merge & Frozen Shared-Hub Integrity (`src/opendv/verifier/_l1_shard_triage.py`, `src/opendv/modeling/_sharding_helpers.py`, `src/opendv/modeling/_sharding.py`):** Preserved per-table composite business-key `pk_ord` order in `merge_draft_shards()`, replaced tied `_SAT_KIND_PRIORITY` ranks with a strict total order, computed and passed `boundary_neighbors_by_shard` for cross-shard halo filtering, and wired `validate_frozen_shared_hub_keys()` via `enforce_frozen_shared_hub_keys()`.
- **Post-Steer Gate `V7` Ratchet (`src/opendv/modeling/horizon.py`, `src/opendv/modeling/_horizon_helpers.py`, `src/opendv/modeling/engine.py`, `src/opendv/modeling/review.py`):** Re-runs Gate `V7` (`evaluate_v7_and_v6b()`) after `Bucket A` structural rewrites pass deterministic `V1–V6b` checks, tripping the `hq-v8-regression` ratchet on `V7` score drops below `v7_floor` and propagating updated `v7_verdict` results back to `DVModelingResult`.

## [2.1.0] - 2026-12-11

> Consolidates and supersedes prereleases `2.1.0rc1` and `2.1.0rc2`.

### Added

- **Generalized Cross-Domain Unstructured Document Enrichment (`#269`, `src/opendv/grounding/unstructured/`, `src/opendv/service/workflows/_doc_enrichment.py`):** Adds a knowledge-first `"document_scan"` Stage-2 phase (`0` LLM calls when no docs are attached) with a Precedence Ladder, heading-less topical sliding windows, soft table-to-document pooling with shared `cross_cutting_blocks`, Data-First 4-Gate Enforcement (`ONT-AP-001..003` Stage-2 synchronous staging with `--ontology-waivers` + Gate-`V6b` `ONT-AP-001..005`), bounded `browse_documents` MCP (`<= 4` calls) and Mode-1 `opendv ontology docs {sections,search,read}` browsing, atomic non-MCP `agy` `post_pin_digest` gating, and deterministic Checks 1–5 prose-vs.-schema contradiction staging (`PROSE_SCHEMA_CONTRADICTION` + hard-blocked `PII_DISMISSAL`).
- **Structured-Anchored Retrieval & Provenance Enrichment (`ConceptAttribute`, `OntologyRelationship`, `OntologyEnumeration`):** Anchors PDF, `.docx`, and Markdown retrieval via `ClusterAnchorInventory` queries (cryptic DDL stem expansion, safe non-PII enum literals, sidecar/catalog comments, explicit blind spots, and cross-cluster stubs) over a cached `DocumentBlockIndex` of `ParsedDocumentIR` blocks (`<= 48 KiB`), extends `36`-op `OntologyDelta` provenance (`description`, `synonyms`, `source_citations`), and exposes `--enrichment-deltas`, `--doc`, `--approved-scan-pages`, `--query-terms`, and `--steward-control structural|all|off` plus `_compact_ont()` (`src/opendv/modeling/_prompt_helpers.py`) Stage-3 handoffs.
- **Unified Layer-2 Gate `V4` & Privacy Hardening (`src/opendv/verifier/_citation_verify.py`):** Unifies span resolution, PDF newline/hyphen snap-back, `approved_scan_pages` OCR gating, ISO-13616 / ISO-7064 Mod-97 IBAN validation (`is_valid_iban()`), email/chat speaker-attribution splitting, `find_pii_spans()` / `<MASKED_PII>` overlap rejection, Wave `N+1` `EvolutionLockSpec` advisories, and hard-blocked agent `is_pii=False` downgrades.
- **Stage 1 Multi-File Upload Queue, Local OCR & Catalog:** Bounded `Stage1JobManager` concurrent ingestion queue with store-owned SSE (`/stage1/jobs/events`), eager local Tesseract OCR (`OcrPageReceipt`, `auto_approve_ocr`), server-paginated `/evidence/catalog` powering `Sources` and `Catalog`, and bidirectional Stage 1 vs. Stage 2/3 `409 PROJECT_JOB_ACTIVE` mutual exclusion.
- **Stage 2 Business Concepts Governance, Glossary Editor & `TermHint` Tooltips:** Lazy-loaded CodeMirror 6 YAML editor paired with a live CST-parsed `GlossaryVisualView`, `100%` column accountability commit gate (`ONT_EVO_CONTRACT_VIOLATION`), `StagedCandidateSpec` confirmation, `TermHint` plain-English UI tooltips, and the offline **Ontology Lifecycle Glossary** tab (`/guide?tab=glossary` compiling `glossary.json`).
- **Stage 3 Live Modeling Visibility, Generalized Interrupts & Decisions:** Bounded `ModelingProgressPayload` telemetry and `LiveModelingProgressPanel`, read-only `Z0–Z4` run preview (`/runs/{rid}/preview`, `RUNTIME_USER_VERSION = 4`), unified `@ship-vault` + `V7` `HIGH_LOCK_IN` `ClarificationQuestion` interrupts (`max_interrupt_rounds` `0..4`), persisted `ArtifactKind.MODELING_DECISION` (`Decisions` tab, Stage 4 rebuild cue, sealed-wave `ACTIVE` pinning), and deterministic `V1–V6` vs. `V6b` gate attribution.
- **Bundled Data Vault 2.0 Agent Skills & CLI/MCP Surface:** Vendor-neutral DV 2.0 skills packaged into the wheel (`opendv/skills/`), CLI (`opendv skills list|export`, `opendv model spec --part skill [--topic]`, `100` leaf subcommands across `14` top-level entries), read-only MCP resources (`opendv://skills/...`), `RemediationHint.skill_ref`, and bounded Mode-2 repair-turn guidance.
- **PyPI Packaging (`open-dv-py`) & Offline Portability:** Renamed PyPI distribution to `open-dv-py` (retaining `opendv` module/CLI), bundled prebuilt Web Workbench static assets and SHA-256 verified `tiktoken` `cl100k_base` BPE vocabulary, and configured PyPI OIDC Trusted Publishing in `.github/workflows/workflow.yml`.

### Fixed

- **Stage 2 Discovery-to-Commit Column Bindings (`#267`):** Format-agnostic `AP-12` enumeration guard with `ONT-AP-002` parity, deterministic BK hold re-entry and `AddConcept` binding backfill, compiled-draft `POST /ontology/accountability` preview parity, and tabular manual bind + `user_excluded` controls.
- **Stage 3 DV 2.0 Verifier & DuckDB Prover Parity (`#265`):** Resolved 9 DV 2.0 parity gaps across `hint_survey` `P4` ranking, `DV-DYN-004` CDC remediation, `DV-DYN-006`/`007` completeness & Pass-2 RI superseding, `Alg A.4` `>= 5`-Hub mega-link splits, `DV-AP-012` `MAS` exclusion, composite `driving_keys` `ESAT_INTERVALS`, `estimate_sat_write_amplification()`, `locks`/`physical_aliases` forwarding, and skill `antipattern-catalog.md` parity.
- **Script Deletion, Citation Safety & SSE Telemetry:** Hardened Windows read-only safe removal (`_rmtree_win_safe`), CodeQL cleanup guards, null-safe optional attribute description checks during citation verification, SSE reload hydration, post-hold/horizon/hint SSE reconnect, and sharded turn accounting.

## [2.0.0] - 2026-12-06

### Added

- Clean-sheet 5-layer DAG architecture in `src/opendv/` (`models`, `project`, `grounding`, `parsing`, `sources`, `verifier`, `storage`, `modeling`, `agents`, `service`, `api`, `cli`) backed by architectural boundary and `< 5,000`-token module checks.
- Layer-2 `opendv.project` state engine (`SqliteProjectStore` in `.opendv/projects/<id>/project.sqlite`, `SqliteRuntimeStore` in `.runtime/runtime.sqlite`), wave sealing, and portable `.opendv.zip` v2 bundles (`core_project_state` default).
- Two-module ontology grounding engine (`src/opendv/grounding/`) with bundled FIBO Pack v2 (`2,240` classes, `767` properties, `942` individuals across `9` modules), `GlossaryKnowledgeSource`, Module 1B unstructured grounding, cold-start arbitrary-domain glossary bootstrap, and composite PK/FK containment discovery.
- Stage-1 local unstructured parsing engine (`src/opendv/parsing/`) supporting `.pdf`, `.docx`, `.md`, and `.txt` via `liteparse`, `python-docx`, and Pillow/OCR redaction with span-grounded citations.
- Data Vault 2.0 Modeling Engine (`src/opendv/modeling/`) and symbolic verifier (`src/opendv/verifier/`): Mode-1 stateless verification and Mode-2 bounded 3-Loop CEGAR (`L1`, `V1`–`V6`, `V6b` anti-patterns `DV-AP-001..012`, `V7` advisory critic, `V8` Horizon Critic `BRK-01..08`), proved against an in-memory DuckDB sandbox (`src/opendv/storage/prover/`).
- `11` deterministic Stage-4 SQL and project emitters (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`).
- Unified `opendv` CLI (`84` subcommands across `13` groups), FastAPI REST + W3C SSE API (`:8420`), unified stdio MCP server (`opendv mcp serve`), and exported contracts under `schemas/v2/` (`cli-spec.json`, `error-codes.json`, `openapi.json`, `baseline-digests.json`).
- React 19 4-Stage Web Workbench (`web/`): Projects Landing, Day-2 Project Hub, Stages 1–4 (`Setup`, `Concepts`, `Vault`, `Export`) with `Guided ⇄ Observatory`, `Budget Meter`, `Run Explorer`, built-in `/guide`, and Models/Secrets settings (including Bedrock environment support).
- Static documentation and engineering blog microsite (`apps/opendv-website/`) deployed via `.github/workflows/pages.yml`.

### Security & Governance

- Fail-closed loopback binding guard on `opendv serve` (exit code `40` unless `--allow-remote-unauthenticated`), OS keyring secret storage (`KeyringSecretStore`), Win32 binary-SID / POSIX `0600`/`0700` ACLs, `.opendv.zip` anti-zip-slip and anti-zip-bomb guards, SSRF/path-escape guards, and CodeQL custom path-guard extension pack.
- Pre-LLM PII taint suppression (`pii_core.sanitize_untrusted_text()`, `ColumnShapeStats.pii_suppressed`, `sat_*_pii` isolation) and `"draft_glossary"` quarantine until human confirmation.
