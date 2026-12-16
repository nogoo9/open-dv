# Part 3: Structured-Anchored Document Enrichment, Soft Pooling & Verifiable Citations

Pick up directly where [Part 2](/blog/ontology-from-structured-tables/) left off. Deterministic profiling cleanly extracted `InstitutionalFilers`, `Issuers`, and `Security`, **yet two major modeling gaps remain**:
1. The 31-column ESG table landed temporarily as one monolithic `AmEsgStewardshipProxy` Concept carrying competing candidate keys (`esg_rating_id`, `carbon_disclosure_id`, `proxy_ballot_id`).
2. `yield_curves` sits unlinked with zero database foreign keys, while vital business concepts—`StewardshipEngagementCase`, `ProxyBallot.stewardship_officer_email` (PII!), and `MacroRegimeSignal`—are defined **only inside policy PDFs and stewardship domain notes**.

Conventional RAG pipelines attack those documents bottom-up: chop every PDF into arbitrary fixed-length chunks, embed them, and ask an LLM to summarize entities. In schema modeling, that pattern fails in three predictable ways: fixed chunks sever PII attributions mid-clause, cryptic SQL names (`col_04`, `svc_cd`) share zero vocabulary with executive policy prose, and ungrounded summaries inject fabricated rules directly into warehouse metadata. The alternative is **Structured-Anchored Document Enrichment** paired with **mathematical citation verification**.

![Local Document Parsing, Scan Gating, Table-Anchored Indexing, and Soft Block Pooling](/images/blog/ontology-enriching-unstructured-docs/document-scan-soft-pooling-v4.svg "Part 3: Documents parse locally on host hardware, pass scan/OCR safety gates, get retrieved against table blind spots, and pass through a PII firewall before enrichment.")

## 1. Local Document Parsing, Scan Safety & Hygiene

