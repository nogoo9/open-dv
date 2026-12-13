# Open-DV v2.2.0 Changelog

**Released:** `2026-12-13` · Multi-domain ontology generalization across 5 industry verticals, forward ontology alignment (`Gate V1b`), hardened `V5`/DuckDB verification, `M-MAD` anti-sycophancy critics, empirical `FastRFD`/`AIND` discovery, Split Conformal calibration, `CQ2Onto -> CQ2SQL`, nested/`hal_*` BOM IR, and 11-target Business Rule Satellites.

```bash
pip install -U open-dv-py && opendv serve
# Or with uv:
uv tool upgrade open-dv-py
```

## Added

### Phase 1 — Forward Ontology Alignment, Evolution Locks, Salted/Bitemporal Prover & M-MAD Critics

- **Forward Ontology Alignment `Gate V1b` (`verifier/_v1b_ontology_alignment.py`, `_v1b_tier_temporal.py`):** Enforces `DV-STR-018..023` directly inside `gate="V1"` against committed `GraphAOntology` contracts, verifying concept-to-Hub realization (`DV-STR-018`), relationship-to-Link and attribute parity (`DV-STR-019`), enumeration reference tables (`DV-STR-020`), **non-waivable PII isolation (`DV-STR-021`)**, `KeyTierEnum`/`BKCC` parity (`DV-STR-022`), and `temporal_role` / human `user_excluded` column accountability (`DV-STR-023`).
- **Hardened Wave-2 `V5` Evolution Locks & `Alg A.9a` Type Guard (`verifier/_v5_evolution.py`, `_v5_lock_specs.py`, `_l1_drift_and_bucket_a.py`, `models/evolution_lock.py`):** Locks ordered composite Hub/Link grains, per-binding business-key tuples, `KeyTier`/`BKCC` scopes, staging soft-null invariants, high-watermark columns, and table-scoped source column types (`EvolutionLockSpec`), paired with an `Alg A.9a` lossless-widening `DV-EVO-003` (`EVO-03`) guard preventing silent type shrinkage across Wave-2 evolutions.
- **Hardened `:memory:` `DuckDBProver` (`storage/prover/duckdb_prover.py`, `_digest_ri_prover.py`, `_bitemporal_probes.py`, `_dirty_probes.py`, `_dyn_sat_hints.py`, `_row_insert.py`, `models/key_digests.py`):** Adds Pass-1 cross-keyspace Hub seeding (`seed_pass1_hub_rows_from_edges`), bounded salted `target_key_digests` Referential Integrity for `> 5,000`-row parent Hubs, Batch-4 retroactive `-15d` and same-`applied_dts` bitemporal restatement probes (`DV-DYN-008` / `DV-DYN-015`), dirty-Bronze BK canonicalization parity probes, and multi-column composite `MAS` `CDK` remediation hints (`find_candidate_cdk`).
- **`M-MAD` Anti-Sycophancy Multi-Critic Panel (`modeling/_mmad_critics.py`, `_waiver_rubric.py`, `_critic_partitioner.py`):** Introduces anchored `SemanticCriticSubscores` with deterministic floor gating (`MMAD_MIN_AXIS_FLOOR=70`, `MMAD_PRIVACY_AXIS_FLOOR=85`, breach cap `84`), a `V6b` waiver firewall (`0%` forged/sycophantic trap approval), deterministic `> 80`-entity 1-hop Hub-cluster partitioning (`MAX_CLUSTER_OWNED_ENTITIES=75`, `100%` entity coverage), and blind `cross_provider_critics` pairing with `[REDACTED_MODEL]` anonymization.

### Phase 2 — Pluggable Domain Packs, Multi-Standard Reference Packs, Glossary Reasoning & Nested/BOM IR

