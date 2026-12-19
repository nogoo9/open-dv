# Open-DV Ontology Grounding Contributor Guide (`src/opendv/grounding/`)

> **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture Designs:** [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) · [`arbitrary-domain-grounding-and-glossary-bootstrap.md`](../../designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · [`structured-anchored-unstructured-enrichment.md`](../../designs/structured-anchored-unstructured-enrichment.md) · [`generalize-unstructured-document-enrichment.md`](../../designs/generalize-unstructured-document-enrichment.md) · **Mode-1 Skill:** [`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md) · **Repo Constitution:** [`AGENTS.md`](../../../AGENTS.md)

This guide is for contributors modifying or extending **`src/opendv/grounding/`** (Layer 2a) and its integration points across Layer 1 (`models`), Layer 2b (`sources`), Layer 3 (`agents`, `modeling`), Layer 4 (`service`), Layer 5 (`api`, `cli`), and build-time `scripts/`.

## Table of Contents

1. [Architecture Position & Layer-2a Import Contract](#1-architecture-position--layer-2a-import-contract)
2. [Module-by-Module Map](#2-module-by-module-map)
3. [Key Design Principles & Non-Negotiable Invariants](#3-key-design-principles--non-negotiable-invariants)
4. [Common Extension Recipes](#4-common-extension-recipes)
5. [Local Verification & PR Checklist](#5-local-verification--pr-checklist)

---

## 1. Architecture Position & Layer-2a Import Contract

`open-dv` enforces an acyclic **5-layer package DAG** checked statically via AST scans in [`tests/architecture/test_import_contracts.py`](../../../tests/architecture/test_import_contracts.py):

```text
Layer 5: cli / api          (Typer CLI, FastAPI server; NEVER imports grounding directly)
   │
Layer 4: service            (Phase A/B Bootstrap & Gate, Orchestrator, MCP tools, Composite Projection, ontology_stateless, FiboPackOps)
   │
Layer 3: agents | modeling  (Siblings; NEVER import grounding directly — modeling consumes composite OntologyRelationship via Layer 4)
   │
Layer 2b: sources           (Calls grounding.kernel.pii_core, grounding.structured.{validators, profiler} & grounding_adapter)
   │
Layer 2a: grounding         <── THIS COMPONENT: synchronous core + pii_core + DF cleaning/secondary BM25 + KnowledgeSource SPI
   │
Layer 1: models             (StrictModel DTOs: grounding, grounding_ext, grounding_packets, grounding_spi, events, wire_dtos_*)
```

### Exact Import Rules (`V2_LAYER_BANS` & `PER_FILE_IMPORT_EXCEPTIONS`)

- **Allowed internal imports inside `src/opendv/grounding/`:** Python stdlib and `opendv.models.*` (Layer 1) only (plus `yaml` solely inside [`src/opendv/grounding/providers/glossary/loader.py`](../../../src/opendv/grounding/providers/glossary/loader.py) via `PER_FILE_IMPORT_EXCEPTIONS`).
- **Banned imports across `src/opendv/grounding/`:**
  `opendv.project`, `opendv.parsing`, `opendv.constraints`, `opendv.scoring`, `opendv.sources`, `opendv.verifier`, `opendv.storage`, `opendv.agents`, `opendv.modeling`, `opendv.service`, `opendv.api`, `opendv.cli`, `duckdb`, `sqlglot`, `sqlite3`, `pyarrow`, `openpyxl`, `liteparse`, `pypdf`, `pypdfium2`, `docx`, `pytesseract`, `PIL`, `databricks`, `urllib`, `http`, `socket`, `subprocess`, `httpx`, `requests`, `aiohttp`, `anthropic`, `google`, `fastapi`, `starlette`, `typer`, `mcp`, `rdflib`, `yaml` (except `glossary/loader.py`), `opendv_*`.
- **Subpackage layering inside `grounding/`:**
  - `grounding/kernel/` bans `opendv.project`, `opendv.grounding.unstructured`, `opendv.grounding.providers`, and `opendv.grounding.structured`.
  - `grounding/unstructured/` imports only stdlib, `opendv.models.*`, and `opendv.grounding.{spi, kernel}` (banning `opendv.parsing`, `opendv.sources`, `opendv.grounding.structured`, and `opendv.grounding.providers`).
  - `grounding/structured/` bans `opendv.project`, `opendv.grounding.unstructured`, and `opendv.grounding.providers` (consuming backends strictly through `KnowledgeSource` in `spi.py`; `_desc_cleaner.py` and `_desc_recall.py` stay inside `structured/`).
- **Layer-2a vs. Layer-2b split:**
  - `grounding/kernel/pii_core.py` owns unified PII/untrusted-text sanitization (`sanitize_untrusted_text`), imported cleanly by Layer-2b `sources/descriptions.py` and `sources/sidecar_dict.py`.
  - `sources/` owns archive hardening (`_zip_xml_guard.py`), raw DB/sidecar extraction, and pure in-memory containment (`containment.py`); `grounding/providers/glossary/loader.py` enforces `MAX_GLOSSARY_BYTES = 8 * 1024 * 1024` (`8 MiB` local) and re-exports hoisted Layer-1 models from `models/grounding_ext.py`.
- **Reverse bans (`opendv.grounding` forbidden):**
  `models`, `parsing`, `project`, `constraints`, `scoring`, `verifier`, `storage`, `agents`, `modeling`, `api`, and `cli` all ban `opendv.grounding`. Only Layer 2b (`sources`), Layer 4 (`service`), and `tests/` may import `opendv.grounding`.
- **Zero runtime `rdflib` (`scripts/` only):** `rdflib` is banned across the entire `src/opendv/` tree and confined exclusively to build-time compilation in [`scripts/vendor_fibo.py`](../../../scripts/vendor_fibo.py) and its helpers.

### SPI Decoupling via `spi.py`

All domain backends (FIBO Pack v2, vertical `ReferencePackKnowledgeSource` packs, YAML glossaries, and wave-to-wave project overlays) implement the synchronous `KnowledgeSource` Protocol in [`src/opendv/grounding/spi.py`](../../../src/opendv/grounding/spi.py) (`metadata`, `calibration_params`, `expand_query_terms`, `recall_by_text`, `match_values_or_mentions`, `get_item`, `get_ancestors`, `evaluate_structured_candidates`, `score`), while optional dense vector retrieval uses `DenseEmbedderPort`. Keeping `CalibrationParams` and SPI DTOs in [`src/opendv/models/grounding_spi.py`](../../../src/opendv/models/grounding_spi.py) guarantees zero circular imports between `kernel/` and `providers/`.

---

## 2. Module-by-Module Map

### Inside `src/opendv/grounding/`

Every `.py` module below stays strictly under `5,000` `cl100k_base` tokens (`D16`):

| Module / Asset | Primary Responsibility | Key Entry Points & Symbols |
| :--- | :--- | :--- |
| [`__init__.py`](../../../src/opendv/grounding/__init__.py) | Public SPI re-export | Re-exports `KnowledgeSource` |
| [`spi.py`](../../../src/opendv/grounding/spi.py) | Synchronous Module-2 Protocol | `KnowledgeSource` |
| [`kernel/__init__.py`](../../../src/opendv/grounding/kernel/__init__.py) | Kernel public surface | Re-exports lexical, calibration, PII, ISO codes, and overlay primitives |
| [`kernel/lexical.py`](../../../src/opendv/grounding/kernel/lexical.py) | Posting-list `Decimal(28)` deterministic BM25 index | `LexicalIndex` (inverted posting lists), `LexicalMatcherConfig`, `STOPWORDS` |
| [`kernel/_lexical_config.py`](../../../src/opendv/grounding/kernel/_lexical_config.py) | `D16`-split lexical config & tokenizer helpers | `LexicalWeightsConfig`, `load_lexical_matcher_config` |
| [`kernel/char_ngram.py`](../../../src/opendv/grounding/kernel/char_ngram.py) | Subword char 3/4-gram RRF & dense hybrid recall | `CharNgramIndex`, `DenseRecallIndex`, `HybridRecallIndex`, `SUBWORD_SCORE_CAP` |
| [`kernel/_conformal.py`](../../../src/opendv/grounding/kernel/_conformal.py) | Distribution-free split conformal prediction & Path-A floor | `ConformalPredictionSet`, `PATH_A_RECEIPT_FLOOR` (`0.65`), `compute_nonconformity_score`, `compute_split_conformal_quantile` |
| [`kernel/calibration.py`](../../../src/opendv/grounding/kernel/calibration.py) | Modality-aware log-odds fusion & Logit-Normal CIs | `CandidateChannelInputs`, `ColumnCalibrationContext`, `CalibrationOutcome`, `select_and_calibrate`, `check_fast_path_eligible`, `determine_suggested_predicate` (`desc_only_rescue` vetoes) |
| [`kernel/_calibration_helpers.py`](../../../src/opendv/grounding/kernel/_calibration_helpers.py) | `D16`-split calibration math & channel log-odds helpers | `compute_phi_*`, `compute_sigma_*`, `compute_logit_normal_ci` |
| [`kernel/pii_core.py`](../../../src/opendv/grounding/kernel/pii_core.py) | Unified PII/untrusted text sanitization & span stripping | `sanitize_untrusted_text`, `sanitize_untrusted_text_with_count`, `REDACTED_LEAK_RE`, `strip_pii_spans`, `has_redacted_placeholder`, `ensure_no_redacted_placeholder` |
| [`kernel/_project_source.py`](../../../src/opendv/grounding/kernel/_project_source.py) | Wave-1/committed `GraphAOntology` & memory indexer | `ProjectGraphASource`, `dedupe_str_list` |
| [`kernel/composite.py`](../../../src/opendv/grounding/kernel/composite.py) | Ordered multi-provider composition (`Glossary` + `FIBO`) | `CompositeKnowledgeSource`, `resolve_entry_source` |
| [`kernel/overlay.py`](../../../src/opendv/grounding/kernel/overlay.py) | Wave-2+ `OverlayKnowledgeSource` composition (`in_run_ontology` & quarantine) | `OverlayKnowledgeSource` (quarantines `"draft_glossary"`), re-exports `ProjectGraphASource` |
| [`kernel/iso_codes.json`](../../../src/opendv/grounding/kernel/iso_codes.json) | Bundled ISO 4217 / ISO 3166-1 reference table (wheel asset) | Loaded via `load_iso_codes` / `IsoCodesTable` in `kernel/__init__.py` |
| [`unstructured/extract.py`](../../../src/opendv/grounding/unstructured/extract.py) | PII-safe unstructured mention/table extractor (`Gate V4` citations) | `extract_document_candidates`, `ExtractedMention`, `ExtractedTable` |
| [`unstructured/engine.py`](../../../src/opendv/grounding/unstructured/engine.py) | Synchronous Module-1B unstructured grounding engine (`DocumentCalibrationParams`) | `UnstructuredGroundingEngine` |
| [`unstructured/_anchors.py`](../../../src/opendv/grounding/unstructured/_anchors.py) | 4-signal structured anchor query & blind-spot synthesis | `AnchorQueryBundle`, `build_cluster_anchor_queries`, `split_identifier_tokens`, `DDL_STOPWORDS` |
| [`unstructured/_retriever.py`](../../../src/opendv/grounding/unstructured/_retriever.py) | Single-pass 3-channel intact `DocumentBlock` index (`REQ-35`) & PII egress filter | `DocumentBlockIndex`, `retrieve_for_cluster` |
| [`unstructured/_browse.py`](../../../src/opendv/grounding/unstructured/_browse.py) | PII-safe Mode-1/Mode-2 section browsing & block search (`BlockScorerFn`) | `list_index_sections`, `search_index_blocks`, `read_index_section`, `browse_document_index` |
| [`structured/__init__.py`](../../../src/opendv/grounding/structured/__init__.py) | Structured engine & profiler exports | Re-exports `ColumnGroundingEngine`, `SymbolicGroundingDraft`, `compute_column_shape_stats`, validators |
| [`structured/validators.py`](../../../src/opendv/grounding/structured/validators.py) | Domain-neutral structural & checksum validators | `PATTERN_VALIDATORS`, `STRUCTURAL_PATTERN_KEYS`, `compute_structural_patterns`, `is_valid_{lei,isin,cusip,sedol,iban,aba_routing,swift_bic,figi,iso_4217_ccy,iso_3166_country,uuid_v4,iso_date,iso_timestamp}` |
| [`structured/profiler.py`](../../../src/opendv/grounding/structured/profiler.py) | Pre-masking column shape statistics | `compute_column_shape_stats` |
| [`structured/steward_context.py`](../../../src/opendv/grounding/structured/steward_context.py) | Steward context, pre-screen, paired cols & untrusted desc prep | `StewardTableContext`, `check_etl_prescreen`, `detect_paired_columns`, `profile_column_evidence` (`RerankColumnPacket.untrusted_description` lives in `models/grounding_spi.py`) |
| [`structured/_candidate_inputs.py`](../../../src/opendv/grounding/structured/_candidate_inputs.py) | `D16`-split channel input assembly & FK role prefixes | `FOREIGN_ROLE_PREFIXES`, `build_candidate_channel_inputs` |
| [`structured/_stage1_recall.py`](../../../src/opendv/grounding/structured/_stage1_recall.py) | `D16`-split Stage-1 recall & containment FK resolution | `TableStage1State`, `is_fk_column`, `merge_recall_hits`, `resolve_fk_targets`, `prepare_table_stage1`, `recall_column_stage1` |
| [`structured/_desc_cleaner.py`](../../../src/opendv/grounding/structured/_desc_cleaner.py) | One-pass multi-word DF boilerplate stoplist & cleaner | `CleanedDescriptionResult`, `sanitize_description`, `compute_boilerplate_stoplist`, `compute_boilerplate_stoplist_from_bundles`, `strip_boilerplate_spans`, `clean_request_descriptions` |
| [`structured/_desc_recall.py`](../../../src/opendv/grounding/structured/_desc_recall.py) | Opacity-gated secondary BM25 (`[0.52, 0.62]`) | `DescriptionRecallMatch`, `should_run_description_recall`, `build_description_query`, `scale_description_score`, `recall_by_description` |
| [`structured/engine.py`](../../../src/opendv/grounding/structured/engine.py) | Synchronous 3-stage Column Grounding Engine | `ColumnGroundingEngine`, `SymbolicGroundingDraft`, `ColumnSymbolicDraft`, `TableSymbolicDraft` |
| [`providers/fibo/__init__.py`](../../../src/opendv/grounding/providers/fibo/__init__.py) | FIBO provider public exports | Re-exports `FiboKnowledgeSource`, `FiboReferenceOntologyLoader`, `FiboPackQueryAdapter`, `SubclassClosureResolver`, constants |
| [`providers/fibo/loader.py`](../../../src/opendv/grounding/providers/fibo/loader.py) | Pure-JSON Pack v2 (`2.0.0`) loader & `fibo-qa` adapter | `FiboReferenceOntologyLoader`, `FiboPackQueryAdapter` (`.pack_sha256`), `get_bundled_fibo_pack_sha256`, `FIBO_V2_MODULES`, `MAX_*` caps |
| [`providers/fibo/closure.py`](../../../src/opendv/grounding/providers/fibo/closure.py) | Taxonomic closure & derived Pack v2 index builder | `PackDerivedIndexes`, `SubclassClosureResolver`, `build_pack_v2_derived_indexes`, `minimal_taxonomic_leaves` |
| [`providers/fibo/closure_rules.py`](../../../src/opendv/grounding/providers/fibo/closure_rules.py) | Archetype priority rules, 17-ancestor PII map & schema checks | `FIBO_ID_SPECS`, `FIBO_PII_MAP`, `CMNS_RANGE_ARCHETYPES`, `validate_pack_v2_data`, `verify_pack_against_baselines` |
| [`providers/fibo/acronyms.py`](../../../src/opendv/grounding/providers/fibo/acronyms.py) | Context-guarded financial acronyms & range scoring | `FINANCIAL_ACRONYMS`, `should_expand_sec`, `expand_financial_tokens`, `score_candidate_shape_range`, `check_arch_type_veto` |
| [`providers/fibo/knowledge_source.py`](../../../src/opendv/grounding/providers/fibo/knowledge_source.py) | FIBO `KnowledgeSource` backend implementation | `FiboKnowledgeSource` |
| [`providers/fibo/fibo-core-pack.json`](../../../src/opendv/grounding/providers/fibo/fibo-core-pack.json) | Bundled FIBO Pack v2 (`master_2026Q3`, wheel asset) | `2,240` classes, `767` properties, `942` individuals |
| [`providers/fibo/fibo_calibration.json`](../../../src/opendv/grounding/providers/fibo/fibo_calibration.json) | Calibrated Logit-Normal parameters & held-out report (wheel asset) | Loaded by `FiboKnowledgeSource.calibration_params` |
| [`providers/glossary/loader.py`](../../../src/opendv/grounding/providers/glossary/loader.py) | Alias-free YAML loader (`8 MiB` local) & reference validator | `MAX_GLOSSARY_BYTES` (`8 MiB`), `_reject_yaml_anchors_and_aliases`, `LoadedGlossary`, `load_glossary`, `validate_safe_regex`, `validate_glossary_references`, re-exports `GlossaryDocument` / `GlossaryTermSpec` |
| [`providers/glossary/knowledge_source.py`](../../../src/opendv/grounding/providers/glossary/knowledge_source.py) | Domain-neutral glossary `KnowledgeSource` backend | `GlossaryKnowledgeSource` (`approval_state`, `.pack_sha256`, `HybridRecallIndex` integration) |
| [`providers/glossary/_reasoning.py`](../../../src/opendv/grounding/providers/glossary/_reasoning.py) | `D16`-split DAG, table-context, disjointness & validator reasoning | `GlossaryReasoningIndex`, `KIND_MAP` (`10` kinds), `build_glossary_reasoning_index`, `evaluate_glossary_candidates`, `match_glossary_values` |
| [`providers/glossary/_ref_resolution.py`](../../../src/opendv/grounding/providers/glossary/_ref_resolution.py) | `D16`-split URI & glossary calibration parameter helpers | `resolve_glossary_ref`, `term_uri`, `build_glossary_calibration_params` |
| [`providers/glossary/example_glossary.yaml`](../../../src/opendv/grounding/providers/glossary/example_glossary.yaml) | Reference SaaS glossary fixture (wheel asset) | `customer`, `subscription_plan`, `billing_invoice`, identifiers, codes, relationship |
| [`providers/pack/__init__.py`](../../../src/opendv/grounding/providers/pack/__init__.py) | Generalized vertical Pack v2 exports | Re-exports `ReferencePackKnowledgeSource`, `ReferencePackLoader`, `BUNDLED_REFERENCE_PACK_IDS` |
| [`providers/pack/loader.py`](../../../src/opendv/grounding/providers/pack/loader.py) | Generic Pack v2 JSON loader & bundled pack registry | `ReferencePackLoader`, `BUNDLED_REFERENCE_PACK_FILES`, `BUNDLED_REFERENCE_PACK_IDS`, `resolve_bundled_pack_path` |
| [`providers/pack/_scoring.py`](../../../src/opendv/grounding/providers/pack/_scoring.py) | `D16`-split vertical pattern specs, PII map & scoring | `PACK_ID_SPECS`, `PACK_PII_MAP`, `VERTICAL_PACK_ACRONYMS`, `evaluate_pack_candidates`, `match_pack_values` |
| [`providers/pack/knowledge_source.py`](../../../src/opendv/grounding/providers/pack/knowledge_source.py) | Generalized `KnowledgeSource` + SHA-cached bundle index | `ReferencePackKnowledgeSource`, `_PACK_BUNDLE_CACHE` |
| [`providers/pack/packs/`](../../../src/opendv/grounding/providers/pack/packs) | `4` bundled vertical JCS JSON packs (wheel assets) | `fhir-omop-core-pack.json`, `isa95-gs1-core-pack.json`, `tmf-sid-core-pack.json`, `schemaorg-b2b-pack.json` |

### Related Cross-Layer Touchpoints

| Layer | File(s) | Role Relative to `opendv.grounding` |
| :--- | :--- | :--- |
| **Layer 1 (`models`)** | `grounding.py`, `grounding_ext.py`, `grounding_packets.py`, `grounding_spi.py`, `domain_packs.py`, `_domain_pack_builtins.py`, `_domain_pack_verticals.py`, `_domain_validators.py`, `_domain_iso_codes.py`, `competency.py`, `enrichment.py`, `_pii_spans.py`, `events.py`, `sources.py`, `ontology.py`, `ontology_deltas.py`, `project.py`, `project_spi.py`, `modeling_preferences.py`, `wire_dtos_discovery.py`, `wire_dtos_vault.py`, `wire_dtos_visibility.py`, `vault_ir.py`, `pii_tokenizer.py` | Public DTOs (`GroundingRequest` `1,000/20,000`, `OntologyGroundReq.approved_scan_pages`, `GroundingResponse.enrichment_packets/metrics`), `BUILTIN_DOMAIN_PACK_IDS` (`6` `DomainPack`s, `29` `DOMAIN_VALIDATOR_FUNCTIONS`), `CompetencyQuestionSpec`, `enrichment.py` (`StewardControlLevel`, `EnrichmentRiskTier`, `ClusterAnchorInventory`, `StructuredEnrichmentPacket`, `EnrichmentDeltaBatch`, `EnrichmentProjectionResult`), `grounding_ext.py` & `grounding_packets.py` (all intentionally excluded from `models/__init__.py` for `D16`), `project_spi.py` (`25` `ArtifactKind`s), symmetric `source_citations`, `OntologyRelationship`, `OntologyEnumeration`, `AGENT_CONDITIONAL_ADDITIVE_OPS`, and `OntologyConstructReq.steward_control`. |
| **Layer 2b (`sources` & `verifier`)** | `_zip_xml_guard.py`, `descriptions.py`, `sidecar_dict.py`, `_sidecar_parsers.py`, `_sap_ddic_parser.py`, `fast_rfd.py`, `containment.py`, `_containment_composite.py`, `_containment_helpers.py`, `profiler.py`, `_profiler_helpers.py`, `_extractors*.py`, `proving_cache.py`, `clustering.py`, `adapters.py`, `pii.py`, `grounding_adapter.py`, `storage/query_log_miner.py`, `verifier/_citation_verify.py`, `verifier/_v4_unstructured.py`, `verifier/_v6b_ontology_ap.py`, `verifier/_cq_ontology_coverage.py`, `verifier/hint_survey.py` | Shared zip/UTF-16 XXE guard, 3-query UC + Oracle/Postgres/Snowflake/JSON/SQL-comment parsers (`_sidecar_parsers.py`), SAP DDIC parser (`_sap_ddic_parser.py`), `FastRFD` (`fast_rfd.py`), sentinel-filtered & zero-lexical composite (`arity 2..4`) containment (`_containment_composite.py`), `sqlglot` AST query-log miner (`storage/query_log_miner.py`), unified Gate `V4` verifier (`verify_and_resolve_citation()`), Gate-3 `ONT-AP-001..005`, and `CQ2Onto` `ONT-AP-006` (`_cq_ontology_coverage.py`). |
| **Layer 3 (`agents` & `modeling`)** | `agents/{sdk_runner.py, _sdk_mcp_loop.py, _sdk_helpers.py, cli_subprocess_base.py, subprocess_runner.py, packs/{ontology-first-mate, table-cluster-scout, ship-vault}/SKILL.md}`, `modeling/{prompts.py, _prompt_helpers.py, _sharding.py, _sharding_helpers.py}` | `"glossary-bootstrapper"` & `"document_scan"` fast-model routing (`agy`), `browse_documents` coordinator tool parity, all-harness StreamableHTTP MCP parity, `ontology-first-mate/SKILL.md` (`ground_documents(cluster_id=..., table_ids=...)`, `browse_documents`, `<untrusted_document_evidence>` fencing, `@page-range-scout` reserved for OCR), citation-stripped & cluster-scoped `_compact_ont()`, and composite `LinkParticipantSpec`. |
| **Layer 4 (`service`)** | `_state_ddl.py`, `_state_glossary.py`, `state_store.py`, `_app_service_glossary.py`, `app_service.py`, `citations.py`, `fibo_pack_ops.py`, `_mcp_{grounding_tool, doc_grounding_tool, doc_browse_tools, grounding_helpers, receipt_helpers, scout_tools, tools, tool_helpers, waiver_helpers, ports}.py`, `mcp_broker.py`, `workflows/{_semantic_scan*.py, _doc_enrichment.py, _doc_contradictions*.py, _doc_enrichment_verify*.py, _glossary_bootstrap.py, _glossary_packets.py, _glossary_approval.py, _active_learning.py, _query_log_enrichment.py, _containment_projection.py, ontology_stateless.py, grounding_stateless.py, _grounding_orchestrator*.py, _grounding_reranker*.py, _grounding_projection*.py, _discovery_run*.py, _discovery_ontology*.py, _discovery_sources.py, _source_doc_pages.py, _step4_op_normalizer.py, _staged_merge.py, _ontology_*.py, _visibility_ontology*.py, discovery_svc.py, projects_svc.py, modeling_stateless.py, _vault_proving.py}`, `bundles/{exporter.py, importer.py, _bundle_validate.py}` | Stage-2 `"document_scan"` & soft pooling (`_semantic_scan*.py`), `DocumentBlockIndex` & `<= 48 KiB` packet trimming (`_doc_enrichment.py`), Checks 1–6 contradictions (`_doc_contradictions.py` + `_doc_contradictions_rel.py` Check 6), Gate-`V4` claim verification + Check-5 quarantine (`_doc_enrichment_verify*.py`), structural active learning (`_active_learning.py`), query-log enrichment (`_query_log_enrichment.py`), bounded `browse_documents`, Mode-1 `ontology_stateless.py`, and `--steward-control` hold/resume wiring. |
| **Layer 5 (`api` / `cli`)** | `api/{routes_workflows.py, _route_helpers.py, _routes_sources.py}`, `cli/{_commands_glossary_cli.py, _commands_grounding.py, _commands_docs_cli.py, _commands_sources.py, _commands_settings.py, _commands_settings_helpers.py, commands_workflows.py, commands_model.py, commands_core.py, _client_grounding.py, _client_workflows.py, export_contracts.py}` | `HttpOntologyGroundReq` (`50/500`, `8 MiB` glossary cap, `approved_scan_pages`), `OntologyConstructReq.steward_control`, `opendv ontology docs` (`sections\|search\|read` with `--ir`), `opendv ontology ground --profile --doc --query-terms --approved-scan-pages`, `opendv ontology project` (optional `--grounding`, `--doc`, `--enrichment-deltas`, `--ontology-waivers`, `--steward-control`), `opendv ontology construct --steward-control`, and `118`-subcommand `schemas/v2/` exports (`25` `ArtifactKind`s). |
| **Build-Time (`scripts/`)** | `vendor_fibo*.py`, `vendor_pack.py`, `_pack_frontends/{__init__.py, _owl_rdfs.py, _skos.py, _linkml.py}`, `calibrate_fibo_grounding.py`, `generate_cli_reference.py` | Multi-standard OWL/RDFS, SKOS, and LinkML Pack v2 compiler (`vendor_pack.py`), upstream FIBO compilation (`vendor_fibo*.py`), baseline digest updates, and 5-fold `GroupKFold` OOF calibration. |

---

## 3. Key Design Principles & Non-Negotiable Invariants

1. **Modular Token Budget (`D16` `< 5,000` tokens/module):**
   Every `.py` module in `src/opendv/` must remain strictly below `5,000` `cl100k_base` tokens ([`tests/architecture/test_module_token_budget.py`](../../../tests/architecture/test_module_token_budget.py)). Notice `grounding_spi.py`, `grounding_ext.py`, `grounding_packets.py`, `domain_packs.py`, `competency.py`, and `enrichment.py` are intentionally omitted from `models/__init__.py` barrel exports, and cohesive helpers split cleanly across private modules (`_calibration_helpers.py`, `_lexical_config.py`, `_conformal.py`, `_reasoning.py`, `_ref_resolution.py`, `pack/_scoring.py`, `_candidate_inputs.py`, `_stage1_recall.py`, `_anchors.py`, `_retriever.py`, `_citation_verify.py`, `_doc_enrichment.py`, `_doc_contradictions_rel.py`, `_doc_enrichment_verify.py`, `_active_learning.py`, `_query_log_enrichment.py`, `_containment_composite.py`, `_sap_ddic_parser.py`, `_sidecar_parsers.py`, etc.). Keep every new or edited Python file strictly `< 5,000` tokens by extracting pure helper submodules rather than expanding monoliths.
2. **Synchronous Layer-2a vs. Layer-4 Agentic Orchestrator & Sequential Step 4:**
   Nothing in `src/opendv/grounding/` performs async I/O, network calls, database queries, subprocess calls, or LLM calls. Agentic fast-path skipping, batched LLM disambiguation, and bounded rescue run exclusively in Layer 4 (`_grounding_orchestrator.py`). Managed Mode-2 runs execute Phase A (`_glossary_bootstrap.py`) -> zero-LLM symbolic preview (`origin_kind="draft_glossary"`, `0` receipts) -> `HOLD_CHECKPOINTED` steward gate (`_glossary_approval.py`) -> pinned `PinnedGlossaryRevision` (`v0001..`, `v{N+1:04d}` on `--action confirm`) -> single post-pin Phase B grounding pass (`_discovery_run_phases.py`).
3. **`BootstrapDraftOutput` `< 4,096`-Byte JSON Schema & `agy` Phase-B Parity:**
   `_glossary_bootstrap.py` constrains Phase-A LLM outputs to flat-list `BootstrapDraftOutput(terms: list[BootstrapTermItem])` (`2,194` bytes compact JSON Schema, zero `additionalProperties` dict maps so `agy --json-schema` stays in constrained decoding), assembles `GlossaryDocument` YAML deterministically in Python via `dump_glossary_yaml` (`yaml.safe_dump(..., sort_keys=False)`), and retries up to `max_validation_retries=2`. On non-MCP `agy` runs (`harness.provider_name == "agy"`), Phase B auto-stages receipt-backed `project_grounding_to_deltas()` proposals (`origin="grounded_projection"`), injects `build_post_pin_projection_digest()`, and selects PK/FK-first columns via `_select_pk_fk_first_columns()` (`_discovery_run_ctx.py`).
4. **Zero Clone Violations (`pylint --enable=duplicate-code --min-similarity-lines=8`):**
   Keep shared PII regex/tokenization in `models/pii_tokenizer.py` (`sources/pii.py` and `grounding/kernel/pii_core.py` re-export cleanly without duplicating `__all__` line blocks or implementation functions), and share `extract_yaml_from_draft_input` (`ontology_stateless.py`) and `_zip_xml_guard.py` across callers.
5. **Hardening (`T14`) & Wheel Packaging Parity:**
   Never use unallowlisted `.expanduser()`, `REPO_ROOT`, network calls, or broad `BLE001` catches in `src/opendv/`. Register any new data asset under `src/opendv/grounding/` inside `pyproject.toml`, `.github/workflows/ci.yml`, and [`tests/architecture/test_ci_and_wheel_packaging.py`](../../../tests/architecture/test_ci_and_wheel_packaging.py).
6. **Strict Fail-Closed Security:**
   - Prompts passed through `_grounding_reranker.py` never carry `sample_values`, `observed_enum_values`, or raw URIs, validate every field via `detect_pii_in_value()` and `ensure_no_redacted_placeholder()`, and fence `untrusted_description` inside `<<<UNTRUSTED_TABLE_DATA_{n}>>>`.
   - `GroundingReceipt`s are minted solely from server-stored `SourceProfile`s in `project.sqlite` (`draft_glossary` produces `0` receipts); `.opendv.zip` imports always downgrade to `provenance="imported_unverified"` until `--action confirm`.
   - `enforce_grounding_asset_path` + `safe_open_no_follow(..., stop_roots=[...])` guard every file read on REST requests and `fibo-sync`.

---

## 4. Common Extension Recipes

### Adding a New `KnowledgeSource` Provider
1. Implement `KnowledgeSource` (`src/opendv/grounding/spi.py`) in a new submodule under `src/opendv/grounding/providers/<provider>/` without importing `opendv.sources`, `service`, `agents`, or network libraries.
2. Populate accurate `KnowledgeSourceMetadata.anchor_entry_kinds` (empty `frozenset()` if flat/entity-less so `calibration.py` adjusts $\rho_{\text{mod}}$ cleanly).
3. If your loader needs a library-specific dependency beyond stdlib + `opendv.models`, evaluate `V2_LAYER_BANS` carefully and prefer passing pre-read bytes from Layer 4 if filesystem confinement is needed.
4. Add focused unit tests under `tests/grounding/` and re-run `tests/architecture/test_import_contracts.py`.

### Adding a New Structural Pattern Validator
1. Add the pure-stdlib checksum/format validator in `src/opendv/grounding/structured/validators.py` and register its key in `STRUCTURAL_PATTERN_KEYS` and `PATTERN_VALIDATORS`.
2. Map the pattern key inside `FiboKnowledgeSource.match_values_or_mentions()` (or `GlossaryKnowledgeSource`), distinguishing checksum-backed patterns from checksum-less patterns in `check_fast_path_eligible()` if relevant.
3. Add test cases in `tests/grounding/test_grounding_kernel_and_calibration.py` and re-check `scripts/calibrate_fibo_grounding.py --verify-heldout`.

### Updating Bundled FIBO Pack v2 & Calibration
1. Run build-time compilation: `uv run python scripts/vendor_fibo.py --update-repo` (verifies archive security, `starter_packs/` Path A $\ge 0.6500$, size/latency ceilings, and updates `schemas/v2/baseline-digests.json`).
2. Re-fit and verify calibration if Pack v2 scores changed materially: `uv run python scripts/calibrate_fibo_grounding.py` followed by `--verify-heldout`.
3. Verify `tests/grounding/test_knowledge_sources_and_sidecars.py`, `tests/grounding/test_grounding_kernel_and_calibration.py`, and `tests/sources/test_fibo_and_starter_packs.py`.

### Adding or Modifying CLI Options (`opendv ontology ground|fibo-sync`)
1. Update Layer-1 request DTOs in `src/opendv/models/grounding.py` with `Field(description=...)` if adding request fields.
2. Wire flags in `src/opendv/cli/_commands_grounding.py` and client transport in `_client_grounding.py` (never importing `opendv.grounding` in `cli/`).
3. Regenerate contracts and docs: `uv run python -m opendv.cli.export_contracts`, `uv run python scripts/generate_cli_reference.py`, and `bun run --cwd web codegen`.

---

## 5. Local Verification & PR Checklist

Run these commands from the repository root after editing `src/opendv/grounding/` or its integrations:

```bash
# 1. Grounding, Golden Journey E2E, structured-anchored enrichment, unified Gate V4, sources & service unit, modeling handoff, CLI/API & calibration tests (non-live)
uv run pytest tests/grounding/ tests/e2e/ tests/verifier/test_unified_citation_v4.py tests/sources/ tests/service/ tests/modeling/test_compact_ont_enrichment_handoff.py tests/cli/test_enrichment_cli.py tests/api/test_enrichment_api.py -m "not live_provider" -o addopts="" -rs -q

# 2. Calibration held-out benchmark gate
uv run python scripts/calibrate_fibo_grounding.py --verify-heldout

# 3. Architecture DAG, D16 (<5k tokens), clone detection, T14 & wheel packaging gates
uv run pytest tests/architecture/ tests/docs/ -m "not live_provider" -o addopts="" -rs -q

# 4. Schema / OpenAPI / CLI contract parity & closed ErrorCode AST check
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast

# 5. Static lint & strict typecheck
uv run ruff check src tests scripts
uv run mypy src tests/helpers
```

Phase 5 enrichment verification suites include:
- `tests/models/test_enrichment_models.py` (symmetric provenance cutover, `EnrichmentDeltaBatch`, 36-op `OntologyDelta` parity)
- `tests/grounding/test_structured_anchored_retrieval.py` (4-signal retrieval, DDL suffix expansion, enum privacy gates, `recall@8 >= 0.85` against `tests/fixtures/am_enrichment_benchmark/`)
- `tests/verifier/test_unified_citation_v4.py` (`_citation_verify.py` block-scoped PDF snap-back, `find_pii_spans()` rejection, `UNREDACTED_SCAN_BLOCKED`, 4-target citation walking)
- `tests/service/test_doc_enrichment_and_steward_control.py` (`_step4_op_normalizer.py`, 3-pass `_staged_merge.py` wide-table cleanup, `--steward-control structural|all|off`, Wave-2 lock downgrades, `is_pii=False` blocking, `ground_documents(cluster_id=...)`, `SCEN-04` non-regression)
- `tests/modeling/test_compact_ont_enrichment_handoff.py` (`_compact_ont()` citation stripping, cluster + 1-hop scoping, `40,000`-token fallback, offline A/B Stage-3 structural checks)
- `tests/cli/test_enrichment_cli.py` and `tests/api/test_enrichment_api.py` (Mode-1 `--profile --doc`, `project --enrichment-deltas --steward-control`, REST parity)

For end-to-end live-agent validation against configured providers (`agy`, `claude-cli`, `claude`, `gemini`), run the opt-in live suites explicitly under `tests/live/` (including `tests/live/test_live_structured_anchored_enrichment.py`, using isolated workspace fixtures + `OPENDV_TEST_CANARY` so host `.opendv/` stays untouched):

```bash
uv run pytest tests/live/test_live_structured_anchored_enrichment.py -m live_provider -v
```
