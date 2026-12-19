---
name: opendv-copilot
description: >-
  Guided pure-CLI Open-DV V2 co-pilot workflow for Antigravity (agy) and
  Claude Code: covers open-dv-py installation, skill export, doctor preflight,
  interactive project creation, attaching structured and unstructured files,
  resolving Stage 2 ontology Clarification Holds, handling Stage 3 DV 2.0
  Steward Interrupts, compiling DuckDB/dbt SQL, peeking at live query results,
  and routing stateless Mode-1 tasks to the 7 specialist Open-DV skills.
---

# Open-DV Co-Pilot Skill (`agy` / Claude Code Pure-CLI Guide)

Use this skill when a user wants an external coding agent (`agy` or Claude Code) to **guide them interactively through a managed Mode-2 Open-DV project** from installation and file attachment through Ontology Discovery, Clarification Holds, Data Vault 2.0 Modeling, Steward Interrupts, SQL/dbt compilation, and result peeks—all purely from the terminal.

> **CLI Contract:** `--json` is a global flag and MUST precede the command group (`uv run opendv --json <group> ...` or `opendv --json <group> ...` when installed globally). Never pass Mode-1 stateless flags to Mode-2 managed commands, and never invent flags outside `schemas/v2/cli-spec.json`.

---

## Co-Pilot Interaction Rules (Mandatory)

1. **Pause at every Steward Checkpoint:** Never run Stages 1–4 silently end-to-end when human choices exist. At every `HOLD_CHECKPOINTED` pause, policy choice, or scanned PDF gate, summarize options cleanly and **wait for the user's answer**.
2. **Present concise Markdown tables, not raw JSON walls:** Summarize Catalog profiles, Hold evidence rows, `Z0–Z4` entity counts, Scorecard gates, and DuckDB query rows in clean Markdown tables so the user can read and decide immediately.
3. **Never fake human-only TTY commands:** Commands with `actor: "human"` (`requires_tty: true`, e.g., `opendv secrets set --key ... --prompt`) cannot be automated by the agent—print the exact command for the user and pause until they finish.
4. **Cross-platform Shell, Keyring & `uv run` hygiene (macOS / Linux / Windows):** Write `--answers-json` payloads to a local file (`hold_answers.json`) so commands work identically in `bash`/`zsh` and PowerShell, and always run `uv run python` (never bare system `python`) when invoking DuckDB or JSON/YAML helpers. On headless Linux servers without a desktop keyring daemon, switch secret storage to `uv run opendv --json settings set --secret-backend user_state_file`.

---

## Step 0: Installation, Skill Export & Provider Preflight

Guide a first-time user through setup, or verify an existing environment first:

```bash
# 1. Install open-dv-py from PyPI (for scanned PDFs, add [ocr] + Tesseract via brew/apt/winget)
uv tool install open-dv-py

# 2. Export all 8 Open-DV skills into your coding agent's skills folder
uv run opendv skills export --target agents --force
uv run opendv skills export --target claude --force
# Optional global install (macOS/Linux: "$HOME/.agents/skills" or "$HOME/.claude/skills";
# Windows PowerShell: "$env:USERPROFILE\.agents\skills" or "$env:USERPROFILE\.claude\skills")

# 3. Verify CLI health, harnesses (agy, claude-cli, claude, gemini), and provider readiness
uv run opendv --json doctor --probe
```

- **Keyring / Secrets across OS:** Open-DV uses macOS Keychain, Linux Secret Service, or Windows Credential Manager by default. On headless Linux containers/SSH hosts with no Secret Service daemon, run `uv run opendv --json settings set --secret-backend user_state_file` before `secrets set`.
- **Optional scanned-PDF OCR:** Install system Tesseract (`brew install tesseract` on macOS, `sudo apt install tesseract-ocr` on Debian/Ubuntu, or `winget install UB-Mannheim.TesseractOCR` on Windows) alongside `open-dv-py[ocr]`.

