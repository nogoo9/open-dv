# Interactive Pure-CLI Recording Playbook (`agy` & Claude Code + `opendv-copilot`)

This playbook covers **0-to-first-query installation**, **interactive pure-CLI prompts & expected Steward interrupts**, and **cross-platform screen-recording + post-processing** (macOS, Linux, and Windows) for demonstrating `opendv` guided end-to-end by **Antigravity (`agy`)** or **Claude Code (`claude`)** via the bundled [`opendv-copilot`](../.agents/skills/opendv-copilot/SKILL.md) skill.

---

## 1. Zero-to-Ready Setup Checklist (macOS, Linux & Windows)

Run these commands once in a clean terminal window before hitting record (or record Part 1 live as the opening beat):

### macOS & Linux (`bash` / `zsh`)

```bash
# 1. Install open-dv-py (Python 3.12+; add [ocr] + Tesseract only for scanned PDFs)
uv tool install open-dv-py
# Scanned-PDF OCR prerequisite:
#   macOS:        brew install tesseract
#   Ubuntu/Debian: sudo apt install -y tesseract-ocr

# 2. Export all 8 Open-DV skills (opendv-copilot + 7 specialists) into your coding agent
uv run opendv --json skills list
uv run opendv skills export --target agents --force   # for Antigravity (agy) -> .agents/skills/
uv run opendv skills export --target claude --force   # for Claude Code (claude) -> .claude/skills/

# (Optional global install across all repos)
# uv run opendv skills export --dir "$HOME/.agents/skills" --force
# uv run opendv skills export --dir "$HOME/.claude/skills" --force

# 3. Headless Linux without desktop D-Bus Secret Service only:
# uv run opendv --json settings set --secret-backend user_state_file

# 4. Check environment, drivers, and configured LLM harnesses
uv run opendv --json doctor --probe
```

### Windows (PowerShell)

```powershell
# 1. Install open-dv-py (Python 3.12+; add [ocr] + Tesseract only for scanned PDFs)
uv tool install open-dv-py
# Scanned-PDF OCR prerequisite: winget install UB-Mannheim.TesseractOCR

# 2. Export all 8 Open-DV skills into your coding agent
uv run opendv --json skills list
uv run opendv skills export --target agents --force   # for Antigravity (agy) -> .agents/skills/
uv run opendv skills export --target claude --force   # for Claude Code (claude) -> .claude/skills/

# (Optional global install across all repos)
# uv run opendv skills export --dir "$env:USERPROFILE\.agents\skills" --force
# uv run opendv skills export --dir "$env:USERPROFILE\.claude\skills" --force

# 3. Check environment, drivers, and configured LLM harnesses
uv run opendv --json doctor --probe
```

### Configuring Open-DV's Internal Harness (Fastest Interactive Loop)
When `agy` or `claude` acts as your interactive terminal co-pilot driving Stage 2 (`ontology construct`) and Stage 3 (`vault build`), choose one of:

- **Option A — API Key in Secret Store (Recommended, avoids nested CLI spawning):**
  ```bash
  # Interactive hidden prompt (never pass secrets as CLI arguments)
  uv run opendv secrets set GEMINI_API_KEY --prompt
  uv run opendv --json settings set --harness-provider gemini
  ```
- **Option B — Reuse Signed-In CLI Harness (Zero Extra API Key):**
  ```bash
  uv run opendv --json settings set --harness-provider agy
  # or: uv run opendv --json settings set --harness-provider claude-cli
  ```

---

## 2. Live Interactive Recording Flow (`data/public_am/`, Pure CLI)

Launch **`agy`** (or **`claude`**) inside your project workspace (`1920×1080` dark terminal) and drive all 5 Checkpoints interactively:

### Beat 1 · Preflight, Project Setup & Grounding Mode Selection
- **Prompt you type:**
  > *"Using `opendv-copilot`, check `opendv doctor`, explain the three project domain modes, and help me create a new project `am_copilot` in namespace `asset_management`."*
- **What appears on screen:**
  - `agy`/`claude` runs `uv run opendv --json doctor --probe`, shows green readiness, and explains `fibo` vs `glossary` vs `arbitrary` cleanly.
  - You reply: *"Let's use `fibo`."*
  - Agent runs `uv run opendv --json project init --project am_copilot --namespace asset_management --domain-mode fibo` and summarizes the project state.

### Beat 2 · Attach Structured + Unstructured Files & Inspect Catalog
- **Prompt you type:**
  > *"Inspect and attach `data/public_am/am_sec_treasury_ibor.sqlite`, `am_esg_stewardship_proxy.parquet`, `am_custody_and_voting_guide.pdf`, and domain notes `am_stewardship_domain_notes.md`, then show me a clean catalog table."*
