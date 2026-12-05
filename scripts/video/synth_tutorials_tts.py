"""Synthesize Kore voiceover tracks and synced .vtt/.srt captions for all 7 Workbench tutorials."""

from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import wave

import keyring
from google import genai

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MANIFEST_PATH = pathlib.Path(__file__).resolve().with_name("tutorials_manifest.json")
CACHE_ROOT = REPO_ROOT / ".dev" / "video-cache" / "tutorials"
WAV_CACHE = CACHE_ROOT / "wav"
AUDIO_OUT = CACHE_ROOT / "audio"
CAPTION_OUT = REPO_ROOT / "apps" / "opendv-website" / "public" / "video" / "tutorials"
BEAT_GAP_SEC = 0.35


def probe_duration(path: pathlib.Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


def fmt_vtt(sec: float) -> str:
    ms_total = max(0, round(sec * 1000))
    ms = ms_total % 1000
    s_total = ms_total // 1000
    s = s_total % 60
    m = (s_total // 60) % 60
    h = s_total // 3600
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def fmt_srt(sec: float) -> str:
    return fmt_vtt(sec).replace(".", ",")


def split_caption_phrases(text: str) -> list[str]:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    chunks: list[str] = []
    for sent in sentences:
        if len(sent) <= 88:
            chunks.append(sent)
            continue
        words = sent.split()
        cur: list[str] = []
        for w in words:
            cand = " ".join([*cur, w])
            if len(cand) > 76 and cur:
                chunks.append(" ".join(cur))
                cur = [w]
            else:
                cur.append(w)
        if cur:
            chunks.append(" ".join(cur))
    return chunks


def synth_beat(
    client: genai.Client,
    model: str,
    voice: str,
    target_lufs: int,
    beat_id: str,
    narration: str,
) -> tuple[pathlib.Path, float]:
    WAV_CACHE.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(
        json.dumps(
            {"model": model, "voice": voice, "targetLufs": target_lufs, "narration": narration},
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:16]
    raw_wav = WAV_CACHE / f"{beat_id}-{digest}-raw.wav"
    norm_wav = WAV_CACHE / f"{beat_id}-{digest}.wav"
    if not (norm_wav.exists() and norm_wav.stat().st_size > 0):
        interaction = client.interactions.create(
            model=model,
            input=[{"type": "user_input", "content": [{"type": "text", "text": narration}]}],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": voice}]},
        )
        if not interaction.output_audio or not interaction.output_audio.data:
            raise RuntimeError(f"No audio returned for {beat_id}")
        data = interaction.output_audio.data
        raw_wav.write_bytes(base64.b64decode(data) if isinstance(data, str) else bytes(data))
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(raw_wav),
                "-af",
                f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11",
                "-ar",
                "24000",
                "-ac",
                "1",
                str(norm_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print(f"TTS generated: {norm_wav.name}", flush=True)
    else:
        print(f"TTS cached: {norm_wav.name}", flush=True)
    return norm_wav, probe_duration(norm_wav)


def write_silence_wav(path: pathlib.Path, duration_sec: float) -> None:
    frames = max(1, round(24000 * duration_sec))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x00\x00" * frames)


def main() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    narrator = manifest["narrator"]
    api_key = keyring.get_password("gemini-api:api-key", "api-key")
    if not api_key:
        raise RuntimeError("Missing keyring credential gemini-api:api-key")
    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    AUDIO_OUT.mkdir(parents=True, exist_ok=True)
    CAPTION_OUT.mkdir(parents=True, exist_ok=True)
    gap_wav = CACHE_ROOT / "gap.wav"
    write_silence_wav(gap_wav, BEAT_GAP_SEC)

    timeline: dict[str, object] = {}
    for tut in manifest["tutorials"]:
        tut_id = tut["id"]
        concat_inputs: list[pathlib.Path] = []
        beats_meta: list[dict[str, object]] = []
        cues: list[tuple[float, float, str]] = []
        cursor = 0.0

        for idx, beat in enumerate(tut["beats"]):
            wav_path, speech_dur = synth_beat(
                client,
                narrator["model"],
                narrator["voice"],
                int(narrator["targetLufs"]),
                f"{tut_id}_{beat['id']}",
                beat["narration"],
            )
            has_gap = idx < len(tut["beats"]) - 1
            slot_dur = speech_dur + (BEAT_GAP_SEC if has_gap else 0.0)
            start_sec = cursor
            speech_end = cursor + speech_dur
            slot_end = cursor + slot_dur

            phrases = split_caption_phrases(beat["narration"])
            weights = [max(8, len(p)) for p in phrases]
            total_w = sum(weights)
            cue_cur = start_sec
            for p_idx, (phrase, w) in enumerate(zip(phrases, weights, strict=True)):
                frac = w / total_w
                c_end = (
                    speech_end
                    if p_idx == len(phrases) - 1
                    else min(speech_end, cue_cur + speech_dur * frac)
                )
                cues.append((cue_cur, c_end, phrase))
                cue_cur = c_end

            beats_meta.append(
                {
                    "id": beat["id"],
                    "label": beat["label"],
                    "narration": beat["narration"],
                    "startSec": round(start_sec, 3),
                    "speechEndSec": round(speech_end, 3),
                    "endSec": round(slot_end, 3),
                    "durationSec": round(slot_dur, 3),
                    "zoom": beat.get("zoom"),
                }
            )
            concat_inputs.append(wav_path)
            if has_gap:
                concat_inputs.append(gap_wav)
            cursor = slot_end

        list_txt = CACHE_ROOT / f"{tut_id}-audio.txt"
        list_txt.write_text(
            "".join(f"file '{p.as_posix()}'\n" for p in concat_inputs),
            encoding="utf-8",
        )
        out_wav = AUDIO_OUT / f"{tut_id}.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_txt),
                "-c",
                "copy",
                str(out_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        vtt_lines = ["WEBVTT", ""]
        srt_lines: list[str] = []
        for ci, (cs, ce, ctxt) in enumerate(cues, start=1):
            vtt_lines.extend([str(ci), f"{fmt_vtt(cs)} --> {fmt_vtt(ce)}", ctxt, ""])
            srt_lines.extend([str(ci), f"{fmt_srt(cs)} --> {fmt_srt(ce)}", ctxt, ""])
        (CAPTION_OUT / f"{tut_id}.vtt").write_text("\n".join(vtt_lines), encoding="utf-8")
        (CAPTION_OUT / f"{tut_id}.srt").write_text("\n".join(srt_lines), encoding="utf-8")

        total_dur = probe_duration(out_wav)
        timeline[tut_id] = {
            "audioWav": str(out_wav),
            "durationSec": round(total_dur, 3),
            "beats": beats_meta,
        }
        print(f"Compiled audio+captions {tut_id}: {total_dur:.2f}s ({len(cues)} cues)", flush=True)

    (CACHE_ROOT / "timeline.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
