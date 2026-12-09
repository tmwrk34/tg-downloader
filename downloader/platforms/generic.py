"""
Platform adapters for extended video, gallery, and audio platforms:
- Video/social: Twitch clips, Streamable, Coub, Vimeo
- X/Twitter: yt-dlp video + FxTwitter/VxTwitter API fallback (photos, galleries, GIFs, quote media, alt domains)
- Reddit: shortlink redirect resolution + yt-dlp (`v.redd.it`) + Reddit `.json` gallery/image/crosspost fallback
- Bluesky: yt-dlp video + public ATProto API image/gallery fallback
- Threads: yt-dlp + HTML/JSON `video_versions` / `og:video` / `og:image` fallback
- Imgur: direct static image download + yt-dlp video + HTML image fallback
- Facebook: `fb.watch` / `/share/` shortlink resolution + yt-dlp
- Audio: SoundCloud, Bandcamp -> MP3 with embedded cover art & metadata
"""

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

from downloader.core import resolve_shortlink_url
from downloader.models import DownloadedMedia
from downloader.platforms.base import BasePlatformService
from filters.patterns import MEDIA_PATTERNS, Platform

logger = logging.getLogger(__name__)

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_REDDIT_USER_AGENT = "tg-downloader/1.0 (self-hosted telegram bot)"

_TWITTER_STATUS_RE = re.compile(
    r"https?://(?:(?:www|mobile)\.)?(?:(?:fx|vx)?twitter|x|fixupx)\.com/([a-zA-Z0-9_]+)/status/(\d+)",
    re.IGNORECASE,
)
_BLUESKY_POST_RE = re.compile(
    r"bsky\.app/profile/([a-zA-Z0-9_.:-]+)/post/([a-zA-Z0-9_-]+)",
    re.IGNORECASE,
)
_IMGUR_DIRECT_IMAGE_RE = re.compile(
    r"https?://i\.imgur\.com/([a-zA-Z0-9]+)\.(jpg|jpeg|png|webp|gif)(?:\?.*)?$",
    re.IGNORECASE,
)


def _guess_extension(url: str, default: str = ".jpg") -> str:
    lower = url.split("?", 1)[0].lower()
    for ext in (".mp4", ".webm", ".png", ".webp", ".gif", ".jpeg", ".jpg"):
        if lower.endswith(ext):
            return ext
    for ext in (".mp4", ".png", ".webp", ".gif", ".jpeg", ".jpg"):
        if ext in lower:
            return ext
    return default


def _build_downloaded_media(
    *,
    items: list[tuple[str, Path]],
    temp_dir: Path,
    title: str,
    artist: str | None = None,
    source_url: str | None = None,
    width: int | None = None,
    height: int | None = None,
    duration: int | None = None,
) -> DownloadedMedia:
    """Build a valid DownloadedMedia from one or more downloaded `(kind, path)` pairs."""
    total_size = sum(p.stat().st_size for _, p in items if p.exists())
    if len(items) == 1:
        return DownloadedMedia(
            filepath=items[0][1],
            title=title,
            artist=artist,
            duration=duration,
            width=width,
            height=height,
            filesize=total_size,
            temp_dir=temp_dir,
            is_gallery=False,
            source_url=source_url,
        )
    return DownloadedMedia(
        filepath=items[0][1],
        title=title,
        artist=artist,
        duration=duration,
        filesize=total_size,
        temp_dir=temp_dir,
        is_gallery=True,
        gallery_items=items,
        source_url=source_url,
    )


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


class TwitterService(BasePlatformService):
    """
    Platform adapter for X / Twitter (including fxtwitter/vxtwitter/fixupx):
    - Normalizes alternate domains (`vxtwitter.com`, `fxtwitter.com`, `fixupx.com`) to `x.com`.
    - Tries yt-dlp first for videos.
    - Falls back to FxTwitter / VxTwitter public JSON API for photos, multi-image galleries,
      GIFs, mixed media, quote tweets, and tweets where yt-dlp rejects `/video/1` or requires auth.
    """

    @property
    def platform_name(self) -> str:
        return Platform.TWITTER.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.TWITTER)
        return bool(pattern and pattern.search(url))

    def get_ytdl_options(self) -> dict[str, Any]:
        return {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best",
            "merge_output_format": "mp4",
            "noplaylist": True,
        }

    @staticmethod
    def normalize_tweet_url(url: str) -> tuple[str, str | None, str | None]:
        """Return `(canonical_x_url, username, tweet_id)`."""
        match = _TWITTER_STATUS_RE.search(url)
        if not match:
            return url, None, None
        username, tweet_id = match.group(1), match.group(2)
        return f"https://x.com/{username}/status/{tweet_id}", username, tweet_id

    async def download(
        self,
        url: str,
        extra_opts: dict[str, Any] | None = None,
    ) -> DownloadedMedia:
        canonical_url, username, tweet_id = self.normalize_tweet_url(url)
        try:
            return await super().download(canonical_url, extra_opts=extra_opts)
        except Exception as yt_exc:
            logger.info("Twitter yt-dlp failed (%s), trying FxTwitter/VxTwitter fallback", yt_exc)
            if username and tweet_id:
                fallback = await self._download_via_fxtwitter(
                    username=username,
                    tweet_id=tweet_id,
                    original_url=url,
                )
                if fallback is not None:
                    return fallback
            raise yt_exc

    async def _download_via_fxtwitter(
        self,
        *,
        username: str,
        tweet_id: str,
        original_url: str,
    ) -> DownloadedMedia | None:
        headers = {"User-Agent": _REDDIT_USER_AGENT, "Accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=25)
        temp_dir: Path | None = None
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                media_specs: list[tuple[str, str, int | None, int | None, int | None]] = []
                title = f"Tweet by @{username}"
                author = username

                # 1. Try api.fxtwitter.com
                fx_url = f"https://api.fxtwitter.com/{username}/status/{tweet_id}"
                async with session.get(fx_url) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        tweet = data.get("tweet") or {}
                        if tweet:
                            author = (tweet.get("author") or {}).get("name") or username
                            text = (tweet.get("text") or "").strip()
                            title = text[:200] if text else f"Post by {author}"
                            media_specs = self._extract_fxtwitter_media(tweet)
                            if not media_specs and isinstance(tweet.get("quote"), dict):
                                media_specs = self._extract_fxtwitter_media(tweet["quote"])

                # 2. Fallback to api.vxtwitter.com if fxtwitter returned nothing
                if not media_specs:
                    vx_url = f"https://api.vxtwitter.com/{username}/status/{tweet_id}"
                    async with session.get(vx_url) as resp:
                        if resp.status == 200:
                            data = await resp.json(content_type=None)
                            author = data.get("user_name") or author
                            text = (data.get("text") or "").strip()
                            if text:
                                title = text[:200]
                            for item in data.get("media_extended") or []:
                                m_url = item.get("url")
                                if not m_url:
                                    continue
                                m_type = str(item.get("type") or "").lower()
                                kind = "video" if m_type in {"video", "gif"} else "photo"
                                dur = item.get("duration_millis")
                                media_specs.append(
                                    (
                                        kind,
                                        str(m_url),
                                        (item.get("size") or {}).get("width"),
                                        (item.get("size") or {}).get("height"),
                                        int(round(dur / 1000)) if dur else None,
                                    )
                                )

                if not media_specs:
                    return None

                temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
                temp_dir.mkdir(parents=True, exist_ok=True)
                saved_items: list[tuple[str, Path]] = []
                first_w: int | None = None
                first_h: int | None = None
                first_dur: int | None = None

                for idx, (kind, media_url, w, h, dur) in enumerate(media_specs[:10]):
                    ext = ".mp4" if kind == "video" else _guess_extension(media_url, ".jpg")
                    out_path = temp_dir / f"tw_{tweet_id}_{idx}{ext}"
                    async with session.get(media_url) as m_resp:
                        if m_resp.status == 200:
                            payload = await m_resp.read()
                            if payload:
                                await asyncio.to_thread(out_path.write_bytes, payload)
                                saved_items.append((kind, out_path))
                                if idx == 0:
                                    first_w, first_h, first_dur = w, h, dur

                if not saved_items:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return None

                return _build_downloaded_media(
                    items=saved_items,
                    temp_dir=temp_dir,
                    title=title,
                    artist=author,
                    source_url=original_url,
                    width=first_w,
                    height=first_h,
                    duration=first_dur,
                )
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            logger.debug("Twitter API fallback failed for %s: %s", original_url, exc)
            return None

    @staticmethod
    def _extract_fxtwitter_media(
        tweet: dict[str, Any],
    ) -> list[tuple[str, str, int | None, int | None, int | None]]:
        media = tweet.get("media") or {}
        raw_items = media.get("all") or []
        if not raw_items:
            raw_items = list(media.get("videos") or []) + list(media.get("photos") or [])

        results: list[tuple[str, str, int | None, int | None, int | None]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            m_type = str(item.get("type") or "").lower()
            m_url = item.get("url")
            if not m_url:
                continue
            kind = "video" if m_type in {"video", "gif"} else "photo"
            dur = item.get("duration")
            results.append(
                (
                    kind,
                    str(m_url),
                    int(item["width"]) if item.get("width") else None,
                    int(item["height"]) if item.get("height") else None,
                    int(round(float(dur))) if dur is not None else None,
                )
            )
        return results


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
        headers = {"User-Agent": _REDDIT_USER_AGENT}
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

    async def _download_reddit_json(
        self,
        resolved_url: str,
        *,
        original_url: str,
    ) -> DownloadedMedia | None:
        headers = {"User-Agent": _REDDIT_USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=20)
        temp_dir: Path | None = None
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                base = resolved_url.split("?", 1)[0].rstrip("/")
                json_candidates = [base if base.endswith(".json") else f"{base}.json"]
                if "www.reddit.com" in json_candidates[0]:
                    json_candidates.append(
                        json_candidates[0].replace("www.reddit.com", "old.reddit.com", 1)
                    )

                payload: Any = None
                for json_url in json_candidates:
                    async with session.get(json_url) as resp:
                        if resp.status == 200:
                            payload = await resp.json(content_type=None)
                            break

                if not isinstance(payload, list) or not payload:
                    return None
                children = payload[0].get("data", {}).get("children", [])
                if not children:
                    return None
                post = children[0].get("data", {})
                title = str(post.get("title") or "Reddit Post")
                author = str(post.get("author") or "")

                # Follow crosspost parent if current post wraps another post
                crossposts = post.get("crosspost_parent_list") or []
                media_post = crossposts[0] if (crossposts and isinstance(crossposts[0], dict)) else post

                media_items: list[tuple[str, str]] = []

                # 1. Multi-image / animated gallery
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

                # 2. Direct image or GIF post
                if not media_items:
                    direct = str(
                        media_post.get("url_overridden_by_dest") or media_post.get("url") or ""
                    )
                    direct_clean = direct.split("?", 1)[0].lower()
                    if direct_clean.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                        media_items.append(("photo", html.unescape(direct)))

                # 3. Reddit-hosted video fallback
                if not media_items:
                    sec_media = media_post.get("secure_media") or media_post.get("media") or {}
                    rv = sec_media.get("reddit_video") or {}
                    fallback_v = rv.get("fallback_url")
                    if fallback_v:
                        media_items.append(("video", html.unescape(str(fallback_v))))

                if not media_items:
                    return None

                temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
                temp_dir.mkdir(parents=True, exist_ok=True)
                saved_items: list[tuple[str, Path]] = []

                for idx, (kind, m_url) in enumerate(media_items[:10]):
                    ext = ".mp4" if kind == "video" else _guess_extension(m_url, ".jpg")
                    out_path = temp_dir / f"reddit_{idx}{ext}"
                    async with session.get(m_url) as m_resp:
                        if m_resp.status == 200:
                            data = await m_resp.read()
                            if data:
                                await asyncio.to_thread(out_path.write_bytes, data)
                                saved_items.append((kind, out_path))

                if not saved_items:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return None

                return _build_downloaded_media(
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


class BlueskyService(BasePlatformService):
    """
    Platform adapter for Bluesky:
    - Tries yt-dlp first (handles Bluesky video posts).
    - Falls back to the official public ATProto API for image and multi-image gallery posts.
    """

    @property
    def platform_name(self) -> str:
        return Platform.BLUESKY.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.BLUESKY)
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
            logger.info("Bluesky yt-dlp failed (%s), trying ATProto image fallback", yt_exc)
            fallback = await self._download_bluesky_images(url)
            if fallback is not None:
                return fallback
            raise yt_exc

    async def _download_bluesky_images(self, url: str) -> DownloadedMedia | None:
        match = _BLUESKY_POST_RE.search(url)
        if not match:
            return None
        actor, rkey = match.group(1), match.group(2)
        at_uri = f"at://{actor}/app.bsky.feed.post/{rkey}"
        api_url = f"https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread?uri={at_uri}&depth=0"
        timeout = aiohttp.ClientTimeout(total=20)
        temp_dir: Path | None = None
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(api_url) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json(content_type=None)

                post = (data.get("thread") or {}).get("post") or {}
                embed = post.get("embed") or {}
                images = embed.get("images") or (embed.get("media") or {}).get("images") or []
                image_urls = [img["fullsize"] for img in images if isinstance(img, dict) and img.get("fullsize")]
                if not image_urls:
                    return None

                author = (post.get("author") or {}).get("displayName") or actor
                text = ((post.get("record") or {}).get("text") or "").strip()
                title = text[:200] if text else f"Bluesky post by {author}"

                temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
                temp_dir.mkdir(parents=True, exist_ok=True)
                saved_items: list[tuple[str, Path]] = []

                for idx, img_url in enumerate(image_urls[:10]):
                    ext = _guess_extension(img_url, ".jpg")
                    out_path = temp_dir / f"bsky_{idx}{ext}"
                    async with session.get(img_url) as img_resp:
                        if img_resp.status == 200:
                            payload = await img_resp.read()
                            if payload:
                                await asyncio.to_thread(out_path.write_bytes, payload)
                                saved_items.append(("photo", out_path))

                if not saved_items:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return None

                return _build_downloaded_media(
                    items=saved_items,
                    temp_dir=temp_dir,
                    title=title,
                    artist=author,
                    source_url=url,
                )
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            logger.debug("Bluesky ATProto fallback failed for %s: %s", url, exc)
            return None


class ThreadsService(BasePlatformService):
    """
    Platform adapter for Meta Threads:
    - Tries yt-dlp first (in case yt-dlp adds native support).
    - Falls back to fetching post HTML and extracting embedded `video_versions`, `og:video`, or `og:image`.
    """

    @property
    def platform_name(self) -> str:
        return Platform.THREADS.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.THREADS)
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
            logger.info("Threads yt-dlp failed (%s), trying HTML/meta fallback", yt_exc)
            fallback = await self._download_threads_html(url)
            if fallback is not None:
                return fallback
            raise yt_exc

    async def _download_threads_html(self, url: str) -> DownloadedMedia | None:
        headers = {
            "User-Agent": _BROWSER_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Sec-Fetch-Mode": "navigate",
        }
        timeout = aiohttp.ClientTimeout(total=20)
        temp_dir: Path | None = None
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.get(url, allow_redirects=True) as resp:
                    if resp.status != 200:
                        return None
                    body = await resp.text(errors="replace")

                title_m = re.search(
                    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
                    body,
                    re.I,
                )
                title = html.unescape(title_m.group(1))[:200] if title_m else "Threads Post"

                # Prefer video URLs embedded in JSON or og:video
                video_url: str | None = None
                og_video = re.search(
                    r'<meta[^>]+property=["\']og:video(?::url)?["\'][^>]+content=["\']([^"\']+)["\']',
                    body,
                    re.I,
                )
                if og_video:
                    video_url = html.unescape(og_video.group(1))
                else:
                    vv_match = re.search(
                        r'"video_versions"\s*:\s*\[\s*\{[^}]*"url"\s*:\s*"([^"]+)"',
                        body,
                    )
                    if vv_match:
                        video_url = vv_match.group(1).replace("\\/", "/").replace("\\u0026", "&")

                image_url: str | None = None
                if not video_url:
                    og_image = re.search(
                        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                        body,
                        re.I,
                    )
                    if og_image:
                        candidate = html.unescape(og_image.group(1))
                        # Skip generic Threads app logo placeholders
                        if "static.cdninstagram.com" not in candidate.lower():
                            image_url = candidate

                target_url = video_url or image_url
                if not target_url:
                    return None

                kind = "video" if video_url else "photo"
                ext = ".mp4" if kind == "video" else _guess_extension(target_url, ".jpg")
                temp_dir = Path(self.core.download_dir) / f"job_{uuid.uuid4().hex}"
                temp_dir.mkdir(parents=True, exist_ok=True)
                out_path = temp_dir / f"threads_media{ext}"

                async with session.get(target_url) as m_resp:
                    if m_resp.status != 200:
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        return None
                    payload = await m_resp.read()
                    if not payload:
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        return None
                    await asyncio.to_thread(out_path.write_bytes, payload)

                return _build_downloaded_media(
                    items=[(kind, out_path)],
                    temp_dir=temp_dir,
                    title=title,
                    source_url=url,
                )
        except Exception as exc:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            logger.debug("Threads HTML fallback failed for %s: %s", url, exc)
            return None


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
        headers = {"User-Agent": _BROWSER_USER_AGENT}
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
            return _build_downloaded_media(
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
        headers = {"User-Agent": _BROWSER_USER_AGENT}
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
            return await self._download_direct_image(img_url, _guess_extension(img_url, ".jpg"))
        except Exception as exc:
            logger.debug("Imgur og fallback failed for %s: %s", url, exc)
            return None


class FacebookService(BasePlatformService):
    """
    Platform adapter for Facebook Reels & Watch:
    - Resolves `fb.watch` and `/share/` shortlinks before handing off to yt-dlp.
    """

    @property
    def platform_name(self) -> str:
        return Platform.FACEBOOK.value

    def is_supported(self, url: str) -> bool:
        pattern = MEDIA_PATTERNS.get(Platform.FACEBOOK)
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
        resolved = await asyncio.to_thread(
            resolve_shortlink_url,
            url,
            ("fb.watch", "facebook.com/share/"),
        )
        return await super().download(resolved, extra_opts=extra_opts)
