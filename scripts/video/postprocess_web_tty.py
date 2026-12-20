"""Stitch and post-process real Web-TTY captures (agy + Gemini Helium: Parts 1 & 2).

Outputs both uncut raw and paced voiced MP4s.

Key guarantees:
  - Uses unique narration keys across all 26 beats
  - Synthesizes fresh Gemini Kore TTS WAVs (`_agy_` cache prefix) BEFORE video pacing
  - Extends each beat's final output frame with `tpad=stop_mode=clone` whenever
    `paced_beat_dur < speech_dur + BEAT_GAP_SEC`, keeping audio & video 1:1 synced
    with zero drift and generous reading time on every table, map, and scorecard.
"""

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
MIN_WAIT_SPAN_SEC = 10.0


def adaptive_timelapse_speed(wait_span: float) -> float:
    if wait_span <= MIN_WAIT_SPAN_SEC:
        return 1.0
    if wait_span <= 60.0:
        return 6.0
    if wait_span <= 180.0:
        return 16.0
    if wait_span <= 420.0:
        return 32.0
    return 60.0


# Concise, verbatim-grounded narrations explaining BOTH outputs on screen and decision rationale.
BEAT_NARRATIONS: dict[str, str] = {
    "beat-1-setup-launch": (
        "Welcome to the Open-DV pure-CLI co-pilot walkthrough, recorded live in a real terminal "
        "on the public Olist e-commerce dataset. We list the bundled skills, export them into "
        "Antigravity's agents folder, inspect the seven CSVs and notes, and launch agy with "
        "Gemini Helium High."
    ),
    "beat-2-kickoff": (
        "Instead of writing a long spec, we start with one short question: where do we start? "
        "Gemini Helium verifies Open-DV 2.4.0 and your agy provider, maps all eight files in data, "
        "and recommends arbitrary grounding with guided defaults before creating any project."
    ),
    "beat-3-init-and-profile": (
        "We name the project olist_commerce and ask if anything looks tricky. Profiling catches "
        "six traps right away: customer_id changes per order across 180 orders versus 157 real "
        "buyers, single-column key guesses miss composite items and payments, and ZIPs are "
        "masked while city and state need review."
    ),
    "beat-4-discover-glossary": (
        "Next we run concept discovery and pause at the draft glossary before locking vocabulary. "
        "Using four turns and 72,564 tokens, Open-DV drafts 38 terms—draft 43eb17ee710f—covering "
        "six core concepts, one reference code, six relationships, and 25 field-level terms."
    ),
    "beat-5-inspect-glossary": (
        "Before approving, we ask if the draft glossary matches our notes. Gemini Helium spots "
        "four subtle gaps: customer_id lumped into Customer aliases, split payments conflated "
        "with card installments, missing reference-table warnings, and omitted privacy and "
        "nullability notes."
    ),
    "beat-6-redraft-glossary": (
        "We ask for a redraft with those fixes. New draft 9d954218b532 boosts preview coverage to "
        "97.5 percent across 40 columns and fixes all four items—while transparently noting two "
        "minor wording drops on delivery dates and order items so we can decide knowingly."
    ),
    "beat-6b-approve-glossary": (
        "With the key semantics tightened, we approve glossary 9d954218b532 and finish grounding. "
        "Open-DV pauses at steward hold run4-cc9ea3a681 with two high-lock-in decisions: the "
        "split-payment grain on order payments and the durable key for returning customers."
    ),
    "beat-7a-ask-s2-tradeoff-1": (
        "We ask for trade-offs before deciding. Dropping payment_sequential overwrites 60 "
        "concurrent split-payment lines across 240 rows, while keying Customer on customer_id "
        "drives repeat-buyer retention down to zero percent across 23 repeat orders—making both "
        "choices clear."
    ),
    "beat-7b-resolve-s2-hold-1": (
        "We accept the recommended keys and grounding completes with 39 of 40 columns staged, "
        "one column needing confirmation, and zero unmapped. All three customer location columns "
        "are flagged PII, and both OrderItem and OrderPayment carry composite keys."
    ),
    "beat-8-review-concepts": (
        "Asking if anything looks off before commit catches four issues: a radial starburst "
        "warning from duplicate inverse edges on Order, product_category_name bound only as a "
        "relationship, nullable customer_unique_id, and product_photos_qty mistakenly tagged as "
        "an enum."
    ),
    "beat-8b-fix-concepts": (
        "We apply those fixes and inspect the diff. Duplicate relationships drop from 12 to 7, "
        "customer_unique_id becomes non-null, payment_type gains its enum binding, and "
        "product_photos_qty leaves enumerations—while keeping quarantine tags explicit for commit."
    ),
    "beat-9-commit-and-build": (
        "We commit the ontology and launch a balanced Data Vault build. Run6-45d5d4434e stops as "
        "an uncertified draft at attempt four with two blockers: real customer 4c937445 has two "
        "postal codes in one load, and the leftover SellerId edge duplicates four OrderItem "
        "attributes."
    ),
    "beat-10a-ask-s3-tradeoff-1": (
        "Asking why, Gemini Helium recommends fixing the root cause rather than waiving "
        "DV-STR-019. Because DV-DYN-004 requires a rebuild anyway, dropping the redundant "
        "SellerId edge removes permanent waiver debt and keeps links pure—foreign hash keys only."
    ),
    "beat-10b-resolve-s3-hold-1": (
        "Committing ont-1.0.0-b391a39d clears DV-STR-019, DV-DYN-004, and PII isolation, "
        "introducing a clean Same-As Link crosswalk for customer_id. Only one intentional rule "
        "fires: DV-STR-018 because keeping the 71-row category lookup out of Hubs honors our "
        "domain notes."
    ),
    "beat-10a-ask-s3-tradeoff-2": (
        "We ask for the trade-off on DV-STR-018. Recording an audited waiver linked to decision "
        "dec-8964be46 documents our design transparently, avoiding a bloated Hub, Satellite, and "
        "Mart view just to translate 71 rarely changing Portuguese category codes."
    ),
    "beat-10b-resolve-s3-hold-2": (
        "After waiving the lookup and tuning PII isolation, runs three and four clear business "
        "and privacy checks—but optional bridge and effectivity helpers over "
        "sal_customer_surrogate cause a minor column-name oscillation within the four-attempt "
        "repair cap."
    ),
    "beat-10a-ask-s3-tradeoff-3": (
        "We compare tightening the decision versus switching providers. Dropping optional Wave 1 "
        "bridges over the Same-As Link fixes the exact cause with zero data loss, keeping our "
        "active agy provider consistent and leaving convenience bridges additive for Wave 2."
    ),
    "beat-10b-resolve-s3-hold-3": (
        "Revising dec-24f30156 pays off immediately: all V1 through V6 checks and DuckDB proofs "
        "pass on Attempt 1! The V7 semantic critic then pauses on order payments—recommending a "
        "Multi-Active Satellite on hub_order instead of locking a sequence key inside a Hub."
    ),
    "beat-10a-ask-s3-tradeoff-4": (
        "Asking for the trade-off shows pure Data Vault 2.0 hygiene versus instant convenience: "
        "payment_sequential only exists inside an order, so a Multi-Active Satellite prevents a "
        "permanent composite Hub lock-in and clears advisory DV-AP-004."
    ),
    "beat-10b-resolve-s3-hold-4": (
        "With OrderPayment moved into mas_order_olist_order_payments, Attempt 1 passes every "
        "check again! Now the V7 critic flags the exact parallel on OrderItem: order_item_id is "
        "a per-order line counter, offering a textbook three-way Link with degenerate key."
    ),
    "beat-10a-ask-s3-tradeoff-5": (
        "We ask why before choosing. Consistent with payments, dropping hub_orderitem produces "
        "a clean four-core-entity star—Customer, Order, Product, and Seller—with full pricing "
        "history in a Link Satellite, trading easier future item-level links for Wave 1 purity."
    ),
    "beat-10b-resolve-s3-hold-5": (
        "Choosing the three-way Link passes V1 through V7 and reaches the final V8 Horizon "
        "Critic on run6-ff0dd83c1e. Three future-proofing questions pause for confirmation: local "
        "versus global keys, single-active order and seller history, and ingestion-time load_dts "
        "tracking."
    ),
    "beat-11a-ask-horizon-1": (
        "We check the trade-offs on all three Horizon assumptions. Each recommended default "
        "matches what actually exists in our CSVs—keeping TIER_3_LOCAL_SCOPED keys for additive "
        "crosswalks, flat 1:1 active views, and load_dts tracking with zero invented timestamps."
    ),
    "beat-11b-accept-horizon-1": (
        "Accepting those assumptions certifies wave-1-275b5d87 at grade A, 100.0 out of 100—"
        "up from a 96.06 raw score before ten accepted deductions! Out of 80 checks, 78 pass and "
        "2 carry intentional waivers, backed by four active decisions and four audited waivers."
    ),
    "beat-12-review-vault-outputs": (
        "Here we review the certified entity map, six-pillar scorecard, and 20 lock-in "
        "constraints. Customer location stays isolated in sat_customer_olist_customers_pii off "
        "hub_customer_surrogate so multi-address buyers never collide, while "
        "mas_order_olist_order_payments preserves all 240 payment lines."
    ),
    "beat-13-compile-and-query": (
        "Finally, Open-DV compiles DuckDB SQL plus 29 dbt models, migrates locally, and runs "
        "live queries on our real Olist data: vw_customer_current returns exactly 157 unique "
        "buyers with zero PII columns, and mas_order_olist_order_payments holds all 240 real "
        "split-payment rows plus one ghost record—including order 009AC365 split across credit "
        "card and four vouchers."
    ),
}


