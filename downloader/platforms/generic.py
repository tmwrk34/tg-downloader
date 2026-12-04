"""
Platform adapters for extended video, gallery, and audio platforms:
- Video/social: X/Twitter, Threads, Bluesky, Twitch clips, Streamable, Imgur, Coub, Vimeo, Facebook Reels
- Reddit: v.redd.it videos via yt-dlp + native Reddit image/gallery JSON extraction fallback
- Audio: SoundCloud, Bandcamp -> MP3 with embedded cover art & metadata
"""

from __future__ import annotations

import asyncio
import html
import logging
import uuid
from pathlib import Path
from typing import Any

import aiohttp

from downloader.models import DownloadedMedia
from downloader.platforms.base import BasePlatformService
from filters.patterns import MEDIA_PATTERNS, Platform

logger = logging.getLogger(__name__)

_REDDIT_USER_AGENT = "tg-downloader/1.0 (self-hosted telegram bot)"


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


class RedditService(BasePlatformService):
    """
    Platform adapter for Reddit:
    - Tries yt-dlp first (handles `v.redd.it` videos + audio muxing cleanly).
    - Falls back to Reddit's `.json` post endpoint for multi-image galleries and single images.
    """

    @property
    def platform_name(self) -> str:
        return "reddit"

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.REDDIT)
        return bool(pattern and pattern.search(url))

    def get_ytdl_options(self) -> dict[str, Any]:
        return {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best",
            "merge_output_format": "mp4",
            "noplaylist": True,
        }

    async def download(
        self,
        url: str,
        extra_options: dict[str, Any] | None = None,
    ) -> DownloadedMedia:
        try:
            return await super().download(url, extra_options=extra_options)
        except Exception as yt_exc:
            logger.info("Reddit yt-dlp failed (%s), trying JSON gallery/image fallback", yt_exc)
            gallery = await self._download_reddit_gallery(url)
            if gallery is not None:
                return gallery
            raise yt_exc

    async def _download_reddit_gallery(self, url: str) -> DownloadedMedia | None:
        headers = {"User-Agent": _REDDIT_USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                # Resolve short links like reddit.com/r/.../s/... or redd.it/...
                async with session.get(url, allow_redirects=True) as resp:
                    resolved = str(resp.url).split("?", 1)[0].rstrip("/")

                json_url = resolved if resolved.endswith(".json") else f"{resolved}.json"
                async with session.get(json_url) as resp:
                    if resp.status != 200:
                        return None
                    payload = await resp.json()

                if not isinstance(payload, list) or not payload:
                    return None
                children = payload[0].get("data", {}).get("children", [])
                if not children:
                    return None
                post = children[0].get("data", {})
                title = str(post.get("title") or "Reddit Post")
                author = str(post.get("author") or "")

                image_urls: list[str] = []
                # 1. Multi-image gallery
                gallery_data = post.get("gallery_data") or {}
                media_meta = post.get("media_metadata") or {}
                for item in gallery_data.get("items") or []:
                    mid = item.get("media_id")
                    meta = media_meta.get(mid) or {}
                    src = (meta.get("s") or {}).get("u") or (meta.get("s") or {}).get("gif")
                    if src:
                        image_urls.append(html.unescape(src))

                # 2. Single direct image post
                if not image_urls:
                    direct = str(post.get("url_overridden_by_dest") or post.get("url") or "")
                    if direct.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                        image_urls.append(html.unescape(direct))

                if not image_urls:
                    return None

                download_dir = Path(self.core.download_dir)
                download_dir.mkdir(parents=True, exist_ok=True)
                saved_paths: list[Path] = []
                for idx, img_url in enumerate(image_urls[:10]):
                    ext = ".jpg"
                    for candidate in (".png", ".webp", ".gif", ".jpeg", ".jpg"):
                        if candidate in img_url.lower():
                            ext = candidate
                            break
                    out_path = download_dir / f"reddit_{uuid.uuid4().hex[:8]}_{idx}{ext}"
                    async with session.get(img_url) as img_resp:
                        if img_resp.status == 200:
                            data = await img_resp.read()
                            if data:
                                await asyncio.to_thread(out_path.write_bytes, data)
                                saved_paths.append(out_path)

                if not saved_paths:
                    return None

                return DownloadedMedia(
                    filepath=saved_paths[0],
                    media_type="image" if len(saved_paths) == 1 else "album",
                    title=title,
                    uploader=author or None,
                    extra_files=saved_paths[1:],
                    source_url=url,
                )
        except Exception as exc:
            logger.debug("Reddit JSON fallback failed: %s", exc)
            return None
