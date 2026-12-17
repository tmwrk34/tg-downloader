"""
2.5D Animated Video Note (Circle) Renderer for Telegram powered by LivLiv `.livliv` Rigs.

Renders expressive 384x384 MP4 (H.264 + AAC) video notes directly in Python using
Pillow + NumPy + FFmpeg with zero headless browser overhead:
- Synthesizes speech via `edge-tts` (`synthesize_speech_mp3`).
- Extracts per-frame RMS loudness, syllable onset peaks, and zero-crossing rate (ZCR)
  from 16 kHz PCM audio via FFmpeg + NumPy.
- Drives multi-layer `.livliv` character rigs (Elio `k02.livliv`, Lilith `v05.livliv`)
  with spring-damper head/hair physics, 5-viseme lip-sync, eye saccades, blinking,
  layered facial expressions (`neutral`, `smile`, `shy`, `angry`, `sad`), and an
  audio-reactive voice ring.

Characters: LivLiv (livliv.ai)
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import math
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from services.voice.livliv_rig import (
    VALID_EMOTIONS,
    LivLivRig,
    RigAnimator,
    detect_emotion_from_text,
    load_livliv_rig,
)
from services.voice.tts import DEFAULT_TTS_VOICE, synthesize_speech_mp3

logger = logging.getLogger(__name__)

AVATARS_ROOT = Path(__file__).resolve().parent.parent.parent / "assets" / "avatars"
LIVLIV_ROOT = AVATARS_ROOT / "livliv"
DEFAULT_AVATAR_ID = "elio"
CIRCLE_SIZE = 384
RENDER_FPS = 30
MAX_CIRCLE_SECONDS = 45.0
PCM_SAMPLE_RATE = 16000

# Seamless migration from legacy PNGTuber IDs
_AVATAR_ALIASES: dict[str, str] = {
    "bard": "elio",
    "anime": "lilith",
}


@dataclass(frozen=True)
class AvatarPreset:
    avatar_id: str
    name: str
    description: str
    livliv_file: str
    ring_rgb: tuple[int, int, int]
    backdrop_colors: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]

    @property
    def display_label(self) -> str:
        return f"{self.name} — {self.description}"

    @property
    def archive_path(self) -> Path:
        return LIVLIV_ROOT / self.livliv_file


AVATARS: tuple[AvatarPreset, ...] = (
    AvatarPreset(
        avatar_id="elio",
        name="🤵 Еліо",
        description="Чоловічий 2.5D-ріг (LivLiv)",
        livliv_file="k02.livliv",
        ring_rgb=(245, 185, 85),
        backdrop_colors=((50, 38, 28), (15, 15, 22), (240, 175, 85)),
    ),
    AvatarPreset(
        avatar_id="lilith",
        name="😈 Ліліт",
        description="Жіночий 2.5D-ріг (LivLiv)",
        livliv_file="v05.livliv",
        ring_rgb=(210, 105, 255),
        backdrop_colors=((54, 24, 78), (16, 10, 26), (210, 95, 255)),
    ),
)

_AVATAR_MAP: dict[str, AvatarPreset] = {a.avatar_id: a for a in AVATARS}
_RIG_CACHE: dict[str, LivLivRig] = {}
_PREVIEW_CACHE: dict[str, bytes] = {}


def get_avatar_by_id(avatar_id: str | None) -> AvatarPreset:
    if avatar_id:
        resolved = _AVATAR_ALIASES.get(avatar_id, avatar_id)
        if resolved in _AVATAR_MAP:
            return _AVATAR_MAP[resolved]
    return _AVATAR_MAP[DEFAULT_AVATAR_ID]


def get_avatar_index(avatar_id: str | None) -> int:
    resolved = _AVATAR_ALIASES.get(avatar_id or "", avatar_id or "")
    for idx, av in enumerate(AVATARS):
        if av.avatar_id == resolved:
            return idx
    return 0


def _get_rig(avatar_id: str) -> LivLivRig:
    preset = get_avatar_by_id(avatar_id)
    cached = _RIG_CACHE.get(preset.avatar_id)
    if cached is not None:
        return cached
    if not preset.archive_path.is_file():
        raise FileNotFoundError(f"LivLiv rig archive not found: {preset.archive_path}")
    rig = load_livliv_rig(
        preset.archive_path,
        viewport_size=CIRCLE_SIZE,
        backdrop_colors=preset.backdrop_colors,
    )
    _RIG_CACHE[preset.avatar_id] = rig
    return rig


def get_avatar_preview_image(avatar_id: str) -> bytes:
    """Return JPEG preview bytes of the avatar's framed 2.5D portrait for `/avatar`."""
    preset = get_avatar_by_id(avatar_id)
    cached = _PREVIEW_CACHE.get(preset.avatar_id)
    if cached is not None:
        return cached

    rig = _get_rig(preset.avatar_id)
    animator = RigAnimator(rig, fps=RENDER_FPS, emotion="neutral")
    frame = animator.render_frame(0, loud=0.0, onset=0.0, zcr=0.0)
    buf = io.BytesIO()
    frame.save(buf, format="JPEG", quality=92)
    preview_bytes = buf.getvalue()
    _PREVIEW_CACHE[preset.avatar_id] = preview_bytes
    return preview_bytes


