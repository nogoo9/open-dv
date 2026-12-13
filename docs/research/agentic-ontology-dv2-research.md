# Research Notes: Next-Generation Agentic Ontology Discovery, Cross-Domain Generalization & Verified Data Vault 2.0 Modeling

> [!IMPORTANT]
> **Thesis:** Asking an LLM to "discover an ontology and design a Data Vault 2.0 schema" fails reliably across real enterprises because of four compounding failure modes: **structural/grain hallucinations**, **domain overfitting** (e.g., financial patterns failing on Healthcare, Manufacturing, Telecom, or cryptic SAP ERPs), **one-way alignment blind spots** (where downstream warehouse models silently drop upstream concepts/relationships/PII), and **critic sycophancy & calibration collapse**.
>
> The robust solution is a **Neuro-Symbolic Three-Graph Architecture** grounded in: (1) a **domain-independent foundational upper ontology (UFO/OntoUML/BFO)** isomorphic to Data Vault 2.0; (2) **empirical dependency discovery** (Approximate FDs/INDs + SQL query-log mining) before LLM naming; (3) **distribution-free Conformal Prediction & Active Learning**; (4) **pluggable LinkML/OWL/SHACL domain packs**; (5) **bidirectional Graph A $\leftrightarrow$ Graph C algebraic & semantic alignment**; and (6) **multi-layer verification** combining DuckDB empirical proofs, SMT/Datalog/Metamorphic checks, Competency Question (`CQ2SQL`) tests, and anonymized cross-family critics.

> [!NOTE]
> **Implementation Status (`v2.2.0`):** Phases 1–3 (`Slices 1.1–3.4`) described in these research notes shipped in `v2.2.0` (`#279` — see [`CHANGELOG.md`](../../CHANGELOG.md) and [`ROADMAP.md`](../../ROADMAP.md)) and are verified end-to-end by the 5-Domain Evaluation Matrix in [`tests/benchmarks/test_phase3_five_domain_evaluation_matrix.py`](../../tests/benchmarks/test_phase3_five_domain_evaluation_matrix.py).

---

## Executive Summary & Target Architecture

Our dual audit of **Open-DV** (`src/opendv/{grounding,sources,modeling,verifier,storage/prover,service/workflows}`) alongside 2024–2026 research across **LLMs4OL**, **OntoUML/UFO**, **PVLDB approximate dependency discovery**, **Conformal Prediction**, and **M-MAD judge anti-sycophancy** shows a strong **deterministic Raw Vault & CEGAR execution core** (`L1` fixpoint codemods, `Alg A.5` canonical hashing, two-track DuckDB proving, and salted 64-bit PK/FK containment).

The remaining open structural ceilings preventing true **domain-agnostic, end-to-end verified Data Vault 2.0 automation** are concentrated in four areas:

1. **Ontology Discovery Ceilings:** Cold-start sharding suffers cross-shard term amnesia (`_glossary_bootstrap.py`), omits safe non-PII enum values from bootstrap/reranker packets (`BootstrapShardColumn`, `_grounding_reranker.py`), ignores discovered containment overlaps during clustering (`sources/clustering.py`), lacks mathematical Functional Dependency (FD) grain discovery, and misses SQL query-log mining.
2. **Domain Overfitting:** Finance assumptions permeate supposedly domain-neutral layers—`8/13` format validators in `validators.py` and `9/11` prefixes in `FOREIGN_ROLE_PREFIXES` are capital-markets specific; `GlossaryKnowledgeSource` borrows `fibo_calibration.json` weights verbatim while ignoring `table_context` and `structural_patterns`; ASCII/English regexes fail on cryptic ERP/non-English schemas (`KUNNR`, `BUKRS`); and `StructType`/`UNNEST` is missing for nested FHIR/JSON/telemetry feeds.
3. **One-Way Alignment Gap (`Graph C -> Graph A` only):** `verify_v1_structure` checks that every Vault Hub maps to an ontology Concept, **but never checks the forward direction**. An agent can omit Graph A Concepts, ignore `OntologyRelationship`s, leave `OntologyEnumeration`s inside Satellites, drop `ConceptAttribute.is_pii`, mutate `key_authority_tier`, or discard `parent_concept_uri` hierarchies without failing `V1–V6b`.
4. **Verification & Critic Blind Spots:** `V5` evolution locks store unordered sets and ignore `bkcc_*` and `applied_dts_col`; DuckDB Pass 1 can mask keyspace mismatches (`seed_pass1_hub_rows_from_edges`), Pass 2 skips RI entirely above `5,000` rows (`SKIPPED_PARTIAL_SAMPLE`) and lacks retroactive out-of-order bitemporal testing; and `_finalize_critic` truncates large catalogs above `80` entities while scalar `V7`/`V8` scoring remains unanchored.

```mermaid
flowchart TD
    S["Heterogeneous Sources: SQL, Nested JSON/Parquet, Docs, SQL Query Logs"] --> P["Layer 1: Local Host Discovery (Approximate FD/IND + Salted Containment + Query-Log Mining)"]
    P --> F["Layer 2: Domain-Agnostic Upper Typing (UFO/OntoUML Stereotypes + Universal Checksums)"]
    F --> K["Layer 3: Pluggable LinkML / OWL / SHACL Domain Pack + Hybrid Retrieval + CQ Generator"]
    K --> C["Layer 4: Conformal Prediction + Active Learning Human Holds"]
    C --> GA["Semantic Graph A (LinkML/SHACL Contract + Provenance + Temporal Roles)"]
    GA --> S6["Layer 5: Sharded Declarative Synthesis (Hub-Anchored Partitions + Global Reconciliation)"]
    S6 --> L1["Deterministic Fixpoints + Forward/Reverse Alignment Compiler (Graph A <-> Graph C)"]
    L1 --> V["Layer 6: 4-Layer Verification (SMT/Evolution + DuckDB Digest/Dirty/Retro + CQ2SQL + Cross-Family Critics)"]
    V --> GC["Certified Graph C (Raw Vault + Business Vault + Information Marts + Evolution Lock)"]
```

---

