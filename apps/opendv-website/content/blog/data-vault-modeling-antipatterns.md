# Data Vault 2.0 Modeling Anti-Patterns and How Open-DV Enforces Them

Data Vault 2.0 eliminates database foreign-key locks in favor of deterministic cryptographic hash keys so Hubs, Links, and Satellites can load independently in parallel. That freedom creates a severe hazard when LLMs or ad-hoc SQL templates design the schema: because no database engine stops you from putting an `email` column in a Hub business key, mixing fast-churning counters with 40 static columns, or hashing nullable attributes with `CONCAT_WS`, bad models pass syntax checks and silently corrupt audit history for years.

In `open-dv`, Data Vault modeling anti-patterns are not passive checklist prose. They are compiled into **four deterministic enforcement layers**—prompt guidance, `L1` fixpoint codemods, `17` static `Gate V6b` / `V5` linters, and live DuckDB Batch-3 runtime probes—that either repair mistakes automatically or block certification inside the 3-Loop CEGAR pipeline before a single target table is emitted.

## Four-Layer Anti-Pattern Enforcement in Open-DV

Open-DV separates structural modeling laws from discretionary design preferences so LLMs can focus on domain semantics while deterministic Python enforces every structural invariant:

1. **Agent Guide & Tier-1 Preferences (`dv2-modeling-guide.md`):** `@ship-vault` receives explicit structural rules (`empty Hub attributes`, `single-source Satellites`, `100% column triage`, `anti-silo graph connectivity`) paired with deterministic `ModelingPreferences` switches (`multi_source_hub_strategy`, `low_cardinality_strategy`, `link_cardinality_strategy`, `esat_on_mutable_links`, `surrogate_key_strategy`).
2. **Deterministic `L1` Fixpoint Codemods (`src/opendv/verifier/l1_codemods.py`):** Up to three bounded passes run `A.9a` (Wave-2 additive `EXT` extensions) -> `A.4` (`BKCC` scoping + sparse-FK splitting) -> `A.2` (`ref_*` lookup demotion) -> `A.3` (`esat_*` & `mas_*` synthesis) -> `A.1` (`50 MB/day` Satellite splitting or merging), fixing mechanical mistakes before verifiers run.
3. **Static Verifier Linters (`v6b_antipatterns.py` & `_v5_evolution.py`):** Evaluates `ONT-AP-001..005` on upstream concepts and `DV-AP-001..010, 012` on `CertifiedVaultIR` across `Z0–Z4`.
4. **Dynamic DuckDB Probe & `CegarPolicy` (`storage/prover/_batch_probes.py`):** Executes the compiled SQL in `:memory:` DuckDB and runs Batch-3 probe `DV-AP-011` alongside `V1–V6` checks, then gates certification according to `fast`, `balanced`, or `strict` policy tiers.

![Four-layer anti-pattern enforcement pipeline from dv2-modeling-guide.md and L1 fixpoint codemods through static V6b linters and dynamic DuckDB Batch-3 probes](/images/blog/data-vault-modeling-antipatterns/v6b-antipattern-architecture.svg "Open-DV enforces anti-patterns across four deterministic layers: prompt rules, L1 codemods, static Gate V6b linters, and dynamic DuckDB probes.")

## Upstream Ontology Anti-Patterns (`ONT-AP-001` to `ONT-AP-005`)

Catching modeling mistakes after table generation is expensive because bad conceptual boundaries cascade into duplicate Hubs and broken Links. `_v6b_ontology_ap.py` audits `(GraphAOntology, SourceProfile)` before `Step 6` modeling begins:

- **`ONT-AP-001` — Source-Prefixed, Cloned, or Duplicate Concepts:**
  *Rationale:* Naming a concept `sfdc_account` or cloning every column of a single 20-column CSV directly into one Hub replicates source silos in the warehouse and hides duplicate business entities across files (`AP-11`).
  *Implementation:* Matches `SOURCE_PREFIX_RE` (`hub_`/`sfdc_`/`sap_`/`erp_`/`crm_`/`csv_`/`parquet_`/`tbl_`), flags single-table concepts with `>= 15` attributes across `>= 2` identifier columns, and flags pairs of concepts whose attribute/pattern sets share `>= 70%` Jaccard overlap.