Before an AI agent ever touches a policy document, four local preprocessing guards run strictly on host hardware [\[1\]](#note-1-local-parsing-and-ocr-gating):

- **Bounded Local Extraction:** PDFs, Word documents (opened inside zip-bomb and XML-entity sandboxes), and Markdown/text notes parse locally and produce canonical SHA-256 hashes per page so downstream steps can prove the underlying text never shifted.
- **Fail-Closed Scanned-Page OCR Gate:** Running local inspection on the real custody guide (`am_custody_and_voting_guide.pdf`) immediately catches **Page 4** as a low-text raster scan (`partial scan unapproved`). Rather than shipping raw unredacted page images to an external model, Open-DV blocks raster egress, queues local OCR processing into reviewable masked artifacts, and waits for explicit steward page approval.
- **Margin Stripping & Topical Grouping:** Repeating headers/footers are stripped automatically, heading-less prose is grouped by vocabulary shift into coherent topical windows, and inline acronyms (such as `"annual general meeting (AGM)"`) are indexed so searches using `"AGM"` still match formal headers.
- **PII & Attribution Firewall:** Outbound text must pass strict PII validation (IBAN checksums, phones, SSNs, secrets). Crucially, when an informal engineering or clinical note carries an email attribution header—for example, `"From: Dr. Lee <lee@hosp.org> - Always code urgent walk-ins as svc_cd=3"`—clause splitting **severs and drops the `Name <email>` attribution while preserving the domain rule**.

## 2. Table-Anchored Discovery & Soft Pooling

How do you retrieve the right paragraphs from hundreds of policy pages without scanning everything blindly? You work **from the physical table blind spots outward** [\[2\]](#note-2-table-anchored-retrieval-and-soft-pooling):

1. **Knowledge-First Table Ladder:** Already-understood tables (matched via ontology bindings, strong standard anchors, or clean data dictionaries) resolve upfront without AI document synthesis, reserving narrow document inspection strictly for ambiguous clusters.
2. **Table Blind-Spot Queries:** Unresolved tables generate structured search signatures highlighting *what is confusing*:
   - Wide tables hiding multiple concepts (`>= 10` columns) or competing unique keys (`am_esg_stewardship_proxy`).
   - Standalone tables with zero foreign keys (`yield_curves`).
   - Safe non-PII enum codes (`HARD_BREACH`, `PARIS_ALIGNED_BENCHMARK`, `CLIMATE_TRANSITION`, `WATCHLIST`) — strictly omitting any PII-suppressed field so sensitive values never act as search queries! Whenever a column sets `pii_suppressed=True`, local profiling clears `observed_enum_values` to `[]` so PII strings are blocked at construction time from entering document retrieval.
3. **Three-Channel Block Scoring + Context-Gated Acronym Expansion:** Each intact document block scores across three complementary signals—BM25 prose relevance, exact/expanded column identifiers & domain terms (using pack-defined `AcronymContextGuardSpec` rules, e.g., expanding `"sec"` only alongside filing/regulatory tokens and never inside `"seconds"` or `"sector"`), and safe multi-character code literals—plus small context expansion to neighboring blocks. Single-character codes (`A`, `1`) are *never* matched raw across plain English; they match **only** when paired with a multi-word table/definition label *and* an already-present anchor hit. Because blind spots and acronym guards live inside pluggable `DomainPack`s rather than hardcoded regexes, the exact same structured-anchored enrichment loop transfers seamlessly across **all 5 verticals** (`Asset Management`, `Healthcare`, `Manufacturing`, `Telecom SaaS`, and `Legacy SAP ERP`).
4. **Soft Pooling Across Table Clusters:** Policy paragraphs rarely respect physical database boundaries—one stewardship document explains both equities (`holdings_13f`) and proxy voting (`esg_proxy`). Rather than duplicating shared blocks into every cluster prompt, high-overlap blocks are hoisted once into a shared **cross-cutting pool** and capped to fit bounded context budgets.

Look at the actual top-ranked evidence blocks retrieved live from the Asset Management domain notes and custody guide [\[2\]](#note-2-table-anchored-retrieval-and-soft-pooling):

| Rank | Score | Active Signals | Document Block | Matched Anchors & Discovered Business Rule |
| :---: | :---: | :--- | :--- | :--- |
| **1** | **`29.42`** | BM25 + Ident + Enum | Notes (`txt_b2`) | `filer_cik`, `breach_severity`, `HARD_BREACH` -> **New Concept `StewardshipEngagementCase`** |
| **2** | **`22.06`** | BM25 + Ident | Notes (`txt_b13`) | `yield_curves`, `spread_10y_2y` -> **Resolves isolated `yield_curves`** via `MacroRegimeSignal` |
| **3** | **`19.46`** | BM25 + Ident | Notes (`txt_b16`) | `cusip`, `ticker`, `exchange` -> Establishes primary-to-fallback key precedence (`isin > cusip > ticker`) |
| **4** | **`16.03`** | BM25 + Ident + Enum | Notes (`txt_b8`) | `proxy_ballot_id`, `vote_cast`, `CLIMATE_TRANSITION` -> **Splits `ProxyBallot`** + discovers `stewardship_officer_email` (**PII**) |
| **5** | **`14.76`** | BM25 + Ident | Custody PDF (p2) | `cusip`, `holdings`, `proxy` -> Fiduciary custody & escalation governance |
| **6** | **`13.98`** | BM25 + Ident | Notes (`txt_b15`) | `cik`, `issuer` -> Prepares `lei_code` precedence over `cik` |
| **7** | **`13.19`** | BM25 + Ident + Enum | Custody PDF (p3) | `cusip`, `PRX_NVDA_2024_1`, `AGAINST` -> Proxy voting sample table |
| **8** | **`11.98`** | BM25 + Ident | Custody PDF (p1) | `issuer`, `agm`, `custody` -> SWIFT settlement & LEI mandate scope |

## 3. Before & After: Concepts and Attributes Enriched by Prose

Watch how those anchored passages transform our incomplete Wave-1 ontology from Part 2—and notice that every new Concept and PII flag arrives bound to a **verbatim quote citation** rather than a free-form LLM summary:

![Before and After Graph A Enrichment on Asset Management Data with Verifiable Citations](/images/blog/ontology-enriching-unstructured-docs/enrichment-before-after-v4.svg "Part 3: Monolithic AmEsgStewardshipProxy and unlinked yield_curves evolve into StewardshipEngagementCase, ProxyBallot (with isolated PII), MacroRegimeSignal, and verified source spans.")

| Graph A Target | Before (Structured Tables Only) | After (Document-Enriched) | Evidence Rank & Impact |
| :--- | :--- | :--- | :--- |
| **`StewardshipEngagementCase`** | Absent from raw SQL | New Concept (`engagement_case_id`) linking Manager <-> Issuer with 180-day SLA | Rank #1 -> Captures fiduciary escalation workflow |
| **`ProxyBallot`** | Buried inside 31-col monolith | Clean standalone Concept adding `vote_rationale_summary` & **`stewardship_officer_email` (PII)** | Rank #4 -> Isolates PII ahead of warehouse modeling |
| **`MacroRegimeSignal`** | `yield_curves` isolated (`0` FKs) | New Concept linking yield-curve inversions (`spread_10y_2y < 0`) to margin haircut rules | Rank #2 -> Connects fixed-income macro tables to risk |
| **`Issuer` & `Security`** | Grounded solely on `cik` / `cusip` | Encodes EU/global key-authority rules (`lei_code`, `isin`) before EU custody onboarding | Ranks #3, #6 -> Prepares safe multi-wave extension |

Here is the semantic enrichment delta emitted for `ProxyBallot.stewardship_officer_email`:

```json
{
  "operation": "AddAttribute",
  "target_concept": "ProxyBallot",
  "attribute": {
    "name": "stewardship_officer_email",
    "logical_type": "string",
    "is_business_key": false,
    "is_pii": true,
    "pii_category": "email",
    "description": "Confidential officer sign-off email isolated in a dedicated PII structure."
  },
  "citation": {
    "doc_id": "doc-notes",
    "page_number": 1,
    "char_start": 1258,
    "char_end": 1361,
    "verbatim_quote": "stewardship_officer_email` (confidential PII attribute — must be isolated in a dedicated PII satellite)"
  }
}
```

## 4. Verifiable Citations: Closing the Hallucination Loophole

When an agent claims a business rule came from a PDF, trusting the string `verbatim_quote` at face value is dangerous—models routinely paraphrase, cite redacted tokens, or invent character offsets. Before any enrichment proposal touches Graph A, a **six-step fail-closed citation gate** proves every span mathematically [\[3\]](#note-3-unified-gate-v4-and-unstructured-constraints):

1. **Redaction Leak Rejection:** Immediately rejects any quote containing masked or redacted placeholders (`<MASKED_PII>`, `[REDACTED_*]`).
2. **Approved-Scan Verification:** Blocks citations referencing unapproved scanned pages.
3. **Document Digest Pinning:** Verifies the cited page's canonical SHA-256 digest matches the stored document revision—catching stale citations immediately after policy edits.
4. **Scoped Interval & Minimum Length:** Constrains search to the cited block span when supplied and enforces non-trivial quote length (longer for running prose, tighter for exact headings and table cells).
5. **Line-Wrap Snap-Back vs. Zero-Tolerance Audit:** During initial ingestion, multi-column PDF hyphens and hard wraps (`"Steward-\nship"`) snap deterministically onto canonical character offsets; later during warehouse certification, offsets must verify **strictly byte-for-byte** with zero fuzzy matching (`span hallucination` check).
6. **Full-Page PII Overlap Check:** Even if a quote appears valid locally, Open-DV checks the resolved character range against every PII span detected across that page—blocking any indirect leak through citation metadata.

Separately, downstream warehouse checks forbid stuffing raw documents or embeddings directly into structured Satellites, requiring typed AI-provenance review columns whenever extraction links exist.

Yet quote proof alone is not enough. **What happens when policy prose directly contradicts physical database values—or when an AI tries to dismiss a PII tag?** We trace contradiction firewalls, layered precedence, steward control, and the Stage-3 modeling handoff in [Part 4: Layered Precedence, Contradiction Firewalls, Steward Control & Downstream Handoff](/blog/ontology-governance-steward-handoff/).

---

## Implementation Notes & Source References

> [!NOTE]
> Exact Open-DV parsing libraries, retrieval channels, packet budgets, CLI commands, and Gate `V4` code paths on `main` are detailed below.

#### Note 1: Local Parsing and OCR Gating
- **Layer-2 Physical Parsing ([`src/opendv/parsing/`](https://github.com/nogoo9/open-dv/tree/main/src/opendv/parsing)):** Produces `ParsedDocumentIR` + `PageSlice` (`.pdf` via `liteparse` with `keep_headers_footers=True`, `.docx` via `python-docx` inside `BoundedZipReader` capped at `<= 500` entries and `<= 100:1` compression with XXE rejection, `.md`/`.txt` as `24,000`-char `virtual_section_page` slices) hashed via `compute_canonical_text_sha256()`.
- **OCR Safety Gate:** Pages with `non_ws_chars < 50` + embedded images trigger `PARTIAL_SCAN_UNAPPROVED` / `UNREDACTED_SCAN_BLOCKED`, queueing bounded local Tesseract (`dpi=150`, `OMP_THREAD_LIMIT=1`) into `core.ocr_receipt` (`OcrPageReceipt`). Standalone inspection uses `opendv --json ontology docs sections|search|read`.
- **Layer-2a Prep & Egress ([`_index_prep.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/unstructured/_index_prep.py), [`_pii_egress.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/unstructured/_pii_egress.py)):** Strips repeating top/bottom `12%` margins across `>= max(3, int(0.5 * page_count))` pages, windows heading-less text into `800..1,500`-char blocks (`max_blocks=10`, Jaccard `< 0.05` split), and runs `sanitize_block_for_egress()` backed by `find_pii_spans()` (`RE_IBAN` / `is_valid_iban()` in [`models/_pii_spans.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/_pii_spans.py)) plus `_ATTR_PREFIX_RE` / `_INLINE_ATTR_RE` (`span_modified_by_pii_shrink=True`).

