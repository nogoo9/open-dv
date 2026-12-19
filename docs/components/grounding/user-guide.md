# Open-DV Ontology Grounding User Guide (`opendv.grounding`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Designs:** [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) · [`arbitrary-domain-grounding-and-glossary-bootstrap.md`](../../designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · [`structured-anchored-unstructured-enrichment.md`](../../designs/structured-anchored-unstructured-enrichment.md) · [`generalize-unstructured-document-enrichment.md`](../../designs/generalize-unstructured-document-enrichment.md) · **Mode-1 Agent Skill:** [`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md) · **Full CLI Reference:** [`16-cli-reference.md`](../../16-cli-reference.md)

The **Ontology Grounding Engine** maps database tables, columns, sidecar data dictionaries (including SAP DDIC and Oracle/Postgres/Snowflake/JSON/SQL-comment catalogs), and PDF/Word documents to canonical business concepts—using the **`5` bundled JCS reference packs** (`fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`), **`6` pluggable `DomainPack`s** (`29` deterministic validators), your own **YAML domain glossary**, or an **auto-bootstrapped glossary** for arbitrary domains.

Every match comes with a calibrated confidence interval (`HybridRecallIndex` + Split Conformal Prediction), clear status (`MATCHED`, `AMBIGUOUS`, or `NO_MATCH`), and a tamper-evident `GroundingReceipt` before modeling begins.

---

## Table of Contents

