"""Platform adapter for audio services (SoundCloud, Bandcamp -> MP3 with embedded cover art)."""

from __future__ import annotations

from typing import Any

from downloader.platforms.base import BasePlatformService
from filters.patterns import MEDIA_PATTERNS, Platform


class AudioPlatformService(BasePlatformService):
    """yt-dlp adapter for SoundCloud & Bandcamp -> MP3 with embedded cover art."""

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
            "format": "bestaudio/best",
            "noplaylist": True,
            "writethumbnail": True,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                },
                {
                    "key": "FFmpegThumbnailsConvertor",
                    "format": "jpg",
                },
                {
                    "key": "FFmpegMetadata",
                    "add_metadata": True,
                },
                {
                    "key": "EmbedThumbnail",
                    "already_have_thumbnail": True,
                },
            ],
        }


__all__ = ["AudioPlatformService"]
