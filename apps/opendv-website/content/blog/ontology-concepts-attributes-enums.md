# Part 1: Concepts, Attributes, Enumerations & Links — Modeling Business Meaning Before SQL

Ask an unguarded LLM to "design a Data Vault from these CSVs," and it reliably makes one of two symmetrical mistakes. Either it clones every physical source table 1:1 into raw-looking Hubs—rebuilding operational silos inside the warehouse—or it promotes every lookup code (`exchange`, `breach_severity`, `svc_cd`) into a standalone Hub table, turning tiny code lists into warehouse write-hotspot bottlenecks.

The architectural fix happens **one layer above SQL**. Before emitting a single `CREATE TABLE` statement or warehouse Hub/Link/Satellite schema, Open-DV builds a target-neutral **Semantic Ontology (Graph A)** separated cleanly from **Physical Source Graphs (Graph B)** and the downstream **Physical Warehouse Vault (Graph C)** [\[1\]](#note-1-three-graph-separation-contract). Inside Graph A, every piece of meaning discovered across tables and documents is routed into one of four durable building blocks: **Concept**, **Attribute**, **Enumeration**, or **Relationship (including role-playing Links)**.

![From Raw Source Tables to Graph A: The 4-Way Semantic Router across Asset Management and Healthcare EHR](/images/blog/ontology-concepts-attributes-enums/concept-attribute-enum-rubric.svg "Part 1: Route raw source columns into Concepts, Attributes, Enumerations, and Relationships before generating warehouse SQL.")

## 1. The Running Dataset: Real Tables, Real Traps

Throughout this four-part series, we will trace a concrete **Asset Management (SEC 13F & ESG)** benchmark alongside contrasting feeds across **Healthcare EHR (`pat_mstr`, `enc_hdr`, `rx_ord`)**, **ISA-95/GS1 Manufacturing**, **TM Forum SID Telecom**, and **cryptic SAP ERP**. Comparing multiple industries shows how the exact same conceptual pipeline generalizes across `6` pluggable Layer-1 domain packs and `5` compiled industry reference packs (`FIBO`, `FHIR/OMOP`, `ISA-95/GS1`, `TMF SID`, `Schema.org B2B`)—handling both rich standard taxonomies and cryptic legacy schemas with zero hardcoded domain hacks [\[4\]](#note-4-pluggable-domain-packs-reference-packs-and-competency-questions).

Look at representative rows and structural traps from the Asset Management benchmark:

| Source Table (`source:table`) | Rows × Cols | Sample Values | Structural Modeling Trap |
| :--- | :---: | :--- | :--- |
| **`ibor_db:holdings_13f`** | `20 × 8` | `holding_id=HLD_BRK_001`, `filer_cik=0001067983`, `cusip=037833100`, `ticker=AAPL`, `shares=300000000`, `investment_discretion=SOLE` | `filer_cik` (`0001067983`, Berkshire) identifies the **asset manager**, not the company issued in `issuers`; `investment_discretion` is a closed code (`SOLE`). |
| **`ibor_db:issuers`** | `50 × 4` | `cik=0000320193`, `ticker=AAPL`, `company_name=Apple Inc.`, `exchange=NASDAQ` | `cik` (`0000320193`, Apple) shares numeric formatting with `holdings_13f.filer_cik`, creating a false-merge hazard; `exchange` takes only `{NASDAQ, NYSE}`. |
| **`ibor_db:securities`** | `62 × 4` | `ticker=AAPL`, `cik=0000320193`, `cusip=037833100`, `security_type=COMMON_STOCK` | `100%` overlap with `issuers.cik` and `issuers.ticker` cleanly links traded instruments back to their issuing companies. |
| **`ibor_db:yield_curves`** | `32 × 6` | `curve_id=CURVE_2024-01-02`, `rate_2y=3.7`, `rate_10y=3.95`, `spread_10y_2y=0.25` | Zero foreign keys connect Treasury rates to equity tables; only prose policy documents explain how yield inversions affect margin haircuts. |
| **`esg_proxy:am_esg_stewardship_proxy`** | `30 × 31` | `esg_rating_id=ESG_AAPL_MSCI_ESG_2024`, `carbon_disclosure_id=CARB_AAPL_FY2023`, `proxy_ballot_id=PRX_AAPL_2024_01`, `breach_severity=HARD_BREACH` | **Wide multi-entity table (`31` columns):** packs ESG Ratings, Carbon Disclosures, Proxy Ballots, and Mandate Breaches into one denormalized export. |

Meanwhile, in the **Healthcare EHR** scenario, feeds such as `pat_mstr`, `enc_hdr`, and `rx_ord` arrive with cryptic legacy columns (`col_04`, `svc_cd ∈ {1, 2, 3}`), composite facility keys `(fac_id, mrn)`, regulated PII (`ssn`, `dob`, `patient_email`), and dual physician foreign keys (`att_phys_id` for Attending and `adm_phys_id` for Admitting).

> [!IMPORTANT]
> **Why 1:1 Table-to-Hub Modeling Breaks Immediately:** Mapping one Hub per table would either collide Berkshire's `filer_cik` with Apple's `cik`, trap three separate business entities inside one 31-column ESG Hub, promote `exchange` (`2` values) into a noisy Hub, or duplicate Patient/Physician identity across every hospital system.

## 2. The Four Building Blocks of Graph A

To decide where any noun or column belongs before writing SQL, evaluate two architectural questions: **Does it possess an independent business identity and lifecycle?** and **How do its actual values distribute across rows?**

| Semantic Building Block | Downstream Role | Architectural Litmus Test | Asset Management & Healthcare Examples |
| :--- | :--- | :--- | :--- |
| **Concept** | Business Entity (Hub) | Core domain noun with a natural business key, high uniqueness, and shared identity across systems. | `Issuer` (`cik`), `Security` (`cusip`), `InstitutionalFiler` (`filer_cik`), `Patient` (`mrn`), `Physician` (`npi`). |
| **Attribute** | Descriptive Fact (Satellite) | Measured metric, label, date, or sensitive field owned strictly by one parent Concept or Relationship. | `company_name`, `scope1_tco2e`, `stewardship_officer_email` (PII), `pat_mstr.ssn` (PII), `col_04`. |
| **Enumeration** | Closed Code Domain (Reference) | Finite, low-cardinality taxonomy classifying records rather than identifying independent entities. | `ExchangeCode` (`{NASDAQ, NYSE}`), `BreachSeverity` (`{HARD_BREACH, WATCHLIST, NONE}`), `ServiceSettingCode` (`{1, 2, 3}`). |
| **Relationship / Role** | Unit of Work (Link) | Multi-concept transaction, association, or situational role referencing a shared base Concept. | `SecurityHolding` (`InstitutionalFiler <-> Security`), `AttendingCare` & `AdmittingCare` (both roles played by `Physician`). |

### Three Semantic Edge Cases Every Architect Hits

1. **Key Authority & Tenant Collision Isolation:** Not all business keys share global uniqueness. A financial ontology distinguishes three authority tiers [\[2\]](#note-2-key-authority-tiers-and-bkcc):
   - *Global standards* (CUSIP, ISIN, LEI, ISO currency/country codes) carry inherent worldwide uniqueness—feeds merge passively without collision prefixes.
   - *Enterprise / regulatory identifiers* (SEC `cik`, hospital master `mrn`) establish one System-of-Record authority (`CIK`), allowing secondary feeds to cross-walk cleanly.
   - *Application-scoped keys* (`holding_id`, `esg_rating_id`, `shipment_id`) remain valid operational business keys **only** when scoped with an explicit **Business Key Collision Code (BKCC)** naming their source system.
2. **Role-Playing Entities:** Creating separate `AttendingPhysician` and `AdmittingPhysician` entities duplicates license, specialty, and NPI data in two places. Instead, Graph A keeps **one** canonical `Physician` Concept and emits two named `Relationship` roles (`AttendingCare`, `AdmittingCare`) referencing that shared Concept.
3. **Child-Dependent Sequences (`seq_no`, `line_no`):** Line numbers (`1, 2, 3`) have zero identity outside their parent order or header. Rather than promoting them into Concepts, they stay as dependent sequence attributes inside multi-active details or composite transactions.

## 3. Target-Neutral Representation: Meaning With Provenance, Zero DDL

Notice what a well-structured Semantic Graph records versus what it deliberately omits [\[1\]](#note-1-three-graph-separation-contract):

```json
{
  "domain_namespace": "asset_management",
  "concepts": [
    {
      "concept_name": "Issuer",
      "key_authority": "enterprise_sor",
      "collision_code": "CIK",
      "attributes": [
        { "name": "cik", "logical_type": "string", "is_business_key": true, "is_pii": false },
        { "name": "exchange", "logical_type": "string", "is_business_key": false, "enum_ref": "Exchange" }
      ],
      "source_bindings": [
        { "source": "ibor_db", "table": "issuers", "column": "cik", "attribute": "cik" }
      ]
    }
  ],
  "enumerations": [
    {
      "name": "Exchange",
      "codes": ["NASDAQ", "NYSE"],
      "description": "Listing exchange venue codes observed across issuer listings."
    }
  ]
}
```

Everything required for governance and lineage—logical types, key authority, PII sensitivity flags, enumeration references, and physical source bindings—lives here **without binding to Snowflake, DuckDB, BigQuery, or PostgreSQL syntax**.

## 4. Data-First Four-Gate Enforcement

Relying on column names alone fails immediately on opaque vendor tables (`col_04`, `svc_cd`, `KUNNR`). Instead of trusting names, Open-DV enforces ontology hygiene through **four progressive gates** built on actual data shapes [\[3\]](#note-3-data-first-four-gate-enforcement):

![Data-First 4-Gate Enforcement across Profiling, Tokenization, Stage-2 Sync Checks, and Stage-3 Graph Audit](/images/blog/ontology-concepts-attributes-enums/data-first-four-gates.svg "Part 1: Gate 1 inspects empirical distributions before Gate 2 tokenizes column names; Gate 3 validates individual deltas at authoring time while Gate 4 audits the full topology.")

1. **Gate 1 — Data-First Distribution Profiling:** Before reading identifier names, the profiler inspects bounded value samples to measure cardinality ratios, null rates, and structural checksums. Closed low-cardinality columns (`exchange`, `breach_severity`, `svc_cd`) flag empirically as candidate enumerations, while wide tables with multiple distinct ID patterns (`am_esg_stewardship_proxy`) flag as multi-entity decomposition candidates.
2. **Gate 2 — Boundary-Safe Identifier Tokenization:** Only after shape statistics run do naming tokens (`att_phys_id -> [att, phys, id]`) enter as a **secondary** tie-breaker alongside word-boundary PII scanners—eliminating false substring matches inside cryptic legacy schemas.
3. **Gate 3 — Synchronous Delta Gate (Authoring Time):** Every proposed ontology edit is checked immediately against six core anti-patterns before commit:
   - *No Source-Silo or Wide Clones:* Rejects Concepts inheriting ETL prefixes (`erp_`, `crm_`, `sfdc_`) or bundling dozens of unrelated attributes with competing keys.
   - *No Lookup, Sequence, or Metric Hubs:* Stops closed code lists, line numbers, or numeric totals from becoming standalone Concepts.
   - *Healthy Business Keys Only:* Flags bound Concepts lacking a business key, abusing auto-increment integers/random UUIDs/floats as keys, piling 4+ columns into a compound key, or picking volatile high-null fields.
   - *Mandatory PII Isolation:* Blocks any Concept owning a sensitive column (`ssn`, `email`) unless tagged for isolated governance handling.
   - *Competency Question Coverage (`CQ2Onto`):** Validates declared `CompetencyQuestionSpec` business questions via Steiner graph connectivity before commit—confirming every required Concept, Relationship path, attribute, and temporal mode (`CURRENT`, `AS_OF_PIT`, `BITEMPORAL_AS_AT`, `INTERVAL_HISTORY`) is answerable in Graph A.
4. **Gate 4 — Full-Graph Topology Audit (Compilation Time):** Once individual concepts connect into a complete Semantic Graph, a whole-graph pass catches issues invisible locally: near-duplicate Concepts with overlapping attribute sets (`Customer` vs. `Client`), tiny attribute-starved wrappers, radial starbursts overloaded with relationships, and disconnected orphan Concepts that actually share foreign keys or schema overlap with neighbors.

Now that we know **what** a clean Semantic Graph looks like and which structural traps it must avoid, how do we infer these Concepts, Attributes, and Enumerations automatically from raw tables—without leaking a single sensitive row to an external LLM? Continue to [Part 2: Structured Profiling, Privacy-Preserving Join Discovery & Calibrated Grounding](/blog/ontology-from-structured-tables/).

---

## Implementation Notes & Source References

> [!NOTE]
> The article above covers the durable architectural concepts. Exact Open-DV source modules, schemas, thresholds, and rule identifiers on `main` are collected below for engineers reading or modifying the implementation.

#### Note 1: Three Graph Separation Contract
Open-DV formalizes Graph A inside Pydantic `StrictModel(extra="forbid")` schemas (`GraphAOntology`, `CanonicalBusinessConcept`, `ConceptAttribute`, `OntologyRelationship`, `OntologyEnumeration`) in [`src/opendv/models/ontology.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/ontology.py). Every field carries strict validation (`table_bindings`, `external_mappings`, `source_citations`, `target_link`, `target_reference_table`) and fails closed on unknown keys. See also the field tables in the [Open-DV Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/#2-core-graph-a-objects-and-fields) and the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/).

#### Note 2: Key Authority Tiers and BKCC
`KeyTierEnum` and **Business Key Collision Code (`BKCC`)** rules are defined in [`src/opendv/models/diagnostics.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/diagnostics.py) and summarized in [Key Authority Tiers and BKCC](/blog/ontology-lifecycle-glossary/#5-key-authority-tiers-and-bkcc):
- `TIER_1_GLOBAL_STANDARD`: Global identifiers (`cusip`, `isin`, `lei_code`, ISO currency/country).
- `TIER_2_ENTERPRISE_SOR`: Enterprise/regulatory SoR keys (`cik` with `bkcc_default="CIK"`, master `mrn`), joined across secondary sources via Same-As Links (`sal_*`).
- `TIER_3_LOCAL_SCOPED`: Operational application IDs (`holding_id`, `esg_rating_id`, `shipment_id`) kept valid only with an explicit source `bkcc`. Role-playing relationships bind `role_uri` + `played_by_uri` on `OntologyRelationship`.

#### Note 3: Data-First Four Gate Enforcement
- **Gate 1 (`ColumnShapeStats`):** `compute_column_shape_stats()` in [`src/opendv/grounding/structured/profiler.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/profiler.py) and `classify_table_role_hint()` in [`src/opendv/verifier/_v6b_ontology_ap_local.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v6b_ontology_ap_local.py) inspect up to `200` samples; `looks_like_enum=True` triggers on non-float, non-boolean columns with `eff_distinct <= 30` and `distinct_ratio <= 0.20` (projection auto-promotion tightens to `<= 25`). Wide multi-entity triggers at `>= 15` cols with `>= 2` IDs or `>= 12` cols with `>= 3` naming prefixes.
- **Gate 2 (Tokenization):** `split_identifier_tokens()` ([`_ident_split.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_ident_split.py)) and `RE_PII_COLUMN` boundary scans ([`_pii_spans.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_pii_spans.py)).
- **Gate 3 (`ONT-AP-001..006` sync checks):** `lint_local_op_antipatterns()` / `check_concept_local_antipatterns()` in [`src/opendv/verifier/_v6b_ontology_ap_local.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v6b_ontology_ap_local.py) run synchronously inside `coord_propose_ontology_delta` and `opendv ontology project`, enforcing `ONT-AP-001` (silo/wide clone), `ONT-AP-002` (lookup/sequence/metric Concept), `ONT-AP-003` (missing/`>= 4` compound/float/`MONOTONIC_INT`/`RANDOM_UUID_V4`/`null_ratio > 0.01`/`avg_len > 64` BK), and `ONT-AP-005` (missing `"PII_ISOLATION"` governance tag), while `verify_cq_ontology_coverage()` in [`src/opendv/verifier/_cq_ontology_coverage.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_cq_ontology_coverage.py) enforces `ONT-AP-006` (`CQ2Onto`) Steiner connectivity across `CompetencyQuestionSpec` (`src/opendv/models/competency.py`). Mode-1 `--steward-control off` places unwaived hits in `blocked_review_deltas` unless accompanied by an `OntologyWaiverSpec` (`rationale >= 20` non-whitespace chars).
- **Gate 4 (`V6b` full graph):** `lint_ontology_antipatterns()` in [`src/opendv/verifier/_v6b_ontology_ap.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v6b_ontology_ap.py) adds cross-concept token Jaccard `>= 0.70` duplicate checks (`ONT-AP-001`), `distinct_count_est <= 50` lookup wrappers (`ONT-AP-002`), starburst (`degree >= 8`) / orphan (`degree == 0` with `>= 0.80` containment overlap) checks (`ONT-AP-004`), and `ONT-AP-006` (`CQ2Onto`) path/temporal verification, emitting `ADVISORY` under `policy="balanced"` and blocking `ERROR` under `policy="strict"`.

#### Note 4: Pluggable Domain Packs, Reference Packs and Competency Questions
- **6 Layer-1 `DomainPack`s ([`src/opendv/models/domain_packs.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/domain_packs.py)):** Built-in `DomainPackSpec` registry spans `common`, `finance`, `healthcare`, `manufacturing`, `telecom`, and `erp_sap`, providing `29` format/check-digit validators ([`_domain_validators.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_domain_validators.py)), foreign role prefixes, `AcronymContextGuardSpec` disambiguation, and `"amount_currency"` / `"quantity_uom"` `PairedColumnRuleSpec` rules.
- **5 Bundled JCS Reference Packs ([`scripts/vendor_pack.py`](https://github.com/nogoo9/open-dv/blob/main/scripts/vendor_pack.py), [`src/opendv/grounding/providers/pack/loader.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/providers/pack/loader.py)):** Offline compiler parses `OWL/RDFS`, `SKOS`, and `LinkML` sources into deterministic RFC 8785 JCS packs (`fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`) verified against `schemas/v2/baseline-digests.json`.
- **Competency Questions (`CQ2Onto` -> `CQ2SQL`):** `CompetencyQuestionSpec` (`src/opendv/models/competency.py`) anchors required Concepts, explicit Relationships, `CqRequiredAttributeRef`s, `PredicateNode` filters, and `CqTemporalMode` semantics verified in Stage 2 (`ONT-AP-006`) and proven in Stage 3 via `DuckDbProverAdapter`.