## Part 1: Upgrading Agentic Ontology Discovery for Data Vault 2.0

### 1.1 Foundational Upper-Ontology Isomorphism (UFO / OntoUML / BFO -> Data Vault 2.0)

In OntoUML and the **Unified Foundational Ontology (UFO)** (as well as **BFO**, ISO/IEC 21838-2), conceptual types are categorized by **rigidity** (whether an instance must keep a type across its entire lifetime) and **existential dependence**. Recent 2024–2026 work (*Tonto*, *RIGOR*) demonstrates that pairing LLMs with foundational stereotypes prevents domain-independent ontology collapse—because Data Vault 2.0 entities map **isomorphically** onto UFO constructs regardless of industry:

| Foundational Ontology Construct (UFO / OntoUML) | Philosophical Test | Target Semantic Role (`Graph A`) | Canonical Data Vault 2.0 Realization (`Graph C`) | Cross-Domain Examples |
| :--- | :--- | :--- | :--- | :--- |
| **`Kind`** *(Rigid, Identity-Provider)* | Supplies an immutable natural identity Principle; never changes type mid-life. | Core Business Concept (`KeyTier`: Global / Enterprise / Scoped) | **Hub (`hub_*`)** with immutable natural Business Key + Collision Code | Finance: `Security`, `Issuer`; Healthcare: `Patient`, `Clinician`; Mfg: `Part`, `WorkCenter`; Retail: `Customer`, `Product` |
| **`Role` / `Phase`** *(Anti-Rigid Specialization)* | Temporary or context-dependent state of a `Kind` (person *becomes* an employee or outpatient). | Role-Playing Relationship (`played_by_uri`) or Lifecycle Attribute | **Role-Playing Link** pointing to one base Hub **or** **Status Satellite / Subtype Sat** | Healthcare: `AttendingPhysician` & `AdmittingPhysician` -> one `hub_physician`; Retail: `VIPCustomer` -> phase on `hub_customer` |
| **`Relator`** *(Truth-Maker Mediating $\ge 2$ Kinds)* | Event, contract, or transaction whose existence depends on 2+ participating entities. | Relationship (`OntologyRelationship`, cardinality, temporal mode) | **Link (`lnk_*`)**, **Transactional Link (`t_lnk_*`)**, or **Link + Effectivity Sat (`esat_*`)** | Finance: `SecurityHolding`, `Trade`; Healthcare: `Encounter`, `Prescription`; Logistics: `Shipment`, `CustodyTransfer` |
| **`Quality` / `Mode`** *(Existentially Dependent Fact)* | Descriptive property, measurement, or PII owned strictly by one bearer (`Kind` or `Relator`). | Attribute (`is_pii`, `uom`, `volatility`, `temporal_role`) | **Satellite (`sat_*`, `sat_*_pii`, `sat_*_ext`)** or **Multi-Active Sat (`mas_*`)** | `company_name`, `pat_mstr.ssn`, `bp_systolic + mmHg`, `custodian_fee_bps` |
| **`Enumeration` / Domain** | Closed finite taxonomy classifying entities or events without independent lifecycle. | Enumeration (`OntologyEnumeration`) | **Zone-0 Reference Table (`ref_*`)** + hash-diff value inside parent Sat | `exchange` (`NYSE/NASDAQ`), `icd_chapter`, `order_status`, `telecom_rating_tier` |
| **`Collective` / `Part-Whole`** | Self-similar or compositional structural containment. | Recursive Hierarchy / Composition Relation | **Hierarchical Link (`hal_*`)** + **Recursive BOM / Org Bridge** | Manufacturing Bill-of-Materials (`Part -> Component`), Corporate Ownership Trees, Cost-Center Hierarchies |

> [!TIP]
> **Why this solves the "1:1 table-to-Hub" and "over-split Concept" traps systematically:** Asking an LLM *"Is `Physician` a Hub or a Link?"* relies on memorized training patterns. Asking the LLM + profiler *"Does `attending_phys_id` supply a new natural identity (Kind) or name a situational participation (Role) of an already-identified Person/Provider (Kind)?"* grounds the answer in domain-invariant ontology rules.

### 1.2 Mathematical Table Decomposition via Approximate FDs & INDs