If `doctor --probe` reports missing provider auth (`PROBLEM` / `remediation.actions`):
- **API-key harness (fast, avoids nested CLI spawning inside `agy`/`claude`):** Have the human run `opendv secrets set GEMINI_API_KEY --prompt` (or `ANTHROPIC_API_KEY`) in a TTY, then configure `uv run opendv --json settings set --harness-provider gemini` (or `claude`).
- **Existing CLI harness (uses signed-in CLI quota):** `uv run opendv --json settings set --harness-provider agy` (or `claude-cli`).

---

## Checkpoint 1: Create Project & Pick Grounding Mode (`project init`)

Explain the 3 `--domain-mode` options in one line each (`fibo` for financial/asset-management packs, `glossary` for an approved enterprise YAML vocabulary, `arbitrary` for cold-start discovery on custom domains) and ask the user to confirm Project ID, namespace, and mode before running:

```bash
uv run opendv --json project init --project am_copilot --namespace asset_management --domain-mode fibo
uv run opendv --json project show --project am_copilot
```

---

## Checkpoint 2: Attach Structured & Unstructured Sources + Preview Catalog

Always inspect unfamiliar sources with `source inspect` first, then attach tables and documents (PDFs/Markdown/notes) and present the resulting **Catalog** table (rows, columns, PII tags, and any `needs_ocr` / scanned PDF pages):

```bash
uv run opendv --json source inspect --kind sqlite --uri data/public_am/am_sec_treasury_ibor.sqlite
uv run opendv --json source attach --project am_copilot --kind sqlite --uri data/public_am/am_sec_treasury_ibor.sqlite
uv run opendv --json source attach --project am_copilot --kind parquet --uri data/public_am/am_esg_stewardship_proxy.parquet
uv run opendv --json source attach --project am_copilot --kind pdf --uri data/public_am/am_custody_and_voting_guide.pdf
uv run opendv --json source note --project am_copilot --path data/public_am/am_stewardship_domain_notes.md
uv run opendv --json source catalog --project am_copilot
```

If any PDF page is flagged as scanned/low-density, ask the user before approving OCR extraction:

```bash
uv run opendv --json source approve-scan --project am_copilot --doc doc_custody --pages 4 --rationale "Steward reviewed scanned proxy voting appendix"
```

---

## Checkpoint 3: Ontology Discovery, Clarification Holds & Graph A Commit

Launch Step 4 discovery with `--wait`:

```bash
uv run opendv --json ontology construct --project am_copilot --wait
```

- **When `status == "HOLD_CHECKPOINTED"`:** **STOP.** Present each `ClarificationQuestion` (including sample-row evidence, collision risk, and your recommended option), wait for the user's decision, write `hold_answers.json` (see [Steward Holds & Peeks](references/steward-holds-and-peeks.md)), and resume:

```bash
uv run opendv --json ontology answer --project am_copilot --run run_123 --answers-json hold_answers.json --wait
```

- **Inspect & verify 100% column coverage before modeling:**

```bash
uv run opendv --json ontology concepts list --project am_copilot
uv run opendv --json ontology accountability --project am_copilot
uv run opendv --json ontology export --project am_copilot --format yaml
```

If the user tweaks exported YAML (or needs suggested exclusions confirmed), validate and commit atomically with optimistic concurrency (`--base-revision`):

```bash
uv run opendv --json ontology validate --project am_copilot --yaml graph_a.yaml --base-revision ont-0.1.0
uv run opendv --json ontology commit --project am_copilot --yaml graph_a.yaml --base-revision ont-0.1.0 --rationale "Steward confirmed BKCC scopes and column coverage" --confirm-suggested-exclusions
```

---

## Checkpoint 4: Data Vault 2.0 Build, Steward Interrupts & Verification Peeks

Ask the user which `--policy` to use (`balanced` recommended, `strict`, or `fast`) and launch Step 6 **without** `--no-interrupts` so interactive Steward Interrupts pause cleanly on ambiguous P1–P4 design choices:

```bash
uv run opendv --json vault build --project am_copilot --policy balanced --wait
```

- **When `status == "HOLD_CHECKPOINTED"`:** **STOP.** Inspect open holds, show the user each modeling option (e.g., survivorship priority, Effectivity Satellite `esat_*` vs. `t_lnk_*`, `ref_*` demotion, or V6b waiver), wait for their choice, write `vault_answers.json`, and resume:

```bash
uv run opendv --json vault status --project am_copilot --run run_456 --holds-only
uv run opendv --json vault hold --project am_copilot --run run_456 --answers-json vault_answers.json --wait
```

- **Peek at verification & row-level proof results** (summarize into a clean Z0–Z4 + Scorecard table):

```bash
uv run opendv --json vault entities list --project am_copilot
uv run opendv --json vault scorecard --project am_copilot
uv run opendv --json constraints analyze --project am_copilot
uv run opendv --json score evaluate --project am_copilot
uv run opendv --json vault sample-proof --project am_copilot
uv run opendv --json vault decisions list --project am_copilot
```

---

## Checkpoint 5: Compile SQL/dbt, Materialize DuckDB, Peek Live Rows & Seal

Compile targets, materialize into `duckdb_local`, run a read-only SQL peek against `information_mart`, and ask the user before sealing the wave or exporting `.opendv.zip`:

```bash
uv run opendv --json storage compile --project am_copilot --target duckdb_local --verify-runtime
uv run opendv --json storage compile --project am_copilot --target dbt --out ./out_dbt
uv run opendv --json storage migrate --project am_copilot --target duckdb_local
uv run opendv --json storage query --project am_copilot --sql "SELECT * FROM information_mart.vw_holding_current LIMIT 5" --limit 5
uv run opendv --json project wave seal --project am_copilot
uv run opendv --json project export --project am_copilot --out am_copilot.opendv.zip
```

---

## Optional Enterprise Scaling & Federation (`v2.4.0`)

For large estates (`> 50` tables) or multi-team projects:
- **Source selection filters:** pass `--select-pattern`, `--exclude-pattern`, or `--tables-manifest` on `source inspect` / `source attach` to scope large schemas.
- **Wave-2 delta preview:** run `uv run opendv --json vault build --project <id> --explain-scope` before spending LLM budget (`--full-rebuild` forces a clean-slate rebuild).
- **Step-7 Estate SQL packs:** add `--include-estate-tests` to `storage compile` (`duckdb_local` executes locally via `storage estate-tests --execute-estate-tests`; cloud targets are emit-only).
- **Multi-team conformance:** route `opendv registry`, `opendv project mount`, `HUB_FEEDER`, and `vw_port_*` questions to [`opendv-conformance`](../opendv-conformance/SKILL.md).

---

## Specialist Skills Router (Stateless Mode 1 & DV 2.0 Reference)

Route focused, stateless tasks (zero `.opendv/` writes) directly to the matching specialist skill:

| Task | Specialist Skill |
| :--- | :--- |
| Parse PDFs/DOCX/Markdown, enforce `MODEL_EGRESS` redaction, stream `chunks.jsonl` | [`opendv-parsing`](../opendv-parsing/SKILL.md) |
| Profile CSVs + sidecars, validate/approve glossary YAML, project `graph_a.yaml` | [`opendv-grounding`](../opendv-grounding/SKILL.md) |
| Author/verify `DraftVaultIR` against DuckDB (`exit 5` -> `exit 0` `CERTIFIED_FAST`) | [`opendv-modeling`](../opendv-modeling/SKILL.md) |
| Audit pre-seal DV 2.0 lock-in constraints (`CON-*`, `EVO-01..08`, blast radius) | [`opendv-constraints`](../opendv-constraints/SKILL.md) |
| Evaluate 6-pillar DV 2.0 quality scores (`--min-score`) & simulate Bucket-A patches | [`opendv-scoring`](../opendv-scoring/SKILL.md) |
| Manage Git conformance registries, copy-on-pin `mounted_contracts`, `vw_port_*`, and Estate SQL packs | [`opendv-conformance`](../opendv-conformance/SKILL.md) |
| Vendor-neutral DV 2.0 theory, 3-Tier BKCC, Dual Zero Keys, and rule catalog | [`data-vault-2-modeling`](../data-vault-2-modeling/SKILL.md) |
| Hold answer JSON format, compact table templates & Windows shell tips | [`steward-holds-and-peeks.md`](references/steward-holds-and-peeks.md) |
