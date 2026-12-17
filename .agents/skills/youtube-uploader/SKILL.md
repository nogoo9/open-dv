---
name: youtube-uploader
description: >-
  Upload videos, captions (.srt/.vtt), and custom thumbnails directly to YouTube
  Studio via Remote Chrome (chrome-devtools-mcp) in the user's authenticated
  browser session, with an optional YouTube Data API v3 CLI fallback.
---

# YouTube Uploader Skill (Remote Chrome Primary)

Use **Remote Chrome (`chrome-devtools-mcp`) + YouTube Studio** as the default workflow to upload videos, custom thumbnails, and `.srt`/`.vtt` captions directly through the user's already-authenticated Chrome session (avoiding Google Cloud OAuth app verification limits that lock Data API v3 uploads to `private`). Keep [`.agents/skills/youtube-uploader/scripts/yt_upload.py`](scripts/yt_upload.py) strictly as an optional headless Data API v3 CLI fallback.

---

## Primary Workflow: Remote Chrome (`chrome-devtools-mcp`) + YouTube Studio

### 1. Prerequisites & Remote Chrome Connection

- **Connect `chrome-devtools-mcp` to the user's running Chrome:**
  - If using `--autoConnect`, Chrome must be running with remote debugging enabled (`chrome://inspect/#remote-debugging` → **Enable remote debugging** checked).
  - If using explicit CDP, launch Chrome with `--remote-debugging-port=9222` and point `chrome-devtools-mcp` at `--browser-url=http://127.0.0.1:9222`.
- **Verify connection:** Call `list_pages` first. If `Could not find DevToolsActivePort` or a connection error occurs, ask the user to open `chrome://inspect/#remote-debugging` in Chrome, check **Enable remote debugging** (and accept the connection prompt if shown), and then retry `list_pages` (see the `chrome-devtools` / `troubleshooting` skills).
- **Keep `--workspace` scoped to the shared upload pack:** Configure `--workspace=<ABS_PATH_TO_OPEN_DV>/.dev/youtube-upload-pack` in `mcp_config.json` so `upload_file` stays tightly scoped while covering every generated `.mp4`, thumbnail, and `.srt` file from both the main repo and git worktrees (since `build_videos.ts` and `render_tutorials.mjs` resolve `<git-common-root>/.dev/youtube-upload-pack/`).

### 2. Safety & Human Confirmation Guardrails

1. **Never bypass authentication, 2FA, passkeys, or CAPTCHAs:**
   - Do **not** use `isolatedContext` when opening YouTube Studio so the user's signed-in browser profile is reused.
   - If YouTube Studio redirects to `accounts.google.com` or opens on the wrong channel, pause and ask the user to sign in or switch to the target YouTube channel directly in Chrome, then resume.
2. **Mandatory Pre-Publish Confirmation Gate:**
   - Before clicking **Save** or **Publish**, present the exact upload manifest to the user and get explicit confirmation:
     - Target YouTube channel name / handle
     - Video file path (`.mp4` in `<git-common-root>/.dev/youtube-upload-pack/`, i.e. `open-dv/.dev/youtube-upload-pack/`)
     - Thumbnail file path (`open-dv/.dev/youtube-upload-pack/youtube-thumbnail-1280x720.png` or `*-poster.webp`, also mirrored under `apps/opendv-website/public/video/`)
     - Subtitle/caption file path (`.srt` in `open-dv/.dev/youtube-upload-pack/`, also mirrored under `apps/opendv-website/public/video/`)
     - Title, description (including `00:00` chapter timestamps), tags, playlist, audience (`No, it's not made for kids`), and visibility (`Private`, `Unlisted`, or `Public`).
   - Default visibility to `Private` or `Unlisted` unless the user explicitly requests `Public`.
3. **No `.mp4` Binaries in Git or `public/`:**
   - Keep rendered `.mp4` files (plus matching upload thumbnails and `.srt` copies) inside gitignored `open-dv/.dev/youtube-upload-pack/` (never place `.mp4` files inside `apps/opendv-website/public/video/`). Both `scripts/video/build_videos.ts` and `scripts/video/render_tutorials.mjs` resolve `<git-common-root>/.dev/youtube-upload-pack/` so worktrees share the exact same upload directory.

### 3. Step-by-Step `chrome-devtools-mcp` Upload Procedure

1. **Open YouTube Studio & verify channel:**
   - Call `list_pages` to reuse an existing `https://studio.youtube.com` tab, or call `new_page(url="https://studio.youtube.com")`.
   - Call `take_snapshot(pageId)` to confirm the signed-in channel and locate the **Create** button.
