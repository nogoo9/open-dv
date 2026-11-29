# Open-DV Ontology Grounding Engine (`src/opendv/grounding/`)

The **Ontology Grounding Component** (`src/opendv/grounding/`, Layer 2a / Steps 2–5) resolves operational table columns, value shapes, source tables, unstructured documents (`.pdf`, `.docx`, `.md`, `.txt`), and embedded document tables into calibrated semantic concepts, properties, relationships, enumerations, and tamper-evident `GroundingReceipt`s before Data Vault 2.0 synthesis (`src/opendv/modeling/`).

- **Standalone & Agentic Grounding (`opendv ontology ground` / `POST /api/v1/ontology/ground`):** Supports structured tables (`--input`), standalone/mixed unstructured documents (`--doc`), or project sources (`--project`), combining deterministic lexical/checksum/evidence scoring with Logit-Normal / `document_evidence` confidence intervals and optional Layer-4 LLM disambiguation (`agentic` default, or audited `deterministic_only`).
- **Step-4 Discovery Integration (`opendv ontology construct` & MCP `ground_columns` / `ground_documents`):** Supplies synchronous `<= 64 KB` candidate choices for both structured tables and unstructured documents across all harnesses (`agy --sandbox`, `claude-cli`, `claude`, `gemini`), server-minted `document_concept` / `document_table` / `column` / `table_anchor` `GroundingReceipt`s, and `GraphAOntology` `OntologyDelta` projections with multi-wave `OverlayKnowledgeSource` continuity (`AP-11`).
- **Pluggable Knowledge Sources (`KnowledgeSource` SPI & Persistent Glossaries):** Ships with upgraded **FIBO Pack v2** (`2.0.0`, `master_2026Q3`: `2,240` classes, `767` properties, `942` individuals), domain-neutral **YAML Glossaries** (`GlossaryKnowledgeSource`), and **Project Glossaries** (`opendv project settings set --glossary` persisted monotonically via `project_glossary` revisions and composed via `CompositeKnowledgeSource`).
- **Build-Time Sync & Runtime Drift Ops (`scripts/vendor_fibo.py` & `opendv ontology fibo-sync`):** Compiles upstream EDM Council FIBO releases into canonical Pack v2 JSON at build time (zero `rdflib` in `src/opendv/`) and audits/repins committed project URIs in pure JSON at runtime.

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/grounding/README.md`](README.md)) | All | Overview, execution modes, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators, Stewards & External Agents | Steps 2–5 placement, structured & unstructured workflows, CLI/REST/MCP parameters, glossary YAML schema, calibrated defaults, worked examples with real outputs, PII/receipt safety, & troubleshooting. |
| **Structured Grounding & FIBO Pack Design** | Architects & Reviewers | [`ontology-grounding-engine-and-fibo-pack.md`](../../designs/ontology-grounding-engine-and-fibo-pack.md) |
| **Unstructured Grounding & Step-4 MCP Design** | Architects & Reviewers | [`unstructured-ontology-grounding-and-step4-unification.md`](../../designs/unstructured-ontology-grounding-and-step4-unification.md) |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Developers | Layer-2a `V2_LAYER_BANS` import contract, module-by-module map (`structured/`, `unstructured/`, `kernel/`, `providers/`), `< 5,000`-token `D16` rules, extension recipes, & PR verification gates. |
