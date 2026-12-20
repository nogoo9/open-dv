# Open-DV V2 CLI Reference

> Generated from `schemas/v2/cli-spec.json` (`cli_version: 2.4.0`).

## Global Options

| Flag | Type | Default | Description |
| --- | --- | --- | --- |
| `--api-url` | `string` | — | Route commands to a running `:8420` server instead of in-process mode. |
| `--json` | `boolean` | `False` | Emit structured `CliEnvelope` JSON payloads. |
| `--env-first` | `boolean` | `False` | Prefer process environment variables ahead of keyring/headless secrets. |

## Commands

### `opendv agents inspect`

Show full agent prompt metadata and workspace trust state.

- **HTTP Route:** `GET /api/v1/agents/{agent_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--agent-id` | `argument:string` | yes | — | Agent identifier to inspect. |

### `opendv agents list`

List built-in and workspace agent packs.

- **HTTP Route:** `GET /api/v1/agents`

### `opendv constraints analyze`

Analyze pre-seal Vault lock-in constraints in stateless --ir or managed --project mode.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/constraints`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--ir` | `path` | no | — | Path to standalone CertifiedVaultIR JSON (stateless mode). |
| `--project` | `string` | no | — | Managed project identifier. |
| `--profile` | `path` | no | — | Optional SourceProfile JSON path (--ir mode). |
| `--ontology` | `path` | no | — | Optional GraphAOntology JSON path (--ir mode). |
| `--locks` | `path` | no | — | Optional EvolutionLockSpec JSON path (--ir mode). |
| `--wave` | `string` | no | — | Target wave identifier (--project mode). |
| `--kind` | `string` | no | — | Filter by kind: RISK or COMMITMENT. |
| `--domain` | `string` | no | — | Filter by constraint domain. |
| `--severity` | `string` | no | — | Filter by severity: BLOCKER, HIGH, MEDIUM, LOW, INFO. |
| `--entity` | `string` | no | — | Filter by target entity name. |
| `--q` | `string` | no | — | Search query over rule ID, entity, title, or summary. |
| `--include-commitments` | `boolean` | no | `True` | Include neutral COMMITMENT inventory items. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |

### `opendv constraints spec`

Emit static CON-* constraint rule catalog, domains, and EVO-01..08 guarantees.

- **Execution:** Local / In-process

### `opendv doctor`

Run Layer-4 diagnostic checks across service health, agent harnesses, and MCP servers.

- **HTTP Route:** `GET /api/v1/system/doctor`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--check-agents` | `boolean` | no | `False` | Probe CLI harness binaries, packs, and secrets. |
| `--check-mcp` | `boolean` | no | `False` | Inspect registered external MCP endpoints and secrets. |
| `--probe` | `boolean` | no | `False` | Run live Tier-2 authentication probe on active harness_provider. |

### `opendv mcp list`

List registered external MCP servers.

- **HTTP Route:** `GET /api/v1/mcp/servers`

### `opendv mcp register`

Register or update a bounded external MCP server.

- **HTTP Route:** `POST /api/v1/mcp/servers`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--id` | `string` | yes | — | Unique server identifier. |
| `--transport` | `string` | yes | — | stdio or streamable_http. |
| `--command` | `string` | no | — | JSON argv list for stdio transport. |
| `--url` | `string` | no | — | HTTPS URL for streamable_http transport. |
| `--secret-ref` | `string` | no | — | Secret key referenced by connector or MCP server. |
| `--allow-scout-calls` | `boolean` | no | `False` |  |
| `--allow-document-pages` | `boolean` | no | `False` |  |

### `opendv mcp remove`

Unregister an external MCP server.

- **HTTP Route:** `DELETE /api/v1/mcp/servers/{server_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--id` | `string` | yes | — | Server identifier to delete. |

### `opendv mcp serve`

Serve the Open-DV lifecycle, state, parsing, and/or analysis MCP server over stdio.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--transport` | `string` | no | `stdio` | MCP transport (stdio). |
| `--profile` | `choice` | no | `project` | Tool profile: project, state, parsing, analysis, or all. |
| `--capability` | `choice` | no | `read_only` | Capability tier: read_only, agent_stage, or steward_full. |
| `--project` | `string` | no | — | Project identifier (required for project and all, optional for state). |
| `--allow-root` | `string` | no | — | Repeatable allowed root directory for parsing or analysis MCP tools. |
| `--allow-unredacted` | `boolean` | no | — | Allow unredacted parse_extract or parse_render_page calls. |
| `--max-inline-bytes` | `integer` | no | — | Maximum inline MCP response bytes before spillover (>= 1). |
| `--spill-dir` | `path` | no | — | Directory for oversized MCP parsing payload spillover. |

### `opendv model profile`

Statelessly profile sources, compute PK containment, and survey modeling hints.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--source` | `string` | no | — | Repeatable <kind>:<uri> source specification. |
| `--sources-file` | `path` | no | — | Path to JSON or YAML source manifest. |
| `--sample-rows` | `integer` | no | `200` | Max proving rows sampled per table (1..5000). |
| `--no-real-row-proving` | `boolean` | no | `False` | Disable real-row proving capture. |
| `--max-questions` | `integer` | no | `5` | Max clarification survey questions (0 returns all remaining). |
| `--questions-offset` | `integer` | no | `0` | Zero-based pagination offset for questions. |
| `--sidecar` | `string` | no | — | Repeatable CSV/XLSX/Markdown data-dictionary sidecar path. |
| `--include-catalog-comments` | `boolean` | no | `True` | Extract table/column comments from catalog or DDL metadata. |
| `--out` | `path` | no | — | Write ProfileBundle JSON to file. |

### `opendv model run`

Mode-2 stateless managed CEGAR modeling run (with optional --guide and --profile).

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--input` | `path` | yes | — | Path to DVModelingRequest JSON. |
| `--profile` | `path` | no | — | Optional ProfileBundle JSON from `opendv model profile`. |
| `--guide` | `path` | no | — | Optional workspace dv2-modeling-guide.md path. |
| `--dry-run` | `boolean` | no | `False` | Validate request, guide trust, and PII only. |
| `--out` | `path` | no | — | Write modeling result JSON to file. |

### `opendv model spec`

Emit annotated DV2.0 schemas, constraints, modeling guide, skill/topic, and preferences.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--part` | `string` | no | `all` | all, schema, guide, preferences, or skill. |
| `--topic` | `string` | no | — | Focused rule ID (e.g. DV-DYN-004), scenario (a-h), or reference name. |

### `opendv model verify`

Mode-1 zero-LLM deterministic verification (L1 + V1-V6 + tiered V6b).

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--input` | `path` | yes | — | Path to modeling request JSON. |
| `--draft-ir` | `path` | yes | — | Path to DraftVaultIR JSON. |
| `--profile` | `path` | no | — | Optional ProfileBundle JSON from `opendv model profile`. |
| `--dry-run` | `boolean` | no | `False` | Validate schemas and PII tokenization without proving. |
| `--out` | `path` | no | — | Write verification result JSON to file. |

### `opendv ontology accountability`

Inspect Stage 2 source-column mapping and exclusion accountability.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/ontology/accountability`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--table-id` | `string` | no | — | Filter by source table_id. |
| `--status` | `string` | no | — | Filter by accountability state. |
| `--search` | `string` | no | — | Search table, column, source, or state. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |
| `--max-inline-bytes` | `integer` | no | `262144` | Max inline JSON payload bytes. |

### `opendv ontology answer`

Submit clarification answers for a Step 4 HOLD_CHECKPOINTED run.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/ontology/runs/{rid}/answers`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | yes | — | Run identifier. |
| `--answers-json` | `string` | yes | — | Clarification answers JSON string or file path. |
| `--wait` | `boolean` | no | `False` | Poll until run finishes or pauses. |

