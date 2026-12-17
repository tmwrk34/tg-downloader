from __future__ import annotations

import logging
import uuid
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResult,
    InlineQueryResultArticle,
    InlineQueryResultCachedAudio,
    InlineQueryResultCachedPhoto,
    InlineQueryResultCachedVideo,
    InlineQueryResultGif,
    InlineQueryResultPhoto,
    InputTextMessageContent,
    Message,
)

from filters.dice import DiceFilter
from services.dice import DiceParser, get_secret_roll, store_secret_roll
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply

logger = logging.getLogger(__name__)

dice_router = Router(name="dice")


@dice_router.message(Command("roll", "ролл", "кинь", "кидок"))
async def roll_command_handler(message: Message, command: CommandObject) -> None:
    expr = command.args.strip() if command.args else "d20"
    user_name = message.from_user.first_name if message.from_user else "Player"
    try:
        res = DiceParser.parse_and_roll(expr)
        await safe_reply(message, res.format_html(user_name), parse_mode="HTML")
    except ValueError as err:
        await safe_reply(message, f"⚠️ <b>Invalid roll syntax:</b> {err}", parse_mode="HTML")


async def _send_secret_roll_response(
    message: Message,
    user_id: int,
    user_name: str,
    res: Any,
) -> None:
    """Deliver a secret roll either directly in private chat or behind an inline button in groups."""
    if message.chat.type == "private":
        await safe_reply(message, res.format_html(user_name), parse_mode="HTML")
        return

    secret_id = store_secret_roll(
        user_id=user_id,
        user_name=user_name,
        result_html=res.format_html(user_name),
        result_plain=res.format_plain_text(user_name),
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="👁 View Secret Roll",
                    callback_data=f"secret_roll:{secret_id}",
                )
            ]
        ]
    )
    await safe_reply(
        message,
        f"🎲 <b>Secret Roll made by {user_name}</b>\n<i>Only {user_name} can view this result.</i>",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@dice_router.message(Command("dmroll", "дмролл", "дм", "секретролл"))
async def dmroll_command_handler(message: Message, command: CommandObject) -> None:
    expr = command.args.strip() if command.args else "d20"
    user_name = message.from_user.first_name if message.from_user else "Player"
    user_id = message.from_user.id if message.from_user else 0

    try:
        res = DiceParser.parse_and_roll(expr)
    except ValueError as err:
        await safe_reply(message, f"⚠️ <b>Invalid roll syntax:</b> {err}", parse_mode="HTML")
        return

    await _send_secret_roll_response(message, user_id, user_name, res)


@dice_router.message(DiceFilter())
async def natural_dice_handler(message: Message, dice_expr: str, is_secret: bool = False) -> None:
    user_name = message.from_user.first_name if message.from_user else "Player"
    user_id = message.from_user.id if message.from_user else 0

    try:
        res = DiceParser.parse_and_roll(dice_expr)
    except ValueError:
        return

    if is_secret:
        await _send_secret_roll_response(message, user_id, user_name, res)
    else:
        await safe_reply(message, res.format_html(user_name), parse_mode="HTML")


@dice_router.callback_query(F.data.startswith("secret_roll:"))
async def secret_roll_callback_handler(callback_query: CallbackQuery) -> None:
    if not callback_query.data:
        return
    parts = callback_query.data.split(":")
    if len(parts) < 2:
        return
    secret_id = parts[1]

    entry = get_secret_roll(secret_id)
    if not entry:
        await callback_query.answer(
            "⚠️ This secret roll has expired or was not found.", show_alert=True
        )
        return

    roller_id, roller_name, _, result_plain = entry
    if callback_query.from_user and callback_query.from_user.id == roller_id:
        await callback_query.answer(result_plain, show_alert=True)
    else:
        await callback_query.answer(
            f"🔒 Only {roller_name} can view this secret roll!", show_alert=True
        )


_IMAGE_SEARCH_PREFIXES = frozenset(
    {"pic", "img", "image", "photo", "фото", "картинка", "пошук", "поиск"}
)
_GIF_SEARCH_PREFIXES = frozenset({"gif", "гіф", "гиф"})


def _parse_inline_media_query(query: str) -> tuple[str | None, str]:
    """
    Check if an inline query starts with a media-search prefix (e.g. `pic cats`, `gif dance`).
    Returns `(mode, search_term)` where `mode` is `"photo"`, `"gif"`, or `None`.
    """
    parts = query.strip().split(maxsplit=1)
    if not parts:
        return None, ""
    head = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in _IMAGE_SEARCH_PREFIXES:
        return "photo", rest
    if head in _GIF_SEARCH_PREFIXES:
        return "gif", rest
    return None, ""


def _is_valid_telegram_media_url(url: str) -> bool:
    if not url or len(url) > 2048 or any(ch.isspace() for ch in url):
        return False
    low = url.lower()
    if not low.startswith(("http://", "https://")):
        return False
    path_only = low.split("?", 1)[0].split("#", 1)[0]
    if path_only.endswith((".svg", ".ico", ".webp", ".avif", ".bmp")):
        return False
    return True


async def _build_inline_image_results(mode: str, search_term: str) -> list[InlineQueryResult]:
    """Query local SearXNG via WebToolsService and build Telegram inline photo/GIF gallery items."""
    if not search_term:
        label = "GIF" if mode == "gif" else "Image"
        example = "gif cat" if mode == "gif" else "pic cyberpunk city"
        return [
            InlineQueryResultArticle(
                id=f"hint_{mode}",
                title=f"🖼 {label} Search — enter a query",
                description=f"Example: {example}",
                input_message_content=InputTextMessageContent(
                    message_text=f"🖼 Type a query after `{mode}`, e.g. `{example}`",
                ),
            )
        ]

    effective_query = (
        search_term if mode != "gif" or "gif" in search_term.lower() else f"{search_term} gif"
    )
    data = await bot.munito_service.web_tools.search_images(effective_query, max_results=20)
    if "error" in data:
        return [
            InlineQueryResultArticle(
                id="img_search_err",
                title="⚠️ Image search failed",
                description=str(data["error"])[:120],
                input_message_content=InputTextMessageContent(
                    message_text=f"⚠️ Image search error: {data['error']}",
                ),
            )
        ]

    results: list[InlineQueryResult] = []
    for idx, item in enumerate(data.get("images") or []):
        img_url = str(item.get("image_url") or "").strip()
        thumb_url = str(item.get("thumbnail_url") or "").strip()
        if not _is_valid_telegram_media_url(img_url):
            continue
        if not _is_valid_telegram_media_url(thumb_url):
            thumb_url = img_url
        title = str(item.get("title") or search_term).strip()[:100]
        path_low = img_url.lower().split("?", 1)[0]
        res_id = f"{mode}_{idx}_{uuid.uuid4().hex[:8]}"
        if path_low.endswith(".gif"):
            results.append(
                InlineQueryResultGif(
                    id=res_id,
                    gif_url=img_url,
                    thumbnail_url=thumb_url,
                    title=title,
                )
            )
        else:
            results.append(
                InlineQueryResultPhoto(
                    id=res_id,
                    photo_url=img_url,
                    thumbnail_url=thumb_url,
                    title=title,
                )
            )

    if not results:
        return [
            InlineQueryResultArticle(
                id="img_search_empty",
                title=f"🔍 Nothing found for '{search_term[:40]}'",
                description="Try different keywords.",
                input_message_content=InputTextMessageContent(
                    message_text=f"🔍 No images found for: {search_term}",
                ),
            )
        ]
    return results


@dice_router.inline_query()
async def inline_dice_handler(inline_query: InlineQuery) -> None:
    query = inline_query.query.strip()
    user_name = inline_query.from_user.first_name if inline_query.from_user else "Player"
    user_id = inline_query.from_user.id if inline_query.from_user else "unknown"
    username = inline_query.from_user.username if inline_query.from_user else "unknown"

    logger.info(
        "Received inline query from user %s (@%s): '%s'",
        user_id,
        username,
        query,
    )

    results: list[InlineQueryResult] = []

    # 1. Inline URL lookup (`@bot https://...`) — instant delivery from MediaCache file_id
    if query.lower().startswith(("http://", "https://")):
        from services.media.cache import get_canonical_cache_key

        cache_key = await get_canonical_cache_key(query)
        cached = await bot.media_cache.get(cache_key) if cache_key else None
        if cached and cached.file_id:
            title = (cached.caption or "Cached Media")[:80]
            res_id = f"cached_{uuid.uuid4().hex[:8]}"
            if cached.media_type == "video":
                results = [
                    InlineQueryResultCachedVideo(
                        id=res_id,
                        video_file_id=cached.file_id,
                        title=title,
                        caption=cached.caption or None,
                    )
                ]
            elif cached.media_type == "photo":
                results = [
                    InlineQueryResultCachedPhoto(
                        id=res_id,
                        photo_file_id=cached.file_id,
                        title=title,
                        caption=cached.caption or None,
                    )
                ]
            elif cached.media_type == "audio":
                results = [
                    InlineQueryResultCachedAudio(
                        id=res_id,
                        audio_file_id=cached.file_id,
                        caption=cached.caption or None,
                    )
                ]
        if not results:
            results = [
                InlineQueryResultArticle(
                    id="url_not_cached",
                    title="📥 Медіа ще не в кеші",
                    description="Спочатку скинь це посилання в чат, щоб бот його закешував.",
                    input_message_content=InputTextMessageContent(message_text=query),
                )
            ]
        await inline_query.answer(results=results, cache_time=10, is_personal=True)
        return

    media_mode, media_term = _parse_inline_media_query(query)

    if media_mode is not None:
        results = await _build_inline_image_results(media_mode, media_term)
        try:
            await inline_query.answer(results=results, cache_time=15, is_personal=True)
        except Exception as err:
            logger.warning("Inline media answer failed (%s), sending fallback notice", err)
            fallback = [
                InlineQueryResultArticle(
                    id="img_answer_err",
                    title="⚠️ Could not load image previews",
                    description="Try refining your search query.",
                    input_message_content=InputTextMessageContent(
                        message_text=f"⚠️ Could not load image previews for: {media_term}",
                    ),
                )
            ]
            await inline_query.answer(results=fallback, cache_time=5, is_personal=True)
        return

    if not query:
        presets = [
            ("d20", "Standard d20", "Roll 1d20"),
            ("2d20kh1", "d20 with Advantage", "Roll 2d20 (Keep Highest)"),
            ("2d20kl1", "d20 with Disadvantage", "Roll 2d20 (Keep Lowest)"),
            ("d100", "Percentile d100", "Roll 1d100"),
            ("d12", "d12 Die", "Roll 1d12"),
            ("d10", "d10 Die", "Roll 1d10"),
            ("d8", "d8 Die", "Roll 1d8"),
            ("d6", "d6 Die", "Roll 1d6"),
            ("d4", "d4 Die", "Roll 1d4"),
        ]
        for expr, title, desc in presets:
            res = DiceParser.parse_and_roll(expr)
            text = res.format_html(user_name)
            results.append(
                InlineQueryResultArticle(
                    id=f"preset_{expr}",
                    title=f"🎲 {title}",
                    description=f"{desc} (Result: {res.total})",
                    input_message_content=InputTextMessageContent(
                        message_text=text,
                        parse_mode="HTML",
                    ),
                )
            )
    elif DiceParser.is_dice_query(query):
        cleaned_query, _ = DiceParser.normalize_input(query)
        try:
            res = DiceParser.parse_and_roll(cleaned_query)
            text = res.format_html(user_name)
            results.append(
                InlineQueryResultArticle(
                    id=f"roll_{uuid.uuid4().hex[:8]}",
                    title=f"🎲 Roll {res.normalized_expression}: {res.total}",
                    description=f"Details: {res.format_plain_text(user_name).replace('\n', ' • ')}",
                    input_message_content=InputTextMessageContent(
                        message_text=text,
                        parse_mode="HTML",
                    ),
                )
            )
        except ValueError as err:
            results.append(
                InlineQueryResultArticle(
                    id="err_invalid",
                    title="⚠️ Invalid Dice Expression",
                    description=str(err),
                    input_message_content=InputTextMessageContent(
                        message_text=f"⚠️ <b>Invalid roll:</b> <code>{query}</code>\n{err}",
                        parse_mode="HTML",
                    ),
                )
            )
    else:
        # Non-dice text (e.g. natural language prompts for AI assistant)
        bot_user = await bot._get_cached_bot_user(inline_query.bot) if inline_query.bot else None
        bot_tag = (
            f"@{bot_user.username} " if (bot_user and getattr(bot_user, "username", None)) else ""
        )
        results.append(
            InlineQueryResultArticle(
                id=f"ai_{uuid.uuid4().hex[:8]}",
                title=f"🤖 Ask AI: {query[:45]}",
                description=f"Send '{query}' to bot in chat",
                input_message_content=InputTextMessageContent(
                    message_text=f"{bot_tag}{query}",
                ),
            )
        )

    await inline_query.answer(results=results, cache_time=5, is_personal=True)