def load_parts() -> list[dict[str, object]]:
    specs = [
        (CACHE_ROOT / "tut-09-agy-raw.webm", CACHE_ROOT / "tut-09-agy-events.json"),
        (CACHE_ROOT / "tut-09-agy-part2-raw.webm", CACHE_ROOT / "tut-09-agy-part2-events.json"),
    ]
    parts: list[dict[str, object]] = []
    seen_counts: dict[str, int] = {}
    for webm_path, json_path in specs:
        if not webm_path.exists() or not json_path.exists():
            raise FileNotFoundError(f"Missing Web-TTY capture artifact: {webm_path} or {json_path}")
        events = json.loads(json_path.read_text(encoding="utf-8"))
        dur = probe_duration(webm_path)
        if dur <= 0:
            raise RuntimeError(f"Invalid duration for {webm_path}: {dur}")
        start_trim = float(events.get("resumeReadySec") or 0.0)
        raw_total = events.get("totalDurationSec")
        end_trim = min(dur, float(raw_total)) if raw_total else dur

        # Assign unique narration key for repeated beat IDs (e.g. beat-11a-ask-hold#1 / #2).
        raw_beats = list(events.get("beats", []))
        id_totals: dict[str, int] = {}
        for b in raw_beats:
            bid = str(b["id"])
            id_totals[bid] = id_totals.get(bid, 0) + 1
        for b in raw_beats:
            bid = str(b["id"])
            if id_totals[bid] > 1 or seen_counts.get(bid, 0) > 0:
                idx = seen_counts.get(bid, 0) + 1
                seen_counts[bid] = idx
                b["_narrKey"] = f"{bid}#{idx}"
            else:
                seen_counts[bid] = 1
                b["_narrKey"] = bid
        events["beats"] = raw_beats

        parts.append(
            {
                "webm": webm_path,
                "events": events,
                "duration": dur,
                "startTrim": start_trim,
                "endTrim": end_trim,
            }
        )
    return parts


