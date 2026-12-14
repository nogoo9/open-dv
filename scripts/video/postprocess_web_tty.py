"""Stitch and post-process real Web-TTY captures (Parts 1-3) into raw and voiced MP4s."""

from __future__ import annotations

import json
import math
import pathlib
import subprocess
import sys

import keyring
from google import genai

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from synth_tutorials_tts import (  # noqa: E402
    BEAT_GAP_SEC,
    fmt_srt,
    fmt_vtt,
    probe_duration,
    split_caption_phrases,
    synth_beat,
)

REPO_ROOT = SCRIPT_DIR.parents[1]
CACHE_ROOT = REPO_ROOT / ".dev" / "video-cache" / "tutorials"
MP4_OUT_DIR = CACHE_ROOT / "mp4"
CAPTION_OUT_DIR = REPO_ROOT / "apps" / "opendv-website" / "public" / "video" / "tutorials"

TUT_ID = "tut-09-copilot-real-screen"
RAW_MP4 = MP4_OUT_DIR / f"{TUT_ID}-raw.mp4"
VOICED_MP4 = MP4_OUT_DIR / f"{TUT_ID}.mp4"
POSTER_WEBP = CAPTION_OUT_DIR / f"{TUT_ID}-poster.webp"

TTS_MODEL = "gemini-3.8-flash-tts"
TTS_VOICE = "Kore"
TARGET_LUFS = -16
TIMELAPSE_SPEED = 6.0
MIN_WAIT_SPAN_SEC = 12.0

BEAT_NARRATIONS: dict[str, str] = {
    "beat-1-setup-launch": (
        "Welcome to the Open-DV pure-CLI co-pilot walkthrough, captured live from a real "
        "interactive terminal. We list Open-DV's five bundled skills, export them into Claude "
        "Code, inspect our four asset-management source files in data, and launch Claude with "
        "modal widgets disabled so every checkpoint renders cleanly in Markdown."
    ),
    "beat-2-preflight-mode": (
        "Loaded with opendv-copilot, the agent runs doctor --probe to verify harnesses and "
        "parsing capabilities, explains the three grounding modes—fibo, glossary, and arbitrary—"
        "and pauses for our project choice."
    ),
    "beat-3-project-sources": (
        "At Checkpoint 1, we initialize am_copilot in asset_management using fibo mode, disable "
        "cross-provider critics to stay on the verified agy harness, and attach SQLite, Parquet, "
        "PDF, and Markdown sources—producing a Catalog table that flags scanned page four of the "
        "custody guide."
    ),
    "beat-4-ontology-discovery": (
        "Next, we approve scanned page four and run Stage 2 ontology discovery. Open-DV pauses "
        "at two real Clarification Holds—Security's business key and Filer versus Issuer CIK—"
        "while Claude inspects real source rows locally in DuckDB before presenting our options."
    ),
    "beat-5-holds-and-vault": (
        "We answer the holds by separating filer_cik and issuer cik into distinct collision "
        "scopes, validate full coverage across all fifty-eight columns, commit Graph A "
        "zero-point-one-point-zero, and launch the Balanced vault build, pausing cleanly at "
        "Steward Interrupt V7-Q-001."
    ),
    "beat-6-interrupt-duckdb-peek": (
        "Applying the initial five-binary-link suggestion triggers Open-DV's non-waivable "
        "structural gate V1 DV-STR-011 for chasm risk and stops safely as an uncertified draft, "
        "prompting us to unify the ESG relationships into a single six-way unit-of-work link."
    ),
    "beat-7-revise-certify-duckdb": (
        "Resuming the session, Claude supersedes the sticky five-link decision with "
        "dec-15c795fb and commits Graph A zero-point-one-point-one. Rebuilding in Balanced mode "
        "clears DV-STR-011 and pauses at four Horizon design interrupts—HQ-01 through HQ-04—"
        "grounded with live source counts."
    ),
    "beat-8-certify-duckdb-peek": (
        "Submitting our four Horizon answers certifies Wave 1 revision wave-1-c0355a87 with "
        "forty-eight entities across Bronze through Information Marts and seventy-four passing "
        "checks with zero blocking errors. Finally, storage compile, storage migrate loading "
        "two hundred twenty-seven rows, and storage query let us peek directly at live "
        "holdings inside DuckDB."
    ),
}


