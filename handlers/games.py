"""
Telegram Bot handlers for Tavern Casino Hub, Texas Hold'em Poker, and European Roulette Mini App.
Provides `/games` / `/casino`, `/poker`, `/roulette`, and admin `/poker_reset`.
"""

from __future__ import annotations

import html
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
from services.games.server import WEBAPP_ASSET_VERSION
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
            "🃏 <b>Покер Таверны</b>\n"
            "Нажми кнопку ниже, чтобы выбрать комнату или создать отдельный стол:"
        )
    return "🃏 <b>Покер Таверны</b>\nНажми кнопку ниже, чтобы открыть комнаты через бота:"


def _build_casino_keyboard(
    chat_id: int,
    bot_username: str | None = None,
    *,
    mode: str = "hub",
    is_private: bool = False,
) -> InlineKeyboardMarkup:
    public_url = _get_webapp_public_url()
    short_name = _get_webapp_short_name()
    rows: list[list[InlineKeyboardButton]] = []

    labels = {
        "hub": ("🎰 Открыть Казино Таверны", "🎰 Открыть казино в боте"),
        "poker": ("🃏 Открыть покер", "🃏 Открыть покер в боте"),
        "roulette": ("🎡 Открыть рулетку", "🎡 Открыть рулетку в боте"),
        "blackjack": ("🂡 Открыть Блекджек 21", "🂡 Открыть Блекджек в боте"),
        "mines": ("💣 Открыть Мины 5×5", "💣 Открыть Мины в боте"),
        "crash": ("🚀 Открыть Краш Ракету", "🚀 Открыть Краш в боте"),
        "plinko": ("🔻 Открыть Плинко", "🔻 Открыть Плинко в боте"),
    }
    direct_label, dm_label = labels.get(mode, labels["hub"])
    start_prefix = {
        "hub": "casino_",
        "poker": "poker_",
        "roulette": "roulette_",
        "blackjack": "blackjack_",
        "mines": "mines_",
        "crash": "crash_",
        "plinko": "plinko_",
    }.get(mode, "casino_")
    startapp_param = f"{mode}_chat_{chat_id}" if mode != "hub" else f"chat_{chat_id}"

    if public_url and (is_private or chat_id > 0):
        webapp_url = (
            f"{public_url.rstrip('/')}/poker/index.html"
            f"?v={WEBAPP_ASSET_VERSION}&mode={mode}&chat_id={chat_id}"
        )
        rows.append([InlineKeyboardButton(text=direct_label, web_app=WebAppInfo(url=webapp_url))])
    elif bot_username and short_name:
        direct_url = f"https://t.me/{bot_username}/{short_name}?startapp={startapp_param}"
        rows.append([InlineKeyboardButton(text=direct_label, url=direct_url)])
    elif bot_username:
        deep_link = f"https://t.me/{bot_username}?start={start_prefix}{chat_id}"
        rows.append([InlineKeyboardButton(text=dm_label, url=deep_link)])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _build_poker_keyboard(
    chat_id: int,
    bot_username: str | None = None,
    *,
    is_private: bool = False,
) -> InlineKeyboardMarkup:
    return _build_casino_keyboard(chat_id, bot_username, mode="poker", is_private=is_private)


_CASINO_RESET_SUBS = {"reset", "сброс", "скинути", "вайп", "wipe"}
_CASINO_GIVE_SUBS = {"give", "add", "выдать", "видати", "добавить"}
_CASINO_SET_SUBS = {"set", "установить", "виставити", "задать"}


async def _get_economy_service():
    web_server = getattr(bot, "games_web_server", None)
    if web_server is not None and getattr(web_server, "economy", None) is not None:
        return web_server.economy
    return None


