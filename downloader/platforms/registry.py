from collections.abc import Iterable

from downloader.core import MediaDownloaderCore
from downloader.platforms.base import BasePlatformService
from downloader.platforms.generic import GenericVideoPlatformService
from downloader.platforms.instagram import InstagramService
from downloader.platforms.music import AudioPlatformService
from downloader.platforms.pinterest import PinterestService
from downloader.platforms.reddit import RedditService
from downloader.platforms.social import (
    BlueskyService,
    FacebookService,
    ThreadsService,
    TwitterService,
)
from downloader.platforms.tiktok import TikTokService
from downloader.platforms.video_hosts import ImgurService, VimeoService
from downloader.platforms.youtube import YouTubeService
from filters.patterns import Platform


class PlatformServiceRegistry:
    """Registry maintaining available platform service adapters."""

    def __init__(
        self,
        core: MediaDownloaderCore,
        services: Iterable[BasePlatformService] | None = None,
    ) -> None:
        self.core = core
        self._services: dict[str, BasePlatformService] = {}

        if services:
            for s in services:
                self.register(s)
        else:
            self.register_defaults()

    def register(self, service: BasePlatformService) -> None:
        """Register a new platform adapter."""
        self._services[service.platform_name.lower()] = service

    def get_service_by_name(self, name: str) -> BasePlatformService | None:
        """Retrieve an adapter by its platform name (case-insensitive)."""
        return self._services.get(name.lower())

    def get_service_for_url(self, url: str) -> BasePlatformService | None:
        """Find the matching platform adapter for a given URL."""
        for service in self._services.values():
            if service.is_supported(url):
                return service
        return None

    def register_defaults(self) -> None:
        """Register default platform adapters."""
        self.register(TikTokService(self.core))
        self.register(InstagramService(self.core))
        self.register(YouTubeService(self.core))
        self.register(PinterestService(self.core))
        self.register(RedditService(self.core))
        self.register(TwitterService(self.core))
        self.register(ThreadsService(self.core))
        self.register(BlueskyService(self.core))
        self.register(ImgurService(self.core))
        self.register(FacebookService(self.core))
        self.register(VimeoService(self.core))
        for video_platform in (
            Platform.TWITCH,
            Platform.STREAMABLE,
            Platform.COUB,
        ):
            self.register(GenericVideoPlatformService(self.core, video_platform))
        for audio_platform in (Platform.SOUNDCLOUD, Platform.BANDCAMP):
            self.register(AudioPlatformService(self.core, audio_platform))

    def all_services(self) -> list[BasePlatformService]:
        """List all registered service adapters."""
        return list(self._services.values())