### `opendv ontology commit`

Commit validated Graph A YAML revision with optimistic concurrency guard.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/ontology/commit`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--yaml` | `string` | yes | — | Path to Graph A YAML file. |
| `--base-revision` | `string` | yes | — |  |
| `--rationale` | `string` | yes | — |  |
| `--waive-quarantine` | `boolean` | no | `False` |  |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--confirm-suggested-exclusions` | `boolean` | no | `False` | Confirm all suggested system column exclusions before committing. |
| `--exclude-column` | `string` | no | — | Exclude column: <table_id>.<col_name>=<rationale> (>=15 chars). |

### `opendv ontology concepts list`

List paginated Graph A concepts or Extracted Evidence inbox.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/ontology/concepts`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--layer` | `string` | no | `committed` | committed, staged, or all. |
| `--q` | `string` | no | — | Search query. |
| `--cluster` | `string` | no | — | Filter by domain cluster. |
| `--source-origin` | `string` | no | — | structured, unstructured, or mixed. |
| `--grounding` | `string` | no | — | fibo, glossary, inferred, or mixed. |
| `--tier` | `string` | no | — | Filter by confidence tier. |
| `--locked` | `boolean` | no | — | Filter by evolution lock state. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |

### `opendv ontology concepts show`

Inspect a single ontology concept detail, citations, bindings, and scoped YAML.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/ontology/concepts/{concept_uri}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--concept-uri` | `argument:string` | yes | — | Target concept URI. |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv ontology construct`

Start Step 4 ontology construction discovery run.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/ontology/construct`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--discovery-mode` | `string` | no | — | incremental_new, incremental_reverify, or full_rebuild. |
| `--hint` | `string` | no | — | Optional steering hint. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--steward-control` | `string` | no | `structural` | Steward control level: structural, all, or off. |
| `--wait` | `boolean` | no | `False` | Poll until run finishes or pauses. |

### `opendv ontology control`

Send pause, hint, or raise-budget control signal to a running or paused Step 4 run.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/ontology/runs/{rid}/controls`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | yes | — | Run identifier. |
| `--action` | `string` | yes | — | Control action name. |
| `--hint` | `string` | no | — | Optional steering hint. |
| `--extra-turns` | `integer` | no | — |  |
| `--extra-tokens` | `integer` | no | — |  |
| `--extra-timeout` | `integer` | no | — |  |

### `opendv ontology docs read`

Read bounded PII-safe blocks from a document section with Gate V4 citations.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--section` | `string` | yes | — | Section key returned by `opendv ontology docs sections`. |
| `--doc` | `path` | no | — | Local document path (.pdf, .docx, .md, .txt). |
| `--ir` | `path` | no | — | Cached ParsedDocumentIR JSON from `opendv parse extract`. |
| `--approved-scan-pages` | `string` | no | — | Approved scanned pages ('<p1,p2>' or '<doc>:<p1,p2>'). |
| `--limit` | `integer` | no | `16` | Maximum number of section blocks to return. |
| `--cursor` | `string` | no | — | Zero-based offset cursor string (e.g., '0', '16'). |

### `opendv ontology docs search`

Search sanitized document blocks locally with Gate V4 span provenance.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--query` | `string` | yes | — | Plain-English search query across document blocks. |
| `--doc` | `path` | no | — | Local document path (.pdf, .docx, .md, .txt). |
| `--ir` | `path` | no | — | Cached ParsedDocumentIR JSON from `opendv parse extract`. |
| `--approved-scan-pages` | `string` | no | — | Approved scanned pages ('<p1,p2>' or '<doc>:<p1,p2>'). |
| `--limit` | `integer` | no | `8` | Maximum number of matching blocks to return. |
| `--cursor` | `string` | no | — | Zero-based offset cursor string (e.g., '0', '8'). |

### `opendv ontology docs sections`

List PII-safe document sections from a local file or ParsedDocumentIR JSON.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--doc` | `path` | no | — | Local document path (.pdf, .docx, .md, .txt). |
| `--ir` | `path` | no | — | Cached ParsedDocumentIR JSON from `opendv parse extract`. |
| `--approved-scan-pages` | `string` | no | — | Approved scanned pages ('<p1,p2>' or '<doc>:<p1,p2>'). |
| `--limit` | `integer` | no | `25` | Maximum number of sections to return. |
| `--cursor` | `string` | no | — | Zero-based offset cursor string (e.g., '0', '25'). |

### `opendv ontology export`

Export active Graph A ontology (optionally including staged candidates).

- **HTTP Route:** `GET /api/v1/projects/{project_id}/ontology/export`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--format` | `string` | no | `yaml` | yaml, json, or ttl. |
| `--include-staged` | `boolean` | no | `False` |  |

### `opendv ontology fibo-qa`

Query bundled FIBO Pack v2 classes using deterministic LexicalIndex.

- **HTTP Route:** `POST /api/v1/ontology/fibo-qa`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--query` | `string` | yes | — | Natural-language or concept query. |
| `--project` | `string` | no | — | Optional project context. |
| `--namespace` | `string` | no | — |  |
| `--top-k` | `integer` | no | `10` |  |

### `opendv ontology fibo-sync`

Install/verify a FIBO Pack v2 file locally and audit/repin project drift.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--pack-file` | `string` | no | — | Path to Pack v2 JSON file to verify and install. |
| `--tag` | `string` | no | — | Optional pack tag label for install or --check-project. |
| `--check-project` | `string` | no | — | Audit committed FIBO mappings in project_id. |
| `--apply-repin` | `boolean` | no | `False` | Apply non-breaking replacement repins (requires --check-project). |

### `opendv ontology glossary`

Stateless glossary packet/validation/approval (Mode 1) or managed steward gate (Mode 2).

- **HTTP Route:** `POST /api/v1/projects/{project_id}/ontology/glossary/bootstrap`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--action` | `string` | yes | — | Mode 1: emit-packet|validate|approve. Mode 2 (--project): show|bootstrap|approve|reject|confirm. |
| `--project` | `string` | no | — | Optional project ID for managed Mode-2 lifecycle. |
| `--mode` | `string` | no | `cold_start` | Bootstrap mode: cold_start or additive_patch. |
| `--profile` | `path` | no | — | Path to ProfileBundle JSON (Mode 1). |
| `--existing-glossary` | `path` | no | — | Existing glossary YAML for Wave-2 packet emit. |
| `--draft-in` | `path` | no | — | Path to draft glossary YAML or GlossaryDraftBundle JSON. |
| `--expected-sha256` | `string` | no | — | Expected draft/patch/glossary SHA-256. |
| `--feedback` | `string` | no | — | Steward rejection feedback (Mode 2 --action reject). |
| `--approved-by` | `string` | no | `steward` | Steward actor identifier. |
| `--approve-patch` | `boolean` | no | `False` | Approve staged Wave-2 GlossaryPatchProposal. |
| `--out` | `path` | no | — | Output file path (JSON or canonical YAML on Mode-1 approve). |
| `--wait` | `boolean` | no | `False` | Poll resumed Step-4 Phase-B run until terminal/hold. |

### `opendv ontology ground`

Ground table columns or unstructured documents against FIBO Pack v2 or a YAML glossary.

- **HTTP Route:** `POST /api/v1/ontology/ground`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | no | — | Project identifier (mutually exclusive with --input and --profile). |
| `--input` | `string` | no | — | Path to GroundingRequest JSON (mutually exclusive with --project/--profile). |
| `--profile` | `path` | no | — | Path to ProfileBundle JSON (Mode-1 stateless; exclusive of --project/--input). |
| `--knowledge-source` | `string` | no | — | Knowledge source: auto, fibo, or glossary (inferred as glossary when --glossary is set). |
| `--fibo-pack` | `string` | no | — | Path to custom FIBO Pack v2 JSON file. |
| `--glossary` | `string` | no | — | Path to pinned YAML glossary file. |
| `--mode` | `string` | no | — | Execution mode: agentic or deterministic_only. |
| `--skip-reason` | `string` | no | — | Required rationale when --mode deterministic_only. |
| `--doc` | `string` | no | — | Repeatable local document path (.pdf, .docx, .md, .txt) for document grounding. |
| `--approved-scan-pages` | `string` | no | — | Repeatable approved scanned pages '<doc_id_or_filename>:<p1,p2>'. |
| `--emit-rerank-packets` | `path` | no | — | Emit packed MultiTableRerankBatch JSON and exit without LLM calls. |
| `--rerank-results` | `path` | no | — | Finalize Mode-1 grounding from RerankResultBundle JSON. |
| `--query-terms` | `string` | no | — | Repeatable Mode-1 search terms appended to document retrieval anchors. |
| `--out` | `path` | no | — | Write GroundingResponse JSON to file. |

### `opendv ontology project`

Statelessly project GroundingResponse / EnrichmentDeltaBatch to GraphAOntology YAML.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--profile` | `path` | yes | — | Path to ProfileBundle JSON from `opendv model profile`. |
| `--grounding` | `path` | no | — | Optional path to GroundingResponse JSON file. |
| `--existing-ontology` | `path` | no | — | Optional existing GraphAOntology YAML file. |
| `--glossary` | `path` | no | — | Optional pinned glossary YAML file. |
| `--fibo-pack` | `path` | no | — | Optional custom FIBO Pack v2 JSON file. |
| `--doc` | `string` | no | — | Repeatable local document path (.pdf, .docx, .md, .txt) for citation checks. |
| `--approved-scan-pages` | `string` | no | — | Repeatable approved scanned pages '<doc_id_or_filename>:<p1,p2>'. |
| `--enrichment-deltas` | `path` | no | — | Path to EnrichmentDeltaBatch JSON file. |
| `--steward-control` | `string` | no | `structural` | Steward control level: structural, all, or off. |
| `--ontology-waivers` | `path` | no | — | YAML/JSON OntologyWaiverSpec mapping ({waivers: [...]}). |
| `--out` | `path` | no | — | Write projected GraphAOntology YAML to file. |

### `opendv ontology spec`

Emit Layer-1 glossary, work-packet, description, containment, and enrichment schemas.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--part` | `string` | no | `all` | Spec subset: all, glossary, packets, descriptions, containment, or enrichment. |

### `opendv ontology validate`

Dry-run ontology YAML validation against invariants and vault evolution locks.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/ontology/validate`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--yaml` | `string` | yes | — | Path to Graph A YAML file. |
| `--base-revision` | `string` | no | — |  |

### `opendv parse export`

Project ParsedDocumentIR into document_map, markdown, or streaming chunks JSONL.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--ir-path` | `argument:path` | yes | — | Path to ParsedDocumentIR JSON file. |
| `--target` | `choice` | yes | — | Target projection: document_map, markdown, or chunks. |
| `--format` | `choice` | no | `json` | Output format: json or jsonl. |
| `--redact` | `boolean` | no | `False` | Apply MODEL_EGRESS PII masking during projection. |
| `--out` | `path` | no | — | Write projected output atomically to file. |

### `opendv parse extract`

Parse a local document into canonical ParsedDocumentIR.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--path` | `argument:string` | yes | — | Local file path or file URI to parse. |
| `--pages` | `string` | no | — | 1-based page range specification (e.g. 1-5,8). |
| `--redact` | `boolean` | no | `False` | Apply MODEL_EGRESS PII masking to extracted IR. |
| `--ocr` | `boolean` | no | `False` | Enable optional OCR extraction on scanned pages. |
| `--out` | `path` | no | — | Write ParsedDocumentIR JSON atomically to file. |
| `--allow-root` | `string` | no | — | Repeatable allowed workspace root directory. |
| `--max-pages` | `integer` | no | `1000` | Maximum extracted pages allowed. |
| `--timeout-ms` | `integer` | no | `30000` | Parser timeout in milliseconds. |

### `opendv parse inspect`

Inspect document page count and digital-vs-scanned classification.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--path` | `argument:string` | yes | — | Local file path or file URI to inspect. |
| `--allow-root` | `string` | no | — | Repeatable allowed workspace root directory. |
| `--max-pages` | `integer` | no | `1000` | Maximum page budget hint. |
| `--timeout-ms` | `integer` | no | `30000` | Parser timeout in milliseconds. |

### `opendv parse render-page`

Render a document page PNG with scan gating and optional PII blackout.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--path` | `argument:string` | yes | — | Local document path or file URI to render. |
| `--page` | `integer` | yes | — | 1-based physical page number to render. |
| `--dpi` | `integer` | no | `150` | Render resolution in DPI (max 300). |
| `--redact` | `boolean` | no | `False` | Apply MODEL_EGRESS PII blackout rectangles. |
| `--ocr` | `boolean` | no | `False` | Enable optional OCR on scanned pages. |
| `--approve-scan` | `boolean` | no | `False` | Allow unredacted scanned page viewing. |
| `--out` | `path` | no | — | Write rendered PNG atomically to file. |
| `--allow-root` | `string` | no | — | Repeatable allowed workspace root directory. |
| `--timeout-ms` | `integer` | no | `30000` | Parser timeout in milliseconds. |

### `opendv parse spec`

Emit machine-readable IR schemas, formats, projectors, and Tier-1 capabilities.

- **Execution:** Local / In-process

### `opendv parse validate`

