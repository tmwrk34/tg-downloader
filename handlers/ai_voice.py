from __future__ import annotations

import contextlib
import html
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from filters.admin import is_chat_admin
from services.voice.avatar_renderer import (
    AVATARS,
    CIRCLE_SIZE,
    get_avatar_by_id,
    get_avatar_index,
    get_avatar_preview_image,
    render_avatar_video_note,
)
from services.voice.tts import (
    TTS_VOICES,
    get_voice_index,
    get_voice_preview_ogg,
    synthesize_voice_ogg,
)
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply
from utils.typing import keep_typing

logger = logging.getLogger(__name__)

voice_router = Router(name="ai_voice")


def build_voice_picker_keyboard(chat_id: int, idx: int) -> InlineKeyboardMarkup:
    """Build inline navigation keyboard for voice preview carousel."""
    total = len(TTS_VOICES)
    clamped = max(0, min(idx, total - 1))
    nav_row: list[InlineKeyboardButton] = []
    if clamped > 0:
        nav_row.append(
            InlineKeyboardButton(
                text="⬅️ Назад",
                callback_data=f"voice:nav:{chat_id}:{clamped - 1}",
            )
        )
    nav_row.append(
        InlineKeyboardButton(
            text="✅ Прийняти",
            callback_data=f"voice:accept:{chat_id}:{clamped}",
        )
    )
    if clamped < total - 1:
        nav_row.append(
            InlineKeyboardButton(
                text="Далі ➡️",
                callback_data=f"voice:nav:{chat_id}:{clamped + 1}",
            )
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            nav_row,
            [
                InlineKeyboardButton(
                    text="✖️ Скасувати",
                    callback_data=f"voice:cancel:{chat_id}",
                )
            ],
        ]
    )


def format_voice_preview_caption(idx: int, current_voice_id: str) -> str:
    """Format HTML caption shown directly under the voice preview message."""
    total = len(TTS_VOICES)
    voice = TTS_VOICES[max(0, min(idx, total - 1))]
    active_badge = "  <i>(⭐️ активний)</i>" if voice.voice_id == current_voice_id else ""
    return (
        f"🎙 <b>Голос {idx + 1}/{total}:</b> {html.escape(voice.display_label)}{active_badge}\n"
        f"<code>{html.escape(voice.voice_id)}</code>"
    )