- **6 Pluggable Layer-1 `DomainPack`s (`models/domain_packs.py`, `_domain_pack_builtins.py`, `_domain_pack_verticals.py`, `_domain_validators.py`, `grounding/structured/_paired_columns.py`):** Externalizes `common`, `finance`, `healthcare`, `manufacturing`, `telecom`, and `erp_sap` packs featuring **`29` deterministic structural/check-digit validators**, foreign role prefixes, `AcronymContextGuardSpec` disambiguation, and `"amount_currency"` / `"quantity_uom"` `ColumnPair` rules.
- **Multi-Standard Pack Compiler & 5 Bundled JCS Reference Packs (`scripts/vendor_pack.py`, `scripts/_pack_frontends/`, `grounding/providers/pack/`):** Compiles `OWL/RDFS`, `SKOS`, and `LinkML` sources into deterministic RFC 8785 JCS packs verified against `schemas/v2/baseline-digests.json`, bundling `5` reference packs: `fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, and `schemaorg-b2b`.
- **`GlossaryKnowledgeSource` Reasoning & Contradiction Check 6 (`grounding/providers/glossary/_reasoning.py`, `service/workflows/_doc_contradictions_rel.py`):** Adds multi-parent DAG, domain/range table-context, symmetric `disjoint_with`/`inverse_of`, and `validator_id` reasoning alongside Check 6 (`RELATIONSHIP_CONTAINMENT_MISMATCH`), cross-checking prose-proposed relationships against empirical foreign-key containment.
- **`StructType`, Declarative Zone-1 Extraction, `Link-PIT`s & Cycle-Safe `hal_*` BOM Bridges (`models/_portable_type_parser.py`, `_vault_ir_z1_z3.py`, `storage/sql_compiler/_z1_extract_exprs.py`, `_recursive_bridge_dml.py`, `verifier/_v1_bridge_rules.py`):** Supports nested `StructType` lowering across all 11 targets and RFC 8785 `Alg A.5` hashing, SQL-injection-free Zone-1 `LateralUnnestSpec` and `StructuredExtractSpec`, `Link-PIT` bridges (`pit_lnk_*` via `DraftPitSpec(root_entity_kind="LINK")`), and cycle-safe bounded recursive `hal_*` BOM Bridges (`_visited_path` + `max_recursion_depth`).

### Phase 3 — Empirical Discovery, Conformal Calibration, `CQ2Onto -> CQ2SQL`, Business Rule Satellites & 5-Domain Evaluation Matrix

- **Empirical Schema & Catalog Discovery (`sources/fast_rfd.py`, `_containment_composite.py`, `storage/query_log_miner.py`, `sources/_sap_ddic_parser.py`, `_sidecar_parsers.py`):** Adds `FastRFD` stripped-partition functional/composite key discovery (`g3 <= 0.02`), `AIND` sentinel-filtered (`'00000000'`) and zero-lexical composite FK containment (`(MANDT, VBELN, POSNR)` and `CHAR(10)` `'0000100042'` vs. `INT` `100042`), dialect-tolerant `sqlglot` AST equi-join mining (`_query_log_enrichment.py`) with Layer-1 PII literal scrubbing, and offline SAP DDIC (`DD02T`/`DD03L`/`DD04T`/`DD07T`/`DD08L`/`DD05S`) + Postgres/Snowflake/Oracle/JSON/SQL-comment sidecar ingestion.
- **Hybrid Subword Recall, Split Conformal Prediction & Active Learning (`grounding/kernel/char_ngram.py`, `_conformal.py`, `service/workflows/_active_learning.py`):** Adds `HybridRecallIndex` (BM25 + character 3/4-gram RRF + optional `DenseEmbedderPort`), distribution-free Split Conformal Prediction (`C_{1-alpha}(x)` sets with `0.65` Path-A floor), and structural entropy-weighted active learning (`3.0x` PK / `2.0x` FK / `1.0x` descriptive) with online recalibration.
- **`CQ2Onto -> CQ2SQL`, Metamorphic Probes & 11-Target Business Rule Satellites (`models/competency.py`, `verifier/_cq_ontology_coverage.py`, `storage/prover/_cq_sql_prover.py`, `_metamorphic_probes.py`, `models/business_vault.py`, `storage/sql_compiler/_business_sat_compiler.py`, `storage/_ast_bv_and_zone_rules.py`):** Enforces `CompetencyQuestionSpec` Steiner graph coverage (`ONT-AP-006`) and fan-out/PII-free DuckDB `CQ2SQL` execution, adds metamorphic prover probes (`MR-1` row-chunking, `MR-2` idempotent replay, `MR-3` field-permutation hash invariance), and lowers zero-SQL `BusinessRuleSatSpec` (`bv_sat_*`) across all 11 targets guarded by `EVAL-AST-01` against Zone-0/Zone-1 bypass.
- **5-Domain End-to-End Evaluation Matrix (`models/eval_matrix.py`, `tests/benchmarks/test_phase3_five_domain_evaluation_matrix.py`):** Offline CI benchmark achieving **`100%` pass** across all `5` industry verticals (`asset_management_fibo`, `healthcare_fhir_omop`, `manufacturing_isa95_gs1`, `telecom_saas_tmf`, `legacy_erp_sap_ddic`) and all `6` quantitative gates in `< 30s`.

## Changed

- **Default `agy` Harness Model Tiers (`agents/ports.py`, `modeling/ports.py`, `agents/subprocess_runner.py`):** Updated `agy` harness default model tiers to target `Gemini 4 Neon (High)` (`FRONTIER_CRITIC`), `Gemini 4 Hydrogen (High)` (`STANDARD_WORKER`), and `Gemini 4 Hydrogen (Low)` (`grounding-reranker`, `glossary-bootstrapper`, `document_scan`).

## Related References

- [Open-DV v2.1.2 Changelog](/blog/v2-1-2-release/)
- [Open-DV v2.1.1 Changelog](/blog/v2-1-1-release/)
- [Open-DV Current System Architecture](/blog/architecture/)
- [Ontology Deep Dive (Part 1): Modeling Business Meaning Before SQL](/blog/ontology-concepts-attributes-enums/)
- [Agentic Data Vault 2.0 Modeling (Part 2): Fixpoint Rewrites, Anti-Patterns, and Proofs](/blog/agentic-modeling-symbolic-firewall/)
- [Agentic Data Vault 2.0 Modeling (Part 3): Critics, Hash Canonicalization, SQL & Evolution](/blog/agentic-modeling-critics-and-evolution/)
