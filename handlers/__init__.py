from __future__ import annotations

from aiogram import Router

from handlers.ai import ai_router
from handlers.ai_memory import memory_router
from handlers.ai_prompt import prompt_router
from handlers.ai_voice import voice_router
from handlers.base import base_router
from handlers.chatter import chatter_router
from handlers.cookies import cookies_router
from handlers.dice import dice_router
from handlers.downloader import downloader_router
from handlers.downloader_extras import downloader_extras_router
from handlers.games import games_router
from handlers.logs import logs_router
from handlers.quote import quote_router
from handlers.shazam import shazam_router
from handlers.stt import stt_router
from handlers.subscriptions import subscriptions_router

# Order matters for message interceptors:
# 1. Base commands (/start, /help, /ping)
# 2. Medieval quote generator (/q, /quote, /цитата)
# 3. Dice roller (/roll, inline query, natural language rolls)
# 4. Tavern Games Hub & Poker (/games, /poker, /poker_reset)
# 5. Chatter admin commands & callbacks (/chatter)
# 6. Downloader extras, subscriptions (/sub), cookies (/cookies), and core URL downloader
# 7. Dedicated AI/Media sub-command routers (/memory, /prompt, /voice, /avatar, /circle,
#    /logs, /shazam, /stt) — MUST precede ai_router's fallback listener
# 8. AI commands & AI/Chatter fallback listener (handles @bot mentions and Markov learning)
router = Router(name="main_router")
main_router = router
router.include_routers(
    base_router,
    quote_router,
    dice_router,
    games_router,
    chatter_router,
    subscriptions_router,
    cookies_router,
    downloader_extras_router,
    downloader_router,
    memory_router,
    prompt_router,
    voice_router,
    logs_router,
    shazam_router,
    stt_router,
    ai_router,
)

__all__ = [
    "ai_router",
    "base_router",
    "chatter_router",
    "cookies_router",
    "dice_router",
    "downloader_extras_router",
    "downloader_router",
    "games_router",
    "logs_router",
    "main_router",
    "memory_router",
    "prompt_router",
    "quote_router",
    "router",
    "shazam_router",
    "stt_router",
    "subscriptions_router",
    "voice_router",
]
