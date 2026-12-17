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
from container import AppContainer, build_container
from middlewares import WhitelistMiddleware

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Suppress verbose event logs for every handled/unhandled update
logging.getLogger("aiogram.event").setLevel(logging.WARNING)

# Load configuration and initialize dependency container
config = load_config()
container: AppContainer = build_container(config)

# Module-level service bindings preserved for backwards-compatible bot_proxy access & test mocks
downloader_core = container.downloader_core
platform_registry = container.platform_registry
media_cache = container.media_cache
dl_extras = container.dl_extras
chatter_service = container.chatter_service
chat_logger = container.chat_logger
munito_service = container.munito_service
worker_limiter = container.worker_limiter
games_web_server = container.games_web_server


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


# Import domain routers and test-referenced handlers after container initialization
from handlers import main_router  # noqa: E402
from handlers.ai import (  # noqa: E402
    _extract_bot_tag_prompt,
    _handle_ai_mention,
    ai_callback_handler,
    ai_command_handler,
    chatter_message_listener,
)
from handlers.base import HELP_MANUAL_HTML, help_command_handler  # noqa: E402
from handlers.chatter import chatter_callback_handler, chatter_command_handler  # noqa: E402
from handlers.dice import inline_dice_handler  # noqa: E402
from handlers.downloader import (  # noqa: E402
    media_url_handler,
    send_cached_media,
    send_downloaded_media,
    youtube_callback_handler,
)
from utils.telegram_media import download_telegram_photo as _download_telegram_photo  # noqa: E402

# Initialize Dispatcher, inject DI container into workflow_data, and register middlewares
dp = Dispatcher()
dp.workflow_data["ctx"] = container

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
    await container.games_web_server.start()
    from utils.maintenance import maintenance_loop

    maintenance_task = asyncio.create_task(
        maintenance_loop(
            container.media_cache,
            bot_instance=bot,
            dl_extras=container.dl_extras,
            platform_registry=container.platform_registry,
            worker_limiter=container.worker_limiter,
            max_payload_bytes=config.max_payload_bytes,
        )
    )
    try:
        await dp.start_polling(bot)
    finally:
        maintenance_task.cancel()
        try:
            await maintenance_task
        except asyncio.CancelledError:
            pass
        await container.aclose()


if __name__ == "__main__":
    asyncio.run(main())

__all__ = [
    "HELP_MANUAL_HTML",
    "_download_telegram_photo",
    "_extract_bot_tag_prompt",
    "_get_cached_bot_user",
    "_handle_ai_mention",
    "ai_callback_handler",
    "ai_command_handler",
    "chat_logger",
    "chatter_callback_handler",
    "chatter_command_handler",
    "chatter_message_listener",
    "chatter_service",
    "config",
    "container",
    "dl_extras",
    "downloader_core",
    "dp",
    "games_web_server",
    "help_command_handler",
    "inline_dice_handler",
    "main",
    "main_router",
    "media_cache",
    "media_url_handler",
    "munito_service",
    "platform_registry",
    "send_cached_media",
    "send_downloaded_media",
    "worker_limiter",
    "youtube_callback_handler",
]
