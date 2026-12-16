# Part 2: Structured Profiling, Privacy-Preserving Join Discovery & Calibrated Grounding

In [Part 1](/blog/ontology-concepts-attributes-enums/), we established the target Semantic Graph (Graph A): cleanly separating Concepts, Attributes, Enumerations, and Relationships before any SQL DDL exists. Now comes the core inference challenge: **given raw relational tables, Parquet files, or CSV dumps, how do you infer those semantic building blocks automatically—without leaking customer PII to an LLM or trusting misleading column names?**

The solution uses a four-stage deterministic-first architecture:
1. **Local Pre-Masking Profiling & PII Firewall** — measure format checksums on host memory before redacting sensitive values.
2. **Privacy-Preserving Join Discovery & Boilerplate Cleaning** — detect true foreign keys via salted set overlap while stripping repetitive catalog noise.
3. **Five-Signal Calibrated Grounding** — replace opaque cosine similarity with interpretable log-odds and calibrated confidence intervals.
4. **Deterministic Graph Projection** — convert verified matches and unmapped columns into initial Concepts, Attributes, and Enumerations across standard-pack, glossary, or cold-start onboarding modes.

![Local Profiling, Pre-Masking PII Firewall, Salted Containment, and Boilerplate Cleaning](/images/blog/ontology-from-structured-tables/structured-profiling-calibration.svg "Part 2: Structured connectors run strictly on host hardware, computing pre-masking distributions and salted overlaps before any outbound context is built.")

## 1. Local Pre-Masking Profiling & PII Firewall

All structured data connectors run locally inside host memory with **zero LLM token spend**. The subtle ordering constraint is crucial: **structural validation must execute *before* PII masking**. If you redact an IBAN or credit card number first, downstream matching loses the signal proving that an opaque column holds valid financial accounts; if you skip masking, raw PII leaks across agent boundaries.

