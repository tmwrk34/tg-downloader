"""
Lightweight 2.5D PNGTuber Video Note (Circle) Renderer for Telegram.

Renders 384x384 MP4 (H.264 + AAC) video notes directly in Python using Pillow + NumPy + FFmpeg
with zero headless browser overhead:
- Synthesizes speech via `edge-tts` (`synthesize_speech_mp3`).
- Extracts per-frame RMS loudness envelope from PCM audio via FFmpeg + NumPy.
- Composites 4 expression sprites (`idle`, `blink`, `talk_mid`, `talk_open`) with smooth
  breathing sway, audio-reactive PNGTuber talk bounce, natural blinking, and a subtle
  glowing voice ring around the circular frame.
"""

from __future__ import annotations

import asyncio
import logging
import math
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from services.tts import DEFAULT_TTS_VOICE, synthesize_speech_mp3

logger = logging.getLogger(__name__)

AVATARS_ROOT = Path(__file__).resolve().parent.parent / "assets" / "avatars"
DEFAULT_AVATAR_ID = "bard"
CIRCLE_SIZE = 384
OVERSCAN_SIZE = 412  # 14px margin on each side for breathing/bounce without black borders
RENDER_FPS = 24
MAX_CIRCLE_SECONDS = 45.0
PCM_SAMPLE_RATE = 16000


@dataclass(frozen=True)
class AvatarPreset:
    avatar_id: str
    name: str
    description: str
    ring_rgb: tuple[int, int, int]

    @property
    def display_label(self) -> str:
        return f"{self.name} — {self.description}"

    @property
    def asset_dir(self) -> Path:
        return AVATARS_ROOT / self.avatar_id


AVATARS: tuple[AvatarPreset, ...] = (
    AvatarPreset(
        avatar_id="bard",
        name="🎭 Бард",
        description="Таверна, тепле світло",
        ring_rgb=(255, 196, 70),
    ),
    AvatarPreset(
        avatar_id="anime",
        name="🎀 Аніме-дівчина",
        description="VTuber, неон",
        ring_rgb=(190, 120, 255),
    ),
)

_AVATAR_MAP: dict[str, AvatarPreset] = {a.avatar_id: a for a in AVATARS}
_SPRITE_CACHE: dict[str, dict[str, Image.Image]] = {}


def get_avatar_by_id(avatar_id: str | None) -> AvatarPreset:
    if avatar_id and avatar_id in _AVATAR_MAP:
        return _AVATAR_MAP[avatar_id]
    return _AVATAR_MAP[DEFAULT_AVATAR_ID]


def get_avatar_index(avatar_id: str | None) -> int:
    for idx, av in enumerate(AVATARS):
        if av.avatar_id == avatar_id:
            return idx
    return 0


def _load_avatar_sprites(avatar_id: str) -> dict[str, Image.Image]:
    """Load and cache the 4 overscanned RGB sprites (`idle`, `blink`, `talk_mid`, `talk_open`)."""
    preset = get_avatar_by_id(avatar_id)
    cached = _SPRITE_CACHE.get(preset.avatar_id)
    if cached:
        return cached

    base_dir = preset.asset_dir
    sprites: dict[str, Image.Image] = {}
    for key in ("idle", "blink", "talk_mid", "talk_open"):
        candidate = None
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            p = base_dir / f"{key}{ext}"
            if p.is_file():
                candidate = p
                break
        if candidate is not None:
            with Image.open(candidate) as img:
                sprites[key] = img.convert("RGB").resize(
                    (OVERSCAN_SIZE, OVERSCAN_SIZE), Image.Resampling.LANCZOS
                )

    if "idle" not in sprites:
        raise FileNotFoundError(f"Avatar sprites not found in {base_dir}")

    # Graceful fallback if any optional expression sprite is missing
    for key in ("blink", "talk_mid", "talk_open"):
        sprites.setdefault(key, sprites["idle"])

    _SPRITE_CACHE[preset.avatar_id] = sprites
    return sprites


def get_avatar_preview_image(avatar_id: str) -> bytes:
    """Return JPEG preview bytes of the avatar's idle portrait for the `/avatar` picker."""
    preset = get_avatar_by_id(avatar_id)
    for ext in (".jpg", ".jpeg", ".png"):
        p = preset.asset_dir / f"idle{ext}"
        if p.is_file():
            return p.read_bytes()
    raise FileNotFoundError(f"Avatar preview not found for '{preset.avatar_id}'")