@voice_router.message(Command("voice", "голос", "tts"))
async def voice_command_handler(message: Message, command: CommandObject) -> None:
    """
    Open the interactive TTS voice picker (`/voice`), or directly speak text (`/voice <text>`).
    """
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0
    raw_text = (command.args or "").strip()

    cfg = await bot.munito_service.get_chat_config(chat_id)

    # Quick TTS mode: `/voice <text>` speaks immediately using the chat's active default voice
    if raw_text:
        try:
            ogg_bytes = await synthesize_voice_ogg(raw_text, voice=cfg.tts_voice)
            await message.answer_voice(
                voice=BufferedInputFile(ogg_bytes, filename="voice.ogg"),
            )
        except Exception as exc:
            logger.warning("Direct /voice synthesis failed: %s", exc)
            await safe_reply(message, f"❌ Помилка синтезу голосу: {exc}")
        return

    # Interactive voice picker menu (Admin only in groups)
    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Лише адміністратори чату можуть змінювати голос бота.")
        return

    start_idx = get_voice_index(cfg.tts_voice)
    voice = TTS_VOICES[start_idx]
    try:
        preview_ogg = await get_voice_preview_ogg(voice.voice_id)
    except Exception as exc:
        logger.warning("Failed to synthesize voice preview for %s: %s", voice.voice_id, exc)
        await safe_reply(message, f"❌ Не вдалося згенерувати прев'ю голосу: {exc}")
        return

    caption = format_voice_preview_caption(start_idx, cfg.tts_voice)
    keyboard = build_voice_picker_keyboard(chat_id, start_idx)
    await message.answer_voice(
        voice=BufferedInputFile(preview_ogg, filename=f"preview_{start_idx + 1}.ogg"),
        caption=caption,
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@voice_router.callback_query(F.data.startswith("voice:"))
async def voice_callback_handler(callback: CallbackQuery) -> None:
    """Handle Back / Next / Accept / Cancel callbacks for the interactive voice preview menu."""
    if not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) < 3:
        return

    action = parts[1]
    try:
        target_chat_id = int(parts[2])
    except ValueError:
        return

    user_id = callback.from_user.id if callback.from_user else 0
    if not await is_chat_admin(callback.bot, target_chat_id, user_id):
        await callback.answer(
            "⚠️ Лише адміністратори чату можуть змінювати голос бота.",
            show_alert=True,
        )
        return

    target_msg = callback.message if isinstance(callback.message, Message) else None

    if action == "cancel":
        await callback.answer("Скасовано")
        if target_msg:
            with contextlib.suppress(Exception):
                await target_msg.delete()
        return

    if len(parts) < 4:
        return
    try:
        idx = int(parts[3])
    except ValueError:
        return
    idx = max(0, min(idx, len(TTS_VOICES) - 1))
    voice = TTS_VOICES[idx]

    if action == "accept":
        await bot.munito_service.update_chat_config(target_chat_id, tts_voice=voice.voice_id)
        await callback.answer(f"✅ Обрано: {voice.name}")
        if target_msg:
            with contextlib.suppress(Exception):
                await target_msg.delete()
            await target_msg.answer(
                f"✅ <b>Голос за замовчуванням збережено:</b> {html.escape(voice.display_label)}",
                parse_mode="HTML",
            )
        return

    if action == "nav":
        await callback.answer(f"🎙 {voice.name}...")
        cfg = await bot.munito_service.get_chat_config(target_chat_id)
        caption = format_voice_preview_caption(idx, cfg.tts_voice)
        keyboard = build_voice_picker_keyboard(target_chat_id, idx)
        try:
            preview_ogg = await get_voice_preview_ogg(voice.voice_id)
        except Exception as exc:
            logger.warning("Failed to synthesize voice preview for %s: %s", voice.voice_id, exc)
            if target_msg:
                with contextlib.suppress(Exception):
                    await target_msg.edit_caption(
                        caption=(
                            f"{caption}\n\n"
                            "⚠️ <i>Прев'ю цього голосу тимчасово недоступне — тисни Далі ➡️ або Назад ⬅️.</i>"
                        ),
                        reply_markup=keyboard,
                        parse_mode="HTML",
                    )
            return

        if target_msg:
            await target_msg.answer_voice(
                voice=BufferedInputFile(preview_ogg, filename=f"preview_{idx + 1}.ogg"),
                caption=caption,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
            with contextlib.suppress(Exception):
                await target_msg.delete()


def build_avatar_picker_keyboard(chat_id: int, idx: int) -> InlineKeyboardMarkup:
    """Build inline navigation keyboard for avatar character picker."""
    total = len(AVATARS)
    clamped = max(0, min(idx, total - 1))
    nav_row: list[InlineKeyboardButton] = []
    if clamped > 0:
        nav_row.append(
            InlineKeyboardButton(
                text="⬅️ Назад",
                callback_data=f"avatar:nav:{chat_id}:{clamped - 1}",
            )
        )
    nav_row.append(
        InlineKeyboardButton(
            text="✅ Прийняти",
            callback_data=f"avatar:accept:{chat_id}:{clamped}",
        )
    )
    if clamped < total - 1:
        nav_row.append(
            InlineKeyboardButton(
                text="Далі ➡️",
                callback_data=f"avatar:nav:{chat_id}:{clamped + 1}",
            )
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            nav_row,
            [
                InlineKeyboardButton(
                    text="✖️ Скасувати",
                    callback_data=f"avatar:cancel:{chat_id}",
                )
            ],
        ]
    )


def format_avatar_preview_caption(idx: int, current_avatar_id: str) -> str:
    total = len(AVATARS)
    av = AVATARS[max(0, min(idx, total - 1))]
    active_id = get_avatar_by_id(current_avatar_id).avatar_id
    active_badge = "  <i>(⭐️ активний)</i>" if av.avatar_id == active_id else ""
    return (
        f"🎭 <b>Персонаж {idx + 1}/{total}:</b> {html.escape(av.display_label)}{active_badge}\n"
        "<i>Емоції: neutral, smile, shy, angry, sad • Characters: LivLiv (livliv.ai)</i>"
    )


@voice_router.message(Command("avatar", "аватар", "персонаж"))
async def avatar_command_handler(message: Message) -> None:
    """Open interactive avatar character picker for animated video notes."""
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0

    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Лише адміністратори чату можуть змінювати персонажа бота.")
        return

    cfg = await bot.munito_service.get_chat_config(chat_id)
    start_idx = get_avatar_index(cfg.avatar_id)
    av = AVATARS[start_idx]
    try:
        preview_bytes = get_avatar_preview_image(av.avatar_id)
    except Exception as exc:
        logger.warning("Failed to load avatar preview for %s: %s", av.avatar_id, exc)
        await safe_reply(message, f"❌ Не вдалося завантажити прев'ю аватара: {exc}")
        return

    await message.answer_photo(
        photo=BufferedInputFile(preview_bytes, filename=f"{av.avatar_id}.jpg"),
        caption=format_avatar_preview_caption(start_idx, cfg.avatar_id),
        reply_markup=build_avatar_picker_keyboard(chat_id, start_idx),
        parse_mode="HTML",
    )


