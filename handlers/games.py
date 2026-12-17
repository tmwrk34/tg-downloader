"""
Telegram Bot handlers for Tavern Games Hub & Texas Hold'em.
Provides /games hub, /poker table card with WebApp launch button,
and private card peek alerts (show_alert=True) directly in chat!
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
from services.games.poker.evaluator import evaluate_hand
from services.games.poker.models import MoveType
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


def _build_poker_card_html(table_view: dict) -> str:
    pot = table_view["pot"]
    stage = table_view["stage"]
    last_action = table_view["last_action"]
    cc = (
        " ".join(table_view["community_cards"])
        if table_view["community_cards"]
        else "<i>(ще не роздано)</i>"
    )

    lines = [
        "🎲 <b>Таверна: Стіл Техаського Холдему</b>",
        f"<b>Стадія:</b> <code>{stage.upper()}</code> | <b>Банк:</b> 🪙 <b>{pot}</b>",
        f"<b>Спільні карти:</b> {cc}",
        "━━━━━━━━━━━━━━━━━━━",
        "<b>Гравці за столом:</b>",
    ]

    seats = table_view["seats"]
    for idx, s in enumerate(seats):
        if s:
            dealer_mark = " 🔘 (D)" if table_view["dealer_seat"] == idx else ""
            turn_mark = " ⏳ <b>[ХІД]</b>" if table_view["current_turn_seat"] == idx else ""
            bet_info = f" (ставка: {s['current_bet']})" if s["current_bet"] > 0 else ""
            lines.append(
                f"  {idx + 1}. <b>{html.escape(s['display_name'])}</b>: {s['chips']} 🪙{bet_info}{dealer_mark}{turn_mark}"
            )
        else:
            lines.append(f"  {idx + 1}. <i>(Вільне місце)</i>")

    lines.append("━━━━━━━━━━━━━━━━━━━")
    lines.append(f"💬 <i>{html.escape(last_action)}</i>")

    if table_view.get("winners"):
        lines.append("")
        lines.append("🏆 <b>Переможці роздачі:</b>")
        for w in table_view["winners"]:
            lines.append(
                f"  • <b>{html.escape(w['display_name'])}</b> (+{w['amount_won']} 🪙): {w['hand_description']}"
            )

    return "\n".join(lines)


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
        webapp_url = f"{public_url.rstrip('/')}/poker/index.html?v=4&chat_id={chat_id}"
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


@games_router.callback_query(F.data.startswith("poker:"))
async def on_poker_action_callback(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.data or not callback.from_user:
        return

    parts = callback.data.split(":")
    if len(parts) < 3:
        return

    action = parts[1]
    chat_id = int(parts[-1])
    user_id = callback.from_user.id
    display_name = callback.from_user.first_name
    username = callback.from_user.username

    table = games_manager.get_or_create_poker_table(chat_id)

    # 1. Peek hole cards (show_alert=True popup)
    if action == "peek":
        p = table.get_player(user_id)
        if not p or not p.hole_cards:
            await callback.answer(
                "🃏 Ви зараз не сидите за столом або карти ще не роздані!", show_alert=True
            )
            return

        hand_desc = ""
        cards_str = "  ".join(c.display for c in p.hole_cards)
        if table.community_cards:
            eval_res = evaluate_hand(p.hole_cards + table.community_cards)
            hand_desc = f"\n\nПоточна комбінація:\n🏆 {eval_res.description_uk}"

        alert_text = f"🂠 Ваші кишенькові карти:\n\n{cards_str}{hand_desc}\n\nСтек: {p.chips} 🪙"
        await callback.answer(alert_text, show_alert=True)
        return

    # 2. Toggle seat (sit or stand)
    if action == "toggle_seat":
        existing = table.get_player(user_id)
        if existing:
            ok, msg = table.stand_up(user_id)
        else:
            ok, msg = table.sit_down(user_id, display_name, username)
        await callback.answer(msg, show_alert=not ok)

    # 3. Start hand
    elif action == "start":
        ok, msg = table.start_hand()
        await callback.answer(msg, show_alert=not ok)

    # 4. In-chat betting moves (call, fold, raise)
    elif action == "action":
        move_type = parts[2]
        if move_type == "call":
            to_call = table.highest_bet - (
                table.get_player(user_id).current_bet if table.get_player(user_id) else 0
            )
            move = MoveType.CHECK if to_call == 0 else MoveType.CALL
            ok, msg = table.player_move(user_id, move)
        elif move_type == "fold":
            ok, msg = table.player_move(user_id, MoveType.FOLD)
        elif move_type == "raise":
            target = table.highest_bet + table.min_raise_step
            ok, msg = table.player_move(user_id, MoveType.RAISE, raise_amount=target)
        else:
            ok, msg = False, "Невідомий хід"

        await callback.answer(msg if not ok else f"Хід зроблено: {msg}", show_alert=not ok)

    # Sync live WebApp clients connected to this table
    from utils.proxy import bot_proxy

    ws_server = getattr(bot_proxy, "games_web_server", None)
    if ws_server is not None:
        try:
            await ws_server.broadcast_table_state(table)
        except Exception:
            pass

    # Re-render message card in chat
    view = table.to_view_dict()
    bot_username = await _resolve_bot_username(bot)
    is_private = bool(
        callback.message
        and isinstance(callback.message, Message)
        and callback.message.chat.type == "private"
    )
    card_text = _build_poker_card_html(view)
    kb = _build_poker_keyboard(chat_id, bot_username, is_private=is_private)

    if callback.message:
        try:
            await callback.message.edit_text(card_text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass
