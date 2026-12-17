"""OpenAI-compatible JSON tool schemas for Munito AI Assistant."""

from __future__ import annotations

from typing import Any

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

__all__ = ["AI_TOOLS"]
