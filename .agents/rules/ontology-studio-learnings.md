---
trigger: glob
globs: "src/opendv/**, web/src/**, schemas/v2/**, tests/**"
description: "Open-DV V2 hardening guardrails: RFC 8785 JCS digests, SQLite WAL lock ordering, dead-PID leases, Win32 binary-SID ACLs, zip_guard, thread-safe SSE, Flow B, PII containment, and Semgrep."
---

# Open-DV V2 Platform & Ontology Hardening Guardrails

Mandatory engineering checklist ("scar tissue") for modifying CAS/hashing, SQLite WAL state, locks, FastAPI/SSE, CLI, Web Workbench, grounding, or security boundaries.

## 1. Cryptographic Digests & RFC 8785 JCS
- **No Placeholder Digests:** Never invent hex digests in specs, ADRs, fixtures, or tests. Compute digests from real RFC 8785 JCS preimages (`sha256_jcs` / `dumps_jcs_bytes`; V2 `0.0.0` genesis `GraphAOntology` = `75870503b649f6ad1575c0440dbb2f020d59e04c9f5b0201f79fc80345d5d696`; FIBO Pack v2 & `8` starter pack pins live in [`schemas/v2/baseline-digests.json`](../../schemas/v2/baseline-digests.json)).
- **Disk Byte == Digest Preimage:** Persist canonical JCS bytes cleanly inside `project.sqlite` / bundles so `sha256(jcs_bytes) == revision_sha256`.
- **No Lossy Client Exports:** Fetch canonical exports via `/api/v1/projects/{project_id}/ontology/export` (or `opendv ontology export`) and surface typed `ProblemDetails` errors loudly rather than substituting lossy client-side Graph A reconstructions.

## 2. Locks, SQLite WAL, Dead-PID Leases, ACLs & Portable Archives
- **Per-Project Single-Writer Concurrency (`409 PROJECT_JOB_ACTIVE`):** Serialize mutating project runs under `_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite`. On startup/lease acquisition (`settings_svc.py` / `project`), probe PID liveness via OS checks and safely reclaim stale dead-PID leases instead of leaving projects permanently wedged.
- **Default Export Profile (`Q-33` / `REQ-68`):** `core_project_state` (`Core Project State`) MUST remain the default export profile across Header Export/Import, Stage 1, Stage 4 (`v7`), and `opendv project export`; `full_demo` (storing `.duckdb`/`.parquet` via `ZIP_STORED`) is strictly opt-in.
- **Tamper-Proof `.opendv.zip` Bundles (`zip_guard.py`):** Reject symlinks/reparse points, path traversal (`../`), Windows ADS/reserved names (`CON..LPT9`), zip bombs (`MAX_RATIO = 100.0`), and SHA-256 manifest mismatches (`ARCHIVE_SECURITY_VIOLATION` / `BUNDLE_HASH_MISMATCH`); restrict API bundle exports to `OPENDV_WORKSPACE_ROOTS`.
- **Locale-Safe Windows ACLs & `KeyringSecretStore`:** Enforce owner-only permissions on Windows via Win32 `advapi32` binary SIDs (`S-1-5-18`, `S-1-5-32-544`, process token owner SID) — never parse localized `icacls.exe` output; keep secrets exclusively in `KeyringSecretStore` / process env (never persisted in `project.sqlite` or `.opendv.zip`).
- **Process-Tree Cleanup & Loopback Binding:** Kill full process trees on subprocess timeouts, quote `.cmd` variables (`set "VAR=val"`), and bind local dev servers to `127.0.0.1` (`opendv serve` exits `40` on non-loopback `--host` unless `--allow-remote-unauthenticated` is explicitly passed).

## 3. Thread-Safe Async, Gapless SSE & Guided Modeling Loop
- **No Cross-Thread `asyncio.Queue` Calls:** From OS worker threads, dispatch `RunStreamEvent`s exclusively via `loop.call_soon_threadsafe(...)`. Register the live SSE subscriber *before* replaying SQLite history, deduplicating by monotonic `since_seq`.
- **Client Job Tracking & Budget Meter (`OBS-46`, `OBS-47`):** Connect construct/run actions to `.../events` SSE streams, close cleanly on project switch/terminal state, default Modeling UI to `Guided` mode (`1`-click `Architect Observatory` toggle), and cap Horizon Critic (`max_horizon_auto_steers=1`) & `Budget Meter` (`202 UNCERTIFIED_DRAFT` / exit `5`).

