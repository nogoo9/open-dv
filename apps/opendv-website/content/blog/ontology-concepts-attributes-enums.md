# Part 1: Concepts vs. Attributes vs. Enumerations vs. Links — How Data Vault 2.0 Ontologies Avoid Schema Chaos

Ask an analytics engineer or an unguarded LLM to "design a Data Vault from these CSVs," and it usually makes one of two symmetrical mistakes. Either it promotes every operational lookup code (`order_status`, `svc_cd`) into a separate Hub table—turning low-cardinality codes into hotspot bottlenecks—or it clones each physical source table 1:1 into `hub_sap_customer` beside `hub_sfdc_customer`, rebuilding source silos inside the raw warehouse.

Open-DV starts one layer higher. Before any Hub, Link, Satellite, or `Z0` reference table is drafted, Stage 2 constructs a storage-neutral **Business Ontology (`Graph A`)** that classifies every piece of meaning into one of four clean buckets: **Canonical Concept**, **Concept Attribute**, **Enumeration**, or **Role-Playing Link**.

![Four-way Ontology Decision Rubric and Data-First Four-Gate Enforcement across Financial and Healthcare EHR examples](/images/blog/ontology-concepts-attributes-enums/concept-attribute-enum-rubric.svg "Part 1: Decide Concept vs Attribute vs Enumeration vs Link via identity and data distribution before generating SQL.")

## 1. Two Worlds Where 1:1 Table-to-Hub Modeling Fails

Consider two real schemas arriving on Day 1:

