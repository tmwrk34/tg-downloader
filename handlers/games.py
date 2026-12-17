"""
Telegram Bot handlers for Tavern Games Hub & Texas Hold'em Mini App.
Provides /games hub, /poker Mini App launcher, and admin /poker_reset.
"""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from services.games.manager import games_manager
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply

logger = logging.getLogger(__name__)

games_router = Router(name="games")


def _get_webapp_public_url() -> str | None:
    cfg = getattr(bot, "config", None)
    return getattr(cfg, "webapp_public_url", None)


def _get_webapp_short_name() -> str | None:
    cfg = getattr(bot, "config", None)
    return getattr(cfg, "webapp_short_name", None)


async def _resolve_bot_username(active_bot: Bot) -> str | None:
    bot_user = getattr(active_bot, "_cached_user", None)
    if bot_user is None:
        try:
            bot_user = await bot._get_cached_bot_user(active_bot)
        except Exception:
            bot_user = None
    username = getattr(bot_user, "username", None) if bot_user else None
    return username if isinstance(username, str) and username.strip() else None


def _build_poker_invite_html(*, is_private: bool = False, has_direct_app: bool = False) -> str:
    if is_private or has_direct_app:
        return (
            "🃏 <b>Покерный стол Таверны</b>\n"
            "Нажми кнопку ниже, чтобы открыть комнату и сесть за стол:"
        )
    return "🃏 <b>Покерный стол Таверны</b>\nНажми кнопку ниже, чтобы открыть стол через бота:"


def _build_poker_keyboard(
    chat_id: int,
    bot_username: str | None = None,
    *,
    is_private: bool = False,
) -> InlineKeyboardMarkup:
    public_url = _get_webapp_public_url()
    short_name = _get_webapp_short_name()
    rows: list[list[InlineKeyboardButton]] = []

    # 1. Private chats support inline `web_app` buttons directly.
    # 2. Group chats support Direct Link Mini Apps (`t.me/<bot>/<short_name>?startapp=chat_<id>`)
    #    which open the Mini App right over the group chat without going to DM.
    # 3. Fallback without BotFather short_name: deep-link to DM `/start poker_<id>`.
    if public_url and (is_private or chat_id > 0):
        webapp_url = f"{public_url.rstrip('/')}/poker/index.html?v=6&chat_id={chat_id}"
        rows.append(
            [InlineKeyboardButton(text="🃏 Открыть стол", web_app=WebAppInfo(url=webapp_url))]
        )
    elif bot_username and short_name:
        direct_url = f"https://t.me/{bot_username}/{short_name}?startapp=chat_{chat_id}"
        rows.append([InlineKeyboardButton(text="🃏 Открыть стол", url=direct_url)])
    elif bot_username:
        deep_link = f"https://t.me/{bot_username}?start=poker_{chat_id}"
        rows.append([InlineKeyboardButton(text="🃏 Открыть покер в боте", url=deep_link)])

    return InlineKeyboardMarkup(inline_keyboard=rows)


@games_router.message(Command("games", "game", "ігри", "таверна"))
async def games_hub_handler(message: Message, bot: Bot) -> None:
    """Tavern Games hub menu."""
    text = (
        "🎲 <b>Ігрова Зала Таверни</b>\n\n"
        "Ласкаво просимо до гральної кімнати! Тут шумить ель, дзвенять монети та чути шелест колоди карт.\n\n"
        "<b>Доступні розваги:</b>\n"
        "• 🃏 <b>Техаський Холдем:</b> Мультиплеєрний стіл на 6 гравців з WebApp графікою або попапами прямо в чаті!\n"
        "• 🎲 <b>Тавернні Кості:</b> Кидки кубиків D&D та перевірки на удачу (<code>/roll 2d20</code>)\n\n"
        "Оберіть гру або введіть команду <code>/poker</code> для негайного старту роздачі!"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🃏 Запустити Техаський Холдем",
                    callback_data=f"games:launch_poker:{message.chat.id}",
                )
            ],
        ]
    )
    await safe_reply(message, text, reply_markup=kb, parse_mode="HTML")


_RESET_SUBCOMMANDS = {"reset", "clear", "сброс", "скинути", "очистити", "очистить"}


async def _broadcast_poker_state(table) -> None:
    try:
        web_server = getattr(bot, "games_web_server", None)
        if web_server:
            await web_server.broadcast_table_state(table)
    except Exception:
        pass


async def _perform_poker_reset(
    message: Message, active_bot: Bot, *, is_admin: bool = False
) -> None:
    if not is_admin:
        await safe_reply(message, "🔒 Только администратор может сбросить покерную комнату.")
        return

    chat_id = message.chat.id
    table, removed = games_manager.reset_poker_table(chat_id)
    await _broadcast_poker_state(table)

    bot_username = await _resolve_bot_username(active_bot)
    is_private = message.chat.type == "private"
    kb = _build_poker_keyboard(chat_id, bot_username, is_private=is_private)
    removed_note = f" (освобождено мест: {removed})" if removed > 0 else " (стол уже был пуст)"
    await safe_reply(
        message,
        f"🔄 <b>Покерная комната сброшена{removed_note}.</b>\nМожно заходить заново:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@games_router.message(Command("poker_reset", "reset_poker", "покер_сброс", "сброс_покера"))
async def poker_reset_handler(message: Message, bot: Bot, is_admin: bool = False) -> None:
    """Reset the poker room for this chat (admin only)."""
    await _perform_poker_reset(message, bot, is_admin=is_admin)


@games_router.message(Command("poker", "холдем", "покер"))
async def poker_table_handler(message: Message, bot: Bot, is_admin: bool = False) -> None:
    """Open or create a poker table in this chat (or reset via `/poker reset` for admins)."""
    raw_parts = (message.text or "").strip().split(maxsplit=1)
    if len(raw_parts) > 1 and raw_parts[1].strip().lower() in _RESET_SUBCOMMANDS:
        await _perform_poker_reset(message, bot, is_admin=is_admin)
        return

    chat_id = message.chat.id
    games_manager.get_or_create_poker_table(chat_id)

    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    has_direct_app = bool(bot_username and _get_webapp_short_name())

    invite_text = _build_poker_invite_html(is_private=is_private, has_direct_app=has_direct_app)
    kb = _build_poker_keyboard(chat_id, bot_username, is_private=is_private)
    await safe_reply(message, invite_text, reply_markup=kb, parse_mode="HTML")


@games_router.callback_query(F.data.startswith("games:launch_poker:"))
async def on_launch_poker_callback(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.data:
        return
    chat_id = int(callback.data.split(":")[-1])
    games_manager.get_or_create_poker_table(chat_id)

    bot_username = await _resolve_bot_username(bot)
    is_private = bool(
        callback.message
        and isinstance(callback.message, Message)
        and callback.message.chat.type == "private"
    )
    has_direct_app = bool(bot_username and _get_webapp_short_name())

    invite_text = _build_poker_invite_html(is_private=is_private, has_direct_app=has_direct_app)
    kb = _build_poker_keyboard(chat_id, bot_username, is_private=is_private)
    if callback.message:
        await callback.message.edit_text(invite_text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()
