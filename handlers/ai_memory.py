from __future__ import annotations

import html

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from filters.admin import is_chat_admin
from services.munito import format_memory_card
from utils.proxy import bot_proxy as bot
from utils.responses import safe_reply

memory_router = Router(name="ai_memory")


@memory_router.message(Command("memory", "lore", "досьє", "память", "пам'ять"))
async def memory_command_handler(message: Message, command: CommandObject | None = None) -> None:
    """Inspect, search, add, or clear long-term hybrid tavern memories and member dossiers."""
    chat_id = message.chat.id
    chat_title = message.chat.title or message.chat.first_name or "Private Chat"
    user_id = message.from_user.id if message.from_user else 0
    user_name = message.from_user.first_name if message.from_user else "Traveler"

    raw_args = (command.args or "").strip() if command else ""
    parts = raw_args.split(maxsplit=1)
    subcmd = parts[0].lower() if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""

    if subcmd in {"search", "find", "пошук"}:
        if not rest:
            await safe_reply(
                message,
                "🔍 Usage: <code>/memory search &lt;query&gt;</code>",
                parse_mode="HTML",
            )
            return
        results = await bot.munito_service.search_memories(
            chat_id, query=rest, top_k=5, min_score=0.30
        )
        if not results:
            await safe_reply(
                message,
                f"🔍 <b>Tavern Archives:</b> No matching memories found for <code>{html.escape(rest)}</code>.",
                parse_mode="HTML",
            )
            return
        lines = [f"🔍 <b>Search Results for</b> <code>{html.escape(rest)}</code>:"]
        for m in results:
            subj = f"<b>[{html.escape(m.subject)}]</b> " if m.subject else ""
            lines.append(f"• ({m.category}, score={m.score:.2f}) {subj}{html.escape(m.content)}")
        await safe_reply(message, "\n".join(lines), parse_mode="HTML")
        return

    if subcmd in {"remember", "add", "save", "запам'ятай", "додати"}:
        if not rest:
            await safe_reply(
                message,
                "📝 Usage: <code>/memory remember &lt;fact or lore&gt;</code>",
                parse_mode="HTML",
            )
            return
        entry, is_new = await bot.munito_service.remember_fact(
            chat_id=chat_id,
            content=rest,
            category="lore",
            subject="Лор чату",
            participants=user_name,
        )
        status_label = "Recorded new lore" if is_new else "Updated existing lore"
        await safe_reply(
            message,
            f"📜 <b>{status_label} (#{entry.id}):</b> {html.escape(entry.content)}",
            parse_mode="HTML",
        )
        return

    if subcmd in {"style", "стиль", "перл", "pearl"}:
        if not rest:
            await safe_reply(
                message,
                "💬 Usage: <code>/memory style &lt;phrase or pearl&gt;</code>",
                parse_mode="HTML",
            )
            return
        saved = await bot.munito_service.record_chat_style(
            chat_id=chat_id,
            user_name=user_name,
            phrase=rest,
            user_id=user_id,
        )
        if saved:
            await safe_reply(
                message,
                f'💬 <b>Recorded chat pearl:</b> <i>"{html.escape(rest)}"</i>',
                parse_mode="HTML",
            )
        else:
            await safe_reply(
                message,
                f'ℹ️ Pearl was already recorded or invalid: <i>"{html.escape(rest)}"</i>',
                parse_mode="HTML",
            )
        return

    if subcmd in {"dedup", "дедуп"} or (
        subcmd in {"dossier", "dossiers", "досьє"} and rest.lower() == "dedup"
    ):
        cleaned = await bot.munito_service.deduplicate_user_dossiers(chat_id)
        dossiers = await bot.munito_service.get_user_dossiers(chat_id, limit=10)
        lines = [
            f"🧹 <b>Dossier Deduplication Complete!</b> (Cleaned/merged {cleaned} items)\n",
            "🎭 <b>Cleaned Member Dossiers:</b>",
        ]
        if dossiers:
            for d in dossiers:
                uname = f" (@{html.escape(d.username)})" if d.username else ""
                traits = "; ".join(html.escape(t) for t in d.traits)
                lines.append(f"• <b>{html.escape(d.display_name)}</b>{uname}: {traits}")
        else:
            lines.append("<i>No member dossiers recorded yet.</i>")
        await safe_reply(message, "\n".join(lines), parse_mode="HTML")
        return

    if subcmd in {"forget", "delete", "remove", "видалити", "забудь"}:
        if not rest:
            await safe_reply(
                message,
                "🗑 Usage: <code>/memory forget &lt;query or trait&gt;</code>",
                parse_mode="HTML",
            )
            return
        removed_memories = await bot.munito_service.forget_memory(chat_id, rest)
        removed_dossier_traits = await bot.munito_service.forget_dossier_traits(chat_id, rest)
        removed_mem0 = await bot.munito_service.mem0_service.forget_memories(
            chat_id, rest, user_id=user_id
        )
        total = len(removed_memories) + len(removed_dossier_traits) + len(removed_mem0)
        if total == 0:
            await safe_reply(
                message,
                f"ℹ️ Nothing found to forget matching <code>{html.escape(rest)}</code> in lore, Mem0, or dossiers.",
                parse_mode="HTML",
            )
            return
        lines = [f"🗑 <b>Forgotten {total} items matching</b> <code>{html.escape(rest)}</code>:"]
        for m in removed_memories:
            lines.append(f"• [Lore/Episode] {html.escape(m.content)}")
        for m0 in removed_mem0:
            lines.append(f"• [Mem0] {html.escape(m0)}")
        for dt in removed_dossier_traits:
            lines.append(f"• [Dossier: {html.escape(dt['user_name'])}] {html.escape(dt['trait'])}")
        await safe_reply(message, "\n".join(lines), parse_mode="HTML")
        return

    if subcmd in {"dossier", "dossiers", "досьє"}:
        d_parts = rest.split(maxsplit=2)
        if d_parts and d_parts[0].lower() in {"delete", "remove", "del", "видалити"}:
            target_user = d_parts[1] if len(d_parts) > 1 else ""
            trait_query = d_parts[2] if len(d_parts) > 2 else None
            if not target_user:
                await safe_reply(
                    message,
                    "Usage: <code>/memory dossier delete &lt;user&gt; [trait keyword]</code>",
                    parse_mode="HTML",
                )
                return
            success, count, _ = await bot.munito_service.delete_user_dossier(
                chat_id, target_user, trait_query
            )
            if not success:
                await safe_reply(
                    message,
                    f"⚠️ No dossier found for <code>{html.escape(target_user)}</code>.",
                    parse_mode="HTML",
                )
                return
            if trait_query:
                await safe_reply(
                    message,
                    f"🗑 Removed {count} trait(s) matching <code>{html.escape(trait_query)}</code> from <b>{html.escape(target_user)}</b>'s dossier.",
                    parse_mode="HTML",
                )
            else:
                await safe_reply(
                    message,
                    f"🗑 Completely deleted dossier for <b>{html.escape(target_user)}</b>.",
                    parse_mode="HTML",
                )
            return

        dossiers = await bot.munito_service.get_user_dossiers(
            chat_id=chat_id,
            active_user_id=user_id,
            active_user_name=user_name,
            limit=10,
        )
        if not dossiers:
            await safe_reply(
                message,
                "🎭 <b>Tavern Dossiers:</b> No member traits recorded in this chat yet.",
                parse_mode="HTML",
            )
            return
        lines = ["🎭 <b>Tavern Member Dossiers:</b>"]
        for d in dossiers:
            uname = f" (@{html.escape(d.username)})" if d.username else ""
            traits = "; ".join(html.escape(t) for t in d.traits)
            lines.append(f"• <b>{html.escape(d.display_name)}</b>{uname}: {traits}")
        await safe_reply(message, "\n".join(lines), parse_mode="HTML")
        return

    if subcmd in {"clear", "wipe", "reset", "очистити"}:
        if not await is_chat_admin(message.bot, chat_id, user_id):
            await safe_reply(
                message,
                "⚠️ Only chat administrators can wipe long-term tavern archives.",
            )
            return
        deleted = await bot.munito_service.clear_long_term_memory(chat_id)
        await safe_reply(
            message,
            f"🧹 <b>Long-term tavern archives wiped!</b> (Removed {deleted} entries)",
            parse_mode="HTML",
        )
        return

    mem_stats = await bot.munito_service.get_memory_stats(chat_id)
    lore_items = await bot.munito_service.get_chat_lore(chat_id, limit=6)
    dossiers = await bot.munito_service.get_user_dossiers(
        chat_id, active_user_id=user_id, active_user_name=user_name, limit=5
    )
    card_html = format_memory_card(chat_title, chat_id, mem_stats, lore_items, dossiers)
    await safe_reply(message, card_html, parse_mode="HTML")