def _extract_loudness_envelope(mp3_path: Path, fps: int = RENDER_FPS) -> tuple[np.ndarray, float]:
    """
    Decode MP3 to 16 kHz mono PCM via ffmpeg and compute a smoothed, normalized
    per-frame loudness envelope in `[0.0, 1.0]`. Returns `(envelope, duration_seconds)`.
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
    for i in range(num_frames):
        start = i * samples_per_frame
        chunk = samples[start : start + samples_per_frame]
        if chunk.size > 0:
            rms[i] = float(np.sqrt(np.mean(chunk * chunk)))

    ref = float(np.percentile(rms, 95)) if rms.size > 0 else 0.0
    if ref > 1e-4:
        norm = np.clip(rms / ref, 0.0, 1.0)
    else:
        norm = np.zeros_like(rms)

    # Smooth transitions so lip-sync and PNGTuber bounce feel natural
    smoothed = np.zeros_like(norm)
    prev = 0.0
    for i, val in enumerate(norm):
        v = float(val)
        alpha = 0.55 if v > prev else 0.35
        prev = alpha * v + (1.0 - alpha) * prev
        smoothed[i] = prev

    return smoothed, duration


def _render_circle_sync(
    mp3_bytes: bytes,
    avatar_id: str = DEFAULT_AVATAR_ID,
    fps: int = RENDER_FPS,
) -> tuple[bytes, int]:
    """Synchronous CPU-bound 2.5D PNGTuber video_note render returning `(mp4_bytes, duration_sec)`."""
    preset = get_avatar_by_id(avatar_id)
    sprites = _load_avatar_sprites(preset.avatar_id)
    margin = (OVERSCAN_SIZE - CIRCLE_SIZE) // 2

    with tempfile.TemporaryDirectory(prefix="avatar_circle_") as tmp:
        tmp_dir = Path(tmp)
        mp3_path = tmp_dir / "speech.mp3"
        mp4_path = tmp_dir / "circle.mp4"
        mp3_path.write_bytes(mp3_bytes)

        envelope, duration = _extract_loudness_envelope(mp3_path, fps=fps)
        num_frames = len(envelope)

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
            blink_period_frames = int(fps * 3.4)
            r_col, g_col, b_col = preset.ring_rgb

            for i in range(num_frames):
                t = i / float(fps)
                loud = float(envelope[i])

                # Natural blink every ~3.4s for 3 frames (~125ms) when not shouting
                is_blinking = (
                    blink_period_frames > 0
                    and (i % blink_period_frames)
                    in (blink_period_frames - 3, blink_period_frames - 2, blink_period_frames - 1)
                    and loud < 0.45
                )

                if loud >= 0.55:
                    src = sprites["talk_open"]
                elif loud >= 0.16:
                    src = sprites["talk_mid"]
                elif is_blinking:
                    src = sprites["blink"]
                else:
                    src = sprites["idle"]

                # Smooth 2.5D breathing + PNGTuber talk bounce
                dx = math.sin(t * 1.15) * 2.5
                dy = math.sin(t * 2.2) * 3.0 - loud * 7.5

                crop_x = max(0, min(OVERSCAN_SIZE - CIRCLE_SIZE, int(round(margin - dx))))
                crop_y = max(0, min(OVERSCAN_SIZE - CIRCLE_SIZE, int(round(margin - dy))))
                frame = src.crop((crop_x, crop_y, crop_x + CIRCLE_SIZE, crop_y + CIRCLE_SIZE))

                # Subtle audio-reactive ring around the circle perimeter
                if loud > 0.10:
                    draw = ImageDraw.Draw(frame)
                    intensity = min(1.0, loud * 1.15)
                    ring_color = (
                        int(r_col * intensity),
                        int(g_col * intensity),
                        int(b_col * intensity),
                    )
                    width = 3 + int(round(intensity * 4))
                    draw.ellipse(
                        (2, 2, CIRCLE_SIZE - 3, CIRCLE_SIZE - 3),
                        outline=ring_color,
                        width=width,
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


async def render_avatar_video_note(
    text: str,
    *,
    voice: str = DEFAULT_TTS_VOICE,
    avatar_id: str = DEFAULT_AVATAR_ID,
    rate: str = "+0%",
    pitch: str = "+0Hz",
) -> tuple[bytes, int]:
    """Synthesize speech and render a 384x384 animated PNGTuber Telegram video note (MP4)."""
    mp3_bytes = await synthesize_speech_mp3(text, voice=voice, rate=rate, pitch=pitch)
    return await asyncio.to_thread(_render_circle_sync, mp3_bytes, avatar_id)
