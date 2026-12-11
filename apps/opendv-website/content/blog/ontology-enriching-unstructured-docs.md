# Part 3: Structured-Anchored Document Enrichment and Unified Gate `V4`

Enterprise domain knowledge rarely sits cleanly inside SQL `COMMENT ON COLUMN` clauses. In Asset Management, the escalation rule binding carbon intensity thresholds to stewardship cases lives on page 4 of `am_custody_and_voting_guide.pdf` and in `am_stewardship_domain_notes.md`. In Healthcare EHR environments, the definition of cryptic columns (`enc_hdr.col_04 = attending triage priority`) or allowed `svc_cd` labels often lives inside scanned intake SOPs, Word runbooks, or informal email/Slack excerpts pasted into engineering notes (`From: Dr. Lee <lee@hosp.org> - ...`).

Older RAG pipelines tackle those files bottom-up: shred every PDF into fixed 800-character chunks, embed them blindly, and let an LLM invent entities from raw text. That breaks on real enterprise workloads: shredded chunks break PII spans and tables mid-line, opaque SQL column names have zero lexical overlap with polished PDF prose, and unverified LLM quotes silently enter the data dictionary. Open-DV `v2.1.0` (`#269`) replaces blind bottom-up mining with **Structured-Anchored Unstructured Enrichment** and **Unified Layer-2 Gate `V4`**.

![Structured-Anchored Document Scan, Soft Block Pooling, Bounded Egress, and Unified Gate V4 Verification](/images/blog/ontology-enriching-unstructured-docs/document-scan-soft-pooling-v4.svg "Part 3: Parse locally with OCR consent, anchor blocks against ClusterAnchorInventory via soft pooling, and verify quotes in Gate V4.")

## 1. Why Naive Bottom-Up Document Mining Breaks

Look closely at three failure modes when parsing real PDFs and domain notes:

1. **Scanned PDFs & Broken Offsets:** OCR run silently in the cloud leaks unredacted patient or client names, while naive newline splitting breaks hyphenated PDF terms (`Steward-\nshipEngagementCase`) and destroys exact character spans.
2. **Cryptic DDL vs. Unstandardized Notes:** Your SQLite extract contains `enc_hdr.col_04` and `rx_ord.svc_cd`, while clinicians exchange prose like `From: Dr. Lee <lee@hosp.org> - Always code urgent walk-in infusions as svc_cd=3 and log col_04 triage tier`. Blind chunking either misses the link or leaks `lee@hosp.org` inside the same string.
3. **Multi-Cluster Policy Rules:** Hard-siloing every paragraph to one single table cluster hides enterprise rules (such as global escalation SLA thresholds or HIPAA/GDPR PII notices) that govern *multiple* downstream Concepts at once.

## 2. Local `ParsedDocumentIR`, OCR Gates, PII & Chat Speaker Splitting

Everything starts locally in `src/opendv/parsing/` with **zero network egress**:

- **Format-Specific Intact Parsing:** `.pdf` parses via `liteparse`, `.docx` via `python-docx` inside archive-bomb guards (`BoundedZipReader`), and `.md`/`.txt` cleanly preserve page/section offsets inside `ParsedDocumentIR` and `PageSlice`.
- **Fail-Closed Local Tesseract OCR (`Stage 1`):** Image-only or low-text scanned PDF pages (`needs_ocr = True`) never ship raster images unapproved to an LLM. Instead, Stage 1 queues bounded local Tesseract jobs (`OMP_THREAD_LIMIT=1`) into verifiable `core.ocr_receipt` (`OcrPageReceipt`) artifacts keyed by binary SHA-256—hydrating masked text deterministically at read time while rejecting unapproved scan pages (`UNREDACTED_SCAN_BLOCKED`).
- **ISO-7064 Mod-97 IBANs & Email/Chat Speaker Splitting (`#269`):** Alongside SSN/EIN/ABA/email/phone/PAN/high-entropy scanners, `RE_IBAN` validates per-country ISO-13616 lengths plus ISO-7064 Mod-97 checksums (`is_valid_iban()`). Critically for informal notes, Open-DV recognizes email and chat speaker attributions (`From: Dr. Lee <lee@hosp.org> - ...` or `Alice (10:14 AM): ...`) and splits/shrinks blocks cleanly around the sensitive header—preserving Dr. Lee's clinical rule without leaking `lee@hosp.org` into `PageTextView`.
- **Header/Footer Stripping & Heading-Less Topical Windows:** Repeating page headers and footers across multi-page PDFs are automatically stripped, while plain prose dumps lacking Markdown `#` headings are segmented cleanly into bounded topical windows inside `DocumentBlockIndex`.

## 3. Knowledge-First `"document_scan"` Precedence Ladder & Soft Pooling

Instead of scanning every page indiscriminately inside one giant prompt, Stage 2 builds a deterministic **`DocumentBlockIndex`** during `"document_scan"` and queries it top-down from **structured anchors**:

1. **Extract `ClusterAnchorInventory`:** Each table cluster (`[sec_13f_holdings, sec_security_master]` or `[enc_hdr, pat_mstr, rx_ord]`) constructs a structured anchor bundle containing cleaned table descriptions, preliminary Concept names, safe low-cardinality `safe_enum_literals` (`SOLE`, `SHARED` — strictly zero PII or suppressed columns), and deterministic `BlindSpotSignal` items:
   - `cryptic_unmapped`: cryptic names such as `col_04` or `KUNNR`
   - `coded_column`: compact code fields such as `svc_cd ∈ {1, 2, 3}`
   - `wide_table`, `fk_less_table`, `competing_bks`
2. **Knowledge-First Precedence & Soft Block Pooling:** Each intact block in `DocumentBlockIndex` is scored against the cluster anchors across three provenance tiers:
   - **`direct_pool`:** High lexical/anchor overlap directly resolving a cluster's blind spots or entity definitions.
   - **`cross_cutting_blocks` (`cross_cutting_policy`):** Multi-cluster policy sections (such as portfolio-wide carbon breach rules or enterprise clinical PII classification rules) hoisted cleanly so every relevant cluster can inspect them without hard siloing.
   - **`lexical_fallback`:** Safety-net matches for sparse notes when primary headings are absent.
3. **Contextual 1-Char Enum Matching:** Short code tokens like `svc_cd = 1` or discrete grade letters (`A`/`B`/`C`) are never matched blindly across generic prose (which would false-positive on list bullets); Open-DV pairs short enum literals strictly with column/field context (`svc_cd = 3`, `Code 1:`).
4. **Bounded Egress Across Every Harness (`<= 48 KiB`):**
   - **MCP-capable harnesses (`claude-cli`):** Retrieve targeted blocks on demand via `browse_documents`, capped cleanly at **`<= 4` calls per cluster** so agents cannot burn unbounded context re-reading the entire PDF.
   - **Non-MCP harnesses (`agy`):** Receive pre-pooled `StructuredEnrichmentPacket` payloads (`<= 48 KiB`) alongside atomic `post_pin_digest` handoffs.
   - **Mode-1 Local CLI (`opendv ontology docs`):** Standalone users and external skills can run `uv run opendv ontology docs --action sections|search|read --doc <path>` directly, or pass `--profile profile.json --doc policy.pdf` to `opendv ontology ground` to emit identical `enrichment_packets` offline with zero `.opendv/` database writes.

## 4. Unified Layer-2 Gate `V4`: One Verifier for CLI, Stage 2, and Stage 3

Before a single citation or enrichment operation touches `Graph A`, every proposed `DocumentCitationRef` and `EnrichmentCitationProposal` must pass **Unified Layer-2 Gate `V4`** (`src/opendv/verifier/_citation_verify.py`):

- Computes canonical page SHA-256 (`canonical_text_sha256`) over redacted `ParsedDocumentIR` text and verifies verbatim quote inclusion.
- Applies **PDF newline & hyphen snap-back** so legitimate line wraps inside multi-column custody PDFs match cleanly without widening character tolerances.
- Narrows candidate spans onto exact `block.spans` offsets `(page_number, char_start, char_end)`.
- Fails closed immediately if `<MASKED_PII>` or `[REDACTED_*]` leaks inside a citation quote (`REDACTED_PLACEHOLDER_LEAK`) or if an unapproved scanned page is cited (`UNREDACTED_SCAN_BLOCKED`).

Because Gate `V4` lives in Layer 2 (`src/opendv/verifier/`), Mode-1 CLI `opendv ontology project`, Stage-2 managed discovery, and Stage-3 Vault certification all enforce identical mathematical quote integrity.

## 5. Under the Hood in Open-DV `v2.1.0`

All structured-anchored enrichment DTOs and retrieval terms are indexed in the [Open-DV Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/#7-unstructured-enrichment-steward-control-and-contradictions):

- **`DocumentBlockIndex` & `ClusterAnchorInventory`:** Blind-spot signals, soft pooling tiers, and `cross_cutting_blocks` — see [Structured Anchors and Block Retrieval](/blog/ontology-lifecycle-glossary/#structured-anchors-and-block-retrieval).
- **Mode-1 vs. Mode-2 Unstructured Commands (`document_scan`, `browse_documents`, `opendv ontology docs`):** Terminology and lifecycle mapping — see [Lifecycle Vocabulary: Stages, Steps, Phases, and Waves](/blog/ontology-lifecycle-glossary/#1-lifecycle-vocabulary-stages-steps-phases-and-waves).

Extracting evidence safely from tables and PDFs is only half the story. What happens when PDF prose **contradicts** your physical SQL schema, when an agent tries to strip `is_pii=True` from a sensitive clinical column, or when Stage 2 hands off to Stage 3 Vault synthesis? We finish the series in [Part 4: Overlay Precedence, Contradiction Detection, Steward Control, and Stage-3 Handoff](/blog/ontology-governance-steward-handoff/).
