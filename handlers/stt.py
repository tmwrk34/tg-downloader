"""Speech-to-Text handler (`/stt [lang]`, `/transcribe`, `/текст`, `/розшифруй`)."""

from __future__ import annotations

import contextlib
import html

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply
from utils.telegram_media import extract_message_media
from utils.typing import keep_typing

stt_router = Router(name="stt")

_STT_LANG_ALIASES: dict[str, tuple[str, str]] = {
    "ua": ("Ukrainian", "UA"),
    "uk": ("Ukrainian", "UA"),
    "ukr": ("Ukrainian", "UA"),
    "юа": ("Ukrainian", "UA"),
    "укр": ("Ukrainian", "UA"),
    "українська": ("Ukrainian", "UA"),
    "українською": ("Ukrainian", "UA"),
    "украинский": ("Ukrainian", "UA"),
    "ru": ("Russian", "RU"),
    "rus": ("Russian", "RU"),
    "ру": ("Russian", "RU"),
    "рус": ("Russian", "RU"),
    "рос": ("Russian", "RU"),
    "русский": ("Russian", "RU"),
    "en": ("English", "EN"),
    "eng": ("English", "EN"),
    "ен": ("English", "EN"),
    "інгл": ("English", "EN"),
    "англ": ("English", "EN"),
    "english": ("English", "EN"),
    "pl": ("Polish", "PL"),
    "пол": ("Polish", "PL"),
    "польська": ("Polish", "PL"),
    "de": ("German", "DE"),
    "нім": ("German", "DE"),
    "нем": ("German", "DE"),
    "fr": ("French", "FR"),
    "фр": ("French", "FR"),
    "es": ("Spanish", "ES"),
    "ісп": ("Spanish", "ES"),
    "исп": ("Spanish", "ES"),
    "it": ("Italian", "IT"),
    "ja": ("Japanese", "JA"),
    "jp": ("Japanese", "JA"),
    "яп": ("Japanese", "JA"),
    "zh": ("Chinese", "ZH"),
    "cn": ("Chinese", "ZH"),
    "кит": ("Chinese", "ZH"),
    "az": ("Azerbaijani", "AZ"),
    "аз": ("Azerbaijani", "AZ"),
}


def _resolve_stt_target_language(message: Message) -> tuple[str, str] | None:
    """Parse optional target language after `/stt <lang>` (e.g. `/stt ua`, `/stt юа`, `/stt en`)."""
    raw_text = (message.text or message.caption or "").strip()
    parts = raw_text.split(maxsplit=1)
    if len(parts) < 2:
        return None
    raw_arg = parts[1].strip()
    if not raw_arg:
        return None
    key = raw_arg.lower().strip(".,!?:;()[]")
    if key in _STT_LANG_ALIASES:
        return _STT_LANG_ALIASES[key]
    return raw_arg[:40], raw_arg[:24].upper()


def _has_transcribable_media(msg: Message | None) -> bool:
    if not msg:
        return False
    return any(
        isinstance(getattr(getattr(msg, attr, None), "file_id", None), str)
        for attr in ("voice", "audio", "video_note", "video")
    )


@stt_router.message(Command("stt", "transcribe", "текст", "розшифруй"))
async def stt_command_handler(message: Message) -> None:
    """Transcribe speech from a replied/attached voice, video note, video, or audio file via Munito STT.
    Supports optional target language argument (e.g. `/stt ua`, `/stt юа`, `/stt en`, `/stt ru`).
    """
    if not bot.munito_service.is_configured:
        await safe_reply(message, "⚠️ Munito AI is not configured (missing MUNITO_API_KEY).")
        return

    has_media = _has_transcribable_media(message.reply_to_message) or _has_transcribable_media(
        message
    )
    if not has_media:
        await safe_reply(
            message,
            "🎙 Ответь командой <code>/stt</code> (или <code>/stt ua</code> / <code>/stt en</code>) на голосовое, кружок, видео или аудио.",
            parse_mode="HTML",
        )
        return

    target_lang = _resolve_stt_target_language(message)
    active_bot = message.bot
    chat_id = message.chat.id
    audio_bytes: bytes | None = None
    audio_fname: str | None = None
    if active_bot:
        if _has_transcribable_media(message.reply_to_message):
            assert message.reply_to_message is not None
            _, _, audio_bytes, audio_fname = await extract_message_media(
                active_bot, message.reply_to_message
            )
        if audio_bytes is None and _has_transcribable_media(message):
            _, _, audio_bytes, audio_fname = await extract_message_media(active_bot, message)

    if not audio_bytes:
        await safe_reply(
            message,
            "❌ Не удалось скачать аудиофайл из Telegram (проверь размер или права локального Bot API).",
        )
        return

    cm = (
        keep_typing(active_bot, chat_id, action="typing")
        if active_bot
        else contextlib.nullcontext()
    )
    async with cm:
        transcript = await bot.munito_service.transcribe_audio(
            audio_bytes,
            filename=audio_fname or "audio.mp3",
        )
        final_text = transcript
        header = "🎙 <b>Расшифровка:</b>"
        if transcript and target_lang:
            lang_name, lang_badge = target_lang
            translated = await bot.munito_service.translate_text(transcript, lang_name)
            if translated:
                final_text = translated
                header = f"🎙 <b>Расшифровка ({html.escape(lang_badge)}):</b>"

    if not final_text:
        await safe_reply(message, "❌ Не удалось распознать речь в этом аудио.")
        return

    await safe_reply(
        message,
        f"{header}\n{html.escape(final_text[:3800])}",
        parse_mode="HTML",
    )


__all__ = ["stt_command_handler", "stt_router"]
