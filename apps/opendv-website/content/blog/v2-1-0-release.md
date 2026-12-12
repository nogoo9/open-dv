# Open-DV v2.1.0 Changelog

**Released:** `2026-12-11` · Consolidates and supersedes prereleases `2.1.0rc1` and `2.1.0rc2`.

```bash
pip install -U open-dv-py && opendv serve
# Or from source: uv sync && uv run opendv serve
uv run opendv --json skills list
uv run opendv skills export --skill data-vault-2-modeling --target agents
```

## Added

- **Cross-Domain Unstructured Document Enrichment (`#269`):** Knowledge-first Stage-2 `"document_scan"` (`0` LLM calls when no docs are attached) with Precedence Ladder, heading-less topical sliding windows, soft table-to-document pooling (`cross_cutting_blocks`), synchronous `ONT-AP-001..003` (`--ontology-waivers`) + Gate-`V6b` `ONT-AP-001..005`, bounded `browse_documents` MCP (`<= 4` calls), Mode-1 `opendv ontology docs {sections,search,read}`, atomic `agy` `post_pin_digest` gating, and Checks 1–5 `PROSE_SCHEMA_CONTRADICTION` / `PII_DISMISSAL` staging.
- **Structured-Anchored Retrieval & Provenance (`_compact_ont()`):** `ClusterAnchorInventory` queries (cryptic DDL stem expansion, safe non-PII enum literals, sidecar/catalog comments, blind spots, cross-cluster stubs) over `DocumentBlockIndex` (`<= 48 KiB`), extended `36`-op `OntologyDelta` provenance (`description`, `synonyms`, `source_citations`), CLI flags (`--enrichment-deltas`, `--doc`, `--approved-scan-pages`, `--query-terms`, `--steward-control structural|all|off`), and compacted `_compact_ont()` Stage-3 handoffs (`src/opendv/modeling/_prompt_helpers.py`).
- **Unified Layer-2 Gate `V4` (`src/opendv/verifier/_citation_verify.py`):** Unified span resolution across CLI, Stage 2, and Stage 3 (`--profile --doc` on `ontology ground`, `--enrichment-deltas` on `ontology project`) with PDF newline/hyphen snap-back, `block.spans` narrowing, `approved_scan_pages` OCR gating, ISO-7064 Mod-97 IBAN validation (`is_valid_iban()`), and email/chat speaker-attribution splitting.
- **Stage 1 Multi-File Upload Queue, Local OCR & Catalog:** Bounded concurrent `Stage1JobManager` ingestion with store-owned SSE (`/stage1/jobs/events`), eager local Tesseract OCR (`OcrPageReceipt`, `auto_approve_ocr`), and server-paginated `/evidence/catalog`.
- **Stage 2 Governance, Glossary Editor & Offline Guide:** Lazy-loaded CodeMirror 6 YAML editor paired with CST-parsed `GlossaryVisualView`, `100%` source-column accountability commit gate (`ONT_EVO_CONTRACT_VIOLATION`), four-state column exclusions, `StagedCandidateSpec` confirmation, inline `TermHint` tooltips, and offline `/guide?tab=glossary`.
- **Stage 3 Live Telemetry, Generalized Interrupts & Decisions:** Live `ModelingProgressPayload` SSE (`LiveModelingProgressPanel`), read-only `Z0–Z4` draft previews (`/runs/{rid}/preview`, `RUNTIME_USER_VERSION = 4`), unified `@ship-vault` + `V7` `HIGH_LOCK_IN` interrupts (`max_interrupt_rounds` `0..4`), and persisted `ArtifactKind.MODELING_DECISION` records.
- **Bundled Data Vault 2.0 Skills & CLI (`100` Subcommands):** Wheel-bundled `opendv/skills/`, `opendv skills list|export`, `opendv model spec --part skill [--topic]`, `opendv://skills/...` MCP resources, `RemediationHint.skill_ref`, and offline `tiktoken` `cl100k_base` BPE vocabulary.

## Changed

- **PyPI Package Identity & Offline Assets:** Renamed distribution to `open-dv-py` (retaining `opendv` Python package and CLI entrypoint), bundling prebuilt Web Workbench static assets directly in the wheel and publishing via PyPI OIDC Trusted Publishing.
- **Stage 1 Library Split & Default Steward Control:** Separated `Sources` and `Catalog` views under `/evidence/catalog`; defaulted `--steward-control` to `structural`.

## Fixed

- **Stage 2 Discovery-to-Commit Bindings (`#267`):** Format-agnostic `AP-12` enumeration guard with `ONT-AP-002` parity, deterministic BK hold re-entry and `AddConcept` binding backfill, compiled-draft `POST /ontology/accountability` parity, and manual `user_excluded` controls.
- **Stage 3 DV 2.0 Verifier & DuckDB Prover Parity (`#265`):** Resolved 9 parity gaps across `hint_survey` `P4` ranking, `DV-DYN-004` CDC remediation, `DV-DYN-006`/`007` completeness & Pass-2 RI superseding, `Alg A.4` `>= 5`-Hub mega-link splits, `DV-AP-012` `MAS` exclusion, composite `driving_keys` `ESAT_INTERVALS`, `estimate_sat_write_amplification()`, `locks`/`physical_aliases` forwarding, and skill `antipattern-catalog.md` parity.
- **Platform Reliability & Telemetry:** Hardened Windows read-only directory cleanup (`_rmtree_win_safe`), null-safe optional attribute description checks in citation verification, SSE reload hydration, post-hold/horizon/hint SSE reconnect, and sharded turn accounting.

## Security & Governance

- Fail-closed rejection of agent `is_pii=False` downgrades and `find_pii_spans()` / `<MASKED_PII>` overlaps during Gate `V4` citation checks.
- Wave `N+1` `is_pii=True` lock collisions converted into Steward advisories rather than destructive schema mutations.
- Bidirectional `409 PROJECT_JOB_ACTIVE` mutual exclusion between Stage 1 ingestion and Stage 2/3 runs.

## Related References

- [Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/)
- [Open-DV Current System Architecture](/blog/architecture/)
- [Open-DV V2 Technical Whitepaper](/blog/technical-whitepaper/)
- [Ontology Construction Deep Dive (Part 1)](/blog/ontology-concepts-attributes-enums/)
- [Agentic Data Vault 2.0 Modeling Deep Dive (Part 1)](/blog/agentic-modeling-context-and-synthesis/)
