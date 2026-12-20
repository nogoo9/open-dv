# Steward Holds, Recovery Flows & Command-to-Template Map

Use this reference during an `opendv-copilot` session whenever a run pauses (`HOLD_CHECKPOINTED` / `UNCERTIFIED_DRAFT`) or when mapping CLI JSON output to [`result-presentation-templates.md`](result-presentation-templates.md).

> **CLI Binary Rule:** Use bare `opendv` when installed on `PATH`, or prefix with `uv run` inside a source checkout. Always place `--json` **before** the command group.

---

## 1. Command → Presentation Template Map

| Stage / Task | Real CLI Command(s) | Render Using |
| :--- | :--- | :--- |
| Preflight | `opendv --json doctor --probe` | Silent check (use **Template 7** only if blocked) |
| Stage 1 Data Profile | `opendv --json source catalog --project <id>` | **Template 1** (Data Profile Card) |
| Stage 2 Concepts & Coverage | `opendv --json ontology concepts list --project <id>` + `ontology accountability --project <id>` | **Template 2** (Concepts & Coverage Bar) |
| Stage 2 Glossary Approval Hold | `opendv --json ontology glossary --project <id> --action approve\|reject ...` | **Template 2** (Glossary Approval Card) |
| Stage 2 Clarification Hold | Read questions from `HOLD_CHECKPOINTED` JSON output of `ontology construct --wait` / `ontology answer --wait` | **Template 3** (Steward Decision Card) |
| Stage 3 Clarification Hold | `opendv --json vault status --project <id> --run <run_id> --holds-only` | **Template 3** (Steward Decision Card) |
| Stage 3 Blueprint & Health | `vault entities list` + `vault scorecard` + `constraints analyze` + `score evaluate` | **Template 4** (ASCII Map, Scorecard & Risks) |
| Stage 3 Executive Brief *(optional)* | `opendv --json score brief --project <id>` | Attach summary bullets below **Template 4** |
| Wave-2 Delta Scope Preview | `opendv --json vault build --project <id> --explain-scope` | **Template 6** (Delta Scope Card) |
| Stage 4 Live Query Peek | `storage compile --target duckdb_local --verify-runtime` → `storage migrate --target duckdb_local` → `storage query` | **Template 5** (Live Query Peek & Deliverables) |
| Errors & Stopped Runs | `AGENT_NOT_CONFIGURED`, `DRIVER_MISSING`, `UNCERTIFIED_DRAFT`, `VERIFICATION_GATE_FAILED`, `INTERNAL_SERVER_ERROR` | **Template 7** (Friendly Error & Recovery Card) |

---

## 2. Resolving Stage 2 `HOLD_CHECKPOINTED` Runs

Check whether the paused hold is **`glossary_approval`** or a normal **clarification hold** before running any command:

### A. `glossary_approval` Hold (common on `--domain-mode arbitrary`)
**Do NOT call `ontology answer`** — it rejects glossary holds with `ONT_EVO_CONTRACT_VIOLATION` (`exit 2`). Show **Template 2**, wait for the user's decision, then approve or reject using the draft SHA-256 from the hold payload:

```bash
opendv --json ontology glossary --project demo_retail --action approve --expected-sha256 <draft_sha> --approved-by steward --wait
```

To request edits instead:

```bash
opendv --json ontology glossary --project demo_retail --action reject --expected-sha256 <draft_sha> --feedback "Refine order key definition"
```

### B. Regular Clarification Hold (`ClarificationQuestion` list)
Write a flat JSON map (`hold_answers.json`) mapping each `question_id` to the chosen option string:

```json
{
  "q-filer-bk": "SPLIT_SCOPED_BKCC",
  "q-p3-esat": "ATTACH_ESAT"
}
```

Present **Template 3**, wait for confirmation, write the file, and resume:

```bash
opendv --json ontology answer --project demo_retail --run <run_id> --answers-json hold_answers.json --wait
```

---

## 3. Resolving Stage 3 `HOLD_CHECKPOINTED` & Horizon Reviews

1. Inspect open holds without raw JSON noise:

```bash
opendv --json vault status --project demo_retail --run <run_id> --holds-only
```

2. Present **Template 3** for each question (tag *Hard to change after launch* when `impact_if_locked` / `impact_summary` signals breaking change or a linked constraint has `IRREVERSIBLE_REKEY` / `NEW_STRUCTURE_REQUIRED` blast radius).
3. Write `vault_answers.json` and resume:

```bash
opendv --json vault hold --project demo_retail --run <run_id> --answers-json vault_answers.json --wait
```

4. If Gate V8 Horizon assumptions appear, confirm with the user before accepting:

```bash
opendv --json vault horizon --project demo_retail --run <run_id> --action accept --wait
```

5. For waivable `V6b` findings only, record an audited waiver:

```bash
opendv --json vault waive --project demo_retail --rule <rule_id> --entity <entity_name> --rationale "Steward-approved exception"
```

6. If a sticky `V7-Q-*` decision conflicts with a non-waivable gate, inspect and revise it before rebuilding:

```bash
opendv --json vault decisions list --project demo_retail
opendv --json vault decisions revise <decision_id> --project demo_retail --direction "single_six_way_link: Use one unit-of-work link" --rationale "Resolves non-waivable V1 DV-STR-011 error"
```

---

## 4. Recovering `UNCERTIFIED_DRAFT` (`exit 5`)

- **Stage 3 post-stop recovery (two steps):** `vault control` only queues a signal and does **not** resume a stopped run. Ensure `--extra-turns` / `--extra-tokens` pushes the ceiling above current usage, write `{}` to `empty.json`, then resume:

```bash
opendv --json vault control --project demo_retail --run <run_id> --action raise-budget --extra-turns 5 --extra-tokens 100000
opendv --json vault hold --project demo_retail --run <run_id> --answers-json empty.json --wait
```

  *(Note: `--action accept-best` is strictly an **in-flight mid-run** signal on non-`strict` runs with zero deterministic gate failures, before the run stops.)*
- **Stage 2 post-stop recovery:** `ontology control` applies only to **in-flight (`RUNNING`)** Stage 2 runs. For a stopped Stage 2 `UNCERTIFIED_DRAFT`, raise budget settings if needed and re-run `opendv --json ontology construct --project demo_retail --wait`.

---

## 5. Stage 4 Live DuckDB Peek (No `uv run python` Needed)

Always run `storage compile` and `storage migrate` **before** `storage query`. Pick `<view>` dynamically from the project's actual compiled/migrated `information_mart.vw_*` views (never hardcode `vw_holding_current`):

```bash
opendv --json storage compile --project demo_retail --target duckdb_local --verify-runtime
opendv --json storage migrate --project demo_retail --target duckdb_local
opendv --json storage query --project demo_retail --sql "SELECT * FROM information_mart.<view> LIMIT 5" --limit 5
```

- **Cross-platform hygiene:** Always pass `--answers-json` as a file path (`hold_answers.json` / `empty.json`) so commands behave identically on macOS, Linux, and Windows PowerShell.
- **Headless Linux secrets:** If no desktop keyring daemon is running, switch to file-backed secrets before running positional `opendv secrets set <KEY> --prompt`:

```bash
opendv --json settings set --secret-backend user_state_file
```

- **Never touch `.opendv/` SQLite directly:** Always inspect state through `opendv --json ...` commands so WAL leases remain intact.
