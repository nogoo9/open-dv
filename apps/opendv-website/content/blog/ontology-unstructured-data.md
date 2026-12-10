# Building Shared Ontologies from Unstructured Documents

Structured schemas record what is stored in database tables today, but key business semantics—eligibility thresholds, collateral haircut schedules, key authority hierarchies, and regulatory definitions—often live only in PDFs, `.docx` specifications, and Markdown policy notes. Treating documents as unstructured prose that gets pasted straight into an LLM prompt breaks three invariants simultaneously: PII leaks onto the wire, citation offsets drift whenever text is redacted in place, and every downstream Data Vault verification gate loses cryptographic provenance.

`open-dv` V2 solves this with two decoupled layers: **Layer-2 parsing (`src/opendv/parsing/`)** builds an immutable raw intermediate representation (`ParsedDocumentIR`), and **Layer-2a unstructured grounding (`src/opendv/grounding/unstructured/`)** pairs deterministic bottom-up extraction (`Module 1B`) with **structured-anchored block retrieval** (`_anchors.py`, `_retriever.py`) so attached policies enrich database tables safely before Step 4 or Stage 3 touches a page.

## Local Parsing Formats and Immutable Raw Pages

Ingestion stays completely local through `ParsingService` (`src/opendv/service/parsing_svc.py`), enforcing workspace path containment, symlink rejection, and decompression bounds (`<= 250 MiB`, `<= 500` archive entries, compression ratio guards via `BoundedZipReader`) before invoking format-specific `FormatParser` adapters:

- **PDF (`liteparse`):** Extracts text, layout coordinates, bounding boxes, and optional rendered PNG screenshots locally with partial `--pages` window pushdown (`ocr_enabled = False` by default so third-party model weights never auto-download).
- **Word (`python-docx`):** Traverses XML body nodes in strict document order (`<w:p>`, `<w:tbl>`, `<w:sdt>`) and expands rectangular grid spans (`gridSpan` / `vMerge`) so multi-section specifications preserve reading sequence and table alignment.
- **Markdown & Text:** Emits virtual section slices (`ParsedDocumentIR.pages[]`) with normalized SHA-256 checksums (`canonical_text_sha256`).

Every adapter separates **immutable raw text** (`PageSlice.canonical_text`) from structural overlays (`DocumentOutlineNode[]`, `DocumentBlock[]`, and `ParseProvenance`). Keeping the raw normalized page intact inside `ParsedDocumentIR` is deliberate: downstream Step 5 citation lookup (`citations.py`) and Step 6 Gate `V4` (`Algorithm A.9b`) verify exact verbatim quotes, occurrence indices, and `canonical_text_sha256` against unmodified page slices.

![Unstructured parsing and PII protection pipeline from PDF/DOCX/Markdown adapters through ParsedDocumentIR, deterministic PII span detection, and shrink-rule raw citations](/images/blog/ontology-unstructured-data/unstructured-parsing-redaction-flow.svg "Local parsing produces immutable raw PageSlice records while deterministic PII gates scrub Model Egress views and shrink quote windows around sensitive spans.")

## Scanned Page Classification and Fail-Closed OCR

Mixed enterprise PDFs regularly combine digital text pages with rasterized schedules or scanned signatures. Instead of silently indexing empty strings from image-only pages, `open-dv` applies an empirical density predicate (`is_page_scanned_or_low_density`):

```text
is_scanned = (non_whitespace_chars < 50 AND image_block_count >= 1) OR (non_whitespace_chars < 15)
```

Under `MODEL_EGRESS` trust boundaries (Step 3–4 prompts, `DocumentMap` projections, and `opendv mcp serve --profile parsing`), unapproved scanned pages missing optional `pytesseract` (`opendv[ocr]`) fail closed with `UNREDACTED_SCAN_BLOCKED` or `DRIVER_MISSING`—in contrast to `LOCAL_HUMAN_IO` (local Python API and direct CLI viewing), where redaction stays off unless opted into with `--redact`. When optical recognition is enabled and approved, Word-box coordinates stay clamped to `[0.0, 1.0]` so sensitive spans can be blacked out directly on rendered PNG screenshots (`Pillow` opaque fills) without re-implementing pixel encoders.

## Deterministic PII Protection Before Any Model Egress

Because redacting raw page text in place would invalidate character offsets for Gate `V4`, PII hygiene operates cleanly on two outbound paths via Layer-1 `src/opendv/models/pii_tokenizer.py` and `models/_pii_spans.py`:

| Detection Scope | Covered Patterns | Outbound Enforcement |
| :--- | :--- | :--- |
| **Financial & Identity Tokens** | SSN, EIN, IBAN, ABA routing + checksum context, Luhn PAN | Replaced with `<MASKED_PII>` in `DocumentMap` and `ChunksProjector` JSONL views |
| **Contact & Secret Leakage** | Emails, phone numbers, 64-char hex/credential tokens | Blackout rectangles drawn over scaled `[0.0, 1.0]` word boxes in `render_page` |
| **Sentinel Injection Guards** | Literal `<MASKED_PII>` or `[REDACTED_*]` placeholders in inputs | `ensure_no_redacted_placeholder()` rejects tainted payloads (`422 REDACTED_PLACEHOLDER_LEAK`) |