def load_parts() -> list[dict[str, object]]:
    specs = [
        (CACHE_ROOT / "tut-09-web-tty-raw.webm", CACHE_ROOT / "tut-09-web-tty-events.json"),
        (
            CACHE_ROOT / "tut-09-web-tty-part2-raw.webm",
            CACHE_ROOT / "tut-09-web-tty-part2-events.json",
        ),
        (
            CACHE_ROOT / "tut-09-web-tty-part3-raw.webm",
            CACHE_ROOT / "tut-09-web-tty-part3-events.json",
        ),
    ]
    parts: list[dict[str, object]] = []
    for webm_path, json_path in specs:
        if not webm_path.exists() or not json_path.exists():
            raise FileNotFoundError(f"Missing Web-TTY capture artifact: {webm_path} or {json_path}")
        events = json.loads(json_path.read_text(encoding="utf-8"))
        dur = probe_duration(webm_path)
        start_trim = float(events.get("resumeReadySec") or 0.0)
        parts.append(
            {
                "webm": webm_path,
                "events": events,
                "duration": dur,
                "startTrim": start_trim,
            }
        )
    return parts


def render_uncut_raw_mp4(parts: list[dict[str, object]]) -> None:
    filter_lines: list[str] = []
    concat_inputs: list[str] = []
    for idx, part in enumerate(parts):
        start = float(part["startTrim"])
        end = max(start + 0.1, float(part["duration"]))
        filter_lines.append(
            f"[{idx}:v]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS,"
            f"fps=30,scale=1920:1080:flags=lanczos,setsar=1[v{idx}];"
        )
        concat_inputs.append(f"[v{idx}]")
    filter_lines.append(f"{''.join(concat_inputs)}concat=n={len(parts)}:v=1:a=0[vout]")

    cmd = ["ffmpeg", "-y"]
    for part in parts:
        cmd.extend(["-i", str(part["webm"])])
    cmd.extend(
        [
            "-filter_complex",
            "\n".join(filter_lines),
            "-map",
            "[vout]",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(RAW_MP4),
        ]
    )
    subprocess.run(cmd, check=True)
    print(f"Rendered uncut 1x MP4: {RAW_MP4} ({probe_duration(RAW_MP4):.2f}s)", flush=True)


def build_paced_segments(
    parts: list[dict[str, object]],
) -> tuple[list[dict[str, object]], dict[str, float], float]:
    segments: list[dict[str, object]] = []
    beat_starts: dict[str, float] = {}
    paced_cursor = 0.0

    def add_seg(src_idx: int, start: float, end: float, speed: float, beat_id: str | None) -> None:
        nonlocal paced_cursor
        if end <= start + 0.05:
            return
        if beat_id and beat_id not in beat_starts:
            beat_starts[beat_id] = paced_cursor
        segments.append(
            {
                "srcIdx": src_idx,
                "start": start,
                "end": end,
                "speed": speed,
                "beatId": beat_id,
                "pacedStart": paced_cursor,
            }
        )
        paced_cursor += (end - start) / speed

    for idx, part in enumerate(parts):
        dur = float(part["duration"])
        cursor = float(part["startTrim"])
        beats = list(part["events"].get("beats", []))

        for beat in beats:
            b_id = str(beat["id"])
            b_start = max(cursor, float(beat["beatStartSec"]))
            if b_start > cursor + 0.05:
                add_seg(idx, cursor, b_start, 1.0, None)
                cursor = b_start

            b_end = min(dur, float(beat["beatEndSec"]))
            wait_start = max(cursor, float(beat["enterPressedSec"]) + 2.0)
            wait_end = min(b_end, float(beat["responseCompleteSec"]) - 3.5)

            if wait_end - wait_start > MIN_WAIT_SPAN_SEC:
                add_seg(idx, cursor, wait_start, 1.0, b_id)
                add_seg(idx, wait_start, wait_end, TIMELAPSE_SPEED, b_id)
                add_seg(idx, wait_end, b_end, 1.0, b_id)
            else:
                add_seg(idx, cursor, b_end, 1.0, b_id)
            cursor = b_end

        if dur > cursor + 0.1:
            add_seg(idx, cursor, dur, 1.0, None)

    return segments, beat_starts, paced_cursor


