"""
Extended Downloader Handlers:
- YouTube Pro: `/yt <url> 1:20-1:45` clips, `/subs <url>` subtitles, `/ytsum <url>` AI summary
- Chat Settings & Stats: `/dl` (quiet mode + repeat guard), `/dlstats` (top platforms/users/meme of week)
- Media Action Buttons: `🎵 Звук`, `🗜 Стиснути`, `🔁 GIF`, `📝 Текст` under delivered videos
- Creator Subscriptions: `/sub`, `/unsub`, `/subs_list` (YouTube RSS & TikTok)
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import subprocess
import tempfile
from pathlib import Path

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from downloader.platforms.youtube import YouTubeService, parse_time_range
from filters.admin import is_chat_admin
from services.dl_extras import ChatDownloaderSettings, get_media_action
from services.subscriptions import resolve_subscription_target
from services.worker import chat_action_heartbeat
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply, safe_reply_audio, safe_reply_video
from utils.telegram_media import download_telegram_file_to_path

logger = logging.getLogger(__name__)

downloader_extras_router = Router(name="downloader_extras")


def build_media_action_keyboard(token: str) -> InlineKeyboardMarkup:
    """Compact 1-click post-processing buttons attached under delivered videos."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎵 Звук", callback_data=f"mact:audio:{token}"),
                InlineKeyboardButton(text="🗜 Стиснути", callback_data=f"mact:compress:{token}"),
                InlineKeyboardButton(text="🔁 GIF", callback_data=f"mact:gif:{token}"),
                InlineKeyboardButton(text="📝 Текст", callback_data=f"mact:text:{token}"),
            ]
        ]
    )


def _format_dl_settings_card(cfg: ChatDownloaderSettings) -> str:
    quiet_lbl = "🟢 Увімкнено (видаляє повідомлення з лінком)" if cfg.quiet_mode else "⚪️ Вимкнено"
    rep_lbl = "🟢 Увімкнено (попереджає про баяни)" if cfg.repeat_guard else "⚪️ Вимкнено"
    return (
        "⚙️ <b>Налаштування завантажувача чату</b>\n\n"
        f"🤫 <b>Тихий режим:</b> {quiet_lbl}\n"
        f"🔁 <b>Захист від повторів:</b> {rep_lbl}"
    )


def _build_dl_settings_keyboard(chat_id: int, cfg: ChatDownloaderSettings) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🤫 Тихий режим: {'ON' if cfg.quiet_mode else 'OFF'}",
                    callback_data=f"dlcfg:quiet:{chat_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🔁 Захист від повторів: {'ON' if cfg.repeat_guard else 'OFF'}",
                    callback_data=f"dlcfg:repeat:{chat_id}",
                )
            ],
        ]
    )


# ---------------------------------------------------------------------------
# YouTube Pro: Clips (/yt), Subtitles (/subs), AI Summary (/ytsum)
# ---------------------------------------------------------------------------


def _get_youtube_service() -> YouTubeService:
    svc = bot.platform_registry.get_service_by_name("youtube")
    if isinstance(svc, YouTubeService):
        return svc
    return YouTubeService(bot.downloader_core)


async def _send_youtube_subtitles(target_msg: Message, url: str) -> None:
    yt = _get_youtube_service()
    res = await yt.fetch_subtitles(url)
    if res is None:
        await safe_reply(target_msg, "❌ Для цього YouTube-відео субтитри недоступні.")
        return
    title, lang, srt_text, plain_text = res
    safe_name = f"subtitles_{lang}.srt"
    await target_msg.answer_document(
        document=BufferedInputFile(srt_text.encode("utf-8"), filename=safe_name),
        caption=f"📝 <b>{html.escape(title)}</b> (субтитри: <code>{html.escape(lang)}</code>)",
        parse_mode="HTML",
    )
    if len(plain_text) <= 1500:
        await safe_reply(
            target_msg, f"📄 <b>Текст:</b>\n{html.escape(plain_text)}", parse_mode="HTML"
        )


async def _send_youtube_summary(target_msg: Message, url: str) -> None:
    if not bot.munito_service.is_configured:
        await safe_reply(target_msg, "⚠️ Munito AI не налаштований — переказ недоступний.")
        return
    yt = _get_youtube_service()
    res = await yt.fetch_subtitles(url)
    if res is None:
        await safe_reply(
            target_msg, "❌ Субтитри для цього відео не знайдено — немає з чого робити переказ."
        )
        return
    title, lang, _, plain_text = res
    trimmed = plain_text[:12000]
    prompt = (
        f"Зроби стислий, структурований переказ (TL;DR) українською мовою у вигляді 5–7 чітких "
        f"булет-поінтів для YouTube-відео «{title}» (мова субтитрів: {lang}). "
        f"Без води, лише головні тези:\n\n{trimmed}"
    )
    reply = await bot.munito_service.ask(
        prompt=prompt,
        chat_id=target_msg.chat.id,
        user_name="YouTube Summary",
    )
    header = f"🧠 <b>Переказ відео:</b> {html.escape(title)}\n\n"
    await safe_reply(target_msg, header + html.escape(reply.text[:3600]), parse_mode="HTML")