def render_uncut_raw_mp4(parts: list[dict[str, object]]) -> None:
    filter_lines: list[str] = []
    concat_inputs: list[str] = []
    for idx, part in enumerate(parts):
        start = float(part["startTrim"])
        end = max(start + 0.1, float(part["endTrim"]))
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
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(RAW_MP4),
        ]
    )
    subprocess.run(cmd, check=True)
    print(f"Rendered uncut 1x MP4: {RAW_MP4} ({probe_duration(RAW_MP4):.2f}s)", flush=True)


def synth_all_beats(
    beat_keys: list[str],
) -> tuple[dict[str, pathlib.Path], dict[str, float]]:
    api_key = keyring.get_password("gemini-api:api-key", "api-key")
    if not api_key:
        raise RuntimeError("Missing keyring credential gemini-api:api-key")
    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    wav_map: dict[str, pathlib.Path] = {}
    dur_map: dict[str, float] = {}
    for key in beat_keys:
        narration = BEAT_NARRATIONS[key]
        cache_name = f"{TUT_ID}_agy_{key.replace('#', '_')}"
        wav_path, speech_dur = synth_beat(
            client,
            TTS_MODEL,
            TTS_VOICE,
            TARGET_LUFS,
            cache_name,
            narration,
        )
        wav_map[key] = wav_path
        dur_map[key] = speech_dur
        print(f"  TTS {key}: {speech_dur:.2f}s", flush=True)
    return wav_map, dur_map