- **SEC 13F Asset Management (`FIBO` domain):** `sec_13f_holdings` carries `holding_id`, `cik` (`0001067983` — Berkshire Hathaway, the investment manager), `cusip` (`037833100` — Apple Inc.), `shares`, `market_value_usd`, and `investment_discretion` (`SOLE`, `SHARED`, `NONE`). Meanwhile, `sec_security_master` *also* has a column called `cik` (`0000320193` — Apple Inc., the corporate issuer), plus `cusip` and `ticker`.
- **Healthcare EHR Cold Start (`arbitrary` domain):** `enc_hdr` (clinical encounter headers), `pat_mstr` (patient master), and `rx_ord` (medication orders) arrive with cryptic names—`col_04`, `svc_cd ∈ {1, 2, 3}`, `att_phys_id`, `adm_phys_id`—and zero pre-existing industry glossary. (Retail feeds bring the exact same surprise under legacy column names such as SAP's `KUNNR` for Customer or warehouse logistics `route_leg_no` sequences.)

Notice why mapping raw table shapes straight to physical SQL breaks both worlds:
1. Merging columns by name alone collapses 13F Filer `cik` and Security Master Issuer `cik` even though their values never overlap.
2. Splitting `att_phys_id` and `adm_phys_id` into two unrelated Hubs creates two separate copies of the same clinician instead of modeling one `Physician` playing two roles.
3. Turning `investment_discretion` (`SOLE`/`SHARED`/`NONE`) or cryptic `svc_cd` (`1`/`2`/`3` for Outpatient, Inpatient, Emergency) into a Hub forces thousands of unrelated encounters onto three keys (`AP-15`).

## 2. The Four-Way Engineering Decision Rubric

When encountering an unfamiliar table or policy PDF for the first time, classify every candidate noun, measurement, code, and foreign key using two questions: **Does it have an independent identity & lifecycle?** and **How do its actual values distribute across rows?**

| Bucket in `Graph A` | Data Vault 2.0 Target (`Z0–Z2`) | Engineering Litmus Test | Financial (`SEC 13F`) Example | Healthcare (`EHR`) Example |
| :--- | :--- | :--- | :--- | :--- |
| **Canonical Concept** (`CanonicalBusinessConcept`) | `hub_*` | Core domain noun with an independent natural key, bounded uniqueness, and multi-source identity across feeds. | `Issuer` (`cusip`), `InstitutionalFiler` (`cik` scoped to `SEC_13F`). | `Patient` (`pat_mstr.mrn`), `Encounter` (`enc_hdr.enc_id`), `Physician` (`npi`). |
| **Concept Attribute** (`ConceptAttribute`) | `sat_*` or `sat_*_pii` | Measurable or descriptive fact strictly owned by one parent Concept or Link; changes over time along parent keys. | `shares`, `market_value_usd` (on Link); `contact_email` (`is_pii=True`). | `vital_bp`, `copay_amt`, `pat_mstr.dob` (`is_pii=True` -> isolated PII Satellite). |
| **Enumeration** (`OntologyEnumeration`) | `Z0 ref_*` table | Static closed domain of distinct codes (`distinct_count_est <= 50`) without independent Hub history; values classify rather than identify entities. | `InvestmentDiscretion` (`SOLE`, `SHARED`, `NONE`) -> `ref_investment_discretion`. | `ServiceSettingCode` (`svc_cd ∈ {1, 2, 3}` -> `1=Outpatient, 2=Inpatient, 3=ER`) -> `ref_service_setting`. |
| **Relationship / Role** (`OntologyRelationship`) | `lnk_*` (with optional `role_uri`) | Unit-of-work event, ownership edge, or contextual role connecting Concepts without duplicating identity Hubs. | `SecurityHolding` (`InstitutionalFiler` <-> `Issuer`, mapped to `lnk_holding`). | `AttendingCare` & `AdmittingCare` both targeting `Physician` with distinct `role_uri` / `target_link`s. |

Notice the rule of thumb for **Role-Playing Entities** (`Physician` as both Attending and Admitting doctor, or `Counterparty` as both Buyer and Seller): keep **one** canonical Concept (`Physician`) so attributes like medical license and NPI never splinter across tables, and express the situational roles (`attending_physician` vs. `admitting_physician`) on separate `OntologyRelationship` edges linking `Encounter` to `Physician`.

And what about composite numeric/code identifiers (`order_line_no = 1, 2, 3`)? Sequences depend completely on their parent transaction (`Order` or `Encounter`)—they belong as child-dependent keys (`cdk_*`) on a Multi-Active Satellite (`mas_*`) or composite Link, never as an independent Hub.

## 3. Data-First Enforcement in Open-DV `v2.1.0` (`#269`)

Relying only on column names to tell Concepts apart from Enumerations fails immediately whenever source schemas use cryptic legacy naming (`KUNNR`, `col_04`, `svc_cd`). In `v2.1.0`, Open-DV resolves this with **Data-First 4-Gate Enforcement** across `Graph B` profiling, prompt construction, Stage-2 validation, and Stage-3 verification:

1. **Gate 1 — Tier-1 Data-First Statistics:** Before checking column names, Open-DV inspects physical `ColumnShapeStats` and `PkContainmentOverlap` from Stage 1 profiling. A column such as `enc_hdr.svc_cd` with `distinct_count_est <= 50`, integer/short-code formatting (`1, 2, 3`), and zero independent entity lifecycle is flagged as an enumeration candidate even though its name never contains `_status` or `_code`. Meanwhile `KUNNR` with high cardinality and PK uniqueness stays a Concept anchor despite looking cryptic.
2. **Gate 2 — Tier-2 Identifier Tokenization (`split_identifier_tokens()`):** Only after data shape stats run does Open-DV tokenize clean identifier fragments (`att_phys_id` -> `att`, `phys`, `id`) as a tie-breaker—preventing misleading substrings inside concatenated legacy column names from falsely firing lookup rules.
3. **Gate 3 — Synchronous Stage-2 & Mode-1 Anti-Pattern Gate (`ONT-AP-001..003`):** Both the interactive Workbench (`/projects/:id/concepts`) and stateless Mode-1 `opendv ontology project` enforce upstream ontology rules **before** commit rather than waiting for Stage 3 Vault compilation:
   - `ONT-AP-001` catches raw table clones (`hub_sfdc_*`, 15+ single-table attributes) and near-duplicate Concepts sharing >= 70% attribute/pattern overlap.
   - `ONT-AP-002` blocks static enumerations, sequences, or numeric metrics (`svc_cd`, `_amt`, `_seq`) promoted to standalone Concepts.
   - `ONT-AP-003` catches fragile float business keys, high-nullability keys, random UUIDs, and >= 4-part compound Hub keys that belong on Links.
   Unavoidable exceptions in Mode 1 require an explicit signed `--ontology-waivers` record (`OntologyWaiverSpec`) rather than silent suppression.
4. **Gate 4 — Stage-3 `V6b` Backstop (`ONT-AP-001..005`):** When Stage 3 compiles `VaultSchemaIR v2.0`, `_v6b_ontology_ap.py` re-audits the full rule set including starburst relationships (`ONT-AP-004`) and unisolated PII governance (`ONT-AP-005`).

## 4. Under the Hood in Open-DV `v2.1.0`

Every concept above maps directly to typed Pydantic v2 models in Graph A (`src/opendv/models/ontology.py`) and is defined formally in the [Open-DV Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/#2-core-graph-a-objects-and-fields):

- **`CanonicalBusinessConcept`** (`concept_uri`, `concept_name`, `key_authority_tier`, `attributes`, `table_bindings`, `source_citations`) defines the Hub grain without holding SQL table DDL (`INV-05`) — see [CanonicalBusinessConcept Fields](/blog/ontology-lifecycle-glossary/#canonicalbusinessconcept-fields).
- **`ConceptAttribute`** (`name`, `logical_type`, `is_business_key`, `is_pii`, `enum_uri`) binds descriptive/PII properties and links back to `OntologyEnumeration` — see [ConceptAttribute Fields](/blog/ontology-lifecycle-glossary/#conceptattribute-fields).
- **`OntologyRelationship`** (`relationship_name`, `target_link`, `cardinality`, `role_uri`, `played_by_uri`, `link_attributes`) models bipartite links and role-playing links — see [OntologyRelationship Fields](/blog/ontology-lifecycle-glossary/#ontologyrelationship-fields).
- **`OntologyEnumeration`** (`enum_uri`, `enumeration_name`, `target_reference_table`, `codes`, `source_table_bindings`) isolates closed lookup codes cleanly to `Z0` `ref_*` tables — see [OntologyEnumeration Fields](/blog/ontology-lifecycle-glossary/#ontologyenumeration-fields).

This article is self-contained. When you are ready to trace how Open-DV actually extracts these structures from real databases and spreadsheets—without shipping a single raw customer record to an LLM—continue to [Part 2: Structured Table Profiling, Composite Keys, and Calibrated Grounding](/blog/ontology-from-structured-tables/).
