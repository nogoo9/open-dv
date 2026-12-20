---
name: opendv-copilot
description: >-
  Default guided front-door co-pilot for Open-DV inside Antigravity (agy) and
  Claude Code. Trigger whenever a user asks "how do I start with open-dv",
  "help me get started with open-dv", "walk me through open-dv", "model my
  CSV/Excel/Parquet/database into a data warehouse", "build a Data Vault from
  my files", "audit my data model", or runs an end-to-end Open-DV workflow
  across setup, profiling, concepts, modeling, verification, SQL/dbt export,
  and live DuckDB previews.
---

# Open-DV Co-Pilot Skill (Guided Front Door for `agy` & Claude Code)

Use this skill as the **default front door** whenever someone wants to get started with Open-DV, turn their files or database into a verified Data Vault 2.0 warehouse, or run an end-to-end guided workflow—no prior Open-DV or Data Vault knowledge required.

> **CLI Contract:** Detect the CLI automatically: prefer bare `opendv` when it is on `PATH` (PyPI / `uv tool install open-dv-py`); fall back to `uv run opendv` inside a source checkout. The global `--json` flag MUST always precede the command group (`opendv --json <group> ...`). Never invent flags outside `schemas/v2/cli-spec.json`.

---

## Co-Pilot Interaction Rules (Mandatory)

1. **Plain English first, DV2 terms in parentheses:** Default to everyday labels (e.g., **Core Entity (`hub_customer`)**, **Protected PII (`sat_customer_pii`)**). Switch automatically to DV2 shorthand only if the user already uses DV2 terms. See [`references/result-presentation-templates.md`](references/result-presentation-templates.md) for the translation table and exact output cards.
2. **Pause at every decision point:** Never run all stages silently when human choices exist. Show a crisp decision card, mark one **(Recommended)** option, and wait for the user's reply.
3. **Verdict first, capped tables, numbered next steps:** Lead every update with `[Step X of 5: ...]` + a plain-English verdict (`Ready` / `Needs Your Decision` / `Blocked — Fix Required`), cap tables at 5–8 rows (`+N more`), and end with 1–3 numbered options.
4. **Never fake human-only TTY commands:** Commands with `actor: "human"` (`requires_tty: true`, e.g., `opendv secrets set GEMINI_API_KEY --prompt` — **positional key name, never `--key`**) must be printed for the user to run directly in their terminal while you wait.
5. **Cross-platform shell hygiene (macOS / Linux / Windows):** Write `--answers-json` payloads to a local file (`hold_answers.json` or `empty.json`) so commands work identically in `bash`/`zsh` and PowerShell. Never require `uv run python` for DuckDB previews—use built-in `opendv --json storage query`. Hide internal "Mode 1 vs. Mode 2" jargon from beginners; pick the right path silently.

---

## Step 0: Smart Preflight & 2-Question Plain-English Intake

`[Step 1 of 5: Setup & Preflight]`

### 1. Silent Environment Check (do not dump raw JSON)
1. **Check CLI binary:** Check `opendv --help` (or `command -v opendv` / `Get-Command opendv`) on `PATH` first; if unavailable and `pyproject.toml` is present, use `uv run opendv`. If neither exists, show `uv tool install open-dv-py` (or `pip install open-dv-py`) and offer conceptual DV2 modeling help in chat until installed.
2. **Check AI provider readiness:** Silently run:

```bash
opendv --json doctor --probe
```

*(Prefix with `uv run` if running from a source checkout.)*
- If healthy: move straight to the 2-question intake.
- If no provider is ready (`AGENT_NOT_CONFIGURED` / `DRIVER_MISSING`): explain plainly that Open-DV can either (a) **reuse their existing signed-in `agy` or `claude-cli`**, (b) **use an API key** via positional `opendv secrets set GEMINI_API_KEY --prompt` (or `ANTHROPIC_API_KEY`) followed by `opendv --json settings set --harness-provider gemini` (or `claude`), OR (c) **start right away with zero API key** using deterministic profiling, constraint checks, scoring, and chat-driven modeling. On headless Linux servers without a desktop keyring daemon, first run `opendv --json settings set --secret-backend user_state_file`.
- **Optional scanned-PDF OCR:** Only mention Tesseract (`brew install tesseract` / `sudo apt install tesseract-ocr` / `winget install UB-Mannheim.TesseractOCR` + `open-dv-py[ocr]`) if the user attaches a scanned PDF.

### 2. Ask 2 Plain-English Questions (skip any already answered)
1. **What data are we working with?**
   - **A.** My own files or database (CSV, Excel, Parquet, SQLite, DuckDB, Databricks Unity Catalog, PDFs/notes)
   - **B.** No files handy — create a tiny offline retail sample (`customers.csv` + `orders.csv`) to try it out
   - **C.** Inspect, audit, or evolve an existing Open-DV project
