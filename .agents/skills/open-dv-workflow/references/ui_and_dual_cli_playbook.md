# Open-DV V2 Web Workbench & Unified `opendv` CLI Playbook

Use this guide whenever driving the **4-Stage Claude WCAG 2.1 AA Web Workbench** (`http://127.0.0.1:8420`, `web/`), the unified **`uv run opendv`** CLI (`118` subcommands across `17` entries — running in-process or remotely via `--api-url http://127.0.0.1:8420`), or **`uv run opendv mcp serve`**.

---

## 1. Server Launch & Loopback Security Guard (`D18`)

| Mode | Command | Behavior |
| :--- | :--- | :--- |
| **Loopback Open Access (Default)** | `uv run opendv serve --host 127.0.0.1 --port 8420` | Zero login/token/CSRF prompts on loopback; `Host`/`Origin` anti-rebinding checks active. |
| **Fail-Closed Remote Guard** | `uv run opendv serve --host 0.0.0.0 --port 8420` | Fails closed with exit code **`40`** unless explicitly overridden. |
| **Explicit Unauthenticated Remote** | `uv run opendv serve --host 0.0.0.0 --port 8420 --allow-remote-unauthenticated` | Loud CLI warning + visible remote unauthenticated indicator in the Web UI. |

Web routes:
- `http://127.0.0.1:8420/` & `/projects/:id` — **Projects Landing** & Day-2 **Project Hub**
- `http://127.0.0.1:8420/projects/:id/setup` — **Stage 1 · Setup & Data** (upload queue, local OCR, harmonized Sources & Catalog)
- `http://127.0.0.1:8420/projects/:id/concepts` — **Stage 2 · Business Concepts** (`"document_scan"`, visual glossary, CodeMirror YAML, `100%` column accountability, `TermHint`)
- `http://127.0.0.1:8420/projects/:id/vault` — **Stage 3 · Vault Model & Proof** (`Guided ⇄ Observatory`, `5-Zone Z0–Z4`, live `/preview`, `Decisions` tab, **`Budget Meter`**)
- `http://127.0.0.1:8420/projects/:id/export` — **Stage 4 · Compile & Export** (`11` targets, Wave Seal, local DuckDB runner, `.opendv.zip`)
- `http://127.0.0.1:8420/projects/:id/runs` — **Run Explorer** (attempt diffs, SSE logs, budget & Horizon Critic controls)
- `http://127.0.0.1:8420/guide?tab=intro|whitepaper|glossary` — **Guide** (offline Introduction, Technical Whitepaper, Ontology Lifecycle Glossary)
- `http://127.0.0.1:8420/settings` — **Settings** (harness provider, `stage1_max_concurrency`, `CegarPolicy`, OS keyring secrets, trusted workspaces, MCP servers)

---

## 2. Configuring Harnesses, Policies & Secrets (`Settings` / CLI)

- **Web Workbench:** Open **Settings** (`/settings`) to review per-provider Tier-1/Tier-2 readiness cards and run **Test** probes, pick `harness_provider` (`agy`, `claude-cli`, `claude`, `gemini`), configure `<datalist>` model overrides, `cegar_policy`, `v7_critic_tier`, `dbt_sql_dialect`, add/revoke trusted workspace roots, manage connection profiles, and store API keys securely in user-global OS keyring (`KeyringSecretStore`).
- **Unified CLI:**
  ```powershell
  uv run opendv --json doctor --check-agents --check-mcp
  uv run opendv --json doctor --probe
  uv run opendv --json settings show
  uv run opendv settings set --harness-provider agy --cegar-policy balanced --v7-critic-tier FRONTIER_CRITIC
  uv run opendv settings models --provider claude-cli
  uv run opendv settings profile list
  uv run opendv project settings show --project <id>
  uv run opendv project settings set --project <id> --cegar-policy strict
  uv run opendv settings trust-workspace --path C:\path\to\workspace
  uv run opendv secrets set ANTHROPIC_API_KEY --prompt
  ```
