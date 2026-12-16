from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

# Ensure 'bot' points to this module in sys.modules even when executed directly as __main__
if __name__ == "__main__":
    sys.modules["bot"] = sys.modules[__name__]

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

from config import load_config
from downloader import (
    MediaDownloaderCore,
    PlatformServiceRegistry,
)
from middlewares import WhitelistMiddleware
from services.cache import MediaCache
from services.chat_logger import ChatLoggerService
from services.chatter import ChatterService
from services.dl_extras import DownloaderExtrasService
from services.games import GamesWebServer
from services.munito import MunitoAIService
from services.worker import MediaWorkerLimiter

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Suppress verbose event logs for every handled/unhandled update
logging.getLogger("aiogram.event").setLevel(logging.WARNING)

# Load configuration
config = load_config()

# Initialize core services
downloader_core = MediaDownloaderCore(download_dir="./downloads")
platform_registry = PlatformServiceRegistry(downloader_core)
media_cache = MediaCache()
dl_extras = DownloaderExtrasService()
chatter_service = ChatterService()
chat_logger = ChatLoggerService(
    tracked_chat_ids=config.log_chat_ids,
    alert_chat_id=config.alert_chat_id,
    max_total_mb=config.chat_log_max_mb,
)
munito_service = MunitoAIService(
    api_key=config.munito_api_key,
    model=config.munito_model,
    base_url=config.munito_base_url,
    system_prompt=config.munito_system_prompt,
    searxng_url=config.searxng_url,
    python_sandbox_url=config.python_sandbox_url,
    mem0_enabled=config.mem0_enabled,
    mem0_qdrant_path=config.mem0_qdrant_path,
    chat_logger=chat_logger,
)
worker_limiter = MediaWorkerLimiter(
    max_concurrent_downloads=config.max_concurrent_downloads,
    max_concurrent_transcodes=config.max_concurrent_transcodes,
)
games_web_server = GamesWebServer(
    bot_token=config.bot_token,
    host="0.0.0.0",
    port=config.webapp_port,
    allowed_chat_ids=config.allowed_chat_ids,
)


async def _get_cached_bot_user(bot: Bot) -> Any:
    """Fetch and cache bot user information on the Bot instance."""
    inst_dict = getattr(bot, "__dict__", None)
    if isinstance(inst_dict, dict) and "_cached_user" in inst_dict:
        return inst_dict["_cached_user"]

    try:
        user = await bot.get_me()
        if isinstance(inst_dict, dict):
            inst_dict["_cached_user"] = user
        return user
    except Exception as e:
        logger.debug("Could not fetch bot user: %s", e)
        return None


# Import domain handlers and filters after core services are instantiated
from filters.admin import is_chat_admin as _is_user_chatter_admin  # noqa: E402
from handlers import (  # noqa: E402
    ai_router,
    base_router,
    chatter_router,
    dice_router,
    downloader_router,
    main_router,
)
from handlers.ai import (  # noqa: E402
    _extract_bot_tag_prompt,
    _handle_ai_mention,
    ai_callback_handler,
    ai_command_handler,
    chatter_message_listener,
    memory_command_handler,
    prompt_command_handler,
)
from handlers.base import (  # noqa: E402
    HELP_MANUAL_HTML,
    cmd_start,
    help_command_handler,
    ping_handler,
)
from handlers.chatter import (  # noqa: E402
    COOLDOWN_STEPS,
    REACT_CHANCE_STEPS,
    REPLY_CHANCE_STEPS,
    _next_step,
    build_chatter_keyboard,
    chatter_callback_handler,
    chatter_command_handler,
    format_chatter_card,
)
from handlers.dice import (  # noqa: E402
    dmroll_command_handler,
    inline_dice_handler,
    natural_dice_handler,
    roll_command_handler,
    secret_roll_callback_handler,
)
from handlers.downloader import (  # noqa: E402
    format_duration,
    media_url_handler,
    send_cached_media,
    send_downloaded_media,
    youtube_callback_handler,
)
from utils.telegram_media import download_telegram_photo as _download_telegram_photo  # noqa: E402

# Initialize Dispatcher and register middlewares
dp = Dispatcher()

dp.message.outer_middleware(
    WhitelistMiddleware(
        allowed_chat_ids=config.allowed_chat_ids,
        admin_user_ids=config.admin_user_ids,
    )
)
dp.callback_query.outer_middleware(
    WhitelistMiddleware(
        allowed_chat_ids=config.allowed_chat_ids,
        admin_user_ids=config.admin_user_ids,
    )
)

# Register main router containing all domain handlers
dp.include_router(main_router)


async def main() -> None:
    if config.local_bot_api_url:
        logger.info(
            "Configuring local Telegram Bot API server at %s (2GB payload mode enabled)",
            config.local_bot_api_url,
        )
        api_server = TelegramAPIServer.from_base(config.local_bot_api_url, is_local=False)
        session = AiohttpSession(api=api_server, timeout=1800.0)
        bot = Bot(token=config.bot_token, session=session)
    else:
        logger.info("Using standard Telegram Cloud API (50MB payload limit)")
        session = AiohttpSession(timeout=300.0)
        bot = Bot(token=config.bot_token, session=session)

    logger.info("Bot successfully started. Press Ctrl+C to stop.")
    await games_web_server.start()
    from utils.maintenance import maintenance_loop

    maintenance_task = asyncio.create_task(
        maintenance_loop(media_cache, bot_instance=bot, dl_extras=dl_extras)
    )
    try:
        await dp.start_polling(bot)
    finally:
        maintenance_task.cancel()
        try:
            await maintenance_task
        except asyncio.CancelledError:
            pass
        await munito_service.aclose()
        await games_web_server.stop()
        chat_logger.close()


if __name__ == "__main__":
    asyncio.run(main())

__all__ = [
    "COOLDOWN_STEPS",
    "HELP_MANUAL_HTML",
    "REACT_CHANCE_STEPS",
    "REPLY_CHANCE_STEPS",
    "_download_telegram_photo",
    "_extract_bot_tag_prompt",
    "_get_cached_bot_user",
    "_handle_ai_mention",
    "_is_user_chatter_admin",
    "_next_step",
    "ai_callback_handler",
    "ai_command_handler",
    "ai_router",
    "base_router",
    "build_chatter_keyboard",
    "chatter_callback_handler",
    "chatter_command_handler",
    "chatter_message_listener",
    "chatter_router",
    "chatter_service",
    "cmd_start",
    "config",
    "dice_router",
    "dmroll_command_handler",
    "downloader_core",
    "downloader_router",
    "dp",
    "format_chatter_card",
    "format_duration",
    "help_command_handler",
    "inline_dice_handler",
    "main",
    "media_cache",
    "media_url_handler",
    "memory_command_handler",
    "munito_service",
    "natural_dice_handler",
    "ping_handler",
    "platform_registry",
    "prompt_command_handler",
    "roll_command_handler",
    "secret_roll_callback_handler",
    "send_cached_media",
    "send_downloaded_media",
    "worker_limiter",
    "youtube_callback_handler",
]
