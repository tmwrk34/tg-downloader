"""
Prompts, tool schemas, data models, Telegram UI cards, and Markdown-to-HTML
formatting for the Munito AI Assistant.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.avatar_renderer import DEFAULT_AVATAR_ID
from services.prompt import DEFAULT_SYSTEM_PROMPT as DEFAULT_SYSTEM_PROMPT
from services.tts import DEFAULT_TTS_VOICE

AI_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "roll_dice",
            "description": (
                "Roll tabletop RPG dice using standard notation (e.g. '1d20', '2d6+5', '4d6kh3', '1d100', '2d20kl1'). "
                "Evaluates real cryptographically secure random rolls with kept/dropped status, modifiers, and critical hit/fail detection."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Standard dice notation expression, e.g. '1d20', '2d6+4', '3d8', '1d100', '4d6kh3'",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Optional in-game reason, action, or skill check name (e.g. 'stealth check', 'атака', 'перевірка уважності')",
                    },
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_fact",
            "description": (
                "Save an important fact, inside joke, group rule, decision, or event into long-term tavern memory for this chat."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["lore", "fact", "inside_joke", "rule", "event", "style"],
                        "description": "Category of the memory entry (lore, fact, inside_joke, rule, event, or style).",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Short topic or subject header (e.g. 'Сервер', 'Правило таверни', 'Мем про каву').",
                    },
                    "fact": {
                        "type": "string",
                        "description": "The concise, self-contained fact or lore statement to remember.",
                    },
                },
                "required": ["subject", "fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_user_dossier",
            "description": (
                "Comprehensive management of member dossiers in the Tavern Ledger: add a trait, "
                "replace all traits with a clean summary, delete specific traits or whole dossiers, "
                "or merge duplicate profiles (e.g. merging 'Bard' and '@bard_taverna_bot')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "user_name": {
                        "type": "string",
                        "description": "Display name or @username of the chat member (e.g. 'Illya', 'Бард').",
                    },
                    "action": {
                        "type": "string",
                        "enum": ["add", "replace", "delete", "merge"],
                        "description": (
                            "Action: 'add' to append/update a trait; 'replace' to overwrite all existing traits with a clean summary; "
                            "'delete' to remove a specific trait or whole user dossier; 'merge' to merge this user's profile into merge_target."
                        ),
                    },
                    "trait_or_note": {
                        "type": "string",
                        "description": "The trait text to add, the replacement summary to set (for 'replace'), or the keyword/trait to remove (for 'delete').",
                    },
                    "merge_target": {
                        "type": "string",
                        "description": "Destination user name when action='merge' (e.g. 'Бард').",
                    },
                },
                "required": ["user_name", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget_fact",
            "description": (
                "Remove a specific outdated or unwanted fact, memory, or member dossier trait from the chat's long-term tavern archives."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keywords or description of the memory to delete.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_tavern_archives",
            "description": (
                "Search the chat's long-term hybrid memory archives (past episodes, lore, and user dossiers) for specific topics or events."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query or keywords to look up in past conversations and lore.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the live internet using SearXNG for up-to-date news, facts, documentation, Reddit threads, or general queries. "
                "Returns concise titles, URLs, and snippets."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query string.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (1-10, default 5).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": (
                "Open and read a public web page URL (articles, Reddit posts, docs, news, etc.) and return clean Markdown text "
                "plus extracted image URLs found on the page. Always use this when a user shares or references a link."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The full http:// or https:// URL to fetch and read.",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_images",
            "description": (
                "Search the internet for images using SearXNG. Returns image URLs, titles, and resolutions. "
                "Combine with `attach_image` to send found images directly into the Telegram chat."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Image search query string.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of image results to return (1-10, default 5).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "attach_image",
            "description": (
                "Attach a public image URL (from `search_images` or `fetch_url`) to be sent directly as a photo in the Telegram chat "
                "alongside your reply. Up to 4 images per reply."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Direct public http:// or https:// image URL to send.",
                    },
                    "caption": {
                        "type": "string",
                        "description": "Optional short caption for the photo.",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_python",
            "description": (
                "Execute a Python 3.13 script in a persistent per-chat offline sandbox (256MB workspace, files persist across calls for 15 min; has numpy, pillow, matplotlib, and `sculta` CLI). "
                "You can build large `.sculta` models incrementally across multiple calls, read/edit files from previous calls, or render rotating 3D GIFs. "
                "Any NEW .png/.jpg/.gif file saved during the call is automatically sent to the Telegram chat (GIFs play as looping animations)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python 3.13 code to execute. Print final results to stdout.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Execution timeout in seconds (1-45, default 25).",
                    },
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sculta_spec",
            "description": (
                "Get the compact language reference for the Sculta 3D CAD engine (formerly Forma). "
                "Call this first before writing a `.sculta` script if you need to check exact Sculta-Pipe syntax, primitives, or transforms."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_3d_model",
            "description": (
                "REQUIRED for all 3D object/model/CAD generation requests. "
                "Compile a Sculta 3D modeling script (`.sculta`, Sculta-Pipe syntax) into a 3D file (.stl, .glb, .obj, .step, .3mf), "
                "a 4-view studio PNG preview render, and an optional SVG blueprint. "
                "Uses pipe syntax, e.g.: `part = box(4, 2, 0.4) | cut(cyl(0.5, 1)) | move(0, 0, 1)`. "
                "Call `sculta_spec` first to verify exact primitives/transforms. "
                "The preview image and 3D model file are automatically sent directly to the Telegram chat."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "script": {
                        "type": "string",
                        "description": "Sculta-Pipe DSL script defining the 3D model (call `sculta_spec` first if unsure about syntax).",
                    },
                    "output_format": {
                        "type": "string",
                        "enum": ["stl", "glb", "obj", "step", "3mf"],
                        "description": "3D export format (default 'stl' for 3D printing, 'glb' for web/games).",
                    },
                    "filename": {
                        "type": "string",
                        "description": "Base filename without extension (e.g. 'flange', 'dice_tower').",
                    },
                    "include_blueprint": {
                        "type": "boolean",
                        "description": "Whether to also generate a dimensioned SVG engineering blueprint.",
                    },
                },
                "required": ["script"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reset_sandbox",
            "description": (
                "Clear all files in this chat's persistent sandbox workspace to start fresh."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_audio",
            "description": (
                "Search for a song, ballad, soundtrack, or audio track (via YouTube/music search query or direct URL), "
                "download it as MP3 with cover art and metadata, and send it directly to the Telegram chat as a playable audio file. "
                "Use whenever the user asks to find, play, download, or send a song, ballad, melody, or soundtrack (up to 2 tracks per reply, max 15 min each)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Song/ballad title, artist, keywords (e.g. 'The Witcher Toss a Coin to Your Witcher'), or a direct YouTube/SoundCloud URL.",
                    },
                    "caption": {
                        "type": "string",
                        "description": "Optional short caption for the audio message.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_voice",
            "description": (
                "Synthesize spoken text into a Telegram voice message (OGG/Opus) using the chat's selected neural TTS voice. "
                "Use whenever the user asks you to say something out loud, read a joke/toast/poem/reply as a voice message, or reply with voice."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "The exact text to speak aloud (plain natural speech, max 1500 chars).",
                    },
                    "rate": {
                        "type": "string",
                        "description": "Optional speaking speed adjustment, e.g. '+15%' (faster) or '-10%' (slower). Default '+0%'.",
                    },
                    "pitch": {
                        "type": "string",
                        "description": "Optional voice pitch adjustment, e.g. '+5Hz' or '-5Hz'. Default '+0Hz'.",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_video_note",
            "description": (
                "Synthesize spoken text and render an animated 2.5D LivLiv Telegram video note (round video circle, 384x384) "
                "using the chat's chosen character rig (Elio / Lilith) and neural TTS voice with 5-viseme lip-sync, "
                "spring-physics head/hair motion, eye gaze, blinking, and facial expressions. "
                "Use whenever the user asks you to record a video circle ('кружечок', 'кружок', 'video note', 'покажись') or speak on camera."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "The exact text to speak in the video circle (plain natural speech, keep concise — max ~40s / 600 chars).",
                    },
                    "emotion": {
                        "type": "string",
                        "enum": ["neutral", "smile", "shy", "angry", "sad"],
                        "description": "Facial expression for the avatar ('neutral', 'smile', 'shy', 'angry', 'sad'). Pick one that matches the mood of your reply.",
                    },
                    "rate": {
                        "type": "string",
                        "description": "Optional speaking speed adjustment, e.g. '+10%' or '-10%'. Default '+0%'.",
                    },
                    "pitch": {
                        "type": "string",
                        "description": "Optional voice pitch adjustment, e.g. '+5Hz' or '-5Hz'. Default '+0Hz'.",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "identify_music",
            "description": (
                "Shazam music recognition & lookup tool. "
                "Supports TWO modes: "
                "(1) Audio recognition (omit `query`): recognizes a song playing in the tagged/replied video, video note, audio file, or voice message. "
                "(2) Text search (pass `query`): searches Shazam by song title, artist, or lyrics. "
                "Returns song title, artist, album, year, genre, Shazam link, and cover art URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Optional text search query (song title, artist, or lyrics). Omit to Shazam the attached video/audio/voice.",
                    },
                    "start_offset_sec": {
                        "type": "number",
                        "description": "Optional start time in seconds to sample from when recognizing attached video/audio (default 0).",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_subscriptions",
            "description": (
                "Manage this chat's YouTube & TikTok creator feed subscriptions. "
                "Use this whenever a user asks you to subscribe ('подпишись', 'підпишись', 'track channel'), "
                "unsubscribe ('отпишись', 'відпишись'), or list active subscriptions ('подписки', 'підписки'). "
                "When subscribing, pass the YouTube/TikTok profile URL, video URL, or handle (e.g. 'https://www.tiktok.com/@user', 'tt @user', 'yt @channel')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["subscribe", "unsubscribe", "list"],
                        "description": "Action to perform: subscribe, unsubscribe, or list.",
                    },
                    "target": {
                        "type": "string",
                        "description": "Channel URL, video URL, @handle (for subscribe), or subscription ID / channel name (for unsubscribe).",
                    },
                },
                "required": ["action"],
            },
        },
    },
]

DEFAULT_MODEL = "deepseek-ai/deepseek-v4.1-flash-1017"

AVAILABLE_MODELS = [
    "deepseek-ai/deepseek-v4.1-flash-1017",
    "deepseek-ai/deepseek-v4-flash",
    "qwen/qwen3.8-27b",
    "zai-org/glm-5.3-flash",
    "google/gemma-4-12b",
]

REASONING_EFFORT_LEVELS = ["low", "medium", "high"]
CONTEXT_SIZE_OPTIONS = [0, 5, 10, 15, 20]
CONTEXT_MODE_OPTIONS = ["mentions", "all"]


@dataclass
class AIChatConfig:
    chat_id: int
    enabled: bool = True
    model: str = DEFAULT_MODEL
    system_prompt: str | None = None
    reasoning_effort: str = "low"
    context_mode: str = "mentions"  # "mentions" | "all"
    context_size: int = 10  # number of recent messages to inject (0 = disabled)
    tts_voice: str = DEFAULT_TTS_VOICE
    avatar_id: str = DEFAULT_AVATAR_ID


@dataclass(frozen=True)
class AIChatTurn:
    id: int
    chat_id: int
    user_id: int | None
    user_name: str | None
    role: str
    content: str
    has_image: bool
    created_at: float


@dataclass(frozen=True)
class AIChatStats:
    chat_id: int
    request_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def get_next_model(current_model: str) -> str:
    """Cycle to the next available model."""
    try:
        idx = AVAILABLE_MODELS.index(current_model)
        return AVAILABLE_MODELS[(idx + 1) % len(AVAILABLE_MODELS)]
    except ValueError:
        return AVAILABLE_MODELS[0]


def get_next_reasoning_effort(current_effort: str) -> str:
    """Cycle reasoning effort levels: low -> medium -> high -> low."""
    try:
        idx = REASONING_EFFORT_LEVELS.index(current_effort.lower())
        return REASONING_EFFORT_LEVELS[(idx + 1) % len(REASONING_EFFORT_LEVELS)]
    except ValueError:
        return REASONING_EFFORT_LEVELS[0]


def get_next_context_size(current_size: int) -> int:
    """Cycle context size: 0 -> 5 -> 10 -> 15 -> 20 -> 0."""
    try:
        idx = CONTEXT_SIZE_OPTIONS.index(current_size)
        return CONTEXT_SIZE_OPTIONS[(idx + 1) % len(CONTEXT_SIZE_OPTIONS)]
    except ValueError:
        return 10


def get_next_context_mode(current_mode: str) -> str:
    """Toggle context collection mode between 'mentions' and 'all'."""
    return "all" if current_mode.lower() == "mentions" else "mentions"


def format_ai_card(
    chat_title: str,
    chat_id: int,
    cfg: AIChatConfig,
    stats: AIChatStats,
    history_count: int = 0,
    memory_stats: Any = None,
) -> str:
    """Format AI assistant status, model, context memory, and token usage into an HTML message."""
    status_str = "🟢 Enabled" if cfg.enabled else "🔴 Disabled"
    effort_labels = {
        "low": "⚡ Low (Fast, ~15s)",
        "none": "⚡ Low (Fast, ~15s)",
        "medium": "⚖️ Medium (~35s)",
        "high": "🧠 High (Deep CoT, ~90s)",
    }
    effort_display = effort_labels.get(cfg.reasoning_effort, cfg.reasoning_effort)
    mode_labels = {
        "mentions": "🎯 Mentions Only",
        "all": "🌐 All Chat Messages",
    }
    mode_display = mode_labels.get(cfg.context_mode, cfg.context_mode)

    if cfg.context_size > 0:
        memory_str = f"🟢 Active ({history_count}/{cfg.context_size} msgs, {mode_display})"
    else:
        memory_str = "⚪ Disabled (0 msgs)"

    archive_line = ""
    if memory_stats is not None:
        archive_line = (
            f"📚 <b>Archives:</b> <code>{memory_stats.total_memories} memories "
            f"({memory_stats.lore_count} lore, {memory_stats.episodic_count} episodes), "
            f"{memory_stats.dossier_count} dossiers</code>\n"
        )

    return (
        f"🤖 <b>Munito AI Assistant Settings</b>\n"
        f"<b>Chat:</b> <code>{chat_title}</code> (<code>{chat_id}</code>)\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"⚡ <b>Status:</b> {status_str}\n"
        f"🧠 <b>Model:</b> <code>{cfg.model}</code>\n"
        f"💭 <b>Thinking:</b> <code>{effort_display}</code>\n"
        f"💬 <b>Memory:</b> <code>{memory_str}</code>\n"
        f"{archive_line}"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>Token Usage:</b>\n"
        f"  • Total requests: <b>{stats.request_count:,}</b>\n"
        f"  • Prompt tokens: <b>{stats.prompt_tokens:,}</b>\n"
        f"  • Generated tokens: <b>{stats.completion_tokens:,}</b>\n"
        f"  • Total tokens: <b>{stats.total_tokens:,}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Triggered via @bot &lt;prompt&gt;, direct reply to bot, or /memory</i>"
    )


def format_memory_card(
    chat_title: str,
    chat_id: int,
    memory_stats: Any,
    lore_items: list[Any],
    dossiers: list[Any],
) -> str:
    """Format Tavern Archives & Dossiers card for `/memory` command."""
    style_count = getattr(memory_stats, "style_count", 0)
    lines = [
        "📚 <b>Tavern Archives &amp; Hybrid Memory</b>",
        f"<b>Chat:</b> <code>{html.escape(chat_title)}</code> (<code>{chat_id}</code>)",
        "━━━━━━━━━━━━━━━━━━━",
        f"🧠 <b>Total Stored Memories:</b> <b>{memory_stats.total_memories}</b> "
        f"(Lore/Facts: <b>{memory_stats.lore_count}</b> | Episodes: <b>{memory_stats.episodic_count}</b>)",
        f"🗂 <b>Member Dossiers:</b> <b>{memory_stats.dossier_count}</b> | 💬 <b>Style Pearls:</b> <b>{style_count}</b>",
        f"⏳ <b>Episode Buffer:</b> <code>{memory_stats.buffered_turns}/5 turns</code>",
        "━━━━━━━━━━━━━━━━━━━",
    ]

    if lore_items:
        lines.append("📜 <b>Tavern Lore &amp; Facts:</b>")
        for item in lore_items[:6]:
            subj = f"<b>[{html.escape(item.subject)}]</b> " if item.subject else ""
            lines.append(f"  • {subj}{html.escape(item.content)}")
    else:
        lines.append("📜 <b>Tavern Lore:</b> <i>No permanent lore recorded yet.</i>")

    lines.append("")
    if dossiers:
        lines.append("🎭 <b>Tavern Dossiers:</b>")
        for d in dossiers[:5]:
            uname = f" (@{html.escape(d.username)})" if d.username else ""
            traits = "; ".join(html.escape(t) for t in d.traits[-5:])
            lines.append(f"  • <b>{html.escape(d.display_name)}</b>{uname}: {traits}")
    else:
        lines.append("🎭 <b>Tavern Dossiers:</b> <i>No member dossiers recorded yet.</i>")

    lines.extend(
        [
            "━━━━━━━━━━━━━━━━━━━",
            "<b>Commands:</b>",
            "• <code>/memory search &lt;query&gt;</code> — Hybrid vector + BM25 search",
            "• <code>/memory remember &lt;fact&gt;</code> — Add lore to the tavern ledger",
            "• <code>/memory dossier</code> — View member dossiers",
            "• <code>/memory dedup</code> — Clean duplicates &amp; merge profiles",
            "• <code>/memory forget &lt;query&gt;</code> — Remove fact or dossier trait",
            "• <code>/memory clear</code> — Wipe long-term archives (Admin)",
        ]
    )
    return "\n".join(lines)


def build_ai_keyboard(
    chat_id: int, cfg: AIChatConfig, confirm_reset: bool = False
) -> InlineKeyboardMarkup:
    """Construct inline keyboard for AI configuration."""
    toggle_text = "🔴 Disable" if cfg.enabled else "🟢 Enable"
    model_short = cfg.model.split("/")[-1]
    mode_short = "🎯 Mentions" if cfg.context_mode == "mentions" else "🌐 All Chat"
    ctx_text = f"💬 Context: {cfg.context_size} msgs" if cfg.context_size > 0 else "💬 Context: Off"

    rows = [
        [
            InlineKeyboardButton(
                text=f"Status: {toggle_text}",
                callback_data=f"ai:toggle:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text=f"🧠 Model: {model_short}",
                callback_data=f"ai:model:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text=f"💭 Thinking: {cfg.reasoning_effort.title()}",
                callback_data=f"ai:effort:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text=ctx_text,
                callback_data=f"ai:ctx_size:{chat_id}",
            ),
            InlineKeyboardButton(
                text=f"Mode: {mode_short}",
                callback_data=f"ai:ctx_mode:{chat_id}",
            ),
        ],
        [
            InlineKeyboardButton(
                text="🧠 Forget Context",
                callback_data=f"ai:clear_mem:{chat_id}",
            )
        ],
    ]

    if confirm_reset:
        rows.append(
            [
                InlineKeyboardButton(
                    text="⚠️ Confirm Reset Stats",
                    callback_data=f"ai:reset_confirm:{chat_id}",
                ),
                InlineKeyboardButton(
                    text="❌ Cancel",
                    callback_data=f"ai:refresh:{chat_id}",
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🧹 Reset Token Stats",
                    callback_data=f"ai:reset_prompt:{chat_id}",
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text="🔄 Refresh",
                callback_data=f"ai:refresh:{chat_id}",
            )
        ]
    )

    return InlineKeyboardMarkup(inline_keyboard=rows)


def split_telegram_message(text: str, max_chars: int = 4000) -> list[str]:
    """
    Split a long response into chunks suitable for Telegram message limits (4096 chars).
    Prefers splitting by double newlines, single newlines, or spaces.
    """
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    current = text

    while len(current) > max_chars:
        split_at = current.rfind("\n\n", 0, max_chars)
        if split_at == -1 or split_at < max_chars // 2:
            split_at = current.rfind("\n", 0, max_chars)
        if split_at == -1 or split_at < max_chars // 2:
            split_at = current.rfind(" ", 0, max_chars)
        if split_at == -1:
            split_at = max_chars

        chunks.append(current[:split_at].strip())
        current = current[split_at:].strip()

    if current:
        chunks.append(current)

    return chunks


def markdown_to_telegram_html(text: str) -> str:
    """
    Convert Markdown text from LLM completions into valid Telegram HTML format.
    Safely escapes raw HTML characters outside of tags, formats code blocks,
    inline code, bold, italic, strikethrough, links (including URLs with balanced parentheses),
    and bullet points.
    """
    if not text:
        return ""

    placeholders: list[str] = []

    def save_placeholder(content: str) -> str:
        idx = len(placeholders)
        placeholders.append(content)
        return f"\x00CODE{idx}\x00"

    # 1. Protect code blocks: ```lang\ncode\n```
    def replace_code_block(match: re.Match[str]) -> str:
        lang = match.group(1) or ""
        code = match.group(2)
        code_escaped = html.escape(code, quote=False)
        if lang:
            tag = f'<pre><code class="language-{html.escape(lang.strip(), quote=True)}">{code_escaped}</code></pre>'
        else:
            tag = f"<pre><code>{code_escaped}</code></pre>"
        return save_placeholder(tag)

    result = re.sub(r"```([a-zA-Z0-9_\-\+]*)\n?([\s\S]*?)```", replace_code_block, text)

    # 2. Protect inline code: `code`
    def replace_inline_code(match: re.Match[str]) -> str:
        code = match.group(1)
        return save_placeholder(f"<code>{html.escape(code, quote=False)}</code>")

    result = re.sub(r"`([^`\n]+)`", replace_inline_code, result)

    # 3. Escape HTML characters in remaining text (&, <, >)
    result = html.escape(result, quote=False)

    # 4. Headers: # Title -> <b>Title</b>
    result = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", result)

    # 5. Bold: **text** or __text__
    result = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", result)
    result = re.sub(r"__(.+?)__", r"<b>\1</b>", result)

    # 6. Italic: *text* or _text_
    result = re.sub(r"(?<!\w)\*([^\*\n]+?)\*(?!\w)", r"<i>\1</i>", result)
    result = re.sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"<i>\1</i>", result)

    # 7. Strikethrough: ~~text~~
    result = re.sub(r"~~(.+?)~~", r"<s>\1</s>", result)

    # 8. Links: [label](url) supporting balanced parentheses inside URLs (e.g. Wikipedia)
    def replace_link(match: re.Match[str]) -> str:
        label = match.group(1)
        url = match.group(2)
        return f'<a href="{url}">{label}</a>'

    result = re.sub(
        r"\[([^\]]+)\]\((https?://(?:[^\s\(\)]|\([^\s\(\)]*\))+)\)",
        replace_link,
        result,
    )

    # 9. List bullets: convert leading "- " or "* " to clean Unicode bullet "• "
    result = re.sub(r"(?m)^[\*\-]\s+", "• ", result)

    # 10. Restore code blocks and inline code
    for idx, content in enumerate(placeholders):
        result = result.replace(f"\x00CODE{idx}\x00", content)

    return result