Denormalized enterprise tables (e.g., Open-DV's 31-column `am_esg_stewardship_proxy`, clinical FHIR flat extracts, or SAP `BSEG`/`VBAK` dumps) are currently detected heuristically (`>= 15` columns with `>= 2` ID prefixes in `profiler.py`) and passed to unstructured document enrichment or LLM inspection. In real dirty tables, exact uniqueness or primary keys fail when even 0.5% of rows contain nulls, duplicates, or historical updates.

SOTA database profiling introduces two mathematical primitives directly upstream of LLM concept naming:
- **Relaxed / Approximate Functional Dependencies (`FastRFD`, PVLDB 2025):** Discover minimal determinants $X \to_\epsilon Y$ tolerating bounded real-world noise ($\epsilon$ error rate) and fuzzy value similarity. Each irreducible determinant group $X_i$ partitions a wide table into distinct candidate **determinant nuclei** (e.g., discovering `{esg_rating_id} -> {rating_agency, score}`, `{carbon_disclosure_id} -> {scope1_tco2e, reporting_year}`, `{proxy_ballot_id} -> {vote_cast, stewardship_officer_email}` directly from data rows—even when the column names are `col_01..col_31` or SAP 5-character codes!).
- **Approximate Inclusion Dependencies (`AIND`, PVLDB 2024):** Extend Open-DV's salted containment to support deletion-semantics tolerance for orphaned dirty data AND mathematically disambiguate `1:1` vs. `1:N` vs. `M:N` cardinality across linked tables (closing the gap where `PkContainmentOverlap` only measures asymmetric set inclusion).

```mermaid
flowchart LR
    T["Wide / Legacy Table (31 cols or cryptic SAP codes)"] --> FD["FastRFD Approximate FD Discovery (X -> Y within noise epsilon)"]
    FD -->|"Minimal Key Nuclei X1, X2, X3"| AIND["AIND Cardinality & Containment (1:1 vs 1:N vs M:N)"]
    AIND -->|"Empirical Grain + Determinant Clusters"| LLM["Ontology Agent Names Kinds, Roles, Relators & Attributes"]
    LLM --> CQ["CQ2Onto Verification (Can Graph A answer functional domain questions?)"]
```

### 1.3 Multi-Modal Evidence Fusion: Adding SQL Query-Log Mining & Hybrid Retrieval

Two high-leverage evidence signals are absent in most automated modeling tools today:
1. **Workload / SQL Query-Log Mining:** Historical BI dashboards, dbt models, ad-hoc analyst queries, and stored procedures encode *institutional semantic truth* that neither DDL nor policy PDFs capture. Parsing ASTs of historical `SELECT` logs extracts:
   - **Implicit Foreign Keys:** Frequent `JOIN A ON A.c1 = B.c2` even when raw databases lack FK constraints and keys have formatting differences (`TRIM`/`LPAD`).
   - **Canonical Business Metrics & Rules:** `CASE WHEN` / `COALESCE` expressions reveal Business Vault derived attributes, valid code sets, and enterprise survivorship order (`COALESCE(crm.tier, erp.tier)`).
   - **Human-Readable Aliases:** `SELECT col_04 AS triage_priority`, `KUNNR AS sold_to_customer` give exact bilingual/cryptic-to-business translations (`15%–50%` raw-DDL accuracy jumps above `85%` when semantic context from query logs is included).
2. **Hybrid Lexical + Dense Bridging (`LLMs4OL` 2025/2026 Findings):** Pure exact-token BM25 + token posting lists fail whenever documents and SQL schemas use non-overlapping synonyms (`Subscriber` vs. `CUST_ID`, `Work Order` vs. `AUFNR`) or different natural languages. Pairing Open-DV's fast local BM25 + subtoken scorers with a compact local embedding model (e.g., multilingual BGE/E5 quantized on CPU) inside the existing `calibration.py` channel framework adds semantic recall without breaking calibration transparency—provided dense similarity enters as a bounded channel with `sigma_disagree` tracking, never raw cosine thresholding.

### 1.4 Competency-Question (`CQ2Onto`) Test-Driven Ontology Engineering

Following 2024–2026 multi-agent ontology literature (*CQ4OE*, *MASEO*, *LLMs4OL 2026*), **Competency Questions (CQs)** turn ontology discovery from open-ended prose summarization into **Test-Driven Ontology Development**:
1. A **Domain Analyst Agent** mines ingested documents, query logs, and table summaries to generate concrete **Competency Questions** (e.g., *"Which institutional filers experienced a hard ESG carbon breach above threshold while holding an inverted yield curve regime?"* or *"Which attending vs. admitting physicians treated a patient encounter across hospital transfers?"*).
2. An **Ontologist Agent** constructs/refines **Graph A** (`Kind`, `Relator`, `Role`, `Quality`, `Enumeration`) using formal OWL/LinkML primitives.
3. An **Auditor Agent** executes a deterministic **CQ-Coverage Check** verifying that every accepted CQ resolves cleanly onto a connected subgraph path of Concepts, Attributes, Enumerations, and Relationships inside Graph A. Disconnected "orphan islands" or ungrounded concepts fail the test before Stage 3 modeling begins.

### 1.5 Open Discovery Findings & Future Enhancements

Our audit of `src/opendv/grounding/`, `sources/`, and `service/workflows/` identifies the remaining open discovery gaps for future phases:

| Gap / Finding | Code Location | Root Cause | Planned Remedy |
| :--- | :--- | :--- | :--- |
| **Cross-shard Phase-A amnesia** | `_glossary_bootstrap.py:202-308`, `_discovery_progress.py:324` | Shards `2..N` never receive `term_id` summaries created by shards `1..k-1`, causing duplicate entities and broken cross-shard refs | Maintain and inject compact `accumulated_terms` (`term_id`, `label`, `kind`) incrementally across shards |
| **Blind bootstrap & rerank packets** | `BootstrapShardColumn` (`grounding_packets.py:24-35`), `_grounding_reranker.py:88-89` | Non-PII `observed_enum_values`, `distinct_ratio`, `surrogate_kind`, and sibling/FK context are stripped even for safe columns | Preserve safe non-PII `observed_enum_values` (`pii_suppressed == False`), `distinct_ratio`, and `1`-hop FK neighbors |
| **Clustering ignores containment** | `sources/clustering.py:214-228` | `cluster_tables` only unions declared `col.fk_ref`, missing empirical `containment_overlaps` on FK-less lakes/ERPs | Include admitted high-confidence `containment_overlaps` edges in `cluster_tables` |
| **Contradictions ignore containment** | `_doc_contradictions.py:114` | `containment_overlaps` parameter is explicitly discarded (`_ = containment_overlaps`) | Add Check 6 verifying prose join/cardinality claims against `containment_overlaps` |
| **Multiple inheritance & relations unused** | `models/grounding_ext.py`, `providers/glossary/knowledge_source.py:403` | `GlossaryKnowledgeSource` ignores `table_context`, `structural_patterns`, and lacks `disjoint_with`/`inverse_of`; `Concept` uses single `parent_concept_uri` while SPI `KnowledgeItem.parent_ids` already accepts `list[str]` | Wire `parent_ids: list[str]`, `disjoint_with`, `inverse_of`, and `table_context` alignment directly inside `GlossaryKnowledgeSource` |
| **Cryptic ERP & non-English misses** | `_calibration_helpers.py:54`, `_desc_recall.py:24,44-47`, `containment.py:268` | ASCII-only regexes, `_OPAQUE_RE` missing SAP 4–6 char codes (`KUNNR`, `BUKRS`), `type_family` rejecting `CHAR(10)` `'0000100042'` vs `INT` `100042`, and description-rescue cap at `[0.52, 0.62]` | Add Unicode-aware tokenization (`\w` Unicode), catalog-metadata heuristic for opaque codes, zero-padded numeric canonicalization in containment, and enterprise catalog extractors (`ALL_COL_COMMENTS`, SAP `DD03L`/`DD04T`, Postgres/Snowflake) |

---

## Part 2: Generalizing Ontology Discovery & Modeling to ANY Domain

### 2.1 Why Finance-Hardcoded Heuristics Fail Elsewhere

Open-DV's codebase audit provides a textbook illustration of subtle domain coupling inside a nominally general platform:
- **Domain-Skewed Pattern Validators (`grounding/structured/validators.py:172-186`):** `8` of `13` built-in validators are financial (`cusip`, `iso_6166_isin`, `iso_17442_lei`, `sedol`, `iban`, `aba_routing`, `swift_bic`, `figi`). Healthcare, Manufacturing, Telecom, and Retail have **zero** built-in standard pattern validators (`NPI`, `ICD-10`, `GTIN/EAN`, `VIN`, `E.164`, `IMEI`, `UUIDv7`, `YYYYMMDD`).
- **Finance-Skewed Role & Metric Heuristics (`_candidate_inputs.py:17-29`, `steward_context.py:34-65, 284-295`):** `FOREIGN_ROLE_PREFIXES` contains `9/11` finance roles (`custodian_`, `counterparty_`, `issuer_`, `broker_`, `prime_`); `detect_paired_columns` checks FIBO class names (`MonetaryAmount`, `CurrencyIdentifier`); `_AMT_TOKS` matches `nav`, `notional`, `bps`, `shares` while missing universal `quantity + unit_of_measure` pairs (`dosage`+`dose_unit`, `weight`+`uom`, `energy`+`kwh`).
- **Mismatched Parametric Calibration (`providers/glossary/knowledge_source.py:59-73`):** `GlossaryKnowledgeSource` copies `fibo_calibration.json` weights—fitted on SEC EDGAR, GLEIF, FDIC, and ISDA financial strata—verbatim for arbitrary YAML glossaries while stamping `calibration_mode="empirical_calibrated"`.
- **Stage-3 Hardcoded Financial Allowlists (`_v6b_vault_ap.py`, `horizon.py`):** `_KNOWN_STANDARD_ENTITY_IDS` and Tier-1 BK exemptions hardcode financial codes while missing clinical, GS1/industrial, and telco standard identifiers.

### 2.2 Four-Tier Pluggable Domain Architecture

To generalize cleanly to **any** enterprise vertical without sacrificing precision on financial data, decompose domain knowledge across four strictly layered registries:

```mermaid
flowchart LR
    L0["Layer 0: Universal Foundational Core (UFO/OntoUML + ISO/Temporal/UOM/PII/Geo)"] --> L1["Layer 1: LinkML / OWL / SKOS Pack Compiler (JCS JSON + SHA-256)"]
    L1 --> L2["Layer 2: Pluggable Vertical Domain Packs (FIBO | FHIR/OMOP | ISA-95/GS1 | TM Forum | Schema.org)"]
    L2 --> L3["Layer 3: Distribution-Free Conformal Calibration + Active Learning Loop"]
```

| Layer / Domain Pack | Foundational Anchors | Key Standard Identifiers & Validators | Native Data & Temporal Patterns |
| :--- | :--- | :--- | :--- |
| **Finance / Asset Mgmt** *(FIBO)* | `LegalEntity`, `FinancialInstrument`, `Contract`, `Position` | `CUSIP`, `ISIN`, `LEI`, `SEDOL`, `FIGI`, `IBAN`, `SWIFT BIC`, `ABA` | Multi-currency `MonetaryAmount + ISO-4217`, trade vs. settlement bi-temporality |
| **Healthcare / Life Sciences** *(FHIR / OMOP / SNOMED)* | `Patient`, `Practitioner`, `Encounter`, `Observation`, `MedicationRequest` | `NPI` (Luhn), `ICD-10-CM`, `CPT`, `LOINC`, `SNOMED-CT`, `NDC`, `RxNorm`, `MRN` | Nested FHIR resource arrays, `authored_at` vs. `recorded_at` vs. `[valid_from, valid_to]`, HIPAA PII (`ssn`, `dob`, `mrn`) |
| **Manufacturing & Supply Chain** *(ISA-95 / GS1)* | `MaterialLot`, `Part`, `WorkOrder`, `Equipment`, `Shipment` | `GTIN`/`EAN`/`UPC` (GS1 check digit), `SSCC`, `VIN` (check digit), `GLN`, `DUNS`, `HS/UNSPSC` | Recursive multi-level **BOM hierarchies**, lot traceability (`hal_*`), `qty + UNECE UOM`, PLC telemetry |
| **Telecommunications** *(TM Forum SID)* | `Subscriber`, `Service`, `NetworkElement`, `UsageEvent`, `Invoice` | `E.164`, `IMEI` (Luhn), `IMSI`, `ICCID`, `MAC`, `IPv4/IPv6/CIDR` | High-velocity Call/Data Detail Records (`t_lnk_*` partition-aligned), dynamic SLA rating |
| **Retail / B2B SaaS** *(Schema.org / Stripe-like)* | `Customer`, `Order`, `Subscription`, `Product`, `PaymentIntent` | `UUIDv7`, `ULID`, `ISO-8601`, `BCP-47` locale, `JSON` webhooks, `SKU` | Append-only SaaS webhook JSON payloads, trial/churn lifecycle phases, `COALESCE` CRM+ERP survivorship |
| **Cold-Start Legacy ERP** *(SAP / Oracle / Mainframe)* | Inferred via `FastRFD` + `AIND` + Query Logs + Catalog Extraction | `SAP DATS (YYYYMMDD)`, zero-padded `CHAR(10)` client/company keys, Unix epochs | Cryptic 4–6 char column codes (`MANDT`, `BUKRS`, `KUNNR`, `VBELN`), DB data-dictionary joins (`DD03L`, `ALL_COL_COMMENTS`) |

#### Replacing Domain-Fitted Calibration with Conformal Prediction + Active Learning
In a brand-new domain (Healthcare, Manufacturing, Telecom), pre-fitting Logit-Normal calibration curves (`fibo_calibration.json`) on 190 financial strata is invalid. **Split / Adaptive Conformal Prediction (CP)** combined with **inconsistency-driven Active Learning** solves uncertainty quantification with **zero parametric domain assumptions**:
- **How it works:** Instead of trusting uncalibrated softmax `point >= 0.65` from borrowed financial weights, compute a nonconformity score across multi-channel evidence (BM25 + dense + pattern + anchor + containment) and output a **Conformal Prediction Set** $\mathcal{C}(x) \subseteq \mathcal{Y} \cup \{\varnothing_{\text{no-match}}\}$ with finite-sample error guarantee $\mathbb{P}(y^* \in \mathcal{C}(x)) \ge 1 - \alpha$:
  - **Singleton Match ($\mathcal{C}(x) = \{y_c\}$):** Auto-accept (`MATCHED`).
  - **Singleton Null ($\mathcal{C}(x) = \{\varnothing\}$):** Cleanly `NO_MATCH` (route to empirical Concept projection).
  - **Multi-Element Set ($\lvert \mathcal{C}(x) \rvert > 1$):** Escalate *only* the ambiguous candidates inside $\mathcal{C}(x)$ to the human steward as a crisp multiple-choice card (`Active Learning`).
- **Continuous Calibration Exchangeability:** Every human steward decision feeds back into a lightweight domain-local calibration buffer, shrinking future prediction set sizes within the first 20–50 reviewed columns while preserving $(1 - \alpha)$ coverage.

### 2.3 Supporting Modern Non-Flat, Streaming & Hierarchical Data Shapes

Generalizing beyond flat SQLite/Parquet batch financial tables requires three concrete Data Vault IR upgrades:
1. **Nested Semi-Structured Types (`StructType` + Zone-1 Projections):** Add `StructType` (alongside existing `ArrayType`/`MapType`) and fix `map_sql_to_portable_type` (`vault_ir.py:82-109`) so `STRUCT<...>`, `ARRAY<...>`, and `MAP<...>` parse cleanly rather than falling through to `UTF8_STRING`. Support declarative Zone-1 `UNNEST` / `LATERAL FLATTEN` / JSON-path extractors so nested arrays (e.g., FHIR `Observation.component[]`, SaaS order line items) become Multi-Active Satellites or child Links automatically.
2. **Event Streams & IoT Telemetry:** Populate `PhysicalLayoutHints.partition_grain` (currently never populated in `verifier/`), add append-only non-historized Telemetry Satellite support, and replace prefix-based write-amp guessing (`_sat_volatility.py`) with observed batch/stream arrival statistics.
3. **Recursive Hierarchies & Link-PITs:** Extend `BridgeSpec` beyond fixed linear hops to generate **recursive CTE BOM bridges** (`WITH RECURSIVE`), inspect same-Hub self-referential data cycles in `DuckDBProver` (fixing `DV-STR-014`'s `p0.hub_name != p1.hub_name` blind spot), and support **Link-PITs** so Links with multiple Effectivity/Attribute Satellites avoid join fan-out.

---

## Part 3: Improving Data Vault 2.0 Modeling & Bidirectional Alignment

### 3.1 Closing the Forward Alignment Gap (`Graph A -> Graph C`)

The single most important modeling finding from our audit is **asymmetric verification**: Open-DV checks `Graph C -> Graph A` (every physical Hub in the Vault maps back to a Graph A Concept), **but never checks `Graph A -> Graph C`**. As a result, semantic loss between agreed ontology design and physical warehouse DDL can pass every deterministic check silently.

We specify a **Deterministic Bidirectional Alignment Verifier (`V1b`)** that closes the bijection between Semantic Graph A and Physical Vault Graph C:

| Graph A Semantic Element | Required Realization in Graph C (`VaultIR`) | Exception / Waiver Condition | What It Prevents |
| :--- | :--- | :--- | :--- |
| **`CanonicalBusinessConcept`** | $\ge 1$ active `HubSpec` bound to that `concept_uri` | Explicit human-signed `ConceptExclusionWaiver` or `planned_deferral` | LLM silently absorbing an entire entity (`Carrier` or `ProxyBallot`) into another table's Satellite |
| **`OntologyRelationship`** (`Relator` / `Role`) | `LinkSpec` with matching participant `concept_uri`s, `role_name`s, `link_kind`, and `link_attributes` | Explicitly deferred link in Decision Ledger | Missing Links, inverted driving keys, or dropped role distinction (`Attending` vs. `Admitting`) |
| **`OntologyEnumeration`** | `RefTableSpec` (`ref_*`) + parent Satellite attribute carrying `enum_uri` | Explicit inline non-lookup preference | Enum values left stranded in raw Satellites without referential lookup tables |
| **`ConceptAttribute` (`is_pii=True`)** & **`governance_tags`** | Dedicated `sat_kind="PII"` Satellite (`sat_*_pii`), excluded from Zone-4 `information_mart` views | None (non-waivable) | Document-enriched PII discovery (e.g., `stewardship_officer_email`) getting lost before Stage 3 |
| **`key_authority_tier` & `bkcc_default`** | Matching `CertifiedHubSpec.key_tier` & `bkcc_value` / `bkcc_col` (respecting `SAL` crosswalks on locked Hubs) | Signed tier-override waiver | Silent downgrade of `GLOBAL` passive integration into siloed source-specific `bkcc`s (splitting `CUST-1001`) |
| **`temporal_role`** (`valid_time`, `transaction_time`, `bitemporal`, `cdc_log`) | Matching `is_bitemporal`, `applied_dts_col`, or `esat_*` interval tracking | Explicit steward confirmation | Reliance on fragile English column name suffixes (`updated_at`, `event_dts`) |

### 3.2 Coherent Sharded Synthesis at Enterprise Scale

Enterprise databases (100–500+ tables) require sharding (`modeling/_sharding.py`). With composite BK order preservation, strict `sat_kind` precedence, boundary-neighbor halo filtering, and frozen shared-hub enforcement in place, two architectural sharding improvements remain open:
1. **Replace Unweighted Connected-Component Linear Slicing:** In real ERPs, core entities (`Customer`, `Order`, `Material`) pull most tables into one giant connected component, which naive linear slicing cuts arbitrarily (`__part01`/`__part02`), breaking FK locality. Use **weighted modularity / min-cut community detection around high-degree anchor Hubs** while replicating read-only `1`-hop boundary Hub contracts into adjacent shards.
2. **Add a Post-Merge Global Reconciliation Pass:** Since `DraftShardIR` currently omits `bridges` and shards cannot inspect external `cluster_tables`, run a lightweight global pass **after** shard merge to synthesize cross-shard `DraftBridgeSpec`s, `SAME_AS` (`sal_*`) crosswalks, and Zone-4 multi-source survivorship plans against the complete merged Vault graph.

### 3.3 Expressive Business Vault (Zone 3) & Analytical Readiness

Currently, Zone 3 (`_l1_z3_builders.py`) stops at `PIT`, static linear `Bridge`, `sal_*`, and `ESAT_INTERVALS`, while Zone 4 (`vw_*_current`) only emits static source-priority `COALESCE` survivorship with `PredicateLeaf` limited to `EQ`/`IS_NOT_NULL`. Expanding the Business Vault IR unlocks true enterprise analytical modeling:
- **Computed Business Satellites (BVS):** Declarative derived metrics, currency normalizations (`amount * fx_rate`), and soft business rules linked cleanly back to parent Hubs/Links with lineage.
- **Granular Survivorship Policies:** Attribute-level survivorship (`newest_non_null`, `highest_trust_source`, `consensus_vote`) instead of table-global static source priority.
- **Physical BK Type Fidelity:** Preserve native `INT64`, `DATE32`, or composite types on `HubSpec` key columns where appropriate (for query indexing) rather than forcing all physical Hub columns to `UTF8_STRING` inside `promote_draft_to_certified` (`_l1_promote.py:96`), while keeping canonical UTF-8 length-prefixed `SHA-256` inside hash keys.

---

## Part 4: Next-Generation Formal, Empirical & Anti-Sycophancy Verification

The strongest assurance comes from **defense in depth**: static formal proofs catch invariant & evolution bugs universally across all possible inputs, empirical sandboxes catch real dirty-data & SQL execution errors, metamorphic relations catch logic drift without ground-truth oracles, and cross-family judges audit semantic intent without rubber-stamping.

```mermaid
flowchart TD
    IR["Candidate Vault IR + Graph A"] --> L1["Layer 1: Formal Solver Gate (Graph A<->C Bijection, SHACL/OWL, Ordered V5 Locks, Z3 Compatibility)"]
    L1 -->|"Passes Static Invariants"| L2["Layer 2: Hardened DuckDB Sandbox (Unmasked Keyspace RI, Digest Sketch >5k RI, Dirty Data, Retroactive Bi-Temporal)"]
    L2 -->|"Passes Execution Proofs"| L3["Layer 3: Metamorphic & Competency-Question Suite (Ordering/Alias Invariance + Executable CQ2SQL)"]
    L3 -->|"Zero Counterexamples"| L4["Layer 4: Anti-Sycophancy M-MAD Critics (Complete Un-Truncated IR, Anchored Subscores, Cross-Provider Judge)"]
    L4 -->|"Converged Energy = 0"| OUT["Certified & Evolution-Locked Warehouse Artifacts"]
```

### 4.1 Layer 1: Formal Structural & Evolution Verification (`SMT` / `Datalog` / `SHACL`)

1. **Ordered & Metadata-Complete Wave Evolution Locks (`V5`):** Fix `build_evolution_lock_from_certified` (`v2_5_gates.py:55-62`) so Wave-1 `EvolutionLockSpec` locks **ordered tuples** of composite Hub BKs, ordered `(hub_name, role_name, fk_col_name)` Link participant tuples, `key_tier`, `bkcc_value`/`bkcc_col`, `degenerate_keys`, `driving_keys`, and `applied_dts_col`. Any reordering or metadata mutation silently shifts `SHA-256` hash keys and must fail `V5` closed.
2. **Type- and Distribution-Aware Drift Inference (`Alg A.9a`):** Require logical type compatibility *and* salted value overlap (or steward sign-off) before auto-aliasing dropped-to-added columns on name similarity (`>= 0.85`).
3. **SMT / SHACL Equivalence Checks:** Compile Zone-3/Zone-4 view rewrites and Wave migrations into lightweight **Z3** / **Datalog** rules (similar to VLDB's *Horizon* framework) to verify relational key preservation, acyclicity of self-referencing `hal_*` / `sal_*` graphs, and backward compatibility of Mart schemas prior to DDL execution.

### 4.2 Layer 2: Hardened Empirical Execution Prover (`DuckDBProver`)

Close four concrete proving blind spots:
1. **Eliminate Pass-1 Synthetic RI Masking:** Gate `seed_pass1_hub_rows_from_edges` (`_row_insert.py:191-274`) or add an **unseeded synthetic RI probe** so Link foreign keys hashing incompatible keyspaces (e.g., surrogate FK IDs against natural Hub BKs) immediately fail `DV-DYN-007` instead of silently seeding matching fake Hub keys.
2. **Solve the `> 5,000`-Row `SKIPPED_PARTIAL_SAMPLE` Ceiling via Digest-Backed RI:** Instead of skipping all cross-table RI checks whenever a source exceeds `5,000` cached rows, carry compact salted **`target_key_digests` / Theta or Bloom filters** computed during Stage-1 local host profiling directly into DuckDB Pass 2 to check empirical Link-to-Hub containment even on multi-million-row enterprise tables without exceeding the `512MB` sandbox.
3. **Retroactive & Out-of-Order Bi-Temporal Stress Testing:** Upgrade `probe_batch4_bitemporal` (`_batch_probes.py`) beyond forward `+31d` tests to execute **backdated / late-arriving data** (`applied_dts_t2 < applied_dts_t1` arriving at `load_dts_t2 > load_dts_t1`) and same-`applied_dts` restatement tie-breaking across `esat_*`, `vw_*_intervals`, and `pit_*`.
4. **Dirty-Data Stress Harness:** Inject synthetic edge batches probing partial-NULL composite BKs, trailing whitespace / mixed casing parity (`' aapl '` vs `'AAPL'`), `''` vs `NULL` parity, timezone-naive vs UTC timestamp offsets, and intra-batch duplicate records without explicit deduplication order.
5. **Composite CDK & Semantic Effective-Time Ordering:** Extend `_dyn_sat_hints.py` (`find_candidate_cdk`) to discover **composite** Multi-Active child keys (e.g., `(claim_seq, line_sub_seq)`) and rank explicit business effective dates (`effective_from`, `valid_at`, `applied_dts`) strictly *ahead* of technical CDC ingestion timestamps (`updated_at`, `modified_at`) when diagnosing grain collisions.

### 4.3 Layer 3: Metamorphic SQL Testing & Executable `CQ2SQL` Validation

Because enterprise onboarding has no ground-truth target warehouse schema to diff against (the *oracle problem*), combine two oracle-free empirical tests:
1. **Metamorphic Relations (`SQLHD` / `MRSQLGen`, 2025–2026):** Run invariance perturbations inside DuckDB Pass 1:
   - *Row-Order & Batch-Chunking Invariance:* Feeding rows sorted vs. shuffled, or 1 bulk load vs. 3 incremental mini-batches, **must** yield identical `Raw Vault` unique Hub/Link sets and identical Zone-4 `vw_*_current` results.
   - *Idempotent Replay Invariance:* Re-loading identical source batches must produce `0` net changes in `vw_*_current` and zero duplicate hash-diffs in Satellites.
   - *Alias/Col-Order Permutation:* Permuting `DraftField` declaration order inside IR must produce **bit-for-bit identical `hash_diff`** under `DV-COL-008` canonical sorting.
2. **Executable Competency Questions (`CQ2SQL`):** Translate the Stage-2 Competency Questions into executable SQL queries over the compiled Zone-3/Zone-4 DuckDB views (`information_mart.*`, `business_vault.*`). Proving that every business question compiles cleanly without Cartesian join explosions or missing attributes validates **end-to-end semantic usefulness**—bridging ontology discovery all the way to analytics.

### 4.4 Layer 4: Anti-Sycophancy Multi-Dimensional Critics (`M-MAD`)

Recent 2025–2026 LLM-as-a-Judge research highlights two major vulnerabilities: **Identity Bias / Sycophancy** (critics rubber-stamping models from the same provider family or following persuasive self-rationalizations) and **Evaluation Blindness** from truncated context. The remaining open critic gaps in `V7`/`V8` are:

| Open Gap in Open-DV `V7`/`V8` | Codebase Finding | Architectural Remedy |
| :--- | :--- | :--- |
| **Scale truncation blindness** | `_finalize_critic` (`modeling/prompts.py:282-329`) caps summary at `150` then `80` entities; tail entities are unseen yet can score `>= 95` | Partition critic review along **1-hop Hub-cluster neighborhoods** so 100% of entities are audited on large schemas |
| **Unanchored scalar scores** | `SemanticCriticVerdict.score` returns a single `0..100` integer with no structured rubric | Replace with **Multi-Dimensional Anchored Subscores** (`M-MAD`: Entity/Grain Fidelity, Role/Link Semantics, Temporal/CDC Rigor, Privacy/Governance, Analytical CQ Readiness) with deterministic floor gating per axis |
| **Same-family sycophancy** | `MODEL_TIER_DEFAULTS` (`modeling/ports.py:25-42`) pairs worker and critic inside the same provider family, risking soft waiver rubber-stamping | Enforce **Cross-Provider-Family Critic Pairing** + **Response Anonymization** (strip model authorship and force explicit adversarial *Steelman vs. Counterexample* justification before approving any `V6b` waiver) |

---

## Part 5: Prioritized Roadmap & Cross-Domain Evaluation Framework

### 5.1 Forward Phased Implementation Roadmap

| Phase | Scope & Deliverables | Addresses Codebase Gaps | Risk & Effort | Primary Success Signal |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 1: Forward Alignment & Prover/Critic Hardening** | 1. Add deterministic Forward Ontology Alignment Gate `V1b` (`Graph A -> Graph C`)<br>2. Harden `V5` `EvolutionLockSpec` (ordered tuples + `bkcc_*` + `applied_dts_col` + `A.9a` type check)<br>3. Fix Pass-1 RI masking & add digest-backed `>5k` RI, retroactive bi-temporal, and dirty-data probes to DuckDBProver<br>4. Convert `V7` to M-MAD anchored subscores + cross-provider critic pairing + per-cluster >80-entity review | Closes silent concept/link/PII drop, Wave-2 silent hash drift, prover false negatives, and critic sycophancy | **Medium effort / High safety ROI** | Zero silent dropped Concepts/Links/PII; 100% synthetic injection detection on dirty/retroactive/Wave-2 test suites |
| **Phase 2: True Cross-Domain Generalization** | 1. Extract hardcoded finance validators/roles/UOM/Tier-1 IDs into versioned **Domain Packs**<br>2. Generalize `vendor_fibo.py` into a **LinkML / OWL / SKOS Pack Compiler** (FHIR/OMOP, ISA-95/GS1, TM Forum SID, Schema.org)<br>3. Upgrade `GlossaryKnowledgeSource` (`table_context`, `structural_patterns`, `parent_ids: list[str]`, `disjoint_with`/`inverse_of`)<br>4. Pass `accumulated_terms` & safe `observed_enum_values` across Phase-A shards/reranker<br>5. Add `StructType`, declarative Zone-1 `UNNEST`/JSON-path, Link-PITs, and recursive BOM bridges | Unlocks Healthcare, Manufacturing, Telecom, Retail/SaaS, and non-English/cryptic ERPs natively | **Medium-High effort / Strategic multiplier** | Near-parity F1 on non-financial benchmarks vs. FIBO without domain-specific Python code changes |
| **Phase 3: Next-Gen Discovery, Calibration & Formal Oracles** | 1. Integrate **`FastRFD` + `AIND`** approximate dependency discovery ahead of Concept discovery & wide-table decomposition<br>2. Add **SQL Query-Log Mining** + hybrid local dense/lexical retrieval + SAP/Oracle catalog extractors<br>3. Replace borrowed financial calibration with **Split Conformal Prediction + Active Learning** on cold-start domains<br>4. Add **Competency Questions (`CQ2Onto -> CQ2SQL`)** + Metamorphic DuckDB testing + Business Vault derived rules (`BusinessRuleSatSpec`) | Automates empirical grain decomposition, institution-specific semantics, calibrated uncertainty, and end-to-end analytical proof | **High effort / Research frontier** | Empirically calibrated coverage ($\ge 1 - \alpha$) with lower steward interrupt burden; $> 90\%$ end-to-end `CQ2SQL` execution pass rate |

### 5.2 Multi-Domain Benchmark & Evaluation Matrix

To prevent future regressions toward Asset Management overfitting, every discovery and modeling upgrade should be gated against a **five-domain benchmark suite**:

1. **Asset Management (`FIBO`):** `ibor_db` + `am_esg_stewardship_proxy` + `wave2_eu_custody_lei_and_drift` + custody PDFs *(existing baseline)*.
2. **Healthcare Clinical (`FHIR / OMOP / EHR`):** `pat_mstr`, `enc_hdr`, nested FHIR `Observation` JSON/Parquet, role-playing `att_phys_id`/`adm_phys_id`, `NPI`/`ICD-10`/`LOINC`, HIPAA PII isolation, and retroactive claim restatements.
3. **Industrial Manufacturing (`ISA-95 / GS1`):** Multi-level recursive Bill-of-Materials (`hal_*` + BOM cycles), `GTIN`/`VIN`/lot-number tracking, `qty + UOM` columns, and IoT machine-telemetry streams.
4. **Telecom / B2B SaaS (`TM Forum / Nested JSON`):** Semi-structured webhook JSON payloads, `E.164`/`IMEI`/`UUIDv7`, high-velocity usage events, and cross-system `CRM <-> Billing` survivorship conflicts.
5. **Cryptic Legacy ERP (`SAP-like / Multilingual`):** Abbreviated/non-English headers (`MANDT`, `BUKRS`, `KUNNR`, `AUFNR`), zero-padded numeric vs. integer join keys, missing DDL foreign keys, data-dictionary spreadsheets, and synthetic historical SQL query logs.

| Metric | Definition | Target Gate |
| :--- | :--- | :--- |
| **Graph A Discovery F1** | Precision/Recall of Concepts (Kinds), Relationships (Relators/Roles), Enumerations, and PII flags vs. gold models | $\ge 0.90$ across all 5 domains (not just FIBO) |
| **Forward Alignment Rate (`Graph A -> Graph C`)** | Percentage of Graph A Concepts, Relationships, PII flags, Key Tiers, and Temporal roles faithfully realized in Graph C | **`100%`** deterministic compliance (via Gate `V1b`) |
| **Conformal Coverage vs. Interrupt Rate** | Fraction of true mappings covered by $\mathcal{C}(x)$ at $\alpha = 0.05$ vs. fraction of columns escalated to stewards | $\ge 95\%$ empirical coverage with $\le 15\%$ steward escalation rate |
| **Prover Fault Detection Recall** | Detection rate across injected keyspace mismatches, retroactive late arrivals, composite BK corruption, and Wave-2 hash drift | `100%` catch rate in DuckDB + `V5` + Metamorphic suite |
| **Critic Sycophancy Rate (`IBC`)** | Frequency of critic approving flawed `V6b` waivers or missing tail entities (>80 tables) across anonymized cross-family re-runs | $< 2\%$ waiver approval on deliberate anti-patterns |
| **End-to-End `CQ2SQL` Pass Rate** | Fraction of domain Competency Questions compiling & executing cleanly against Zone-3/Zone-4 marts without fan-out | $\ge 95\%$ analytical execution success |

---

## References & Knowledge Sources

- **Codebase Audits (`open-dv`):**
  - Ontology & Grounding: `src/opendv/grounding/`, `src/opendv/sources/`, `src/opendv/models/{ontology,grounding_ext,grounding_packets,grounding_spi}.py`, `src/opendv/service/workflows/{_glossary_bootstrap,_grounding_orchestrator,_grounding_reranker,_doc_contradictions}.py`.
  - Modeling, Verifiers & Prover: `src/opendv/modeling/{engine,prompts,_sharding,_sharding_helpers,critics,horizon,ports}.py`, `src/opendv/verifier/{l1_codemods,v1_structure,_v1_dag_rules,_v1_bridge_rules,_v5_evolution,v6b_antipatterns,_v6b_vault_ap}.py`, `src/opendv/storage/prover/{duckdb_prover,edge_batches,_real_data_prover,_batch_probes,_row_insert,_dyn_sat_hints}.py`.
- **External Research Literature (2024–2026):**
  - *Ontology Learning & CQs:* LLMs4OL (ISWC 2024–2026 Text2Onto & generator-discriminator reuse tasks); CQ-driven multi-agent ontology engineering (*CQ4OE*, *MASEO*, LinkML + OWL + SHACL pipelines).
  - *Conceptual Modeling & Relational Translation:* Unified Foundational Ontology (UFO) / OntoUML (*Tonto*, *RIGOR*) and Enterprise Domain Packs (FIBO, HL7 FHIR / OMOP, ISA-95 / GS1, TM Forum SID, Schema.org).
  - *Dependency Discovery & Workload Mining:* *FastRFD* (PVLDB 2025 relaxed FDs), *AIND* (PVLDB 2024 approximate inclusion dependencies), *TIDE* (table decomposition), SQL query-log mining for semantic layers.
  - *Calibration, Formal Verification & Critics:* Conformal Prediction & inconsistency-driven active learning for schema matching; SMT/Z3 (*Horizon* migration checks, VLDB) + Datalog + Metamorphic SQL testing (*SQLHD*, *MRSQLGen*); *M-MAD* multidimensional judges, response anonymization, and Identity Bias Coefficient (`IBC`) mitigation for debate sycophancy.