Validate ParsedDocumentIR canonical hashes, span bounds, and outline structure.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--ir-path` | `argument:path` | yes | — | Path to ParsedDocumentIR JSON file. |
| `--out` | `path` | no | — | Write ValidationDiagnostic list JSON to file. |

### `opendv project delete`

Delete a project cleanly (or quarantine corrupt state with --allow-corrupt).

- **HTTP Route:** `DELETE /api/v1/projects/{project_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--allow-corrupt` | `boolean` | no | `False` | Quarantine project folder directly if project.sqlite is corrupt or missing. |

### `opendv project export`

Export a project bundle (`core_project_state` by default).

- **HTTP Route:** `GET /api/v1/projects/{project_id}/bundle`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--out` | `path` | yes | — | Output `.opendv.zip` bundle path. |
| `--full-demo` | `boolean` | no | `False` | Include raw sources in export bundle. |

### `opendv project import`

Import a signed `.opendv.zip` project bundle.

- **HTTP Route:** `POST /api/v1/projects/import`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--bundle-zip` | `argument:path` | yes | — | Path to `.opendv.zip` archive. |
| `--conflict` | `string` | no | `fail` | fail, rename, or replace. |
| `--trust-workspace` | `boolean` | no | `False` | Opt-in to trust embedded workspace agents. |

### `opendv project init`

Initialize a new Open-DV project.

- **HTTP Route:** `POST /api/v1/projects`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--namespace` | `string` | yes | — | Domain namespace URI/slug. |
| `--starter-pack` | `string` | no | — |  |
| `--workspace-seed` | `string` | no | — |  |
| `--baseline` | `string` | no | — | Baseline ontology file. |
| `--baseline-format` | `string` | no | `yaml` |  |
| `--domain-mode` | `choice` | no | `fibo` | Project domain grounding mode: fibo, glossary, or arbitrary. |

### `opendv project lease list`

List active runtime leases for a project.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/leases`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv project lease release`

Force-release a runtime lease and record an audit entry when healthy.

- **HTTP Route:** `DELETE /api/v1/projects/{project_id}/leases/{lease_key}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--lease-key` | `string` | yes | — | Lease key to force-release. |
| `--reason` | `string` | no | `` | Audit reason for force-release. |

### `opendv project list`

List all projects in the workspace.

- **HTTP Route:** `GET /api/v1/projects`

### `opendv project mount add`

Mount a PublishedDomainContract JSON or .opendv.zip into project.sqlite.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/mounts/add`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--role` | `choice` | no | `EXTERNAL_READ_ONLY` | EXTERNAL_READ_ONLY or HUB_FEEDER. |
| `--contract-file` | `path` | no | — | Path to a PublishedDomainContract JSON file. |
| `--from-bundle` | `path` | no | — | Path to an exported .opendv.zip bundle. |
| `--entity` | `string` | no | — | Optional mounted entity name filter. |
| `--wave` | `string` | no | — | Target wave identifier. |

### `opendv project mount diff`

Diff mounted contracts against a contract file, bundle, registry, or snapshot.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/mounts/diff`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--entity` | `string` | no | — | Optional mounted entity name filter. |
| `--contract-file` | `path` | no | — | Path to a PublishedDomainContract JSON file. |
| `--from-bundle` | `path` | no | — | Path to an exported .opendv.zip bundle. |
| `--registry-path` | `path` | no | — | Optional conformance registry directory. |
| `--wave` | `string` | no | — | Target wave identifier. |

### `opendv project mount list`

List mounted upstream contracts enriched with UPSTREAM_WAVE_AVAILABLE advisories.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/mounts`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--registry-path` | `path` | no | — | Optional conformance registry directory. |

### `opendv project mount upgrade`

Upgrade pinned mounted contracts while enforcing epoch monotonicity.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/mounts/upgrade`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--entity` | `string` | no | — | Optional mounted entity name filter. |
| `--contract-file` | `path` | no | — | Path to a PublishedDomainContract JSON file. |
| `--from-bundle` | `path` | no | — | Path to an exported .opendv.zip bundle. |
| `--registry-path` | `path` | no | — | Optional conformance registry directory. |
| `--wave` | `string` | no | — | Target wave identifier. |

### `opendv project runs`

List Step 4 / Step 6 runs recorded for a project.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--step` | `string` | no | — | Optional workflow step filter: step4 or step6. |

### `opendv project settings set`

Atomically patch per-project execution, modeling, hints, proving, or glossary settings.

- **HTTP Route:** `PATCH /api/v1/projects/{project_id}/settings`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--harness-provider` | `choice` | no | — | Default agent harness provider. |
| `--cegar-policy` | `choice` | no | — | Default CEGAR verification policy. |
| `--v7-critic-tier` | `choice` | no | — | Default V7 semantic critic tier. |
| `--dbt-sql-dialect` | `choice` | no | — | Default dbt SQL dialect. |
| `--secret-precedence` | `choice` | no | — | Secret resolution order. |
| `--max-turns` | `integer` | no | — | Max agent turns per run (1..500). |
| `--max-tokens` | `integer` | no | — | Max token budget per run (>= 1). |
| `--timeout-seconds` | `integer` | no | — | Per-turn timeout in seconds (1..7200). |
| `--discovery-mode` | `choice` | no | — | Default Step 4 ontology discovery mode. |
| `--domain-mode` | `choice` | no | — | Domain grounding mode: fibo, glossary, or arbitrary. |
| `--model-override` | `string` | no | — | Set TARGET=MODEL override (repeatable). |
| `--clear-model-override` | `string` | no | — | Clear TARGET model override (repeatable). |
| `--glossary` | `path` | no | — | Path to YAML glossary file to persist on the project. |
| `--glossary-label` | `string` | no | — | Optional display label for --glossary. |
| `--clear` | `choice` | no | — | Clear nullable project fields (repeatable). |
| `--pref` | `string` | no | — | Repeatable ModelingPreferences key=value update. |
| `--hints-file` | `path` | no | — | Path to business context hints file. |
| `--hints-text` | `string` | no | — | Inline business context hints text. |
| `--proving-sample-rows` | `integer` | no | — | Proving sample row limit (1..5000). |
| `--real-row-proving` | `boolean` | no | — | Toggle Step 2/3 real-row proving capture. |
| `--auto-approve-ocr` | `boolean` | no | — | Auto-approve and run local Tesseract OCR for scanned pages. |

### `opendv project settings show`

Show persisted execution settings snapshot for a project.

- **HTTP Route:** `GET /api/v1/projects/{project_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv project show`

Show full metadata for one project.

- **HTTP Route:** `GET /api/v1/projects/{project_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv project verify`

Verify project SQLite integrity, wave invariants, JCS digests, and attachments.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/verify`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv project wave list`

List waves for a project.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/waves`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv project wave seal`

Seal an active CERTIFIED OPEN wave.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/waves/{wave_id}/seal`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | no | — | Optional wave identifier (defaults to active OPEN wave). |

### `opendv project wave show`

Show wave details and pinned artifact revisions.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/waves/{wave_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | yes | — | Wave identifier. |

### `opendv registry diff`

Diff two conformance contract versions for breaking vs additive changes.

- **HTTP Route:** `POST /api/v1/conformance/registry/diff`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--old` | `string` | yes | — | Old contract JSON string or file path. |
| `--new` | `string` | yes | — | New contract JSON string or file path. |

### `opendv registry init`

Initialize a conflict-free one-file-per-contract conformance registry directory.

- **HTTP Route:** `POST /api/v1/conformance/registry/init`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |

### `opendv registry list`

List all Hub, crosswalk, and domain contracts in a conformance registry.

- **HTTP Route:** `GET /api/v1/conformance/registry/list`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |

### `opendv registry propose`

Write local contract proposals from project IR without auto-pushing Git.

- **HTTP Route:** `POST /api/v1/conformance/registry/propose`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |
| `--project` | `string` | yes | — | Project identifier. |
| `--hub` | `string` | no | — | Optional Enterprise Hub name filter. |
| `--crosswalk` | `string` | no | — | Optional SAME_AS crosswalk link name. |
| `--target-schema-hint` | `string` | no | `vault_core` | Default core target schema hint. |

### `opendv registry publish`

Validate and atomically publish one canonical JCS contract file into a registry.

- **HTTP Route:** `POST /api/v1/conformance/registry/publish`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |
| `--contract-file` | `string` | yes | — | Contract JSON string or file path. |

### `opendv registry snapshot`

Pin a conformance registry snapshot into project.sqlite.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/conformance/snapshot`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | no | — | Target wave identifier. |

### `opendv registry status`

Show contract counts, Git HEAD SHA, and Merkle digest for a conformance registry.

- **HTTP Route:** `GET /api/v1/conformance/registry/status`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |

### `opendv registry verify`

Verify conformance registry JCS files, Hub ownership, and DuckDB witness vectors.

- **HTTP Route:** `POST /api/v1/conformance/registry/verify`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--registry-path` | `path` | yes | — | Local Git conformance registry directory. |

### `opendv score brief`

Generate opt-in plain-English Pre-Seal Executive Brief in --ir or --project mode.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/vault/score/brief`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--ir` | `path` | no | — | Path to standalone CertifiedVaultIR JSON (stateless mode). |
| `--project` | `string` | no | — | Managed project identifier. |
| `--profile` | `path` | no | — | Optional SourceProfile JSON path (--ir mode). |
| `--ontology` | `path` | no | — | Optional GraphAOntology JSON path (--ir mode). |
| `--locks` | `path` | no | — | Optional EvolutionLockSpec JSON path (--ir mode). |
| `--wave` | `string` | no | — | Target wave identifier (--project mode). |
| `--force-refresh` | `boolean` | no | `False` | Bypass cached brief and regenerate. |
| `--workspace` | `path` | no | — | Trusted workspace override root (--ir mode). |

### `opendv score evaluate`

Evaluate 6-pillar Vault model quality score in stateless --ir or managed --project mode.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/score`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--ir` | `path` | no | — | Path to standalone CertifiedVaultIR JSON (stateless mode). |
| `--project` | `string` | no | — | Managed project identifier. |
| `--profile` | `path` | no | — | Optional SourceProfile JSON path (--ir mode). |
| `--ontology` | `path` | no | — | Optional GraphAOntology JSON path (--ir mode). |
| `--locks` | `path` | no | — | Optional EvolutionLockSpec JSON path (--ir mode). |
| `--wave` | `string` | no | — | Target wave identifier (--project mode). |
| `--pillar` | `string` | no | — | Filter entity_items by scoring pillar. |
| `--entity` | `string` | no | — | Filter entity_items by entity name. |
| `--min-score` | `number` | no | — | Fail with exit 2 if evaluated score < min-score. |
| `--ignore-waivers` | `boolean` | no | `False` | Evaluate raw score ignoring waivers/acceptances. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |

### `opendv score simulate`

Simulate candidate Bucket-A patches on standalone DraftVaultIR or managed project draft.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--patches` | `path` | yes | — | Path to JSON array of PatchCandidateInput objects. |
| `--draft-ir` | `path` | no | — | Path to standalone DraftVaultIR JSON (stateless mode). |
| `--ir` | `path` | no | — | Optional baseline CertifiedVaultIR JSON (stateless mode). |
| `--project` | `string` | no | — | Managed project identifier. |
| `--wave` | `string` | no | — | Target wave identifier (--project mode). |
| `--profile` | `path` | no | — | Optional SourceProfile JSON path (stateless mode). |
| `--ontology` | `path` | no | — | Optional GraphAOntology JSON path (stateless mode). |
| `--locks` | `path` | no | — | Optional EvolutionLockSpec JSON path (stateless mode). |

### `opendv score spec`

Emit static specification of 6 scoring pillars, severity weights, and grades.

- **Execution:** Local / In-process

### `opendv secrets delete`

Delete a stored secret key.

- **HTTP Route:** `DELETE /api/v1/secrets/{key}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--key` | `argument:string` | yes | — | Secret key to delete. |

### `opendv secrets list`

List secret presence and backend metadata (never exposes values).

- **HTTP Route:** `GET /api/v1/secrets`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--keys` | `string` | no | — | Optional comma-separated secret keys to probe. |

### `opendv secrets set`

Store a secret value safely without echoing plaintext to stdout or argv.

- **HTTP Route:** `POST /api/v1/secrets`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--key` | `argument:string` | yes | — | Secret key name. |
| `--stdin` | `boolean` | no | `False` | Read secret from stdin. |
| `--prompt` | `boolean` | no | `False` | Prompt interactively with masked input. |

### `opendv serve`

Launch the local `:8420` FastAPI Open-DV Workbench server (fail closed on remote bind).

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--host` | `string` | no | `127.0.0.1` | Bind host (loopback by default). |
| `--port` | `integer` | no | `8420` | HTTP listen port. |
| `--allow-remote-unauthenticated` | `boolean` | no | `False` | Explicit opt-in required before binding a non-loopback host. |
| `--trust-workspace` | `path` | no | — | Trust workspace agent overrides before serving. |

### `opendv settings models`

List offline default model suggestions for the active or specified provider.

- **HTTP Route:** `GET /api/v1/agents/readiness`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--provider` | `choice` | no | — | Provider id (defaults to active harness_provider). |

### `opendv settings profile delete`

Delete a saved user-global connection profile.

- **HTTP Route:** `PUT /api/v1/settings`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--name` | `string` | yes | — | Connection profile name to delete. |

### `opendv settings profile list`

List user-global saved connection profiles.

- **HTTP Route:** `GET /api/v1/settings`

### `opendv settings profile set`

Create or replace a named user-global connection profile.

- **HTTP Route:** `PUT /api/v1/settings`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--name` | `string` | yes | — | Unique connection profile name. |
| `--adapter` | `choice` | yes | — | Structured connector adapter identifier. |
| `--display-name` | `string` | no | — | Human-readable label (defaults to --name). |
| `--uri` | `string` | no | — | Source path or host URI (optional for databricks_uc when options.host is set). |
| `--options-json` | `string` | no | — | Connector options JSON object or file path. |
| `--secret-ref` | `string` | no | — | Secret key referenced by connector or MCP server. |
| `--selected-tables` | `string` | no | — | Selected table filter (repeatable). |
| `--timeout-seconds` | `integer` | no | `30` | Profile inspection timeout in seconds. |

### `opendv settings profile test`

Inspect and validate a saved connection profile via `sources/inspect`.

- **HTTP Route:** `POST /api/v1/sources/inspect`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--name` | `string` | yes | — | Connection profile name to test. |

### `opendv settings set`

Update workspace-level defaults with strict schema validation.

- **HTTP Route:** `PUT /api/v1/settings`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--harness-provider` | `choice` | no | — | Default agent harness provider. |
| `--cegar-policy` | `choice` | no | — | Default CEGAR verification policy. |
| `--v7-critic-tier` | `choice` | no | — | Default V7 semantic critic tier. |
| `--dbt-sql-dialect` | `choice` | no | — | Default dbt SQL dialect. |
| `--secret-backend` | `choice` | no | — | Secret backend (keyring or user_state_file). |
| `--secret-precedence` | `choice` | no | — | Secret resolution order. |
| `--max-turns` | `integer` | no | — | Max agent turns per run (1..500). |
| `--max-tokens` | `integer` | no | — | Max token budget per run (>= 1). |
| `--timeout-seconds` | `integer` | no | — | Per-turn timeout in seconds (1..7200). |
| `--stage1-max-concurrency` | `integer` | no | — | Stage 1 upload/OCR worker concurrency (1..8). |
| `--model-override` | `string` | no | — | Set TARGET=MODEL override (repeatable). |
| `--clear-model-override` | `string` | no | — | Clear TARGET model override (repeatable). |
| `--clear` | `choice` | no | — | Clear nullable fields (repeatable). |

### `opendv settings show`

Show persisted workspace settings.

- **HTTP Route:** `GET /api/v1/settings`

### `opendv settings trust-workspace`

Approve or revoke SHA-256 hashes for `.opendv/agents/*/SKILL.md` overrides.

- **HTTP Route:** `PUT /api/v1/settings`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--path` | `string` | yes | — | Workspace directory path to trust or revoke. |
| `--revoke` | `boolean` | no | `False` | Revoke workspace trust via POST /api/v1/settings/trusted-workspaces/revoke. |

### `opendv skills export`

Export bundled public Agent Skills into a workspace or agent directory.

- **Execution:** Local / In-process

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--skill` | `string` | no | — | Specific skill name(s) to export (repeatable). |
| `--target` | `string` | no | `agents` | Destination layout: agents (.agents/skills), claude (.claude/skills), cursor. |
| `--dir` | `path` | no | — | Explicit destination directory overriding --target. |
| `--force` | `boolean` | no | `False` | Overwrite existing destination skill files. |

### `opendv skills list`

List bundled public Open-DV Agent Skills and their reference files.

- **Execution:** Local / In-process

### `opendv source adapters`

List supported data and document source adapters.

- **HTTP Route:** `GET /api/v1/sources/adapters`

### `opendv source approve-scan`

Approve scanned PDF pages for vision/OCR extraction.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/evidence/documents/{did}/approve-scan`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--doc` | `string` | yes | — | Document source identifier. |
| `--pages` | `string` | yes | — | Comma-separated 1-based page numbers. |
| `--rationale` | `string` | yes | — | Audit rationale for approval. |
| `--allow-unredacted-external-ocr` | `boolean` | no | `False` | Explicit opt-in if external vision/OCR is enabled on redacted scans. |

### `opendv source attach`

Attach and profile a data/document source for a project.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/sources`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--kind` | `string` | yes | — | Connector adapter kind. |
| `--uri` | `string` | yes | — | Source URI or local path. |
| `--selected-tables` | `string` | no | — | Comma-separated table subset. |
| `--select-pattern` | `string` | no | — | Repeatable case-insensitive fnmatch glob pattern selecting tables. |
| `--exclude-pattern` | `string` | no | — | Repeatable case-insensitive fnmatch glob pattern excluding tables. |
| `--tables-manifest` | `path` | no | — | Path to .txt or .json table manifest confined to OPENDV_WORKSPACE_ROOTS. |
| `--profile-timeout` | `integer` | no | `30` |  |
| `--options-json` | `string` | no | — | Connector options JSON object or file path. |
| `--secret-ref` | `string` | no | — | Secret key referenced by connector or MCP server. |
| `--wave` | `string` | no | — | Target OPEN wave identifier. |
| `--sidecar` | `string` | no | — | Repeatable CSV/XLSX/Markdown data-dictionary sidecar path. |
| `--include-catalog-comments` | `boolean` | no | `True` | Extract table/column comments from catalog or DDL metadata. |

### `opendv source catalog`

List harmonized tables and documents in the Stage 1 evidence catalog.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/evidence/catalog`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--kind` | `choice` | no | `all` | Filter catalog entries by kind (all, table, document). |
| `--needs-ocr` | `boolean` | no | — | Filter documents needing OCR. |
| `--source-id` | `string` | no | — | Filter entries by parent source ID. |
| `--q` | `string` | no | — | Case-insensitive substring search across title/source. |
| `--limit` | `integer` | no | `50` | Maximum catalog entries per page (1..200). |
| `--offset` | `integer` | no | `0` | Zero-based pagination offset. |

### `opendv source detach`

Detach an uncommitted source from a project.

- **HTTP Route:** `DELETE /api/v1/projects/{project_id}/sources/{sid}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--source` | `string` | yes | — | Source identifier. |

### `opendv source inspect`

Preview tables and redaction profile for a candidate source.

- **HTTP Route:** `POST /api/v1/sources/inspect`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--kind` | `string` | yes | — | Connector adapter kind. |
| `--uri` | `string` | yes | — | Source URI or local path. |
| `--options-json` | `string` | no | — | Connector options JSON object or file path. |
| `--secret-ref` | `string` | no | — | Secret key referenced by connector or MCP server. |
| `--select-pattern` | `string` | no | — | Repeatable case-insensitive fnmatch glob pattern selecting tables. |
| `--exclude-pattern` | `string` | no | — | Repeatable case-insensitive fnmatch glob pattern excluding tables. |
| `--tables-manifest` | `path` | no | — | Path to .txt or .json table manifest confined to OPENDV_WORKSPACE_ROOTS. |

### `opendv source jobs cancel`

Cancel an active queued or running Stage 1 job.

- **HTTP Route:** `DELETE /api/v1/projects/{project_id}/stage1/jobs/{job_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--job` | `string` | yes | — | Stage 1 job identifier. |

### `opendv source jobs dismiss`

Dismiss a terminal Stage 1 job from the queue view.

- **HTTP Route:** `DELETE /api/v1/projects/{project_id}/stage1/jobs/{job_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--job` | `string` | yes | — | Stage 1 job identifier. |

### `opendv source jobs list`

List active and recent terminal Stage 1 upload/OCR jobs for a project.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/stage1/jobs`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv source jobs retry`

Retry a failed server-owned Stage 1 OCR job.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/stage1/jobs/{job_id}/retry`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--job` | `string` | yes | — | Stage 1 failed OCR job identifier. |

### `opendv source list`

List sources attached to a project.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/sources`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv source note`

Attach a domain note document from a local file or inline `--text`.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/sources/upload`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--path` | `path` | no | — | Markdown/text note file. |
| `--text` | `string` | no | — | Inline domain note text. |

### `opendv source reattach`

Reattach or narrow selected tables on an existing source.

- **HTTP Route:** `PATCH /api/v1/projects/{project_id}/sources/{sid}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--source` | `string` | yes | — | Source identifier. |
| `--uri` | `string` | no | — |  |
| `--selected-tables` | `string` | no | — | Comma-separated table subset (pass empty string '' to clear prior selection). |
| `--select-pattern` | `string` | no | — | Repeatable case-insensitive fnmatch glob pattern selecting tables. |
| `--exclude-pattern` | `string` | no | — | Repeatable case-insensitive fnmatch glob pattern excluding tables. |
| `--tables-manifest` | `path` | no | — | Path to .txt or .json table manifest confined to OPENDV_WORKSPACE_ROOTS. |
| `--options-json` | `string` | no | — | Connector options JSON object or file path. |
| `--secret-ref` | `string` | no | — | Secret key referenced by connector or MCP server. |
| `--wave` | `string` | no | — | Target OPEN wave identifier. |

### `opendv storage compile`

Compile CertifiedVaultIR into target SQL/dbt/Databricks/Iceberg bundles.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/storage/compile`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--target` | `string` | yes | — | Target id or 'all'. |
| `--dbt-dialect` | `string` | no | `duckdb` |  |
| `--verify-runtime` | `boolean` | no | `False` |  |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--full-rebuild` | `boolean` | no | `False` | Disable incremental dirty-cone reuse. |
| `--include-estate-tests` | `boolean` | no | `False` | Emit read-only estate SQL/dbt pack. |
| `--execute-estate-tests` | `boolean` | no | `False` | Opt in to local read-only duckdb_local estate SQL execution. |
| `--core-schema-override` | `string` | no | — | Override core Hub schema. |
| `--high-water-mark` | `string` | no | `1970-01-01T00:00:00Z` | ISO-8601 UTC watermark filter. |
| `--prefix-len` | `integer` | no | `8` | Hex prefix bucket length for estate checks (1..64). |
| `--crosswalk` | `string` | no | — | EnterpriseCrosswalkContractSpec JSON string or file path (repeatable). |
| `--out` | `path` | no | — | Optional output directory to copy compiled DDL artifacts. |

### `opendv storage estate-tests`

Emit (and optionally execute on duckdb_local) Step-7 estate verification SQL checks.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/storage/estate-tests`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--target` | `string` | no | `duckdb_local` | Target dialect id. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--high-water-mark` | `string` | no | `1970-01-01T00:00:00Z` | ISO-8601 watermark filter. |
| `--prefix-len` | `integer` | no | `8` | Hex prefix bucket length. |
| `--core-schema-override` | `string` | no | — | Override core Hub schema. |
| `--execute-estate-tests` | `boolean` | no | `False` | Opt in to local read-only duckdb_local estate SQL execution. |

### `opendv storage export`

Export compiled target DDL, SQL, dbt, or manifest artifacts.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/storage/targets/{target_id}/bundle`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--target` | `string` | yes | — | Target id to export. |
| `--out` | `path` | yes | — | Output directory or .zip file path. |
| `--zip` | `boolean` | no | `False` | Write a .zip archive instead of a directory. |

### `opendv storage migrate`

Apply certified storage schema DDL and bronze/DV2 load into local DuckDB or Parquet.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/storage/migrate`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--target` | `string` | yes | — | duckdb_local or parquet. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--seal` | `boolean` | no | `False` | Atomically seal target wave if CERTIFIED. |
| `--full-rebuild` | `boolean` | no | `False` | Disable incremental dirty-cone reuse. |
| `--include-estate-tests` | `boolean` | no | `False` | Emit read-only estate SQL/dbt pack. |
| `--execute-estate-tests` | `boolean` | no | `False` | Opt in to local read-only duckdb_local estate SQL execution. |
| `--core-schema-override` | `string` | no | — | Override core Hub schema. |
| `--high-water-mark` | `string` | no | `1970-01-01T00:00:00Z` | ISO-8601 UTC watermark filter. |
| `--prefix-len` | `integer` | no | `8` | Hex prefix bucket length for estate checks (1..64). |
| `--crosswalk` | `string` | no | — | EnterpriseCrosswalkContractSpec JSON string or file path (repeatable). |

### `opendv storage query`

Execute a read-only SQL query against local DuckDB/Parquet views.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/storage/query`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--sql` | `string` | yes | — | Read-only SELECT/WITH SQL statement. |
| `--limit` | `integer` | no | `1000` |  |

### `opendv storage regenerate`

Re-verify and regenerate local storage artifacts against CertifiedVaultIR.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/storage/regenerate`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--target` | `string` | yes | — | Target id or 'all'. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--full-rebuild` | `boolean` | no | `False` | Disable incremental dirty-cone reuse. |
| `--include-estate-tests` | `boolean` | no | `False` | Emit read-only estate SQL/dbt pack. |
| `--execute-estate-tests` | `boolean` | no | `False` | Opt in to local read-only duckdb_local estate SQL execution. |
| `--core-schema-override` | `string` | no | — | Override core Hub schema. |
| `--high-water-mark` | `string` | no | `1970-01-01T00:00:00Z` | ISO-8601 UTC watermark filter. |
| `--prefix-len` | `integer` | no | `8` | Hex prefix bucket length for estate checks (1..64). |
| `--crosswalk` | `string` | no | — | EnterpriseCrosswalkContractSpec JSON string or file path (repeatable). |

### `opendv vault build`

Launch Step 6 Data Vault 2.0 synthesis (policy, wave, seal, full-rebuild, explain-scope).

- **HTTP Route:** `POST /api/v1/projects/{project_id}/runs`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--policy` | `string` | no | — | balanced, strict, fast, or symbolic_only. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--seal` | `boolean` | no | `False` | Atomically seal target wave if CERTIFIED. |
| `--wait` | `boolean` | no | `False` | Poll until run finishes or pauses. |
| `--full-rebuild` | `boolean` | no | `False` | Disable incremental dirty-cone reuse. |
| `--explain-scope` | `boolean` | no | `False` | Dry-run impact scope breakdown without starting a synthesis run. |
| `--registry-path` | `path` | no | — | Optional conformance registry directory for --explain-scope mount diffs. |
| `--no-interrupts` | `boolean` | no | `False` | Downgrade synthesis and V7 interrupt questions to non-blocking advisories. |

### `opendv vault control`

Send live pause, hint, accept-best, raise-budget, horizon-review, or revert control.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/runs/{rid}/controls`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | yes | — | Run identifier. |
| `--action` | `string` | yes | — | Control action name. |
| `--hint` | `string` | no | — | Optional steering hint. |
| `--extra-turns` | `integer` | no | — |  |
| `--extra-tokens` | `integer` | no | — |  |
| `--extra-timeout` | `integer` | no | — |  |

### `opendv vault decisions create`

Create a durable manual Steward modeling decision.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/decisions`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--title` | `string` | yes | — | Concise modeling decision title. |
| `--direction` | `string` | yes | — | Binding modeling direction for synthesis. |
| `--rationale` | `string` | no | — | Optional business rationale. |
| `--risk-category` | `string` | no | `general` | Optional risk category tag. |
| `--scope-entity` | `string` | no | — | Target Vault entity name (repeatable). |
| `--scope-table` | `string` | no | — | Target source table ID (repeatable). |
| `--scope-concept` | `string` | no | — | Target ontology concept name (repeatable). |

### `opendv vault decisions list`

List durable modeling decisions and prompt token-budget usage.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/decisions`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--status` | `string` | no | — | Filter by ACTIVE, REVOKED, or SUPERSEDED. |
| `--wave` | `string` | no | — | Filter by wave identifier. |

### `opendv vault decisions revise`

Revise an ACTIVE decision, superseding it with a new ACTIVE decision.

- **HTTP Route:** `PATCH /api/v1/projects/{project_id}/decisions/{decision_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--decision-id` | `argument:string` | yes | — | Decision identifier to revise. |
| `--project` | `string` | yes | — | Project identifier. |
| `--direction` | `string` | yes | — | Updated binding modeling direction. |
| `--title` | `string` | no | — | Optional updated short decision title. |
| `--rationale` | `string` | no | — | Updated business rationale. |
| `--scope-entity` | `string` | no | — | Replacement Vault entity scope (repeatable). |
| `--scope-table` | `string` | no | — | Replacement source table scope (repeatable). |
| `--scope-concept` | `string` | no | — | Replacement concept scope (repeatable). |

### `opendv vault decisions revoke`

Revoke an ACTIVE project modeling decision.

- **HTTP Route:** `PATCH /api/v1/projects/{project_id}/decisions/{decision_id}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--decision-id` | `argument:string` | yes | — | Decision identifier to revoke. |
| `--project` | `string` | yes | — | Project identifier. |

### `opendv vault entities list`

List paginated Data Vault Z0-Z4 entities.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/entities`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--zone` | `string` | no | — | Z0..Z4 filter. |
| `--role` | `string` | no | — | DV entity role filter. |
| `--cluster` | `string` | no | — | Cluster filter. |
| `--q` | `string` | no | — | Search query. |
| `--wave-only` | `boolean` | no | `False` | Current wave changes only. |
| `--lod-center` | `string` | no | — | Center entity for LOD neighborhood. |
| `--lod-hops` | `integer` | no | `1` | LOD neighborhood hop radius (1..3). |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |

### `opendv vault entities show`

Inspect one Data Vault entity with plain-English explainer and scoped DDL/DML.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/entities/{entity_name}`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--entity-name` | `argument:string` | yes | — | Target Vault entity name. |
| `--project` | `string` | yes | — | Project identifier. |
| `--dialect` | `string` | no | `duckdb` | Target SQL dialect. |

### `opendv vault hold`

Submit decision answers on a Step 6 HOLD_CHECKPOINTED run.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/runs/{rid}/decisions`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | yes | — | Run identifier. |
| `--answers-json` | `string` | yes | — | Clarification answers JSON string or file path. |
| `--wait` | `boolean` | no | `False` | Poll until run finishes or pauses. |

### `opendv vault horizon`

Accept, steer, or revert horizon assumptions (or ratify directly without --run).

- **HTTP Route:** `POST /api/v1/projects/{project_id}/runs/{rid}/horizon`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--action` | `string` | yes | — | accept, steer, or revert. |
| `--run` | `string` | no | — | Run identifier (omit for project-level ratification). |
| `--assumptions-json` | `string` | no | — | JSON object (or file) with horizon assumption answers or steering payload. |
| `--notes` | `string` | no | `` |  |
| `--added-fields` | `string` | no | — |  |
| `--entity-names` | `string` | no | — | Comma-separated or JSON list of entity names. |
| `--brk-code` | `string` | no | — | Breakability code (e.g. BRK-01) for ratification. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--wait` | `boolean` | no | `False` | Poll until run finishes or pauses. |

### `opendv vault lineage`

Inspect bounded 3-hop Source -> Concept -> DV Entity lineage and triage gaps.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/lineage`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--focus-entity` | `string` | no | — | Focus entity name. |
| `--q` | `string` | no | — | Search query. |
| `--zone` | `string` | no | — | Zone Z0..Z4 filter. |
| `--cluster` | `string` | no | — | Cluster filter. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |

### `opendv vault logs`

Fetch persisted JSONL run observability events.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/runs/{rid}/logs`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | no | — | Run id (defaults to latest). |
| `--since-seq` | `integer` | no | `0` |  |
| `--limit` | `integer` | no | — |  |

### `opendv vault preview`

Inspect read-only live draft preview for an active or paused Step 6 run.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/runs/{rid}/preview`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | yes | — | Step 6 run identifier. |
| `--zone` | `string` | no | — | Zone Z0..Z4 filter. |
| `--q` | `string` | no | — | Search query. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |
| `--focus-entity` | `string` | no | — | Focus entity name for lineage slice. |
| `--max-inline-bytes` | `integer` | no | `262144` | Max inline JSON payload bytes. |

### `opendv vault sample-proof`

Execute bounded :memory: DuckDB Z0->Z4 Sample-Row Proof trace.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/vault/sample-proof`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | no | — | Target wave identifier. |
| `--scope-type` | `string` | no | `entity` | entity or cluster. |
| `--focus-entity` | `string` | no | — | Focus entity name. |
| `--cluster` | `string` | no | — | Cluster filter for cluster scope. |
| `--max-rows` | `integer` | no | `15` | Rows per table (1..15). |
| `--max-tables` | `integer` | no | `20` | Tables in slice (1..20). |
| `--mode` | `string` | no | `real_masked` | real_masked or synthetic. |

### `opendv vault scorecard`

Inspect live symbolic V1-V5/V6b + wave-matched V6 Rule Scorecard.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/scorecard`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--status` | `string` | no | — | Rule status filter. |
| `--gate` | `string` | no | — | Gate V1..V6b filter. |
| `--q` | `string` | no | — | Search query. |
| `--limit` | `integer` | no | `50` | Page size (1..200). |
| `--offset` | `integer` | no | `0` | Pagination offset. |

### `opendv vault status`

Inspect Step 6 vault governance, active wave, open Holds, and waived rules.

- **HTTP Route:** `GET /api/v1/projects/{project_id}/vault/status`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--run` | `string` | no | — | Optional Step 6 run identifier. |
| `--holds-only` | `boolean` | no | `False` | Show only open Hold questions. |

### `opendv vault verify`

Verify Draft/Certified Vault IR deterministically (exits 2 on gate failure).

- **HTTP Route:** `POST /api/v1/projects/{project_id}/vault/verify`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--wave` | `string` | no | — | Target wave identifier. |

### `opendv vault waive`

Record a typed anti-pattern waiver rationale.

- **HTTP Route:** `POST /api/v1/projects/{project_id}/vault/waivers`

| Option | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `--project` | `string` | yes | — | Project identifier. |
| `--rule` | `string` | yes | — | Anti-pattern rule identifier. |
| `--entity` | `string` | yes | — | Target DV2 entity name. |
| `--rationale` | `string` | yes | — | Audit justification. |
| `--waiver-id` | `string` | no | — |  |
| `--wave` | `string` | no | — | Target wave identifier. |

## Exit Codes

| Code | Name |
| --- | --- |
| `0` | `OK` |
| `1` | `EXECUTION_ERROR` |
| `2` | `VALIDATION_ERROR` |
| `3` | `NOT_FOUND` |
| `4` | `CONFLICT_OR_LOCKED` |
| `5` | `HOLD_OR_UNCERTIFIED` |
| `40` | `REMOTE_BIND_UNAUTHENTICATED` |
| `50` | `EMITTER_VERIFICATION_FAILED` |
