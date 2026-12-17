"""
Text-to-Speech (TTS) Voice Synthesis Service powered by Microsoft Edge Neural Voices (`edge-tts`).

Synthesizes speech in memory and transcodes to Telegram-native OGG/Opus (48 kHz mono)
using `ffmpeg` pipes with zero temporary disk files and zero local ML model footprint.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

MAX_TTS_CHARS = 1500
DEFAULT_TTS_VOICE = "uk-UA-OstapNeural"


@dataclass(frozen=True)
class TTSVoice:
    voice_id: str
    name: str
    lang: str
    gender: str
    sample_text: str

    @property
    def display_label(self) -> str:
        return f"{self.name} ({self.lang}, {self.gender})"


TTS_VOICES: tuple[TTSVoice, ...] = (
    TTSVoice(
        voice_id="uk-UA-OstapNeural",
        name="🇺🇦 Остап",
        lang="Українська",
        gender="чоловічий",
        sample_text="Привіт! Я Остап, і ось так я звучу в нашому чаті. Якщо підходить — тисни Прийняти!",
    ),
    TTSVoice(
        voice_id="uk-UA-PolinaNeural",
        name="🇺🇦 Поліна",
        lang="Українська",
        gender="жіночий",
        sample_text="Привіт! Я Поліна, ось мій голос для нашого чату. Якщо подобається — обирай мене!",
    ),
    TTSVoice(
        voice_id="en-US-AndrewMultilingualNeural",
        name="🌍 Andrew",
        lang="Мультимовний",
        gender="чоловічий",
        sample_text="Привіт! Я Andrew, мультимовний голос — вільно говорю українською та англійською. Якщо підходить — тисни Прийняти!",
    ),
    TTSVoice(
        voice_id="en-US-EmmaMultilingualNeural",
        name="🌍 Emma",
        lang="Мультимовний",
        gender="жіночий",
        sample_text="Привіт! Я Emma, мультимовний голос — легко перемикаюсь між українською та англійською. Якщо подобається — обирай мене!",
    ),
    TTSVoice(
        voice_id="en-US-BrianMultilingualNeural",
        name="🌍 Brian",
        lang="Мультимовний",
        gender="чоловічий, глибокий",
        sample_text="Привіт! Я Brian, маю спокійний глибокий голос для нашого чату. Якщо заходить — тисни Прийняти!",
    ),
    TTSVoice(
        voice_id="en-US-AvaMultilingualNeural",
        name="🌍 Ava",
        lang="Мультимовний",
        gender="жіночий, м'який",
        sample_text="Привіт! Я Ava, м'який мультимовний голос. Якщо подобається, як я звучу — обирай мене!",
    ),
    TTSVoice(
        voice_id="en-AU-WilliamMultilingualNeural",
        name="🗣 Уільям (RU/Multi)",
        lang="Русский / Multi",
        gender="чоловічий",
        sample_text="Привет! Я Уильям, мужской мультимовный голос — чисто говорю по-русски и по-украински. Если заходит — жми Принять!",
    ),
    TTSVoice(
        voice_id="ru-RU-SvetlanaNeural",
        name="🗣 Світлана",
        lang="Русский",
        gender="жіночий",
        sample_text="Привет! Я Светлана, так я буду озвучивать сообщения в нашем чате. Если нравится — выбирай меня!",
    ),
)

_VOICE_MAP: dict[str, TTSVoice] = {v.voice_id: v for v in TTS_VOICES}
_PREVIEW_CACHE: dict[str, bytes] = {}

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_MD_INLINE_RE = re.compile(r"[*_~`]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def get_voice_by_id(voice_id: str | None) -> TTSVoice:
    """Resolve a voice ID to a `TTSVoice` entry, falling back to `DEFAULT_TTS_VOICE`."""
    if voice_id and voice_id in _VOICE_MAP:
        return _VOICE_MAP[voice_id]
    return _VOICE_MAP[DEFAULT_TTS_VOICE]


def get_voice_index(voice_id: str | None) -> int:
    """Return the index of `voice_id` inside `TTS_VOICES` (defaults to 0)."""
    for idx, v in enumerate(TTS_VOICES):
        if v.voice_id == voice_id:
            return idx
    return 0


def clean_tts_text(text: str) -> str:
    """Strip Markdown/HTML markup and clamp text length for clean speech synthesis."""
    cleaned = _MD_CODE_RE.sub(" ", text or "")
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _MD_INLINE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > MAX_TTS_CHARS:
        cleaned = cleaned[: MAX_TTS_CHARS - 3].rstrip() + "..."
    return cleaned


def _normalize_rate(rate: str | None) -> str:
    raw = (rate or "+0%").strip()
    if re.fullmatch(r"[+-]?\d{1,2}%", raw):
        return raw if raw[0] in "+-" else f"+{raw}"
    return "+0%"


def _normalize_pitch(pitch: str | None) -> str:
    raw = (pitch or "+0Hz").strip()
    if re.fullmatch(r"[+-]?\d{1,2}Hz", raw):
        return raw if raw[0] in "+-" else f"+{raw}"
    return "+0Hz"


async def _mp3_bytes_to_ogg_opus(mp3_bytes: bytes) -> bytes:
    """Transcode MP3 bytes to Telegram-compatible OGG/Opus (48 kHz mono) via ffmpeg stdin/stdout."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "mp3",
        "-i",
        "pipe:0",
        "-c:a",
        "libopus",
        "-b:a",
        "48k",
        "-vbr",
        "on",
        "-ac",
        "1",
        "-ar",
        "48000",
        "-f",
        "ogg",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(input=mp3_bytes), timeout=30.0)
    if proc.returncode != 0 or not stdout:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg OGG/Opus transcode failed: {err_msg or proc.returncode}")
    return stdout


