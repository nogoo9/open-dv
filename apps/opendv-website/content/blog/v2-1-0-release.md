# Open-DV v2.1.0 Release Notes

Open-DV `v2.1.0` adds generalized structured-anchored document enrichment (`#269`) with unified Layer-2 Gate `V4` verification, Workbench Stage 1–3 governance controls, offline `/guide?tab=glossary` + `TermHint` tooltips, live modeling progress visibility, bundled Data Vault 2.0 agent skills, and verified parity fixes across the modeling engine and DuckDB prover.

## Highlights

### Structured-Anchored Unstructured Enrichment & Unified Gate `V4`

Unstructured PDFs, `.docx` specs, and Markdown notes now anchor directly onto profiled database catalogs (`ClusterAnchorInventory` + 4-signal `DocumentBlockIndex` over intact `ParsedDocumentIR` blocks):

- **Cryptic Column, Chat-Split & Data-First Gate Enforcement (`#269`):** Runs deterministic `"document_scan"` across arbitrary domains, strips repeating PDF headers/footers, splits informal email/chat speaker attributions cleanly around PII (plus ISO-7064 Mod-97 `is_valid_iban()`), pools blocks via `cross_cutting_blocks`, adds Mode-1 `opendv ontology docs {sections,search,read}` and synchronous `ONT-AP-001..003` with Tier-1 data-first enforcement (`--ontology-waivers`), surfaces attribute descriptions, `synonyms`, hidden cross-table relationships, Tier-1 `KeyAuthorityPattern` hierarchies, and compacts `Graph A` via `_compact_ont()` for Stage 3 (`@ship-vault`).
- **Unified Layer-2 Gate `V4` & Mode-1 Zero-LLM Support:** `src/opendv/verifier/_citation_verify.py` enforces PDF newline/hyphen snap-back, `block.spans` narrowing, `approved_scan_pages` OCR gating, and PII overlap rejection across CLI, Stage 2, and Stage 3 (`--profile --doc` on `ontology ground` plus `--enrichment-deltas` on `ontology project`).
- **Steward Control Tiers & Multi-Wave Safety:** `--steward-control structural|all|off` (default `structural`) partitions Step-5 deltas by risk without double-gating, hard-blocks agent `is_pii=False` downgrades, and converts Wave `N+1` `is_pii=True` lock collisions into Steward advisories.

### Stage 1 Multi-File Upload Queue, Local OCR & Catalog

Stage 1 now processes multi-file drops through a bounded concurrent `Stage1JobManager` queue with real-time store-owned SSE progress (`/stage1/jobs/events`), eager local Tesseract OCR (`OcrPageReceipt`, retroactive `auto_approve_ocr`, and `/system/doctor` `parsing_capabilities`), a server-paginated `/evidence/catalog` browser separating `Sources` and `Catalog`, and bidirectional `409 PROJECT_JOB_ACTIVE` mutual exclusion.

### Stage 2 Column Accountability & Side-by-Side Glossary Editor

Stage 2 replaces inline YAML textareas with a lazy-loaded CodeMirror 6 editor paired with a live CST-parsed Glossary Visual Preview, inline **`TermHint`** field tooltips, and the bundled offline **`/guide?tab=glossary`** (`Ontology Lifecycle Glossary`). It enforces 100% source-column accountability before commit (`ONT_EVO_CONTRACT_VIOLATION`) with explicit four-state column exclusions, isolates tentative `r8` matches behind human confirmation, deduplicates multi-run staged operations, and places the Focused Concept Graph directly inside Ontology Explorer. Issue `#267` fixes across concept-attribute `table_binding` and `AP-12` enumeration guards are included.

### Stage 3 Live Modeling Visibility, Generalized Interrupts & Decisions

Stage 3 adds live `ModelingProgressPayload` SSE telemetry (`LiveModelingProgressPanel`), read-only `Z0–Z4` draft previews persisted in `.runtime/runtime.sqlite` (`RUNTIME_USER_VERSION = 4`), unified `@ship-vault` and `V7` `HIGH_LOCK_IN` interrupt handling, and durable `ArtifactKind.MODELING_DECISION` records (`Decisions` tab, Stage 4 rebuild cue UI, REST/CLI CRUD, and sealed-wave pinning). Issue `#265` resolves 9 DV 2.0 verifier and prover parity gaps across `hint_survey`, `DV-DYN-004`/`006`/`007`, `Alg A.4`, `DV-AP-012` (including `MAS` exclusion), composite `driving_keys`, and write-amplification estimation.

### Bundled Data Vault 2.0 Skills, PyPI (`open-dv-py`) & Unified CLI (`100` Subcommands)

Teams can now install `open-dv-py` directly (with prebuilt Web Workbench static assets and offline `tiktoken` `cl100k_base` BPE fallback) or run from source to launch the Workbench and export Data Vault 2.0 skills:

```bash
pip install open-dv-py && opendv serve
# Or from source: uv sync && uv run opendv serve
uv run opendv --json skills list
uv run opendv skills export --skill data-vault-2-modeling --target agents
```

## Further Reading

- [Ontology Construction Deep Dive (Part 1): Concepts, Attributes, Enumerations, and Links](/blog/ontology-concepts-attributes-enums/)
- [Open-DV Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/)
- [Open-DV Current System Architecture](/blog/architecture/)
- [Agentic Data Vault 2.0 Modeling Deep Dive (Part 1)](/blog/agentic-modeling-context-and-synthesis/)
- [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/)