async def _perform_casino_reset(message: Message, active_bot: Bot, *, is_admin: bool) -> None:
    if not is_admin:
        await safe_reply(message, "🔒 Только администратор может сбросить сезон казино.")
        return

    chat_id = message.chat.id
    web_server = getattr(bot, "games_web_server", None)
    if web_server is not None:
        # Clear in-memory poker tables & solo sessions cleanly before resetting balances
        for _rid, rmeta in list(games_manager._rooms.items()):
            if chat_id > 0 or rmeta.chat_id == chat_id:
                rmeta.table.reset_table()
                await _broadcast_poker_state(rmeta.table)
        web_server._blackjack_sessions.clear()
        web_server._mines_sessions.clear()
        web_server._table_buyins.clear()
        eco = web_server.economy
    else:
        eco = None

    if eco is None:
        await safe_reply(message, "⚠️ Сервис экономики казино недоступен.")
        return

    reset_count = await eco.reset_season(chat_id=chat_id if chat_id < 0 else None)
    bot_username = await _resolve_bot_username(active_bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="hub", is_private=is_private)
    await safe_reply(
        message,
        f"🔄 <b>Сезон казино сброшен!</b>\n"
        f"Балансы игроков (<b>{reset_count}</b>) возвращены к <b>{eco.starting_credits} 🪙</b>, "
        f"рейтинг и столы обнулены.",
        reply_markup=kb,
        parse_mode="HTML",
    )


async def _perform_casino_balance_cmd(
    message: Message,
    mode: str,
    args: list[str],
    *,
    is_admin: bool,
) -> None:
    if not is_admin:
        await safe_reply(message, "🔒 Только администратор может изменять баланс кредитов.")
        return

    eco = await _get_economy_service()
    if eco is None:
        await safe_reply(message, "⚠️ Сервис экономики казино недоступен.")
        return

    usage = (
        "Использование:\n"
        "• <code>/casino give @user 500</code> или реплай <code>/casino give 500</code>\n"
        "• <code>/casino set @user 1000</code> или реплай <code>/casino set 1000</code>"
    )
    if not args:
        await safe_reply(message, usage, parse_mode="HTML")
        return

    target_uid: int | None = None
    target_name: str = ""
    target_username: str | None = None
    amount_raw: str | None = None

    if len(args) == 1:
        amount_raw = args[0]
        if message.reply_to_message and message.reply_to_message.from_user:
            u = message.reply_to_message.from_user
            target_uid = u.id
            target_name = u.first_name or f"Player {u.id}"
            target_username = u.username
        elif message.from_user:
            u = message.from_user
            target_uid = u.id
            target_name = u.first_name or f"Player {u.id}"
            target_username = u.username
    else:
        target_token, amount_raw = args[0], args[1]
        if target_token.lstrip("-").isdigit():
            target_uid = int(target_token)
            target_name = f"Player {target_uid}"
        else:
            found = await eco.find_user_by_username(target_token)
            if found is None:
                await safe_reply(
                    message,
                    f"❌ Игрок <code>{html.escape(target_token)}</code> не найден в базе казино.\n"
                    "Ответь командой на его сообщение или попроси его сначала открыть <code>/casino</code>.",
                    parse_mode="HTML",
                )
                return
            target_uid, target_name = found
            target_username = target_token.lstrip("@")

    try:
        amount = int(amount_raw or "")
    except ValueError:
        await safe_reply(message, f"❌ Неверная сумма.\n{usage}", parse_mode="HTML")
        return

    if mode == "set" and amount < 0:
        await safe_reply(message, "❌ Баланс не может быть отрицательным.")
        return
    if target_uid is None:
        await safe_reply(message, "❌ Не удалось определить игрока.")
        return

    old_bal, new_bal = await eco.admin_update_balance(
        target_uid,
        mode=mode,
        amount=amount,
        display_name=target_name,
        username=target_username,
        chat_id=message.chat.id,
    )
    delta = new_bal - old_bal
    sign = "+" if delta >= 0 else ""
    await safe_reply(
        message,
        f"🪙 Баланс <b>{html.escape(target_name)}</b> обновлён: "
        f"<b>{new_bal} 🪙</b> (<code>{sign}{delta} 🪙</code>)",
        parse_mode="HTML",
    )


@games_router.message(Command("casino_reset", "reset_casino", "казино_сброс"))
async def casino_reset_handler(message: Message, bot: Bot, is_admin: bool = False) -> None:
    """Admin command to reset casino balances, leaderboard, and tables for a new season."""
    await _perform_casino_reset(message, bot, is_admin=is_admin)


@games_router.message(Command("games", "game", "casino", "казино", "игры", "ігри", "таверна"))
async def games_hub_handler(message: Message, bot: Bot, is_admin: bool = False) -> None:
    """Tavern Casino Hub launcher + admin subcommands (`/casino reset`, `/casino give`, `/casino set`)."""
    tokens = (message.text or "").strip().split()
    if len(tokens) >= 2:
        sub = tokens[1].lower()
        if sub in _CASINO_RESET_SUBS:
            await _perform_casino_reset(message, bot, is_admin=is_admin)
            return
        if sub in _CASINO_GIVE_SUBS:
            await _perform_casino_balance_cmd(message, "give", tokens[2:], is_admin=is_admin)
            return
        if sub in _CASINO_SET_SUBS:
            await _perform_casino_balance_cmd(message, "set", tokens[2:], is_admin=is_admin)
            return

    chat_id = message.chat.id
    games_manager.get_or_create_poker_table(chat_id)
    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="hub", is_private=is_private)

    text = (
        "🎰 <b>Казино Таверны</b>\n\n"
        "Общий кошелёк кредитов, ежедневный пейдей (пополнение до 1000 🪙, если баланс ниже) "
        "и рейтинг игроков!\n\n"
        "• 🃏 <b>Техасский Холдем:</b> общий и отдельные столы (<code>/poker</code>)\n"
        "• 🎡 <b>Европейская Рулетка:</b> 0–36, общий стол с дилером (<code>/roulette</code>)\n"
        "• 🂡 <b>Блекджек 21:</b> против дилера, 3:2 и удвоение (<code>/blackjack</code>)\n"
        "• 💣 <b>Мины 5×5:</b> алмазы и растущий множитель (<code>/mines</code>)\n"
        "• 🚀 <b>Краш Ракета:</b> до 100×, забери до взрыва (<code>/crash</code>)\n"
        "• 🔻 <b>Плинко:</b> 12 рядов пинов, до 55× (<code>/plinko</code>)\n"
        "• 🎲 <b>Тавернные кости:</b> броски в чате (<code>/roll 2d20</code>)"
    )
    await safe_reply(message, text, reply_markup=kb, parse_mode="HTML")


@games_router.message(Command("roulette", "рулетка"))
async def roulette_handler(message: Message, bot: Bot) -> None:
    """Launch European Roulette Mini App directly."""
    chat_id = message.chat.id
    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="roulette", is_private=is_private)
    await safe_reply(
        message,
        "🎡 <b>Европейская рулетка (0–36)</b>\n"
        "Прямые 35:1, сплит 17:1, стрит 11:1, каре 8:1, дюжины и общий стол с дилером:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@games_router.message(Command("blackjack", "bj", "21", "блекджек"))
async def blackjack_handler(message: Message, bot: Bot) -> None:
    """Launch Blackjack (21) Mini App directly."""
    chat_id = message.chat.id
    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="blackjack", is_private=is_private)
    await safe_reply(
        message,
        "🂡 <b>Блекджек 21</b>\nКлассика против дилера · 3:2 за Blackjack, Hit / Stand / Double:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@games_router.message(Command("mines", "мины", "сапер"))
async def mines_handler(message: Message, bot: Bot) -> None:
    """Launch Mines (5x5) Mini App directly."""
    chat_id = message.chat.id
    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="mines", is_private=is_private)
    await safe_reply(
        message,
        "💣 <b>Мины 5×5</b>\nОткрывай алмазы 💎, расти множитель и забирай выигрыш в любой момент:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@games_router.message(Command("crash", "краш", "ракета"))
async def crash_handler(message: Message, bot: Bot) -> None:
    """Launch Crash Rocket Mini App directly."""
    chat_id = message.chat.id
    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="crash", is_private=is_private)
    await safe_reply(
        message,
        "🚀 <b>Краш Ракета</b>\nМножитель растёт до 100× — успей забрать выигрыш до взрыва:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@games_router.message(Command("plinko", "плинко", "плінко"))
async def plinko_handler(message: Message, bot: Bot) -> None:
    """Launch Plinko Pyramid Mini App directly."""
    chat_id = message.chat.id
    bot_username = await _resolve_bot_username(bot)
    is_private = message.chat.type == "private"
    kb = _build_casino_keyboard(chat_id, bot_username, mode="plinko", is_private=is_private)
    await safe_reply(
        message,
        "🔻 <b>Плинко (12 рядов)</b>\nВыбирай риск (до 55×) и бросай шарики по пирамиде:",
        reply_markup=kb,
        parse_mode="HTML",
    )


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
    web_server = getattr(bot, "games_web_server", None)
    if web_server and hasattr(web_server, "refund_and_reset_table"):
        table, removed = await web_server.refund_and_reset_table(chat_id)
    else:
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
    """Open Poker Room Lobby in this chat (or reset via `/poker reset` for admins)."""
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