async def handle_youtube_subs_or_summary_callback(
    callback: CallbackQuery,
    mode: str,
    video_id: str,
) -> None:
    """Handle `yt:subs:<id>` and `yt:sum:<id>` buttons from the YouTube picker."""
    target_msg = callback.message if isinstance(callback.message, Message) else None
    url = f"https://www.youtube.com/watch?v={video_id}"
    await callback.answer(
        "📝 Завантажую субтитри..." if mode == "subs" else "🧠 Генерую переказ..."
    )
    if not target_msg:
        return
    try:
        if mode == "subs":
            await _send_youtube_subtitles(target_msg, url)
        else:
            await _send_youtube_summary(target_msg, url)
    except Exception as exc:
        logger.warning("YouTube %s callback failed for %s: %s", mode, video_id, exc)
        await safe_reply(target_msg, f"❌ Помилка обробки субтитрів: {exc}")


@downloader_extras_router.message(Command("yt", "clip", "фрагмент"))
async def yt_clip_command_handler(message: Message, command: CommandObject) -> None:
    """Download only a specific time range from a YouTube video (`/yt <url> 1:20-1:45`)."""
    args = (command.args or "").strip().split()
    if len(args) < 2:
        await safe_reply(
            message,
            "✂️ Використання: <code>/yt &lt;youtube_url&gt; 1:20-1:45</code>\n"
            "Завантажує лише обраний фрагмент без скачування всього відео (макс. 15 хв).",
            parse_mode="HTML",
        )
        return

    url, time_spec = args[0], args[1]
    parsed = parse_time_range(time_spec)
    if parsed is None:
        await safe_reply(
            message,
            "⚠️ Невірний інтервал часу. Приклад: <code>1:20-1:45</code> або <code>0:10-0:35</code> (макс. 15 хв).",
            parse_mode="HTML",
        )
        return

    yt = _get_youtube_service()
    if not yt.is_supported(url):
        await safe_reply(message, "⚠️ Посилання має бути на YouTube.")
        return

    start_sec, end_sec = parsed
    status_msg = await safe_reply(
        message,
        f"✂️ Вирізаю фрагмент <code>{html.escape(time_spec)}</code>... ⏳",
        parse_mode="HTML",
    )
    try:
        opts = yt.build_section_options(start_sec, end_sec, quality="720")
        async with (
            bot.worker_limiter.acquire_download(),
            chat_action_heartbeat(message, ChatAction.UPLOAD_VIDEO),
        ):
            downloaded = await asyncio.wait_for(
                yt.download(url, extra_opts=opts),
                timeout=300,
            )
            async with downloaded:
                await safe_reply_video(
                    message,
                    video=FSInputFile(downloaded.filepath),
                    caption=f"✂️ <b>{html.escape(downloaded.title or 'YouTube Clip')}</b> ({html.escape(time_spec)})",
                    duration=int(end_sec - start_sec),
                    supports_streaming=True,
                )
        with contextlib.suppress(Exception):
            await status_msg.delete()
    except Exception as exc:
        logger.warning("YouTube section download failed for %s (%s): %s", url, time_spec, exc)
        await status_msg.edit_text(f"❌ Не вдалося вирізати фрагмент: {exc}")


@downloader_extras_router.message(Command("subs", "subtitles", "субтитри"))
async def yt_subs_command_handler(message: Message, command: CommandObject) -> None:
    """Fetch YouTube subtitles as `.srt` + text (`/subs <url>`)."""
    url = (command.args or "").strip()
    if not url and message.reply_to_message:
        url = (message.reply_to_message.text or "").strip()
    if not url:
        await safe_reply(
            message, "📝 Використання: <code>/subs &lt;youtube_url&gt;</code>", parse_mode="HTML"
        )
        return
    try:
        await _send_youtube_subtitles(message, url)
    except Exception as exc:
        await safe_reply(message, f"❌ Помилка завантаження субтитрів: {exc}")


@downloader_extras_router.message(Command("ytsum", "tldr", "переказ"))
async def yt_summary_command_handler(message: Message, command: CommandObject) -> None:
    """Summarize a YouTube video from its subtitles (`/ytsum <url>`)."""
    url = (command.args or "").strip()
    if not url and message.reply_to_message:
        url = (message.reply_to_message.text or "").strip()
    if not url:
        await safe_reply(
            message, "🧠 Використання: <code>/ytsum &lt;youtube_url&gt;</code>", parse_mode="HTML"
        )
        return
    status = await safe_reply(message, "🧠 Читаю субтитри та готую переказ... ⏳")
    try:
        await _send_youtube_summary(message, url)
        with contextlib.suppress(Exception):
            await status.delete()
    except Exception as exc:
        await status.edit_text(f"❌ Не вдалося зробити переказ: {exc}")