@voice_router.callback_query(F.data.startswith("avatar:"))
async def avatar_callback_handler(callback: CallbackQuery) -> None:
    """Handle Back / Next / Accept / Cancel callbacks for the avatar picker."""
    if not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) < 3:
        return

    action = parts[1]
    try:
        target_chat_id = int(parts[2])
    except ValueError:
        return

    user_id = callback.from_user.id if callback.from_user else 0
    if not await is_chat_admin(callback.bot, target_chat_id, user_id):
        await callback.answer(
            "⚠️ Лише адміністратори чату можуть змінювати персонажа бота.",
            show_alert=True,
        )
        return

    target_msg = callback.message if isinstance(callback.message, Message) else None

    if action == "cancel":
        await callback.answer("Скасовано")
        if target_msg:
            with contextlib.suppress(Exception):
                await target_msg.delete()
        return

    if len(parts) < 4:
        return
    try:
        idx = int(parts[3])
    except ValueError:
        return
    idx = max(0, min(idx, len(AVATARS) - 1))
    av = AVATARS[idx]

    if action == "accept":
        await bot.munito_service.update_chat_config(target_chat_id, avatar_id=av.avatar_id)
        await callback.answer(f"✅ Обрано: {av.name}")
        if target_msg:
            with contextlib.suppress(Exception):
                await target_msg.delete()
            await target_msg.answer(
                f"✅ <b>Аватар для кружечків збережено:</b> {html.escape(av.display_label)}",
                parse_mode="HTML",
            )
        return

    if action == "nav":
        await callback.answer(av.name)
        cfg = await bot.munito_service.get_chat_config(target_chat_id)
        try:
            preview_bytes = get_avatar_preview_image(av.avatar_id)
        except Exception as exc:
            await callback.answer(f"❌ Помилка: {exc}", show_alert=True)
            return
        if target_msg:
            await target_msg.answer_photo(
                photo=BufferedInputFile(preview_bytes, filename=f"{av.avatar_id}.jpg"),
                caption=format_avatar_preview_caption(idx, cfg.avatar_id),
                reply_markup=build_avatar_picker_keyboard(target_chat_id, idx),
                parse_mode="HTML",
            )
            with contextlib.suppress(Exception):
                await target_msg.delete()


@voice_router.message(Command("circle", "кружечок", "кружок"))
async def circle_command_handler(message: Message, command: CommandObject) -> None:
    """Render and send an animated 2.5D LivLiv video note (`/circle [emotion] <text>`)."""
    from services.voice.livliv_rig import VALID_EMOTIONS

    raw_text = (command.args or "").strip()
    emotion: str | None = None

    # Allow optional leading emotion tag: `/circle smile Привіт!` or `/circle angry ...`
    if raw_text:
        parts = raw_text.split(maxsplit=1)
        if parts[0].lower() in VALID_EMOTIONS:
            emotion = parts[0].lower()
            raw_text = parts[1].strip() if len(parts) > 1 else ""

    if not raw_text and message.reply_to_message:
        raw_text = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()

    if not raw_text:
        await safe_reply(
            message,
            "🎥 Використання: <code>/circle &lt;текст&gt;</code> або "
            "<code>/circle smile|shy|angry|sad &lt;текст&gt;</code> (або реплай).\n"
            "Обрати персонажа: <code>/avatar</code> | Обрати голос: <code>/voice</code>",
            parse_mode="HTML",
        )
        return

    chat_id = message.chat.id
    cfg = await bot.munito_service.get_chat_config(chat_id)
    try:
        if message.bot:
            async with keep_typing(message.bot, chat_id, action="record_video_note"):
                mp4_bytes, dur_sec = await render_avatar_video_note(
                    raw_text,
                    voice=cfg.tts_voice,
                    avatar_id=cfg.avatar_id,
                    emotion=emotion,
                )
        else:
            mp4_bytes, dur_sec = await render_avatar_video_note(
                raw_text,
                voice=cfg.tts_voice,
                avatar_id=cfg.avatar_id,
                emotion=emotion,
            )
        await message.answer_video_note(
            video_note=BufferedInputFile(mp4_bytes, filename="circle.mp4"),
            length=CIRCLE_SIZE,
            duration=dur_sec,
        )
    except Exception as exc:
        logger.warning("Failed to render /circle video note: %s", exc)
        await safe_reply(message, f"❌ Не вдалося згенерувати кружечок: {exc}")
