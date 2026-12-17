"""
Platform adapter for Reddit (`v.redd.it`, galleries, images, crossposts, and rxddit fallback).
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import aiohttp

from downloader.models import DownloadedMedia
from downloader.platforms.base import (
    REDDIT_USER_AGENT,
    BasePlatformService,
    build_downloaded_media,
    curl_fetch_sync,
    guess_extension,
)
from filters.patterns import MEDIA_PATTERNS, Platform

logger = logging.getLogger(__name__)

_REDDIT_POST_ID_RE = re.compile(r"/comments/([a-zA-Z0-9]+)", re.IGNORECASE)


class RedditService(BasePlatformService):
    """
    Platform adapter for Reddit:
    - Resolves share shortlinks (`/r/.../s/...`, `redd.it/...`) before calling yt-dlp.
    - Tries yt-dlp first (handles `v.redd.it` videos + audio muxing cleanly).
    - Falls back to Reddit's `.json` post endpoint for multi-image galleries, single images,
      GIFs, crossposts, and direct `v.redd.it` fallback videos.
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

    async def _resolve_reddit_url(self, url: str) -> str:
        if "/s/" not in url and "redd.it/" not in url.lower():
            return url
        headers = {"User-Agent": REDDIT_USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.get(url, allow_redirects=True) as resp:
                    resolved = str(resp.url).split("?", 1)[0].rstrip("/")
                    if resolved:
                        return resolved
        except Exception as exc:
            logger.debug("Reddit shortlink resolve failed for %s: %s", url, exc)
        return url

    async def download(
        self,
        url: str,
        extra_opts: dict[str, Any] | None = None,
    ) -> DownloadedMedia:
        resolved_url = await self._resolve_reddit_url(url)
        try:
            return await super().download(resolved_url, extra_opts=extra_opts)
        except Exception as yt_exc:
            logger.info("Reddit yt-dlp failed (%s), trying JSON gallery/image fallback", yt_exc)
            gallery = await self._download_reddit_json(resolved_url, original_url=url)
            if gallery is not None:
                return gallery
            raise yt_exc

    async def _fetch_reddit_json_payload(
        self,
        session: aiohttp.ClientSession,
        resolved_url: str,
    ) -> Any:
        base = resolved_url.split("?", 1)[0].rstrip("/")
        json_candidates = [base if base.endswith(".json") else f"{base}.json"]
        if "www.reddit.com" in json_candidates[0]:
            json_candidates.insert(
                0, json_candidates[0].replace("www.reddit.com", "old.reddit.com", 1)
            )
        post_id_m = _REDDIT_POST_ID_RE.search(base)
        if post_id_m:
            json_candidates.append(f"https://api.reddit.com/api/info/?id=t3_{post_id_m.group(1)}")

        for json_url in json_candidates:
            try:
                async with session.get(json_url) as resp:
                    if resp.status == 200:
                        return await resp.json(content_type=None)
            except Exception:
                continue

        import json as _json

        for json_url in json_candidates:
            try:
                status, raw, _ = await asyncio.to_thread(
                    curl_fetch_sync, json_url, accept="application/json"
                )
                if status == 200 and raw:
                    return _json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:
                continue
        return None

    async def _download_via_rxddit(
        self,
        session: aiohttp.ClientSession,
        resolved_url: str,
        *,
        original_url: str,
    ) -> DownloadedMedia | None:
        """Fallback to rxddit.com proxy when Reddit blocks direct API access on server IPs."""
        rx_url = re.sub(
            r"https?://(?:(?:www|old|new|m)\.)?reddit\.com",
            "https://www.rxddit.com",
            resolved_url,
            flags=re.I,
        )
        if rx_url == resolved_url:
            return None
        temp_dir: Path | None = None
        try:
            body: str | None = None
            async with session.get(
                rx_url,
                headers={"User-Agent": "TelegramBot (like TwitterBot)"},
                allow_redirects=True,
            ) as resp:
                if resp.status == 200:
                    body = await resp.text(errors="replace")
            if not body:
                return None

            title_m = re.search(
                r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
                body,
                re.I,
            )
            title = html.unescape(title_m.group(1))[:200] if title_m else "Reddit Post"

            og_video = re.search(
                r'<meta[^>]+property=["\']og:video(?::url|:secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
                body,
                re.I,
            )
            og_image = re.search(
                r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                body,
                re.I,
            )
            target = (
                html.unescape(og_video.group(1))
                if og_video
                else (html.unescape(og_image.group(1)) if og_image else None)
            )
            if not target:
                return None

            kind = "video" if og_video else "photo"
            ext = ".mp4" if kind == "video" else guess_extension(target, ".jpg")
            temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
            temp_dir.mkdir(parents=True, exist_ok=True)
            out_path = temp_dir / f"reddit_rx{ext}"

            async with session.get(target, allow_redirects=True) as m_resp:
                if m_resp.status != 200:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return None
                data = await m_resp.read()
                if not data:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return None
                await asyncio.to_thread(out_path.write_bytes, data)

            return build_downloaded_media(
                items=[(kind, out_path)],
                temp_dir=temp_dir,
                title=title,
                source_url=original_url,
            )
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            logger.debug("rxddit fallback failed for %s: %s", resolved_url, exc)
            return None

    async def _mux_reddit_video_audio(
        self,
        session: aiohttp.ClientSession,
        video_url: str,
        video_path: Path,
        temp_dir: Path,
    ) -> Path:
        """Attempt to fetch companion `DASH_AUDIO` track for `v.redd.it` and mux with ffmpeg."""
        if "v.redd.it/" not in video_url or not shutil.which("ffmpeg"):
            return video_path
        base = video_url.rsplit("/", 1)[0]
        audio_path = temp_dir / "reddit_audio.mp4"
        found_audio = False
        for audio_name in ("DASH_AUDIO_128.mp4", "DASH_AUDIO_64.mp4", "DASH_audio.mp4", "audio"):
            try:
                async with session.get(f"{base}/{audio_name}") as a_resp:
                    if a_resp.status == 200:
                        a_bytes = await a_resp.read()
                        if a_bytes:
                            await asyncio.to_thread(audio_path.write_bytes, a_bytes)
                            found_audio = True
                            break
            except Exception:
                continue
        if not found_audio:
            return video_path

        muxed = temp_dir / "reddit_muxed.mp4"
        res = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_path),
                "-i",
                str(audio_path),
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(muxed),
            ],
            capture_output=True,
            check=False,
            timeout=60,
        )
        if res.returncode == 0 and muxed.is_file() and muxed.stat().st_size > 0:
            video_path.unlink(missing_ok=True)
            audio_path.unlink(missing_ok=True)
            return muxed
        audio_path.unlink(missing_ok=True)
        return video_path

    async def _download_reddit_json(
        self,
        resolved_url: str,
        *,
        original_url: str,
    ) -> DownloadedMedia | None:
        headers = {"User-Agent": REDDIT_USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=20)
        temp_dir: Path | None = None
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                payload = await self._fetch_reddit_json_payload(session, resolved_url)

                post: dict[str, Any] | None = None
                if isinstance(payload, list) and payload:
                    children = payload[0].get("data", {}).get("children", [])
                    if children:
                        post = children[0].get("data", {})
                elif isinstance(payload, dict):
                    children = payload.get("data", {}).get("children", [])
                    if children:
                        post = children[0].get("data", {})

                if not post:
                    return await self._download_via_rxddit(
                        session, resolved_url, original_url=original_url
                    )

                title = str(post.get("title") or "Reddit Post")
                author = str(post.get("author") or "")

                crossposts = post.get("crosspost_parent_list") or []
                media_post = (
                    crossposts[0] if (crossposts and isinstance(crossposts[0], dict)) else post
                )

                media_items: list[tuple[str, str]] = []

                gallery_data = media_post.get("gallery_data") or {}
                media_meta = media_post.get("media_metadata") or {}
                for item in gallery_data.get("items") or []:
                    mid = item.get("media_id")
                    meta = media_meta.get(mid) or {}
                    src_obj = meta.get("s") or {}
                    mp4_url = src_obj.get("mp4")
                    img_url = src_obj.get("u") or src_obj.get("gif")
                    if mp4_url:
                        media_items.append(("video", html.unescape(mp4_url)))
                    elif img_url:
                        media_items.append(("photo", html.unescape(img_url)))

                if not media_items:
                    direct = str(
                        media_post.get("url_overridden_by_dest") or media_post.get("url") or ""
                    )
                    direct_clean = direct.split("?", 1)[0].lower()
                    if direct_clean.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                        media_items.append(("photo", html.unescape(direct)))

                if not media_items:
                    sec_media = media_post.get("secure_media") or media_post.get("media") or {}
                    rv = sec_media.get("reddit_video") or {}
                    fallback_v = rv.get("fallback_url")
                    if fallback_v:
                        media_items.append(("video", html.unescape(str(fallback_v))))

                if not media_items:
                    return await self._download_via_rxddit(
                        session, resolved_url, original_url=original_url
                    )

                temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
                temp_dir.mkdir(parents=True, exist_ok=True)
                saved_items: list[tuple[str, Path]] = []

                for idx, (kind, m_url) in enumerate(media_items[:10]):
                    ext = ".mp4" if kind == "video" else guess_extension(m_url, ".jpg")
                    out_path = temp_dir / f"reddit_{idx}{ext}"
                    async with session.get(m_url) as m_resp:
                        if m_resp.status == 200:
                            data = await m_resp.read()
                            if data:
                                await asyncio.to_thread(out_path.write_bytes, data)
                                if kind == "video" and "v.redd.it/" in m_url:
                                    out_path = await self._mux_reddit_video_audio(
                                        session, m_url, out_path, temp_dir
                                    )
                                saved_items.append((kind, out_path))

                if not saved_items:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return None

                return build_downloaded_media(
                    items=saved_items,
                    temp_dir=temp_dir,
                    title=title,
                    artist=author or None,
                    source_url=original_url,
                )
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            logger.debug("Reddit JSON fallback failed: %s", exc)
            return None


__all__ = ["RedditService"]