- **Rule:** Both UI and production CLI paths are strictly Agent-only (`422 AGENT_NOT_CONFIGURED` if unconfigured); deterministic execution applies only to schema profiling, symbolic `V1–V6` verifiers, and Step 7 dialect emitters.
- **Remediation Actions:** Read `remediation.summary` and `remediation.actions` from `ProblemDetails` or `DoctorResponse`; execute `actor: "agent"` (`requires_tty: false`) commands directly and surface `actor: "human"` (`requires_tty: true`) commands verbatim for the human operator (never faking interactive logins or passing raw secrets on CLI args).

---

## 3. Stage-by-Stage Cross-Surface Parity (`4-Stage Workbench` + Explorers + Export)

| Stage / Tab | Web Workbench (`:8420`) | Unified `uv run opendv` CLI *(append `--api-url http://127.0.0.1:8420` for server mode)* |
| :--- | :--- | :--- |
| **Landing & Stage 1 · Setup & Data** | Initialize/import project, enqueue multi-file uploads (`upload_ingest`), bind keyring secrets, run local Tesseract OCR, browse paginated `Catalog` & document pages | `uv run opendv project init --project <id> --namespace <ns> --starter-pack <pack>` · `source attach` · `source note` · `source catalog` · `source jobs list` · `source approve-scan` · `secrets set` |
| **Stage 2 · Business Concepts** | Run `"document_scan"` + agentic grounding, resolve Phase-A glossary holds & contradiction cards (`Checks 1–5`), hover `TermHint`, edit CodeMirror YAML/visual glossary, reconcile `100%` column accountability, commit `Graph A` | `uv run opendv ontology construct --project <id> --discovery-mode incremental_new --steward-control structural --wait` · `ontology docs --action sections --doc <path>` · `ontology fibo-qa` · `ontology glossary` · `ontology answer` · `ontology validate --project <id> --yaml <file>` · `ontology commit` |
| **Stage 3 · Vault Model & Proof** | Launch 3-Loop CEGAR build (`fast`, `balanced`, `strict`, `symbolic_only`), switch `Guided ⇄ Observatory`, watch live `/preview`, resolve generalized interrupts, manage `Decisions` tab (`MODELING_DECISION`) & Horizon Critic, inspect `Model Score` / `Constraints` & `<= 150`-node LOD canvas, watch **`Budget Meter`** | `uv run opendv vault build --project <id> --explain-scope` · `vault build --project <id> --policy balanced [--full-rebuild] [--seal] --wait` · `vault verify` · `vault decisions list` · `vault hold` · `vault waive` · `vault horizon` · `vault control` |
| **Stage 4 · Compile & Export** | Compile/migrate/regenerate across `11` targets (`duckdb_local`, `databricks_uc`, `snowflake`, `postgres`, `bigquery`, `sqlserver_fabric`, `redshift`, `clickhouse`, `iceberg`, `parquet`, `dbt`), emit/run Estate Verification SQL packs, run read-only SQL, seal wave, export streaming `.opendv.zip` | `uv run opendv storage compile --project <id> --target duckdb_local --verify-runtime [--include-estate-tests]` · `storage estate-tests --project <id> --target duckdb_local --execute-estate-tests` · `storage migrate [--seal]` · `storage query --project <id> --sql "SELECT ..."` · `registry {init,status,verify,propose}` · `project mount {add,list,upgrade,diff}` · `project wave seal` · `project export --project <id> --out bundle.opendv.zip` |
| **Run Explorer, Guide & Skills** | Inspect SSE attempt timeline/diffs in **Run Explorer**, read offline tabs in **Guide** (`/guide?tab=intro\|whitepaper\|glossary`) | `uv run opendv vault logs --project <id> --run <rid> --since-seq 0 --limit 200` · `skills list` · `opendv mcp serve --transport stdio --profile project\|state\|parsing\|analysis\|all --capability read_only --project <id>` |
