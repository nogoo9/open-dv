# Open-DV Ontology Grounding Component (`src/opendv/grounding/`)

The **Ontology Grounding Component** (`src/opendv/grounding/`, Layer 2a / Steps 2–5) resolves operational table columns, catalog/sidecar descriptions, value shapes, unstructured document citations, and composite PK/FK containment signals into calibrated semantic concepts (`MATCHED`, `AMBIGUOUS`, `NO_MATCH`) and tamper-evident `GroundingReceipt`s before Data Vault 2.0 synthesis.

## System & Component Architecture

```mermaid
flowchart TB
    L4["Layer 4: Service Orchestration<br/>(Phase A Bootstrap -> Steward Hold -> Phase B Grounding, Composite Projection, fibo_pack_ops)"] --> L2A["Layer 2a: opendv.grounding"]
    L2B["Layer 2b: sources/<br/>(Pre-masking ColumnShapeStats, Sidecars, Catalog Comments, Composite Containment)"] --> L2A
    subgraph L2A_IN ["src/opendv/grounding/"]
        ST["structured/<br/>DF Boilerplate Cleaner + Secondary BM25 + Stage 1-3 Engine"] --> KR["kernel/<br/>Posting-List BM25 + Logit-Normal Calibration + pii_core + Overlay"]
        UN["unstructured/<br/>Structured-Anchored Block Retriever (_anchors, _retriever) &amp; Mention/Table Extractor (Gate V4)"] --> KR
        KR --> SPI["spi.py: KnowledgeSource Protocol"]
        SPI --> FIBO["providers/fibo/ (Pack v2: 2,240 classes)"]
        SPI --> GLOS["providers/glossary/ (YAML Glossaries, 10 kinds)"]
    end
```

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Synchronous Layer-2a Engine** | Keep `opendv.grounding` 100% pure synchronous Python; keep async LLM/DB I/O in Layer 4. | Allows identical execution across Mode-1 stateless CLI, Mode-2 managed Step 4, MCP tools, and unit tests without asyncio/DB lock coupling. |
| **Pluggable `KnowledgeSource` SPI** | Unify FIBO Pack v2, YAML glossaries, and Wave overlays behind one Protocol + Logit-Normal calibration. | Avoids hardcoding financial ontology assumptions into scoring math while keeping arbitrary-domain cold starts calibrated. |
| **Runtime JSON Pack (`0` `rdflib`)** | Compile EDM Council FIBO TTL at build time (`scripts/vendor_fibo.py`) into static JCS JSON. | Cuts cold-start latency to milliseconds and eliminates heavy OWL/RDF dependencies from runtime environments. |
| **Phase A -> Hold -> Phase B (`arbitrary`)** | Generate `BootstrapDraftOutput` first (`0` receipts), require Steward approval, then ground once post-pin. | Prevents unverified AI-invented glossary terms from silently self-certifying `server_verified` receipts without human sign-off. |
| **Structured-Anchored Enrichment, `"document_scan"` & Checks 1–5** | Run knowledge-first `"document_scan"` before Phase A/B (`0` LLM calls when `docs == []`), soft-pool blocks with `cross_cutting_blocks`, expose `browse_documents` / `opendv ontology docs` + `ONT-AP-001..005` + Checks 1–5 contradictions, verify spans via unified Layer-2 `verifier/_citation_verify.py`, and risk-tier deltas (`--steward-control structural\|all\|off`). | Replaces blind prose mining with deterministic blind-spot/enum-anchored retrieval, bounded section browsing, and single-pass Step-5 steward confirmation without Stage-3 citation bloat (`_compact_ont()`). |

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/grounding/README.md`](README.md)) | All | Component architecture diagram, tradeoffs, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Step-by-step walkthroughs for FIBO, custom YAML glossaries, arbitrary cold starts, sidecars, `--doc`, Mode-1 stateless flows, `fibo-sync`, and troubleshooting. |
| **Architecture Designs** | Architects & Reviewers | [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) · [`arbitrary-domain-grounding-and-glossary-bootstrap.md`](../../designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) · [`unstructured-ontology-grounding-and-step4-unification.md`](../../designs/unstructured-ontology-grounding-and-step4-unification.md) · [`structured-anchored-unstructured-enrichment.md`](../../designs/structured-anchored-unstructured-enrichment.md) · [`generalize-unstructured-document-enrichment.md`](../../designs/generalize-unstructured-document-enrichment.md) |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Layer-2a/2b `V2_LAYER_BANS` import contract, module map, `D16` token budget, `BootstrapDraftOutput` rules, extension recipes, and PR checks. |
| **Mode-1 External-Agent Skill** ([`.agents/skills/opendv-grounding/SKILL.md`](../../../.agents/skills/opendv-grounding/SKILL.md)) | External Coding Agents | Normative 6-step stateless Mode-1 CLI workflow (`ontology spec` -> `model profile` -> `ontology glossary` -> `ontology ground` -> `ontology project` -> `model verify`). |
