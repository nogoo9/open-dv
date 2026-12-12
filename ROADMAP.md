# Open-DV 1-Year Roadmap (`2026-12` – `2027-12`)

This roadmap outlines what `open-dv` plans to build over the next 12 months—and explicitly states what the project intends **not** to become. Research backing Phases 1–3 lives in [`docs/research/agentic-ontology-dv2-research.md`](docs/research/agentic-ontology-dv2-research.md).

## Planned Milestones (`2027`)

### Q1–Q2 2027 — Phase 1: Forward Alignment & Prover/Critic Hardening
- **Forward Ontology Alignment Gate (`V1b`):** Deterministically verify that approved `GraphAOntology` concepts, relationships, key tiers, temporal roles, and PII flags are faithfully realized in `Graph C` (`UniversalVaultSchemaIR v2.0`).
- **Hardened Wave Evolution (`V5`):** Extend `EvolutionLockSpec` with ordered composite key tuples, explicit `bkcc_*`, `applied_dts_col`, and structural `A.9a` non-widening type checks.
- **Hardened `DuckDBProver`:** Fix Pass-1 referential integrity masking, add digest-backed `>5k` RI verification, and inject retroactive late-arrival, bi-temporal, and dirty-data adversarial probes.
- **Anti-Sycophancy Critics (`V7`):** Introduce M-MAD anchored subscores, optional cross-provider critic pairing, and per-cluster completeness checks for large (`>80`-entity) topologies.

### Q2–Q3 2027 — Phase 2: True Cross-Domain Generalization
- **Pluggable Domain Packs:** Move remaining domain-specific validators, roles, UOMs, and Tier-1 ID heuristics into versioned external Domain Packs.
- **Generalized LinkML / OWL / SKOS Pack Compiler:** Extend pack compilation beyond FIBO to Healthcare (`FHIR`/`OMOP`), Manufacturing (`ISA-95`/`GS1`), Telecom (`TM Forum SID`), and Schema.org.
- **Upgraded `GlossaryKnowledgeSource` & Richer Data Shapes:** Support table context, multi-parent hierarchies, disjoint/inverse relations, `StructType` / JSON-path Zone-1 extraction, Link-PITs, and recursive Bill-of-Materials bridges.

### Q3–Q4 2027 — Phase 3: Next-Gen Discovery, Calibration & Engineering Maturity
- **Empirical Dependency Discovery & Query Mining:** Integrate approximate functional dependency / inclusion dependency (`FastRFD` + `AIND`) analysis, SQL query-log mining, and SAP/Oracle catalog extractors.
- **Split Conformal Prediction & `CQ2Onto -> CQ2SQL`:** Calibrate confidence thresholds empirically on cold-start domains and add executable Competency Question and metamorphic DuckDB tests plus expressive Business Vault (`Zone 3`) rules.
- **OpenSSF Engineering Hardening:** Enable CI statement/branch coverage measurement (`pytest-cov` targeting `>=80%`/`>=90%`), repeatable/reproducible wheel & asset verification, signed release tags (`git tag -s`), and per-file SPDX/copyright tooling.

---

## Non-Goals (What `open-dv` Does Not Intend to Do)

- **No unverified LLM SQL in production:** Agents will never author or emit raw DDL/DML directly without `VaultSchemaIR` validation, deterministic static/prover gates, and pure SQLGlot AST compilation.
- **Not a hosted multi-tenant SaaS warehouse or BI tool:** `open-dv` remains a local-first workbench, CLI, and MCP compiler (`127.0.0.1:8420`) rather than a multi-tenant cloud runtime, workflow scheduler (replacing Airflow/Dagster/dbt Cloud), or dashboarding suite.
- **No proprietary warehouse or model lock-in:** Core modeling artifacts (`GraphAOntology`, `VaultSchemaIR v2.0`, `.opendv.zip`) remain portable across all 11 supported targets and 4 LLM harnesses.
