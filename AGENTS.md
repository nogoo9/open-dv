# `open-dv` — Root Agent & Contributor Constitution (`AGENTS.md`)

> **Mandatory Orientation for Autonomous AI Agents, Multi-Agent Swarms & Human Contributors.**
> Kept under Antigravity's `24 KB` single-rule limit so zero lines are truncated; deep operational checklists live in triggered [`.agents/rules/`](.agents/rules/testing-strategy-and-hygiene.md) modules.

> [!IMPORTANT]
> **Clean-Sheet V2 Architecture (`2.4.0`):** See [`docs/designs/SITEMAP.md`](docs/designs/SITEMAP.md). Open-DV V2 replaces the legacy V1 monorepo (`packages/*`, `opendvctl`, `/sessions`, `--mode deterministic`, `CanonicalIR`, `.odvstudio.zip`) with a 5-layer DAG in [`src/opendv/`](src/opendv/), unified `opendv` CLI, React 19 [`web/`](web/) 4-Stage Workbench (Projects Landing, `Project Hub`, `Stage 1..4`, `Run Explorer`, `Budget Meter`, `/guide?tab=intro|whitepaper|glossary`), `ProjectStore` (`.opendv/projects/<id>/project.sqlite` + `.runtime/runtime.sqlite`), [`schemas/v2/`](schemas/v2/), `UniversalVaultSchemaIR v2.0` (`VaultSchemaIR v2.0`), 11 Step 7 dialect emitters, and portable `.opendv.zip` (`core_project_state` default) archives.

---

## 1. Mission Statement

**`open-dv` is an open-source, neuro-symbolic Data Vault 2.0 (DV 2.0) modelling, evolution, and verification platform.** It transforms heterogeneous operational schemas ($N=1 \to N+1$), evolving upstream tables ($S_k(t) \to S_k(t+1)$), and unstructured enterprise documents into mathematically verified, audit-proof DV 2.0 architectures (**Hubs**, **Links**, **Satellites**, **PITs**, and **Bridges**)—**without ever trusting an LLM to author raw SQL DDL or DML directly.**

---

## 2. Core Architectural Separation

Maintain a strict boundary between **what `open-dv` models**, **how it proves those models**, and **how targets emit SQL**:

1. **Target-Agnostic Deliverables:**
   - **`GraphAOntology` (`graph_a.json`):** Business ontology mutated exclusively via typed `36`-op `OntologyDelta` under CAS (`If-Match` / `base_sha256`), grounded with FIBO Pack v2 (`2,240` classes, `767` properties, `942` individuals across `9` modules) and `8` Asset Management starter packs.
   - **`VaultSchemaIR v2.0` (`UniversalVaultSchemaIR`, Step 4):** Zero-SQL canonical DV 2.0 IR with 100% `column_triage`, `3-tier BKCC`, `hubs`, `links` (`lnk_`, `sal_`, `hal_`, `t_lnk_`), `satellites` (`sat_`, `mas_`, `esat_`, `sat_*_pii`, `sat_*_ext_vN`, AI provenance), `pits`, `bridges`, and `reference_tables`.
