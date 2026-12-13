# Open-DV Roadmap (`2026-12` – `2027-12`)

This roadmap records what `open-dv` has delivered in `v2.2.0` (`#279`) and what it plans to build over the next 12 months—while explicitly stating what the project intends **not** to become. Research backing Phases 1–3 lives in [`docs/research/agentic-ontology-dv2-research.md`](docs/research/agentic-ontology-dv2-research.md).

## Delivered in `v2.2.0` (`2026-12`)

- **Phase 1 — Forward Alignment & Prover/Critic Hardening (`#279`):** Shipped forward ontology alignment `Gate V1b` (`DV-STR-018..023`, non-waivable `DV-STR-021` PII isolation under `gate="V1"`), hardened `V5` `EvolutionLockSpec` locks (ordered composite key tuples, explicit `bkcc_*`, `applied_dts_col`, and `Alg A.9a` lossless-widening `EVO-03` guard), hardened `:memory:` `DuckDBProver` (Pass-1 seeding fix, `>5,000`-row salted `target_key_digests` RI, retroactive bitemporal restatements `DV-DYN-008`/`DV-DYN-015`, dirty-Bronze BK canonicalization, composite MAS `CDK` hints), and `M-MAD` anti-sycophancy critics (`SemanticCriticSubscores`, deterministic floor gating, `V6b` waiver firewall, `>80`-entity 1-hop Hub-cluster partitioning, optional `cross_provider_critics` anonymization).
- **Phase 2 — Cross-Domain Generalization & Nested/BOM IR (`#279`):** Shipped `6` pluggable `DomainPack`s (`common`, `finance`, `healthcare`, `manufacturing`, `telecom`, `erp_sap` with `29` deterministic validators), multi-standard pack compiler ([`scripts/vendor_pack.py`](scripts/vendor_pack.py) for `OWL/RDFS`, `SKOS`, `LinkML`) with `5` wheel-bundled reference ontology packs (`FIBO`, `FHIR R4 + OMOP CDM v5.4`, `ISA-95 + GS1 EPCIS`, `TM Forum SID`, `Schema.org B2B`), `GlossaryKnowledgeSource` hierarchy/domain-range/validator reasoning, Check 6 relationship-containment contradiction detection, `StructType` across all 11 targets, declarative Zone-1 `LateralUnnestSpec` & `StructuredExtractSpec`, `Link-PIT`s (`pit_lnk_*`), and cycle-safe bounded recursive `hal_*` BOM Bridges.
- **Phase 3 — Empirical Discovery, Conformal Calibration, `CQ2Onto -> CQ2SQL` & BV Satellites (`#279`):** Shipped `FastRFD` stripped-partition functional/composite key discovery, `AIND` sentinel-filtered & zero-lexical composite FK containment, SAP DDIC (`DD02T`/`DD03L`/`DD04T`/`DD07T`/`DD08L`) & Oracle/Postgres/Snowflake/JSON/SQL-comment catalog sidecars, `sqlglot` AST query-log equi-join mining, `HybridRecallIndex` (`char_ngram` + `DenseEmbedderPort`), Split Conformal Prediction + structural active learning, `CompetencyQuestionSpec` (`CQ2Onto` `ONT-AP-006` -> `CQ2SQL`), metamorphic DuckDB probes (`MR-1..MR-3`), 11-target `BusinessRuleSatSpec` (`EVAL-AST-01` zone-bypass guard), and the 5-Domain Evaluation Matrix (`tests/benchmarks/test_phase3_five_domain_evaluation_matrix.py`).

---

## Planned Milestones (`2027`)

### Q1–Q2 2027 — OpenSSF Engineering Hardening & Reproducible Supply Chain
- **Coverage & Quality Gates:** Enable CI statement/branch coverage measurement (`pytest-cov` targeting `>=80%`/`>=90%`) and regression trend reporting across Python and Web Workbench suites.
- **Reproducible Builds & Provenance:** Add repeatable/reproducible wheel and static-asset verification, signed release tags (`git tag -s`), and per-file SPDX/copyright tooling.

### Q3–Q4 2027 — Ecosystem & Scale Extensions
- **Additional Vertical Reference Packs:** Add community-contributed `DomainPack` and compiled `OWL/RDFS`/`LinkML` packs (e.g., Retail/CPG, Energy/Utilities, and Public Sector).
- **Workbench Visual CQ & Business Rule Studio:** Surface interactive `CompetencyQuestionSpec` authoring, `BusinessRuleSatSpec` preview, and conformance calibration diagnostics in the Stage 2–3 Web Workbench.
- **Large-Catalog & Incremental Prover Scale:** Optimize sharded synthesis, DuckDB digest proving, and query-log mining for multi-hundred-table enterprise catalogs.

---

## Non-Goals (What `open-dv` Does Not Intend to Do)

- **No unverified LLM SQL in production:** Agents will never author or emit raw DDL/DML directly without `VaultSchemaIR` validation, deterministic static/prover gates, and pure SQLGlot AST compilation.
- **Not a hosted multi-tenant SaaS warehouse or BI tool:** `open-dv` remains a local-first workbench, CLI, and MCP compiler (`127.0.0.1:8420`) rather than a multi-tenant cloud runtime, workflow scheduler (replacing Airflow/Dagster/dbt Cloud), or dashboarding suite.
- **No proprietary warehouse or model lock-in:** Core modeling artifacts (`GraphAOntology`, `VaultSchemaIR v2.0`, `.opendv.zip`) remain portable across all 11 supported targets and 4 LLM harnesses.