#### Note 2: Table Anchored Retrieval and Soft Pooling
- **Knowledge-First `"document_scan"` ([`_semantic_scan.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_semantic_scan.py)):** 5 tiers: `ontology_resolved` -> `knowledge_resolved` (`>= 0.65`) -> `catalog_resolved` (`>= 2` col descriptions) -> `llm_decode` (capped at `<= 15%` Step-4 budget, `<= 3` turns / `45k` tokens) -> `lexical_fallback` (`0.35`).
- **Anchor Packaging & PII-Gated Safe Enums ([`_anchors.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/unstructured/_anchors.py), [`_doc_enrichment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_doc_enrichment.py)):** `build_cluster_anchor_inventories()` (`_doc_enrichment.py`) builds `ClusterAnchorInventory` and `build_cluster_anchor_queries()` (`_anchors.py`) emits queries with `BlindSpotSignal` (`wide_table` `>= 10` cols, `fk_less_table`, `competing_bks` `>= 2`, `coded_column`, `cryptic_unmapped`) and `safe_enum_literals` (`2..24` chars, strictly gated on `not shape_stats.pii_suppressed`). Acronym query expansion consults `DomainPackSpec.acronym_context_guards` (`AcronymContextGuardSpec` in [`models/domain_packs.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/domain_packs.py)) across all `5` target verticals (`asset_management_fibo`, `healthcare_fhir_omop`, `manufacturing_isa95_gs1`, `telecom_saas_tmf`, `legacy_erp_sap_ddic`).
- **3-Channel `DocumentBlockIndex` ([`_retriever.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/unstructured/_retriever.py), [`_retriever_scoring.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/unstructured/_retriever_scoring.py)):** `bm25` (`1.0x` + `0.35x` cross-cluster), `ident` (`+1.25` exact, `+1.10` expanded, `+0.90` semantic, `+0.65` token, `+0.40` blind spot, `+0.25` cross-cluster), `enum` (`+1.65` safe literal, `+1.15` contextual 1-char code requiring co-occurring hit), plus `±2` sibling expansion at `0.10x`. Top live `retrieve_trimmed_enrichment_packets()` scores on `data/public_am/` (`approved_scan_pages=(4,)`, empty `catalog_metadata`): `29.42`, `22.06`, `19.46`, `16.03`, `14.76`, `13.98`, `13.19`, `11.98`.
- **Soft Pooling & Caps:** `retrieve_trimmed_enrichment_packets()` hoists multi-cluster blocks into `cross_cutting_blocks`, caps `ENRICHMENT_PACKET_MAX_BYTES = 49,152` (`48 KiB`), clips blocks at `600` chars, packs Stage-2 digests to `12,000` chars, and caps MCP `browse_documents` at `<= 4` calls (`64 KiB` cap). See [Structured Anchors and Block Retrieval](/blog/ontology-lifecycle-glossary/#structured-anchors-and-block-retrieval).

#### Note 3: Unified Gate V4 and Unstructured Constraints
- **Citation Verification ([`_citation_verify.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_citation_verify.py), [`_citation_wrap.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_citation_wrap.py)):** Checks `DocumentCitationRef` against `REDACTED_PLACEHOLDER_LEAK`, `UNREDACTED_SCAN_BLOCKED`, `CITATION_SPAN_UNRESOLVED` (`content_sha256`), minimum quote length (`>= 12` non-ws prose chars / `>= 4` heading/cell chars), `snap_citation_ref()` (`allow_newline_snap=True` in Stage 2 vs. `allow_newline_snap=False` -> `SPAN_HALLUCINATION` in Stage 3), and full-page `find_pii_spans(..., include_redacted_leaks=True)`.
- **Unstructured Satellite Governance ([`_v4_unstructured.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v4_unstructured.py)):** Enforces Rule `U1` (`BLOB_OR_VEC_IN_RAW_SAT`) and requires `UNSTRUCTURED_EXTRACTION_LINK` entities to carry `review_status='APPROVED'` plus the 6 `AI_PROVENANCE_SATELLITE` columns.
