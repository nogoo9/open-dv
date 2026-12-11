# Stage 1 Multi-File Upload Queue, Eager Local OCR & Harmonized Sources/Catalog

*   **Author:** Eterna2
*   **Status:** Implemented (v2.1.0)
*   **Date:** 2026-12-07
*   **Living Architecture:** Historical feature design record; see [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) for current system topology.

--------------------------------------------------------------------------------

## Overview

Stage 1 (`Setup & Data`) is the entry point where users attach operational tables and domain documents to a project before running concept discovery in Stage 2 and Data Vault synthesis in Stage 3. Today, Stage 1 processes one uploaded file at a time synchronously on the API event loop, leaves stale filenames stuck in the browser file input, records scanned-PDF approval without actually running optical character recognition (OCR), and separates documents from tables behind a wrapping chip strip and an unsearchable dropdown.

This design turns Stage 1 into a predictable, concurrent workspace for mixed structured and unstructured inputs:

*   **Multi-file uploads with immediate input reset:** Users can select and upload multiple files together, see the file picker clear on submission, monitor each file independently in a live queue over one project-scoped Server-Sent Events (SSE) stream, and retry or dismiss individual failures.
*   **Bounded server concurrency:** An in-memory server job manager (`Stage1JobManager`) limits concurrent upload processing and local OCR across the workspace via a configurable `stage1_max_concurrency` setting, preventing CPU and memory overload.
*   **Eager local OCR and unified visibility:** Approving scanned PDF pages—either manually or via a retroactive project-level `Auto-approve OCR` toggle scoped strictly to the current open wave—immediately enqueues local Tesseract OCR, while missing Tesseract disables OCR controls with install instructions (`DRIVER_MISSING`). Completed OCR receipts become visible across Stage 1 preview, deterministic Stage 2 grounding, Stage 2 coordinator context, and Stage 2 scouts.
*   **Clear Stage 1 and Stage 2/3 coordination:** Stage 2 blocks while Stage 1 jobs are queued or running (warning without blocking when only failed jobs remain), and active Stage 2 or Stage 3 runs reject and lock conflicting Stage 1 mutations under one plain-English project banner.
*   **Harmonized `Sources` and `Catalog` tabs:** A searchable `Sources (N)` tab manages attached files and connections, while a server-paginated `Catalog (T tables · D docs)` tab brings tables and documents together with page counts, OCR status, `Needs OCR` filtering, direct row-click previews, and parent-source shortcuts.

## The Problem

Four connected defects and usability gaps break multi-file ingestion and document preparation in Stage 1 today:

1.  **Single-file blocking uploads and input-reset bugs:**
    `SourceAttachPanel.tsx` only permits picking one file at a time, clears React state without resetting the DOM `<input type="file">` value (preventing immediate re-selection of the same file), and sends `include_catalog_comments` in form data that the server upload route ignores. On the backend, `POST /api/v1/projects/{project_id}/sources/upload` runs synchronous file profiling and parsing directly on FastAPI's event loop, blocking SSE streams and concurrent API requests.
2.  **Disconnected OCR consent and invisible `OcrPageReceipt`s:**
    Approving scanned pages (`POST .../approve-scan`) currently saves page numbers in metadata and logs an audit entry without triggering OCR. Only a Stage 2 agent calling the MCP `view_page_image` tool ever executes Tesseract. Even when an `OcrPageReceipt` exists, downstream paths ignore it: Stage 1 `get_document_pages()` re-parses the PDF with `ocr=False`, deterministic Stage 2 grounding (`prepare_project_grounding()` and Step 4 MCP `coord_ground_documents()`) reads unhydrated `ParsedDocumentIR`s with empty `ir.blocks`, Stage 2 coordinator readiness checks `char_count > 0` on `DocumentMap`, and `scout_read_document_pages()` ignores persisted receipts. In addition, matching receipts strictly on `document_map_rev_id` silently orphans prior OCR work whenever `DocumentMap` advances across revisions, and no endpoint reports whether `pytesseract` and `tesseract` are installed on the host.
3.  **Unprotected Stage 1 and Stage 2/3 concurrency boundaries:**
    Stage 1 source mutations (`attach`, `upload`, `reattach`, `detach`, `approve-scan`, and `PATCH /projects/{id}/settings`) do not fail fast when Stage 2 or Stage 3 holds an active project lease (`active_job_lease`), and Stage 2/3 lease acquisition has no awareness of active Stage 1 upload or OCR work.
4.  **Unscalable Stage 1 browsing and existing UI bugs:**
    Every attached source renders as an inline chip with action buttons in a wrapping strip that crowds the page when a project holds many files. Meanwhile, the main Catalog table displays only structured tables, leaving documents hidden in a right-hand tab behind an unsearchable `<select>` dropdown with no page or OCR counts. Existing Stage 1 UI bugs worsen this experience: catalog search fires four requests per keystroke with no debounce, table previews omit `sourceId`, catalog counts mix filtered table totals with mismatched source/doc counts, `Step3bScanView` truncates 5-page windows ahead of the first unapproved page, `?tab=scan` links from `SourceRecoveryDialogs` omit `&doc=<id>`, and `EXEMPT_QUERY_KEYS` omits `"doc"`, breaking dirty-navigation exemption.

## Goals

*   Allow multi-file selection (`<input multiple>`) in Stage 1 with immediate DOM input reset on submission and per-file browser-windowed uploads (`UPLOAD_WINDOW_SIZE = 2`) so every file keeps its 250 MB limit without exhausting browser HTTP/1.1 connections.
*   Provide an in-memory server-side Stage 1 job queue (`Stage1JobManager`) governed by a configurable workspace-wide concurrency limit (`WorkspaceSettings.stage1_max_concurrency`, default `2`, range `1..8`, with `OMP_THREAD_LIMIT=1` for Tesseract) that processes upload profiling/parsing and local OCR off the event loop and reports live status, `ProblemDetails` errors, `Retry`, and `Dismiss`/`Cancel` over a single project-scoped SSE stream.
*   Keep upload retry state in browser-held `File` objects and OCR retry state anchored on durable `SOURCE_ATTACHMENT` records in `project.sqlite` so failed jobs can be retried without staging duplicate 250 MB files on disk or migrating `runtime.sqlite`.
*   Expose local OCR availability (`pytesseract` and `tesseract` binary) via `GET /api/v1/system/doctor`, disable local OCR controls with `DRIVER_MISSING` install remediation when unavailable, and immediately enqueue local OCR when scanned PDF pages are approved manually or via a retroactive project-level `auto_approve_ocr` toggle scoped strictly to the current already-`OPEN` wave (`allow_auto_open=False`).
*   Surface persisted `OcrPageReceipt` text consistently in Stage 1 preview, Catalog OCR status, deterministic Stage 2 grounding, Stage 2 coordinator context, and Stage 2 scouts, keyed by `(source_id, source_binary_sha256, page_number)` so `DocumentMap` revision updates do not orphan OCR results.
*   Enforce bidirectional Stage 1 <-> Stage 2/3 mutual exclusion (`409 PROJECT_JOB_ACTIVE`): block Stage 2 and Stage 3 (`reason="stage1_queue_active"`) while Stage 1 jobs are `QUEUED` or `RUNNING` (showing a warning banner without blocking when only `FAILED` jobs remain), and reject and disable conflicting Stage 1 mutations under a single plain-English lock banner while Stage 2/3 holds `active_job_lease`.
*   Replace the wrapping source chip strip and document preview dropdown with a searchable `Sources (N)` tab (source management and wave locks) and a server-paginated harmonized `Catalog (T tables · D docs)` tab (tables and documents, page/OCR counts, `Needs OCR` filter, direct click-to-preview, and labeled parent-source actions in the preview header), while fixing the confirmed Stage 1 bugs (`include_catalog_comments`, `250 ms` search debounce, `sourceId` in `previewTable`, `Step3bScanView` window truncation, `?tab=scan&doc=<id>`, and `EXEMPT_QUERY_KEYS`).

## Non-Goals