2. **Symbolic Verifier, DuckDB Prover & Step 7 Dialect Emitters (5-Zone `Z0–Z4`):**
   - **3-Loop CEGAR Prover ([`src/opendv/verifier/`](src/opendv/verifier/) + [`src/opendv/storage/`](src/opendv/storage/)):** Runs bounded `:memory:` DuckDB proofs across `Z0–Z4` (`bronze`, `staging`, `raw_vault`, `business_vault`, `information_mart`) catching grain duplicates, hash collisions, orphan FKs, sparse FK collapses, non-additive drift, PII leaks, and idempotency failures (`Δrows = 0`), emitting structured `ProblemDetails` patches.
   - **Step 7 Multi-Dialect Emitters (`11` targets):** Pure AST/template emitters lower verified `VaultSchemaIR v2.0` to `duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, and `dbt`.

---

## 3. Immutable Outcomes ("The What") vs. Implementation Freedom ("The How")

Governed by [`docs/00-mission-vision-and-functional-requirements.md` §3.1](docs/00-mission-vision-and-functional-requirements.md#31-normative-guarantee-what-vs-implementation-flexibility-how--design-rationale-why-matrix). No PR or prompt may weaken these fifteen guarantees:

1. **Zero Unverified LLM SQL (`OBJ-01`):** Agents emit/repair only declarative `OntologyDelta` / `VaultSchemaIR` JSON; physical SQL comes solely from deterministic `src/opendv/storage/` emitters. *(Prevents SQL/delimiter/`hash_diff` hallucinations.)*
2. **100% Column Triage (`FR-DOM-01` / `DV-G4-002`):** Every discovered source column across waves appears in `column_triage_ledger` (`BUSINESS_KEY`, `FOREIGN_KEY_REF`, `DESCRIPTIVE_PAYLOAD`, `SYSTEM_SURROGATE_DROPPED`, or `OMITTED_INTENTIONALLY` with rationale). *(Prevents silent column drops.)*
3. **Deterministic Collision-Free Hashing (`FR-VER-01` / `Algorithm A.5`):** Length-prefixed serialization with null tokens `'-1:^^'` / `'-2:^^'`, `3-Tier BKCC`, and Dual Zero-Keys (`0x00..00`, `0xFF..FF`). *(Prevents `CONCAT_WS` null drops and collisions.)*
4. **Insert-Only Raw Vault (`FR-VER-01` / `INV-01..06`):** `hub_*`, `lnk_*`, `sat_*`, `mas_*` are strictly `INSERT`-only; `UPDATE`, `DELETE`, `DROP COLUMN`, and mutable `load_end_dts` are forbidden (use `LEAD(load_dts)` or PITs). *(Non-destructive audit trail.)*
5. **Additive-Only Evolution (`FR-DOM-02..04` / `Algorithm A.7` & `EVO-01..08`):** Deployed grains and historical `hash_diff` are immutable; new columns route to `sat_<base>_ext_*`, dropped columns project `CAST(NULL AS <type>)`, sparse FKs split to companion links (`Algorithm A.4`). *(Zero downtime/re-hash storms.)*
6. **Span-Grounded Unstructured Extraction (`FR-DOM-05` / `Rules U1–U4`):** Raw blobs never enter relational Satellites (`Rule U1`); claims require `(doc_id, page_number, char_start, char_end)` spans in `AI_PROVENANCE_SATELLITE`, pausing unresolved ambiguities for steward review. *(Blocks hallucinations.)*
7. **Privacy Containment (`FR-INT-02`):** Unmasked PII (`SSN`, IBAN, email, secrets) and tainted columns fail closed before outbound LLM calls (`ColumnShapeStats.pii_suppressed`, `mode="deterministic_only"`); UI/reports redact fields and emit Semantic Hash Pills. *(Air-gapped/GDPR compliance.)*
8. **Cross-Surface Contract Parity:** `opendv` CLI, FastAPI REST/SSE (`/api/v1/...`), `opendv mcp serve`, and `web/` Workbench enforce identical `StrictModel` (`extra="forbid"`) schemas, RFC 8785 JCS SHA-256 digests, `36` `ErrorCode`s, and `8` `CliExitCode`s (`schemas/v2/`). *(Deterministic surface parity.)*
9. **Baseline & Golden Discipline:** [`schemas/v2/`](schemas/v2/cli-spec.json) and `tests/golden_v2/` change only via canonical exporters (`python -m opendv.cli.export_contracts`) with passing round-trip tests; hand-edits are forbidden. *(No silent contract drift.)*
10. **Layered DAG Core (`REQ-CORE-01`):** Downward imports only in `src/opendv/`: Layer 1 (`models`) -> Layer 2 (`project`, `grounding`, `parsing`, `sources`, `verifier`, `storage`) -> Layer 3 (`agents`, `modeling`) -> Layer 4 (`service`) -> Layer 5 (`api`, `cli`). `cli` never imports `api`; non-`service` layers never import `opendv.project`; `api`/`cli` never import Layer 2 engines directly. *(Zero circular dependencies.)*
11. **Hardening & Fail-Loud (`REQ-CFG-01` / `REQ-MOCK-01` / `REQ-FAIL-01`):** Zero hardcoded user paths, zero production mocks or synthetic fallbacks, explicit typed `ProblemDetails` (`36` codes: `422 AGENT_NOT_CONFIGURED`, `409 PROJECT_JOB_ACTIVE`, `409 WAVE_SEALED`, `403 CAPABILITY_DENIED`). *(No false-positive passes.)*
12. **Single Canonical CLI (`REQ-CLI-01`):** `118` subcommands across `17` entries generated from `schemas/v2/cli-spec.json` (`uv run opendv ...`, supporting in-process mode and `--api-url http://127.0.0.1:8420`; `opendv parse` is strictly local-only). *(Single authoritative CLI.)*
13. **Pluggable Source Adapters (`REQ-SRC-01`):** Ingestion routes via [`src/opendv/sources/`](src/opendv/sources/) (`ConnectorAdapter` SPI + SSRF/path-escape/XXE guards) with unified profiling and PII checks. *(Decoupled connectors.)*
14. **Decision-Gated Ontology & Run Locking (`REQ-ONT-01`):** `Graph A` mutations require typed `36`-op `OntologyDelta` + CAS SHA-256; concurrent mutating jobs fail closed with `409 PROJECT_JOB_ACTIVE`. *(SQLite WAL integrity.)*
15. **Complete Component Docs (`REQ-DOC-01`):** First-class components maintain `docs/components/<c>/{README,user-guide,contributor-guide}.md` + an architecture doc in [`docs/designs/SITEMAP.md`](docs/designs/SITEMAP.md), linked from [`README.md`](README.md) and verified by `tests/docs/`. *(Zero tribal knowledge.)*

