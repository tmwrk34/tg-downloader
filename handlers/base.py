from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from filters.triggers import TriggerPhraseFilter
from utils.proxy import bot_proxy as bot_ctx
from utils.responses import safe_reply

base_router = Router(name="base")

HELP_MANUAL_HTML = (
    "📖 <b>Bard-Bot Commands & Features Manual</b>\n\n"
    "🎬 <b>Media Downloader:</b>\n"
    "Send any supported link directly into the chat:\n"
    "• <b>TikTok:</b> Videos, short links (<code>vt.tiktok.com</code>), and Photo slideshows (with audio).\n"
    "• <b>Instagram:</b> Reels, Posts, and Carousel albums (<code>/reel/</code>, <code>/p/</code>).\n"
    "• <b>YouTube Shorts:</b> Instant direct video download.\n"
    "• <b>YouTube Videos:</b> Quality selector (1080p, 720p, 360p) or MP3 audio extraction with album art.\n"
    "• <b>Pinterest:</b> Images, video pins, idea pin carousels, and short links (<code>pin.it</code>).\n"
    "• <b>Payload Limit:</b> Up to <b>2GB</b> supported via local Bot API server!\n\n"
    "🎲 <b>Tabletop Dice Roller:</b>\n"
    "• <code>/roll [expression]</code> (aliases: <code>/ролл</code>, <code>/кинь</code>, <code>/кидок</code>) — roll dice publicly (defaults to d20).\n"
    "• <code>/dmroll [expression]</code> (aliases: <code>/дмролл</code>, <code>/дм</code>) — secret roll. In groups, creates an interactive button only you can reveal!\n\n"
    "<b>Notation & Modifiers:</b>\n"
    "• <b>Basic:</b> <code>2d6+3</code>, <code>d20</code>, <code>1d20-2</code>\n"
    "• <b>Cyrillic:</b> <code>2д20</code>, <code>2к20</code>, <code>д20</code>, <code>к20</code>\n"
    "• <b>Text Modifiers:</b> <code>2d6p3</code> / <code>2д6п3</code> (+3), <code>2d6m2</code> / <code>2к6м2</code> (-2)\n"
    "• <b>Keep:</b> <code>4d6k3</code> (keep 3 highest), <code>4d6kl2</code> (keep 2 lowest)\n"
    "• <b>Drop:</b> <code>4d6d2</code> (drop 2 lowest), <code>4d6dh1</code> (drop 1 highest)\n"
    "• <b>Combined:</b> <code>4d6k3+2</code>, <code>4к6к3+2</code>, <code>4d6d2m3</code>\n\n"
    "💬 <b>Natural Language Support:</b>\n"
    "Just type in chat without slash commands:\n"
    "• <code>2d20</code>, <code>d6</code>, <code>2д20</code>, <code>к20</code>, <code>4d6k3+2</code>\n"
    "• <code>roll 2d6</code>, <code>throw d20</code>, <code>roll 20 sided dice</code>, <code>кинь 2д20</code>\n"
    "• <code>dm roll 2d20</code>, <code>hidden roll 4d6k3</code>, <code>дм ролл 2д20</code>\n\n"
    "✨ <b>Inline Mode:</b>\n"
    "• <code>@bot 2d6+3</code> — roll preset or custom dice in any chat.\n"
    "• <code>@bot img &lt;query&gt;</code> / <code>@bot gif &lt;query&gt;</code> — search and send images or GIFs via SearXNG.\n\n"
    "🎙 <b>Voice &amp; 2.5D Animated Circles:</b>\n"
    "• <code>/voice</code> (aliases: <code>/голос</code>, <code>/tts</code>) — interactive neural voice picker with live previews (admins), or <code>/voice &lt;text&gt;</code> to speak immediately.\n"
    "• <code>/avatar</code> (aliases: <code>/аватар</code>, <code>/персонаж</code>) — choose 2.5D LivLiv character rig (Elio / Lilith) for video circles.\n"
    "• <code>/circle [emotion] &lt;text&gt;</code> (aliases: <code>/кружечок</code>, <code>/кружок</code>) — render a 30 FPS animated 2.5D video circle (optional emotion: <code>smile</code>, <code>shy</code>, <code>angry</code>, <code>sad</code>).\n\n"
    "🎲 <b>Tavern Games &amp; Poker:</b>\n"
    "• <code>/games</code> (aliases: <code>/game</code>, <code>/ігри</code>) — Interactive Tavern Games Hub.\n"
    "• <code>/poker</code> (alias: <code>/холдем</code>) — Texas Hold'em 6-max table with WebApp graphics and in-chat card peek!\n\n"
    "🎭 <b>Tavern Chatterbot (SLM / Markov):</b>\n"
    "• <code>/chatter</code> (aliases: <code>/бард</code>, <code>/дурачок</code>, <code>/балабол</code>) — Interactive control card with inline buttons.\n"
    "• <code>/chatter on|off</code> — Enable or disable the chatterbot in this chat.\n"
    "• <code>/chatter chance &lt;0-100&gt;</code> — Set random message reply chance (%).\n"
    "• <code>/chatter react &lt;0-100&gt;</code> — Set random emoji reaction chance (%).\n"
    "• <code>/chatter cooldown &lt;sec&gt;</code> — Set anti-spam cooldown in seconds.\n"
    "• <code>/chatter learn on|off</code> — Enable or disable vocabulary learning.\n"
    "• <code>/chatter clear</code> — Wipe this chat's learned vocabulary.\n\n"
    "🤖 <b>Munito AI Assistant &amp; Tavern Archives:</b>\n"
    "• Tag <code>@bard_taverna_bot &lt;question&gt;</code> or reply to any message/photo/GIF/video — supports web search, MP3 music, voice replies, 2.5D video circles, Python sandbox, and Sculta 3D CAD.\n"
    "• <code>/ai</code> — Interactive assistant card (status, model switch, reasoning effort, context, token stats).\n"
    "• <code>/memory</code> (aliases: <code>/lore</code>, <code>/досьє</code>) — Inspect hybrid long-term tavern archives, search memories (<code>/memory search &lt;query&gt;</code>), view/clean dossiers (<code>/memory dossier</code>, <code>/memory dedup</code>, <code>/memory forget &lt;query&gt;</code>).\n"
    "• <code>/prompt</code> (aliases: <code>/sysprompt</code>, <code>/системник</code>) — View active system prompt. Admins can update it (<code>/prompt set &lt;text&gt;</code>) or reset (<code>/prompt reset</code>).\n\n"
    "📜 <b>Tavern Quote Scrolls & Letters:</b>\n"
    "• <code>/q</code> or <code>/quote</code> (alias: <code>/цитата</code>) — Reply to any message to forge an authentic medieval scroll.\n"
    "• <b>Letter with Image Seal:</b> Reply to any photo with <code>/q &lt;letter text&gt;</code> — the photo becomes a 3D wax seal!\n"
    "• <b>Custom Text & Author:</b> <code>/quote &lt;text&gt; — Author</code> to inscribe your own words.\n"
    "• <b>Omit Author:</b> Add <code>-</code> at the end (e.g. <code>/q -</code> or <code>/quote &lt;text&gt; -</code>) to suppress the signature.\n\n"
    "<b>Single-Letter Modifiers (Freely Combinable):</b>\n"
    "• <b>Backgrounds:</b> <code>d</code> (Dagger), <code>b</code> (Basic), <code>a</code> (Arrow), <code>e</code> (Ell), <code>o</code> (Fired)\n"
    "• <b>Layout:</b> <code>s</code> (no seal), <code>f</code> (no dropcap), <code>sf</code> (plain manuscript)\n"
    "• <b>Examples:</b> <code>/qd</code> (Dagger scroll), <code>/qsa</code> (Arrow without seal), <code>/qsfd</code> (Plain Dagger manuscript), <code>/qo</code> (Fired edges).\n\n"
    "🏓 <b>Utilities:</b>\n"
    "• <code>/help</code> — Show this manual.\n"
    "• <code>ping</code> — Check bot connection and status."
)


