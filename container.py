"""
Application Dependency Injection Container (`AppContainer`).

Constructs and holds all core bot services so routers and middlewares can receive
explicit typed dependencies via `dp.workflow_data["ctx"]` instead of scattering
service initialization inside `bot.py`.
"""

from __future__ import annotations

from dataclasses import dataclass

from config import AppConfig
from downloader import MediaDownloaderCore, PlatformServiceRegistry
from services.chat_logger import ChatLoggerService
from services.chatter import ChatterService
from services.games import GamesWebServer
from services.media.cache import MediaCache
from services.media.dl_extras import DownloaderExtrasService
from services.media.worker import MediaWorkerLimiter
from services.munito import MunitoAIService


@dataclass(slots=True)
class AppContainer:
    """Typed registry of initialized application services."""

    config: AppConfig
    downloader_core: MediaDownloaderCore
    platform_registry: PlatformServiceRegistry
    media_cache: MediaCache
    dl_extras: DownloaderExtrasService
    chatter_service: ChatterService
    chat_logger: ChatLoggerService
    munito_service: MunitoAIService
    worker_limiter: MediaWorkerLimiter
    games_web_server: GamesWebServer

    async def aclose(self) -> None:
        """Gracefully close async/SQLite resources owned by the container."""
        await self.munito_service.aclose()
        await self.games_web_server.stop()
        self.chat_logger.close()


def build_container(config: AppConfig) -> AppContainer:
    """Instantiate and wire all core application services from `AppConfig`."""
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
    return AppContainer(
        config=config,
        downloader_core=downloader_core,
        platform_registry=platform_registry,
        media_cache=media_cache,
        dl_extras=dl_extras,
        chatter_service=chatter_service,
        chat_logger=chat_logger,
        munito_service=munito_service,
        worker_limiter=worker_limiter,
        games_web_server=games_web_server,
    )


__all__ = ["AppContainer", "build_container"]