# ---------------------------------------------------------------------------
# Chat Downloader Settings (/dl) & Download Stats (/dlstats)
# ---------------------------------------------------------------------------


@downloader_extras_router.message(Command("dl", "dlconfig", "завантаження"))
async def dl_settings_command_handler(message: Message) -> None:
    """Interactive settings card for Quiet Mode and Repeat Guard (Admins)."""
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0
    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(
            message, "⚠️ Лише адміністратори чату можуть змінювати налаштування завантажувача."
        )
        return

    cfg = await bot.dl_extras.get_settings(chat_id)
    await safe_reply(
        message,
        _format_dl_settings_card(cfg),
        reply_markup=_build_dl_settings_keyboard(chat_id, cfg),
        parse_mode="HTML",
    )


@downloader_extras_router.callback_query(F.data.startswith("dlcfg:"))
async def dl_settings_callback_handler(callback: CallbackQuery) -> None:
    if not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return
    _, field, raw_cid = parts
    try:
        chat_id = int(raw_cid)
    except ValueError:
        return

    user_id = callback.from_user.id if callback.from_user else 0
    if not await is_chat_admin(callback.bot, chat_id, user_id):
        await callback.answer("⚠️ Лише для адміністраторів чату.", show_alert=True)
        return

    cur = await bot.dl_extras.get_settings(chat_id)
    if field == "quiet":
        cfg = await bot.dl_extras.update_settings(chat_id, quiet_mode=not cur.quiet_mode)
    elif field == "repeat":
        cfg = await bot.dl_extras.update_settings(chat_id, repeat_guard=not cur.repeat_guard)
    else:
        return

    await callback.answer("Збережено ✅")
    if callback.message and isinstance(callback.message, Message):
        with contextlib.suppress(Exception):
            await callback.message.edit_text(
                _format_dl_settings_card(cfg),
                reply_markup=_build_dl_settings_keyboard(chat_id, cfg),
                parse_mode="HTML",
            )


@downloader_extras_router.message(Command("dlstats", "стата", "мемтижня"))
async def dl_stats_command_handler(message: Message) -> None:
    """Show 7-day chat download stats: top platforms, top sharers, and Meme of the Week."""
    stats = await bot.dl_extras.get_stats(message.chat.id, days=7)
    if stats.total_downloads == 0:
        await safe_reply(message, "📊 За останні 7 днів у цьому чаті ще не було завантажень.")
        return

    lines = [
        f"📊 <b>Статистика завантажень за 7 днів</b> (всього: <b>{stats.total_downloads}</b>)\n"
    ]
    if stats.top_platforms:
        lines.append("🌐 <b>Топ платформ:</b>")
        for plat, cnt in stats.top_platforms:
            lines.append(f"  • {html.escape(plat.capitalize())}: <b>{cnt}</b>")
        lines.append("")

    if stats.top_users:
        lines.append("🏆 <b>Хто скидає найбільше:</b>")
        for idx, (uname, cnt) in enumerate(stats.top_users, 1):
            lines.append(f"  {idx}. {html.escape(uname)} — <b>{cnt}</b>")
        lines.append("")

    if stats.meme_of_week:
        title, plat, cnt = stats.meme_of_week
        lines.append(
            f"🔥 <b>Мем тижня:</b> {html.escape(title[:90])} "
            f"<i>({html.escape(plat)}, скидали {cnt}×)</i>"
        )

    await safe_reply(message, "\n".join(lines), parse_mode="HTML")


# ---------------------------------------------------------------------------
# Post-Download Media Action Buttons (`mact:audio|compress|gif|text:<token>`)
# ---------------------------------------------------------------------------


def _ffmpeg_convert_sync(src_path: Path, dst_path: Path, mode: str) -> None:
    if mode == "audio":
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            "2",
            "-i",
            str(src_path),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(dst_path),
        ]
    elif mode == "compress":
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            "2",
            "-i",
            str(src_path),
            "-vf",
            "scale='min(480,iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "30",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-movflags",
            "+faststart",
            str(dst_path),
        ]
    elif mode == "gif":
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            "2",
            "-t",
            "12",
            "-i",
            str(src_path),
            "-an",
            "-vf",
            "fps=12,scale='min(480,iw)':-2:flags=lanczos",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "26",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(dst_path),
        ]
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    res = subprocess.run(cmd, capture_output=True, check=False, timeout=90)
    if res.returncode != 0 or not dst_path.is_file():
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or f"ffmpeg exited with code {res.returncode}")