## 4. Cross-Surface Parity (`StrictModel` `extra="forbid"`) & Stage 2 Hygiene
- **Single Source of Truth (`schemas/v2/`):** Regenerate [`schemas/v2/cli-spec.json`](../../schemas/v2/cli-spec.json), [`schemas/v2/error-codes.json`](../../schemas/v2/error-codes.json), [`schemas/v2/openapi.json`](../../schemas/v2/openapi.json), and [`docs/16-cli-reference.md`](../../docs/16-cli-reference.md) via `uv run python -m opendv.cli.export_contracts` and `scripts/generate_cli_reference.py`. Keep all `36` `ErrorCode`s and `8` `CliExitCode`s in lockstep (`scripts/check_error_codes.py --check-ast`).
- **No Auto-Fetched `base_revision_id` OCC Overwrites:** CLI and Web clients must never silently re-fetch current server revisions to overwrite stale local ontology edits on `409 REVISION_CONFLICT`.
- **Stage 2 Binding & Staged Candidate Hygiene:** Supersede prior staged candidates (`supersede_prior_staged_candidates`) before committing new grounding waves, validate composite `r8_fk_cols` ordering deterministically, and fail closed on duplicate-attribute deltas (`ONT-AP-002`) rather than dropping errors silently.
- **Untrusted Text Sanitization:** Treat LLM/PDF labels, URIs, and descriptions as untrusted input — validate identifiers and sanitize quotes/comment delimiters in all Step 7 emitters (`src/opendv/storage/emitters/`).

## 5. Flow B Parsing, Grounding & Privacy Containment
- **Confirmed Flow B (`REQ-35`):** Never re-introduce `800`-char chunking queues. Step 2 builds document maps deterministically (`0s` LLM wait); Step 4 inspects intact pages/tables with Python resolving exact `(doc_id, page_number, char_start, char_end)` spans.
- **Path A FIBO Pack v2 & Draft Quarantine:** Ground Path A via `skos:exactMatch` or `skos:closeMatch >= 0.6500` (`skos:broadMatch` excluded) against FIBO Pack v2 `fibo-core-pack.json` (`2,240` classes, `767` properties, `942` individuals across `9` modules). Enforce `"draft_glossary"` quarantine (`0` `server_verified` receipts during `HOLD_CHECKPOINTED`; `imported_unverified` requires `--action confirm`).
- **PII Taint, Sanitization & XML/SSRF Guards:** Always call `pii_core.sanitize_untrusted_text()` (pre-truncation entity/zero-width/placeholder stripping) alongside `(?<![A-Za-z0-9])`-safe `<MASKED_PII>` redaction before outbound prompts/logs, isolate PII attributes into `sat_*_pii`, and enforce SSRF/path-escape + `_zip_xml_guard.py` XXE/bomb guards in `src/opendv/sources/`.

## 6. Cross-Platform Parity, Token Cap (`D16`), WCAG 2.1 AA & Semgrep
- **Workspace Hygiene & Module Token Cap:** Never commit scratch notes or critique dumps into `scripts/`, `reports/`, or root (`EGM artifact directory: .dev/docs`). Keep every module in `src/opendv/` and `web/src/` strictly `< 5,000` `cl100k_base` tokens (`tests/architecture/test_module_token_budget.py`).
- **Cross-Platform Filesystem Safety:** Never call `Path.resolve()` or `exists()` inside monkeypatched `os.stat` paths; verify `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test`.
- **WCAG 2.1 AA Tokens ([`DESIGN.md`](../../DESIGN.md)):** Maintain `>= 4.5:1` text contrast (`#57554f`, `#8f442d`, `--sal-ink`/`--sat-ink`/`--pii-ink`/`--pass-ink`/`--danger-ink`), `2px` `:focus-visible` outlines, and `>= 3:1` `@xyflow/react` control contrast.
- **YAML & Pre-Commit Semgrep Gate:** Never pair custom `yaml.SafeLoader` subclasses with `yaml.load(...)` (flags CodeQL) — pre-scan tokens with `yaml.scan(..., Loader=yaml.SafeLoader)` to reject anchors/aliases, then call `yaml.safe_load(...)`. Before committing, pass `.pre-commit-config.yaml` and `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/`.