- **What appears on screen:**
  - Agent calls `source inspect`, `source attach`, `source note`, and `source catalog`.
  - Agent prints a Markdown Catalog table showing **6 SQLite tables + 1 Parquet (`31` columns) + 1 PDF (`6` pages, scanned page `4`) + 1 Markdown note**, flagging `steward_review_required` PII and asking permission for scanned page 4 (`source approve-scan`).
  - You confirm: *"Approve scanned page 4 for stewardship extraction."*
  - Agent runs `uv run opendv --json source approve-scan --project am_copilot --doc <doc_id> --pages 4 --rationale "Steward approved scanned custody appendix"`.

### Beat 3 · Ontology Discovery, Real Clarification Hold & Commit
- **Prompt you type:**
  > *"Run ontology discovery now and pause whenever you need my steward input."*
- **What appears on screen:**
  - Agent runs `uv run opendv --json ontology construct --project am_copilot --wait`.
  - Open-DV pauses with `status: "HOLD_CHECKPOINTED"` when `holdings_13f.filer_cik` vs `issuers.cik` has zero value overlap.
  - Guided by `opendv-copilot`, `agy`/`claude` renders a clean Hold table comparing sample rows (`0001067983` filer vs `0000320193` issuer) and asks your preference.
  - You reply: *"Keep `institutional_filer` and `issuer` separate with scoped Tier-3 BKCC keys."*
  - Agent writes `hold_answers.json`, executes `opendv --json ontology answer ... --wait`, and shows `ontology concepts list` + `100%` `ontology accountability`.

### Beat 4 · DV 2.0 Vault Build, Real Steward Interrupt & Verification Peeks
- **Prompt you type:**
  > *"Build the Data Vault 2.0 model using Balanced policy with interactive steward interrupts enabled, and show me the scorecard and sample-row proof afterward."*
- **What appears on screen:**
  - Agent runs `uv run opendv --json vault build --project am_copilot --policy balanced --wait` (no `--no-interrupts`).
  - If a `HOLD_CHECKPOINTED` steward interrupt triggers (e.g., survivorship, `esat_*` vs `t_lnk_*`, or `ref_*` demotion), the agent runs `vault status --holds-only`, summarizes the choice, waits for your answer, writes `vault_answers.json`, and calls `opendv --json vault hold ... --wait`.
  - Agent prints `vault entities list` (`Z0–Z4` Hubs, Links, PII/MAS Satellites), `vault scorecard` (`V1–V6b`), `constraints analyze` (`CON-*` / `EVO-01..08`), `score evaluate` (6-Pillar score), and `vault sample-proof` (`-1`/`-2` Zero-Keys & Ghost seeds).

### Beat 5 · Compile SQL/dbt, Materialize DuckDB, Peek Live Rows & Seal
- **Prompt you type:**
  > *"Compile DuckDB and dbt outputs, load DuckDB locally, query 5 rows from `information_mart.vw_holding_current` so I can inspect the live data, and then seal Wave 1."*
- **What appears on screen:**
  - Agent runs `storage compile`, `storage migrate --target duckdb_local`, `storage query --sql "SELECT * FROM information_mart.vw_holding_current LIMIT 5"`, displays a clean Markdown table of live holdings rows (confirming regulated PII columns stay in `sat_proxy_ballot_pii`, outside Z4), and seals with `project wave seal`.

---

## 3. Cross-Platform Screen-Recording & Post-Processing Matrix

| OS | Recommended Terminal & Settings | Primary Pixel Capture | Lossless Text Capture Alternative |
| :--- | :--- | :--- | :--- |
| **macOS** | iTerm2, Ghostty, or Terminal.app (`1920×1080` or `1600×900`, `JetBrains Mono` 15–16pt, `#141413` background) | OBS Studio (`macOS Screen Capture` window target, `30 fps`, `.mkv`) or `Shift+Cmd+5` | `asciinema rec opendv-copilot.cast` -> `agg` (GIF/MP4) or web `xterm.js` player |
| **Linux** | Kitty, Alacritty, or GNOME Terminal (`1920×1080`, `JetBrains Mono` 15–16pt, `#141413`) | OBS Studio (`PipeWire`), `wf-recorder` (Wayland), or `ffmpeg -f x11grab` (X11) | `asciinema rec opendv-copilot.cast` -> `agg` / `ffmpeg` |
| **Windows** | Windows Terminal (`1920×1080` at `1.0x` DPI, `JetBrains Mono` 15–16pt, `#141413`) | OBS Studio (`Window Capture` targeting `WindowsTerminal.exe`, `30 fps`, `.mkv`) | Run `asciinema` inside WSL2 (or record raw OBS `.mkv` cleanly) |