By profiling locally first [\[1\]](#note-1-local-profiling-and-pii-firewall):
- **Checksum, Domain & Paired-Column Scanners Run First:** Across `6` pluggable `DomainPack`s, **`29` structural format and check-digit validators** verify financial keys (`cusip`, `isin`, `lei`, `sedol`, `iban`, `aba_routing`, `swift_bic`, `figi`), healthcare codes (`npi`, `icd10`, `loinc`, `ndc`), manufacturing/supply-chain identifiers (`gtin`, `gln`, `sscc`, `vin`, `duns`), telecom IDs (`e164`, `imei`, `imsi`, `iccid`), and SAP ABAP `DATS` dates alongside ISO standards—while paired-column scanners detect `amount_currency` and `quantity_uom` (e.g. `qty` + UCUM/SAP `meins`) couples before masking runs.
- **PII Suppression Strips Payload Bounds Second:** Whenever regex, entropy, or column-name scanners detect sensitive attributes (`ssn`, `email`, `iban`, high-entropy tokens), Open-DV clears numeric min/max bounds, string lengths, and observed sample lists—preserving only cardinality ratios and format match percentages while substituting format-preserving HMAC tokens downstream.

Running this profiler directly on the Asset Management and Healthcare feeds produces rich, privacy-safe shape signatures:

| Table & Column | Observed Shape | Distinct (`Ratio`) | Enum Candidate (`Values`) | Structural Patterns / Governance Action |
| :--- | :--- | :---: | :--- | :--- |
| **`holdings_13f.holding_id`** | Upper Code | `20` (`1.00`) | `No` (`[]`) | Prefixed operational identifier (local scope) |
| **`holdings_13f.cusip`** | Fixed Sequence | `20` (`1.00`) | `No` (`[]`) | `100%` CUSIP Mod-10 checksum match (`5%` incidental 9-digit overlap) |
| **`issuers.exchange`** | Upper Code | `2` (`0.04`) | **`Yes`** (`['NASDAQ', 'NYSE']`) | Low-cardinality domain -> routes to Enumeration |
| **`esg_proxy.breach_severity`** | Upper Code | `3` (`0.10`) | **`Yes`** (`['HARD_BREACH', 'WATCHLIST', 'NONE']`) | Low-cardinality domain -> routes to Enumeration |
| **`EHR: pat_mstr.iban`** *(masked)* | Upper Code | `120` (`1.00`) | `No` (`[]` **wiped**) | `100%` IBAN checksum captured **before** masking sample values |

## 2. Privacy-Preserving Join Discovery & Boilerplate Cleaning

Column names lie (`holdings_13f.filer_cik` vs. `issuers.cik`, or opaque SAP columns `KUNNR`, `VBELN`), and enterprise data dictionaries often paste identical boilerplate notes across hundreds of columns. Five deterministic local passes resolve keys, relationships, and descriptions before any outbound prompt is built [\[2\]](#note-2-salted-containment-and-description-hygiene):

1. **`FastRFD` Stripped-Partition Functional & Composite Key Discovery:** On wide denormalized tables (`am_esg_stewardship_proxy`, legacy ERP extracts), `FastRFD` encodes bounded row samples using stripped partitions to discover minimal unary (`|X|=1`) and binary (`|X|=2`) functional determinants $X \to \{Y_1, \dots, Y_k\}$ within bounded Kivinen-Mannila $g_3$ error (`<= 0.02`)—separating distinct sub-entities purely from row data with zero numpy or LLM tokens.
2. **Salted `AIND` Containment (Sentinel-Filtered & Zero-Lexical Composite Keys):** After normalizing nulls, sentinel values (`N/A`, `-1`, `'00000000'`, `'99999999'`), numeric zero-padding (`CHAR(10)` `'0000100042'` vs. `INT` `100042`), and UUID casing, single columns and multi-column tuples are hashed with a per-run secret salt and checked via inverted `AIND` lookup tables. Exact subset ratios discover single and composite FKs even with **zero lexical column-name overlap** (such as SAP `(MANDT, VBELN, POSNR)`), while minimum-hash and reverse-overlap guards suppress coincidences:
   - `esg_proxy.ticker -> holdings_13f.ticker`: **`100%` containment** (`75%` reverse overlap -> confirmed `lookup`).
   - `securities.cik -> issuers.cik`: **`100%` containment** (`100%` reverse overlap -> confirmed `foreign_key`).
   - `holdings_13f.filer_cik -> issuers.cik`: Although Berkshire (`0001067983`) holds equity and also appears under `BRK-B`, only `1` distinct hash overlaps (`2%` reverse overlap)—falling below minimum evidence thresholds and suppressing a false join so **asset managers stay separate from issuers**.
   - `EHR: enc_hdr.(fac_id, mrn) -> pat_mstr.(fac_id, mrn)` & SAP `(MANDT, VBELN, POSNR)`: Composite `AIND` overlap confirms multi-column foreign keys cleanly despite cryptic names or zero-padded integer/string type drift.
3. **SAP DDIC & DB Catalog Sidecar Ingestion:** Offline relational sidecar parsers join SAP Data Dictionary extracts (`DD02T`, `DD03L`, `DD04T`, `DD07T`, `DD08L`, `DD05S`) and Postgres/Snowflake/Oracle/JSON/SQL-comment catalogs—backfilling human labels, fixed domain enum values, PK order, and declared composite check-table FKs deterministically.
4. **`sqlglot` AST Query-Log Equi-Join Mining:** Read-only SQL query logs are parsed via dialect-tolerant `sqlglot` ASTs to mine recurring equi-joins, table role aliases, survivorship priority hints, and derived metric patterns while Layer-1 PII scrubbers strip any sensitive literals before profiles update.
5. **Corpus N-Gram Boilerplate Stripping & Conservative Rescue:** Measuring cross-table 2/3-gram document frequency strips repeating dictionary templates while conservative keyword rescue recovers cryptic columns (`col_04`) with capped confidence so prose hints never auto-assert a standard match unreviewed.

## 3. Five-Channel Calibrated Matching: Why Confidence Intervals Matter

Pure embedding cosine similarity has a fatal operational flaw: a cosine score of `0.84` on `"exchange"` gives no clue whether twenty attributes agree or only the column name matched while row distributions conflicted. Open-DV replaces opaque embeddings with an auditable **Five-Channel Logit-Normal Calibration** model [\[3\]](#note-3-five-channel-calibration-math):

- **Hybrid Subword Recall (`HybridRecallIndex`):** Before calibration scores candidates, recall fuses BM25 lexical hits with boundary-padded character 3/4-gram Reciprocal Rank Fusion (`RRF`) and an optional `DenseEmbedderPort`—recovering camelCase/snake_case abbreviations and domain terms even when exact tokens diverge.
- **Lexical Evidence (`lex`):** Weighted field matching across canonical names, synonyms, and definitions.
- **Surface Format (`surface`):** Empirical checksum hits (`cusip`, `lei`, `iban`), ISO tables, and regex patterns measured before masking.
- **Shape & Range (`shape_range`):** Datatype compatibility and cardinality expectations from profiling (hard mismatches eliminate impossible candidates early).
- **Structural Anchor (`anchor`):** Alignment between a column's candidate property domain and the parent table's primary Concept, including foreign-key directionality.
- **Bounded Agent Signal (`agent`):** Optional reranking evidence from an LLM; abstaining adds mass directly to the **no-match hypothesis**.

Instead of picking `argmax(score)`, candidate log-odds compete directly against an explicit **no-match null hypothesis** ($s_{\text{null}}$). Crucially, missing signal channels (lower modality coverage $\rho_{\text{mod}}$) and inter-channel conflict ($\sigma_{\text{disagree}}$) **widen the 90% credible interval** ($[p_{\text{low}}, p_{\text{high}}]$):

$$s_c = b_0 + \sum_{m \in M_{\text{obs}}} w_m \phi_m, \qquad p_c = \frac{\exp(s_c / T)}{\exp(s_{\text{null}} / T) + \sum_j \exp(s_j / T)}$$

$$[p_{\text{low}}, p_{\text{high}}] = \operatorname{logistic}\!\Big(\operatorname{logit}(p_c) \pm z_{0.90}\,\sigma_{\text{eff}}(\rho_{\text{mod}}, \sigma_{\text{disagree}})\Big)$$

![5-Channel Calibrated Calibration Waterfall and 90% Credible Intervals on Real Financial Columns](/images/blog/ontology-from-structured-tables/five-channel-logit-walkthrough.svg "Part 2: Comparing auto-matched cusip (narrow high interval), ambiguous exchange (wide interval when surface data is missing), and out-of-vocabulary cik.")

Look at what happens on three real Asset Management columns:

1. **`holdings_13f.cusip` -> Auto-Accepted (`Matched`):** Lexical similarity (`+0.763`), 100% Mod-10 CUSIP checksum (`+1.00`), and datatype shape (`+1.00`) all agree. Output: point probability **`0.9996`**, narrow 90% interval **`[0.994, 1.000]`**, null probability **`0.000`**—clearing every acceptance gate automatically.
2. **`issuers.exchange` -> Escalated (`Ambiguous — Wide Confidence Interval`):** Lexical match is strong (`+1.000`) and shape partially fits (`+0.200`), *but no surface format validator observes exchange codes*. Point probability looks tempting at **`0.913`**, yet missing modality coverage widens the 90% interval to **`[0.171, 0.998]`**—its lower bound drops well below acceptance threshold, preventing blind automation.
3. **`issuers.cik` & `holdings_13f.filer_cik` -> Cleanly Unmatched (`No Match`):** No baseline FIBO property aligns cleanly without veto (`p_null = 1.000`). Rather than forcing an invented mapping, Open-DV routes `cik` cleanly to empirical local projection.

> [!NOTE]
> **Split Conformal Prediction, Five Uncertainty Signals & Structural Active Learning:** Beyond point credible intervals, **Split Conformal Prediction** constructs distribution-free prediction sets $C_{1-\alpha}(x)$ over `{candidates, null}` using empirical nonconformity quantiles (`compute_split_conformal_quantile`), tightening monotonically from $\alpha = 0.05$ to $\alpha = 0.10$ while preserving the `0.65` Path-A receipt floor. When columns still escalate—for `unverified_masked_values`, `elevated_null_probability`, `competing_candidates`, `wide_confidence_interval`, or `close_match_nuance`—**structural active learning** deduplicates sibling columns and weights predictive Shannon entropy by structural role (`3.0x` PK/determinant, `2.0x` FK/`AIND`, `1.0x` descriptive), updating online conformal quantiles automatically once `>= 10` steward labels accumulate.

## 4. From Calibrated Columns to Concepts & Domain Onboarding Modes

Once column calibration completes, a deterministic four-step projection builds the initial Semantic Graph candidate [\[4\]](#note-4-deterministic-projection-and-domain-modes):

![Deterministic 4-Step Projection and Standard Pack vs Custom Glossary vs Cold-Start Modes](/images/blog/ontology-from-structured-tables/projection-and-domain-modes.svg "Part 2: Deterministic table triage, lookup extraction, anchor classification, and column projection across Asset Management tables and three domain modes.")

1. **Table & Column Triage:** Separates matched columns, ambiguous candidates, empirical unmapped columns, system surrogates, and audit timestamps—raising a hold immediately if a Parquet/CSV source arrives without a declared primary key (`am_esg_stewardship_proxy`).
2. **Lookup Extraction:** Converts small `2–4` column code tables without outgoing foreign keys directly into Enumerations rather than Hubs.
3. **Table-Role Classification:** Distinguishes entity tables (producing Concepts), multi-FK junctions (producing Relationships), and multi-active detail tables before drafting hubs or attributes.
4. **Column Projection:** Assigns business keys, collision codes, foreign-key relationships, enumeration bindings, descriptive/PII attributes, and governance tags in fixed deterministic priority.

Running this projection on `ibor_db` + `esg_proxy` yields **`48` structured delta suggestions** and highlights a revealing **cliffhanger**: `InstitutionalFilers`, `Issuers`, and `Security` model cleanly, **but the 31-column ESG export lands temporarily as a single wide `AmEsgStewardshipProxy` Concept** and `yield_curves` remains isolated with zero foreign keys.

### Three Domain Onboarding Modes

Not every project starts with an industry ontology like FIBO. The exact same pipeline adapts via three explicit domain modes [\[4\]](#note-4-deterministic-projection-and-domain-modes):

| Domain Mode | Knowledge Source Strategy | Cold-Start & Safety Behavior | Best Fit |
| :--- | :--- | :--- | :--- |
| **Domain Standard (`pack` / `fibo`)** | Any of `5` bundled JCS reference packs (`fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`) compiled from `OWL/RDFS`, `SKOS`, or `LinkML`, layered below any pinned custom glossary. | Falls back to glossary drafting **only** if under `10%` of tables anchor cleanly to the active reference pack. | Asset Management, Healthcare, Manufacturing, Telecom, B2B Commerce |
| **Custom Glossary (`glossary`)** | Project-pinned YAML business glossary alone (no implicit fallback to unpinned industry packs). | Fails closed if no glossary is pinned; validates regex safety and references upfront. | Mature enterprise domains with curated internal taxonomies |
| **Cold Start (`arbitrary`)** | **Two-Phase Bootstrap:** AI drafts a compact candidate glossary (quarantined with **zero** production receipts) -> Steward reviews and pins `v0001` -> Deterministic grounding runs cleanly against the pinned revision. | Designed specifically for legacy or bespoke schemas (`pat_mstr`, `enc_hdr`, `rx_ord`) starting from scratch. | Healthcare EHR, bespoke logistics, legacy ERP migrations |

Structured profiling cleanly carved out our core equity entities, **but missed concepts hidden inside policy prose and failed to split the 31-column ESG export**. In [Part 3: Structured-Anchored Document Enrichment, Soft Pooling & Verifiable Citations](/blog/ontology-enriching-unstructured-docs/), we trace how unstructured PDFs and domain notes split and enrich Graph A with verifiable span proofs.

---

## Implementation Notes & Source References

> [!NOTE]
> The article above covers durable conceptual architecture. Open-DV's exact modules, mathematical constants, validators, and CLI details on `main` are documented below.

#### Note 1: Local Profiling and PII Firewall
Structured profiling (`profile_source_with_metadata()`) and PII quarantine run locally across `sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, and `databricks_uc` via [`src/opendv/grounding/structured/profiler.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/profiler.py), [`src/opendv/grounding/structured/validators.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/validators.py), and [`src/opendv/models/_pii_spans.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_pii_spans.py):
- `ColumnShapeStats` samples `<= 200` rows and evaluates **`29` `STRUCTURAL_PATTERN_KEYS`** across `6` built-in `DomainPack`s (`common`, `finance`, `healthcare`, `manufacturing`, `telecom`, `erp_sap` in [`_domain_validators.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_domain_validators.py)): check-digit & format validators (`iso_17442_lei`, `iso_6166_isin`, `cusip`, `sedol`, `iban`, `aba_routing`, `swift_bic`, `figi`, `npi`, `icd10`, `loinc`, `ndc`, `gtin`, `gln`, `sscc`, `vin`, `duns`, `e164`, `imei`, `imsi`, `iccid`, `sap_dats`, ISO 4217/3166, UUID v4/v7, ULID, ISO date/timestamp), paired with `amount_currency` and `quantity_uom` `ColumnPair` detectors in [`_paired_columns.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/_paired_columns.py).
- PII detectors (`RE_SSN`, `RE_EIN`, `RE_EMAIL`, `RE_PHONE`, `IBAN`, `CC_PAN` Luhn, `ABA_ROUTING`, `HEX_64`, `HIGH_ENTROPY_SECRET` `H >= 4.2` bits/char, `RE_PII_COLUMN`) set `pii_suppressed=True`, causing Pydantic validators to clear `length_min`, `length_max`, `numeric_min`, `numeric_max`, and `observed_enum_values` (`[]`) while scrubbing `ColumnProfile.sample_values` (`<= 5`) to `<MASKED_PII>` and hashing proving rows as `<PII:16hex>`.

#### Note 2: Salted Containment and Description Hygiene
- **`FastRFD` Determinant Discovery:** [`src/opendv/sources/fast_rfd.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/sources/fast_rfd.py) discovers minimal unary and binary functional dependencies (`DEFAULT_G3_EPSILON = 0.02`) over up to `2,000` sampled rows after stripping sentinels and PII-masked values.
- **Sentinel-Filtered & Zero-Lexical `AIND` Containment:** [`src/opendv/sources/containment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/sources/containment.py) and [`_containment_composite.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/sources/_containment_composite.py) run `canonicalize_key_value()` -> `HMAC-SHA256(salt, val)[:8]`, filter domain sentinels (`'00000000'`, `'99999999'`, `'-1'`, `'N/A'`), normalize zero-padded digit strings (`'0000100042'` vs. `100042`), and match single or composite (`arity 2..4`, including zero-lexical SAP `(MANDT, VBELN, POSNR)`) keys (`>= 0.70`, `compared_hashes >= 5`, suppressing `holdings_13f.filer_cik -> issuers.cik` at `compared_hashes=1`, `reverse_overlap_ratio=0.02`).
- **SAP DDIC, Catalog Sidecars & Query-Log Mining:** [`_sap_ddic_parser.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/sources/_sap_ddic_parser.py) (`DD02T`/`DD03L`/`DD04T`/`DD07T`/`DD08L`/`DD05S`) and [`_sidecar_parsers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/sources/_sidecar_parsers.py) ingest dictionary comments/FKs, while [`query_log_miner.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/storage/query_log_miner.py) + [`_query_log_enrichment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_query_log_enrichment.py) extract `sqlglot` AST equi-joins (`QueryLogJoinHint`), role aliases, survivorship, and metric hints with PII literal scrubbing.
- **DF Cleaner & BM25 Rescue:** [`_desc_cleaner.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/_desc_cleaner.py) strips 2/3-gram boilerplate appearing in `> 35%` (`0.35`) of columns across `>= 2` tables (`n_tables >= 2 and n_cols >= 15`); [`_desc_recall.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/structured/_desc_recall.py) rescues weak primary hits (`< 0.55`, or `< 0.80` on opaque names) into `[0.52, 0.62]` and caps them at `skos:closeMatch`.

#### Note 3: Five Channel Calibration Math
Implemented in [`src/opendv/grounding/kernel/calibration.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/kernel/calibration.py), [`char_ngram.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/kernel/char_ngram.py) (`HybridRecallIndex` with `RRF_RANK_CONSTANT = 60` + optional `DenseEmbedderPort`), [`_conformal.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/kernel/_conformal.py) (`PATH_A_RECEIPT_FLOOR = 0.65`, `compute_split_conformal_quantile`), [`_active_learning.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_active_learning.py) (`STRUCTURAL_ROLE_WEIGHTS`, `MIN_ONLINE_CALIBRATION_LABELS = 10`), and [`fibo_calibration.json`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/providers/fibo/fibo_calibration.json):
- Weights: `w_lex=2.2`, `w_surface=2.4`, `w_shape_range=1.8`, `w_anchor=1.1` (`+1.0` aligned / `-0.7` disjoint, OWL `inverse_of` `+0.3`/`-0.4`), `w_agent=2.0`. Null logit: $s_{\text{null}} = -1.22 + 0.10\sum w_m + s_{\text{abs}}$, $s_c = -1.2 + \sum w_m\phi_m$, $T = 0.5$.
- Interval scale: $\sigma_{\text{eff}} = 0.25 + 0.85/\sqrt{n_{\text{cap}}+1} + 0.75(1-\rho_{\text{mod}}) + 1.10\,\sigma_{\text{disagree}}$ with $z = 1.64485$ and $c_{\text{cal}} = 2.95$.
- Five `MATCHED` gates: `len(pruned) == 1`, `p_null < 0.25`, `point >= 0.65`, `lower >= 0.45`, `n_eff > 0`. The 5 `ReviewReason` strings (`unverified_masked_values`, `elevated_null_probability`, `competing_candidates`, `wide_confidence_interval`, `close_match_nuance`) live in [`src/opendv/models/grounding.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/grounding.py).

#### Note 4: Deterministic Projection and Domain Modes
- **4-Step Projection:** `project_grounding_to_deltas()` and `triage_phase_a_tables()` in [`src/opendv/service/workflows/_grounding_projection.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_grounding_projection.py) emit the `48` suggested `OntologyDelta` ops (`4` `AddConcept`, `18` `AddAttribute`, `14` `AddTableBinding`, `4` `SetConceptKeyAuthority`, `4` `AddKeyAuthorityPattern`, `2` `AddRelationship`, `2` `SetConceptGovernanceTags`, plus `17` tentative groups and `3` PK holds).
- **Domain Modes (`domain_mode`):** Wired in [`src/opendv/service/workflows/_ontology_knowledge_ctx.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_ontology_knowledge_ctx.py) (`ReferencePackKnowledgeSource` in [`grounding/providers/pack/`](https://github.com/nogoo9/open-dv/tree/main/src/opendv/grounding/providers/pack) serving `fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, and `schemaorg-b2b`; `GlossaryKnowledgeSource`: YAML `<= 8 MiB`; `arbitrary` Phase A `glossary-bootstrapper` emitting `< 4 KiB` `BootstrapDraftOutput` with `origin_kind="draft_glossary"` and `0` receipts). See [Grounding Paths, Packs & Domain Modes](/blog/ontology-lifecycle-glossary/#6-grounding-paths-packs-discovery-terms-and-conformal-sets).