@base_router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject | None = None,
    is_admin: bool = False,
    is_private: bool = False,
) -> None:
    # Handle deep-link from group chats: `/start (poker|casino|roulette)_<chat_id>`
    start_arg = (command.args or "").strip() if command else ""
    deeplink_mode: str | None = None
    target_chat_id = 0
    for prefix, mode_name in (
        ("poker_", "poker"),
        ("casino_", "hub"),
        ("roulette_", "roulette"),
        ("blackjack_", "blackjack"),
        ("mines_", "mines"),
        ("crash_", "crash"),
        ("plinko_", "plinko"),
    ):
        if start_arg.startswith(prefix):
            deeplink_mode = mode_name
            try:
                target_chat_id = int(start_arg[len(prefix) :])
            except ValueError:
                target_chat_id = 0
            break

    if deeplink_mode and target_chat_id:
        cfg = getattr(bot_ctx, "config", None)
        allowed = getattr(cfg, "allowed_chat_ids", set()) if cfg else set()
        public_url = getattr(cfg, "webapp_public_url", None) if cfg else None
        if (not allowed or target_chat_id in allowed) and public_url:
            from services.games.server import WEBAPP_ASSET_VERSION

            webapp_url = (
                f"{public_url.rstrip('/')}/poker/index.html"
                f"?v={WEBAPP_ASSET_VERSION}&mode={deeplink_mode}&chat_id={target_chat_id}"
            )
            btn_label = {
                "poker": "🃏 Открыть покер",
                "roulette": "🎡 Открыть рулетку",
                "blackjack": "🂡 Открыть Блекджек 21",
                "mines": "💣 Открыть Мины 5×5",
                "crash": "🚀 Открыть Краш Ракету",
                "plinko": "🔻 Открыть Плинко",
                "hub": "🎰 Открыть Казино Таверны",
            }[deeplink_mode]
            prompt_html = {
                "poker": "🃏 <b>Покерные комнаты готовы!</b>\nНажми кнопку ниже, чтобы выбрать стол или создать отдельный:",
                "roulette": "🎡 <b>Европейская рулетка готова!</b>\nНажми кнопку ниже, чтобы сделать ставки:",
                "blackjack": "🂡 <b>Стол Блекджека (21) готов!</b>\nНажми кнопку ниже, чтобы сыграть против дилера:",
                "mines": "💣 <b>Поле Мины 5×5 готово!</b>\nНажми кнопку ниже, чтобы испытать удачу:",
                "crash": "🚀 <b>Краш Ракета на старте!</b>\nНажми кнопку ниже, чтобы запустить полёт:",
                "plinko": "🔻 <b>Пирамида Плинко готова!</b>\nНажми кнопку ниже, чтобы бросать шары:",
                "hub": "🎰 <b>Казино Таверны открыто!</b>\nНажми кнопку ниже, чтобы выбрать игру и посмотреть рейтинг:",
            }[deeplink_mode]
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=btn_label,
                            web_app=WebAppInfo(url=webapp_url),
                        )
                    ]
                ]
            )
            await message.answer(prompt_html, reply_markup=kb, parse_mode="HTML")
            return

    first_name = message.from_user.first_name if message.from_user else "user"
    status_suffix = " 👑 (Admin/Dev)" if is_admin and is_private else ""

    await message.answer(
        f"Hello, {first_name}! 👋{status_suffix}\n\n"
        "🎬 <b>Media Downloader:</b> Send any supported TikTok, Instagram, YouTube, or Pinterest link.\n"
        "🎲 <b>Dice Roller:</b> Use <code>/roll [expression]</code> (e.g. <code>2d6+3</code>, <code>4d6k3</code>) or type dice in chat!\n"
        "🔒 <b>Secret Rolls:</b> Use <code>/dmroll [expression]</code> for hidden rolls.\n"
        "✨ <b>Inline Mode:</b> Type <code>@bot</code> to roll dice or search images/GIFs (<code>img</code>, <code>gif</code>).\n"
        "🎙 <b>Voice &amp; Circles:</b> Use <code>/voice</code>, <code>/avatar</code>, and <code>/circle &lt;text&gt;</code>.\n"
        "🎭 <b>Tavern Chatter:</b> Type <code>/chatter</code> to configure the local bard chatterbot.\n"
        "🤖 <b>AI Assistant:</b> Tag <code>@bot &lt;prompt&gt;</code> or type <code>/ai</code> for settings.\n"
        "📖 <b>Help:</b> Type <code>/help</code> for full documentation and options.",
        parse_mode="HTML",
    )


@base_router.message(Command("help", "хелп", "довідка", "помощь"))
@base_router.message(TriggerPhraseFilter(category="help", exact_match=True))
async def help_command_handler(message: Message) -> None:
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎲 Try Inline Dice",
                    switch_inline_query_current_chat="",
                )
            ]
        ]
    )
    await safe_reply(message, HELP_MANUAL_HTML, reply_markup=keyboard, parse_mode="HTML")


@base_router.message(TriggerPhraseFilter(category="ping", exact_match=True))
async def ping_handler(message: Message, matched_phrase: str = "") -> None:
    await safe_reply(
        message, "Pong! 🏓 Alive, well, and comfortably running inside a Raspberry Pi."
    )
