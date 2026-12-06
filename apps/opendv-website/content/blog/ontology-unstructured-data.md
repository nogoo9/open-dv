# Building Shared Ontologies from Unstructured Documents

Structured schemas record what is stored in database tables today, but key business semantics—eligibility thresholds, collateral haircut schedules, key authority hierarchies, and regulatory definitions—often live only in PDFs, `.docx` specifications, and Markdown policy notes. Treating documents as unstructured prose that gets pasted straight into an LLM prompt breaks three invariants simultaneously: PII leaks onto the wire, citation offsets drift whenever text is redacted in place, and every downstream Data Vault verification gate loses cryptographic provenance.

`open-dv` V2 solves this with two decoupled layers: **Layer-2 parsing (`src/opendv/parsing/`)** builds an immutable raw intermediate representation (`ParsedDocumentIR`), and **Layer-2a Module 1B (`src/opendv/grounding/unstructured/`)** deterministically extracts mentions, embedded tables, and PII-safe citations before Step 4 agents touch a page.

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

## Module 1B: Synchronous Mention and Table Grounding

Once `ParsingService` produces `ParsedDocumentIR`, Layer-2a Module 1B (`grounding/unstructured/extract.py` and `engine.py`) extracts up to `200` candidate mentions (`<= 40` per page) and `50` embedded `DocumentBlock(kind="table")` blocks deterministically with zero `opendv.parsing` or LLM imports:

1. **Non-Boilerplate Structural Headings:** Headings outside generic stop-lists (`Introduction`, `Scope`, `Table of Contents`, `Appendix`) enter with `is_structural_anchor = True`.
2. **Definition Clauses & Acronyms:** Sentences matching `"<Subject> is defined as ..."`, `"<Term> (ABBR)"`, or leading bold definition phrases qualify as single-occurrence (`1x`) policy anchors.
3. **Vocabulary N-Grams & Embedded Tables:** Exact `1..4`-token matches against `KnowledgeSource.vocabulary_terms()` (composed over committed concepts, glossary terms, and FIBO) plus caption/header pairs on embedded PDF/DOCX tables—strictly leaving `table_bindings = []` so document tables never masquerade as physical SQL tables (`DV-COL-001`).

## Citation Shrink Rule and Evidence Scoring

Module 1B resolves each surviving mention into a `DocumentCitationRef` pointing to raw `PageSlice.canonical_text`:

- **PII Shrink Rule:** Around `[q_start, q_end)` (`<= 240` chars expanded to sentence boundaries), `extract.py` runs `find_pii_spans(norm_page, include_redacted_leaks=True)`. Any mention whose core `surface_form` intersects a PII span is discarded outright; if PII falls inside outer sentence padding, the quote window shrinks past the token boundary while preserving at least `max(len(surface_form), 12)` characters.
- **Document Calibration (`DocumentCalibrationParams`):** Document evidence intentionally avoids Module 1A's tabular `n_eff` and `shape_range` weights. Instead, `engine.py` combines lexical match (`w_lex = 0.65`), local context token Jaccard against definitions (`w_ctx = 0.15`), distinct-section corroboration (`w_corr = 0.10`), and score margin over competing labels (`w_margin = 0.10`)—requiring `point >= 0.65` and `lower >= 0.45` for `MATCHED` while admitting `1x` structurally anchored policy concepts (`SCEN-04`) whenever `is_structural_anchor = True`.

Next, [Part 3 of this series](/blog/ontology-unification/) examines how Step 4 unifies Module 1A tabular groundings and Module 1B document claims through `OverlayKnowledgeSource`, reconciles cross-modal conflicts, and feeds Data Vault 2.0 synthesis and Day-2 multi-wave evolution.