async def synthesize_speech_mp3(
    text: str,
    voice: str = DEFAULT_TTS_VOICE,
    *,
    rate: str = "+0%",
    pitch: str = "+0Hz",
) -> bytes:
    """Synthesize speech using Microsoft Edge Neural TTS and return raw MP3 bytes."""
    import edge_tts

    cleaned = clean_tts_text(text)
    if not cleaned:
        raise ValueError("TTS text cannot be empty.")

    target_voice = voice.strip() if voice and voice.strip() else DEFAULT_TTS_VOICE
    norm_rate = _normalize_rate(rate)
    norm_pitch = _normalize_pitch(pitch)

    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            communicate = edge_tts.Communicate(
                cleaned,
                voice=target_voice,
                rate=norm_rate,
                pitch=norm_pitch,
            )
            chunks: list[bytes] = []
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    chunks.append(chunk["data"])

            mp3_bytes = b"".join(chunks)
            if mp3_bytes:
                return mp3_bytes
            last_exc = RuntimeError(f"Edge TTS returned empty audio for voice '{target_voice}'.")
        except Exception as exc:
            last_exc = exc
        if attempt == 0:
            await asyncio.sleep(0.6)

    assert last_exc is not None
    raise last_exc


async def synthesize_voice_ogg(
    text: str,
    voice: str = DEFAULT_TTS_VOICE,
    *,
    rate: str = "+0%",
    pitch: str = "+0Hz",
) -> bytes:
    """Synthesize speech using Microsoft Edge Neural TTS and return OGG/Opus voice bytes."""
    mp3_bytes = await synthesize_speech_mp3(text, voice=voice, rate=rate, pitch=pitch)
    return await _mp3_bytes_to_ogg_opus(mp3_bytes)


async def get_voice_preview_ogg(voice_id: str) -> bytes:
    """Return cached (or freshly synthesized) OGG/Opus sample preview for a curated voice."""
    voice = get_voice_by_id(voice_id)
    cached = _PREVIEW_CACHE.get(voice.voice_id)
    if cached:
        return cached
    ogg_bytes = await synthesize_voice_ogg(voice.sample_text, voice=voice.voice_id)
    _PREVIEW_CACHE[voice.voice_id] = ogg_bytes
    return ogg_bytes