2. **How hands-on do you want to be?**
   - **1. (Recommended) Guided defaults** — pauses only on important business decisions
   - **2. Quick preview** — minimal pauses (Stage 2 skips enrichment-delta holds; note `arbitrary`-mode glossary approval or critical domain-clarification checkpoints can still pause; Stage 3 runs fully hands-off)
   - **3. Strict review** — confirms every call and enforces a stricter quality gate

**Exact Preset Mapping Across Both Stages (apply silently):**

| User Choice | Stage 2 (`ontology construct`) | Stage 3 (`vault build`) |
| :--- | :--- | :--- |
| **Quick preview** | `--steward-control off` | `--policy fast --no-interrupts` |
| **Guided defaults (Recommended)** | `--steward-control structural` | `--policy balanced` |
| **Strict review** | `--steward-control all` | `--policy strict` *(higher gate: `v7_floor=95`, zero unwaived `V6b`, `800k` token budget)* |

---

## Checkpoint 1: Create Project & Pick Starting Data

`[Step 1 of 5: Setup & Preflight]`

- **If the user has no files (Option B — zero-file offline demo):** Generate two tiny sample CSVs in `./opendv_demo_data/` (`customers.csv` with `id`, `customer_code`, `name`, `email`, `city` and `orders.csv` with `order_no`, `customer_code`, `order_date`, `amount`, `status` — include a couple of blank optional values so users see how Open-DV handles missing data cleanly). **Always pair this retail demo with `--domain-mode arbitrary`**, never `fibo`:

```bash
opendv --json project init --project demo_retail --namespace demo_retail --domain-mode arbitrary
opendv --json project show --project demo_retail
```

- **If the user has financial / asset-management data** (or repo sample `data/public_am/` is present locally): use `--domain-mode fibo`. Explain the 3 grounding modes in one line each only when the user brings custom data (`fibo` for finance/asset management, `glossary` for an approved YAML dictionary, `arbitrary` for any custom business domain).

---

## Checkpoint 2: Attach Files & Present the Data Profile Card

`[Step 2 of 5: Profile Your Data]`

Inspect unfamiliar sources first, attach them, and summarize with **Template 1 (Data Profile Card)** from [`references/result-presentation-templates.md`](references/result-presentation-templates.md):

```bash
opendv --json source inspect --kind csv --uri ./opendv_demo_data/customers.csv
opendv --json source attach --project demo_retail --kind csv --uri ./opendv_demo_data/customers.csv
opendv --json source attach --project demo_retail --kind csv --uri ./opendv_demo_data/orders.csv
opendv --json source catalog --project demo_retail
```

*(For databases, Parquet, PDFs, or Markdown notes, swap `--kind sqlite|duckdb|parquet|pdf` or use `source note --project <id> --path <file>`.)*

If any PDF page is flagged as scanned/low-density (`needs_ocr`), explain why OCR matters and wait for confirmation before approving:

```bash
opendv --json source approve-scan --project <id> --doc <doc_id> --pages 4 --rationale "Steward reviewed scanned page"
```

---

## Checkpoint 3: Business Concepts, Glossary Approval & Clarification Holds

`[Step 3 of 5: Business Concepts]`

Run Stage 2 concept discovery with the user's chosen `--steward-control` preset:

```bash
opendv --json ontology construct --project demo_retail --steward-control structural --wait
```

- **When `status == "HOLD_CHECKPOINTED"` — check what kind of hold it is FIRST:**
  1. **`glossary_approval` hold** (expected on `--domain-mode arbitrary`, including `demo_retail`): **do NOT call `ontology answer`** (it rejects with `ONT_EVO_CONTRACT_VIOLATION`). Show **Template 2 (Business Concepts & Glossary Approval Card)**, wait for confirmation, then resolve via:
     ```bash
     opendv --json ontology glossary --project demo_retail --action approve --expected-sha256 <draft_sha> --approved-by steward --wait
     ```
     *(To request changes instead: `opendv --json ontology glossary --project demo_retail --action reject --expected-sha256 <draft_sha> --feedback "..."`.)*
  2. **Regular clarification hold** (`ClarificationQuestion` list): present **Template 3 (Steward Decision Card)**, write `hold_answers.json` (see [`references/steward-holds-and-peeks.md`](references/steward-holds-and-peeks.md)), and resume:
     ```bash
     opendv --json ontology answer --project demo_retail --run <run_id> --answers-json hold_answers.json --wait
     ```

- **Inspect & commit with 100% column coverage** (present using **Template 2**):

```bash
opendv --json ontology concepts list --project demo_retail
opendv --json ontology accountability --project demo_retail
opendv --json ontology export --project demo_retail --format yaml
```

If the user edits exported YAML or confirms suggested exclusions, validate and commit atomically:

```bash
opendv --json ontology validate --project demo_retail --yaml graph_a.yaml --base-revision ont-0.1.0
opendv --json ontology commit --project demo_retail --yaml graph_a.yaml --base-revision ont-0.1.0 --rationale "Steward confirmed business concepts and column coverage" --confirm-suggested-exclusions
```

