"""Unified Netscape cookies manager command handler (`/cookies`, private admin chat only)."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import tempfile
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply
from utils.telegram_media import download_telegram_file_to_path

logger = logging.getLogger(__name__)

cookies_router = Router(name="cookies")


def _format_cookies_status() -> str:
    from services.media.dl_extras import format_time_ago_uk
    from utils.cookies import get_cookies_stats

    stats = get_cookies_stats()
    if not stats.exists or stats.total_cookies == 0:
        return (
            "🍪 <b>Cookies ще не налаштовані.</b>\n\n"
            "Надішли файл <code>cookies.txt</code> (формат Netscape) з підписом <code>/cookies</code> "
            "у приватний чат із ботом — вони автоматично підхопляться всіма завантажувачами "
            "(YouTube, Instagram, TikTok, X, Reddit, Facebook тощо)."
        )

    ago = format_time_ago_uk(stats.mtime) if stats.mtime else "невідомо"
    lines = [
        f"🍪 <b>Активний cookies.txt</b> (оновлено {ago})",
        f"Всього записів: <b>{stats.total_cookies}</b>\n",
        "🌐 <b>Домени:</b>",
    ]
    for dom, cnt in stats.domain_counts:
        lines.append(f"  • <code>{html.escape(dom)}</code> — {cnt}")
    lines.append(
        "\n<b>Оновлення:</b> скинь новий <code>.txt</code> із підписом <code>/cookies</code> "
        "(оновить лише нові домени, інші збережуться) або <code>/cookies replace</code> (повна заміна).\n"
        "Очистити: <code>/cookies clear</code>"
    )
    return "\n".join(lines)


@cookies_router.message(Command("cookies", "куки", "кукі"))
async def cookies_command_handler(message: Message, command: CommandObject) -> None:
    """
    Manage unified `data/cookies.txt` for all yt-dlp downloaders (admin-only, private chat only).
    - `/cookies`: show current cookie domains & counts
    - `/cookies` (with attached or replied `.txt` file): smart per-domain merge
    - `/cookies replace` (with file): replace entire `cookies.txt`
    - `/cookies clear`: remove `cookies.txt`
    """
    from utils.cookies import MAX_COOKIES_FILE_BYTES, clear_cookies_file, save_cookies_text

    user_id = message.from_user.id if message.from_user else 0
    if user_id not in bot.config.admin_user_ids:
        await safe_reply(message, "⚠️ Керувати cookies можуть лише адміністратори бота.")
        return

    if message.chat.type != "private":
        with contextlib.suppress(Exception):
            await message.delete()
        await safe_reply(
            message,
            "🔒 З міркувань безпеки надсилай <code>/cookies</code> та файл <code>cookies.txt</code> "
            "<b>лише в приватні повідомлення</b> боту!",
            parse_mode="HTML",
        )
        return

    arg = (command.args or "").strip().lower()
    if arg == "clear":
        removed = clear_cookies_file()
        await safe_reply(
            message,
            "🗑 Файл <code>cookies.txt</code> видалено."
            if removed
            else "ℹ️ Файл <code>cookies.txt</code> вже відсутній.",
            parse_mode="HTML",
        )
        return

    doc = message.document
    if doc is None and message.reply_to_message:
        doc = message.reply_to_message.document

    if doc is None:
        await safe_reply(message, _format_cookies_status(), parse_mode="HTML")
        return

    if doc.file_size and doc.file_size > MAX_COOKIES_FILE_BYTES:
        await safe_reply(message, "❌ Файл занадто великий (ліміт 2 МБ).")
        return

    if not message.bot:
        return

    mode = "replace" if arg == "replace" else "merge"
    try:
        with tempfile.TemporaryDirectory(prefix="cookies_up_") as tmp:
            tmp_file = Path(tmp) / "upload.txt"
            ok = await download_telegram_file_to_path(message.bot, doc.file_id, tmp_file)
            if not ok:
                raise RuntimeError("Не вдалося завантажити файл cookies із Telegram.")
            raw_text = tmp_file.read_text(encoding="utf-8", errors="replace")

        stats = await asyncio.to_thread(save_cookies_text, raw_text, mode=mode)
        action_lbl = "повністю замінено" if mode == "replace" else "оновлено (merge по доменах)"
        domains_str = ", ".join(
            f"<code>{html.escape(d)}</code> ({c})" for d, c in stats.domain_counts[:8]
        )
        await safe_reply(
            message,
            f"✅ <b>cookies.txt {action_lbl}!</b>\n"
            f"Всього записів: <b>{stats.total_cookies}</b>\n"
            f"Домени: {domains_str}\n\n"
            "<i>Застосовано одразу для всіх завантажувачів без перезапуску бота.</i>",
            parse_mode="HTML",
        )
    except ValueError as exc:
        await safe_reply(message, f"⚠️ {html.escape(str(exc))}", parse_mode="HTML")
    except Exception as exc:
        logger.warning("Failed to update cookies.txt via /cookies: %s", exc)
        await safe_reply(message, f"❌ Помилка збереження cookies: {exc}")


__all__ = ["cookies_command_handler", "cookies_router"]
