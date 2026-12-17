from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InputMediaPhoto,
    Message,
)

from filters.admin import is_chat_admin
from handlers.ai_memory import memory_command_handler
from handlers.ai_prompt import prompt_command_handler
from handlers.ai_voice import voice_callback_handler, voice_command_handler
from services.munito import (
    AVAILABLE_MODELS,
    build_ai_keyboard,
    format_ai_card,
    get_next_context_mode,
    get_next_context_size,
    get_next_model,
    get_next_reasoning_effort,
    markdown_to_telegram_html,
    split_telegram_message,
)
from services.shazam import (
    format_shazam_track_html,
    identify_track_from_bytes,
    parse_timestamp_arg,
    search_tracks_by_query,
)
from services.worker import set_message_reaction
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply
from utils.telegram_media import extract_message_media, extract_message_media_multi
from utils.typing import keep_typing

logger = logging.getLogger(__name__)

ai_router = Router(name="ai")


async def _extract_bot_tag_prompt(message: Message, active_bot: Bot) -> tuple[bool, str]:
    """Check if message explicitly contains @bot_username tag and extract prompt."""
    bot_user = await bot._get_cached_bot_user(active_bot)
    if not bot_user:
        return False, ""

    username = getattr(bot_user, "username", None)
    if not isinstance(username, str) or not username.strip():
        return False, ""

    raw_text = message.text or message.caption or ""
    if not raw_text:
        return False, ""

    pattern = rf"@{re.escape(username)}\b"
    if not re.search(pattern, raw_text, re.IGNORECASE):
        return False, ""

    cleaned_prompt = re.sub(pattern, "", raw_text, flags=re.IGNORECASE).strip()
    return True, cleaned_prompt