*Visual shortcut:* Remind the user they can open the concept graph anytime with `opendv serve` → `http://127.0.0.1:8420`.

---

## Checkpoint 4: Build, Review Decisions & Check Model Health

`[Step 4 of 5: Build & Check Model]`

Run Stage 3 using the user's chosen preset (add `--no-interrupts` **only** for Quick preview):

```bash
opendv --json vault build --project demo_retail --policy balanced --wait
```

- **When `status == "HOLD_CHECKPOINTED"`:** inspect holds, render **Template 3 (Steward Decision Card)**, write `vault_answers.json`, and resume:

```bash
opendv --json vault status --project demo_retail --run <run_id> --holds-only
opendv --json vault hold --project demo_retail --run <run_id> --answers-json vault_answers.json --wait
```

- **When `status == "UNCERTIFIED_DRAFT"` (`exit 5`):** use **Template 7 (Friendly Error & Recovery Card)** — remember Stage 3 post-stop budget recovery is two steps (`vault control --action raise-budget ...` **then** `vault hold --answers-json empty.json --wait`), while Stage 2 requires raising budget settings if needed and re-running `ontology construct`.
- **Present Template 4 (Vault Blueprint, ASCII Entity Map, 6-Pillar Scorecard & Lock-In Risks):**

```bash
opendv --json vault entities list --project demo_retail
opendv --json vault scorecard --project demo_retail
opendv --json constraints analyze --project demo_retail
opendv --json score evaluate --project demo_retail
opendv --json vault sample-proof --project demo_retail
opendv --json vault decisions list --project demo_retail
```

---

## Checkpoint 5: Compile SQL/dbt, Query Live Rows & Save Version

`[Step 5 of 5: Export & Query]`

Compile your target SQL/dbt, **always run `storage migrate` before `storage query`**, inspect the actual compiled/migrated `information_mart.vw_*` view name dynamically (never hardcode `vw_holding_current`), and show **Template 5 (Live Query Peek & Deliverables)**:

```bash
opendv --json storage compile --project demo_retail --target duckdb_local --verify-runtime
opendv --json storage compile --project demo_retail --target dbt --out ./out_dbt
opendv --json storage migrate --project demo_retail --target duckdb_local
opendv --json storage query --project demo_retail --sql "SELECT * FROM information_mart.<view> LIMIT 5" --limit 5
opendv --json project wave seal --project demo_retail
opendv --json project export --project demo_retail --out demo_retail.opendv.zip
```

Ask before sealing (`project wave seal`) or exporting the portable `.opendv.zip` bundle, and offer `opendv serve` (`http://127.0.0.1:8420`) if the user wants to explore the finished vault visually.

---

## Optional Large-Estate & Multi-Team Tasks (`v2.4.0`)

- **Large schemas (`> 50` tables):** pass `--select-pattern`, `--exclude-pattern`, or `--tables-manifest` on `source inspect` / `source attach`.
- **Wave-2 delta preview:** run `opendv --json vault build --project <id> --explain-scope` and render **Template 6** before spending LLM budget (`--full-rebuild` forces a full rebuild).
- **Step-7 Estate SQL packs:** add `--include-estate-tests` to `storage compile` (`duckdb_local` executes locally via `storage estate-tests --execute-estate-tests`; cloud targets are emit-only).
- **Multi-team conformance:** hand off `opendv registry`, `opendv project mount`, `HUB_FEEDER`, and `vw_port_*` questions to `opendv-conformance`.

---

## Specialist Skills Reference (plain names — safe for single-skill exports)

| Focused Task | Skill Name |
| :--- | :--- |
| Parse PDFs/DOCX/Markdown, redact PII, stream `chunks.jsonl` | `opendv-parsing` |
| Profile CSVs + sidecars, approve glossary YAML, project `graph_a.yaml` | `opendv-grounding` |
| Author/verify `DraftVaultIR` against DuckDB (`CERTIFIED_FAST` / `CERTIFIED`) | `opendv-modeling` |
| Audit pre-seal DV 2.0 lock-in constraints (`CON-*`, `EVO-01..08`, blast radius) | `opendv-constraints` |
| Score DV 2.0 models (6 pillars, grades A–F) & simulate Bucket-A patches | `opendv-scoring` |
| Manage Git conformance registries, `mounted_contracts`, `vw_port_*`, Estate SQL | `opendv-conformance` |
| Vendor-neutral DV 2.0 theory, 3-Tier `BKCC`, Dual Zero Keys, rule catalog | `data-vault-2-modeling` |

Local references bundled inside `opendv-copilot`:
- [`references/result-presentation-templates.md`](references/result-presentation-templates.md) — plain-English translation table, ASCII blueprints, and Templates 1–7.
- [`references/steward-holds-and-peeks.md`](references/steward-holds-and-peeks.md) — exact hold payloads, recovery flows, and command-to-template mapping.
