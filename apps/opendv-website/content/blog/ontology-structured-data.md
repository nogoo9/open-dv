# Building Shared Ontologies from Structured Data

Generating Data Vault 2.0 (`DV 2.0`) tables directly from physical SQL schemas turns transient implementation artifacts into permanent warehouse structure. Surrogate integer IDs become Hubs, overloaded status columns look like foreign keys, and columns such as `cusip`, `sec_id`, and `security_cusip` fracture across three separate Hubs because SQL DDLs say nothing about shared business meaning.

In `open-dv` V2, Step 4 constructs a typed conceptual domain ontology (`GraphAOntology`) before Step 6 synthesizes a single `DV 2.0` Hub, Link, or Satellite. Module 1A (`src/opendv/grounding/structured/`) handles tabular inputs deterministically in Python first—profiling value shapes, computing salted key containment, and calibrating candidate confidence—before an agentic reranker ever sees an ambiguous column.

## Why Ontology Discovery Precedes SQL Generation

When a schema generator skips ontology construction, two failure modes appear immediately in production warehouses:

- **Duplicate Hubs (`AP-11`):** Two tables represent the same business concept under different physical names (`issuers` and `security_issuers`), producing parallel Hubs that split downstream joins.
- **Reified Value-Object Bloat (`AP-15` / `ONT-AP-002`):** Temporal ranges (`effective_date`), currency units, or status lookup codes get promoted into full Links instead of staying attributes or enumerations (`AP-12` `ref_*` tables).

Separating conceptual `GraphAOntology` (Steps 4–5) from physical `CertifiedVaultIR` synthesis (Step 6) keeps business key (`BK`) decisions, domain standards mappings, and PII isolation explicit and auditable. Every mapping in `GraphAOntology` carries either a server-verified `GroundingReceipt` (`Path A`) or concrete `table_bindings` SQL evidence (`Path B1`), and uncommitted guesses stay quarantined until a steward resolves them (`Path B2`).

![Four-stage structured column grounding pipeline from deterministic profiling and domain-pack lookup through log-odds fusion and clarification holds](/images/blog/ontology-structured-data/structured-grounding-pipeline.svg "Module 1A pipeline: deterministic profiling, three onboarding modes, calibrated log-odds fusion, and Path A / Path B1 / hold outcomes.")

## Stage 0–1: Deterministic Profiling and Containment

Before touching any terminology pack or LLM harness, Stage 0 (`sources/profiler.py` and `grounding/structured/profiler.py`) profiles tables locally and preserves a frozen `SourceProfile` and `schema_fingerprint`:

- **Pre-Masking `ColumnShapeStats`:** The profiler draws up to `200` `shape_samples` per column locally—recording regex structural patterns, code-token enumerations, surrogate integer indicators, and canonical sentinel values—while flagging PII columns (`pii_suppressed = True`) and masking sensitive literals via `<MASKED_PII>` before any prompt or API payload is serialized.
- **Non-Destructive Descriptions (`CatalogDescriptionBundle`):** Database comments from DuckDB, SQLite, Parquet metadata, and Databricks Unity Catalog—plus optional CSV, Excel (`<= 10 MiB`), and Markdown sidecar data dictionaries—undergo deterministic PII stripping without altering `schema_fingerprint`. Precedence resolves strictly as `steward_note > sidecar_description > raw_catalog_comment`, and Layer 2a strips multi-word boilerplate exceeding `35%` document frequency across two or more tables (`_desc_cleaner.py`).
- **Inverted-Index PK/FK Containment (`sources/containment.py`):** Instead of quadratic all-pairs scans, `open-dv` builds a memory-bounded inverted index over salted hashes and local post-profile `target_key_digests` (`<= 10,000` keys per target, `<= 1,000,000` global). Containment evaluates nullable FKs, composite keys (`arity 2–4`), and same-table self-hierarchies (`hal_*`), while diverting small sequential integers (`1..200`) into `ContainmentDiagnostics` so surrogate traps do not mint false foreign-key Links.

## Three Onboarding Modes Across Domains

`open-dv` separates domain knowledge behind a synchronous `KnowledgeSource` interface (`src/opendv/grounding/spi.py`) so the same engine supports standardized finance schemas and arbitrary custom warehouses:

| Mode | CLI Flag | Knowledge Source | Primary Use Case |
| :--- | :--- | :--- | :--- |
| **FIBO Pack v2** | `--domain-mode fibo` | `FiboKnowledgeSource` (`2,240` classes, `767` properties, `942` individuals) | Capital markets, SEC 13F, custody, fixed income |
| **Glossary Sidecar** | `--domain-mode glossary` | `GlossaryKnowledgeSource` (`PinnedGlossaryRevision`) | Healthcare, SaaS, logistics, manufacturing with YAML/XLSX dictionaries |
| **Cold-Start Bootstrap** | `--domain-mode arbitrary` | Phase A `DraftGlossaryBundle` -> steward pin -> Phase B | Legacy warehouses lacking SQL FKs or existing glossaries |

Build-time OWL/RDF compilation (`rdflib`) is strictly isolated to maintenance scripts (`scripts/vendor_fibo.py`); at runtime `src/opendv/grounding/` reads signed JSON packs (`fibo-<tag>-<sha8>.json`) or validated YAML (`<= 8 MiB`) with zero network calls, zero database locks, and zero `rdflib` runtime imports.

## Multi-Channel Evidence Fusion and Calibration

Module 1A scores every `(column, candidate_concept)` pair across five bounded channels `phi_m in [-1, 1]` inside `kernel/calibration.py`:

1. **`lex`:** BM25 lexical similarity over normalized names and synonyms (`hit_gate_cap = 0.6400` for definition-only matches). Secondary BM25 over cleaned descriptions (`_desc_recall.py`) runs only on weak or opaque headers (`matnr`, `f_042`) and is vetoed from fast-path and `skos:exactMatch` promotion.
2. **`surface`:** Exact validator checks including ISO 6166 ISIN, CUSIP, ISO 17442 LEI, FIGI, ISO 4217 currencies, BIC patterns, and glossary `allowed_values` or regex patterns.
3. **`shape_range`:** SQL type, nullable fraction, and `ColumnShapeStats` compatibility against ontology range axioms (`hard_veto` excludes incompatible types before softmax).
4. **`anchor`:** Alignment with the table's dominant entity hypothesis (`TableAnchorCandidate`) and `disjoint_with` / `inverse_of` checks.
5. **`agent`:** Bounded LLM reranker choice (`<= 25` columns per chunk, nonce-delimited packets, zero raw samples) plus at most one term-rescue retry—only invoked on columns that fail the deterministic fast-path (`p >= 0.95`, Logit-Normal `90%` CI width `<= 0.12`, zero channel vetoes).

![Open-DV Workbench Stage 2 ontology workspace showing grounded Path A concepts, closeMatch review cards, and table bindings](/screenshots/stage-2-ontology.webp "Stage 2 Ontology Workbench view displaying verified Path A mappings alongside column evidence bindings.")

## From Calibration Outcomes to Clarification Holds

Calibrated Logit-Normal intervals partition every structured column into one of three deterministic outcomes (`MATCHED` requires `P(none) < 0.25`, `p_1 >= 0.65`, lower CI bound `L_1 >= 0.45`, and `n_eff > 0`):

- **`Path A` (`skos:exactMatch` / `skos:closeMatch`):** High-confidence standard matches mint server-verified `GroundingReceipt` records in `project.sqlite` (`rev_kind` audit trail), while nuanced `closeMatch` mappings are flagged amber for steward inspection.
- **`Path B1` (Empirical Structured, `SCEN-03`):** Columns lacking a standard URI resolve honestly as `NO_MATCH(out_of_vocabulary_domain)` and become empirical concepts or attributes backed by SQL types and containment evidence—never forced into spurious external URIs.
- **Clarification & Approval Holds (`SCEN-06` / `SCEN-07`):** Overloaded terms (such as a `haircut` column that could belong to either `CollateralRule` or `MarginSchedule`), unverified pre-masked columns (`n_eff = 0`), or auto-bootstrapped draft glossaries trigger explicit `HOLD_CHECKPOINTED` states (`0` minted receipts) until a steward submits a binding answer via CLI (`opendv ontology glossary --action approve`) or the [Workbench tutorials](/tutorials/).

In [Part 2 of this series](/blog/ontology-unstructured-data/), we leave tabular columns behind and examine how `open-dv` extracts entities, rules, and raw page citations from PDFs, DOCX specifications, and Markdown policies without leaking PII or drifting byte offsets.