*   **Vision LLM or external OCR API fallback and global PII-to-LLM consent:** Deferred to [nogoo9/open-dv#263](https://github.com/nogoo9/open-dv/issues/263). `FR-INT-02` PII masking and fail-closed redaction remain unchanged in this phase.
*   **Persistent `.runtime/runtime.sqlite` (`v3`) upload queue or disk-staged 250 MB retry binaries:** Server restarts do not resume unfinished browser uploads; failed OCR jobs retry from already-committed `SOURCE_ATTACHMENT` blobs in `project.sqlite`.
*   **Mutating `SEALED` waves or auto-opening Wave N+1 on `auto_approve_ocr`:** Retroactive auto-approve skips sealed waves and projects with no open wave.
*   **Breaking existing synchronous REST/CLI contracts or expanding closed error codes:** Existing `POST .../sources/upload` and `POST .../approve-scan` keep their synchronous contracts alongside additive Stage 1 job and catalog endpoints, and all errors reuse the existing 36-code `ErrorCode` catalog (`schemas/v2/error-codes.json`).
*   **Mixing Stage 1 jobs into Stage 2/3 `Run Explorer` or `Budget Meter`:** Stage 1 ingestion and OCR jobs use their own project-scoped Stage 1 queue state and SSE stream rather than `RunStateResp` (`step4 | step6`).

## Open Questions

None open at the Overview & Goals stage. All five architectural scoping decisions (`D1–D5`) were resolved in `.dev/docs/concepts_brief.md`, and external Vision/OCR fallback is tracked in [nogoo9/open-dv#263](https://github.com/nogoo9/open-dv/issues/263). Any implementation-level details (exact wire DTO names, SSE event schema, and `< 5,000`-token module boundaries) will be locked in the Technical Plan and Detailed Implementation sections.

## Critical User Journeys (CUJs)

### CUJ 1: Multi-File Mixed Upload, Bounded Concurrency & Partial Failure Recovery

*   **Given**: A user is on Stage 1 (`Setup & Data`) with `stage1_max_concurrency` set to `2` and no active Stage 2 or Stage 3 run on the project.
*   **When**: The user selects five mixed files (three CSV/SQLite files, one valid PDF, and one corrupted or oversized file) and clicks Upload.
*   **Then**: The browser clears `<input type="file">` immediately so new files can be picked right away, submits per-file requests within a bounded upload window, and shows all five items in the Stage 1 job queue over the project SSE stream; up to `2` files process concurrently across the workspace (`Queued — waiting for workspace worker slot` shown if saturated), the four valid files appear in `Sources` and `Catalog` as each completes, and the failed file displays its `ProblemDetails` error with `Retry` (re-submitting the browser-held `File` for retryable failures) and `Dismiss` actions.

### CUJ 2: Eager Local OCR via Manual Approval or Retroactive `OPEN`-Wave Auto-Approve

*   **Given**: Local OCR (`pytesseract` and `tesseract`) is installed on the host, and the project's current wave is `OPEN` with two scanned PDFs uploaded (one already present with unapproved scanned pages, and one uploaded later).
*   **When**: The user approves scanned pages manually on the first PDF or toggles project-level `Auto-approve OCR` ON (confirming the count of unapproved scanned pages in the `OPEN` wave).
*   **Then**: The server immediately enqueues local OCR jobs (`OMP_THREAD_LIMIT=1`) reading durable `SOURCE_ATTACHMENT` bytes from `project.sqlite`, streams per-page progress to Stage 1, writes append-only `OcrPageReceipt` records keyed stably against the PDF digest, updates the document's OCR status and remaining `pages needing OCR` in `Catalog`, and immediately renders the masked OCR text in Stage 1 page preview and deterministic Stage 2 grounding. Future scanned PDFs uploaded while `Auto-approve OCR` is ON queue local OCR automatically in the `OPEN` wave without touching `SEALED` waves.

### CUJ 3: Local OCR Unavailable (Fail-Closed Disabled Controls & Remediation)

*   **Given**: Either `pytesseract` or the system `tesseract` binary is missing on the host.
*   **When**: The user opens Stage 1 or inspects a scanned PDF in `Catalog`.
*   **Then**: `GET /api/v1/system/doctor` reports local OCR unavailable, so manual OCR triggers and the `Auto-approve OCR` toggle render disabled with inline `DRIVER_MISSING` install remediation and a reference to [issue #263](https://github.com/nogoo9/open-dv/issues/263) for planned external Vision/OCR fallback; no unredacted page images leave the host.

### CUJ 4: Bidirectional Stage 1 <-> Stage 2/3 Mutual Exclusion

*   **Given**: A project either (a) has `QUEUED` or `RUNNING` Stage 1 upload/OCR jobs, (b) has only `FAILED` Stage 1 jobs remaining, or (c) has an active Stage 2 or Stage 3 run holding `active_job_lease`.
*   **When**: In (a) or (b) the user attempts to start Stage 2 concept discovery, or in (c) the user opens or acts on Stage 1.
*   **Then**: In (a), Stage 2 start is blocked (`409 PROJECT_JOB_ACTIVE`, `reason="stage1_queue_active"`) with a Stage 1 queue banner showing active job progress; in (b), Stage 2 displays a warning banner highlighting the failed Stage 1 jobs (`Retry` / `Dismiss`) without blocking Stage 2; in (c), Stage 1 displays a single plain-English project lock banner linking to the active run, disables conflicting Stage 1 mutations (`Upload`, `Attach`, `Edit`, `Detach`, `Auto-approve OCR`, `Manual OCR`, `Domain Mode`, `Hints`, and `Retry`), and rejects any concurrent API/CLI Stage 1 mutation preflight with `409 PROJECT_JOB_ACTIVE`.

### CUJ 5: Harmonized `Sources` & `Catalog` Navigation at Scale

*   **Given**: A project contains multiple multi-table databases (hundreds of tables total) alongside 15 PDF and DOCX documents, several of which still need OCR.
*   **When**: The user manages files in the `Sources (N)` tab or filters the harmonized `Catalog (T tables · D docs)` tab using the `Needs OCR` chip and search box, then clicks a document or table row.
*   **Then**: `Sources (N)` lists each source once with its kind, table/page counts, status, `LOCK-<wave>` badge, and labeled `Inspect`, `Edit`, and `Detach` actions; `Catalog` paginates both tables and documents on the server, filters `Needs OCR` documents accurately across the entire project without counting tables, opens the selected table or document directly in the right-hand preview pane (removing redundant preview dropdowns/tabs), and shows labeled parent-source actions (`From: <source> · Inspect · Edit · Detach Source`) in the preview header.

## Technical Plan (Architecture)

```text
+---------------------------------------------------------------------------------------------------+
| Browser (web/src/)                                                                                |
|  - SourceAttachPanel: <input multiple>, immediate ref clear, UPLOAD_WINDOW_SIZE=2 per-file POSTs,  |
|    in-memory File map for Retry/Dismiss                                                           |
|  - ingestionSlice + Stage1JobQueuePanel: SseStreamParser -> GET .../stage1/jobs/events            |
|  - Stage1SourcesTab (Sources N) + Stage1CatalogTab (Tables & Docs + Needs OCR) + PreviewPanel     |
+-------------------------------+-----------------------------------+-------------------------------+
                                | HTTPS/HTTP loopback :8420         | Single project SSE
                                v                                   v
+---------------------------------------------------------------------------------------------------+
| Layer 5 API & CLI (src/opendv/api/, src/opendv/cli/)                                              |
|  - _routes_ingestion.py: POST /stage1/upload (202), POST /stage1/ocr (202), GET /stage1/jobs,     |
|    GET /stage1/jobs/events (SSE), POST /stage1/jobs/{id}/retry, DELETE /stage1/jobs/{id},         |
|    GET /evidence/catalog (paginated tables + docs + OCR status)                                   |
|  - _routes_sources.py: sync POST /sources/upload (off-loop, forwards include_catalog_comments)    |
|  - _routes_system.py: GET /system/doctor delegates ParsingCapabilitiesSnapshot to Layer 4         |
+-----------------------------------------------+---------------------------------------------------+
                                                |
                                                v
+---------------------------------------------------------------------------------------------------+
| Layer 4 Service & Workers (src/opendv/service/)                                                   |
|  - Stage1JobManager (_stage1_queue.py): ThreadPoolExecutor + threading.Condition coordinator      |
|    (workspace default max_concurrency=2, 1..8; profiling, liteparse, Tesseract OMP_THREAD_LIMIT=1)|
|  - _ocr_hydration.py: single read-time OcrPageReceipt overlay for Stage 1 preview,                |
|    deterministic & MCP Stage 2 grounding, coordinator context, and Stage 2 scouts                 |
|  - Mutual exclusion checks active_job_lease vs. Stage1JobManager inside <project_id>.lock          |
+-------------------------------+-----------------------------------+-------------------------------+
                                |                                   |
                                v                                   v
+-----------------------------------------------+   +-----------------------------------------------+
| Layer 2 Durable Project Store                 |   | Layer 2 Runtime Store                         |
| (.opendv/projects/<id>/project.sqlite)        |   | (.opendv/.runtime/runtime.sqlite)             |
|  - Serialized commits under <project_id>.lock |   |  - active_job_lease (Stage 2/3) checked       |
|  - SOURCE_ATTACHMENT, DOCUMENT_MAP,           |   |    atomically under <project_id>.lock         |
|    append-only OCR_RECEIPT, AUDIT_LOG         |   |  - No schema bump (stays RUNTIME_USER_VERSION |
|  - DocumentMap kept immutable                 |   |    = 2); no 250 MB retry files on disk        |
+-----------------------------------------------+   +-----------------------------------------------+
```

### 1. Layer 1 Contracts & Additive Settings (`src/opendv/models/`)

All new fields and DTOs inherit `StrictModel` (`extra="forbid"`) with explicit defaults so existing `<OS_USER_STATE>/opendv/settings.json`, `project.sqlite` rows, and `.opendv.zip` bundles load without migration errors:

*   **`WorkspaceSettings` (`src/opendv/models/project.py`):** Add `stage1_max_concurrency: int = Field(default=2, ge=1, le=8)` to bound concurrent Stage 1 upload and local OCR workers across all projects in the workspace.
*   **`ProjectSettingsSnapshot` & `ProjectSettingsPatchReq` (`src/opendv/models/project.py`):** Add `auto_approve_ocr: bool = False` on `ProjectSettingsSnapshot` and `auto_approve_ocr: bool | None = None` on `ProjectSettingsPatchReq` (non-null when present). Exclude `auto_approve_ocr` from `settings_modeling_sha256` (`InputProvenance`) so changing a Stage 1 document automation convenience setting never invalidates already-certified Stage 3 Vaults.
*   **`DoctorResponse` (`src/opendv/models/wire_dtos_readiness.py`):** Add `parsing_capabilities: ParsingCapabilitiesSnapshot | None = None` reusing `ParsingCapabilitiesSnapshot` (`pytesseract_available`, `tesseract_binary`) from `src/opendv/models/document_ir.py`.
*   **New Stage 1 & Catalog DTO module (`src/opendv/models/wire_dtos_ingestion.py`):**
    *   `Stage1JobKind`: `Literal["upload_ingest", "ocr_local"]`
    *   `Stage1JobStatus`: `Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"]`
    *   `Stage1JobRecord`: `job_id`, `project_id`, `kind`, `status`, `label` (filename or document name), `source_id` (`str | None`), `attempt` (`int`), `progress_current` (`int`), `progress_total` (`int`), `progress_phase` (`str`), `waiting_for_workspace_slot` (`bool`), `retryable` (`bool`), `error` (`ProblemDetails | None`), `created_at`, `started_at`, `finished_at`.
    *   `Stage1QueueSnapshotResp`: `project_id`, `max_concurrency`, `workspace_active_count`, `queued_count`, `running_count`, `failed_count`, `jobs: list[Stage1JobRecord]`, `latest_seq: int`.
    *   `Stage1JobEvent`: `seq: int`, `event_type: Literal["snapshot", "job_enqueued", "job_updated", "job_removed"]`, `snapshot: Stage1QueueSnapshotResp | None`, `job: Stage1JobRecord | None`, `removed_job_id: str | None`.
    *   `Stage1OcrEnqueueReq`: `source_id: str`, `page_numbers: list[int] | None = None` (defaults to all unapproved scanned pages), `rationale: str` (non-blank).
    *   `DocumentOcrStatus`: `Literal["TEXT_READY", "NEEDS_OCR_APPROVAL", "OCR_QUEUED", "OCR_RUNNING", "OCR_READY", "OCR_FAILED", "BINARY_ABSENT"]`.
    *   `CatalogEntryKind`: `Literal["table", "document"]`.
    *   `CatalogEntry`: unified row carrying `entry_id`, `entry_kind`, `source_id`, `source_name`, `source_kind`, `title` (table name or filename), `locked_in_wave`, structured summary fields (`cluster_id`, `col_count`, `pii_col_count`, `badge`), and document summary fields (`page_count`, `scanned_page_count`, `approved_page_count`, `ocr_completed_pages`, `pages_needing_ocr`, `ocr_status`, `active_job_id`).
    *   `CatalogCounts`: `total_tables`, `total_docs`, `needs_ocr_docs`.
    *   `CatalogPageResp`: `items: list[CatalogEntry]`, `counts: CatalogCounts`, `page: PageMeta` (reusing `PageMeta` from `wire_dtos_visibility.py` with `total`, `limit`, `offset`, `has_more`, `facets`).

### 2. In-Memory `Stage1JobManager` & Concurrency Architecture (Layer 4)

*   **Service ownership & lifecycle (`src/opendv/service/workflows/_stage1_queue.py`, `_stage1_ocr_worker.py`):**
    *   Attach `Stage1JobManager` to `OpenDVService` (not FastAPI-only `RunTaskManager`) so service-level gates work identically from API, CLI, and MCP, and cancel/drain workers via `async def shutdown_stage1_jobs()` inside `create_app._lifespan` before synchronous `OpenDVService.close()`.
    *   Maintain an in-memory per-project job registry (`dict[str, Stage1JobRecord]`, retaining up to `200` terminal jobs per project) backed by a `concurrent.futures.ThreadPoolExecutor` and a `threading.Condition` coordinator that reads `WorkspaceSettings.stage1_max_concurrency` dynamically on every dispatch and `PUT /settings` update—making enqueue, retry, cancel, and concurrency wakeup safe from both sync (`def`) and async (`async def`) paths without server restart.
    *   Execute CPU/IO work (file profiling, LiteParse parsing, Tesseract OCR) in worker threads off FastAPI's event loop so SSE streams and read endpoints remain responsive, delivering events to registered `(loop, asyncio.Queue)` subscribers via `loop.call_soon_threadsafe`. Set `os.environ.setdefault("OMP_THREAD_LIMIT", "1")` in `run_pytesseract_ocr` so parallel OCR workers stay single-threaded per worker while honoring an explicit operator shell override.
    *   Acquire `project_service.project_lock(project_id)` only around the short `project.sqlite` commit (`commit_source_mutation`, `_persist_source_artifacts`, or `OCR_RECEIPT` writes) so parallel parsing across multiple files does not serialize on `project.sqlite` until commit.
*   **Upload intake & retry semantics:**
    *   Preserve synchronous `POST /api/v1/projects/{project_id}/sources/upload` (`200 SourceSummary`), moving its profiling/parsing execution off-loop (`asyncio.to_thread`) and fixing it to accept and forward `include_catalog_comments: bool = True` to `profile_structured_with_proving()`.
    *   Add async `POST /api/v1/projects/{project_id}/stage1/upload` (`202 Stage1JobRecord`, added to `_UPLOAD_RE` in `_security.py`, preserving the 250 MB per-file `MAX_REQUEST_BODY_BYTES` cap). Browser submits one HTTP request per file (`UPLOAD_WINDOW_SIZE = 2`) and keeps the `File` object in client memory so upload `Retry` re-submits the file without writing temporary 250 MB files on server disk.
    *   Reject request-level violations synchronously (`413` over 250 MB, `409 PROJECT_JOB_ACTIVE`, `422` missing file or invalid multipart field); for accepted `202` jobs that fail inside the worker, mark `retryable=False` for deterministic validation/parse failures (invalid extension, empty/corrupt payload) and `retryable=True` for transient processing failures.
    *   When an uploaded PDF finishes committing into a currently `OPEN` wave and `settings_snapshot.auto_approve_ocr` is `True` with local Tesseract available, automatically approve its scanned pages (recording an `AUDIT_LOG` entry) and enqueue an `ocr_local` job.
*   **Local OCR execution & retry semantics:**
    *   Triggered by `POST /api/v1/projects/{project_id}/stage1/ocr`, auto-approve on new PDF upload, or retroactive `PATCH /api/v1/projects/{project_id}/settings` (`auto_approve_ocr=True`).
    *   Retroactive toggle strictly targets `OPEN` waves (`allow_auto_open=False`): if the latest wave is `SEALED` with no open wave, persist `auto_approve_ocr=True` for future uploads without silently opening Wave N+1 or touching frozen `SEALED` consent; for `OPEN` waves, skip `METADATA_ONLY_BINARY_ABSENT` documents and pages already covered by matched `OcrPageReceipt`s.
    *   Deduplicate active OCR jobs by `(project_id, source_id, source_binary_sha256, "ocr_local")`—if a matching job is already `QUEUED` or `RUNNING`, return the existing job instead of scheduling duplicate work.
    *   Render each target page at `150` DPI via `ParsingService.render_document_page(..., approve_scan=True, sink_class="LOCAL_HUMAN_IO", redaction="off", options=ParseOptions(dpi=150))` and run `run_pytesseract_ocr` directly (avoiding `run_ocr_on_pdf_bytes()`, which downscales images to 45 KB 16-color grayscale PNGs for the MCP broker). Mask extracted text via `mask_page_text_with_aba_tokens(normalize_page_text(...))` and commit append-only `ArtifactKind.OCR_RECEIPT` rows keyed by `(doc_id=source_id, source_binary_sha256, page_number)` under `<project_id>.lock`.
    *   Retrying a failed `ocr_local` job (`POST .../stage1/jobs/{job_id}/retry`) re-enqueues directly from the durable `SOURCE_ATTACHMENT` stored in `project.sqlite`, skipping pages that already succeeded in an earlier attempt.

### 3. Unified Read-Time `OcrPageReceipt` Hydration (`_ocr_hydration.py`)

*   **Fix receipt matching (`src/opendv/service/workflows/_discovery_wave_ops.py` & `project/core/waves.py`):** Update receipt matching to key on `(source_id == receipt.doc_id, source_binary_sha256, page_number)` rather than rejecting whenever `document_map_rev_id != dmap_rev_id`, while preserving `SEALED`-wave `wave_pins` enforcement.
*   **Single Layer-4 hydration helper (`src/opendv/service/workflows/_ocr_hydration.py`):** Compose immutable `DocumentMap` / freshly parsed `ParsedDocumentIR` with matched `OcrPageReceipt`s in one shared helper used by all readers:
    1.  **Stage 1 Preview (`_source_doc_pages.py` `get_document_pages`):** Overlay matched `OcrPageReceipt.ocr_text_masked` onto approved scanned pages so Stage 1 displays OCR text immediately after job completion. Add additive `skip_unapproved: bool = False` so `Step3bScanView.tsx` loads readable pages in the 5-page window without affecting callers expecting `422 UNREDACTED_SCAN_BLOCKED`.
    2.  **Deterministic & MCP Stage 2 Grounding (`_discovery_ground_ops.py` `prepare_project_grounding` & `_mcp_doc_grounding_tool.py` `coord_ground_documents`):** Hydrate `ParsedDocumentIR` with matched OCR text as updated `PageSlice` text plus synthetic paragraph `DocumentBlock`s (since `UnstructuredGroundingEngine` iterates `ir.blocks`) before caching `ctx.parsed_irs[sid]` or invoking grounding, preserving `<MASKED_PII>` isolation so masked spans elsewhere on a page never block unrelated candidate quotes.
    3.  **Stage 2 Coordinator Context (`_discovery_run_ctx.py` `build_source_and_doc_context`):** Preserve `BINARY_ABSENT` precedence when both `disk_path` and `raw_bytes` are absent, and compute document readiness using hydrated OCR page counts alongside native text `char_count`.
    4.  **Stage 2 Scouts (`_mcp_scout_tools.py`):** Hydrate `scout_read_document_pages()` from matched `OcrPageReceipt`s, and let `scout_view_page_image()` reuse an already-matched receipt (`ocr_box_count >= 1`) by returning `ImageOcrResult(redacted_png_b64="", ocr_text=rcpt.ocr_text_masked, ocr_box_count=rcpt.ocr_box_count, receipt_id=rcpt.receipt_id, redaction_applied=True)` without re-running Tesseract or writing a duplicate `OcrPageReceipt`.
*   Keep `ArtifactKind.DOCUMENT_MAP` immutable; derive `ocr_completed_pages`, `pages_needing_ocr`, and `DocumentOcrStatus` dynamically when serving Stage 1 catalog responses.

### 4. Bidirectional Stage 1 <-> Stage 2/3 Mutual Exclusion & Lock Order

*   **Lock-order invariant:** Preserve `_registry.lock -> <project_id>.lock -> project.sqlite -> runtime.sqlite`. `Stage1JobManager`'s internal `threading.Condition` / `Lock` protects only in-memory dictionaries/queues and is strictly a leaf lock (never held while calling `ProjectService`, `runtime_store`, or acquiring `<project_id>.lock`).
*   **Stage 2/3 active -> Stage 1 blocked:**
    *   Fix `apply_project_settings_update()` (`src/opendv/service/settings_svc.py`) to honor `require_no_active_lease=True` by checking `ensure_no_live_leases()` inside `<project_id>.lock`.
    *   Enforce `ensure_no_live_leases()` both preflight and inside `<project_id>.lock` commit across all Stage 1 mutations (`attach_source`, `upload_source`, `reattach_source`, `detach_source`, `approve_scan_pages`, `POST /stage1/upload`, `POST /stage1/ocr`, `POST /stage1/jobs/{job_id}/retry`, and project settings patches), failing closed with `409 PROJECT_JOB_ACTIVE`. `DELETE /stage1/jobs/{job_id}` (`Cancel`/`Dismiss`) stays permitted.
    *   Block `detach_source` / `reattach_source` with `409 PROJECT_JOB_ACTIVE` if an `ocr_local` job is currently `QUEUED` or `RUNNING` for that `source_id`.
*   **Stage 1 active -> Stage 2 & Stage 3 blocked:**
    *   Add a Layer-2-safe `pre_claim_guard: Callable[[], None] | None = None` parameter to `ProjectService.claim_job_lease()` and `claim_lease_under_lock()` (`project/core/service.py`, `project/core/_leases.py`), invoked inside `<project_id>.lock` before inserting `active_job_lease`.
    *   Inside `_harness_factory.py:acquire_project_job_lease()`, wrap lease claim in `with project_service.project_lock(project_id):` and pass `pre_claim_guard=lambda: stage1_queue.assert_no_active_jobs(project_id)` for both Stage 2 (`DiscoveryService`) and Stage 3 (`VaultService`).
    *   Block Stage 2 and Stage 3 (`409 PROJECT_JOB_ACTIVE`, `ProblemDetails.context["reason"] = "stage1_queue_active"`) **only** when `QUEUED` or `RUNNING` Stage 1 jobs exist for `project_id`. If only `FAILED` jobs remain, Stage 2 proceeds while the UI shows a prominent warning banner listing failed jobs with `Retry` / `Dismiss` actions.

### 5. Additive API, Single Project SSE Stream & CLI/MCP Parity

*   **New Group in FastAPI (`src/opendv/api/_routes_ingestion.py`):**
    *   `POST /api/v1/projects/{project_id}/stage1/upload` -> `202 Stage1JobRecord`
    *   `POST /api/v1/projects/{project_id}/stage1/ocr` -> `202 Stage1JobRecord`
    *   `GET /api/v1/projects/{project_id}/stage1/jobs` -> `200 Stage1QueueSnapshotResp`
    *   `GET /api/v1/projects/{project_id}/stage1/jobs/events` -> `200 text/event-stream` (single project-scoped SSE stream emitting an immediate `snapshot` event, live updates bridged via `loop.call_soon_threadsafe` into per-subscriber `asyncio.Queue`s, bounded 256-event `Last-Event-ID` replay buffer, 15s keepalives, and disconnect cleanup—isolated from `step4`/`step6` `RunStreamEvent` and `Run Explorer`; `Stage1JobEvent` registered in `_install_openapi_customizer` in `server.py`)
    *   `POST /api/v1/projects/{project_id}/stage1/jobs/{job_id}/retry` -> `202 Stage1JobRecord`
    *   `DELETE /api/v1/projects/{project_id}/stage1/jobs/{job_id}` -> `204` (`Cancel` if active, `Dismiss` if terminal)
    *   `GET /api/v1/projects/{project_id}/evidence/catalog` -> `200 CatalogPageResp` (supports `kind=all|table|document`, `needs_ocr=true|false`, `q`, `source_id`, `limit`, `offset`)
*   **System Capability Discovery (`app_service.py`, `harness_svc.py`, `_routes_system.py`):** `OpenDVService.run_doctor()` passes `ParsingService.get_capabilities()` into `harness_svc.run_doctor()` so `GET /api/v1/system/doctor` populates `DoctorResponse.parsing_capabilities` without adding Layer-5 parsing imports.
*   **CLI & Contract Parity (`src/opendv/cli/`):** Add `--stage1-max-concurrency` to `opendv settings set`, tri-state `--auto-approve-ocr/--no-auto-approve-ocr` to `opendv project settings set`, `opendv source catalog --project <id>` (filtering by `--kind`, `--needs-ocr`, `--source`, `--q`), and `opendv source jobs <list|cancel|dismiss|retry> --project <id>`, then regenerate `schemas/v2/{cli-spec,openapi}.json`, `docs/16-cli-reference.md`, and `web/src/api/types.generated.ts` via `uv run python -m opendv.cli.export_contracts`, `uv run python scripts/generate_cli_reference.py`, and `bun run --cwd web codegen`.

### 6. Modular Stage 1 Frontend Architecture (`web/src/`, `< 5,000` tokens/module `D16`)

*   **Split `SetupDataPage.tsx` and store helpers into focused modules (`D16`):**
    *   `ingestionSlice.ts` + `ingestionClient.ts`: owns the single project-scoped `SseStreamParser` subscription at `/api/v1/projects/{pid}/stage1/jobs/events` (staying active across Stage 1 -> Stage 2 navigation), holds `pendingUploadFiles: Map<string, File>` for in-session retry (falling back to disabled `"Re-select file to retry"` after page reload), calls `api.getSystemDoctor()` on route bootstrap, and triggers catalog/page refresh on terminal job events.
    *   `SourceAttachPanel.tsx`: `<input ref={fileInputRef} type="file" multiple>`, immediate `fileInputRef.current.value = ""` on submit, `UPLOAD_WINDOW_SIZE = 2` concurrent upload window, `include_catalog_comments` forwarding, and `Path / Databricks` disabled state under active project lease.
    *   `Stage1JobQueuePanel.tsx`: renders `stage1Queue` job cards with progress bars, workspace-slot wait indicators (`"Queued — waiting for workspace worker slot (N/N busy)"`), `ProblemDetails` + `RemediationList`, `Retry` (disabled when `retryable === false` or browser file missing after reload), `Cancel`, and `Dismiss`.
    *   `Stage1SourcesTab.tsx`: searchable `Sources (N)` list showing source name, kind, contents (`N tables` or `N pages · M need OCR`), status, `LOCK-<wave>` badge, and labeled `Inspect`, `Edit`, `Detach` actions (disabled when locked in wave or active Stage 2/3 run; `Detach` confirms via an accessible `<dialog>`).
    *   `Stage1CatalogTab.tsx`: server-paginated `Catalog (T tables · D docs)` backed by `GET /evidence/catalog`, quick filter chips (`All`, `Tables`, `Documents`, `Needs OCR`), `250 ms` debounced search, source filter, and direct click-to-preview.
    *   `Stage1PreviewPanel.tsx`: driven strictly by selected Catalog entry (removing competing `Table Rows / Documents` tabs and document `<select>` dropdown); displays labeled parent-source actions (`From: <source> · Inspect · Edit · Detach Source` with confirmation dialog showing table count), passes `sourceId` into `previewTable`, and embeds `Step3bScanView` (with OCR capability disabled state, `DRIVER_MISSING` install remediation, and [issue #263](https://github.com/nogoo9/open-dv/issues/263) note when Tesseract is unavailable, removing/disabling `allow_unredacted_external_ocr`).
    *   `SetupDataPage.tsx` & Stage 2 lock banner: a single plain-English lock banner whenever `has_active_lease` is true (disabling all Stage 1 mutations), `Auto-approve OCR` project toggle with retroactive count confirmation on `OPEN` waves (skipping confirmation when `0` pages qualify), `?tab=scan` / `?doc=` query-param routing from `SourceRecoveryDialogs` (`EXEMPT_QUERY_KEYS` includes `"doc"`), and `BusinessConceptsPage.tsx` Stage 1 queue gate (`QUEUED`/`RUNNING` block vs. `FAILED` warning banner with `Retry` / `Dismiss`).

## Alternatives Considered

### Alternative A: Integrate Vision LLM / External OCR API Fallback in This Phase

*   **Pros**: Allows extracting text from scanned PDFs immediately when local `pytesseract` or the `tesseract` binary is not installed on the host.
*   **Cons**: All four runners behind `AgentHarnessPort` (`agy`, `claude-cli`, `claude`, `gemini`) currently accept text-only prompts, requiring a multimodal transport layer and per-provider capability detection. Sending unredacted scanned images to an external model also crosses the `FR-INT-02` privacy boundary and requires a scoped global opt-in, immutable per-project `AUDIT_LOG` consent, immediate post-extraction PII re-masking, and page/token cost ceilings.
*   **Reason for Rejection**: Rejected by author: deferred to [nogoo9/open-dv#263](https://github.com/nogoo9/open-dv/issues/263) because all four `AgentHarnessPort` runners are currently text-only and introducing unredacted scanned-image egress requires a separate multimodal port, per-project `AUDIT_LOG` consent, post-extraction re-masking, and page/token cost bounds.

### Alternative B: Persistent `.runtime/runtime.sqlite` (`v3`) Upload Queue with 250 MB Disk-Staged Retry Payloads

*   **Pros**: Queued uploads and failed upload retry payloads would survive full server restarts or browser tab closes.
*   **Cons**: Requires bumping `RUNTIME_USER_VERSION` from `2` to `3`, expanding `RuntimeCoordinationStore`, writing up to 250 MB of unredacted user files to `.runtime/` staging directories, enforcing staging disk quotas and Win32/POSIX ACL cleanup, reconciling pre-allocated `source_id` records to prevent duplicate sources after crashes, and capping restart retries against corrupt poison-pill files.
*   **Reason for Rejection**: Rejected by author: chose the lighter in-memory `Stage1JobManager` paired with browser-held `File` objects for upload retries and durable `SOURCE_ATTACHMENT` blobs for OCR retries, avoiding `RUNTIME_USER_VERSION` `2 -> 3` migration, staging disk quotas/ACL cleanup, and crash-loop recovery machinery.

### Alternative C: Blocking Stage 2 When Only `FAILED` Stage 1 Jobs Remain

*   **Pros**: Prevents any Stage 2 concept discovery run until every failed upload or OCR job in Stage 1 has been retried or dismissed.
*   **Cons**: One corrupt or unsupported file in a multi-file batch forces extra dismissal steps before the user can proceed with the valid sources already in the project.
*   **Reason for Rejection**: Rejected by author: block Stage 2 and Stage 3 (`409 PROJECT_JOB_ACTIVE`, `reason="stage1_queue_active"`) only while Stage 1 jobs are `QUEUED` or `RUNNING`; display a prominent warning banner with `Retry` and `Dismiss` actions when only `FAILED` jobs remain so one bad file does not block progress.

### Alternative D: Conditional Client Polling (`1.5s`) Instead of a Single Project SSE Stream

*   **Pros**: Avoids holding a persistent `EventSource` connection open on `127.0.0.1:8420` while jobs are running.
*   **Cons**: Introduces up to 1.5 seconds of progress lag, generates repeated empty poll requests, and creates brief mismatches between queue completion and catalog refreshes.
*   **Reason for Rejection**: Rejected by author: chose a single project-scoped SSE stream (`GET /api/v1/projects/{project_id}/stage1/jobs/events`) for immediate progress updates and terminal catalog invalidation without repeated polling requests.

### Alternative E: Mutating Synchronous `POST .../sources/upload` / `POST .../approve-scan` In Place or Batching N Files in One Multipart Request

*   **Pros**: Reuses existing route URLs without adding `/stage1/upload` or `/stage1/ocr`, or sends multiple files in one HTTP request.
*   **Cons**: Changing existing synchronous `200 SourceSummary` / `200 DocumentMap` endpoints into `202` async responses breaks existing REST, CLI `--api-url`, and test contracts. Combining multiple files into one multipart POST causes the combined batch to hit the per-request 250 MB `MAX_REQUEST_BODY_BYTES` limit (`_security.py`) and complicates partial failure handling.
*   **Reason for Rejection**: Rejected by author: preserve existing synchronous endpoints for CLI and backward compatibility, and send one file per HTTP request to `POST .../stage1/upload` so each file retains the full 250 MB `MAX_REQUEST_BODY_BYTES` cap and isolated error reporting.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:** `FR-INT-02` fails closed as before: no unredacted scanned images leave the host (Vision/LLM OCR remains deferred to [#263](https://github.com/nogoo9/open-dv/issues/263)), local OCR output is masked via `mask_page_text_with_aba_tokens()` before storage, `_UPLOAD_RE` enforces strict multipart route matching and 250 MB per-file bounds (`MAX_REQUEST_BODY_BYTES`), and loopback open access (`D18`) is preserved.
*   **Performance & Latency:** Heavy file profiling and Tesseract OCR execute off FastAPI's event loop (`Stage1JobManager` worker threads and `asyncio.to_thread` for sync uploads) with `OMP_THREAD_LIMIT=1` under `stage1_max_concurrency` (`1..8`). Browser concurrency of `UPLOAD_WINDOW_SIZE = 2` plus 1 project SSE connection stays within the browser's 6-connection HTTP/1.1 per-origin limit on `127.0.0.1:8420`. Server-paginated `/evidence/catalog` and `250 ms` search debouncing keep catalog refreshes under `300 ms`.
*   **Rollout & Rollback:** All Layer-1 `StrictModel` additions use backward-compatible defaults (`stage1_max_concurrency=2`, `auto_approve_ocr=False`, `parsing_capabilities=None`), `runtime.sqlite` remains at `RUNTIME_USER_VERSION = 2` with zero schema migration, existing synchronous REST/CLI endpoints remain unchanged, and reverting requires no database downgrade.

--------------------------------------------------------------------------------

### Additional Resources

*   [AGENTS.md](../../AGENTS.md) — Root V2 invariants (`FR-INT-02`, `REQ-CORE-01`, `D16`, `D18`, `REQ-DOC-01`).
*   [app-e2e-experience-redesign.md](./app-e2e-experience-redesign.md) — 4-Stage Workbench experience, Stage 1 table pagination, and visibility contracts.
*   [project-state-component.md](./project-state-component.md) — `ProjectStore`, `RuntimeCoordinationStore`, lock ordering, `active_job_lease`, and `OPEN`/`SEALED` waves.
*   [unstructured-parsing-engine.md](./unstructured-parsing-engine.md) — `ParsingService`, LiteParse, `tesseract`/`pytesseract` capability checks, and PII redaction.
*   [unstructured-ontology-grounding-and-step4-unification.md](./unstructured-ontology-grounding-and-step4-unification.md) — Module 1B deterministic document grounding, `OcrPageReceipt`, and Step 4 scout tools.
*   [nogoo9/open-dv#263](https://github.com/nogoo9/open-dv/issues/263) — Deferred Vision LLM / external OCR API integration issue.

### Future Improvements

*   **Vision LLM & External OCR API Integration ([#263](https://github.com/nogoo9/open-dv/issues/263)):** Add a multimodal OCR port with scoped workspace opt-in (`allow_unredacted_llm_ocr`), per-project `AUDIT_LOG` consent, immediate PII re-masking, and page/token cost ceilings when local Tesseract is absent.
*   **Optional Restart-Persistent Queue:** If multi-hour ingestion batches become common, persist Stage 1 job metadata and pre-allocated `source_id` checkpoints in `runtime.sqlite` (`v3`) with disk quota bounds.
*   **Live CLI `--wait` Stream Consumption:** Allow `opendv source upload --async --wait` and `opendv source ocr --wait` to follow `/stage1/jobs/events` directly from the CLI.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

The work spans 42 file groups ordered into four buildable phases so each layer compiles, passes contract/architecture checks, and runs isolated tests before moving upward.

### Phase 1: Layer 1–2 Contracts, Settings, OMP Guard & Receipt Matching

##### 1. `src/opendv/models/project.py` (Modify)
*   **Type / Scope**: Layer-1 Pydantic v2 `StrictModel` settings schemas.
*   **Proposed Changes**: Add `stage1_max_concurrency: int = Field(default=2, ge=1, le=8)` to `WorkspaceSettings`, `auto_approve_ocr: bool = False` to `ProjectSettingsSnapshot`, and `auto_approve_ocr: bool | None = None` to `ProjectSettingsPatchReq` (validator rejects `auto_approve_ocr=None` when key is explicitly supplied) so existing settings files and `.opendv.zip` bundles remain valid.

##### 2. `src/opendv/models/wire_dtos_readiness.py` (Modify)
*   **Type / Scope**: Layer-1 diagnostic wire DTO.
*   **Proposed Changes**: Add `parsing_capabilities: ParsingCapabilitiesSnapshot | None = None` to `DoctorResponse` to expose `pytesseract_available` and `tesseract_binary` across API and CLI without adding a new endpoint.

##### 3. `src/opendv/models/wire_dtos_ingestion.py` (Create)
*   **Type / Scope**: Layer-1 Pydantic v2 Stage 1 queue and harmonized catalog DTOs (isolated module to preserve the `D16` `< 5,000`-token ceiling on `wire_dtos_discovery.py`; reuses `PageMeta` from `wire_dtos_visibility.py`).
*   **Proposed Changes**: Define strict DTOs with `extra="forbid"`:
    *   `Stage1JobKind`: `Literal["upload_ingest", "ocr_local"]`.
    *   `Stage1JobStatus`: `Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"]`.
    *   `Stage1JobRecord`: `job_id: str` (`"st1_" + 12 hex chars`), `project_id: str`, `kind: Stage1JobKind`, `status: Stage1JobStatus`, `label: str`, `source_id: str | None = None`, `source_binary_sha256: str | None = None`, `attempt: int = Field(default=1, ge=1)`, `progress_current: int = Field(default=0, ge=0)`, `progress_total: int = Field(default=0, ge=0)`, `progress_phase: Literal["queued", "parsing", "profiling", "rendering", "ocr", "committing", "completed", "failed", "cancelled"] = "queued"`, `waiting_for_workspace_slot: bool = False`, `retryable: bool = False`, `error: ProblemDetails | None = None`, `created_at: str` (ISO-8601 UTC), `started_at: str | None = None`, `finished_at: str | None = None`.
    *   `Stage1QueueSnapshotResp`: `project_id: str`, `max_concurrency: int`, `workspace_active_count: int`, `queued_count: int`, `running_count: int`, `failed_count: int`, `jobs: list[Stage1JobRecord]` (terminal entries capped at `200` most recent per project), `latest_seq: int`.
    *   `Stage1JobEvent`: `seq: int`, `event_type: Literal["snapshot", "job_enqueued", "job_updated", "job_removed"]`, `snapshot: Stage1QueueSnapshotResp | None = None`, `job: Stage1JobRecord | None = None`, `removed_job_id: str | None = None`.
    *   `Stage1OcrEnqueueReq`: `source_id: str`, `page_numbers: list[int] | None = None` (each item `ge=1`, deduped and sorted when supplied; defaults to all un-OCR'd scanned pages), `rationale: str = Field(min_length=1, max_length=500)` (stripped; blank whitespace rejected), `wave_id: str | None = None`.
    *   `DocumentOcrStatus`: `Literal["TEXT_READY", "NEEDS_OCR_APPROVAL", "OCR_QUEUED", "OCR_RUNNING", "OCR_READY", "OCR_FAILED", "BINARY_ABSENT"]`.
    *   `CatalogEntryKind`: `Literal["table", "document"]`.
    *   `CatalogEntry`: `entry_id: str` (`f"tbl:{source_id}:{title}"` for tables, `f"doc:{source_id}"` for documents), `entry_kind: CatalogEntryKind`, `source_id: str`, `source_name: str`, `source_kind: str`, `title: str`, `locked_in_wave: str | None = None`, structured fields (`cluster_id: str | None = None`, `col_count: int | None = None`, `pii_col_count: int | None = None`, `badge: str | None = None`), and document fields (`page_count: int | None = None`, `scanned_page_count: int | None = None`, `approved_page_count: int | None = None`, `ocr_completed_pages: int | None = None`, `pages_needing_ocr: int | None = None`, `ocr_status: DocumentOcrStatus | None = None`, `active_job_id: str | None = None`).
    *   `CatalogCounts`: `total_tables: int`, `total_docs: int`, `needs_ocr_docs: int` (always project-wide totals unaffected by query filters).
    *   `CatalogPageResp`: `items: list[CatalogEntry]`, `counts: CatalogCounts`, `page: PageMeta`.

##### 4. `src/opendv/models/__init__.py` (Modify)
*   **Type / Scope**: Layer-1 public package exports.
*   **Proposed Changes**: Re-export `ParsingCapabilitiesSnapshot` from `document_ir.py` and all new Stage 1 ingestion and catalog types from `wire_dtos_ingestion.py`.

##### 5. `src/opendv/parsing/redaction.py` (Modify)
*   **Type / Scope**: Layer-2 local Tesseract OCR wrapper.
*   **Proposed Changes**: Call `os.environ.setdefault("OMP_THREAD_LIMIT", "1")` before `pytesseract.image_to_data` inside `run_pytesseract_ocr()` so parallel local OCR workers stay single-threaded per worker by default while respecting an explicit operator shell `OMP_THREAD_LIMIT` override.

##### 6. `src/opendv/project/core/waves.py` (Modify)
*   **Type / Scope**: Layer-2 wave provenance and OCR receipt matcher.
*   **Proposed Changes**: Update `_match_ocr_receipt()` to key matching on `(receipt.doc_id == source_id, receipt.source_binary_sha256, receipt.page_number)` rather than rejecting receipts when `document_map_rev_id` advances while `source_binary_sha256` stays identical (preserving `SEALED`-wave pin filtering). Keep `compute_settings_modeling_sha256()` restricted to modeling fields so toggling `auto_approve_ocr` never marks certified Vaults stale.

##### 7. `src/opendv/project/core/_leases.py` & `src/opendv/project/core/service.py` (Modify)
*   **Type / Scope**: Layer-2 project lease acquisition hook (DAG-compliant without importing Layer 4).
*   **Proposed Changes**: Add optional `pre_claim_guard: Callable[[], None] | None = None` to `ProjectService.claim_job_lease()` and `claim_lease_under_lock()`, invoked inside `<project_id>.lock` immediately before inserting `active_job_lease`.

*   **Phase 1 Verification Checkpoint**:
    *   `uv run pytest tests/architecture/ tests/models/ tests/parsing/ tests/project/ -m "not live_provider" -v`
    *   `uv run mypy src/opendv/models src/opendv/parsing src/opendv/project`
    *   `uv run ruff check src/opendv/models src/opendv/parsing src/opendv/project`

---

### Phase 2: Layer 4 Hydration, `Stage1JobManager`, OCR Worker, Catalog & Mutual Exclusion

##### 8. `src/opendv/service/workflows/_ocr_hydration.py` (Create)
*   **Type / Scope**: Layer-4 shared OCR receipt overlay helper.
*   **Proposed Changes**: Compose immutable `DocumentMap` and freshly parsed `ParsedDocumentIR` objects with matched `OcrPageReceipt`s in one shared reader:
    *   **Receipt deduplication:** Select the latest `OcrPageReceipt` per `(doc_id, source_binary_sha256, page_number)` ordered by `(created_at, append_index)` among receipts matching `source_binary_sha256` (respecting `SEALED`-wave pins).
    *   **`ParsedDocumentIR` block and slice synthesis:** For each page with a matched receipt, update `PageSlice` (`text=rcpt.ocr_text_masked`, `extracted_via="ocr_text"`, `needs_ocr=False`, `canonical_text_sha256`, `raw_text_length`, `non_ws_chars`) and inject synthetic paragraph `DocumentBlock`s with `PageSpan(page_number=p, start_char=0, end_char=len(rcpt.ocr_text_masked))` so `UnstructuredGroundingEngine` iterates populated `ir.blocks`.
    *   **`DocumentOcrStatus` priority order:** Evaluate in order: (1) `BINARY_ABSENT` if binary is absent (`METADATA_ONLY_BINARY_ABSENT`), (2) `OCR_RUNNING` if an active `ocr_local` job is `RUNNING` for `(source_id, source_binary_sha256)`, (3) `OCR_QUEUED` if `QUEUED`, (4) `OCR_FAILED` if pages remain needing OCR and the latest in-memory terminal `ocr_local` job is `FAILED`, (5) `TEXT_READY` if `scanned_page_count == 0`, (6) `OCR_READY` if all scanned pages have matched `OcrPageReceipt`s (`pages_needing_ocr == 0`), and (7) `NEEDS_OCR_APPROVAL` otherwise (including post-restart approved pages that still lack persisted receipts).

##### 9. `src/opendv/service/workflows/_stage1_queue.py` (Create)
*   **Type / Scope**: Layer-4 in-memory Stage 1 job manager and SSE event multiplexer.
*   **Proposed Changes**: Implement `Stage1JobManager` hosted on `OpenDVService`:
    *   Schedule `upload_ingest` and `ocr_local` workers on a `concurrent.futures.ThreadPoolExecutor` gated by a `threading.Condition` reading `WorkspaceSettings.stage1_max_concurrency` dynamically (`wake_dispatchers()` triggered on concurrency updates), making enqueue, retry, cancel, and slot wakeups safe from both synchronous `def` routes/CLI and `async def` endpoints.
    *   Protect in-memory dictionaries only with a leaf-level lock (never acquired around `ProjectService` or `<project_id>.lock`). Retain up to `200` terminal jobs per project, deduplicate active `ocr_local` jobs by `(project_id, source_id, source_binary_sha256, "ocr_local")`, and expose `has_active_jobs(project_id)`, `has_active_ocr_for_source(project_id, source_id)`, and `assert_no_active_jobs(project_id)` (`409 PROJECT_JOB_ACTIVE`, `context={"reason": "stage1_queue_active"}`).
    *   Track cooperative per-job `threading.Event` cancellation flags: `QUEUED` jobs transition directly to `CANCELLED` without starting; `RUNNING` jobs check `cancel_event` before each page render, OCR step, and artifact commit and transition to `CANCELLED`.
    *   Maintain a `256`-event per-project ring buffer and broadcast `Stage1JobEvent`s to `(loop, asyncio.Queue)` SSE subscribers via `loop.call_soon_threadsafe` (falling back to a full `snapshot` event whenever `Last-Event-ID` is missing or older than the ring buffer head). Provide `async def shutdown(timeout_s: float = 5.0)` for lifespan drain and synchronous `cancel_all()` for `close()`.

##### 10. `src/opendv/service/workflows/_stage1_ocr_worker.py` (Create)
*   **Type / Scope**: Layer-4 local OCR job runner and retroactive `OPEN`-wave fan-out.
*   **Proposed Changes**: Read durable `SOURCE_ATTACHMENT`s from `project.sqlite` (skipping `METADATA_ONLY_BINARY_ABSENT`). For each target page not already covered by a matched `OcrPageReceipt`, render at `150` DPI via `ParsingService.render_document_page(..., approve_scan=True, sink_class="LOCAL_HUMAN_IO", redaction="off", options=ParseOptions(dpi=150))`, execute `run_pytesseract_ocr` (`OMP_THREAD_LIMIT=1`), and mask text via `mask_page_text_with_aba_tokens(normalize_page_text(...))`. If `len(boxes) == 0` on a blank or non-text page, commit a `0`-box `ArtifactKind.OCR_RECEIPT` (`ocr_box_count=0`, `ocr_text_masked=""`) so progress advances without stalling `OCR_READY`. Commit each page's append-only `ArtifactKind.OCR_RECEIPT` keyed by `(doc_id=source_id, source_binary_sha256, page_number)` under `<project_id>.lock` as it completes, stopping immediately on exception or cancellation (`retryable=True`) so a later retry skips completed pages. On retroactive `OPEN`-wave fan-out (`allow_auto_open=False`), approve un-OCR'd scanned pages with an `AuditLogRecord` (`action="SCAN_APPROVAL"`, `details={"auto_approve_ocr": True, "wave_id": wave_id, "page_numbers": pages}`) and enqueue one `ocr_local` job per qualifying PDF.

##### 11. `src/opendv/service/workflows/_stage1_catalog.py` (Create)
*   **Type / Scope**: Layer-4 server-paginated harmonized Stage 1 catalog projection.
*   **Proposed Changes**: Implement `list_evidence_catalog()` combining `SOURCE_PROFILE` tables and `DOCUMENT_MAP` documents hydrated via `_ocr_hydration.py`. Compute project-wide unfiltered `CatalogCounts` (`total_tables`, `total_docs`, `needs_ocr_docs`). Filter in order by `kind` (`all`, `table`, `document`), `source_id`, `needs_ocr` (`True` retains only documents with `pages_needing_ocr > 0`; `False` excludes them), and `q` (case-insensitive substring match against `title`, `source_name`, `cluster_id`). Sort deterministically by `(source_name.lower(), 0 if entry_kind == "table" else 1, title.lower(), entry_id)`, enforce `limit` (`1..200`, default `50`) and `offset >= 0`, and populate `PageMeta` via `build_page_meta()` (`_visibility_freshness.py`) with `entry_kind` and `ocr_status` facets.

##### 12. `src/opendv/service/_app_service_ingestion.py` (Create)
*   **Type / Scope**: Layer-4 `OpenDVService` mixin (keeps `app_service.py` under `D16`).
*   **Proposed Changes**: Expose Stage 1 upload enqueue, OCR enqueue (validating Tesseract availability or failing fast with `422 DRIVER_MISSING`), job snapshot listing, SSE subscription, job retry, job cancel/dismiss, and paginated catalog methods on `OpenDVService`.

##### 13. `src/opendv/service/app_service.py` (Modify)
*   **Type / Scope**: Layer-4 service facade.
*   **Proposed Changes**: Inherit `_AppServiceIngestionMixin`, initialize `Stage1JobManager`, inject `stage1_queue` into `DiscoveryService` and `VaultService`, register `SettingsService` callbacks (`on_stage1_concurrency_changed` and `on_auto_approve_ocr_enabled`), forward `include_catalog_comments` in `upload_source()`, add `async def shutdown_stage1_jobs()`, override `close()` (calling `self._stage1_queue.cancel_all()` then `super().close()` on `_ProjectFacadeMixin`), and pass `ParsingService.get_capabilities()` into `run_doctor()`.

##### 14. `src/opendv/service/harness_svc.py` (Modify)
*   **Type / Scope**: Layer-4 diagnostics builder.
*   **Proposed Changes**: Accept optional `parsing_capabilities: ParsingCapabilitiesSnapshot | None = None` in `run_doctor()` and attach it to `DoctorResponse.parsing_capabilities`.

##### 15. `src/opendv/service/settings_svc.py` (Modify)
*   **Type / Scope**: Layer-4 settings mutation service.
*   **Proposed Changes**: Accept optional `on_stage1_concurrency_changed` and `on_auto_approve_ocr_enabled` callbacks; wake `Stage1JobManager` dispatchers when `stage1_max_concurrency` changes; fix `apply_project_settings_update()` to enforce `require_no_active_lease` via `ensure_no_live_leases()` inside `<project_id>.lock`; and when `auto_approve_ocr` transitions `False -> True`, persist the flag (leaving Tesseract-missing hosts un-enqueued without error while API `POST /stage1/ocr` still fails with `422 DRIVER_MISSING`) and invoke `on_auto_approve_ocr_enabled(project_id)` when Tesseract is available to run retroactive `OPEN`-wave OCR (`allow_auto_open=False`).

##### 16. `src/opendv/service/workflows/discovery_svc.py`, `_discovery_sources.py`, `_discovery_source_ops.py`, `src/opendv/service/_glossary_store.py` (Modify)
*   **Type / Scope**: Layer-4 source attachment, upload, mutation locks, and glossary save helper.
*   **Proposed Changes**: Forward `include_catalog_comments: bool = True` and `stage1_queue` through `discovery_svc.py` to `_discovery_sources.py` and `profile_structured_with_proving()`; enforce preflight `ensure_no_live_leases()` on `attach_source`, `upload_source`, `reattach_source`, and `detach_source`; enforce `ensure_no_live_leases()` inside `<project_id>.lock` in `_discovery_source_ops.py` (`commit_source_mutation()`, `reattach_source_op()`, and `detach_source` commit path); reject `detach_source` and `reattach_source` preflight and under lock with `409 PROJECT_JOB_ACTIVE` when `stage1_queue.has_active_ocr_for_source(project_id, source_id)` is true; extract a lock-free helper in `_glossary_store.py` called while `_persist_source_artifacts` holds `<project_id>.lock`.

##### 17. `src/opendv/service/workflows/_source_doc_pages.py` (Modify)
*   **Type / Scope**: Layer-4 document preview and scan approval workflow.
*   **Proposed Changes**: Hydrate `get_document_pages()` via `_ocr_hydration.py` so OCR'd pages return masked OCR text; add additive `skip_unapproved: bool = False` so callers can load readable pages in a 5-page window without blocking existing `422 UNREDACTED_SCAN_BLOCKED` callers; enforce `ensure_no_live_leases()` both preflight and inside `<project_id>.lock` on `approve_scan_pages()`; and add `allow_auto_open: bool = True` so retroactive auto-approve passes `allow_auto_open=False`.

##### 18. `src/opendv/service/workflows/_discovery_wave_ops.py` (Modify)
*   **Type / Scope**: Layer-4 wave and receipt helper.
*   **Proposed Changes**: Update `_receipt_matches_context()` to match on `(receipt.doc_id == source_id, receipt.source_binary_sha256, receipt.page_number)` without dropping receipts when `document_map_rev_id` advances while `source_binary_sha256` matches (preserving `SEALED`-wave pin filtering).

##### 19. `src/opendv/service/workflows/_discovery_ground_ops.py` & `src/opendv/service/_mcp_doc_grounding_tool.py` (Modify)
*   **Type / Scope**: Layer-4 deterministic and Step 4 MCP document grounding orchestrators.
*   **Proposed Changes**: Hydrate `ParsedDocumentIR` via `_ocr_hydration.py` inside `prepare_project_grounding()` and inside `coord_ground_documents()` before caching `ctx.parsed_irs[sid]` and calling `UnstructuredGroundingEngine`.

##### 20. `src/opendv/service/workflows/_discovery_run_ctx.py` (Modify)
*   **Type / Scope**: Layer-4 Stage 2 coordinator context builder.
*   **Proposed Changes**: Preserve `BINARY_ABSENT` precedence whenever `disk_path is None and raw_bytes is None`, and count OCR-hydrated pages from `_ocr_hydration.py` as readable text instead of `EMPTY_TEXT`.

##### 21. `src/opendv/service/workflows/_harness_factory.py`, `_discovery_run.py`, `vault_svc.py`, `_vault_run.py` (Modify)
*   **Type / Scope**: Layer-4 centralized Stage 2 and Stage 3 lease claim gate.
*   **Proposed Changes**: Wrap `acquire_project_job_lease()` (`_harness_factory.py`) in `with project_service.project_lock(project_id):` and pass `pre_claim_guard=lambda: stage1_queue.assert_no_active_jobs(project_id)` for both `DiscoveryService` (`_discovery_run.py`) and `VaultService` (`_vault_run.py`), blocking with `409 PROJECT_JOB_ACTIVE` (`context={"reason": "stage1_queue_active"}`) whenever `QUEUED` or `RUNNING` Stage 1 jobs exist while permitting `FAILED`-only queues.

##### 22. `src/opendv/service/_mcp_scout_tools.py` (Modify)
*   **Type / Scope**: Layer-4 MCP broker scout tools.
*   **Proposed Changes**: Hydrate `scout_read_document_pages()` via `_ocr_hydration.py`, and in `scout_view_page_image()` reuse an already-matched receipt (`ocr_box_count >= 1`) by returning `ImageOcrResult(redacted_png_b64="", ocr_text=rcpt.ocr_text_masked, ocr_box_count=rcpt.ocr_box_count, receipt_id=rcpt.receipt_id, redaction_applied=True)` without re-running Tesseract or writing a duplicate `OcrPageReceipt`.

##### 23. `tests/service/test_stage1_queue_and_ocr.py` (Create)
*   **Type / Scope**: Service-layer unit and integration test suite.
*   **Proposed Changes**: Implement numbered test cases:
    1. Dynamic `stage1_max_concurrency` enforcement and immediate wakeup of queued jobs when `update_settings` raises concurrency (`1 -> 3`) plus `OMP_THREAD_LIMIT=1` propagation.
    2. Cooperative cancellation on `QUEUED` (instant) vs `RUNNING` (halts at next checkpoint) `ocr_local` jobs without corrupting `project.sqlite`.
    3. Deduplication of `(project_id, source_id, source_binary_sha256, "ocr_local")` returning existing active jobs.
    4. Zero-box page (`len(boxes) == 0`) committing a `0`-box receipt, partial failure committing completed pages before aborting, and retry skipping completed pages.
    5. Receipt survival across `DocumentMap` revision advances (`SEALED`-wave pin respected) and full hydration across `get_document_pages(..., skip_unapproved=True)`, `prepare_project_grounding`, `coord_ground_documents` (including verifying `<MASKED_PII>` elsewhere on a hydrated page does not block unrelated candidate quotes), `build_source_and_doc_context` (`BINARY_ABSENT` precedence preserved), `scout_read_document_pages`, and `scout_view_page_image` cache hit (`redacted_png_b64 == ""`).
    6. Retroactive `auto_approve_ocr` (`allow_auto_open=False`, `AUDIT_LOG` written, `METADATA_ONLY_BINARY_ABSENT` skipped, `SEALED`-only project untouched, `settings_modeling_sha256` unchanged).
    7. Bidirectional mutual exclusion: active lease blocks `apply_project_settings_update` and Stage 1 mutations (`409 PROJECT_JOB_ACTIVE`), active `ocr_local` blocks `detach_source`/`reattach_source` for that `source_id`, and `QUEUED`/`RUNNING` Stage 1 jobs block both Stage 2 Discovery and Stage 3 Vault lease acquisition while `FAILED`-only queues proceed.

*   **Phase 2 Verification Checkpoint**:
    *   `uv run pytest tests/architecture/ tests/service/test_stage1_queue_and_ocr.py tests/grounding/ -m "not live_provider" -v`
    *   `uv run mypy src/opendv/service`
    *   `uv run ruff check src/opendv/service tests/service`

---

### Phase 3: Layer 5 FastAPI, Single Project SSE, CLI Parity & Contract Export

##### 24. `src/opendv/api/_security.py` (Modify)
*   **Type / Scope**: Layer-5 ASGI content-type and size middleware.
*   **Proposed Changes**: Extend `_UPLOAD_RE` to permit `multipart/form-data` on `POST /api/v1/projects/{project_id}/stage1/upload` under the existing 250 MB `MAX_REQUEST_BODY_BYTES` per-file cap.

##### 25. `src/opendv/api/_routes_sources.py` (Modify)
*   **Type / Scope**: Layer-5 synchronous source routes.
*   **Proposed Changes**: Offload `upload_source` execution via `asyncio.to_thread`, accept `include_catalog_comments: bool = Form(default=True)` while preserving the synchronous `200 SourceSummary` response, and accept optional `skip_unapproved: bool = Query(default=False)` on `GET /projects/{project_id}/sources/{source_id}/pages`.

##### 26. `src/opendv/api/_routes_ingestion.py` (Create)
*   **Type / Scope**: Layer-5 Stage 1 queue, SSE, and harmonized catalog router.
*   **Proposed Changes**: Mount endpoints under `/api/v1/projects/{project_id}`:
    *   `POST /stage1/upload` (`202 Stage1JobRecord`): accepts multipart `file: UploadFile`, optional `kind: SourceKind | None`, optional `wave_id: str | None`, and `include_catalog_comments: bool = Form(default=True)`. Rejects `> 250 MB` (`413`), active Stage 2/3 lease (`409 PROJECT_JOB_ACTIVE`), and missing upload/form errors (`422`) synchronously; marks worker-stage invalid extension or empty/corrupt files `FAILED` with `retryable=False` and transient I/O errors `FAILED` with `retryable=True`.
    *   `POST /stage1/ocr` (`202 Stage1JobRecord`): validates `Stage1OcrEnqueueReq` (`rationale` non-blank), returns `422 DRIVER_MISSING` when Tesseract is absent, `409 PROJECT_JOB_ACTIVE` when a Stage 2/3 lease is active, and `422 VALIDATION_ERROR` when the source is structured, `METADATA_ONLY_BINARY_ABSENT`, or has zero un-OCR'd scanned pages; otherwise atomically commits `approve_scan_pages` consent and enqueues `ocr_local`.
    *   `GET /stage1/jobs` (`200 Stage1QueueSnapshotResp`): returns in-memory project snapshot.
    *   `GET /stage1/jobs/events` (`200 text/event-stream`): emits `id: <seq>\nevent: <event_type>\ndata: <Stage1JobEvent JSON>\n\n` frames using a `256`-event ring buffer (`snapshot` emitted immediately or on stale `Last-Event-ID`), `15 s` `: keepalive\n\n` comments, and disconnect cleanup.
    *   `POST /stage1/jobs/{job_id}/retry` (`202 Stage1JobRecord`): returns `404` for unknown `job_id`, `409 PROJECT_JOB_ACTIVE` if a project lease is active or job is not `FAILED`, and `422` for browser-owned `upload_ingest` jobs.
    *   `DELETE /stage1/jobs/{job_id}` (`204`): cancels active jobs or dismisses terminal jobs; returns `404` for unknown `job_id`.
    *   `GET /evidence/catalog` (`200 CatalogPageResp`): supports `kind`, `needs_ocr`, `source_id`, `q`, `limit` (`1..200`, default `50`), and `offset >= 0`.

##### 27. `src/opendv/api/server.py` (Modify)
*   **Type / Scope**: Layer-5 FastAPI factory and lifespan hooks.
*   **Proposed Changes**: Include `_routes_ingestion.router` under `/api/v1`, add `Stage1JobEvent` to the `_install_openapi_customizer` schema tuple so SSE payloads generate TypeScript types, and `await svc.shutdown_stage1_jobs()` inside `_lifespan` before synchronous `svc.close()`.

##### 28. `src/opendv/cli/_commands_settings.py`, `_commands_settings_helpers.py`, `commands_model.py`, `_commands_sources.py`, `_client_ingestion.py` (Create), `_client.py`, `export_contracts.py` (Create/Modify)
*   **Type / Scope**: Layer-5 CLI surface, HTTP client mixin (`_client_ingestion.py` keeps `_client.py` under `D16`), and contract exporter.
*   **Proposed Changes**: Add `--stage1-max-concurrency` to `opendv settings set`, tri-state `--auto-approve-ocr/--no-auto-approve-ocr` to `opendv project settings set` (`commands_model.py`, `_commands_settings_helpers.py`), `opendv source catalog --project <id>` (`--kind`, `--needs-ocr/--no-needs-ocr`, `--source`, `--q`, `--limit`, `--offset`), and nested subgroup `opendv source jobs <list|cancel|dismiss|retry> --project <id> [--job-id <id>]` (`_commands_sources.py`), backed by `CliClient` mixin `_client_ingestion.py` and matching `_CLI_HTTP_ROUTES` entries in `export_contracts.py`.

##### 29. `schemas/v2/cli-spec.json`, `schemas/v2/openapi.json`, `docs/16-cli-reference.md`, `web/src/api/types.generated.ts` (Regenerate)
*   **Type / Scope**: Machine-generated cross-surface contracts and TypeScript API types.
*   **Proposed Changes**: Regenerate after Layer 1–5 changes via `uv run python -m opendv.cli.export_contracts`, `uv run python scripts/generate_cli_reference.py`, and `bun run --cwd web codegen`. Do not hand-edit these files.

##### 30. `tests/api/test_stage1_ingestion_api.py` & `tests/cli/test_stage1_cli_parity.py` (Create)
*   **Type / Scope**: FastAPI route, SSE, and unified CLI contract tests.
*   **Proposed Changes**: Implement numbered test cases:
    1. `POST /stage1/upload` (`202`, `include_catalog_comments`, synchronous `413`/`409`/`422`, worker `retryable=False` vs `retryable=True`) and preserved synchronous `POST /sources/upload` (`200 SourceSummary`).
    2. `POST /stage1/ocr` (`202`, `422 DRIVER_MISSING` when Tesseract unavailable, `422` when structured/binary-absent/all-OCR'd) and preserved synchronous `POST /approve-scan` + `GET .../pages?skip_unapproved=true/false`.
    3. `GET /stage1/jobs`, `GET /stage1/jobs/events` SSE (`snapshot`, delta frames, stale `Last-Event-ID` snapshot fallback), `POST .../retry` (`404`/`409`/`422`), and `DELETE` (`204` vs `404`).
    4. `GET /evidence/catalog` deterministic ordering, `limit`/`offset` bounds, project-wide `CatalogCounts`, `needs_ocr` filtering, and `GET /system/doctor` `parsing_capabilities`.
    5. CLI `opendv settings set --stage1-max-concurrency`, `opendv project settings set --auto-approve-ocr/--no-auto-approve-ocr`, `opendv source catalog`, `opendv source jobs <list|cancel|dismiss|retry> --project <id>`, and `opendv --json doctor`.

*   **Phase 3 Verification Checkpoint**:
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `uv run pytest tests/api/test_stage1_ingestion_api.py tests/cli/test_stage1_cli_parity.py tests/sources/ tests/parity/ -m "not live_provider" -v`
    *   `uv run ruff check src tests scripts`
    *   `uv run mypy src`

---

### Phase 4: Modular Web Workbench UI, Frontend Tests & Living Docs (`< 5,000` tokens/module `D16`)

##### 31. `web/src/api/openapi.ts`, `web/src/api/ingestionTypes.ts` (Create), `web/src/api/ingestionClient.ts` (Create), `web/src/api/client.ts` (Create/Modify)
*   **Type / Scope**: Frontend API route table and typed HTTP client split (`D16`).
*   **Proposed Changes**: Register routes for `POST /stage1/upload`, `POST /stage1/ocr`, `GET /stage1/jobs`, `GET /stage1/jobs/events`, `POST /stage1/jobs/{job_id}/retry`, `DELETE /stage1/jobs/{job_id}`, and `GET /evidence/catalog`; add `".txt": "domain_note"` to `UPLOAD_EXT_TO_KIND` for multi-file parity with `document_ir.py`; add `api.getSystemDoctor()`; and export typed client helpers in `ingestionClient.ts` / `ingestionTypes.ts`.

##### 32. `web/src/store/ingestionSlice.ts` (Create), `web/src/store/projectStore.ts`, `web/src/store/selectors.ts` (Create/Modify)
*   **Type / Scope**: Zustand workbench store split (`D16`) and route selector config.
*   **Proposed Changes**: Move SSE stream ownership into `ingestionSlice.ts` via `SseStreamParser` (`web/src/api/sse.ts`) so `stage1Queue` stays live across Stage 1 -> Stage 2 navigation; hold `pendingUploadFiles: Map<string, File>` for in-session upload retries; fetch `api.getSystemDoctor()` during route bootstrap into `parsingCapabilities`; store `stage1Queue` state (`queuedCount`, `runningCount`, `failedCount`, `jobs`) and active project lock state; trigger catalog/page refresh counters on terminal events; and add `"doc"` to `EXEMPT_QUERY_KEYS` in `selectors.ts`.

##### 33. `web/src/components/SourceAttachPanel.tsx` (Modify)
*   **Type / Scope**: Stage 1 upload and path-attach component.
*   **Proposed Changes**: Enable `<input ref={fileInputRef} type="file" multiple>`, reset `fileInputRef.current.value = ""` immediately on submit, upload per-file `POST /stage1/upload` requests with `UPLOAD_WINDOW_SIZE = 2`, register `File` handles in store `pendingUploadFiles`, forward `include_catalog_comments`, and disable controls when Stage 2 or Stage 3 holds an active project lease.

##### 34. `web/src/components/Stage1JobQueuePanel.tsx` (Create)
*   **Type / Scope**: Stage 1 live job queue component.
*   **Proposed Changes**: Render `stage1Queue` state managed by `ingestionSlice.ts`. Display per-job progress bars, workspace-slot wait notices (`"Queued — waiting for workspace worker slot (N/N busy)"`), `ProblemDetails` messages, and `RemediationList`. Render `Retry` (disabled with `"Re-select file to retry"` when an upload `File` is missing after reload or when `retryable === false`), `Cancel`, and `Dismiss` actions.

##### 35. `web/src/components/Stage1SourcesTab.tsx` (Create)
*   **Type / Scope**: Stage 1 `Sources (N)` management tab.
*   **Proposed Changes**: Render searchable `Sources (N)` table showing source name, kind, table/page counts, OCR/queue status, `LOCK-<wave>` badge, and labeled `Inspect`, `Edit`, and `Detach` buttons (disabled when locked in wave or active Stage 2/3 run; `Detach` opens an accessible `<dialog>` confirmation showing owned table count).

##### 36. `web/src/components/Stage1CatalogTab.tsx` (Create)
*   **Type / Scope**: Stage 1 harmonized `Catalog (T tables · D docs)` tab.
*   **Proposed Changes**: Query paginated `GET /evidence/catalog`, render quick filter chips (`All`, `Tables`, `Documents`, `Needs OCR` with project-wide counts), debounce search at `250 ms`, filter by source, and drive row-click selection for both tables and documents.

##### 37. `web/src/components/Stage1PreviewPanel.tsx` (Create)
*   **Type / Scope**: Stage 1 right-hand preview container.
*   **Proposed Changes**: Render strictly from the selected `Catalog` entry (removing competing right-hand `Table Rows / Documents` tabs and the `<select>` dropdown), show labeled parent-source actions in the header (`From: <source> · Inspect · Edit · Detach Source` with accessible `<dialog>` confirmation showing table count), pass `sourceId` into `previewTable`, and embed `Step3bScanView` with an OCR-completion refresh trigger.

##### 38. `web/src/components/Step3bScanView.tsx` (Modify)
*   **Type / Scope**: Document page preview and scan consent component.
*   **Proposed Changes**: Pass `skip_unapproved=true` to load readable pages in a 5-page window around unapproved scanned pages; wire approval submission to `POST /stage1/ocr` when Tesseract is available; reload the page list when an OCR job for the current document finishes; disable local OCR triggers with inline `DRIVER_MISSING` install remediation and [issue #263](https://github.com/nogoo9/open-dv/issues/263) note when Tesseract is unavailable; remove/disable the `allow_unredacted_external_ocr` checkbox referencing issue `#263`; and render OCR-hydrated page text.

##### 39. `web/src/components/SourceRecoveryDialogs.tsx` (Modify)
*   **Type / Scope**: Source inspection and recovery modal component.
*   **Proposed Changes**: Append `&doc=${encodeURIComponent(source.source_id)}` to `?tab=scan` navigation so deep links focus the affected document directly in `SetupDataPage`.

##### 40. `web/src/pages/SetupDataPage.tsx`, `web/src/pages/BusinessConceptsPage.tsx`, `web/src/components/SettingsProviderTab.tsx` (Modify)
*   **Type / Scope**: Stage 1 shell, Stage 2 readiness gate, and Workspace Settings panel.
*   **Proposed Changes**: Compose `Stage1JobQueuePanel`, `Stage1SourcesTab`, `Stage1CatalogTab`, and `Stage1PreviewPanel` in `SetupDataPage.tsx`; remove the wrapping source chip strip and redundant preview tabs/dropdown; add a single Stage 2/3 active-run lock banner disabling conflicting Stage 1 mutations; add the `Auto-approve OCR` project toggle (disabled when Tesseract is unavailable, and skipping confirmation when `0` `OPEN`-wave scanned pages need approval); read `?tab=scan` and `?doc=` query parameters; gate Stage 2 launch in `BusinessConceptsPage.tsx` (block on `QUEUED`/`RUNNING` jobs or show a non-blocking warning banner with `Retry` and `Dismiss` actions plus Stage 1 link on `FAILED`-only jobs); and add a numeric `1..8` `stage1_max_concurrency` input in `SettingsProviderTab.tsx` persisted via `PUT /api/v1/settings`.

##### 41. `web/tests/stage1_queue_and_catalog.test.ts` (Create)
*   **Type / Scope**: Bun + happy-dom frontend UI test suite.
*   **Proposed Changes**: Implement numbered test cases:
    1. Multi-file selection clears `<input type="file">` immediately, caps in-flight uploads at `UPLOAD_WINDOW_SIZE = 2`, and supports `.txt` kind detection.
    2. Store-owned `SseStreamParser` stays live across Stage 1 -> Stage 2 navigation, updates progress, supports in-session `Retry` from `pendingUploadFiles`, and disables `Retry` with `"Re-select file to retry"` after simulated reload (`retryable=false` also disabled).
    3. Unavailable `parsing_capabilities` disables OCR triggers and `Auto-approve OCR` with `DRIVER_MISSING` remediation and removes/disables `allow_unredacted_external_ocr`; available Tesseract triggers OCR and refreshes `Step3bScanView` on completion; `0`-page `Auto-approve OCR` toggle skips confirmation.
    4. Active lease renders a single lock banner disabling mutations; `BusinessConceptsPage` blocks Stage 2 on `QUEUED`/`RUNNING` vs warns on `FAILED`-only with `Retry` and `Dismiss`.
    5. `Sources (N)` accessible `<dialog>` Detach confirmation, `Catalog (T tables · D docs)` `Needs OCR` chip + `250 ms` debounced search, labeled parent-source header actions with `sourceId` in `previewTable`, and `?tab=scan&doc=<id>` deep-link activation without dirty-navigation block.

##### 42. `docs/designs/SITEMAP.md`, `docs/designs/app-e2e-experience-redesign.md`, `docs/components/project/user-guide.md`, `docs/components/parsing/user-guide.md` (Modify)
*   **Type / Scope**: Project design index and `REQ-DOC-01` living documentation.
*   **Proposed Changes**: Update the `docs/designs/SITEMAP.md` status badge for this spec from `Proposed` to `Implemented` upon code completion, align `docs/designs/app-e2e-experience-redesign.md` Stage 1 queue/catalog wire summaries, and document `stage1_max_concurrency`, `auto_approve_ocr`, Stage 1 job queue controls, and the harmonized `Sources` + `Catalog` view across the user guides.

### Verification Plan

Run all read-only verification gates from the `open-dv/` worktree root after Phase 4:

*   **Contract, Generated Types & Error-Code Parity:**
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `git diff --exit-code web/src/api/types.generated.ts`
    *   `uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast`
*   **Architecture, `D16` Token Budget (`< 5,000` tokens/module) & Doc Sync:**
    *   `uv run pytest tests/architecture/ tests/docs/ -v`
*   **Python Unit, Service, Sources, API, CLI & Parity Suites:**
    *   `uv run pytest tests/models/ tests/grounding/ tests/parsing/ tests/project/ tests/service/ tests/sources/ tests/api/ tests/cli/ tests/parity/ -m "not live_provider" -v`
*   **Static Analysis, Strict Typing & Security Scan:**
    *   `uv run ruff check src tests scripts`
    *   `uv run mypy src`
    *   `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/`
*   **Web Workbench Typecheck, Lint, Build & Tests:**
    *   `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test`

### Browser-Based UAT Sign-Off (Isolated Worktree Server)

Before closing Phase 4 as signed off, run live browser verification against an isolated worktree server instance without affecting the default `:8420` server or user state:

1.  **Isolated Worktree Server (`127.0.0.1:8421`):**
    *   After `bun run --cwd web build`, launch `uv run opendv serve --host 127.0.0.1 --port 8421` from `<worktree>/.dev/uat_workspace` (isolating `.opendv/` project stores), with `LOCALAPPDATA=<worktree>/.dev/uat_state` on Windows (`XDG_STATE_HOME` on POSIX) to isolate workspace `settings.json`, and `OPENDV_STATIC_DIR=<worktree>/src/opendv/api/static` to serve the worktree SPA bundle.
    *   Leave any pre-existing `:8420` server untouched and keep `:8421` alive after UAT sign-off for inspection.
2.  **Prerequisites & Staged UAT Fixtures:**
    *   Install `[ocr]` (`uv sync --frozen --extra ocr`) and system `tesseract` on `PATH` so local OCR executes live in the browser (`ParsingService.get_capabilities()` reports `pytesseract_available=True` and a valid `tesseract_binary`).
    *   Stage `accounts.csv`, `trades.csv`, `fed_g19_consumer_credit.pdf`, a generated 3-page mixed scanned PDF (`uat_mixed_scan.pdf`: page 1 text plus pages 2–3 raster-only), and an unsupported `corrupt_invalid.xyz` file in the browser upload sandbox.
3.  **Browser UAT Matrix (`UAT-1`–`UAT-8`):**
    *   **`UAT-1` (Workspace Settings & Doctor Capabilities):** Set `stage1_max_concurrency` (`1..8`), verify persistence across page reload (`PUT /api/v1/settings`), and confirm `GET /api/v1/system/doctor` exposes `parsing_capabilities`.
    *   **`UAT-2` (Multi-File Upload & Partial Failure — CUJ 1):** Upload 4+ mixed files together (`UPLOAD_WINDOW_SIZE = 2`); confirm `<input type="file">` clears immediately on submit, SSE queue progress updates live without reload, valid files commit to `Sources` and `Catalog`, and the invalid file renders `FAILED` with `ProblemDetails`, `RemediationList`, post-reload disabled `"Re-select file to retry"`, and `Dismiss`.
    *   **`UAT-3` (Harmonized `Sources (N)` & `Catalog` — CUJ 5):** Confirm the wrapping source chip strip and old document `<select>` dropdown are removed; verify `Sources (N)` counts and labeled `Inspect`, `Edit`, and `Detach` actions with accessible `<dialog>` confirmation; verify `Catalog` filter chips (`All`, `Tables`, `Documents`, `Needs OCR`), `250 ms` debounced search, direct row-click previews forwarding `sourceId`, and labeled parent-source header actions (`From: <source> · Inspect · Edit · Detach Source`).
    *   **`UAT-4` (Scanned PDF Preview & Live Local OCR — CUJ 2 & CUJ 3):** Upload `uat_mixed_scan.pdf`; confirm `Needs OCR` increments, readable text renders in `Step3bScanView` without 5-page window truncation, and `allow_unredacted_external_ocr` is removed or disabled with an [issue #263](https://github.com/nogoo9/open-dv/issues/263) note. Execute manual OCR approval and retroactive `OPEN`-wave `Auto-approve OCR` live against local Tesseract, confirming SSE progress, immediate OCR text hydration in `Step3bScanView`, and `Needs OCR` dropping to `0` (while `DRIVER_MISSING` disabled state is verified by automated tests or a Tesseract-absent run).
    *   **`UAT-5` (Deep-Link `?tab=scan&doc=<id>`):** Trigger the scan recovery link from `SourceRecoveryDialogs` and confirm the URL navigates to `?tab=scan&doc=<source_id>`, focuses the target document in `SetupDataPage`, and raises no false dirty-navigation prompt (`EXEMPT_QUERY_KEYS` includes `"doc"`).
    *   **`UAT-6` (Stage 1 <-> Stage 2 Queue Coordination — CUJ 4):** Confirm Stage 2 (`BusinessConceptsPage`) shows a non-blocking warning banner with `Retry` and `Dismiss` actions when only a `FAILED` Stage 1 job remains, blocks launch when a `QUEUED` or `RUNNING` job exists, and Stage 1 disables mutations under a single lock banner while a project lease is active.
    *   **`UAT-7` (Console & Network Cleanliness):** Verify zero uncaught browser exceptions, zero React console errors, and zero unexpected HTTP `5xx` responses throughout UAT.
    *   **`UAT-8` (Visual Evidence Sign-Off):** Capture screenshots of the Stage 1 queue panel, harmonized `Sources` / `Catalog` tabs, OCR-hydrated `Step3bScanView`, and Stage 2 banner, and archive them in `walkthrough.md`.
4.  **Tiered Execution & Defect Triage Loop:** Run Phases 1–4 implementation and `UAT-1`–`UAT-8` execution on the fast execution tier (`Hydrogen`). On any automated gate failure or UAT defect, capture a failure bundle (screenshot, DOM snapshot, console and network trace, and `:8421` server logs), escalate to the analysis and fix tier (`Argon` or `Carbon`) for root-cause patching, rebuild `web/`, restart `:8421`, and re-run the failing scenario plus a regression pass before sign-off.

--------------------------------------------------------------------------------

*Drafted with EGM*
