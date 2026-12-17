"""
Generic yt-dlp video platform adapter and backwards-compatible re-exports
for thematic platform modules (`social`, `reddit`, `music`, `video_hosts`).
"""

from __future__ import annotations

from typing import Any

from downloader.platforms.base import (
    BROWSER_USER_AGENT as _BROWSER_USER_AGENT,
)
from downloader.platforms.base import (
    REDDIT_USER_AGENT as _REDDIT_USER_AGENT,
)
from downloader.platforms.base import (
    BasePlatformService,
)
from downloader.platforms.base import (
    build_downloaded_media as _build_downloaded_media,
)
from downloader.platforms.base import (
    curl_fetch_sync as _curl_fetch_sync,
)
from downloader.platforms.base import (
    guess_extension as _guess_extension,
)
from downloader.platforms.music import AudioPlatformService
from downloader.platforms.reddit import RedditService
from downloader.platforms.social import (
    BlueskyService,
    FacebookService,
    ThreadsService,
    TwitterService,
)
from downloader.platforms.video_hosts import ImgurService, VimeoService
from filters.patterns import MEDIA_PATTERNS, Platform


class GenericVideoPlatformService(BasePlatformService):
    """yt-dlp adapter for standard video/social platforms."""

    def __init__(self, core: Any, platform: Platform) -> None:
        super().__init__(core)
        self._platform = platform

    @property
    def platform_name(self) -> str:
        return self._platform.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(self._platform)
        return bool(pattern and pattern.search(url))

    def get_ytdl_options(self) -> dict[str, Any]:
        return {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best",
            "merge_output_format": "mp4",
            "noplaylist": True,
        }


__all__ = [
    "AudioPlatformService",
    "BlueskyService",
    "FacebookService",
    "GenericVideoPlatformService",
    "ImgurService",
    "RedditService",
    "ThreadsService",
    "TwitterService",
    "VimeoService",
    "_BROWSER_USER_AGENT",
    "_REDDIT_USER_AGENT",
    "_build_downloaded_media",
    "_curl_fetch_sync",
    "_guess_extension",
]