def build_synced_segments(
    parts: list[dict[str, object]],
    speech_durs: dict[str, float],
) -> tuple[list[dict[str, object]], dict[str, float], float]:
    segments: list[dict[str, object]] = []
    beat_starts: dict[str, float] = {}
    paced_cursor = 0.0

    def add_seg(
        src_idx: int,
        start: float,
        end: float,
        speed: float,
        beat_key: str | None,
        pad_after: float = 0.0,
    ) -> None:
        nonlocal paced_cursor
        if end <= start + 0.05:
            return
        if beat_key and beat_key not in beat_starts:
            beat_starts[beat_key] = paced_cursor
        segments.append(
            {
                "srcIdx": src_idx,
                "start": start,
                "end": end,
                "speed": speed,
                "padAfter": pad_after,
                "beatKey": beat_key,
                "pacedStart": paced_cursor,
            }
        )
        paced_cursor += ((end - start) / speed) + pad_after

    for idx, part in enumerate(parts):
        dur = float(part["endTrim"])
        cursor = float(part["startTrim"])
        beats = list(part["events"].get("beats", []))

        for beat in beats:
            b_key = str(beat["_narrKey"])
            b_start = max(cursor, float(beat["beatStartSec"]))
            if b_start > cursor + 0.05:
                add_seg(idx, cursor, b_start, 1.0, None)
                cursor = b_start

            b_end = min(dur, float(beat["beatEndSec"]))
            wait_start = max(cursor, float(beat["enterPressedSec"]) + 1.5)
            wait_end = min(b_end, float(beat["responseCompleteSec"]) - 2.5)
            wait_span = wait_end - wait_start

            local_segs: list[tuple[float, float, float]] = []
            if wait_span > MIN_WAIT_SPAN_SEC:
                speed = adaptive_timelapse_speed(wait_span)
                if wait_start > cursor + 0.05:
                    local_segs.append((cursor, wait_start, 1.0))
                local_segs.append((wait_start, wait_end, speed))
                if b_end > wait_end + 0.05:
                    local_segs.append((wait_end, b_end, 1.0))
            else:
                local_segs.append((cursor, b_end, 1.0))

            paced_beat_dur = sum((e - s) / sp for s, e, sp in local_segs)
            needed_dur = speech_durs[b_key] + BEAT_GAP_SEC
            pad_after = max(0.0, needed_dur - paced_beat_dur)

            for s_idx, (s, e, sp) in enumerate(local_segs):
                p = pad_after if s_idx == len(local_segs) - 1 else 0.0
                add_seg(idx, s, e, sp, b_key, pad_after=p)
            cursor = b_end

        if dur > cursor + 0.1:
            add_seg(idx, cursor, dur, 1.0, None)

    return segments, beat_starts, paced_cursor