**Extensible by Design ("The How"):** Within those guarantees, contributors may freely add LLM adapters (`src/opendv/agents/` with `Budget Meter` caps), dialect emitters (`src/opendv/storage/emitters/`), `ConnectorAdapter` / `KnowledgeSource` providers (`src/opendv/sources/`, `src/opendv/grounding/`), and UI views (`web/` within [`DESIGN.md`](DESIGN.md) WCAG 2.1 AA tokens).

---

## 4. Navigation & Documentation Map

| Priority | Document | Purpose |
| :---: | :--- | :--- |
| **P0** | [`docs/designs/SITEMAP.md`](docs/designs/SITEMAP.md) | Canonical EGM sitemap indexing active V2 specs, historical docs, and `.dev/docs`. |
| **P0** | [`.agents/rules/testing-strategy-and-hygiene.md`](.agents/rules/testing-strategy-and-hygiene.md) | 4-layer offline test pyramid, DV 2.0 invariants, IO/env/provider-only mocks, run commands, & post-feature consolidation trigger. |
| **P0** | [`.agents/rules/ontology-studio-learnings.md`](.agents/rules/ontology-studio-learnings.md) | Hardening checklist: RFC 8785 JCS, SQLite WAL locks, Win32 ACLs, `zip_guard`, gapless SSE, `< 5,000`-token caps, & Semgrep. |
| **P0** | [`.agents/rules/release-version-and-tagging.md`](.agents/rules/release-version-and-tagging.md) | Synchronized code release bump + `CHANGELOG.md` parity, website-only no-bump rule, and `vX.Y.Z` GitHub Release tagging. |
| **P0** | [`docs/designs/v2-clean-sheet-architecture.md`](docs/designs/v2-clean-sheet-architecture.md) & [`project-state-component.md`](docs/designs/project-state-component.md) | Authoritative clean-sheet V2 & `ProjectStore` spec (`36` `ErrorCode`s, CLI/REST/MCP parity). |
| **P0** | [`docs/designs/app-e2e-experience-redesign.md`](docs/designs/app-e2e-experience-redesign.md) · [`v2-workbench-ui-design.md`](docs/designs/v2-workbench-ui-design.md) & [`DESIGN.md`](DESIGN.md) | WCAG 2.1 AA Workbench design system (`5-Zone` `Z0–Z4`, `4-Stage` UI, `Project Hub`, `Run Explorer`, `Budget Meter`, `Guide`). |
| **P0** | [`docs/29-discovery-grounding-and-evolution-scenarios.md`](docs/29-discovery-grounding-and-evolution-scenarios.md) · [`docs/30`](docs/30-enterprise-dv2-modeling-and-loop-engineering.md) · [`docs/31`](docs/31-v2-e2e-requirements-gaps-and-uat-spec.md) · [`docs/32`](docs/32-v2-user-experience-and-scenario-guide.md) | `SCEN-01..09`, `MOD-01..07`, `OPS-01..04`, Path A/B1/B2, 3-Loop CEGAR, `VaultSchemaIR v2.0`, `OBS-01..48`, `89` UAT checks, & `20`-Scenario Playbook. |
| **P0** | [`docs/designs/platform-workflow-vision.md`](docs/designs/platform-workflow-vision.md) & [`docs/16-cli-reference.md`](docs/16-cli-reference.md) | Lifecycle vision (`opendv.project`) and auto-generated CLI reference (`118` subcommands across `17` entries). |
| **P0** | Component Suites: [`grounding/`](docs/components/grounding/README.md) ([`design`](docs/designs/ontology-grounding-engine-and-fibo-pack.md), [`bootstrap`](docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md), [`unstructured`](docs/designs/unstructured-ontology-grounding-and-step4-unification.md), [`enrichment`](docs/designs/structured-anchored-unstructured-enrichment.md), [`generalized`](docs/designs/generalize-unstructured-document-enrichment.md)) · [`modeling/`](docs/components/modeling/README.md) ([`design`](docs/designs/dv2-modeling-engine-and-governance.md)) · [`parsing/`](docs/components/parsing/README.md) ([`design`](docs/designs/unstructured-parsing-engine.md)) · [`project/`](docs/components/project/README.md) · [`conformance/`](docs/components/conformance/README.md) ([`design`](docs/designs/enterprise-100k-table-scaling.md)) | `REQ-DOC-01` 4-doc suites + [`docs/guide/ontology-lifecycle-glossary.md`](docs/guide/ontology-lifecycle-glossary.md) (Mode-1 `--doc`/`ontology docs`/`--steward-control`, Gate `V4`, `_compact_ont()`) + [`.agents/skills/opendv-grounding/SKILL.md`](.agents/skills/opendv-grounding/SKILL.md) · [`data-vault-2-modeling`](.agents/skills/data-vault-2-modeling/SKILL.md). |
| **P0** | [`README.md`](README.md) & [`examples/v2_asset_management/README.md`](examples/v2_asset_management/README.md) | Quick start, V2 package layout, and Asset Management `data/public_am/` walkthrough. |
| **P1** | [`docs/DV2_AGENT_REFERENCE_GUIDE.md`](docs/DV2_AGENT_REFERENCE_GUIDE.md) · [`docs/00`](docs/00-mission-vision-and-functional-requirements.md) · [`01`](docs/01-core-modelling-spec.md) · [`02`](docs/02-schema-stability-and-evolution.md) · [`04`](docs/04-unstructured-and-multimodal-dv2.md) · [`05`](docs/05-elm-calculus-and-reference-algorithms.md) · [`14`](docs/14-end-to-end-consistency-and-scenarios-audit.md) · [`24`](docs/24-ontology-studio-engineering-learnings.md) · [`archive/`](docs/archive/README.md) | Foundational DV 2.0 theory (`INV-01..06`, `EVO-01..08`, `AP-01..15`, `Algorithms A.1–A.9b`) and archived historical V1 records. |

