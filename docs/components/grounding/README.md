# Open-DV Ontology Grounding Component (`src/opendv/grounding/`)

The **Ontology Grounding Component** (`src/opendv/grounding/`, Layer 2a / Steps 2–5) resolves operational table columns, catalog/sidecar descriptions, value shapes, unstructured document citations, and composite PK/FK containment signals into calibrated semantic concepts (`MATCHED`, `AMBIGUOUS`, `NO_MATCH`) and tamper-evident `GroundingReceipt`s before Data Vault 2.0 synthesis.

## System & Component Architecture

```mermaid
flowchart TB
    L4["Layer 4: Service Orchestration<br/>(Phase A Bootstrap -> Steward Hold -> Phase B Grounding, Active Learning, Query-Log &amp; Composite Projection)"] --> L2A["Layer 2a: opendv.grounding"]
    L2B["Layer 2b: sources/ &amp; models/domain_packs.py<br/>(FastRFD, AIND Containment, SAP DDIC &amp; Sidecars, 6 DomainPacks / 29 Validators)"] --> L2A
    subgraph L2A_IN ["src/opendv/grounding/"]
        ST["structured/<br/>DF Boilerplate Cleaner + Secondary BM25 + Stage 1-3 Engine"] --> KR["kernel/<br/>HybridRecallIndex (BM25 + char_ngram + DenseEmbedderPort) + Split Conformal (_conformal.py) + pii_core + Overlay"]
        UN["unstructured/<br/>Structured-Anchored Block Retriever (_anchors, _retriever) &amp; Mention/Table Extractor (Gate V4)"] --> KR
        KR --> SPI["spi.py: KnowledgeSource &amp; DenseEmbedderPort"]
        SPI --> FIBO["providers/fibo/ (FIBO Pack v2: 2,240 classes)"]
        SPI --> PACK["providers/pack/ (ReferencePackKnowledgeSource: 4 Vertical JCS Packs)"]
        SPI --> GLOS["providers/glossary/ (YAML Glossaries, 10 kinds, _reasoning.py)"]
    end
```

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Synchronous Layer-2a Engine** | Keep `opendv.grounding` 100% pure synchronous Python; keep async LLM/DB I/O in Layer 4. | Allows identical execution across Mode-1 stateless CLI, Mode-2 managed Step 4, MCP tools, and unit tests without asyncio/DB lock coupling. |
| **Pluggable `KnowledgeSource` SPI & `6` `DomainPack`s** | Unify FIBO Pack v2, `ReferencePackKnowledgeSource` (`fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`), YAML glossaries (`_reasoning.py` DAG/domain-range/validator alignment), and Wave overlays behind one Protocol + `6` `DomainPack`s (`29` deterministic validators). | Avoids hardcoding financial ontology assumptions into scoring math while supporting regulated verticals and arbitrary-domain cold starts without runtime `rdflib`. |
| **Runtime JSON Packs (`0` `rdflib`)** | Compile OWL/RDFS, SKOS, and LinkML sources at build time (`scripts/vendor_pack.py` / `scripts/vendor_fibo.py`) into `5` static JCS JSON packs. | Cuts cold-start latency to milliseconds and eliminates heavy OWL/RDF dependencies from runtime environments. |
| **Hybrid Subword Recall & Split Conformal Prediction** | Pair `LexicalIndex` BM25 with `HybridRecallIndex` (`char_ngram.py` 3/4-gram RRF + optional `DenseEmbedderPort`), SHA-cached bundle indexes, and distribution-free `_conformal.py` sets preserving the `0.6500` Path-A receipt floor + structural active learning (`_active_learning.py`). | Captures shorthand/morphological drift and ranks high-leverage PK/FK holds first without sacrificing calibrated `MATCHED`/`AMBIGUOUS`/`NO_MATCH` guarantees. |
| **Phase A -> Hold -> Phase B (`arbitrary`)** | Generate `BootstrapDraftOutput` first (`0` receipts), require Steward approval, then ground once post-pin. | Prevents unverified AI-invented glossary terms from silently self-certifying `server_verified` receipts without human sign-off. |
| **Structured-Anchored Enrichment, Checks 1–6 & `CQ2Onto`** | Run knowledge-first `"document_scan"` before Phase A/B (`0` LLM calls when `docs == []`), soft-pool blocks with `cross_cutting_blocks`, expose `browse_documents` / `opendv ontology docs` + `ONT-AP-001..006` (`CompetencyQuestionSpec` `CQ2Onto`) + Checks 1–6 contradictions (`_doc_contradictions_rel.py` Check 6 `RELATIONSHIP_CONTAINMENT_MISMATCH`), verify spans via `verifier/_citation_verify.py`, and risk-tier deltas (`--steward-control structural\|all\|off`). | Replaces blind prose mining with deterministic blind-spot/enum-anchored retrieval, containment-checked relationship validation, and competency-question coverage without Stage-3 citation bloat (`_compact_ont()`). |

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/grounding/README.md`](README.md)) | All | Component architecture diagram, tradeoffs, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Step-by-step walkthroughs for FIBO, custom YAML glossaries, arbitrary cold starts, sidecars, `--doc`, Mode-1 stateless flows, `fibo-sync`, and troubleshooting. |
| **Architecture Designs** | Architects & Reviewers | [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) · [`arbitrary-domain-grounding-and-glossary-bootstrap.md`](../../designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · [`unstructured-ontology-grounding-and-step4-unification.md`](../../designs/unstructured-ontology-grounding-and-step4-unification.md) · [`structured-anchored-unstructured-enrichment.md`](../../designs/structured-anchored-unstructured-enrichment.md) · [`generalize-unstructured-document-enrichment.md`](../../designs/generalize-unstructured-document-enrichment.md) |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Layer-2a/2b `V2_LAYER_BANS` import contract, module map, `D16` token budget, `BootstrapDraftOutput` rules, extension recipes, and PR checks. |
| **Mode-1 External-Agent Skill** ([`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md)) | External Coding Agents | Normative 6-step stateless Mode-1 CLI workflow (`ontology spec` -> `model profile` -> `ontology glossary` -> `ontology ground` -> `ontology project` -> `model verify`). |
