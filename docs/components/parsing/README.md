# Open-DV Unstructured Parsing Component (`src/opendv/parsing/`)

The **Unstructured Parsing Component** (`src/opendv/parsing/`, Layer 2 + Layer-4 `src/opendv/service/parsing_svc.py`) extracts deterministic, span-grounded layout IR (`ParsedDocumentIR`), visual page PNGs with fail-closed PII blackout, and DuckDB-ready `ChunkRecord` JSONL from local `.pdf`, `.docx`, `.md`/`.markdown`, and `.txt` documents.

## System & Component Architecture

```mermaid
flowchart LR
    L5["Layer 5: opendv parse CLI / mcp serve"] --> L4["Layer 4: ParsingService<br/>(Symlink &amp; root containment, 250 MiB SourceBlob)"]
    L4 --> CORE["Layer 2: ParsingEngine &amp; ParsingRegistry"]
    CORE --> PR["parsers/: LiteParsePdf | DocxParser (BoundedZipReader) | MarkdownText"]
    CORE --> PJ["projectors/: DocumentMap | Markdown | ChunkRecord JSONL"]
    CORE --> RED["redaction.py: SinkClass Isolation (MODEL_EGRESS PII + Pillow Blackout)"]
    CORE --> L1["Layer 1: models/document_ir.py &amp; pii_tokenizer.py"]
```

- **Pure Layer-2 SPI (`FormatParser` & `IRProjector`):** Explicit `ParsingRegistry` (zero `entry_points`) across `LiteParsePdfParser`, `DocxParser`, and `MarkdownTextParser`.
- **Sink-Class Isolation (`LOCAL_HUMAN_IO` vs. `MODEL_EGRESS`):** Keeps raw normalized `PageSlice` text immutable for exact Gate `V4` quote verification, while generating redacted IR copies and bbox blackouts for agent/MCP consumers.
- **Stateless CLI & Unified Inbound MCP:** Exposes `opendv [--json] parse {spec, inspect, extract, render-page, validate, export}` and `opendv mcp serve --profile parsing|all` (`SpilloverRef` above `--max-inline-bytes`).

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **`LiteParse` + `Pillow` Over `pypdf`/`pypdfium2`** | Consolidate PDF layout parsing and rendering on `liteparse` + `Pillow` (+ optional `pytesseract`). | Drops dual native PDF rendering binaries and simplifies wheel packaging while keeping word-box alignment for redaction. |
| **Non-Destructive Redaction (`MODEL_EGRESS` Copies)** | Preserve unredacted `PageSlice.canonical_text` internally; mask only outbound copies and projections. | Ensures citation Gate `V4` exact-substring verification (`char_start:char_end`) never breaks while preventing `<MASKED_PII>` prompt leaks. |
| **Fixed-Schema `ChunkRecord` JSONL** | Always emit every schema key (never `exclude_none=True`), serializing nested `bbox_json` via JCS. | Prevents schema drift errors when DuckDB `read_ndjson` infers column types across heterogeneous PDF blocks. |

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`docs/components/parsing/README.md`](README.md)) | All | Component architecture diagram, tradeoffs, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Users | Quickstart, CLI/MCP/Python workflows, full flag limits, worked examples, exact 9-detector PII regex limits, and troubleshooting. |
| **Architecture Design** ([`unstructured-parsing-engine.md`](../../designs/unstructured-parsing-engine.md)) | Architects & Reviewers | End-to-end architecture, DAG boundaries, Layer-1/2/4/5 contracts, alternatives considered, security controls, and risk mitigations. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Layer-2 `V2_LAYER_BANS` contract, `16`-module map, `< 5,000`-token `D16` & `T14` invariants, extension recipes, and PR checks. |
| **External Agent Skill** ([`SKILL.md`](../../../.agents/skills/opendv-parsing/SKILL.md)) | External Coding Agents | Step-by-step protocol for `opendv parse` and `opendv mcp serve --profile parsing|all --capability ...`. |