---

## 5. V2 Package & Application Ownership Boundaries

| Path | Layer / Role | Allowed Dependencies |
| :--- | :--- | :--- |
| `src/opendv/models/` | **L1:** `StrictModel` DTOs (`GraphAOntology`, `36`-op `OntologyDelta`, `VaultSchemaIR v2.0`, `ProjectState`), `36` `ErrorCode`s, `8` `CliExitCode`s, RFC 8785 JCS `json_hasher`. | Stdlib + Pydantic. |
| `src/opendv/project/` | **L2:** `ProjectService`, `SqliteProjectStore` (`.opendv/projects/<id>/project.sqlite`), `SqliteRuntimeStore` (`.runtime/runtime.sqlite`), OS lock/ACL/liveness (`_os/`). | `opendv.models`, stdlib, `pydantic`, `sqlite3` (`stores/` only). |
| `src/opendv/grounding/` | **L2a:** Synchronous two-module grounding (`spi.py`, `kernel/`, `pii_core.py`, `structured/` + BM25 `[0.52, 0.62]`, `unstructured/`, `providers/{fibo,glossary}/` with `8 MiB` cap & `"draft_glossary"` quarantine). | `opendv.models` (`yaml` in `glossary/loader.py` only). |
| `src/opendv/sources/` | **L2b:** `ConnectorAdapter` SPI (`sqlite`, `duckdb`, `parquet`, `csv`, `xlsx`, `databricks_uc`), SSRF/path-escape & XXE guards, `containment.py` (`arity 2..4`), pre-masking `profiler.py`. | `opendv.models`, `opendv.grounding`, `pyarrow`, `duckdb`. |
| `src/opendv/parsing/` | **L2:** Local `.pdf`/`.docx`/`.md`/`.txt` `FormatParser` SPI (`liteparse`, `BoundedZipReader`, Pillow/OCR redaction, IR validation & projectors). | `opendv.models`, parsing libs (zero peer/upward imports). |
| `src/opendv/verifier/` | **L2:** Symbolic CEGAR 3-loop prover, static/evolution AST checks, `ProblemDetails` remediations, IR lowering & hash rules. | `opendv.models`, `sqlglot`, `networkx`. |
| `src/opendv/storage/` | **L2:** `:memory:` DuckDB prover sandbox, readonly SQL guard, AST dialect emitters (`11` targets for Step 7 `v7`). | `opendv.models`, `opendv.verifier`, `duckdb`, `sqlglot`. |
| `src/opendv/modeling/` | **L3:** Mode-1 `verify_draft_vault`, Mode-2 CEGAR `model_vault`, `V7`/`V8` critics, `S6-06` `STEER`/revert, deterministic sharding. | `opendv.models`, `opendv.verifier` (acyclic peer to `agents`). |
| `src/opendv/agents/` | **L3:** Agent CLI/SDK harnesses (`agy`, `claude-cli`, `claude`, `gemini`, `"glossary-bootstrapper"`), tool router, Step 4 budget tracking. | `opendv.models`, `opendv.verifier` (acyclic peer to `modeling`). |
| `src/opendv/service/` | **L4:** `OpenDVService`, `KeyringSecretStore`, streaming `.opendv.zip` v2 `bundles/`, `7`-step workflows, `fibo_pack_ops.py`, SSE event bus (`sqlite3` banned). | `opendv.models`, L2, L3. |
| `src/opendv/api/` | **L5:** FastAPI REST + W3C SSE (`:8420`), loopback open-access guard (`exit 40`), static Web UI host, OpenAPI 3.1 exporter. | `opendv.models`, `opendv.service`, `fastapi`. |
| `src/opendv/cli/` | **L5:** Unified Typer CLI (`opendv`, `118` subcommands across `17` entries), `opendv mcp serve` (`stdio`, `53` tools), `export_contracts`, JSON/table renderers. | `opendv.models`, `opendv.service` (never imports `api` or L2/L3 engines). |
| `web/` & `apps/opendv-website/` | React 19 + Vite + Bun WCAG AA Workbench (`:8420`) & static docs microsite (`DESIGN.md` tokens). | `/api/v1/...` (`web/`); self-contained SSG (`apps/`). |
| `schemas/v2/` | Canonical contracts (`cli-spec.json`, `error-codes.json`, `openapi.json`, bundle/IR schemas, `baseline-digests.json`) + `tests/golden_v2/`. | Exported from `src/opendv/`. |