### Condense Silent LLM Wait Periods (`ffmpeg`)
Record one genuine continuous take (`raw_take.mkv`), then speed up `20–40s` silent model-thinking stretches (`4x`) without faking any output:

- **macOS / Linux (`bash` / `zsh`):**
  ```bash
  # Keep 0-18s at 1x, speed up 18-48s wait at 4x (setpts=0.25*PTS), resume 48-95s at 1x
  ffmpeg -y -i raw_take.mkv -filter_complex \
    "[0:v]trim=0:18,setpts=PTS-STARTPTS[v0]; \
     [0:v]trim=18:48,setpts=0.25*(PTS-STARTPTS)[v1]; \
     [0:v]trim=48:95,setpts=PTS-STARTPTS[v2]; \
     [v0][v1][v2]concat=n=3:v=1:a=0[vout]" \
    -map "[vout]" -c:v libx264 -crf 20 -pix_fmt yuv420p edited_visual.mp4
  ```
- **Windows (PowerShell):**
  ```powershell
  ffmpeg -y -i raw_take.mkv -filter_complex `
    "[0:v]trim=0:18,setpts=PTS-STARTPTS[v0]; `
     [0:v]trim=18:48,setpts=0.25*(PTS-STARTPTS)[v1]; `
     [0:v]trim=48:95,setpts=PTS-STARTPTS[v2]; `
     [v0][v1][v2]concat=n=3:v=1:a=0[vout]" `
    -map "[vout]" -c:v libx264 -crf 20 -pix_fmt yuv420p edited_visual.mp4
  ```

Finally, overlay your voiceover narration (mic recording or Kore TTS synced to real timestamps) and attach `.srt`/`.vtt` captions.

---

## 4. Automated Real Screen Capture via Cross-Platform Web-TTY

When you need an **unattended, pixel-accurate real screen capture** (without desktop focus issues, DPI scaling bugs, or reconstructed HTML frames), use the repo's cross-platform Web-TTY capture pipeline in `scripts/video/`:

- **Backend (`scripts/video/web_tty_server.py`):** FastAPI + WebSocket bridge connected directly to a real interactive PTY (`pywinpty` ConPTY on Windows; stdlib `pty` + `termios` on macOS/Linux) running `powershell.exe` or `bash`, writing timestamps to `pty_raw.log`.
- **Frontend (`scripts/video/web_tty.html`):** Full `1920×1080` `xterm.js` terminal (`@xterm/xterm` + `@xterm/addon-fit` vendored into `.dev/web-tty-vendor/`).
- **Capture Driver (`scripts/video/record_web_tty_copilot.mjs`):** Launches headless Playwright Chromium with `recordVideo`, types lossless keystrokes over the WebSocket (`--agent claude` default, or `--agent agy` after CLI onboarding), waits cleanly at every Steward Checkpoint (with `--resume <session_id> --part <N> --resume-mode <mode>` support for multi-part continuation), and records exact beat timestamps (`tut-09-web-tty-events.json`).
- **Dataset Prep (`scripts/video/prepare_olist_demo_dataset.py`):** Downloads the official CC0 Olist Brazilian e-commerce dataset (7 CSVs) into `.dev/video-cache/olist-raw/` and curates a referentially intact slice plus `marketplace_data_notes.md` into `.dev/odv-olist-demo/data/` (including 20 repeat `customer_unique_id` values, 53 multi-item orders, 33 split-payment orders, and 16 undelivered orders).
- **Post-Processor (`scripts/video/postprocess_web_tty.py`):** Produces both a `1x` uncut archival MP4 (`tut-09-copilot-real-screen-raw.mp4`) and a paced (`1x` interactive / adaptive `6x`–`10x` silent wait) + `Kore` `-16 LUFS` narrated MP4 (`tut-09-copilot-real-screen.mp4`) plus synced `.vtt`/`.srt` captions and `1280×720` poster `.webp` from the real captured WebM/MKV frames.

### Quick Start (Windows, macOS & Linux)

```bash
# 1. Start the real-PTY Web-TTY bridge on an isolated demo folder
#    (On Windows PowerShell, include `--with pywinpty`; on macOS/Linux omit `--with pywinpty`)
uv run --with websockets --with fastapi --with uvicorn \
  python scripts/video/web_tty_server.py --cwd /tmp/odv-copilot-demo --port 18765

# 2. Record the real live interactive session via Playwright Chromium
node scripts/video/record_web_tty_copilot.mjs --port 18765 --agent claude
# Optional continuation of a prior Claude Code session:
# node scripts/video/record_web_tty_copilot.mjs --port 18765 --agent claude --resume <session_id>

# 3. Render both the 1x raw MP4 and the paced + Kore-voiced tutorial MP4
uv run --with keyring --with google-genai python scripts/video/postprocess_web_tty.py
```