def _extract_audio_features(
    mp3_path: Path,
    fps: int = RENDER_FPS,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """
    Decode MP3 to 16 kHz mono PCM via ffmpeg and compute per-frame:
    - `loud`: smoothed normalized RMS loudness in `[0.0, 1.0]`
    - `onset`: positive loudness jump (syllable/word emphasis detector) in `[0.0, 1.0]`
    - `zcr`: normalized zero-crossing rate in `[0.0, 1.0]` for multi-viseme selection
    - `duration`: total audio duration in seconds
    """
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(mp3_path),
        "-t",
        str(MAX_CIRCLE_SECONDS),
        "-f",
        "s16le",
        "-ac",
        "1",
        "-ar",
        str(PCM_SAMPLE_RATE),
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=False, timeout=30)
    if res.returncode != 0 or not res.stdout:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg PCM decode failed: {err or res.returncode}")

    samples = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    duration = len(samples) / float(PCM_SAMPLE_RATE)
    num_frames = max(1, int(math.ceil(duration * fps)))
    samples_per_frame = max(1, int(PCM_SAMPLE_RATE / fps))

    rms = np.zeros(num_frames, dtype=np.float32)
    zcr = np.zeros(num_frames, dtype=np.float32)
    for i in range(num_frames):
        start = i * samples_per_frame
        chunk = samples[start : start + samples_per_frame]
        if chunk.size > 1:
            rms[i] = float(np.sqrt(np.mean(chunk * chunk)))
            crossings = np.sum((chunk[:-1] * chunk[1:]) < 0.0)
            zcr[i] = float(crossings) / float(chunk.size - 1)

    ref_rms = float(np.percentile(rms, 95)) if rms.size > 0 else 0.0
    norm_rms = np.clip(rms / ref_rms, 0.0, 1.0) if ref_rms > 1e-4 else np.zeros_like(rms)

    ref_zcr = float(np.percentile(zcr, 95)) if zcr.size > 0 else 0.0
    norm_zcr = np.clip(zcr / ref_zcr, 0.0, 1.0) if ref_zcr > 1e-4 else np.zeros_like(zcr)

    # Smooth loudness with fast attack, natural release
    smoothed = np.zeros_like(norm_rms)
    onset = np.zeros_like(norm_rms)
    prev = 0.0
    for i, val in enumerate(norm_rms):
        v = float(val)
        delta = max(0.0, v - prev)
        onset[i] = delta
        alpha = 0.62 if v > prev else 0.38
        prev = alpha * v + (1.0 - alpha) * prev
        smoothed[i] = prev

    return smoothed, onset, norm_zcr, duration


