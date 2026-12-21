#!/usr/bin/env python3
"""One-time offline generator for realistic multi-speaker Indian call-center background murmur.

Reads CARTESIA_API_KEY (or falls back to SARVAM_API_KEY) from .env, synthesizes 6 mundane
Telugu / Hindi / Indian English wholesale desk chatter lines across distinct speakers, mixes them
at staggered offsets through muffled bandpass + room reverb + seamless 34s circular crossfade,
and writes frontend/public/audio/call-center-ambience.mp3.
"""

from __future__ import annotations

import asyncio
import base64
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings  # noqa: E402
from app.voice.cartesia import list_cartesia_voices, synthesize_cartesia_bytes  # noqa: E402

OUT_MP3 = ROOT_DIR / "frontend" / "public" / "audio" / "call-center-ambience.mp3"

# 6 short mundane office / wholesale desk chatter lines (2 Telugu, 2 Hindi, 2 Indian English)
CHATTER_LINES: list[tuple[str, int, str]] = [
    (
        "te-IN",
        0,
        "రమేష్ గారు, హైదరాబాద్ డిస్పాచ్ బ్యాచ్ నంబర్ నోట్ చేసుకోండి, మధ్యాహ్నం వ్యాన్ రెండు గంటలకు బయలుదేరుతుంది, ఇన్వాయిస్ కాపీ వాట్సాప్ చేయండి.",
    ),
    (
        "hi-IN",
        0,
        "भाई साहब, शाम वाली गाड़ी का बिल चेक कर लीजिए, दो बॉक्स नीचे वाले गोदाम से निकलवाकर टैली शीट में चढ़ा दीजिए अभी।",
    ),
    (
        "en-IN",
        0,
        "Please double check the afternoon van route sheet and confirm tray counts for Secunderabad desk before updating the register.",
    ),
    (
        "te-IN",
        1,
        "అవును సార్, ఆ స్టాక్ షీట్ తెచ్చి డెస్క్ దగ్గర పెట్టండి, కౌంటర్ నంబర్ మూడు లో ప్యాకింగ్ పూర్తయిందో లేదో ఒకసారి చూడండి.",
    ),
    (
        "hi-IN",
        1,
        "अरे सुनो, दिल्ली रोड वाली स्लिप पर नंबर अपडेट कर दो, शाम पांच बजे तक सारे पार्सल स्कैन होकर लोड हो जाने चाहिए।",
    ),
    (
        "en-IN",
        1,
        "Got it, mark that ledger entry verified and ask the floor supervisor to check batch expiry dates on the top rack.",
    ),
]


async def _synthesize_clips(tmp_dir: Path, settings: Settings) -> list[Path]:
    catalog = await list_cartesia_voices(settings, force_refresh=False)
    by_lang = catalog.get("voices_by_lang") or {}
    defaults = catalog.get("recommended_defaults") or {}

    clip_paths: list[Path] = []
    for idx, (lang, voice_slot, text) in enumerate(CHATTER_LINES):
        bucket = by_lang.get(lang) or []
        voice_id = ""
        if len(bucket) > voice_slot:
            voice_id = str(bucket[voice_slot].get("id") or "")
        elif bucket:
            voice_id = str(bucket[0].get("id") or "")
        else:
            voice_id = str(defaults.get(lang) or "")

        if not voice_id:
            raise RuntimeError(f"No Cartesia voice_id found for {lang}")

        b64, _ms, err = await synthesize_cartesia_bytes(
            text=text,
            lang_code=lang,
            voice_id=voice_id,
            settings=settings,
            call_id="ambience-generator",
            speech_sample_rate=24000,
            pace=1.08 if idx % 2 == 0 else 0.96,
        )
        if not b64 or err:
            raise RuntimeError(f"TTS failed on clip {idx} ({lang}): {err}")

        wav_path = tmp_dir / f"clip_{idx}.wav"
        wav_path.write_bytes(base64.b64decode(b64))
        clip_paths.append(wav_path)
        print(f"Synthesized clip {idx + 1}/6 ({lang}, voice={voice_id[:8]}...)")

    return clip_paths


