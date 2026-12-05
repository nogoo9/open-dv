"""Security-hardened YouTube Data API v3 uploader with OS Keyring OAuth storage."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import keyring
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.readonly",
)
KEYRING_SERVICE = "opendv-youtube-uploader"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
SUBTITLE_EXTS = {".srt", ".vtt", ".sbv"}
THUMBNAIL_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024
PRIVACY_STATUSES = ("private", "unlisted", "public")


def state_dir() -> Path:
    """Return user-private out-of-repo state directory for channel index metadata."""
    base = (
        os.environ.get("LOCALAPPDATA")
        or os.environ.get("XDG_STATE_HOME")
        or str(Path.home() / ".local" / "state")
    )
    path = Path(base) / "opendv-youtube-uploader"
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path, 0o700)
    return path


def _index_path() -> Path:
    return state_dir() / "channels_index.json"


def _load_index() -> dict[str, dict[str, str]]:
    idx_file = _index_path()
    if not idx_file.is_file():
        return {}
    raw = json.loads(idx_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): {str(sk): str(sv) for sk, sv in v.items()}
        for k, v in raw.items()
        if isinstance(v, dict)
    }


def _save_index(index: dict[str, dict[str, str]]) -> None:
    idx_file = _index_path()
    idx_file.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(idx_file, 0o600)


def validate_client_secret(path: Path) -> None:
    """Validate that path is an installed Desktop OAuth2 client with loopback redirect."""
    if not path.is_file():
        raise SystemExit(f"client_secret file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "installed" not in data:
        kind = next(iter(data.keys()), "unknown") if isinstance(data, dict) else "invalid"
        raise SystemExit(
            f"Expected a Google Cloud 'installed' (Desktop App) client_secret.json, got '{kind}'."
        )
    cfg = data["installed"]
    redirects = cfg.get("redirect_uris") or []
    has_loopback = any(
        urlparse(str(uri)).hostname in ("localhost", "127.0.0.1") for uri in redirects
    )
    if redirects and not has_loopback:
        raise SystemExit(
            f"Desktop client_secret.json redirect_uris must allow localhost/127.0.0.1: {redirects}"
        )


def _save_credentials(channel_id: str, creds: Credentials) -> None:
    keyring.set_password(KEYRING_SERVICE, f"channel:{channel_id}", creds.to_json())


def _load_credentials(channel_id: str) -> Credentials:
    raw = keyring.get_password(KEYRING_SERVICE, f"channel:{channel_id}")
    if not raw:
        raise SystemExit(
            f"No OAuth credentials found in OS Keyring for channel '{channel_id}'. Run 'login'."
        )
    creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise SystemExit(f"Failed to refresh OAuth token for '{channel_id}': {exc}") from exc
        _save_credentials(channel_id, creds)
    return creds


def _validate_media_inputs(
    video_path: Path,
    subtitle_path: Path | None,
    thumbnail_path: Path | None,
) -> None:
    if not video_path.is_file() or video_path.suffix.lower() not in VIDEO_EXTS:
        raise SystemExit(f"Invalid video file '{video_path}' (allowed: {sorted(VIDEO_EXTS)})")
    if subtitle_path is not None and (
        not subtitle_path.is_file() or subtitle_path.suffix.lower() not in SUBTITLE_EXTS
    ):
        raise SystemExit(
            f"Invalid subtitle file '{subtitle_path}' (allowed: {sorted(SUBTITLE_EXTS)})"
        )
    if thumbnail_path is not None:
        if not thumbnail_path.is_file() or thumbnail_path.suffix.lower() not in THUMBNAIL_EXTS:
            raise SystemExit(
                f"Invalid thumbnail '{thumbnail_path}' (allowed: {sorted(THUMBNAIL_EXTS)})"
            )
        if thumbnail_path.stat().st_size > MAX_THUMBNAIL_BYTES:
            raise SystemExit(f"Thumbnail exceeds 2 MB limit: {thumbnail_path}")


def cmd_login(args: argparse.Namespace) -> int:
    """Run local loopback OAuth2 flow (with browser user consent) and store token in OS Keyring."""
    secret_path = Path(args.client_secret).expanduser().resolve()
    validate_client_secret(secret_path)

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), SCOPES)
    creds = flow.run_local_server(
        host="127.0.0.1",
        port=args.port,
        open_browser=not args.no_browser,
        prompt="consent",
        access_type="offline",
    )
    youtube = build("youtube", "v3", credentials=creds)
    resp = youtube.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        raise SystemExit(
            "OAuth succeeded, but the signed-in Google account has no YouTube channel."
        )

    index = _load_index()
    saved: list[dict[str, str]] = []
    for item in items:
        cid = str(item["id"])
        snippet = item.get("snippet") or {}
        entry = {
            "channel_id": cid,
            "title": str(snippet.get("title") or ""),
            "custom_url": str(snippet.get("customUrl") or ""),
        }
        _save_credentials(cid, creds)
        index[cid] = entry
        saved.append(entry)
    _save_index(index)
    print(json.dumps({"channels": saved, "storage": "os_keyring"}, indent=2))
    return 0


def cmd_channels(_args: argparse.Namespace) -> int:
    """List authenticated YouTube channels cached in the non-secret index."""
    channels = list(_load_index().values())
    print(json.dumps({"channels": channels}, indent=2))
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    """Remove OAuth token from OS Keyring and channel index."""
    cid = args.channel_id.strip()
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(KEYRING_SERVICE, f"channel:{cid}")
    index = _load_index()
    removed = index.pop(cid, None) is not None
    _save_index(index)
    print(json.dumps({"channel_id": cid, "removed": removed}))
    return 0


def _upload_one(
    youtube: Any,
    *,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    category_id: str,
    language: str,
    status: str,
    made_for_kids: bool,
    publish_at: str | None,
    subtitle_path: Path | None,
    subtitle_lang: str,
    thumbnail_path: Path | None,
    dry_run: bool,
) -> dict[str, Any]:
    _validate_media_inputs(video_path, subtitle_path, thumbnail_path)
    effective_status = "private" if publish_at else status
    if dry_run:
        return {
            "dry_run": True,
            "file": str(video_path),
            "size_bytes": video_path.stat().st_size,
            "title": title,
            "privacy_status": effective_status,
            "made_for_kids": made_for_kids,
            "subtitles": str(subtitle_path) if subtitle_path else None,
            "thumbnail": str(thumbnail_path) if thumbnail_path else None,
        }

    snippet: dict[str, Any] = {
        "title": title,
        "description": description,
        "tags": tags,
        "categoryId": category_id,
    }
    if language:
        snippet["defaultLanguage"] = language
        snippet["defaultAudioLanguage"] = language

    status_body: dict[str, Any] = {
        "privacyStatus": effective_status,
        "selfDeclaredMadeForKids": made_for_kids,
    }
    if publish_at:
        status_body["publishAt"] = publish_at

    media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True)
    req = youtube.videos().insert(
        part="snippet,status",
        body={"snippet": snippet, "status": status_body},
        media_body=media,
    )
    response = None
    while response is None:
        _, response = req.next_chunk()

    video_id = str(response["id"])
    actual_privacy = str((response.get("status") or {}).get("privacyStatus") or effective_status)
    result: dict[str, Any] = {
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "privacy_status": actual_privacy,
    }

    if subtitle_path is not None:
        try:
            cap_req = youtube.captions().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "language": subtitle_lang,
                        "name": f"Subtitles ({subtitle_lang})",
                    }
                },
                media_body=MediaFileUpload(str(subtitle_path), mimetype="application/octet-stream"),
            )
            cap_req.execute()
            result["subtitles_status"] = "uploaded"
        except HttpError as exc:
            result["subtitles_status"] = f"error:{exc.status_code}"

    if thumbnail_path is not None:
        try:
            thumb_req = youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumbnail_path)),
            )
            thumb_req.execute()
            result["thumbnail_status"] = "uploaded"
        except HttpError as exc:
            result["thumbnail_status"] = f"error:{exc.status_code}"

    return result


def cmd_upload(args: argparse.Namespace) -> int:
    """Upload one video (plus optional subtitles/thumbnail) to the selected channel."""
    creds = None if args.dry_run else _load_credentials(args.channel_id)
    youtube = None if creds is None else build("youtube", "v3", credentials=creds)
    tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()]
    res = _upload_one(
        youtube,
        video_path=Path(args.file),
        title=args.title,
        description=args.description,
        tags=tags,
        category_id=args.category_id,
        language=args.language,
        status=args.status,
        made_for_kids=args.made_for_kids,
        publish_at=args.publish_at,
        subtitle_path=Path(args.subtitles) if args.subtitles else None,
        subtitle_lang=args.subtitle_lang,
        thumbnail_path=Path(args.thumbnail) if args.thumbnail else None,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, indent=2))
    return 0


def cmd_batch_upload(args: argparse.Namespace) -> int:
    """Upload all entries from a JSON manifest list cleanly."""
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    if not isinstance(manifest, list):
        raise SystemExit("Manifest must be a JSON array of upload objects.")
    creds = None if args.dry_run else _load_credentials(args.channel_id)
    youtube = None if creds is None else build("youtube", "v3", credentials=creds)

    outputs: dict[str, Any] = {}
    for entry in manifest:
        key = str(entry["key"])
        res = _upload_one(
            youtube,
            video_path=Path(entry["file"]),
            title=str(entry["title"]),
            description=str(entry["description"]),
            tags=list(entry.get("tags") or []),
            category_id=str(entry.get("category_id") or "28"),
            language=str(entry.get("language") or "en"),
            status=str(entry.get("status") or "private"),
            made_for_kids=bool(entry.get("made_for_kids", False)),
            publish_at=entry.get("publish_at"),
            subtitle_path=Path(entry["subtitles"]) if entry.get("subtitles") else None,
            subtitle_lang=str(entry.get("subtitle_lang") or "en"),
            thumbnail_path=Path(entry["thumbnail"]) if entry.get("thumbnail") else None,
            dry_run=args.dry_run,
        )
        outputs[key] = res
        print(f"PROCESSED {key}: {json.dumps(res)}", file=sys.stderr, flush=True)

    payload = json.dumps(outputs, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
    print(payload)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safe YouTube Data API v3 CLI uploader.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="Authorize YouTube channel via local loopback OAuth2.")
    p_login.add_argument(
        "--client-secret", required=True, help="Path to Google client_secret.json."
    )
    p_login.add_argument("--port", type=int, default=0, help="Local callback port (0 = ephemeral).")
    p_login.add_argument(
        "--no-browser", action="store_true", help="Print auth URL without opening."
    )
    p_login.set_defaults(func=cmd_login)

    p_ch = sub.add_parser("channels", help="List saved YouTube channel IDs.")
    p_ch.set_defaults(func=cmd_channels)

    p_lo = sub.add_parser("logout", help="Delete stored OAuth credentials for a channel.")
    p_lo.add_argument("--channel-id", required=True)
    p_lo.set_defaults(func=cmd_logout)

    p_up = sub.add_parser(
        "upload", help="Upload a single video with optional captions and thumbnail."
    )
    p_up.add_argument("--channel-id", required=True)
    p_up.add_argument("--file", required=True)
    p_up.add_argument("--title", required=True)
    p_up.add_argument("--description", required=True)
    p_up.add_argument("--tags", default="")
    p_up.add_argument("--category-id", default="28")
    p_up.add_argument("--language", default="en")
    p_up.add_argument("--status", choices=PRIVACY_STATUSES, default="private")
    p_up.add_argument("--made-for-kids", action="store_true", default=False)
    p_up.add_argument("--publish-at", default=None)
    p_up.add_argument("--subtitles", default=None)
    p_up.add_argument("--subtitle-lang", default="en")
    p_up.add_argument("--thumbnail", default=None)
    p_up.add_argument("--dry-run", action="store_true")
    p_up.set_defaults(func=cmd_upload)

    p_batch = sub.add_parser("batch-upload", help="Upload all videos from a JSON manifest.")
    p_batch.add_argument("--channel-id", required=True)
    p_batch.add_argument("--manifest", required=True)
    p_batch.add_argument("--out", default=None)
    p_batch.add_argument("--dry-run", action="store_true")
    p_batch.set_defaults(func=cmd_batch_upload)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