def synth_paced_audio_and_captions(
    beat_order: list[str],
    beat_starts: dict[str, float],
) -> tuple[pathlib.Path, list[tuple[float, float, str]], float]:
    api_key = keyring.get_password("gemini-api:api-key", "api-key")
    if not api_key:
        raise RuntimeError("Missing keyring credential gemini-api:api-key")
    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    audio_tracks: list[tuple[str, pathlib.Path, float, float]] = []
    cues: list[tuple[float, float, str]] = []
    prev_audio_end = 0.0

    for beat_id in beat_order:
        narration = BEAT_NARRATIONS[beat_id]
        wav_path, speech_dur = synth_beat(
            client,
            TTS_MODEL,
            TTS_VOICE,
            TARGET_LUFS,
            f"{TUT_ID}_{beat_id}",
            narration,
        )
        ideal_start = beat_starts.get(beat_id, prev_audio_end + BEAT_GAP_SEC)
        min_next = prev_audio_end + BEAT_GAP_SEC if prev_audio_end > 0 else ideal_start
        actual_start = max(ideal_start, min_next)
        speech_end = actual_start + speech_dur
        audio_tracks.append((beat_id, wav_path, actual_start, speech_end))

        phrases = split_caption_phrases(narration)
        weights = [max(8, len(p)) for p in phrases]
        total_w = sum(weights)
        cue_cur = actual_start
        for p_idx, (phrase, w) in enumerate(zip(phrases, weights, strict=True)):
            frac = w / total_w
            c_end = (
                speech_end
                if p_idx == len(phrases) - 1
                else min(speech_end, cue_cur + speech_dur * frac)
            )
            cues.append((cue_cur, c_end, phrase))
            cue_cur = c_end

        prev_audio_end = speech_end

    # Mix all positioned WAV clips into a single master WAV using ffmpeg adelay + amix.
    master_wav = CACHE_ROOT / "audio" / f"{TUT_ID}.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y"]
    filter_parts: list[str] = []
    mix_labels: list[str] = []
    for i, (_bid, wpath, start_sec, _end_sec) in enumerate(audio_tracks):
        cmd.extend(["-i", str(wpath)])
        delay_ms = max(0, round(start_sec * 1000))
        filter_parts.append(f"[{i}:a]adelay={delay_ms}|{delay_ms},apad=pad_dur=1[a{i}];")
        mix_labels.append(f"[a{i}]")

    total_audio_dur = prev_audio_end + 1.0
    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(audio_tracks)}:duration=longest:normalize=0,"
        f"atrim=0:{total_audio_dur:.3f},loudnorm=I={TARGET_LUFS}:TP=-1.5:LRA=11,"
        f"aresample=48000,aformat=channel_layouts=stereo[aout]"
    )
    cmd.extend(["-filter_complex", "\n".join(filter_parts), "-map", "[aout]", str(master_wav)])
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    CAPTION_OUT_DIR.mkdir(parents=True, exist_ok=True)
    vtt_lines = ["WEBVTT", ""]
    srt_lines: list[str] = []
    for ci, (cs, ce, ctxt) in enumerate(cues, start=1):
        vtt_lines.extend([str(ci), f"{fmt_vtt(cs)} --> {fmt_vtt(ce)}", ctxt, ""])
        srt_lines.extend([str(ci), f"{fmt_srt(cs)} --> {fmt_srt(ce)}", ctxt, ""])
    (CAPTION_OUT_DIR / f"{TUT_ID}.vtt").write_text("\n".join(vtt_lines), encoding="utf-8")
    (CAPTION_OUT_DIR / f"{TUT_ID}.srt").write_text("\n".join(srt_lines), encoding="utf-8")

    return master_wav, cues, probe_duration(master_wav)


def render_paced_voiced_mp4(
    parts: list[dict[str, object]],
    segments: list[dict[str, object]],
    paced_video_dur: float,
    master_wav: pathlib.Path,
    audio_dur: float,
) -> None:
    filter_lines: list[str] = []
    counts_by_src: dict[int, int] = {}
    for seg in segments:
        src_idx = int(seg["srcIdx"])
        counts_by_src[src_idx] = counts_by_src.get(src_idx, 0) + 1

    split_cursor: dict[int, int] = {}
    for src_idx, count in sorted(counts_by_src.items()):
        if count > 1:
            split_outs = "".join(f"[in{src_idx}_{k}]" for k in range(count))
            filter_lines.append(f"[{src_idx}:v]split={count}{split_outs};")
        split_cursor[src_idx] = 0

    seg_labels: list[str] = []
    for i, seg in enumerate(segments):
        src_idx = int(seg["srcIdx"])
        count = counts_by_src[src_idx]
        if count > 1:
            k = split_cursor[src_idx]
            split_cursor[src_idx] = k + 1
            in_label = f"[in{src_idx}_{k}]"
        else:
            in_label = f"[{src_idx}:v]"
        start = float(seg["start"])
        end = float(seg["end"])
        speed = float(seg["speed"])
        pts_factor = 1.0 / speed
        filter_lines.append(
            f"{in_label}trim=start={start:.3f}:end={end:.3f},"
            f"setpts={pts_factor:.6f}*(PTS-STARTPTS),fps=30,"
            f"scale=1920:1080:flags=lanczos,setsar=1[s{i}];"
        )
        seg_labels.append(f"[s{i}]")

    extra_hold = max(1.0, math.ceil((audio_dur - paced_video_dur + 1.5) * 10.0) / 10.0)
    filter_lines.append(
        f"{''.join(seg_labels)}concat=n={len(segments)}:v=1:a=0,"
        f"tpad=stop_mode=clone:stop_duration={extra_hold:.2f}[vout]"
    )

    audio_input_idx = len(parts)
    total_dur = max(paced_video_dur + 0.5, audio_dur + 0.5)
    cmd = ["ffmpeg", "-y"]
    for part in parts:
        cmd.extend(["-i", str(part["webm"])])
    cmd.extend(["-i", str(master_wav)])
    cmd.extend(
        [
            "-filter_complex",
            "\n".join(filter_lines),
            "-map",
            "[vout]",
            "-map",
            f"{audio_input_idx}:a",
            "-t",
            f"{total_dur:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(VOICED_MP4),
        ]
    )
    subprocess.run(cmd, check=True)
    print(
        f"Rendered paced + voiced MP4: {VOICED_MP4} ({probe_duration(VOICED_MP4):.2f}s)",
        flush=True,
    )


def extract_poster_webp(poster_sec: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{poster_sec:.2f}",
            "-i",
            str(VOICED_MP4),
            "-frames:v",
            "1",
            "-vf",
            "scale=1280:720:flags=lanczos",
            "-c:v",
            "libwebp",
            "-quality",
            "86",
            str(POSTER_WEBP),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"Extracted 1280x720 poster: {POSTER_WEBP}", flush=True)


def main() -> None:
    MP4_OUT_DIR.mkdir(parents=True, exist_ok=True)
    CAPTION_OUT_DIR.mkdir(parents=True, exist_ok=True)

    parts = load_parts()
    if RAW_MP4.exists() and RAW_MP4.stat().st_size > 0:
        print(
            f"Using existing uncut 1x MP4: {RAW_MP4} ({probe_duration(RAW_MP4):.2f}s)",
            flush=True,
        )
    else:
        render_uncut_raw_mp4(parts)

    segments, beat_starts, paced_video_dur = build_paced_segments(parts)
    beat_order = [
        str(b["id"])
        for part in parts
        for b in part["events"].get("beats", [])
    ]
    missing = [bid for bid in beat_order if bid not in BEAT_NARRATIONS]
    if missing:
        raise KeyError(f"Missing narration scripts for beat ids: {missing}")

    print(
        f"Paced video duration before narration pad: {paced_video_dur:.2f}s "
        f"across {len(segments)} segments"
    )
    for bid in beat_order:
        print(f"  {bid}: starts at {beat_starts[bid]:.2f}s")

    master_wav, cues, audio_dur = synth_paced_audio_and_captions(beat_order, beat_starts)
    render_paced_voiced_mp4(parts, segments, paced_video_dur, master_wav, audio_dur)

    poster_sec = max(1.0, probe_duration(VOICED_MP4) - 6.0)
    extract_poster_webp(poster_sec)

    summary = {
        "tutorialId": TUT_ID,
        "rawMp4": str(RAW_MP4),
        "rawDurationSec": round(probe_duration(RAW_MP4), 3),
        "voicedMp4": str(VOICED_MP4),
        "voicedDurationSec": round(probe_duration(VOICED_MP4), 3),
        "posterWebp": str(POSTER_WEBP),
        "beatOrder": beat_order,
        "beatStartsSec": {k: round(v, 3) for k, v in beat_starts.items()},
        "captionCuesCount": len(cues),
    }
    (CACHE_ROOT / f"{TUT_ID}-summary.json").write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