async def _handle_ai_mention(message: Message, prompt: str, active_bot: Bot) -> None:
    """Handle explicit @bot_username tag using Munito AI with text or vision context."""
    if not bot.munito_service.is_configured:
        await safe_reply(
            message,
            "⚠️ Munito AI is not configured on the server (missing <code>MUNITO_API_KEY</code>).",
            parse_mode="HTML",
        )
        return

    context_text: str | None = None
    image_chunks: list[bytes] = []
    media_note: str | None = None
    audio_bytes: bytes | None = None
    audio_filename: str | None = None

    # Check if this message is a reply to another message (photo, GIF, video, video_note, audio, voice, or text)
    if message.reply_to_message:
        replied = message.reply_to_message
        image_chunks, media_note, audio_bytes, audio_filename = await extract_message_media_multi(
            active_bot, replied
        )
        if isinstance(replied.caption, str) and replied.caption:
            context_text = replied.caption
        elif isinstance(replied.text, str) and replied.text:
            context_text = replied.text
    if not image_chunks and audio_bytes is None:
        image_chunks, media_note, audio_bytes, audio_filename = await extract_message_media_multi(
            active_bot, message
        )

    image_bytes: bytes | None = image_chunks[0] if image_chunks else None
    extra_images: list[bytes] = image_chunks[1:] if len(image_chunks) > 1 else []

    if media_note:
        context_text = f"{media_note}\n{context_text}".strip() if context_text else media_note

    if not prompt and not context_text and not image_bytes and not audio_bytes:
        await safe_reply(
            message,
            "Hello! I am connected to an AI model. Ask me a question or tag me in reply to a message, photo, video, or audio.",
        )
        return

    chat_id = message.chat.id
    image_mime = "image/jpeg" if image_bytes else None
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.first_name if message.from_user else None
    chat_logger = getattr(bot, "chat_logger", None)

    if chat_logger:
        chat_logger.log_mention(
            chat_id,
            user_name,
            prompt,
            has_image=bool(image_bytes),
            media_note=media_note,
            context_preview=context_text,
        )

    attached_images: list[dict[str, object]] = []
    attached_files: list[dict[str, object]] = []
    attached_audio: list[dict[str, object]] = []
    attached_voices: list[dict[str, object]] = []
    attached_video_notes: list[dict[str, object]] = []
    try:
        async with keep_typing(active_bot, chat_id, action="typing"):
            reply_text = await bot.munito_service.generate_reply(
                prompt=prompt,
                context_text=context_text,
                image_bytes=image_bytes,
                image_mime=image_mime,
                extra_images=extra_images or None,
                chat_id=chat_id,
                user_id=user_id,
                user_name=user_name,
                attached_images=attached_images,
                attached_files=attached_files,
                attached_audio=attached_audio,
                attached_voices=attached_voices,
                attached_video_notes=attached_video_notes,
                audio_bytes=audio_bytes,
                audio_filename=audio_filename,
            )
    except Exception as e:
        logger.exception("Munito AI generation failed")
        err_msg = (
            str(e).strip()
            if str(e).strip()
            else f"{type(e).__name__} (request timed out or failed)"
        )
        if chat_logger:
            chat_logger.log_error(chat_id, "AI generation failed", err_msg)
            chat_title = message.chat.title or message.chat.first_name or str(chat_id)
            await chat_logger.send_error_alert(active_bot, chat_id, chat_title, err_msg)
        await safe_reply(message, f"❌ AI Error: {err_msg}")
        return

    if chat_logger:
        chat_logger.log_reply(
            chat_id,
            reply_text,
            images=len(attached_images),
            files=len(attached_files),
            audio=len(attached_audio),
            voices=len(attached_voices),
            circles=len(attached_video_notes),
        )

    raw_chunks = split_telegram_message(reply_text)
    for idx, raw_chunk in enumerate(raw_chunks):
        formatted_chunk = markdown_to_telegram_html(raw_chunk)
        try:
            if idx == 0:
                await safe_reply(message, formatted_chunk, parse_mode="HTML")
            else:
                await message.answer(formatted_chunk, parse_mode="HTML")
        except Exception as e:
            logger.warning("Failed to send formatted HTML chunk: %s, falling back to plain text", e)
            if idx == 0:
                await safe_reply(message, raw_chunk)
            else:
                await message.answer(raw_chunk)

    if attached_images:
        downloaded_photos: list[tuple[bytes, str, str]] = []
        downloaded_gifs: list[tuple[bytes, str, str]] = []
        for item in attached_images[:4]:
            caption = str(item.get("caption") or "")
            raw_bytes = item.get("bytes")
            if isinstance(raw_bytes, bytes) and raw_bytes:
                fname = str(item.get("filename") or "image.png")
                if fname.lower().endswith(".gif"):
                    downloaded_gifs.append((raw_bytes, fname, caption))
                else:
                    downloaded_photos.append((raw_bytes, fname, caption))
                continue
            url = str(item.get("url") or "")
            if url:
                dl = await bot.munito_service.web_tools.download_image(url)
                if dl:
                    if dl[1].lower().endswith(".gif"):
                        downloaded_gifs.append((dl[0], dl[1], caption))
                    else:
                        downloaded_photos.append((dl[0], dl[1], caption))

        if len(downloaded_photos) == 1:
            img_bytes, fname, caption = downloaded_photos[0]
            try:
                await message.answer_photo(
                    photo=BufferedInputFile(img_bytes, filename=fname),
                    caption=caption[:1024] if caption else None,
                )
            except Exception as e:
                logger.warning("Failed to send attached AI photo: %s", e)
        elif len(downloaded_photos) > 1:
            media = [
                InputMediaPhoto(
                    media=BufferedInputFile(img_bytes, filename=fname),
                    caption=caption[:1024] if caption else None,
                )
                for img_bytes, fname, caption in downloaded_photos
            ]
            try:
                await message.answer_media_group(media=media)
            except Exception as e:
                logger.warning("Failed to send attached AI media group: %s", e)

        for gif_bytes, fname, caption in downloaded_gifs:
            try:
                await message.answer_animation(
                    animation=BufferedInputFile(gif_bytes, filename=fname),
                    caption=caption[:1024] if caption else None,
                )
            except Exception as e:
                logger.warning("Failed to send attached AI GIF %s: %s", fname, e)

    if attached_files:
        for item in attached_files[:4]:
            raw_bytes = item.get("bytes")
            fname = str(item.get("filename") or "model.stl")
            if isinstance(raw_bytes, bytes) and raw_bytes:
                try:
                    await message.answer_document(
                        document=BufferedInputFile(raw_bytes, filename=fname)
                    )
                except Exception as e:
                    logger.warning("Failed to send attached AI document %s: %s", fname, e)

    if attached_audio:
        for item in attached_audio[:2]:
            raw_bytes = item.get("bytes")
            fname = str(item.get("filename") or "track.mp3")
            title = str(item.get("title") or "").strip() or None
            performer = str(item.get("performer") or "").strip() or None
            raw_dur = item.get("duration")
            duration = int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
            caption = str(item.get("caption") or "").strip()
            thumb_raw = item.get("thumbnail_bytes")
            thumbnail = (
                BufferedInputFile(thumb_raw, filename="cover.jpg")
                if isinstance(thumb_raw, bytes) and thumb_raw
                else None
            )
            if isinstance(raw_bytes, bytes) and raw_bytes:
                try:
                    await message.answer_audio(
                        audio=BufferedInputFile(raw_bytes, filename=fname),
                        title=title,
                        performer=performer,
                        duration=duration,
                        thumbnail=thumbnail,
                        caption=caption[:1024] if caption else None,
                    )
                except Exception as e:
                    logger.warning("Failed to send attached AI audio %s: %s", fname, e)

    if attached_voices:
        for item in attached_voices[:2]:
            raw_bytes = item.get("bytes")
            fname = str(item.get("filename") or "voice.ogg")
            if isinstance(raw_bytes, bytes) and raw_bytes:
                try:
                    await message.answer_voice(
                        voice=BufferedInputFile(raw_bytes, filename=fname),
                    )
                except Exception as e:
                    logger.warning("Failed to send attached AI voice %s: %s", fname, e)

    if attached_video_notes:
        for item in attached_video_notes[:1]:
            raw_bytes = item.get("bytes")
            fname = str(item.get("filename") or "circle.mp4")
            raw_dur = item.get("duration")
            duration = int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
            if isinstance(raw_bytes, bytes) and raw_bytes:
                try:
                    await message.answer_video_note(
                        video_note=BufferedInputFile(raw_bytes, filename=fname),
                        length=384,
                        duration=duration,
                    )
                except Exception as e:
                    logger.warning("Failed to send attached AI video note %s: %s", fname, e)