@downloader_extras_router.callback_query(F.data.startswith("mact:"))
async def media_action_callback_handler(callback: CallbackQuery) -> None:
    """Handle 1-click post-processing buttons under downloaded videos."""
    if not callback.data or not callback.message or not isinstance(callback.message, Message):
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return
    _, op, token = parts
    entry = get_media_action(token)
    if not entry:
        await callback.answer("⏳ Кнопка застаріла — скинь посилання ще раз.", show_alert=True)
        return

    labels = {
        "audio": "🎵 Витягую звук...",
        "compress": "🗜 Стискаю відео...",
        "gif": "🔁 Роблю GIF...",
        "text": "📝 Витягую текст...",
    }
    await callback.answer(labels.get(op, "⏳ Обробляю..."))
    target_msg = callback.message

    if op == "text":
        url = entry.get("url") or ""
        if entry.get("platform") == "youtube" and url:
            await _send_youtube_subtitles(target_msg, url)
        else:
            title = entry.get("title") or target_msg.caption or ""
            if title:
                await safe_reply(
                    target_msg, f"📝 <b>Опис / текст:</b>\n{html.escape(title)}", parse_mode="HTML"
                )
            else:
                await safe_reply(target_msg, "ℹ️ Текст/субтитри для цього відео відсутні.")
        return

    file_id = entry.get("file_id")
    if not file_id or not callback.bot:
        return

    try:
        async with bot.worker_limiter.acquire_transcode():
            with tempfile.TemporaryDirectory(prefix="mact_") as tmp:
                tmp_dir = Path(tmp)
                src = tmp_dir / "input.mp4"
                ok = await download_telegram_file_to_path(callback.bot, file_id, src)
                if not ok:
                    raise RuntimeError("Не вдалося завантажити відеофайл із Telegram.")

                if op == "audio":
                    dst = tmp_dir / "audio.mp3"
                    await asyncio.to_thread(_ffmpeg_convert_sync, src, dst, "audio")
                    await safe_reply_audio(
                        target_msg,
                        audio=FSInputFile(dst),
                        title=(entry.get("title") or "Audio")[:64],
                    )
                elif op == "compress":
                    dst = tmp_dir / "compressed.mp4"
                    await asyncio.to_thread(_ffmpeg_convert_sync, src, dst, "compress")
                    await safe_reply_video(
                        target_msg,
                        video=FSInputFile(dst),
                        caption="🗜 Стиснута версія (480p)",
                        supports_streaming=True,
                    )
                elif op == "gif":
                    dst = tmp_dir / "loop.mp4"
                    await asyncio.to_thread(_ffmpeg_convert_sync, src, dst, "gif")
                    await target_msg.answer_animation(
                        animation=FSInputFile(dst),
                        caption="🔁 GIF (перші 12с)",
                    )
    except Exception as exc:
        logger.warning("Media action %s failed: %s", op, exc)
        await safe_reply(target_msg, f"❌ Не вдалося виконати дію: {exc}")


# ---------------------------------------------------------------------------
# Author Subscriptions (/sub, /unsub, /subs_list)
# ---------------------------------------------------------------------------


@downloader_extras_router.message(Command("sub", "subscribe", "підписатись", "подписаться"))
async def subscribe_command_handler(message: Message, command: CommandObject) -> None:
    """Subscribe this chat to a YouTube or TikTok creator (`/sub <url_or_@handle>` or reply to a link)."""
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0
    if not await is_chat_admin(message.bot, chat_id, user_id):
        await safe_reply(message, "⚠️ Только администраторы чата могут управлять подписками.")
        return

    raw = (command.args or "").strip()
    if not raw and message.reply_to_message:
        raw = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()

    if not raw:
        await safe_reply(
            message,
            "🔔 Использование (или ответь <code>/sub</code> на сообщение со ссылкой):\n"
            "• <code>/sub https://youtube.com/@channel</code> или <code>/sub yt @channel</code>\n"
            "• <code>/sub https://tiktok.com/@username</code> или <code>/sub tt @username</code>\n"
            "Список подписок: <code>/subs_list</code> | Отписаться: <code>/unsub &lt;id/название&gt;</code>",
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


@downloader_extras_router.message(Command("unsub", "unsubscribe", "відписатись", "отписаться"))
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


@downloader_extras_router.message(Command("subs_list", "підписки", "подписки"))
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


# ---------------------------------------------------------------------------
# Unified Cookies Manager (`/cookies` — private admin chat only)
# ---------------------------------------------------------------------------


def _format_cookies_status() -> str:
    from services.dl_extras import format_time_ago_uk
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


@downloader_extras_router.message(Command("cookies", "куки", "кукі"))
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