- **`ONT-AP-002` — Lookup Codes, Sequences, or Metrics Modeled as Concepts:**
  *Rationale:* Treating a status code (`order_status`), sequential sub-key (`line_no`), or aggregate metric (`net_amt`) as a core Hub creates "super-hubs" where unrelated transactions contend on one tiny key value (`'ACTIVE'`) instead of staying enumerations or attributes (`AP-15`).
  *Implementation:* Checks concepts omitted from `ontology.enumerations` against `SEQ_COL_RE` (`line_no`, `seq_no`, `_seq`), `METRIC_COL_RE` (`_amt`, `_amount`, `_pct`, `_qty`, `_rate`), or non-PK lookup bindings with `distinct_count_est <= 50`, `<= 2` attributes, and code suffixes (`_code`, `_status`, `_type`, `_tier`, `_grade`, `_category`).
- **`ONT-AP-003` — Kitchen-Sink or Fragile Business Keys:**
  *Rationale:* Floating-point columns suffer rounding drift, high-nullability keys force massive Zero-Key collisions, long free text bloats index footprints, monotonic integers/random UUIDv4s collide across source systems, and composite keys with `>= 4` parts usually conflate a Link with a Hub.
  *Implementation:* Flags concepts with `>= 4` `is_business_key` attributes, `KeyAuthorityPattern` authorities set to `MONOTONIC_INT` or `RANDOM_UUID_V4`, float SQL types (`DOUBLE`/`FLOAT`/`REAL`), `null_ratio > 0.01`, average sample length `> 64.0`, or mutable CDC key columns (`lam > 0.0`).
- **`ONT-AP-004` — Radial Starbursts and Connected Orphans:**
  *Rationale:* A central concept holding `>= 8` direct relationships turns the ontology into an unreadable wheel (usually indicating missed sub-domains or a Link overloaded as a Hub), whereas a disconnected `deg = 0` concept sharing foreign keys or `>= 80%` columns with another concept signals missed linkage (`ANTI_SILO_VIOLATION`).
  *Implementation:* Computes concept relationship degree across `ontology.relationships` (`>= 8` triggers starburst; `deg == 0` checks shared `table_id`s, `fk_ref` links, and column overlap `>= 0.80`).
- **`ONT-AP-005` — Unisolated PII in Conceptual Governance:**
  *Rationale:* If PII columns are not marked for isolation during ontology modeling, downstream Vault synthesis mixes GDPR/CCPA fields into standard Satellites (`sat_*`), making crypto-shredding impossible without destroying non-PII audit history (`EVO-07`).
  *Implementation:* Requires `"PII_ISOLATION"` inside `governance_tags` or `governance_constraints` whenever `is_sensitive_col()` detects an `attr.is_pii` attribute or PII column regex hit.

## Data Vault Modeling Anti-Patterns (`DV-AP-001` to `DV-AP-012`)

During Step 6 verification, `_v6b_vault_ap.py`, `_v5_evolution.py`, and `_batch_probes.py` audit `CertifiedVaultIR` against `12` structural, operational, and dynamic smells:

| Rule ID | Smell Signature | Engineering Rationale | Open-DV Detection & Resolution |
| :--- | :--- | :--- | :--- |
| **`DV-AP-001`** | Source-prefixed Hubs (`hub_sap_*`), duplicate Hubs (`>= 80%` Jaccard), or wide-table 1-Hub collapse (`>= 15` cols across `>= 2` concepts) | Siloed source Hubs force Link rewrites per new feed; wide-table Hubs smash separate nouns (`Order` + `Customer`) into one rigid grain. | `_v6b_vault_ap.py` flags unless explicitly coupled as companion Hubs behind a `sal_*` crosswalk. |
| **`DV-AP-002`** | Mega-Links (`>= 5` Hubs with `< 95%` non-null FKs) or over-split binary chasms (`>= 3` binary Links from 1 table without an N-ary Link) | Optional FKs in an N-ary Link mint new hash keys whenever a late FK populates (`NULL -> ID`), fracturing history; extreme over-splitting drops the core atomic event grain. | `Algorithm A.4` splits sparse optional FKs (`< 95%` non-null) into clean binary Links while preserving mandatory kernel FKs. |
| **`DV-AP-003`** | Float BKs, unguarded surrogate BKs (`surrogate_score >= 0.75`), or mixing Tier-1 + Tier-3 keys in one Hub without `sal_*` | Floats fail equality joins; un-scoped sequence IDs collide across ERP vs. CRM (`SAP#100 == CRM#100`); mixing key authorities corrupts master survivorship. | Forces explicit `BKCC` isolation + `sal_*` crosswalks; permits surrogate BKs only under `TIER_3_LOCAL_SCOPED` when natural keys fall below `0.99` uniqueness. |
| **`DV-AP-004`** | Sequence numbers or low-cardinality lookup codes (`<= 50` distinct `_code`/`_status`) promoted to `hub_*` | Creates hotspot super-hubs carrying zero independent business lifecycle (`AP-15`). | `Algorithm A.2` (`auto_ref_table`) demotes lookup sets (`<= 20` cardinality) to `Z0` `ref_*` tables and shifts line numbers into `cdk_*` / `mas_*`. |
| **`DV-AP-005`** | "God Satellites" (`>= 25` columns or fast + slow rates exceeding `50 MB/day` write amplification) | High-churn counters (`lam >= 0.50`) force repeated full-row re-writes of wide static descriptive attributes on every batch, inflating Parquet/columnar scans. | `Algorithm A.1` splits fast vs. slow clusters along rate-of-change divergence. |
| **`DV-AP-006`** | Micro-satellite sprawl (`>= 3` tiny `<= 2`-attribute Wave-1 Satellites on one table below `50 MB/day`) | Blindly splitting tiny low-volume tables multiplies ETL tasks, PIT join pointers, and DuckDB I/O for zero meaningful storage savings. | `Algorithm A.1` acts as a YAGNI cost guard, merging undersized splits back into one source-aligned Satellite (`W_amp < 50 MB/day`). |
| **`DV-AP-007`** | Immutable events (`event_dts` / `occurred_at`) modeled as `STANDARD` Links, or mutable links modeled as `TRANSACTIONAL` | Storing immutable events in `lnk_*` adds unnecessary `hash_diff` overhead; storing changing state in `t_lnk_*` (which forbids Satellites per `DV-STR-009`) drops history. | `_v6b_vault_ap.py` flags mismatches; `Algorithm A.3` aligns `lnk_*` vs `t_lnk_*` per `link_cardinality_strategy`. |
| **`DV-AP-008`** | Links with FK turnover or `effective_from`/`effective_to`/`applied_dts` columns missing an Effectivity Satellite (`esat_*`) | Without `esat_*` driven by a `driving_key`, reassigned relationships never close prior intervals (`AP-06`), leaving ghost active assignments forever. | `Algorithm A.3` attaches append-only `Z2` `esat_*` + `Z3` `vw_<esat>_intervals` views partitioned by `driving_hk_<hub>`. |
| **`DV-AP-009`** | Sensitive PII column (`email`, `ssn`, `tax_id`, `phone`) inside a Hub BK or mixed into a non-`PII` Satellite | Mixing PII into immutable Hub keys or general Satellites blocks selective GDPR/CCPA crypto-shredding without purging core entity history (`EVO-07`). | Routes sensitive columns exclusively into dedicated `Z2` `sat_*_pii` Satellites (excluded from `Z4` `vw_<hub>_current` and PITs). |
| **`DV-AP-010`** | `Z3` Business Vault Satellite mirroring `Z2` 1:1, or soft SQL (`JOIN`, `GROUP BY`, `WHERE`, `CASE WHEN`, `UNION`) leaking into `Z1` Staging Views | Duplicating raw Satellites into `Z3` doubles storage without value; soft business rules inside `Z1` contaminate immutable raw ingestion ("single version of truth" drift). | Checked across `_v6b_vault_ap.py` (`Z3` signature check + `_FORBIDDEN_Z1_EXPR_RE`) and `_v5_evolution.py`. |
| **`DV-AP-011`** | Technical metadata (`load_dts`, `batch_id`, `ingest_ts`, ETL digests) included inside Satellite `hash_diff` | Every batch bump flips `hash_diff` even when business values never changed, filling Satellites with 100% duplicate no-op versions. | **Dynamic `V6` Batch-3 probe (`_batch_probes.py`):** bumps technical columns in DuckDB, re-runs DML, and fails if new inserts exceed `95%` of rows. |
| **`DV-AP-012`** | Hubs with `>= 3` attached Satellites (or Information Marts joining `>= 4` entities) lacking a `pit_*` table | Joining 3+ Satellites via chained `LEFT OUTER JOIN`s + `LEAD()` window functions causes runtime latency spikes and nullable join hazards (`INV-02`). | Generates Ghost-Record-seeded `Z3` `pit_*` spines so downstream `Z4` Marts execute equijoins safely. |

## Foundational Raw Vault Invariants and Failure Modes (`AP-01` to `AP-15`)

Beyond structural `V6b` smells, `docs/02-schema-stability-and-evolution.md` codifies 15 foundational DV 2.0 invariants (`AP-01`–`AP-15`) enforced deterministically by Gates `V1`–`V6` and the compiled emitters inside `src/opendv/storage/`:

- **Insert-Only History & Virtual End-Dating (`AP-01`, `AP-02`, `AP-14`):** Raw Vault tables never execute `UPDATE` or `DELETE` (`AP-01`), never persist mutable `load_end_dts`/`is_current` flags (`AP-02`), and never back-date ingestion timestamps to match business `applied_dts` (`AP-14`)—preserving immutable point-in-time reproducibility across concurrent columnar loads.
- **Strict Triad Isolation (`AP-03`, `AP-04`, `AP-05`, `AP-06`, `AP-07`):** Satellites cannot join directly across Satellites without a Hub/Link/PIT spine (`AP-03`), carry foreign Hub keys (`AP-04`), or leak mutable state onto `lnk_*` (`AP-05`), while Effectivity Satellites must declare explicit `driving_keys` (`AP-06`) and handle multi-active sets (`mas_*`) without primary-key collisions (`AP-07`).
- **Injection-Proof Hashing (`AP-08`, `AP-09`, `AP-10`):** Naive string concatenation (`'A||B' || 'C'`) collides with `('A', 'B||C')`, and SQL `CONCAT_WS` silently collapses `(VAL_X, NULL, VAL_Y)` into `(VAL_X, VAL_Y, NULL)` (`AP-08`). Open-DV avoids both via length-prefixed canonicalization (`<byte_len>:<val>||'-1:^^'`), forbids hashing `rec_src`/`load_dts` (`AP-09`), and routes new Wave-2 columns to `sat_*_ext_vN` instead of rewriting existing `hash_diff` lists (`AP-10`).
- **Grain & Referential Safety (`AP-11`, `AP-12`, `AP-13`, `AP-15`):** Hub and Link grains stay locked once deployed (`AP-12`), early-arriving Links emit Hub stub records (`AP-13`) so inner joins never drop facts, and low-cardinality codes stay outside Hubs (`AP-15`).

[diagram:cegar-3loop]

![Open-DV Stage 3 Workbench vault model view showing 5-zone lineage, rule scorecard diagnostics, sample-row proof, and fragility verdicts](/screenshots/stage-3-vault-proof.webp "Stage 3 Workbench view displaying deterministic V1–V8 Scorecard results and in-memory DuckDB proof rows.")

## Policy Tiers, Modeling Preferences, and Auditable Waivers

Not every dataset cleanly conforms to textbook greenfield ideals: a legacy system without natural keys may legitimately need a scoped integer surrogate key, or a governed enterprise may prefer keeping small lookup flags inside Satellites instead of separate `Z0` `ref_*` tables. Open-DV handles these trade-offs explicitly in `src/opendv/models/policy.py` and `apply_v6b_governance()` rather than weakening verifier checks:

1. **Four `CegarPolicy` Strictness Modes:**
   - `symbolic_only` / `fast`: Surfaces `V6b` diagnostics as non-blocking `ADVISORY` warnings while prioritizing speed (`k_max = 0..2`).
   - `balanced` *(default)*: Enforces a hard block on five high-severity structural and security failures—`DV-AP-001`, `DV-AP-003`, `DV-AP-009`, `DV-AP-010`, and the live DuckDB `DV-AP-011` churn probe—while keeping optimization rules advisory.
   - `strict`: Blocks on **all `17` `V6b` rules** (`ONT-AP-001..005` + `DV-AP-001..012`), locks critic model tiers, requires `|V6b_fail| == 0`, and disables `ModelingPreferences` auto-exemptions (`allow_preference_exemptions = False`).
2. **Tier-1 `ModelingPreferences` Exemptions:** Under `fast` and `balanced`, explicit workspace settings (`surrogate_key_strategy = "allow_with_bkcc_note"`, `low_cardinality_strategy = "keep_in_satellite"`, `link_cardinality_strategy = "allow_transactional_links"`, `esat_on_mutable_links = "off"`, or bounded `disabled_v6b_blocks`) downgrade matching diagnostics cleanly to `ADVISORY`—never allowed under `strict` mode (`400 SYNTAX_INVALID_ARGUMENT`).
3. **Auditable Waivers (`AntiPatternJustification`):** Even under `strict` mode, unavoidable source edge cases can be waived cleanly through explicit human-signed or `V7`-critic-reviewed `AntiPatternJustification` and `OntologyWaiverSpec` records (`evaluate_v6b_accounting` separates `failing`, `waived`, and `advisory` counts transparently in every Scorecard receipt).

Explore how these gates operate end-to-end inside the [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/), review upstream ontology grounding in [Part 1 of the Ontology Deep Dive](/blog/ontology-structured-data/), or inspect live Scorecard diagnostics across the [7 Workbench tutorials](/tutorials/).
