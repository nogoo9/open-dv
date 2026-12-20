# Open-DV V2 Q&A Knowledge Index & Authoritative Grounding Map

When answering questions about **Open-DV V2**, run `opendv_workflow.py search-docs --query "<terms>" --limit 8 --output <out.json>` first and cite the exact files, schemas, or line numbers rather than answering from memory.

---

## 1. Quick Topic-to-Source Index (in `open-dv`)

| Question Domain | Authoritative Repo Source(s) |
| :--- | :--- |
| **Clean-Sheet V2 Architecture, 5-Layer DAG, `ProjectStore`, `ErrorCode`s** | `docs/designs/v2-clean-sheet-architecture.md`, `docs/designs/project-state-component.md`, `src/opendv/`, `schemas/v2/error-codes.json` |
| **Visual Design Tokens, WCAG 2.1 AA Contrast, 4-Stage UI** | `DESIGN.md`, `docs/designs/app-e2e-experience-redesign.md`, `docs/designs/v2-workbench-ui-design.md`, `web/src/styles/tokens.css`, `apps/opendv-website/src/styles/tokens.css` |
| **Unified `opendv` CLI (`119` subcommands across `17` entries) & REST/SSE OpenAPI Contract** | `docs/16-cli-reference.md`, `schemas/v2/cli-spec.json`, `schemas/v2/openapi.json` |
| **Enterprise 100k-Table Scaling, Merkle Storage & Conformance Federation (`v2.4.0`)** | `docs/designs/enterprise-100k-table-scaling.md`, `docs/components/conformance/{README,user-guide,contributor-guide}.md`, `registry` / `project mount` |
| **Discovery & Grounding Scenarios (`SCEN-01..09`) & PII Isolation** | `docs/29-discovery-grounding-and-evolution-scenarios.md`, `tests/parity/test_v2_scenarios_registry.py` |
| **Enterprise DV 2.0, 3-Loop CEGAR, `VaultSchemaIR v2.0`, Horizon Critic** | `docs/30-enterprise-dv2-modeling-and-loop-engineering.md`, `docs/31-v2-e2e-requirements-gaps-and-uat-spec.md` |
| **4-Stage Workbench User Walkthrough, Glossary & 20-Scenario Playbook** | `docs/32-v2-user-experience-and-scenario-guide.md`, `docs/guide/ontology-lifecycle-glossary.md`, `examples/v2_asset_management/README.md` |
| **DV 2.0 Math, Length-Prefixed Hashing (`Alg A.5`), `INV/EVO/AP` Rules** | `docs/DV2_AGENT_REFERENCE_GUIDE.md`, `docs/01-core-modelling-spec.md`, `docs/02-schema-stability-and-evolution.md`, `docs/05-elm-calculus-and-reference-algorithms.md` |
| **Hardening Invariants (JCS, SQLite WAL, ACLs, Zip Guard, SSE, Token Budget)** | `AGENTS.md`, `CLAUDE.md`, `.agents/rules/ontology-studio-learnings.md` |
| **EGM Spec Index & Historical V1 Supersession Ledger** | `docs/designs/SITEMAP.md` |

---

## 2. Core Open-DV V2 Architectural Facts & Frequently Asked Answers

- **4-Stage Workbench Track (`Project Hub` + `/projects/:id/{setup,concepts,vault,export}`):**
  1. **Project Hub (`/projects/:id`)**: Create/seed/import project state (`.opendv/projects/<id>/project.sqlite`, `starter_packs`, `.opendv.zip`) and inspect Day-2 wave freshness (`FreshnessEnvelope`).
  2. **Stage 1 (`Setup & Data` · `/setup`)**: Async multi-file upload queue, eager local Tesseract OCR (`OcrPageReceipt`), harmonized `Sources` + paginated `Catalog`, and `ConnectorAdapter` SPI + SSRF/PII checks (`document_map.json`).
  3. **Stage 2 (`Business Concepts` · `/concepts`)**: Run `"document_scan"` structured-anchored enrichment (`Checks 1–6` contradictions, `--steward-control`), Ask FIBO Q&A (`FIBO Pack v2` `2,240` classes, `>= 0.65` Path A vs. Path B1 empirical/doc span), inspect visual glossary + inline `TermHint`, reconcile `100%` column accountability, and edit/commit CAS `36`-op `OntologyDelta`s.
  4. **Stage 3 (`Vault Model & Proof` · `/vault`)**: Execute the 3-Loop CEGAR `VaultSchemaIR v2.0` builder with live `ModelingProgressPayload`, read-only candidate `/preview`, **`Budget Meter`** (`Turns · Tokens · Active Seconds`), **`Guided ⇄ Observatory`** toggle, generalized interrupts (`V8` Horizon Critic), and durable Steward `Decisions` (`core.modeling_decision`, `opendv vault decisions`).
  5. **Stage 4 (`Compile & Export` · `/export`)**: Compile/migrate/regenerate across `11` targets (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`), execute guarded read-only queries, explicitly seal waves, and export `.opendv.zip`.
- **Supporting Workspace Surfaces:** `Run Explorer` (`/projects/:id/runs` — attempt diffs, budget controls, SSE logs), `Guide` (`/guide?tab=intro|whitepaper|glossary` — offline docs & `docs/guide/ontology-lifecycle-glossary.md`), and `Settings` (`/settings` — Tier-1/Tier-2 harness readiness, `stage1_max_concurrency`, `CegarPolicy`, user-global `KeyringSecretStore`, workspace trust, MCP servers).
- **Zero-SQL `VaultSchemaIR v2.0` (`OBJ-01`):** LLM agents never author SQL DDL/DML; physical SQL and orchestrator artifacts emit deterministically in `src/opendv/storage/emitters/`.
- **Canonical Hashing (`Algorithm A.5`) & Dual Zero Keys:** Hubs seed Unknown (`'-1'` -> `'0'*64`) and Not-Applicable (`'-2'` -> `'f'*64`), Satellites seed Ghost Records (`'0'*64 @ 1900-01-01T00:00:00Z`), and multi-part keys concatenate as `<octet_len>:<val>` with null token `'-1:^^'`.
- **Common Error Codes (`schemas/v2/error-codes.json`, `36` closed codes):**
  - Exit **`40`** on `opendv serve`: Loopback-only security guard (`D18`) — pass `--host 127.0.0.1` or explicit `--allow-remote-unauthenticated`.
  - HTTP **`422 AGENT_NOT_CONFIGURED`**: No real LLM harness (`agy`, `claude-cli`, `claude`, `gemini`) configured/authenticated (`D28` — zero UI deterministic mock fallback); synchronous errors, `ProviderReadinessRecord`, and `DoctorResponse` attach structured `remediation` (`actor: "agent"` vs `actor: "human"`, `requires_tty: true`).
  - HTTP **`409 PROJECT_JOB_ACTIVE`**: Another active ontology/vault run holds the project lock.
  - HTTP **`409 REVISION_CONFLICT`**: Stale `base_revision_id` OCC commit; inspect server ontology before rebasing.
  - HTTP **`202 UNCERTIFIED_DRAFT`** (CLI exit **`5`** `HOLD_OR_UNCERTIFIED`): Async run stopped at `HarnessBudget` or `K_max` ceiling with an uncertified draft; inspect in `Run Explorer` or raise limits via `opendv ontology control --action raise-budget` / `opendv vault control --action raise-budget`.
