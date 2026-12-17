"""Admin command handler for inspecting, downloading, and clearing per-chat trace logs (`/logs`)."""

from __future__ import annotations

import asyncio
import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from filters.admin import is_chat_admin
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply

logs_router = Router(name="logs")


@logs_router.message(Command("logs", "log", "лог", "логи"))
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
    max_body_chars = 3600
    if len(body) > max_body_chars:
        body = "...\n" + body[-max_body_chars:]
    await safe_reply(
        message,
        f"{header}<pre>{html.escape(body)}</pre>",
        parse_mode="HTML",
    )


__all__ = ["logs_command_handler", "logs_router"]
