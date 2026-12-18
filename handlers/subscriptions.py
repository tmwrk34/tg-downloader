"""YouTube & TikTok creator subscription command handlers (`/sub`, `/unsub`, `/subs_list`)."""

from __future__ import annotations

import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from filters.admin import is_chat_admin
from services.media.subscriptions import resolve_subscription_target
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply

subscriptions_router = Router(name="subscriptions")


_SUB_LIST_ALIASES = {"list", "ls", "show", "список", "подписки", "підписки"}
_SUB_DEL_ALIASES = {"del", "delete", "rm", "remove", "unsub", "удалить", "видалити"}
_SUB_CHECK_ALIASES = {"check", "poll", "refresh", "проверить", "перевірити"}
_SUB_HELP_ALIASES = {"help", "?", "помощь", "довідка"}


@subscriptions_router.message(Command("sub", "subscribe", "підписатись", "подписаться"))
async def subscribe_command_handler(message: Message, command: CommandObject) -> None:
    """Subscribe this chat to a YouTube or TikTok creator (`/sub <url_or_@handle>`, `/sub list`, `/sub del <id>`)."""
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0

    raw = (command.args or "").strip()
    parts = raw.split(maxsplit=1) if raw else []
    subcmd = parts[0].lower() if parts else ""

    if subcmd in _SUB_LIST_ALIASES and len(parts) == 1:
        await list_subscriptions_command_handler(message)
        return

    if subcmd in _SUB_HELP_ALIASES and len(parts) == 1:
        await safe_reply(
            message,
            "🔔 Использование (или ответь <code>/sub</code> на сообщение со ссылкой):\n"
            "• <code>/sub https://youtube.com/@channel</code> или <code>/sub yt @channel</code>\n"
            "• <code>/sub https://tiktok.com/@username</code> или <code>/sub tt @username</code>\n"
            "• <code>/sub list</code> (или <code>/subs_list</code>) — список подписок\n"
            "• <code>/sub del &lt;id/название&gt;</code> (или <code>/unsub &lt;id&gt;</code>) — отписаться",
            parse_mode="HTML",
        )
        return

    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Только администраторы чата могут управлять подписками.")
        return

    if subcmd in _SUB_CHECK_ALIASES and len(parts) == 1:
        from services.media.subscriptions import poll_subscriptions_once

        status = await safe_reply(message, "🔄 Проверяю подписки на новые видео... ⏳")
        cfg = getattr(bot, "config", None)
        max_bytes = getattr(cfg, "max_payload_bytes", 50 * 1024 * 1024) if cfg else 50 * 1024 * 1024
        count = await poll_subscriptions_once(
            message.bot,
            bot.dl_extras,
            platform_registry=getattr(bot, "platform_registry", None),
            worker_limiter=getattr(bot, "worker_limiter", None),
            max_payload_bytes=max_bytes,
        )
        if count > 0:
            await status.edit_text(
                f"✅ Найдено и отправлено новых видео: <b>{count}</b>", parse_mode="HTML"
            )
        else:
            await status.edit_text("ℹ️ Новых видео пока нет.")
        return

    if subcmd in _SUB_DEL_ALIASES:
        ident = parts[1].strip() if len(parts) > 1 else ""
        if not ident:
            await safe_reply(
                message,
                "Использование: <code>/sub del &lt;id или название&gt;</code>",
                parse_mode="HTML",
            )
            return
        removed = await bot.dl_extras.remove_subscription(chat_id, ident)
        if removed:
            await safe_reply(
                message, f"🗑 Подписка <code>{html.escape(ident)}</code> удалена.", parse_mode="HTML"
            )
        else:
            await safe_reply(
                message,
                f"⚠️ Подписка <code>{html.escape(ident)}</code> не найдена.",
                parse_mode="HTML",
            )
        return

    if not raw and message.reply_to_message:
        raw = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()

    if not raw:
        await safe_reply(
            message,
            "🔔 Использование (или ответь <code>/sub</code> на сообщение со ссылкой):\n"
            "• <code>/sub https://youtube.com/@channel</code> или <code>/sub yt @channel</code>\n"
            "• <code>/sub https://tiktok.com/@username</code> или <code>/sub tt @username</code>\n"
            "• <code>/sub list</code> (или <code>/subs_list</code>) — список подписок\n"
            "• <code>/sub del &lt;id/название&gt;</code> (или <code>/unsub &lt;id&gt;</code>) — отписаться",
            parse_mode="HTML",
        )
        return

    status = await safe_reply(message, "🔎 Проверяю канал... ⏳")
    resolved = await resolve_subscription_target(raw)
    if resolved is None:
        await status.edit_text(
            "❌ Не удалось распознать YouTube или TikTok канал.\n"
            "Попробуй: <code>/sub tt @username</code> или <code>/sub yt @channel</code>",
            parse_mode="HTML",
        )
        return

    platform, channel_id, channel_name, feed_url, last_item_id = resolved
    try:
        sub = await bot.dl_extras.add_subscription(
            chat_id=chat_id,
            platform=platform,
            channel_id=channel_id,
            channel_name=channel_name,
            feed_url=feed_url,
            last_item_id=last_item_id,
        )
    except Exception as exc:
        await status.edit_text(
            f"❌ Не удалось сохранить подписку: <code>{html.escape(str(exc)[:180])}</code>",
            parse_mode="HTML",
        )
        return
    icon = "📺" if platform == "youtube" else "🎵"
    await status.edit_text(
        f"✅ {icon} Подписка добавлена: <b>{html.escape(sub.channel_name)}</b> (<code>#{sub.sub_id}</code>)\n"
        "Бот будет автоматически присылать новые видео в этот чат!",
        parse_mode="HTML",
    )


@subscriptions_router.message(Command("unsub", "unsubscribe", "відписатись", "отписаться"))
async def unsubscribe_command_handler(message: Message, command: CommandObject) -> None:
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0
    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Только администраторы чата могут управлять подписками.")
        return

    ident = (command.args or "").strip()
    if not ident:
        await safe_reply(
            message, "Использование: <code>/unsub &lt;id или название&gt;</code>", parse_mode="HTML"
        )
        return

    removed = await bot.dl_extras.remove_subscription(chat_id, ident)
    if removed:
        await safe_reply(
            message, f"🗑 Подписка <code>{html.escape(ident)}</code> удалена.", parse_mode="HTML"
        )
    else:
        await safe_reply(
            message, f"⚠️ Подписка <code>{html.escape(ident)}</code> не найдена.", parse_mode="HTML"
        )


@subscriptions_router.message(Command("subs_list", "підписки", "подписки"))
async def list_subscriptions_command_handler(message: Message) -> None:
    subs = await bot.dl_extras.list_subscriptions(message.chat.id)
    if not subs:
        await safe_reply(
            message,
            "🔔 В этом чате нет активных подписок.\nДобавить: <code>/sub https://youtube.com/@channel</code>",
            parse_mode="HTML",
        )
        return

    lines = ["🔔 <b>Активные подписки чата:</b>\n"]
    for s in subs:
        icon = "📺" if s.platform == "youtube" else "🎵"
        lines.append(f"• <code>#{s.sub_id}</code> {icon} <b>{html.escape(s.channel_name)}</b>")
    lines.append("\nОтписаться: <code>/unsub &lt;id&gt;</code>")
    await safe_reply(message, "\n".join(lines), parse_mode="HTML")


__all__ = [
    "list_subscriptions_command_handler",
    "subscribe_command_handler",
    "subscriptions_router",
    "unsubscribe_command_handler",
]