def build_audio_and_captions(
    beat_keys: list[str],
    beat_starts: dict[str, float],
    wav_map: dict[str, pathlib.Path],
    speech_durs: dict[str, float],
    total_video_dur: float,
) -> tuple[pathlib.Path, list[tuple[float, float, str]], dict[str, dict[str, float]]]:
    audio_tracks: list[tuple[str, pathlib.Path, float, float]] = []
    audio_timings: dict[str, dict[str, float]] = {}
    cues: list[tuple[float, float, str]] = []

    for key in beat_keys:
        start_sec = beat_starts[key]
        dur = speech_durs[key]
        end_sec = start_sec + dur
        audio_tracks.append((key, wav_map[key], start_sec, end_sec))
        audio_timings[key] = {
            "startSec": round(start_sec, 3),
            "endSec": round(end_sec, 3),
            "durationSec": round(dur, 3),
        }
        narration = BEAT_NARRATIONS[key]
        phrases = split_caption_phrases(narration)
        weights = [max(8, len(p)) for p in phrases]
        total_w = sum(weights)
        cue_cur = start_sec
        for p_idx, (phrase, w) in enumerate(zip(phrases, weights, strict=True)):
            frac = w / total_w
            c_end = end_sec if p_idx == len(phrases) - 1 else min(end_sec, cue_cur + dur * frac)
            cues.append((cue_cur, c_end, phrase))
            cue_cur = c_end

    master_wav = CACHE_ROOT / "audio" / f"{TUT_ID}-agy.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y"]
    filter_parts: list[str] = []
    mix_labels: list[str] = []
    for i, (_key, wpath, start_sec, _end_sec) in enumerate(audio_tracks):
        cmd.extend(["-i", str(wpath)])
        delay_ms = max(0, round(start_sec * 1000))
        filter_parts.append(f"[{i}:a]adelay={delay_ms}|{delay_ms},apad=pad_dur=1[a{i}];")
        mix_labels.append(f"[a{i}]")

    target_audio_dur = max(total_video_dur, max(e for _, _, _, e in audio_tracks) + 1.0)
    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(audio_tracks)}:duration=longest:normalize=0,"
        f"atrim=0:{target_audio_dur:.3f},loudnorm=I={TARGET_LUFS}:TP=-1.5:LRA=11,"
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
    return master_wav, cues, audio_timings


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
        pad_after = float(seg["padAfter"])
        pts_factor = 1.0 / speed
        pad_clause = (
            f",tpad=stop_mode=clone:stop_duration={pad_after:.3f}" if pad_after > 0.02 else ""
        )
        filter_lines.append(
            f"{in_label}trim=start={start:.3f}:end={end:.3f},"
            f"setpts={pts_factor:.6f}*(PTS-STARTPTS),fps=30,"
            f"scale=1920:1080:flags=lanczos,setsar=1{pad_clause}[s{i}];"
        )
        seg_labels.append(f"[s{i}]")

    extra_hold = max(0.5, math.ceil((audio_dur - paced_video_dur + 0.5) * 10.0) / 10.0)
    filter_lines.append(
        f"{''.join(seg_labels)}concat=n={len(segments)}:v=1:a=0,"
        f"tpad=stop_mode=clone:stop_duration={extra_hold:.2f}[vout]"
    )

    audio_input_idx = len(parts)
    total_dur = max(paced_video_dur + 0.25, audio_dur + 0.25)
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
    beat_keys = [str(b["_narrKey"]) for part in parts for b in part["events"].get("beats", [])]
    missing = [k for k in beat_keys if k not in BEAT_NARRATIONS]
    if missing:
        raise KeyError(f"Missing narration scripts for beat keys: {missing}")

    render_uncut_raw_mp4(parts)

    wav_map, speech_durs = synth_all_beats(beat_keys)
    segments, beat_starts, paced_video_dur = build_synced_segments(parts, speech_durs)

    print(
        f"Synced paced video duration: {paced_video_dur:.2f}s across {len(segments)} segments",
        flush=True,
    )
    for k in beat_keys:
        print(f"  {k}: starts={beat_starts[k]:.2f}s, speech={speech_durs[k]:.2f}s", flush=True)

    master_wav, cues, audio_timings = build_audio_and_captions(
        beat_keys,
        beat_starts,
        wav_map,
        speech_durs,
        paced_video_dur,
    )
    audio_dur = probe_duration(master_wav)
    render_paced_voiced_mp4(parts, segments, paced_video_dur, master_wav, audio_dur)

    # Extract poster from the entity map / scorecard beat (beat-12-review-vault-outputs).
    poster_sec = max(
        1.0, beat_starts.get("beat-12-review-vault-outputs", paced_video_dur - 10.0) + 12.0
    )
    extract_poster_webp(min(poster_sec, probe_duration(VOICED_MP4) - 2.0))

    summary = {
        "tutorialId": TUT_ID,
        "rawMp4": str(RAW_MP4),
        "rawDurationSec": round(probe_duration(RAW_MP4), 3),
        "voicedMp4": str(VOICED_MP4),
        "voicedDurationSec": round(probe_duration(VOICED_MP4), 3),
        "posterWebp": str(POSTER_WEBP),
        "beatOrder": beat_keys,
        "beatStartsSec": {k: round(v, 3) for k, v in beat_starts.items()},
        "audioTimings": audio_timings,
        "captionCuesCount": len(cues),
    }
    (CACHE_ROOT / f"{TUT_ID}-summary.json").write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