def _mix_ambience(clip_paths: list[Path], out_mp3: Path) -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required on PATH to mix call-center ambience")

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    # 12 overlapping staggered delayed streams + soft pink air bed -> muffled room reverb -> seamless 34s loop
    inputs: list[str] = []
    for p in clip_paths:
        inputs.extend(["-i", str(p)])

    # Uneven delays (ms) + slight tempo shifts so chatter never loops rhythmically
    schedule = [
        (0, 0, 1.00, 0.85),
        (1, 1650, 0.97, 0.78),
        (2, 3450, 1.03, 0.72),
        (3, 5300, 0.95, 0.80),
        (4, 7900, 1.02, 0.75),
        (5, 10200, 0.98, 0.82),
        (0, 12800, 0.93, 0.65),
        (3, 15900, 1.05, 0.68),
        (1, 18700, 1.02, 0.72),
        (4, 21400, 0.94, 0.70),
        (2, 24900, 0.96, 0.66),
        (5, 28300, 1.04, 0.74),
    ]

    filter_parts: list[str] = []
    mix_labels: list[str] = []
    for slot_i, (clip_idx, delay_ms, tempo, gain) in enumerate(schedule):
        lbl = f"s{slot_i}"
        filter_parts.append(
            f"[{clip_idx}:a]aformat=sample_rates=24000:channel_layouts=mono,"
            f"atempo={tempo:.2f},adelay={delay_ms}|{delay_ms},volume={gain:.2f}[{lbl}]"
        )
        mix_labels.append(f"[{lbl}]")

    # Add continuous faint pink air bed so gaps stay natural
    filter_parts.append(
        "anoisesrc=color=pink:sample_rate=24000:amplitude=0.018:duration=40,"
        "highpass=f=260,lowpass=f=2200[air]"
    )
    mix_labels.append("[air]")

    n_inputs = len(mix_labels)
    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={n_inputs}:duration=longest:dropout_transition=0:normalize=0,"
        # Telephone-muffled desk murmur: bandpass 280-2400 Hz + small room reflections
        "highpass=f=280,lowpass=f=2300,"
        "aecho=0.85:0.75:34|68|115:0.32|0.22|0.14,"
        "atrim=0:36,asetpts=PTS-STARTPTS,"
        "asplit=2[full][tail_src]"
    )
    # Circular crossfade: crossfade body [2..36s] with head [0..2s] over 2s for clickless wrap-around loop
    filter_parts.append("[full]atrim=start=2:end=36,asetpts=PTS-STARTPTS[body]")
    filter_parts.append("[tail_src]atrim=start=0:end=2,asetpts=PTS-STARTPTS[head]")
    filter_parts.append("[body][head]acrossfade=d=2.0:c1=tri:c2=tri,loudnorm=I=-22:LRA=4:TP=-2[out]")

    cmd = [
        "ffmpeg",
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[out]",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "96k",
        "-ac",
        "1",
        "-ar",
        "24000",
        str(out_mp3),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    print(f"Exported seamless loop -> {out_mp3} ({out_mp3.stat().st_size} bytes)")


async def main() -> None:
    if OUT_MP3.exists() and OUT_MP3.stat().st_size > 10_000:
        print(f"Asset already exists cleanly: {OUT_MP3} ({OUT_MP3.stat().st_size} bytes)")
        return

    env_file = ROOT_DIR / ".env"
    settings = Settings(_env_file=str(env_file)) if env_file.exists() else Settings()
    with tempfile.TemporaryDirectory(prefix="vo_ambience_") as tmp:
        clips = await _synthesize_clips(Path(tmp), settings)
        _mix_ambience(clips, OUT_MP3)


if __name__ == "__main__":
    asyncio.run(main())