---

## 6. Essential Conformance, Verification & Testing Commands

Run from `open-dv/` before concluding any task (follow [`.agents/rules/testing-strategy-and-hygiene.md`](.agents/rules/testing-strategy-and-hygiene.md) — **zero internal mocks**, IO/env/single-provider doubles only, and prompt for consolidation after big implementations):

```bash
# 1. Verify CLI, exported contracts & error codes
uv run opendv --help
uv run opendv --json doctor
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast

# 2. Architecture boundaries, token budget (<5,000), doc-sync & hardening guards
uv run pytest tests/architecture/ tests/docs/ tests/parity/test_public_datasets_manifest.py -o addopts="" -q -rs

# 3. Full offline Python test suite (0 skips expected; set NO_PROXY=127.0.0.1,localhost,::1)
uv run pytest tests/ -m "not live_provider" -o addopts="" -q -rs

# 4. Lint, strict typecheck, pre-commit & Semgrep security scan (mandatory before commit)
uv run ruff check src tests scripts
uv run mypy src
uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/

# 5. Web Workbench (web/) & marketing site (apps/opendv-website/)
bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test
bun run --cwd apps/opendv-website typecheck && bun run --cwd apps/opendv-website lint && bun run --cwd apps/opendv-website build && bun run --cwd apps/opendv-website test
```

