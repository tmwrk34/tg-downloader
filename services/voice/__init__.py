"""Voice synthesis (Edge Neural TTS) and 2.5D LivLiv video note rendering package."""

from __future__ import annotations

from services.voice.avatar_renderer import (
    AVATARS,
    DEFAULT_AVATAR_ID,
    AvatarPreset,
    get_avatar_by_id,
    get_avatar_index,
    get_avatar_preview_image,
    render_avatar_video_note,
)
from services.voice.livliv_rig import (
    VALID_EMOTIONS,
    LivLivRig,
    RigAnimator,
    detect_emotion_from_text,
    load_livliv_rig,
)
from services.voice.tts import (
    DEFAULT_TTS_VOICE,
    TTS_VOICES,
    TTSVoice,
    clean_tts_text,
    get_voice_by_id,
    get_voice_index,
    get_voice_preview_ogg,
    synthesize_speech_mp3,
    synthesize_voice_ogg,
)

__all__ = [
    "AVATARS",
    "DEFAULT_AVATAR_ID",
    "DEFAULT_TTS_VOICE",
    "TTS_VOICES",
    "VALID_EMOTIONS",
    "AvatarPreset",
    "LivLivRig",
    "RigAnimator",
    "TTSVoice",
    "clean_tts_text",
    "detect_emotion_from_text",
    "get_avatar_by_id",
    "get_avatar_index",
    "get_avatar_preview_image",
    "get_voice_by_id",
    "get_voice_index",
    "get_voice_preview_ogg",
    "load_livliv_rig",
    "render_avatar_video_note",
    "synthesize_speech_mp3",
    "synthesize_voice_ogg",
]
