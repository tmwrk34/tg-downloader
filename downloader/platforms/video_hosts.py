"""Platform adapters for video & image hosting platforms (Imgur, Vimeo)."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import aiohttp

from downloader.models import DownloadedMedia
from downloader.platforms.base import (
    BROWSER_USER_AGENT,
    BasePlatformService,
    build_downloaded_media,
    guess_extension,
)
from filters.patterns import MEDIA_PATTERNS, Platform

logger = logging.getLogger(__name__)

_IMGUR_DIRECT_IMAGE_RE = re.compile(
    r"https?://i\.imgur\.com/([a-zA-Z0-9]+)\.(jpg|jpeg|png|webp|gif)(?:\?.*)?$",
    re.IGNORECASE,
)
_VIMEO_ID_RE = re.compile(r"vimeo\.com/(?:video/)?(\d+)(?:/([a-zA-Z0-9]+))?", re.IGNORECASE)


class ImgurService(BasePlatformService):
    """
    Platform adapter for Imgur:
    - Downloads direct static `i.imgur.com/*.{jpg,png,webp,gif}` images directly.
    - Uses yt-dlp for videos (`.mp4`, `.gifv`) and galleries, with HTML `og:image` fallback.
    """

    @property
    def platform_name(self) -> str:
        return Platform.IMGUR.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.IMGUR)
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
        extra_opts: dict[str, Any] | None = None,
    ) -> DownloadedMedia:
        direct_match = _IMGUR_DIRECT_IMAGE_RE.match(url.strip())
        if direct_match:
            direct = await self._download_direct_image(url, f".{direct_match.group(2).lower()}")
            if direct is not None:
                return direct

        try:
            return await super().download(url, extra_opts=extra_opts)
        except Exception as yt_exc:
            logger.info("Imgur yt-dlp failed (%s), trying og:image fallback", yt_exc)
            fallback = await self._download_imgur_og(url)
            if fallback is not None:
                return fallback
            raise yt_exc

    async def _download_direct_image(self, url: str, ext: str) -> DownloadedMedia | None:
        headers = {"User-Agent": BROWSER_USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=20)
        temp_dir: Path | None = None
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None
                    payload = await resp.read()
                    if not payload:
                        return None
            temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
            temp_dir.mkdir(parents=True, exist_ok=True)
            out_path = temp_dir / f"imgur_media{ext}"
            await asyncio.to_thread(out_path.write_bytes, payload)
            return build_downloaded_media(
                items=[("photo", out_path)],
                temp_dir=temp_dir,
                title="Imgur",
                source_url=url,
            )
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            logger.debug("Imgur direct download failed for %s: %s", url, exc)
            return None

    async def _download_imgur_og(self, url: str) -> DownloadedMedia | None:
        headers = {"User-Agent": BROWSER_USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.get(url, allow_redirects=True) as resp:
                    if resp.status != 200:
                        return None
                    body = await resp.text(errors="replace")
            og_img = re.search(
                r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                body,
                re.I,
            )
            if not og_img:
                return None
            img_url = html.unescape(og_img.group(1))
            return await self._download_direct_image(img_url, guess_extension(img_url, ".jpg"))
        except Exception as exc:
            logger.debug("Imgur og fallback failed for %s: %s", url, exc)
            return None


class VimeoService(BasePlatformService):
    """
    Platform adapter for Vimeo:
    - Tries yt-dlp on the canonical URL first.
    - Falls back to `https://player.vimeo.com/video/<id>` with `Referer: https://vimeo.com/`
      when Vimeo's web client demands authentication on unauthenticated server IPs.
    """

    @property
    def platform_name(self) -> str:
        return Platform.VIMEO.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.VIMEO)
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
        extra_opts: dict[str, Any] | None = None,
    ) -> DownloadedMedia:
        try:
            return await super().download(url, extra_opts=extra_opts)
        except Exception as yt_exc:
            match = _VIMEO_ID_RE.search(url)
            if not match or "player.vimeo.com" in url.lower():
                raise
            vid_id, unlisted_hash = match.group(1), match.group(2)
            player_url = f"https://player.vimeo.com/video/{vid_id}"
            if unlisted_hash:
                player_url = f"{player_url}?h={unlisted_hash}"
            logger.info(
                "Vimeo web client failed (%s), retrying via embed player %s", yt_exc, player_url
            )
            merged_opts = dict(extra_opts or {})
            headers = dict(merged_opts.get("http_headers") or {})
            headers.setdefault("Referer", "https://vimeo.com/")
            merged_opts["http_headers"] = headers
            return await super().download(player_url, extra_opts=merged_opts)


__all__ = ["ImgurService", "VimeoService"]