2. **Start upload & attach `.mp4`:**
   - Call `click(pageId, uid)` on **Create**, then `take_snapshot(pageId)` and `click(pageId, uid)` on **Upload videos**.
   - Call `take_snapshot(pageId)` to locate the `<input type="file">` / **Select files** `uid`, then call `upload_file(pageId, uid, filePaths=["<ABS_OPEN_DV_ROOT>/.dev/youtube-upload-pack/<VIDEO_FILE>.mp4"])` *(file paths must be inside `chrome-devtools-mcp`'s configured `--workspace` directory)*.
3. **Fill Details, Thumbnail, Playlist & Audience:**
   - Wait for the Details dialog (`wait_for` / `take_snapshot`).
   - Use `fill(pageId, uid, value=...)` for **Title** and **Description** (include `00:00` chapter lines from `apps/opendv-website/src/data/video-chapters.json` or `apps/opendv-website/public/video/youtube-chapters.txt`).
   - Upload the custom thumbnail (`open-dv/.dev/youtube-upload-pack/youtube-thumbnail-1280x720.png` or `*-poster.webp`) via `upload_file(pageId, uid, filePaths=["<ABS_OPEN_DV_ROOT>/.dev/youtube-upload-pack/youtube-thumbnail-1280x720.png"])`.
   - Select the target **Playlist** if requested, choose **"No, it's not made for kids"**, and optionally expand **Show more** to enter tags and set the video language (`English`).
4. **Attach Captions (Video elements step):**
   - Click **Next** to reach **Video elements**, call `take_snapshot(pageId)`, click **Add** next to **Add subtitles**, choose **Upload file** → **With timing** → **Continue**, upload the `.srt` file via `upload_file(pageId, uid, filePaths=["<ABS_OPEN_DV_ROOT>/.dev/youtube-upload-pack/<CAPTIONS>.srt"])`, and click **Done**.
5. **Checks & Visibility (Confirm before Publish):**
   - Click **Next** through **Checks** → **Visibility**.
   - Select `Private`, `Unlisted`, or `Public` per the user's confirmed manifest. Optionally call `take_screenshot(pageId)` so the user can visually confirm the summary, then click **Save** / **Publish**.
6. **Capture Video ID & Wire Website:**
   - Read the 11-character `<VIDEO_ID>` from the share dialog (`https://youtu.be/<VIDEO_ID>`) via `take_snapshot(pageId)`.
   - Update `apps/opendv-website/src/data/youtube-ids.json` with the new `<VIDEO_ID>`, then verify in `apps/opendv-website/` with `bun test` and `bunx playwright test`.

### 4. Batch / Multi-Video Uploads

- For multiple videos (for example, refreshing the intro plus tutorials), repeat Steps 2–6 sequentially per item in the upload manifest.
- Always call `take_snapshot(pageId)` after every wizard transition (`Next`, `Add subtitles`, `Done`, `Close`) so element `uid`s stay fresh, and update `apps/opendv-website/src/data/youtube-ids.json` after each confirmed video ID.

---

## Optional Fallback: Headless YouTube Data API v3 CLI (`scripts/yt_upload.py`)

Use [`.agents/skills/youtube-uploader/scripts/yt_upload.py`](scripts/yt_upload.py) only when Remote Chrome is unavailable and you have an OAuth 2.0 **Desktop App** (`"installed"`) `client_secret.json` outside Git:

- **Security:** Stores OAuth credentials in the OS keyring (`service="opendv-youtube-uploader"`), caches non-secret channel metadata under `%LOCALAPPDATA%\opendv-youtube-uploader\` (Windows) or `~/.local/state/opendv-youtube-uploader/` (`0700` POSIX), and uses CSPRNG `state` + PKCE on `127.0.0.1`.
- **Testing-mode caveat:** Google Cloud OAuth apps still in **Testing** mode force API-uploaded videos to remain `private` until manually published in YouTube Studio.

```bash
# 1. Authenticate (opens browser on 127.0.0.1 for consent)
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py login \
  --client-secret "<PATH_TO_DESKTOP_CLIENT_SECRET_JSON>"

# 2. List cached channels
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py channels

# 3. Dry-run validate, then remove --dry-run after confirmation (or use batch-upload --manifest)
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py upload \
  --channel-id "<CHANNEL_ID>" \
  --file "../.dev/youtube-upload-pack/opendv-intro-1080p30.mp4" \
  --title "Open-DV v2.3.0 — Agentic Data Vault 2.0 Compiler" \
  --description "Overview & chapters..." \
  --tags "DataVault,DuckDB,AI,OpenSource" \
  --category-id 28 \
  --language en \
  --subtitles "../.dev/youtube-upload-pack/opendv-intro-en.srt" \
  --thumbnail "../.dev/youtube-upload-pack/youtube-thumbnail-1280x720.png" \
  --status private \
  --dry-run
```