def _render_circle_sync(
    mp3_bytes: bytes,
    avatar_id: str = DEFAULT_AVATAR_ID,
    fps: int = RENDER_FPS,
    emotion: str | None = None,
    text: str = "",
) -> tuple[bytes, int]:
    """Synchronous CPU-bound 2.5D LivLiv video_note render returning `(mp4_bytes, duration_sec)`."""
    preset = get_avatar_by_id(avatar_id)
    rig = _get_rig(preset.avatar_id)
    resolved_emotion = emotion if emotion in VALID_EMOTIONS else detect_emotion_from_text(text)

    with tempfile.TemporaryDirectory(prefix="avatar_circle_") as tmp:
        tmp_dir = Path(tmp)
        mp3_path = tmp_dir / "speech.mp3"
        mp4_path = tmp_dir / "circle.mp4"
        mp3_path.write_bytes(mp3_bytes)

        loud_env, onset_env, zcr_env, duration = _extract_audio_features(mp3_path, fps=fps)
        num_frames = len(loud_env)

        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{CIRCLE_SIZE}x{CIRCLE_SIZE}",
            "-r",
            str(fps),
            "-i",
            "pipe:0",
            "-i",
            str(mp3_path),
            "-t",
            str(MAX_CIRCLE_SECONDS),
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]

        proc = subprocess.Popen(
            ffmpeg_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None
        try:
            animator = RigAnimator(rig, fps=fps, emotion=resolved_emotion)
            r_col, g_col, b_col = preset.ring_rgb

            for i in range(num_frames):
                loud = float(loud_env[i])
                onset = float(onset_env[i])
                zcr = float(zcr_env[i])

                frame = animator.render_frame(i, loud=loud, onset=onset, zcr=zcr)

                # Subtle alpha-blended audio-reactive glow ring around the circle perimeter
                if loud > 0.12:
                    intensity = min(1.0, loud * 1.1)
                    ring_overlay = Image.new("RGBA", (CIRCLE_SIZE, CIRCLE_SIZE), (0, 0, 0, 0))
                    draw = ImageDraw.Draw(ring_overlay)
                    alpha = int(round(195 * intensity))
                    width = 3 + int(round(intensity * 3))
                    draw.ellipse(
                        (2, 2, CIRCLE_SIZE - 3, CIRCLE_SIZE - 3),
                        outline=(r_col, g_col, b_col, alpha),
                        width=width,
                    )
                    frame = Image.alpha_composite(frame.convert("RGBA"), ring_overlay).convert(
                        "RGB"
                    )

                proc.stdin.write(frame.tobytes())
        finally:
            proc.stdin.close()

        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait(timeout=60)
        if ret != 0 or not mp4_path.is_file():
            err = stderr_bytes.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ffmpeg video_note encode failed: {err or ret}")

        return mp4_path.read_bytes(), max(1, int(round(duration)))


@contextlib.asynccontextmanager
async def _transcode_slot() -> AsyncIterator[None]:
    """Acquire a shared CPU transcode slot from `bot.worker_limiter` when available."""
    bot_mod = sys.modules.get("bot")
    limiter = getattr(bot_mod, "worker_limiter", None)
    acquire = getattr(limiter, "acquire_transcode", None)
    if callable(acquire):
        async with acquire():
            yield
        return
    yield


async def render_avatar_video_note(
    text: str,
    *,
    voice: str = DEFAULT_TTS_VOICE,
    avatar_id: str = DEFAULT_AVATAR_ID,
    emotion: str | None = None,
    rate: str = "+0%",
    pitch: str = "+0Hz",
) -> tuple[bytes, int]:
    """Synthesize speech and render a 384x384 animated 2.5D LivLiv Telegram video note (MP4)."""
    mp3_bytes = await synthesize_speech_mp3(text, voice=voice, rate=rate, pitch=pitch)
    async with _transcode_slot():
        return await asyncio.to_thread(
            _render_circle_sync,
            mp3_bytes,
            avatar_id,
            RENDER_FPS,
            emotion,
            text,
        )