@ai_router.message(Command("ai", "munito", "grok", "assistant", "асистент"))
async def ai_command_handler(message: Message, command: CommandObject) -> None:
    user_id = message.from_user.id if message.from_user else 0
    chat_id = message.chat.id
    chat_title = message.chat.title or message.chat.first_name or "Private Chat"

    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Only chat administrators can configure the AI assistant.")
        return

    args = (command.args or "").strip().split()
    cfg = await bot.munito_service.get_chat_config(chat_id)

    if args:
        subcmd = args[0].lower()
        if subcmd in {"on", "start", "enable", "1", "увімк", "вкл"}:
            cfg = await bot.munito_service.update_chat_config(chat_id, enabled=True)
        elif subcmd in {"off", "stop", "disable", "0", "вимк", "викл"}:
            cfg = await bot.munito_service.update_chat_config(chat_id, enabled=False)
        elif subcmd in {"model", "модель"} and len(args) > 1:
            req_model = args[1].strip()
            matched = None
            for m in AVAILABLE_MODELS:
                if req_model.lower() == m.lower() or req_model.lower() == m.split("/")[-1].lower():
                    matched = m
                    break
            if matched:
                cfg = await bot.munito_service.update_chat_config(chat_id, model=matched)
            else:
                models_list = "\n".join(f"• <code>{m}</code>" for m in AVAILABLE_MODELS)
                await safe_reply(
                    message,
                    f"⚠️ Unknown model: <code>{req_model}</code>.\nAvailable models:\n{models_list}",
                    parse_mode="HTML",
                )
                return
        elif subcmd in {"models", "моделі"}:
            models_list = "\n".join(f"• <code>{m}</code>" for m in AVAILABLE_MODELS)
            await safe_reply(
                message,
                f"🧠 <b>Available Munito AI models:</b>\n{models_list}\n\n"
                f"Current: <code>{cfg.model}</code>\n"
                f"Change: <code>/ai model &lt;name&gt;</code> or use the inline buttons.",
                parse_mode="HTML",
            )
            return
        elif subcmd in {"effort", "thinking", "reasoning"} and len(args) > 1:
            req_effort = args[1].lower()
            if req_effort in {"low", "none", "medium", "high"}:
                eff = "low" if req_effort == "none" else req_effort
                cfg = await bot.munito_service.update_chat_config(chat_id, reasoning_effort=eff)
            else:
                await safe_reply(
                    message,
                    "⚠️ Invalid thinking level. Choose one of: <code>low</code> (fast, ~15s), "
                    "<code>medium</code> (balanced, ~35s), <code>high</code> (deep reasoning, ~90s).",
                    parse_mode="HTML",
                )
                return
        elif subcmd in {"context", "контекст", "memory", "пам'ять"} and len(args) > 1:
            try:
                val = max(0, min(30, int(args[1].strip())))
                cfg = await bot.munito_service.update_chat_config(chat_id, context_size=val)
            except ValueError:
                await safe_reply(
                    message,
                    "⚠️ Invalid context size. Enter a number between 0 and 30 messages (e.g. <code>/ai context 10</code>).",
                    parse_mode="HTML",
                )
                return
        elif subcmd in {"mode", "режим"} and len(args) > 1:
            req_mode = args[1].lower().strip()
            if req_mode in {"mentions", "згадки", "mention", "tag", "тег"}:
                cfg = await bot.munito_service.update_chat_config(chat_id, context_mode="mentions")
            elif req_mode in {"all", "всі", "все", "чат", "chat"}:
                cfg = await bot.munito_service.update_chat_config(chat_id, context_mode="all")
            else:
                await safe_reply(
                    message,
                    "⚠️ Invalid mode. Choose <code>mentions</code> (record only @bot) or <code>all</code> (record all chat messages).",
                    parse_mode="HTML",
                )
                return
        elif subcmd in {"forget", "забудь", "clear_memory", "clearmem", "очистити_пам'ять"}:
            deleted = await bot.munito_service.clear_chat_history(chat_id)
            stats = await bot.munito_service.get_chat_stats(chat_id)
            mem_stats = await bot.munito_service.get_memory_stats(chat_id)
            text = format_ai_card(
                chat_title, chat_id, cfg, stats, history_count=0, memory_stats=mem_stats
            )
            keyboard = build_ai_keyboard(chat_id, cfg)
            await safe_reply(
                message,
                f"🧹 <b>Conversation memory wiped!</b> (Removed {deleted} historical messages)\n\n"
                + text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
            return
        elif subcmd in {"reset", "скинути", "clear"}:
            await bot.munito_service.reset_chat_stats(chat_id)
            stats = await bot.munito_service.get_chat_stats(chat_id)
            history_count = await bot.munito_service.get_history_count(chat_id)
            mem_stats = await bot.munito_service.get_memory_stats(chat_id)
            text = format_ai_card(
                chat_title,
                chat_id,
                cfg,
                stats,
                history_count=history_count,
                memory_stats=mem_stats,
            )
            keyboard = build_ai_keyboard(chat_id, cfg)
            await safe_reply(
                message,
                "🧹 <b>Token usage statistics reset!</b>\n\n" + text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
            return

    stats = await bot.munito_service.get_chat_stats(chat_id)
    history_count = await bot.munito_service.get_history_count(chat_id)
    mem_stats = await bot.munito_service.get_memory_stats(chat_id)
    text = format_ai_card(
        chat_title, chat_id, cfg, stats, history_count=history_count, memory_stats=mem_stats
    )
    keyboard = build_ai_keyboard(chat_id, cfg)
    await safe_reply(message, text, reply_markup=keyboard, parse_mode="HTML")


@ai_router.callback_query(F.data.startswith("ai:"))
async def ai_callback_handler(callback: CallbackQuery) -> None:
    if not callback.data:
        return

    parts = callback.data.split(":")
    if len(parts) < 3:
        return

    _, action, chat_id_str = parts[:3]
    try:
        target_chat_id = int(chat_id_str)
    except ValueError:
        return

    user_id = callback.from_user.id if callback.from_user else 0
    if not await is_chat_admin(callback.bot, target_chat_id, user_id):
        await callback.answer(
            "⚠️ Only chat administrators can modify AI settings.",
            show_alert=True,
        )
        return

    cfg = await bot.munito_service.get_chat_config(target_chat_id)
    confirm_reset = False

    if action == "toggle":
        cfg = await bot.munito_service.update_chat_config(target_chat_id, enabled=not cfg.enabled)
        await callback.answer(f"AI Assistant: {'Enabled' if cfg.enabled else 'Disabled'}")
    elif action == "model":
        next_m = get_next_model(cfg.model)
        cfg = await bot.munito_service.update_chat_config(target_chat_id, model=next_m)
        bot.munito_service._model_cooldowns.pop(next_m, None)
        await callback.answer(f"Model: {next_m.split('/')[-1]}")
    elif action == "effort":
        next_eff = get_next_reasoning_effort(cfg.reasoning_effort)
        cfg = await bot.munito_service.update_chat_config(target_chat_id, reasoning_effort=next_eff)
        await callback.answer(f"Thinking: {next_eff.title()}")
    elif action == "ctx_size":
        next_size = get_next_context_size(cfg.context_size)
        cfg = await bot.munito_service.update_chat_config(target_chat_id, context_size=next_size)
        await callback.answer(
            f"Context: {next_size} msgs" if next_size > 0 else "Context: Disabled"
        )
    elif action == "ctx_mode":
        next_mode = get_next_context_mode(cfg.context_mode)
        cfg = await bot.munito_service.update_chat_config(target_chat_id, context_mode=next_mode)
        await callback.answer(
            f"Mode: {'🎯 Mentions' if next_mode == 'mentions' else '🌐 All Chat'}"
        )
    elif action == "clear_mem":
        deleted = await bot.munito_service.clear_chat_history(target_chat_id)
        await callback.answer(f"🧹 Memory wiped ({deleted} msgs deleted)!", show_alert=True)
    elif action == "reset_prompt":
        confirm_reset = True
        await callback.answer()
    elif action == "reset_confirm":
        await bot.munito_service.reset_chat_stats(target_chat_id)
        await callback.answer("Token statistics have been reset!", show_alert=True)
    elif action == "refresh":
        await callback.answer("Refreshed!")

    target_msg = callback.message if isinstance(callback.message, Message) else None
    if target_msg:
        chat_title = target_msg.chat.title or target_msg.chat.first_name or "Chat"
        stats = await bot.munito_service.get_chat_stats(target_chat_id)
        history_count = await bot.munito_service.get_history_count(target_chat_id)
        mem_stats = await bot.munito_service.get_memory_stats(target_chat_id)
        text = format_ai_card(
            chat_title,
            target_chat_id,
            cfg,
            stats,
            history_count=history_count,
            memory_stats=mem_stats,
        )
        keyboard = build_ai_keyboard(target_chat_id, cfg, confirm_reset=confirm_reset)
        try:
            await target_msg.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except Exception:
            pass


@ai_router.message((F.text & ~F.text.startswith("/")) | (F.caption & ~F.caption.startswith("/")))
async def chatter_message_listener(message: Message, active_bot: Bot | None = None) -> None:
    """
    Message listener for group conversation:
    1. If explicitly tagged with @bot_username, routes to Munito AI assistant.
    2. Passively records chat messages into AI memory / living style profiler when enabled.
    3. Otherwise, passes through to passive Markov chatterbot engine.
    """
    raw_text = message.text or message.caption or ""
    if not raw_text or raw_text.startswith("/"):
        return

    current_bot = active_bot or message.bot

    # 1. Explicit mention check for Munito AI assistant
    if current_bot:
        is_tag, prompt = await _extract_bot_tag_prompt(message, current_bot)
        if is_tag:
            await _handle_ai_mention(message, prompt, current_bot)
            return

    # 2. Passive conversational memory & chat style capture
    if bot.munito_service.is_configured:
        try:
            ai_cfg = await bot.munito_service.get_chat_config(message.chat.id)
            if ai_cfg.enabled:
                sender_name = message.from_user.first_name if message.from_user else "User"
                sender_id = message.from_user.id if message.from_user else None
                rec_text = raw_text
                if message.photo:
                    rec_text = f"[Photo attached] {raw_text}".strip()

                if ai_cfg.context_size > 0 and ai_cfg.context_mode == "all":
                    await bot.munito_service.record_turn(
                        chat_id=message.chat.id,
                        role="user",
                        content=rec_text,
                        user_id=sender_id,
                        user_name=sender_name,
                        has_image=bool(message.photo),
                    )
                else:
                    await asyncio.to_thread(
                        bot.munito_service.memory_manager.ingest_passive_turn,
                        chat_id=message.chat.id,
                        user_name=sender_name,
                        user_id=sender_id,
                        content=rec_text,
                    )
                bot.munito_service.observe_passive_message(
                    chat_id=message.chat.id,
                    user_name=sender_name,
                    content=rec_text,
                    user_id=sender_id,
                )
                chat_logger = getattr(bot, "chat_logger", None)
                if chat_logger:
                    media_kind = (
                        "photo"
                        if message.photo
                        else "animation"
                        if message.animation
                        else "video"
                        if message.video
                        else "video_note"
                        if message.video_note
                        else None
                    )
                    chat_logger.log_heard(message.chat.id, sender_name, raw_text, media_kind)
        except Exception as e:
            logger.debug("Failed to passively ingest message into AI memory/style: %s", e)

    # 3. Only text messages without @bot tag participate in Markov chatterbot
    if not message.text:
        return

    # Passive vocabulary learning
    await bot.chatter_service.train(message.chat.id, message.text)

    cfg = await bot.chatter_service.get_config(message.chat.id)
    if not cfg.enabled:
        return

    # Random emoji reactions
    if bot.chatter_service.should_react(cfg):
        reaction_emoji = bot.chatter_service.pick_reaction()
        await set_message_reaction(message, reaction_emoji)

    # Check chatterbot keywords or reply to the bot without tag
    text_lower = message.text.lower()
    is_chatter_keyword = bool("бард" in text_lower or "дурачок" in text_lower)

    if bot.chatter_service.should_reply(cfg, is_mention_or_reply=is_chatter_keyword):
        reply_sentence = await bot.chatter_service.generate(message.chat.id, seed_text=message.text)
        if reply_sentence:
            await bot.chatter_service.record_reply(message.chat.id)
            await safe_reply(message, reply_sentence)
        elif is_chatter_keyword:
            await safe_reply(
                message,
                "<i>*Blinks confusedly...*</i>\n"
                "(My vocabulary in this tavern is still empty! Talk more so I can learn to speak.)",
                parse_mode="HTML",
            )


@ai_router.message(Command("logs", "log", "лог", "логи"))
async def logs_command_handler(message: Message, command: CommandObject) -> None:
    """Admin command to inspect, download, or clear per-chat trace logs."""
    user_id = message.from_user.id if message.from_user else 0
    chat_id = message.chat.id

    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Only chat administrators can access chat logs.")
        return

    chat_logger = getattr(bot, "chat_logger", None)
    if chat_logger is None:
        await safe_reply(message, "⚠️ Chat logger is not initialized.")
        return

    args = (command.args or "").strip().split()
    target_chat_id = chat_id

    # Allow superadmins to inspect another chat's logs from private DM: `/logs -100123456 [file|errors|20]`
    if args and (args[0].lstrip("-").isdigit()) and len(args[0]) >= 5:
        if user_id in getattr(bot.config, "admin_user_ids", set()):
            target_chat_id = int(args[0])
            args = args[1:]

    subcmd = args[0].lower() if args else ""

    if subcmd == "clear":
        cleared = await asyncio.to_thread(chat_logger.clear_chat_log, target_chat_id)
        status = "cleared" if cleared else "was already empty"
        await safe_reply(
            message,
            f"🧹 Chat log for <code>{target_chat_id}</code> {status}.",
            parse_mode="HTML",
        )
        return

    if subcmd == "file":
        log_path = chat_logger.get_log_file_path(target_chat_id)
        if not log_path.is_file():
            await safe_reply(
                message,
                f"📭 No log file found yet for chat <code>{target_chat_id}</code>.",
                parse_mode="HTML",
            )
            return
        raw_bytes = await asyncio.to_thread(log_path.read_bytes)
        if not raw_bytes:
            await safe_reply(message, "📭 Log file is empty.")
            return
        await message.answer_document(
            document=BufferedInputFile(raw_bytes, filename=log_path.name),
            caption=f"📋 Trace log for chat {target_chat_id} ({len(raw_bytes) // 1024} KB)",
        )
        return

    errors_only = subcmd in {"errors", "err", "error", "помилки"}
    limit = 25
    if subcmd.isdigit():
        limit = max(1, min(int(subcmd), 80))
    elif errors_only and len(args) > 1 and args[1].isdigit():
        limit = max(1, min(int(args[1]), 80))

    lines = await asyncio.to_thread(
        chat_logger.get_recent_lines,
        target_chat_id,
        limit,
        errors_only=errors_only,
    )
    stats = await asyncio.to_thread(chat_logger.get_log_stats, target_chat_id)

    if not lines:
        kind = "errors/warnings" if errors_only else "events"
        await safe_reply(
            message,
            f"📭 No logged {kind} yet for chat <code>{target_chat_id}</code>.",
            parse_mode="HTML",
        )
        return

    header = (
        f"📋 <b>Chat Logs</b> (<code>{target_chat_id}</code>)\n"
        f"Showing last {len(lines)} {'errors/warns' if errors_only else 'events'} "
        f"(total: {stats['total_lines']}, warns/errs: {stats['error_lines']}, "
        f"{stats['size_bytes'] // 1024} KB)\n"
    )
    body = "\n".join(lines)
    # Trim from the top if body exceeds Telegram's 4096-char message limit
    max_body_chars = 3600
    if len(body) > max_body_chars:
        body = "...\n" + body[-max_body_chars:]
    await safe_reply(
        message,
        f"{header}<pre>{html.escape(body)}</pre>",
        parse_mode="HTML",
    )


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


@ai_router.message(Command("shazam", "шазам", "track", "трек"))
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


@ai_router.message(Command("stt", "transcribe", "текст", "розшифруй"))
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
            "🎙 Відповіси командою <code>/stt</code> (або <code>/stt ua</code> / <code>/stt en</code>) на голосове, кружечок, відео чи аудіо.",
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
            "❌ Не вдалося завантажити аудіофайл із Telegram (перевір розмір або права доступу локального Bot API).",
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
        header = "🎙 <b>Розшифровка:</b>"
        if transcript and target_lang:
            lang_name, lang_badge = target_lang
            translated = await bot.munito_service.translate_text(transcript, lang_name)
            if translated:
                final_text = translated
                header = f"🎙 <b>Розшифровка ({html.escape(lang_badge)}):</b>"

    if not final_text:
        await safe_reply(message, "❌ Не вдалося розпізнати мовлення в цьому аудіо.")
        return

    await safe_reply(
        message,
        f"{header}\n{html.escape(final_text[:3800])}",
        parse_mode="HTML",
    )


__all__ = [
    "ai_callback_handler",
    "ai_command_handler",
    "ai_router",
    "logs_command_handler",
    "memory_command_handler",
    "prompt_command_handler",
    "shazam_command_handler",
    "stt_command_handler",
    "voice_callback_handler",
    "voice_command_handler",
]
