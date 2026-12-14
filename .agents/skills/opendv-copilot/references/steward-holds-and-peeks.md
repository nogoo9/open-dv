# Steward Holds, Answer Payloads & Result Peeks

Use this reference when handling `HOLD_CHECKPOINTED` runs or formatting terminal output during an `opendv-copilot` session.

## 1. Resolving `HOLD_CHECKPOINTED` Runs (`--answers-json`)

Both `opendv ontology answer` (Stage 2) and `opendv vault hold` (Stage 3) expect `--answers-json` to point to a flat JSON dictionary mapping each surfaced `question_id` to its selected answer string (`HoldAnswersReq`: `dict[str, str]`):

```json
{
  "q-filer-bk": "SPLIT_SCOPED_BKCC",
  "q-p3-esat": "ATTACH_ESAT"
}
```

Workflow when any `--wait` command returns `"status": "HOLD_CHECKPOINTED"`:

1. Read the paused `run_id` and question list from the JSON response (or inspect Stage 3 holds cleanly via):

```bash
uv run opendv --json vault status --project am_copilot --run run_456 --holds-only
```

2. Present each question to the user in a concise Markdown table: `question_id`, conflicting columns or sample rows (`left` vs `right`), available options, and your recommended default.
3. Wait for the user to confirm their choice, write `answers.json` to disk using a clean file write (avoid complex inline PowerShell quoting), and submit:

```bash
uv run opendv --json ontology answer --project am_copilot --run run_123 --answers-json answers.json --wait
uv run opendv --json vault hold --project am_copilot --run run_456 --answers-json answers.json --wait
```

4. If Stage 3 surfaces provisional Gate V8 Horizon assumptions during or after build, review them with the user before accepting:

```bash
uv run opendv --json vault horizon --project am_copilot --run run_456 --action accept --wait
```

5. If a persisted `V7-Q-*` decision later conflicts with a non-waivable structural gate (e.g., `V1` / `DV-STR-011`) and leaves the build in `UNCERTIFIED_DRAFT`, inspect active decisions and supersede the sticky decision before rebuilding:

```bash
uv run opendv --json vault decisions list --project am_copilot
uv run opendv --json vault decisions revise dec_123 --project am_copilot --direction "single_six_way_link: Use one unit-of-work link" --rationale "Resolves non-waivable V1 DV-STR-011 chasm error"
```

---

## 2. Compact Markdown Templates for User Peeks

Keep output scannable inside `agy` and Claude Code by summarizing CLI JSON into short tables:

### Stage 1 Catalog Peek (`source catalog`)
- Group by `Tables` vs `Documents`.
- Columns: `Name | Kind | Rows x Cols | PII Cols | Scan / Status`.
- Explicitly highlight any PDF page requiring `source approve-scan`.

### Stage 3 Vault Topology & Scorecard Peek (`vault entities list` + `scorecard`)
- First give a one-line Z0–Z4 count summary (`Hubs | Links | Satellites | PIT/Bridges | Z4 Marts`).
- Highlight PII satellites (`sat_*_pii`) and Effectivity Satellites (`esat_*` / `mas_*`) by name.
- Summarize `vault scorecard` by gate (`V1`..`V6b`): `Passed | Waivable | Blocking` (0 failures = ready for Step 7).

### Stage 4 Live DuckDB Peek (`storage query`)
- Print the exact `SELECT` executed and show up to `5–10` sample rows as a clean Markdown table, noting which PII columns remain excluded from `information_mart.vw_*_current`.

---

## 3. Cross-Platform Shell, Keyring & Python Hygiene (macOS / Linux / Windows)

1. **File-based JSON flags:** Always pass `--answers-json answers.json` (file path) instead of inline JSON strings so commands run cleanly in both POSIX `bash`/`zsh` and Windows PowerShell.
2. **Scoped Python heredocs:** Run quick ad-hoc DuckDB or YAML inspections inside Open-DV's virtual environment:
   - **macOS / Linux (`bash` / `zsh`):**
     ```bash
     uv run python - <<'PY'
     import duckdb
     print(duckdb.sql("SELECT COUNT(*) FROM read_ndjson('chunks.jsonl')").fetchall())
     PY
     ```
   - **Windows (PowerShell):**
     ```powershell
     @'
     import duckdb
     print(duckdb.sql("SELECT COUNT(*) FROM read_ndjson('chunks.jsonl')").fetchall())
     '@ | uv run python -
     ```
3. **Headless Linux Secret Storage:** macOS Keychain, desktop Linux Secret Service, and Windows Credential Manager work out of the box. On headless Linux servers/SSH without D-Bus Secret Service, run:
   ```bash
   uv run opendv --json settings set --secret-backend user_state_file
   ```
4. **Never touch `.opendv/` SQLite directly:** Always inspect state via `opendv --json ...` commands so WAL leases stay consistent.
