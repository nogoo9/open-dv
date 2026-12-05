---
name: youtube-uploader
description: >-
  Programmatically log in to YouTube via OAuth2 (pausing for human browser
  consent), select the target channel, and upload videos, captions (.srt/.vtt),
  and thumbnails directly through the YouTube Data API v3.
---

# YouTube Programmatic Uploader Skill

Use [`.agents/skills/youtube-uploader/scripts/yt_upload.py`](scripts/yt_upload.py) to authenticate a YouTube channel via local OAuth2 (with an explicit human consent interrupt), let the human select the target channel, and upload videos + subtitles (`.srt` / `.vtt`) + thumbnails using the official YouTube Data API v3 (`videos().insert`, `captions().insert`, `thumbnails().set`).

> Design reference & security review: derived from studying [`anwerj/youtube-uploader-mcp`](https://github.com/anwerj/youtube-uploader-mcp), reimplemented natively in Python without installing third-party Go binaries or inheriting upstream credential-storage hazards.

---

## Security & Safety Guarantees

1. **OS Keyring Token Storage (Zero Plaintext Token Cache):**
   - Stores OAuth refresh/access credentials strictly in the OS keyring (`service="opendv-youtube-uploader"`, keyed per `channel_id`) rather than plaintext `.youtube_uploader_channels_cache` JSON files.
   - Only non-secret channel metadata (`channel_id`, `title`, `custom_url`) is cached under an ACL-restricted directory (`%LOCALAPPDATA%\opendv-youtube-uploader\` on Windows, `~/.local/state/opendv-youtube-uploader/` with `0700` on POSIX).
2. **CSPRNG `state` + PKCE Loopback OAuth2:**
   - Uses `google_auth_oauthlib.flow.InstalledAppFlow.run_local_server(host="127.0.0.1", ...)` instead of upstream's static `"state-token"` without PKCE.
   - Zero OAuth code/payload request logging (never writes tokens or authorization codes to disk logs).
3. **Pre-Flight Client Validation (`installed` Desktop App Only):**
   - Refuses misconfigured/unrelated `client_secret.json` files (such as web OAuth clients pointing at non-loopback callbacks) before opening the browser, and never prints client secret contents.
   - Never commit `client_secret.json` inside the Git repository.
4. **Broad OAuth Scope & Mandatory Human Confirmation Gate:**
   - Requests `youtube.upload`, `youtube.force-ssl` (required for caption uploads and status updates), and `youtube.readonly`.
   - Always run `--dry-run` first and get explicit human approval of the exact upload manifest (target `channel_id`, file paths, titles, descriptions, tags, `made_for_kids`, and `status`) before calling `upload` or `batch-upload`.
   - Defaults privacy `--status` to `private`; only sets `public` or `unlisted` when explicitly requested.
   - Note: Google Cloud OAuth apps still in **Testing** mode force newly uploaded videos to stay `private` at API ingest until verified or published in YouTube Studio.

---

## Step 1: Prerequisite (`client_secret.json` Desktop App)

Obtain an OAuth 2.0 **Desktop App** (`"installed"`) `client_secret.json` from Google Cloud Console with **YouTube Data API v3** enabled, stored outside Git (for example `C:\Users\<USER>\AppData\Local\opendv-youtube-uploader\client_secret.json`).

---

## Step 2: Programmatic Login (With Human Consent Interrupt)

Run the login flow — this prints the Google consent URL (and opens the system browser unless `--no-browser` is passed) and waits on `127.0.0.1` for the human to sign in and approve access:

```bash
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py login \
  --client-secret "<PATH_TO_DESKTOP_CLIENT_SECRET_JSON>"
```

**Interrupt protocol:** If running interactively or via subagent/terminal, pause and tell the user the browser OAuth consent prompt is waiting for their click. Once they consent, the script captures the token cleanly, stores it in the OS Keyring, and prints the channel summary JSON (`channel_id`, `title`, `custom_url`).

---

## Step 3: Select the Target Channel

List cached authenticated channels and ask the human which `channel_id` to publish to:

```bash
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py channels
```

To revoke local credentials for a channel at any time:

```bash
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py logout --channel-id "<CHANNEL_ID>"
```

---

## Step 4: Dry-Run Validate & Upload Videos + Captions (`.srt` / `.vtt`)

### Single Video Upload

```bash
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py upload \
  --channel-id "<CHANNEL_ID>" \
  --file "apps/opendv-website/public/video/opendv-intro-1080p30.mp4" \
  --title "Open-DV V2 — Agentic Data Vault 2.0 Compiler" \
  --description "Overview & chapters..." \
  --tags "DataVault,DuckDB,AI,OpenSource" \
  --category-id 28 \
  --language en \
  --subtitles "apps/opendv-website/public/video/opendv-intro-en.srt" \
  --thumbnail "apps/opendv-website/public/video/youtube-thumbnail-1280x720.png" \
  --status public \
  --dry-run
```

Remove `--dry-run` after human confirmation to perform the resumable upload and attach captions/thumbnail.

### Batch Upload via JSON Manifest

Build a manifest array in `.dev/scratch/` (`[{"key": "intro", "file": "...", "title": "...", "description": "...", "tags": [...], "category_id": "28", "language": "en", "status": "public", "made_for_kids": false, "subtitles": "..."}, ...]`), validate with `--dry-run`, get user confirmation, then run:

```bash
uv run --with google-auth-oauthlib --with google-api-python-client --with keyring \
  python .agents/skills/youtube-uploader/scripts/yt_upload.py batch-upload \
  --channel-id "<CHANNEL_ID>" \
  --manifest ".dev/scratch/youtube_manifest.json" \
  --out ".dev/scratch/youtube_ids.json"
```

Always check the returned `privacy_status` and `subtitles_status` fields for every uploaded video before wiring `video_id` values into the website or removing local `.mp4` binaries.