1. [How Grounding Works](#1-how-grounding-works)
2. [Choosing Your Workflow](#2-choosing-your-workflow)
3. [Setup (Offline vs. Agentic LLM)](#3-setup-offline-vs-agentic-llm)
4. [Feature Walkthroughs (Step-by-Step Examples)](#4-feature-walkthroughs-step-by-step-examples)
5. [Command, REST & Glossary YAML Reference](#5-command-rest--glossary-yaml-reference)
6. [Privacy & Receipt Safety](#6-privacy--receipt-safety)
7. [Troubleshooting Common Errors](#7-troubleshooting-common-errors)

---

## 1. How Grounding Works

Instead of guessing from column names alone, Open-DV combines **multiple signals** safely:

```mermaid
flowchart LR
    IN["Sources &amp; Metadata<br/>Column names, shapes, sidecars, DB comments, PK/FK overlaps, Docs"] --> SYM["Fast Symbolic Matching<br/>FIBO Pack v2 / YAML Glossary / Checksums"]
    SYM --> GATE{"Clear Exact Match?<br/>(High confidence, 0 vetoes)"}
    GATE -->|"Yes"| OUT["MATCHED + GroundingReceipt"]
    GATE -->|"Ambiguous &amp; agentic mode"| LLM["PII-Safe Agent Rerank<br/>(Shorthand names &amp; domain nuance)"]
    GATE -->|"Deterministic opt-out"| REV["AMBIGUOUS or NO_MATCH"]
    LLM --> OUT
    REV --> OUT
```

Every grounded column returns one of three statuses:
- **`MATCHED`:** High-confidence match (`skos:exactMatch` or `skos:closeMatch`).
- **`AMBIGUOUS`:** Needs human review or agent disambiguation (for example: wide confidence interval, competing concepts, or externally masked samples). Includes up to `3` ranked suggestions and a plain-language summary.
- **`NO_MATCH`:** Classified automatically as `system_audit_metadata` (like `etl_run_digest` or `load_end_dts`), `technical_surrogate` (UUID/ID alongside a natural key), `insufficient_evidence`, `below_threshold`, or `out_of_vocabulary_domain` (a valid business concept not yet in your pack/glossary).

---

## 2. Choosing Your Workflow

| Scenario | Command / Flow | Needs Internal LLM? | Writes `.opendv/`? |
| :--- | :--- | :---: | :---: |
| **Financial tables (FIBO)** | `opendv ontology ground --input ...` or `--project ...` | Optional (`agentic` default) | Only with `--project` |
| **Custom domain with YAML glossary** | `opendv ontology ground --glossary my.yaml ...` | Optional | Only with `--project` |
| **Cold start without glossary (`arbitrary`)** | `opendv project init --domain-mode arbitrary` + `ontology construct` | Yes (bootstrap + steward approval) | Yes |
| **Unstructured documents (`--doc` / Mode-1 anchored)** | `opendv ontology ground --input req.json --doc guide.pdf` or `--profile profile.json --doc guide.pdf` | Optional (`0` in Mode 1) | Only with `--project` |
| **Managed Step-4 enrichment (`--steward-control`)** | `opendv ontology construct --project my_proj --steward-control structural` | Yes (`ground_documents(cluster_id, table_ids)`) | Yes |
| **External coding agent (Mode 1 stateless)** | `model profile` -> `ontology glossary` -> `ontology ground [--doc]` -> `ontology project [--enrichment-deltas]` | **0** internal LLM calls | **0** writes (`1,000` tables / `20,000` cols) |
| **Upgrade FIBO Pack in existing project** | `opendv ontology fibo-sync --check-project <id> [--apply-repin]` | **0** | Updates project ontology cleanly |

---

## 3. Setup (Offline vs. Agentic LLM)

### Offline / Glossary / Deterministic Mode (Zero LLM Keys)

```bash
uv sync
uv run opendv --json doctor
uv run opendv --json ontology fibo-qa --query "CUSIP"
```

### Agentic Mode (Recommended for Ambiguous / Shorthand Columns)

Configure any supported harness (`agy`, `claude-cli`, `claude`, `gemini`) and store your provider key in the OS keyring:

```bash
uv run opendv settings set --harness-provider claude-cli
uv run opendv secrets set ANTHROPIC_API_KEY --prompt
uv run opendv --json doctor
```

---

## 4. Feature Walkthroughs (Step-by-Step Examples)

### 4.1 Standalone FIBO Grounding (`opendv ontology ground --input`)

Save a UTF-8 JSON file (without BOM) named `holdings_req.json`:

```json
{
  "tables": [
    {
      "table_name": "holdings_13f",
      "steward_notes": ["Quarterly institutional 13F securities holdings report."],
      "columns": [
        {
          "column_name": "cusip",
          "data_type": "VARCHAR(9)",
          "is_pk": true,
          "pk_ord": 1,
          "nullable": false,
          "sample_values": ["037833100", "594918104", "02079K305", "67066G104"]
        },
        {
          "column_name": "custodian_lei",
          "data_type": "VARCHAR(20)",
          "nullable": false,
          "sample_values": ["7LTWFZYICNSX8D621K86", "5493006KMX1VFTPYPW14", "851WYGNLUQLFZBSYGB56"]
        },
        {
          "column_name": "market_value_usd",
          "data_type": "DECIMAL(18,2)",
          "nullable": false,
          "sample_values": ["1250000.00", "842150.50", "910200.00"]
        },
        {
          "column_name": "ccy_cd",
          "data_type": "CHAR(3)",
          "nullable": false,
          "sample_values": ["USD", "USD", "EUR", "GBP"]
        },
        {
          "column_name": "customer_email",
          "data_type": "VARCHAR(120)",
          "pii_tags": ["EMAIL"],
          "sample_values": ["<MASKED_PII>", "<MASKED_PII>", "<MASKED_PII>"]
        },
        {
          "column_name": "etl_run_digest",
          "data_type": "VARCHAR(64)",
          "nullable": false,
          "sample_values": ["20261127_run_01", "20261127_run_02"]
        }
      ]
    }
  ]
}
```

Run deterministically or with an LLM agent:

```bash
# Deterministic audit mode (zero LLM calls — audit reason required)
uv run opendv ontology ground --input holdings_req.json --mode deterministic_only --skip-reason "documentation_walkthrough"

# Machine-readable JSON output
uv run opendv --json ontology ground --input holdings_req.json --mode deterministic_only --skip-reason "documentation_walkthrough"

# Agentic mode (disambiguates shorthand columns like ccy_cd and custodian_lei)
uv run opendv --json ontology ground --input holdings_req.json --mode agentic
```

**Sample output (`deterministic_only`):**

```text
source=fibo-core version=2.0.0 mode=deterministic_only
Column                        | Status    | Top Match                                                                                  | Confidence / CI     
------------------------------+-----------+--------------------------------------------------------------------------------------------+---------------------
holdings_13f.cusip            | MATCHED   | Committee on Uniform Securities Identification Procedures (CUSIP) number (skos:exactMatch) | 1.000 [0.985, 1.000]
holdings_13f.custodian_lei    | AMBIGUOUS | legal entity identifier (skos:closeMatch)                                                  | 0.990 [0.367, 1.000]
holdings_13f.market_value_usd | AMBIGUOUS | market value (skos:closeMatch)                                                             | 0.279 [0.002, 0.988]
holdings_13f.ccy_cd           | AMBIGUOUS | currency (skos:closeMatch)                                                                 | 0.921 [0.004, 1.000]
holdings_13f.customer_email   | AMBIGUOUS | customer identifier (skos:closeMatch)                                                      | 0.477 [0.003, 0.997]
holdings_13f.etl_run_digest   | NO_MATCH  | system_audit_metadata                                                                      | null=1.000          
```

Notice how `cusip` auto-matches via checksum (`1.000`), `market_value_usd` + `ccy_cd` pair automatically, `customer_email` with `<MASKED_PII>` stays `AMBIGUOUS` until verified, and `etl_run_digest` is filtered cleanly as `system_audit_metadata`.

You can also search FIBO directly at any time:

```bash
uv run opendv --json ontology fibo-qa --query "CUSIP" --top-k 2
```

---

### 4.2 Custom Domain YAML Glossary Grounding

For healthcare, retail, SaaS, or any non-financial domain, supply a YAML glossary (up to `8 MiB` local / `2 MiB` HTTP; anchors `&`/`*` disallowed):

```yaml
version: 1
terms:
  customer:
    label: Customer
    definition: Subscribing commercial organization or tenant billed for services.
    aliases: ["Account Holder", "Tenant"]
    kind: entity                    # entity | party_role | event | agreement | identifier | attribute | code | temporal | quantity_measure | relationship
    expected_type: string
  account_owner:
    label: Account Owner
    definition: Role designating the customer responsible for an account.
    kind: party_role
    played_by: customer
    role: owner
    expected_type: string
  customer_id:
    label: Customer ID
    definition: Canonical identifier designating a customer.
    kind: identifier
    domain_entity: customer
    identifies: customer
    identifier_scope: enterprise_sor # global_standard | enterprise_sor | local_source
    expected_type: string
    pattern: "^CUST-[0-9]{4,10}$"
  billing_invoice:
    label: Billing Invoice
    definition: Itemized bill issued to a customer.
    kind: entity
    expected_type: string
  iso_currency_code:
    label: Currency Code
    definition: Three-letter ISO 4217 settlement currency code.
    kind: code
    domain_entity: billing_invoice
    expected_type: string
    allowed_values: ["USD", "EUR", "GBP", "CAD", "JPY"]
  billed_to_customer:
    label: Billed To Customer
    definition: Relationship linking an invoice to its responsible customer.
    kind: relationship
    domain_entity: billing_invoice
    target_entity: customer
    expected_type: string
```

*(Tip: you can also add `pii_category_hint: EMAIL` on sensitive terms so downstream modeling isolates them into `sat_*_pii` automatically.)*

Save a table request (`billing_records.json`) and ground it against the bundled [`example_glossary.yaml`](../../../src/opendv/grounding/providers/glossary/example_glossary.yaml):

```json
{
  "tables": [
    {
      "table_name": "billing_records",
      "columns": [
        {"column_name": "invoice_id", "data_type": "VARCHAR(32)", "is_pk": true, "pk_ord": 1, "nullable": false, "sample_values": ["INV-2026-0001", "INV-2026-0002"]},
        {"column_name": "customer_id", "data_type": "VARCHAR(16)", "nullable": false, "fk_ref": "customers.customer_id", "sample_values": ["CUST-1001", "CUST-1002"]},
        {"column_name": "order_total_amount", "data_type": "DECIMAL(12,2)", "nullable": false, "sample_values": ["199.00", "450.50"]},
        {"column_name": "iso_currency_code", "data_type": "CHAR(3)", "nullable": false, "sample_values": ["USD", "EUR"]},
        {"column_name": "subscription_status", "data_type": "VARCHAR(16)", "nullable": false, "sample_values": ["ACTIVE", "TRIALING"]},
        {"column_name": "etl_run_digest", "data_type": "VARCHAR(64)", "nullable": false, "sample_values": ["run_001", "run_002"]}
      ]
    }
  ]
}
```

```bash
uv run opendv ontology ground --input billing_records.json --knowledge-source glossary --glossary src/opendv/grounding/providers/glossary/example_glossary.yaml --mode deterministic_only --skip-reason "documentation_walkthrough"
```

---

### 4.3 Cold-Start Arbitrary Domains + Sidecars & DB Comments (`Mode 2`)

No existing glossary? Use `domain_mode=arbitrary`. Attach data dictionaries (`--sidecar` supporting `.csv`, `.tsv`, `.xlsx` up to `10 MiB` / `50k` cells, or GFM Markdown) and database comments (`--include-catalog-comments` supporting Databricks UC, DuckDB, SQLite `--`, and Parquet KV metadata):

```bash
# 1. Create an arbitrary-domain project & attach data + dictionary (`include_catalog_comments=True` by default)
uv run opendv project init --project northwind_demo --namespace retail_ops --domain-mode arbitrary
uv run opendv source attach --project northwind_demo --kind sqlite --uri northwind.db --sidecar northwind_dict.csv

# 2. Run Step 4 discovery -> Phase A bootstraps a draft glossary and pauses for review (exit 5)
uv run opendv ontology construct --project northwind_demo --wait

# 3. Steward inspects preview, optionally rejects with feedback or edits YAML, then approves
uv run opendv --json ontology glossary --project northwind_demo --action reject --expected-sha256 <draft_sha> --feedback "Include Employees self-hierarchy and Order Details composite key"
uv run opendv --json ontology glossary --project northwind_demo --action approve --draft-in edited_glossary.yaml --expected-sha256 <draft_sha> --approved-by steward --wait
```

After importing an exported `.opendv.zip` bundle on another machine, imported pins carry `imported_unverified` status until a local steward confirms them:

```bash
uv run opendv --json ontology glossary --project northwind_demo --action confirm --expected-sha256 <imported_sha> --approved-by steward
```

---

### 4.4 Grounding Unstructured Documents (`--doc`, `--profile --doc`, & `--approved-scan-pages`)

Include local `.pdf`, `.docx`, `.md`, or `.txt` files so document definitions, policy rules, and embedded tables feed directly into grounding with page/block/character citation spans (`Gate V4`).

1. **Standalone bottom-up document grounding (`--input --doc` or standalone `--doc` for `SCEN-04`):**

```bash
uv run opendv --json ontology ground --input holdings_req.json --doc data/public_am/am_custody_and_voting_guide.pdf --mode deterministic_only --skip-reason "doc_context"
```

2. **Structured-anchored enrichment (`--profile --doc` + `--approved-scan-pages`):**

Pair a `ProfileBundle` from `model profile` with repeatable `--doc` files (and optional `--approved-scan-pages <doc_id_or_filename>:<p1,p2>` for scanned OCR pages) to retrieve intact `ParsedDocumentIR` structural blocks (`StructuredEnrichmentPacket`) anchored by table/column blind spots, safe non-PII enum literals, and cross-cluster stubs:

```bash
uv run opendv --json ontology ground \
  --profile profile_bundle.json \
  --doc data/public_am/am_custody_and_voting_guide.pdf \
  --doc data/public_am/am_stewardship_domain_notes.md \
  --approved-scan-pages am_custody_and_voting_guide.pdf:4 \
  --query-terms "custody omnibus" \
  --out grounding_resp.json

# Browse PII-safe sections, search blocks, or read sections using pre-parsed --ir
uv run opendv --json ontology docs sections --doc data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json ontology docs search --ir parsed_ir.json --query "omnibus"
uv run opendv --json ontology docs read --ir parsed_ir.json --section "<section_key>"
```

3. **Mode-2 Managed Step-4 enrichment (`"document_scan"`, `browse_documents`, Checks 1–6 & `--steward-control`):**

In Mode-2 projects, Step 4 runs a knowledge-first `"document_scan"` phase (`0` LLM calls when no documents are attached) before Phase A/B, soft-pools document blocks with `cross_cutting_blocks`, and lets `@ontology-first-mate` query `ground_documents(cluster_id=..., table_ids=...)` plus bounded `browse_documents(action="sections"|"search"|"read", ...)` (`<= 4` calls/run). Server-side `verify_and_classify_enrichment_deltas` runs Gate-3 `ONT-AP-001..006` and deterministic Checks 1–6 prose-vs.-schema contradiction detection (quarantining `PII_DISMISSAL` and flagging Checks 1–4 plus Check 6 `RELATIONSHIP_CONTAINMENT_MISMATCH` in `_doc_contradictions_rel.py` as `PROSE_SCHEMA_CONTRADICTION` unless waived via `--ontology-waivers`). Control Steward gating per run with `--steward-control`:
- `structural` *(default)*: completes Step 4 in one pass and risk-tiers staged deltas at Step 5 (`LOW_DESCRIPTIVE` vs. `HIGH_STRUCTURAL`).
- `all`: pauses mid-run (`HOLD_CHECKPOINTED`) on `HIGH_STRUCTURAL` proposals (`AddConcept` wide-table splits, `AddRelationship` hidden links, `is_pii=True`, `SetConceptKeyAuthority`, `AddEnumeration`).
- `off`: auto-applies verified non-conflicting deltas without staging structural holds (agent `is_pii=False` downgrades remain hard-blocked in every mode).

```bash
uv run opendv --json ontology construct --project northwind_demo --steward-control structural --wait
```

---

### 4.5 Stateless External-Agent Pipeline (`Mode 1`, Zero `.opendv/` Writes)

External coding agents (see [`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md)) can run the entire profile -> bootstrap -> ground -> project pipeline locally up to `1,000` tables / `20,000` columns without creating a project DB:

```bash
# 1. Profile files + sidecar + catalog comments (extracts single & composite arity 2..4 PK/FK containment)
uv run opendv --json model profile --sources-file manifest.json --sidecar data_dictionary.xlsx --include-catalog-comments --out profile_bundle.json

# 2. Emit bootstrap packets -> validate draft YAML -> approve locally
uv run opendv --json ontology spec --part all
uv run opendv --json ontology glossary --action emit-packet --profile profile_bundle.json --mode cold_start --out boot_pkts.json
uv run opendv --json ontology glossary --action validate --draft-in draft_glossary.yaml --profile profile_bundle.json
uv run opendv --json ontology glossary --action approve --draft-in draft_glossary.yaml --approved-by steward --out glossary.yaml

# 3. Ground via external rerank packets (or deterministic_only + --doc) and project GraphAOntology YAML
uv run opendv --json ontology ground --profile profile_bundle.json --glossary glossary.yaml --knowledge-source auto --emit-rerank-packets rerank_pkts.json
uv run opendv --json ontology ground --profile profile_bundle.json --glossary glossary.yaml --knowledge-source auto --rerank-results rerank_res.json --out grounding_resp.json
uv run opendv --json ontology project --grounding grounding_resp.json --profile profile_bundle.json --glossary glossary.yaml --out graph_a.yaml

# 4. Optional Mode-1 structured-anchored enrichment retrieval & citation-verified delta projection (zero internal LLM)
uv run opendv --json ontology ground --profile profile_bundle.json --doc data/public_am/am_custody_and_voting_guide.pdf --out anchored_grounding.json
uv run opendv --json ontology project --profile profile_bundle.json --grounding anchored_grounding.json --doc data/public_am/am_custody_and_voting_guide.pdf --enrichment-deltas enrichment_deltas.json --ontology-waivers waivers.json --steward-control structural --out enriched_graph_a.yaml
```

> **Note:** On `ontology project`, `--grounding` is optional when `--enrichment-deltas` + `--doc` are supplied (falling back to `--existing-ontology` or a genesis `GraphAOntology`). Both `--grounding` and `--enrichment-deltas` may be combined, and `--steward-control structural|all|off` partitions verified enrichments into `auto_staged_deltas` (`LOW_DESCRIPTIVE`) vs. `steward_review_deltas` (`HIGH_STRUCTURAL`).

---

### 4.6 Upgrading & Auditing FIBO Pack Releases (`fibo-sync`)

```bash
# Maintainers: compile an upstream EDM Council FIBO release (offline archive or download)
uv run python scripts/vendor_fibo.py --tag master_2026Q3 --out dist/fibo-master_2026Q3.json

# Operators: install the verified JSON pack and audit/repin a project
uv run opendv --json ontology fibo-sync --pack-file dist/fibo-master_2026Q3.json --tag master_2026Q3
uv run opendv --json ontology fibo-sync --check-project am_demo
uv run opendv --json ontology fibo-sync --check-project am_demo --apply-repin
```

---

### 4.7 Python API Example

```python
from pathlib import Path
from opendv.grounding.kernel.overlay import OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models import GraphAOntology, GroundingRequest
from opendv.models.grounding import ColumnEvidence, GroundingPolicy, TableEvidence

def ground_with_fibo() -> None:
    req = GroundingRequest(
        tables=[TableEvidence(table_name="sec_positions", columns=[
            ColumnEvidence(column_name="cusip", data_type="VARCHAR(9)", is_pk=True, nullable=False, sample_values=["037833100", "594918104"])
        ])],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="sdk_example"),
    )
    response = ColumnGroundingEngine(FiboKnowledgeSource()).ground(req)
    print(response.tables[0].columns[0].status)

def ground_with_overlay(glossary_path: Path, wave1_ont: GraphAOntology) -> None:
    req = GroundingRequest(
        tables=[TableEvidence(table_name="invoices", columns=[ColumnEvidence(column_name="cust_id", data_type="VARCHAR(16)")])],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="overlay_example"),
    )
    engine = ColumnGroundingEngine(OverlayKnowledgeSource(GlossaryKnowledgeSource(glossary_path), ontology=wave1_ont))
    draft = engine.ground_symbolic(req)
    response = engine.finalize(req, draft, rerank_results=None)
    print(len(response.tables))
```

---

### 4.8 Vertical Reference Packs, `DomainPack`s, SAP DDIC Sidecars, Key Discovery & `CompetencyQuestionSpec`

1. **Vertical Reference Packs (`providers/pack/`) & Multi-Standard Compiler (`scripts/vendor_pack.py`):**
   Alongside `fibo-core`, Open-DV bundles `4` vertical Pack v2 JCS packs under `src/opendv/grounding/providers/pack/packs/`: `fhir-omop-core` (HL7 FHIR R4 + OHDSI OMOP CDM v5.4), `isa95-gs1-core` (ISA-95 + GS1 EPCIS), `tmf-sid-core` (TM Forum SID), and `schemaorg-b2b` (Schema.org B2B). Compile custom OWL/RDFS, SKOS, or LinkML ontologies offline (`0` runtime `rdflib`) via:

```bash
uv run python scripts/vendor_pack.py --source my_ontology.ttl --pack-id my-domain-core --out dist/my-domain-core-pack.json
```

2. **`6` Pluggable `DomainPack`s (`29` Deterministic Validators):**
   `opendv.models.domain_packs` registers `common`, `finance`, `healthcare`, `manufacturing`, `telecom`, and `erp_sap` (`BUILTIN_DOMAIN_PACK_IDS`) with `29` pure-stdlib format/checksum validators (`is_valid_lei`, `is_valid_npi`, `is_valid_icd10`, `is_valid_loinc`, `is_valid_ndc`, `is_valid_gtin`, `is_valid_gln`, `is_valid_sscc`, `is_valid_vin`, `is_valid_e164`, `is_valid_imei`, `is_valid_imsi`, `is_valid_iccid`, `is_valid_sap_dats`, etc.), `PairedColumnRuleSpec`s, and `AcronymContextGuardSpec`s.

3. **SAP DDIC & DB Catalog Sidecar Parsers + Query-Log Mining:**
   In addition to CSV/TSV/XLSX/Markdown dictionaries, `sources/_sap_ddic_parser.py` ingests offline SAP DDIC exports (`DD02T`, `DD03L`, `DD04T`, `DD07T`, `DD08L`, `DD05S`) for labels, domain fixed values, and composite check-table FKs, while `sources/_sidecar_parsers.py` parses Oracle, PostgreSQL, Snowflake, JSON, and SQL-comment catalog metadata. `storage/query_log_miner.py` (via `service/workflows/_query_log_enrichment.py`) mines `sqlglot` AST equi-joins, aliases, survivorship, and derived metric hints while scrubbing PII literals.

4. **`FastRFD` & `AIND` Containment-Before-Clustering (`sources/fast_rfd.py`, `containment.py`):**
   Before concept clustering, `fast_rfd.py` mines stripped-partition unary/binary approximate functional dependencies (`g3` error `<= 0.02`), and `containment.py` + `_containment_composite.py` compute sentinel-filtered (`N/A`, `UNKNOWN`, `-1`, `00000000`, `99999999`) single and zero-lexical composite (`arity 2..4`) FK-to-PK containment so multi-table joins and sub-entity determinants inform `GlossaryKnowledgeSource` (`_reasoning.py`) and `ColumnGroundingEngine`.

5. **Check 6 Contradictions, Split Conformal + Active Learning & `CompetencyQuestionSpec` (`ONT-AP-006`):**
   - **Check 6 (`RELATIONSHIP_CONTAINMENT_MISMATCH`):** `_doc_contradictions_rel.py` flags prose-proposed relationships whose FK/PK columns exhibit `<= 0` or incompatible data containment unless explicitly waived.
   - **Hybrid Recall, Split Conformal & Active Learning:** `HybridRecallIndex` (`char_ngram.py` 3/4-gram RRF + optional `DenseEmbedderPort`) rescues shorthand/morphological matches, `_conformal.py` forms distribution-free prediction sets preserving the `0.6500` Path-A receipt floor, and `_active_learning.py` prioritizes high-leverage PK/FK holds.
   - **`CompetencyQuestionSpec` (`CQ2Onto` `ONT-AP-006`):** Define business questions in `opendv.models.competency.CompetencyQuestionSpec`; Gate-3 `verifier/_cq_ontology_coverage.py` verifies Steiner connectivity, required attributes, and temporal roles in `GraphAOntology` before modeling.

```python
from opendv.grounding.providers.pack.knowledge_source import ReferencePackKnowledgeSource
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.models import GroundingRequest
from opendv.models.competency import CompetencyQuestionSpec
from opendv.models.domain_packs import get_domain_pack
from opendv.models.grounding import ColumnEvidence, GroundingPolicy, TableEvidence

def vertical_pack_and_cq_example() -> None:
    pack = get_domain_pack("healthcare")
    ks = ReferencePackKnowledgeSource(pack_id="fhir-omop-core")
    req = GroundingRequest(
        tables=[TableEvidence(table_name="providers", columns=[
            ColumnEvidence(column_name="provider_npi", data_type="VARCHAR(10)", is_pk=True, nullable=False, sample_values=["1234567893"])
        ])],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="vertical_pack_example"),
    )
    resp = ColumnGroundingEngine(ks).ground(req)
    cq = CompetencyQuestionSpec(
        cq_id="CQ-HC-001",
        question_text="Which active providers billed encounters in Q1?",
        anchor_concept_uri="http://hl7.org/fhir/Practitioner",
        required_concept_uris=["http://hl7.org/fhir/Encounter"],
    )
    print(pack.pack_id, resp.tables[0].columns[0].status, cq.cq_id)
```

---

## 5. Command, REST & Glossary YAML Reference

### 5.1 Core CLI Flags

| Subcommand | Key Flags | Purpose |
| :--- | :--- | :--- |
| **`ontology spec`** | `--part all\|glossary\|packets\|descriptions\|containment\|enrichment` | Prints live JSON Schemas and enrichment packet guidance for Mode-1 agents. |
| **`ontology docs`** | Subcommands `sections\|search\|read`, `--doc`, `[--ir]`, `[--query]`, `[--section]` | Builds `DocumentBlockIndex`, lists clean document sections, runs lexical block search, or reads a bounded section without full Stage 2 orchestration. |
| **`ontology glossary`** | `--action`, `--project`, `--mode cold_start\|additive_patch`, `--profile`, `--existing-glossary`, `--draft-in`, `--expected-sha256`, `--feedback`, `--approved-by`, `--approve-patch`, `--out`, `--wait` | Mode 1 (`emit-packet\|validate\|approve` without `--project`) or Mode 2 (`bootstrap\|show\|approve\|reject\|confirm` with `--project` + CAS `--expected-sha256`). |
| **`ontology ground`** | `--project \| --input \| --profile`, repeatable `--doc`, repeatable `--approved-scan-pages <doc_id_or_filename>:<p1,p2>`, `--knowledge-source auto\|fibo\|glossary`, `--fibo-pack`, `--glossary`, `--mode agentic\|deterministic_only`, `--skip-reason`, `--emit-rerank-packets`, `--rerank-results`, `--query-terms`, `--out` | Grounds tables and documents (`--profile --doc` emits `enrichment_packets`; `1,000` tables / `20,000` cols locally; HTTP edge limits `50` tables / `500` cols). |
| **`ontology project`** | `--profile`, optional `--grounding`, `[--existing-ontology]`, `[--glossary\|--fibo-pack]`, repeatable `--doc`, repeatable `--approved-scan-pages`, `--enrichment-deltas`, `[--ontology-waivers]`, `--steward-control structural\|all\|off`, `--out` | Projects grounded evidence, composite PK/FK containment, and Gate-`V4`-verified `EnrichmentDeltaBatch` proposals into `GraphAOntology` YAML. |
| **`ontology construct`** | `--project`, `--discovery-mode incremental_new\|incremental_reverify\|full_rebuild`, `--hint`, `--wave`, `--steward-control structural\|all\|off`, `--wait` | Runs full managed Stage 2 discovery (including `"document_scan"` + cluster-anchored `ground_documents`) and stages risk-tiered `OntologyDelta`s. |
| **`ontology fibo-sync\|qa`** | `--pack-file --tag`, `--check-project [--apply-repin]` / `--query --top-k` | Installs FIBO releases, audits/repins project URIs, or searches FIBO terms. |
| **`model profile` / `source attach`** | `--sidecar PATH`, `--include-catalog-comments` | Attaches tabular data dictionaries and DB column/table comments. |

### 5.2 REST Endpoints (`127.0.0.1:8420`)

- `POST /api/v1/ontology/ground` — Standalone or project-backed grounding (`<= 50` tables / `500` cols, `<= 8 MiB` glossary upload). Local asset paths are restricted to loopback requests inside trusted workspace roots.
- `POST /api/v1/projects/{id}/ontology/glossary/{bootstrap,approve,reject,confirm}` — Managed glossary workflow requiring `expected_draft_sha256` / `expected_glossary_sha256` in JSON body (optional `If-Match: <sha256>` header supported on `approve`/`reject`/`confirm`).

---

## 6. Privacy & Receipt Safety

1. **Pre-Masking Shape Stats:** Value lengths, min/max bounds, and enum sets are cleared automatically (`pii_suppressed=True`) whenever PII is detected, while structural regex validity (such as CUSIP/LEI/IBAN checks) is recorded without storing raw PII.
2. **Sample-Free LLM Prompts:** Agentic reranking never sends raw `sample_values`, `observed_enum_values`, or raw URIs—only stripped column shapes and fenced descriptions (`<<<UNTRUSTED_TABLE_DATA_{n}>>>`).
3. **Zero Placeholder Leaks (`REDACTED_PLACEHOLDER_LEAK`):** Free-text notes strip raw PII spans cleanly without inserting `[REDACTED_*]` tokens before prompt truncation.
4. **Tamper-Evident Receipts & Draft Quarantine:** Unapproved Phase-A drafts run with `origin_kind="draft_glossary"` and produce **`0`** `server_verified` receipts. Imported `.opendv.zip` pins stay `imported_unverified` until `--action confirm`.
5. **Structured-Anchored Document Privacy, Scan Consent & Wave Locks (`Gate V4`):**
   - Anchor queries only expose low-cardinality enum literals when `looks_like_enum=True`, `pii_suppressed=False`, `not pii_tags`, and `find_pii_spans(val) == []`; retrieved document blocks run through `find_pii_spans()` + `sanitize_untrusted_text()` (`blocks_dropped_pii`) and are fenced inside `<untrusted_document_evidence>`.
   - Unapproved scanned PDF pages (`needs_ocr=True`) are excluded identically in Mode 1 and Mode 2 unless listed in `--approved-scan-pages` / `source approve-scan` (`UNREDACTED_SCAN_BLOCKED`, `pages_skipped_unapproved_scan`).
   - Unified Layer-2 `verifier/_citation_verify.py` (`Gate V4`) snaps line-wrapped PDF quotes back to canonical raw offsets and rejects any citation overlapping `find_pii_spans()` (`REDACTED_PLACEHOLDER_LEAK`).
   - Wave N+1 `EvolutionLockSpec` collisions (e.g., locked Hub BK overrides or `is_pii=True` on locked Satellites) downgrade to Steward advisories / `sal_*` crosswalks instead of crashing Gate `V5`, while agent `UpdateAttributeMetadata(is_pii=False)` downgrades fail closed (`ONT_EVO_CONTRACT_VIOLATION`) across all `--steward-control` modes.

---

## 7. Troubleshooting Common Errors

| Symptom / Error Code | HTTP / Exit | Why & How To Fix |
| :--- | :---: | :--- |
| **`AGENT_NOT_CONFIGURED`** | `422` / `2` | `ground` ran in `agentic` mode without an API key/harness. Configure a provider (`opendv settings set`) or pass `--mode deterministic_only --skip-reason "..."`. |
| **`SYNTAX_INVALID_ARGUMENT`** | `400` / `2` | Invalid UTF-8 BOM in JSON, `--api-url` used with Mode 1, YAML `&`/`*` anchors, ReDoS regex `pattern`, oversized glossary (`> 8 MiB`), or HTTP payload `> 50` tables / `> 500` cols. |
| **`ARCHIVE_SIZE_LIMIT_EXCEEDED`** | `413` / `2` | XLSX sidecar exceeded `10 MiB` archive, `64 MiB` XML, `100:1` ratio, or `50,000` cells. Export the sheet to CSV or split it. |
| **`HOLD_CHECKPOINTED`** | `202` / `5` | `domain_mode=arbitrary` paused for steward glossary review. Run `ontology glossary --project <id> --action approve\|reject --expected-sha256 <sha>`. |
| **`REVISION_CONFLICT`** | `409` / `4` | Missing, `"*"`, or stale `--expected-sha256` / `If-Match`. Re-read the active draft/pin SHA-256 and retry. |
| **`ONT_EVO_CONTRACT_VIOLATION`** | `422` / `2` | Proposal cited an unverified, `draft_glossary`, `skos:relatedMatch`, or `imported_unverified` receipt. Approve/confirm the glossary first. |
| **`ARCHIVE_SECURITY_VIOLATION`** | `422` / `2` | Symlink, traversal path, or XML `<!ENTITY>` detected inside ZIP/XLSX sidecar. Provide a clean file without external entities or symlinks. |
| **`UNREDACTED_SCAN_BLOCKED`** | `422` / `2` | Enrichment or citation targeted a scanned PDF page (`needs_ocr=True`) not approved for egress. Run `opendv source approve-scan` (Mode 2) or pass `--approved-scan-pages <doc_id_or_filename>:<p1,p2>` (Mode 1). |
| **`CITATION_SPAN_UNRESOLVED`** | `422` / `2` | `verbatim_quote` could not resolve to canonical page text (or `len(quote) < 12` outside headings/tables). Re-copy an exact >= 12-char substring from the retrieved `block_id` on `page_number`. |
| **Masked PII stays `AMBIGUOUS`** | Exit `0` | Samples were `<MASKED_PII>` without precomputed shape stats (`unverified_masked_values`). Profile sources via `source attach` or `model profile` first. |