In addition, text normalization decodes HTML entities and strips zero-width characters *before* PII scanning (`sanitize_untrusted_text`), and executes span masking *before* prompt truncation so sensitive tokens are never sliced across chunk boundaries.

## Bottom-Up Extraction and Structured-Anchored Block Retrieval

Once `ParsingService` produces `ParsedDocumentIR`, Layer-2a (`src/opendv/grounding/unstructured/`) serves two complementary paths with zero `opendv.parsing` or internal LLM imports:

1. **Bottom-Up Document Grounding (`Module 1B`, `extract.py` / `engine.py`):** Extracts up to `200` candidate mentions (`<= 40` per page) and `50` embedded `DocumentBlock(kind="table")` blocks for standalone `SCEN-04` policy concepts—capturing non-boilerplate headings (`is_structural_anchor = True`), `"<Subject> is defined as ..."` clauses, acronym definitions (`"<Term> (ABBR)"`), and `1..4`-token vocabulary n-grams against `KnowledgeSource.vocabulary_terms()` while strictly leaving `table_bindings = []` (`DV-COL-001`).
2. **Structured-Anchored 4-Signal Retrieval (`_anchors.py` & `_retriever.py`):** When structured tables are present—either via `opendv ontology ground --profile profile_bundle.json --doc ...` in Mode 1 or Step-4 `ground_documents(cluster_id=..., table_ids=...)` in Mode 2—Open-DV builds a cached `DocumentBlockIndex` over **intact structural `DocumentBlock`s** (`heading`, `paragraph`, `list`, `table`) instead of fixed sliding character chunks, then queries them using four structured signals from `ClusterAnchorInventory`:
   - **Table, Column & Cryptic Stem Signals:** Splits physical names (`c_int_tco2`, `hc_bps`, `f_cik`) via `split_identifier_tokens()` and expands common DDL stems (`bps`, `tco2`, `cik`, `lei`, `isin`, `cusip`, `nav`).
   - **Safe Non-PII Enum Sample Literals & Comments:** Anchors retrieval on validated low-cardinality column codes (`HARD_BREACH`, `CLIMATE_TRANSITION`) plus sidecar data-dictionary and SQL catalog comments.
   - **Explicit Structural Blind Spots (`BlindSpotSignal`):** Targets wide tables (`>= 10` columns), FK-less disconnected tables, competing business keys, and coded columns, paired with compact `CrossClusterTableStub` names.
   - **Bounded Safe Egress (`<= 48 KiB`):** Packages ranked blocks up to `ENRICHMENT_PACKET_MAX_BYTES = 49,152` inside fenced `<untrusted_document_evidence>` blocks with `approved_scan_pages` OCR gating enforced in both Mode 1 and Mode 2.

## Citation Shrink Rule and Unified Layer-2 Gate `V4`

Rather than duplicating fragile string checks per consumer, Mode-1 CLI (`ontology project`), Stage 2 commits, and Stage 3 (`Gate V4`) share one pure Layer-2 citation verifier (`src/opendv/verifier/_citation_verify.py`) backed by Module 1B's PII shrink rule:

- **PII Shrink Rule:** Around `[q_start, q_end)` (`<= 240` chars expanded to sentence boundaries), `extract.py` runs `find_pii_spans(norm_page, include_redacted_leaks=True)`. Any mention whose core `surface_form` intersects a PII span is discarded outright; if PII falls inside outer sentence padding, the quote window shrinks past the token boundary while preserving at least `max(len(surface_form), 12)` characters.
- **Unified Span Snap & Privacy Checks (`_citation_verify.py`):** Resolves `(doc_id, page_number, block_id, verbatim_quote)` back to exact canonical `(char_start, char_end, occurrence, content_sha256)` on unmodified `PageSlice.canonical_text`—narrowing inside `block.spans`, snapping across PDF line wraps and hyphenation breaks, and rejecting any overlap with raw PII or `<MASKED_PII>` across concepts, `ConceptAttribute`s, `OntologyRelationship`s, and `OntologyEnumeration`s.
- **Document Calibration (`DocumentCalibrationParams`):** Standalone Module 1B scoring combines lexical match (`w_lex = 0.65`), local context Jaccard (`w_ctx = 0.15`), section corroboration (`w_corr = 0.10`), and score margin (`w_margin = 0.10`)—requiring `point >= 0.65` and `lower >= 0.45` for `MATCHED` while admitting `1x` structurally anchored policy concepts (`SCEN-04`) whenever `is_structural_anchor = True`.

Next, [Part 3 of this series](/blog/ontology-unification/) examines how Step 4 and Mode 1 unify tabular schemas and document enrichments under `OverlayKnowledgeSource`, single-pass `--steward-control` governance, and citation-stripped Stage-3 Data Vault 2.0 modeling.