---

## 7. Operational Rules Summary (Hardening & Ponytail Discipline)

- **Hardening Guardrails ([`.agents/rules/ontology-studio-learnings.md`](.agents/rules/ontology-studio-learnings.md)):** Never invent JCS hex digests (V2 `0.0.0` genesis = `d97df9a1c389c7c59f9982e3bef6d6d09563be9db2d1edac6ff5096fdd35e843`); enforce lock order `_registry.lock -> <id>.lock -> project.sqlite -> runtime.sqlite` (`409 PROJECT_JOB_ACTIVE`); enforce Win32 binary-SID ACLs (`advapi32`), `zip_guard.py`, `KeyringSecretStore`, `loop.call_soon_threadsafe` SSE, `< 5,000`-token modules (`tests/architecture/test_module_token_budget.py`), loopback zero-auth (`exit 40` on non-loopback `--host`), Path A `>= 0.6500` receipts, `"draft_glossary"` quarantine, and `pii_core.sanitize_untrusted_text()`.
- **Ponytail Simplicity ([`.agents/rules/ponytail.md`](.agents/rules/ponytail.md) & [`.agents/skills/ponytail*/SKILL.md`](.agents/skills/ponytail/SKILL.md)):** Climb the 6-rung simplicity ladder before writing code, grep all callers on bug fixes, leave focused tests, never cut trust/security/privacy/a11y boundaries (`Never cut:`), mark bounded deferrals `shortcut: <limit>, <upgrade trigger>`, and end implementation replies with 1–2 lines on what was skipped/not checked and risks. *(Vendored from [`@dietrichgebert/ponytail`](https://github.com/DietrichGebert/ponytail) v5.3.3 by **Dietrich Gebert**, **MIT License**.)*

---

## 8. Antigravity Customizations (Rules, Hooks, Skills) & EGM Workflow

| Customization | Mechanism | Budget / Activation Best Practice |
| :--- | :--- | :--- |
| **`AGENTS.md`** | Always-on workspace constitution | Kept strictly `< 24 KB` (`< 24,000` bytes) to prevent silent line-boundary truncation. |
| **`.agents/rules/*.md`** | `trigger: always_on` (`testing-strategy-and-hygiene`, `ponytail`), `trigger: glob` (`ontology-studio-learnings`), `trigger: model_decision` (`release-version-and-tagging`) | Progressive disclosure keeps always-on rules comfortably under Antigravity's `20,000`-token aggregate rules budget. |
| **[`.agents/hooks.json`](.agents/hooks.json)** | Deterministic `Stop` lifecycle hook running [`.agents/hooks/test_consolidation_check.py`](.agents/hooks/test_consolidation_check.py) | Automatically prompts for post-big-implementation test consolidation whenever `>= 5` `src/` modules, `>= 500` test LOC, or `>= 10` new test functions change. |
| **`.agents/skills/*/SKILL.md`** | Progressive on-demand workflows (`data-vault-2-modeling`, `open-dv-elephant`, `open-dv-workflow`, `opendv-*`, `ponytail*`) | Only name/description load until activated; load before executing specialized workflows. |

**EGM Spec-Driven Workflow (Apache-2.0):** Load [`.agents/skills/open-dv-elephant/SKILL.md`](.agents/skills/open-dv-elephant/SKILL.md) and [`docs/designs/SITEMAP.md`](docs/designs/SITEMAP.md) before `/egm-brainstorm`, `/egm-draft`, `/egm-review`, `/egm-bootstrap` (use `target_filename="EGM.md"` where human `README.md` exists), or `/egm-drift-report`. Keep WIP scratch in `.dev/docs` (gitignored); commit approved specs under `docs/designs/`.

EGM artifact directory: .dev/docs
