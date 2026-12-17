"""Shazam audio recognition & MP3 track search/download handler (`/shazam`, `/track`)."""

from __future__ import annotations

import contextlib
import html
import logging

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from services.media.shazam import (
    format_shazam_track_html,
    identify_track_from_bytes,
    parse_timestamp_arg,
    search_tracks_by_query,
)
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply
from utils.telegram_media import extract_message_media
from utils.typing import keep_typing

logger = logging.getLogger(__name__)

shazam_router = Router(name="shazam")


async def _send_shazam_audio_track(
    message: Message,
    dl_query: str,
    caption_html: str,
    track_meta: dict[str, object] | None = None,
) -> None:
    """Download the recognized/searched track as MP3 and send it directly to Telegram."""
    chat_id = message.chat.id
    chat_logger = getattr(bot, "chat_logger", None)
    active_bot = message.bot
    cm = (
        keep_typing(active_bot, chat_id, action="upload_voice")
        if active_bot
        else contextlib.nullcontext()
    )
    async with cm:
        tool_out, audio_item = await bot.munito_service.web_tools.search_and_download_audio(
            query=dl_query
        )

    if not audio_item or not isinstance(audio_item.get("bytes"), bytes):
        err = tool_out.get("error") or "Не вдалося завантажити трек."
        if chat_logger:
            chat_logger.log_error(chat_id, f"/track download ({dl_query})", str(err))
        await safe_reply(
            message,
            f"{caption_html}\n\n❌ {html.escape(str(err))}",
            parse_mode="HTML",
        )
        return

    raw_bytes: bytes = audio_item["bytes"]
    fname = str(audio_item.get("filename") or "track.mp3")
    title = (
        str((track_meta or {}).get("title") or "").strip()
        or str(audio_item.get("title") or "").strip()
        or None
    )
    performer = (
        str((track_meta or {}).get("artist") or "").strip()
        or str(audio_item.get("performer") or "").strip()
        or None
    )
    raw_dur = audio_item.get("duration")
    duration = int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
    thumb_raw = audio_item.get("thumbnail_bytes")
    thumbnail = (
        BufferedInputFile(thumb_raw, filename="cover.jpg")
        if isinstance(thumb_raw, bytes) and thumb_raw
        else None
    )
    try:
        await message.reply_audio(
            audio=BufferedInputFile(raw_bytes, filename=fname),
            caption=caption_html[:1024] if caption_html else None,
            parse_mode="HTML",
            title=title,
            performer=performer,
            duration=duration,
            thumbnail=thumbnail,
        )
        if chat_logger:
            chat_logger.log_event(chat_id, "TRACK", f"sent MP3 for {dl_query!r}")
    except Exception as exc:
        logger.warning("Failed to send /track audio: %s", exc)
        if chat_logger:
            chat_logger.log_error(chat_id, f"/track send_audio ({dl_query})", exc)
        await safe_reply(
            message,
            f"{caption_html}\n\n❌ Не вдалося відправити аудіо: {html.escape(str(exc))}",
            parse_mode="HTML",
        )


@shazam_router.message(Command("shazam", "шазам", "track", "трек"))
async def shazam_command_handler(message: Message, command: CommandObject) -> None:
    """
    Standalone Shazam/Track command — recognizes music from video/audio/voice or searches
    by title/artist and immediately sends the playable MP3 with a clean track caption.
    """
    raw_args = (command.args or "").strip()
    active_bot = message.bot
    chat_id = message.chat.id
    chat_logger = getattr(bot, "chat_logger", None)
    sender = message.from_user.first_name if message.from_user else "User"

    audio_bytes: bytes | None = None
    offset_sec = parse_timestamp_arg(raw_args)

    if active_bot and (not raw_args or offset_sec is not None):
        if message.reply_to_message:
            _, _, audio_bytes, _ = await extract_message_media(active_bot, message.reply_to_message)
        if audio_bytes is None:
            _, _, audio_bytes, _ = await extract_message_media(active_bot, message)

    if audio_bytes is not None:
        if chat_logger:
            chat_logger.log_event(
                chat_id,
                "TRACK",
                f"from={sender} mode=media offset={offset_sec or 0.0}s",
            )
        cm = (
            keep_typing(active_bot, chat_id, action="typing")
            if active_bot
            else contextlib.nullcontext()
        )
        async with cm:
            res = await identify_track_from_bytes(audio_bytes, start_offset_sec=offset_sec or 0.0)

        if not res.get("matched"):
            err = res.get("error") or res.get("message") or "Не вдалося розпізнати трек."
            if chat_logger:
                chat_logger.log_error(chat_id, "/track shazam", str(err))
            await safe_reply(message, f"🎧 {html.escape(str(err))}", parse_mode="HTML")
            return

        caption_html = format_shazam_track_html(res)
        dl_query = f"{res.get('artist', '')} - {res.get('title', '')}".strip(" -")
        await _send_shazam_audio_track(message, dl_query, caption_html, track_meta=res)
        return

    if not raw_args:
        await safe_reply(
            message,
            "🎧 <b>Пошук і скачування треків (/track, /shazam)</b>\n\n"
            "• <b>З відео / кружечка / аудіо / голосового:</b> відповіси командою "
            "<code>/track</code> (або з таймкодом <code>/track 0:20</code>)\n"
            "• <b>По назві / виконавцю:</b> <code>/track Kavinsky Nightcall</code>",
            parse_mode="HTML",
        )
        return

    if chat_logger:
        chat_logger.log_event(chat_id, "TRACK", f"from={sender} mode=search query={raw_args!r}")

    cm = (
        keep_typing(active_bot, chat_id, action="typing")
        if active_bot
        else contextlib.nullcontext()
    )
    async with cm:
        search_res = await search_tracks_by_query(raw_args, limit=3)

    if search_res.get("matched") and search_res.get("tracks"):
        top = search_res["tracks"][0]
        caption_html = format_shazam_track_html(top)
        dl_query = f"{top.get('artist', '')} - {top.get('title', '')}".strip(" -")
        await _send_shazam_audio_track(message, dl_query, caption_html, track_meta=top)
    else:
        caption_html = f"🎵 <b>{html.escape(raw_args)}</b>"
        await _send_shazam_audio_track(message, raw_args, caption_html)


__all__ = ["shazam_command_handler", "shazam_router"]
