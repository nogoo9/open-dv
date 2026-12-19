# Open-DV Unstructured Parsing User Guide (`opendv.parsing`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Design:** [`unstructured-parsing-engine.md`](../../designs/unstructured-parsing-engine.md) · **External Agent Skill:** [`SKILL.md`](../../../.agents/skills/opendv-parsing/SKILL.md) · **Full CLI Reference:** [`16-cli-reference.md`](../../16-cli-reference.md)

**`opendv.parsing`** extracts clean page text, structured headings/tables (`ParsedDocumentIR`), PII-redacted page PNGs, and DuckDB-ready `ChunkRecord` JSONL from local `.pdf`, `.docx`, `.md`/`.markdown`, and `.txt` files.

Run a quick 3-command check right away:

```bash
uv run opendv --json parse inspect data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json parse extract data/public_am/am_custody_and_voting_guide.pdf --pages 1-2 --out doc_ir.json
uv run opendv --json parse export doc_ir.json --target chunks --format jsonl --out chunks.jsonl
```

## Table of Contents

1. [How Parsing & PII Redaction Work](#1-how-parsing--pii-redaction-work)
2. [Choosing Your Workflow](#2-choosing-your-workflow)
3. [Prerequisites & Setup](#3-prerequisites--setup)
4. [Complete Configuration & Parameter Reference](#4-complete-configuration--parameter-reference)
5. [Step-by-Step Worked Examples (Concrete Inputs & Outputs)](#5-step-by-step-worked-examples-concrete-inputs--outputs)
6. [Privacy, PII Detection, Redaction & Regex Limitations](#6-privacy-pii-detection-redaction--regex-limitations)
7. [Troubleshooting Common Errors & Remediation Rules](#7-troubleshooting-common-errors--remediation-rules)

---

## 1. How Parsing & PII Redaction Work

`opendv.parsing` keeps **raw exact text** intact for quote/citation verification (`Gate V4`), while producing **redacted copies** (`<MASKED_PII>` text and `Pillow` opaque page blackouts) whenever output leaves to an agent or MCP tool (`MODEL_EGRESS`):

```mermaid
flowchart LR
    IN["Local File / file:// URI<br/>(.pdf, .docx, .md, .txt)"] --> GUARD["Path &amp; Size Guard<br/>(No symlinks, &lt;= 250 MiB)"]
    GUARD --> PARSE["Format Parser<br/>(PDF via LiteParse | DOCX | MD/TXT)"]
    PARSE --> IR["Canonical ParsedDocumentIR<br/>(pages[] + outline[] + blocks[] + provenance)"]
    IR --> SINK{"Destination"}
    SINK -->|"Local Human Viewing"| RAW["Raw Text / Unredacted View<br/>(--approve-scan for scanned PDFs)"]
    SINK -->|"Agent / MCP Export"| MASK["Redacted IR Copy / Projections /<br/>Pillow Blackout (+ optional OCR)"]
    MASK --> PROJ["Exports<br/>(DocumentMap | Markdown | ChunkRecord JSONL)"]
```

- **`SourceBlob` & Size Cap:** Streams files safely up to `250 MiB` (`262,144,000` bytes).
- **`ParsedDocumentIR`:** Separates raw `pages[]` (1-based `page_number`, `canonical_text`, `canonical_text_sha256`) from `outline[]`, ordered `blocks[]` (`heading`, `paragraph`, `list`, `table`, `figure`), and `ParseProvenance`.
- **`ChunkRecord` JSONL:** Fixed-key records readable directly via `duckdb.sql("SELECT * FROM read_ndjson('chunks.jsonl')")`.
- **`LOCAL_HUMAN_IO` vs. `MODEL_EGRESS`:** CLI commands keep raw text by default (`--redact` opts in); MCP tools (`opendv mcp serve`) enforce redaction by default (`--allow-unredacted` requires `--capability steward_full`).

---

## 2. Choosing Your Workflow

| Workflow | Entry Point | `.opendv/` State? | Default Sink | Best For |
| :--- | :--- | :---: | :--- | :--- |
| **Mode 1: Stateless CLI** | `uv run opendv --json parse ...` | No | `LOCAL_HUMAN_IO` (`--redact` opt-in) | Local extraction, visual inspection, validation, and DuckDB `chunks.jsonl` pipelines. |
| **Inbound MCP Server** | `uv run opendv mcp serve --profile parsing` | No | `MODEL_EGRESS` (`--allow-unredacted` opt-in under `steward_full`) | External MCP hosts (`6` parsing tools, or `49` active tools / `52` with `--allow-root` under `--profile all --capability steward_full --project <id>` across `53` unique tools). |
| **Python Library SPI** | `ParsingService` / `ParsingEngine` | No | Configurable | Custom pipelines injecting `FormatParser`, `IRProjector`, or `OcrProviderFn`. |
| **Grounding & Modeling Bridges** | `opendv ontology ground --input --doc`, `opendv model profile\|verify` | Optional | `strip_pii_spans` / `MODEL_EGRESS` | Adding document summary notes to grounding or profiling `DOC_SOURCE_KINDS` for Gate `V4`. |

---

## 3. Prerequisites & Setup

Core dependencies (`liteparse>=2.22.0,<2.23`, `Pillow>=10.0.0`, `python-docx`) install automatically with `uv sync`:

```bash
uv sync
uv run opendv --json parse spec
```

To enable local OCR fallback on scanned PDFs (`--ocr` / `ocr=True`), install the optional `[ocr]` extra and ensure the system `tesseract` binary is on `PATH`:

```bash
uv sync --extra ocr
```

Verify that `pytesseract_available` is `true` and `tesseract_binary` is non-null in `parse spec` output (`capabilities`).

---

## 4. Complete Configuration & Parameter Reference

### 4.1 Stateless CLI Commands (`opendv parse`)

| Subcommand | Positional / Required | Optional Flags | Notes |
| :--- | :--- | :--- | :--- |
| `parse spec` | — | — | Emits schemas, `4` formats, `3` projectors, and `ParsingCapabilitiesSnapshot`. |
| `parse inspect` | `<path>` | `--allow-root DIR`, `--max-pages 1000`, `--timeout-ms 30000` | Classifies `scanned_pages` vs. `digital_pages`; does not fail when `page_count > max_pages`. |
| `parse extract` | `<path>` | `--pages 1-5,8`, `--redact`, `--ocr`, `--out FILE`, `--allow-root DIR`, `--max-pages 1000`, `--timeout-ms 30000` | Pushes `--pages` down to `LiteParse`; enforces `len(requested_pages) <= max_pages`. |
| `parse render-page` | `<path>`, `--page N` | `--dpi 150`, `--redact`, `--ocr`, `--approve-scan`, `--out FILE`, `--allow-root DIR`, `--timeout-ms 30000` | PDF only (`dpi <= 300`, `<= 40_000_000` pre-render pixels). Returns `output_path` or `png_b64`. |
| `parse validate` | `<ir_path>` | `--out FILE` | Exits `0` if valid, `2` (`VERIFICATION_GATE_FAILED`) with diagnostics if invalid. |
| `parse export` | `<ir_path>`, `--target document_map\|markdown\|chunks` | `--format json\|jsonl`, `--redact`, `--out FILE` | Streams JSONL cleanly; `--json --format jsonl` requires `--out FILE`. |

All `opendv parse` commands reject `--api-url` and `OPENDV_API_URL` (`exit 2`, `SYNTAX_INVALID_ARGUMENT`).

### 4.2 Unified Inbound MCP (`opendv mcp serve`)

| Flag | Default (`project`) | Default (`state` / `parsing` / `all`) | Behavior |
| :--- | :--- | :--- | :--- |
| `--profile` | `project` | `state`, `parsing`, `analysis`, or `all` | `project` = `17`/`26`/`30` tools, `state` = `17` (`16` pinned), `parsing` = `6` tools, `analysis` = `3` stateless read-only tools (`--allow-root` only), `all` = `49` (`52` w/ `--allow-root`) under `steward_full` (`53` unique total). |
| `--capability` | `read_only` | `read_only` (`read_only\|agent_stage\|steward_full`) | Fail-closed capability tier; disallowed tools/flags are hidden from `tools/list` and rejected with `403 CAPABILITY_DENIED` (`--allow-unredacted` requires `steward_full`). |
| `--project` | Required | Optional (`state`) / Forbidden (`parsing`) / Required (`all`) | Passing `--project` (even `""`) with `--profile parsing` exits `2`. |
| `--allow-root` | Forbidden | Forbidden (`state`) / `[cwd]` (`parsing`/`all`) | Repeatable local root containment for parsing MCP tools. |
| `--allow-unredacted` / `--no-allow-unredacted` | Forbidden | Forbidden (`state`) / `False` (`parsing`/`all`) | Requires `--capability steward_full` (`403 CAPABILITY_DENIED` otherwise) to permit `redact=False` or `approve_scan=True` unredacted views. |
| `--max-inline-bytes` | Forbidden | Forbidden (`state`) / `65536` (`parsing`/`all`) | Threshold (`>= 1`) above which payloads spill to `SpilloverRef`. |
| `--spill-dir` | Forbidden | Forbidden (`state`) / `<OS_USER_STATE>/opendv/parse_spill` | Owner-only directory receiving `<uuid>.{json,jsonl,png}` spillover files. |

### 4.3 Hard Resource & Guard Ceilings

| Guard | Limit | ErrorCode on Breach |
| :--- | :--- | :--- |
| Local input / `SourceBlob` size | `262,144,000` bytes (`250 MiB`) | `ARCHIVE_SIZE_LIMIT_EXCEEDED` (`2` / `413`) |
| `.docx` archive decompression | `<= 500` entries, `<= 250 MiB` inflated, `<= 100.0` ratio above `1 MiB` | `ARCHIVE_SIZE_LIMIT_EXCEEDED` (`2` / `413`) |
| `.docx` / virtual text slicing | `24,000` chars per `virtual_section_page` (`ChunkRecord <= 4,000` chars) | Masked *before* split |
| Visual page render DPI | `dpi <= 300` | `SYNTAX_INVALID_ARGUMENT` (`2` / `400`) |
| Visual page render pixels | `width_pt * height_pt * (dpi/72)^2 <= 40,000,000` px | `ARCHIVE_SIZE_LIMIT_EXCEEDED` (`2` / `413`) |

---

## 5. Step-by-Step Worked Examples (Concrete Inputs & Outputs)

### 5.1 CLI Extraction, Validation & DuckDB JSONL Pipeline

```bash
uv run opendv --json parse spec
uv run opendv --json parse inspect data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json parse extract data/public_am/am_custody_and_voting_guide.pdf --pages 1-2,5 --out base_ir.json
uv run opendv --json parse validate base_ir.json --out validate_diags.json
uv run opendv --json parse export base_ir.json --target chunks --format jsonl --out chunks.jsonl
```

Sample `parse inspect` envelope (`data` excerpt):

```json
{
  "source_uri_sanitized": "data/public_am/am_custody_and_voting_guide.pdf",
  "binary_sha256": "example-sha256",
  "byte_size": 12450,
  "format_id": "pdf",
  "page_count": 6,
  "scanned_pages": [4],
  "digital_pages": [1, 2, 3, 5, 6],
  "renderable": true,
  "warnings": []
}
```

Sample `chunks.jsonl` output (each line is a fixed-schema `ChunkRecord` readable via `duckdb.sql("SELECT * FROM read_ndjson('chunks.jsonl')")`):

```jsonl
{"chunk_id":"a1b2c3d4e5f6:blk_0:0","doc_sha256":"a1b2c3d4e5f6","format_id":"pdf","page_number":1,"slice_kind":"physical_page","canonical_text_sha256":"9f86d081","heading_path":["Custody Guide"],"block_id":"blk_0","block_kind":"heading","reading_order":0,"text":"Custody Guide","char_start":0,"char_end":13,"bbox_json":"{\"x0\":0.1,\"x1\":0.5,\"y0\":0.08,\"y1\":0.12}","table_json":null,"redacted":false}
{"chunk_id":"a1b2c3d4e5f6:blk_1:0","doc_sha256":"a1b2c3d4e5f6","format_id":"pdf","page_number":1,"slice_kind":"physical_page","canonical_text_sha256":"9f86d081","heading_path":["Custody Guide"],"block_id":"blk_1","block_kind":"paragraph","reading_order":1,"text":"Institutional custody overview.","char_start":14,"char_end":45,"bbox_json":null,"table_json":null,"redacted":false}
```

### 5.2 Grounding Notes (`--input --doc`) & Modeling Profiling (`model profile`)

```bash
# Attach repeatable --doc notes onto an ad-hoc GroundingRequest JSON run
uv run opendv --json ontology ground --input grounding_req.json --doc data/public_am/am_custody_and_voting_guide.pdf --mode deterministic_only --skip-reason "doc_context"

# Profile mixed SQLite + PDF sources into ProfileBundle.document_maps
uv run opendv --json model profile --source sqlite:data/public_am/am_sec_treasury_ibor.sqlite --source pdf:data/public_am/am_custody_and_voting_guide.pdf --out profile_bundle.json
```

### 5.3 Python SPI Composition (`ParsingService` + `ParsingRegistry`)

```python
from pathlib import Path
from opendv.models.document_ir import ParseOptions
from opendv.service.parsing_svc import ParsingService

svc = ParsingService(allowed_roots=[Path.cwd()])
ir = svc.parse_document(
    Path("data/public_am/am_custody_and_voting_guide.pdf"),
    options=ParseOptions(pages=[1, 2]),
    sink_class="MODEL_EGRESS",
    redaction="on",
)
diags = svc.validate_ir(ir)
assert diags == []
chunks_jsonl = "".join(svc.stream_export(ir, target="chunks", sink_class="MODEL_EGRESS"))
```

---

## 6. Privacy, PII Detection, Redaction & Regex Limitations

`src/opendv/models/pii_tokenizer.py` and `src/opendv/parsing/redaction.py` apply deterministic masking (`MASKED_PII_TOKEN = "<MASKED_PII>"`) under `MODEL_EGRESS`. Operators must understand the exact detector boundaries and known false-negative / false-positive limits:

### 6.1 Deterministic Text PII & Secret Detectors (`9` Detectors)

1. **US SSN (`RE_SSN`):** `\b\d{3}-\d{2}-\d{4}\b`. *Limit:* Requires ASCII hyphens (`XXX-XX-XXXX`); undashed (`123456789`) or space-separated SSNs are not matched.
2. **US EIN (`RE_EIN`):** `\b\d{2}-\d{7}\b`. *Limit:* Requires hyphenated `XX-XXXXXXX` form; non-EIN identifiers using the same pattern can false-positive.
3. **US ABA Routing Number (`RE_ABA_DIGITS` + `RE_ABA_CONTEXT` + `is_valid_aba_routing`):** `\b\d{9}\b` passing the `[3, 7, 1]` Mod-10 checksum, excluding synthetic prefixes `("1900", "2026", "0000")`, and requiring `\b(aba|routing|rtn)\b` (case-insensitive) within `±32` characters in prose OR within the same Markdown/DOCX/PDF table row/header. *Limit:* Bare 9-digit numbers more than `32` characters from routing keywords outside tables are not masked; numbers prefixed with `1900`/`2026`/`0000` are intentionally exempted.
4. **Email Address (`RE_EMAIL`):** `\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b`. *Limit:* Obfuscated forms (`name [at] domain`), non-ASCII IDN local parts, or PDF line-wrapped addresses split across newlines are not matched.
5. **US/NANP Phone (`RE_PHONE`):** `(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)`. *Limit:* Matches 10-digit NANP numbers (`+1` optional) separated by `-`, `.`, or whitespace; international numbers (`+44 ...`), unseparated 10-digit strings, and extensions outside the 10 digits are not matched.
6. **IBAN (`RE_IBAN`):** `\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b` gated by `is_valid_iban()` (ISO-13616 per-country lengths and ISO-7064 Mod-97 checksum). *Limit:* Matches uppercase, unspaced IBANs only (spaced `DE89 3704 ...` or lowercase strings are missed; valid non-IBAN IDs passing ISO-13616 length and Mod-97 checks can still false-positive).
7. **Payment Card PAN (`RE_CC_PAN` + `is_valid_luhn`):** `(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)` gated by Luhn Mod-10 (`13..19` digits). *Limit:* Line-wrapped numbers or non-ASCII dashes are missed; any non-card 13–19 digit number passing Luhn Mod-10 can false-positive.
8. **64-Hex Digest / Secret (`RE_HEX_64`):** `\b[0-9a-fA-F]{64}\b`. *Limit:* In unstructured prose (`col_name=None`), standalone 64-char hex tokens (including SHA-256 checksums inside document bodies) ARE masked as `<MASKED_PII>` unless exempted via a structured digest/HK column name (`is_non_credential_digest_column`).
9. **High-Entropy Tokens (`find_high_entropy_tokens`):** Whitespace-split tokens (stripped of `",;()[]{}'\"<>"`) with `len >= 24` and Shannon entropy `H >= 4.2` bits/char, exempting `urn:`, `http://`, `https://`, `<MASKED_PII>`, `[REDACTED`, `snake_case`, `UPPER_SNAKE_CASE`, and `CamelCase`/`camelCase`. *Limit:* Secrets shorter than `24` characters or below `4.2` bits/char are missed; long mixed alphanumeric identifiers `>= 24` chars can false-positive.

### 6.2 Structural, Visual & Gate Separation Limits

- **No Free-Form Prose NER:** Person names, street addresses, dates of birth, and non-US national IDs are not detected in unstructured prose (`RE_PII_COLUMN` applies only to structured table column names).
- **Pre-Split Masking:** `.docx` and `.md`/`.txt` text is masked *before* `24,000`-char `virtual_section_page` splitting so PII spanning a slice boundary cannot evade detection.
- **Visual Blackout (`render_page` under `MODEL_EGRESS`):** `align_pii_spans_to_boxes` maps detected spans onto `NormalizedWordBox` / `OcrBox` boxes with `padding_px=2` and draws opaque black rectangles via `Pillow`. Fails closed with `UNREDACTED_SCAN_BLOCKED` if PII exists without matching word boxes or on scanned pages lacking `[ocr]`/`ocr_provider`. Raster figures, embedded photos, and handwritten signatures without native text or OCR boxes cannot be redacted by regex.
- **Stage 1 Eager Local OCR Queue & Read-Time Receipt Hydration:** When `pytesseract` + system `tesseract` are installed (`/api/v1/system/doctor` `parsing_capabilities.pytesseract_available == true`), `POST /api/v1/projects/{id}/stage1/ocr` or `OPEN`-wave `auto_approve_ocr=true` runs bounded local Tesseract extraction (`OMP_THREAD_LIMIT=1`) into durable `OcrPageReceipt` artifacts (`source_binary_sha256`-matched across `DocumentMap` revisions). Both Stage 1 previews (`GET /evidence/documents/{did}/pages?skip_unapproved=true`) and Stage 2 grounding (`prepare_project_grounding`, `coord_ground_documents`, and scout tools) hydrate masked OCR text at read time without failing entire 5-page windows on unapproved scanned pages.
- **Downstream Gate Separation:** `validate_ir` intentionally permits `<MASKED_PII>` in redacted IR copies (`provenance.redacted=True`), whereas downstream Gate `V4`, `citations.py`, and grounding rerankers reject `<MASKED_PII>` / `[REDACTED_*]` (`REDACTED_PLACEHOLDER_LEAK`). Grounding summary notes therefore sanitize via `strip_pii_spans(..., strip_placeholders=True)` instead of emitting `<MASKED_PII>`.

---

## 7. Troubleshooting Common Errors & Remediation Rules

| Symptom / `ErrorCode` | Root Cause | Resolution |
| :--- | :--- | :--- |
| `SYNTAX_INVALID_ARGUMENT` (`exit 2`) on `parse` | Passed `--api-url` / `OPENDV_API_URL`, invalid `--pages`, `--dpi > 300`, or `--json --format jsonl` without `--out`. | Run `opendv parse` locally without `--api-url`, verify 1-based `--pages`, keep `--dpi <= 300`, and pass `--out chunks.jsonl`. |
| `SYNTAX_INVALID_ARGUMENT` (`exit 2`) on `mcp serve` | Mixed `--project` with `--profile parsing`, omitted `--project` on `--profile project\|all`, or passed parsing flags under `--profile project\|state`. | Match flags strictly to `--profile project`, `--profile state`, `--profile parsing`, or `--profile all`. |
| `CAPABILITY_DENIED` (`exit 2` / `403`) on `mcp serve` | Passed `--allow-unredacted` or `redact=False` without `--capability steward_full`. | Re-run with `--capability steward_full --allow-unredacted` or omit unredacted flags under `read_only`/`agent_stage`. |
| `UNREDACTED_SCAN_BLOCKED` (`exit 2`) | Scanned page rendered without `--approve-scan` (`LOCAL_HUMAN_IO`) or without `[ocr]`/`ocr_provider` (`MODEL_EGRESS`), or PII box alignment missed. | Pass `--approve-scan` only for local human viewing, or install `[ocr]` + `tesseract` and pass `--ocr` (or configure `--allow-unredacted` on MCP). |
| `DRIVER_MISSING` (`exit 2`) | `--ocr` requested when `pytesseract` or `tesseract` binary is missing. | Run `uv sync --extra ocr` and install the system `tesseract` executable on `PATH` (human action). |
| `VERIFICATION_GATE_FAILED` (`exit 2`) | Tampered `ParsedDocumentIR` in `parse validate`, password-locked/corrupt PDF, or OLE2 encrypted `.docx`. | Re-extract a clean IR from an unencrypted source or inspect emitted `ValidationDiagnostic[]`. |
| `ARCHIVE_SECURITY_VIOLATION` (`exit 2`) | Path traversal, symlink, UNC, ADS `:`, `--allow-root` escape, or XML `DOCTYPE`/`ENTITY` in `.docx`. | Place files inside `--allow-root` without symlinks and remove unsafe OOXML entity declarations. |
| `ARCHIVE_SIZE_LIMIT_EXCEEDED` (`exit 2`) | Source `> 250 MiB`, `> max_pages`, `> 40,000,000` render pixels, or `.docx` zip-bomb limits exceeded. | Use `--pages` windowing, lower `--dpi`, or split oversized documents. |
