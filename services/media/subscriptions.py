"""
YouTube & TikTok Author Subscription Resolver and Periodic Poller.

- YouTube: Uses official zero-quota Atom RSS feeds (`https://www.youtube.com/feeds/videos.xml?channel_id=...`),
  resolving `@handle` / channel URLs once on subscribe.
- TikTok: Uses lightweight `yt-dlp --flat-playlist --playlist-end 1` checks on `@username` profiles.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

import aiohttp

from services.media.dl_extras import DownloaderExtrasService, MediaSubscription

logger = logging.getLogger(__name__)

_YT_CHANNEL_ID_RE = re.compile(r"UC[a-zA-Z0-9_-]{22}")
_YT_HANDLE_RE = re.compile(r"youtube\.com/(@[a-zA-Z0-9_.-]+|channel/(UC[a-zA-Z0-9_-]{22}))", re.I)
_YT_ANY_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/[^\s]+",
    re.I,
)
_TT_TYPO_RE = re.compile(r"\b(?:ticktock|tictok|tik-tok)\.com\b", re.I)
_TT_USER_RE = re.compile(r"tiktok\.com/@([a-zA-Z0-9_.-]+)", re.I)
_TT_SHORT_URL_RE = re.compile(r"https?://(?:vt|vm)\.tiktok\.com/[^\s]+", re.I)
_BARE_HANDLE_RE = re.compile(r"^@?([a-zA-Z0-9_.-]{2,64})$")
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


@dataclass(frozen=True)
class FeedItem:
    item_id: str
    title: str
    url: str


async def _resolve_youtube_url_or_handle(
    raw: str,
) -> tuple[str, str, str, str, str | None] | None:
    """Resolve a YouTube channel URL, video URL, channel ID, or @handle."""
    text = raw.strip()
    yt_match = _YT_HANDLE_RE.search(text)
    channel_id: str | None = None
    channel_name = text

    if yt_match and yt_match.group(2):
        channel_id = yt_match.group(2)
    elif _YT_CHANNEL_ID_RE.fullmatch(text):
        channel_id = text
    else:
        url_match = _YT_ANY_URL_RE.search(text)
        if url_match:
            target_url = url_match.group(0)
        elif text.startswith("@"):
            target_url = f"https://www.youtube.com/{text}"
        elif _BARE_HANDLE_RE.fullmatch(text):
            target_url = f"https://www.youtube.com/@{text.lstrip('@')}"
        else:
            return None

        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(
                headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout
            ) as session:
                async with session.get(target_url) as resp:
                    if resp.status == 200:
                        body = await resp.text(errors="replace")
                        cid_m = re.search(r'"channelId":"(UC[a-zA-Z0-9_-]{22})"', body)
                        if not cid_m:
                            cid_m = re.search(r'"externalId":"(UC[a-zA-Z0-9_-]{22})"', body)
                        if cid_m:
                            channel_id = cid_m.group(1)
                        title_m = re.search(r"<title>(.*?)</title>", body, re.S | re.I)
                        if title_m:
                            channel_name = (
                                html.unescape(title_m.group(1)).replace(" - YouTube", "").strip()
                            )
        except Exception as exc:
            logger.debug("YouTube channel resolve failed for %s: %s", target_url, exc)
            return None

    if not channel_id:
        return None

    feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    feed_title, latest_item = await fetch_latest_youtube_item(feed_url)
    if feed_title:
        channel_name = feed_title
    return (
        "youtube",
        channel_id,
        channel_name,
        feed_url,
        latest_item.item_id if latest_item else None,
    )


async def _resolve_tiktok_handle(handle: str) -> tuple[str, str, str, str, str | None] | None:
    clean = handle.strip().lstrip("@").split("?", 1)[0].split("/", 1)[0].strip()
    if not clean or not _BARE_HANDLE_RE.fullmatch(clean):
        return None
    profile_url = f"https://www.tiktok.com/@{clean}"
    latest = await fetch_latest_tiktok_item(profile_url)
    return (
        "tiktok",
        clean.lower(),
        f"@{clean}",
        profile_url,
        latest.item_id if latest else None,
    )


async def _expand_tiktok_shortlink(short_url: str) -> str | None:
    timeout = aiohttp.ClientTimeout(total=12)
    try:
        async with aiohttp.ClientSession(
            headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout
        ) as session:
            async with session.get(short_url, allow_redirects=True) as resp:
                return str(resp.url)
    except Exception as exc:
        logger.debug("Failed to expand TikTok shortlink %s: %s", short_url, exc)
        return None


async def resolve_subscription_target(
    raw_input: str,
) -> tuple[str, str, str, str, str | None] | None:
    """
    Resolve a user-supplied YouTube/TikTok channel URL, video URL, or handle into:
    `(platform, channel_id, channel_name, feed_url, latest_item_id)`.

    Supports:
    - Full YouTube/TikTok profile or video URLs (including query params & `vt.tiktok.com` shortlinks)
    - Common TikTok domain typos (`ticktock.com`, `tictok.com`)
    - Explicit prefixes: `tt <user>`, `tiktok <user>`, `tiktok:<user>`, `yt <channel>`, `youtube <channel>`
    - Bare `@handle` or `username` (auto-checks YouTube, then TikTok)
    """
    text = (raw_input or "").strip()
    if not text:
        return None

    # Normalize common TikTok typos (e.g. ticktock.com -> tiktok.com)
    text = _TT_TYPO_RE.sub("tiktok.com", text)

    # Expand TikTok short links (vt.tiktok.com / vm.tiktok.com)
    short_m = _TT_SHORT_URL_RE.search(text)
    if short_m:
        expanded = await _expand_tiktok_shortlink(short_m.group(0))
        if expanded:
            text = expanded

    # 1. Explicit platform prefix: `tt <handle>`, `tiktok <handle>`, `tiktok:<handle>`, `yt <handle>`, `youtube <handle>`
    prefix_m = re.match(r"^(tt|tiktok|yt|youtube)[\s:]+(.+)$", text, re.I)
    if prefix_m:
        plat_key = prefix_m.group(1).lower()
        target_part = prefix_m.group(2).strip()
        if plat_key in ("tt", "tiktok"):
            tt_m = _TT_USER_RE.search(target_part)
            return await _resolve_tiktok_handle(tt_m.group(1) if tt_m else target_part)
        return await _resolve_youtube_url_or_handle(target_part)

    # 2. TikTok profile or video URL (`tiktok.com/@username...`)
    tt_match = _TT_USER_RE.search(text)
    if tt_match:
        return await _resolve_tiktok_handle(tt_match.group(1))

    # 3. YouTube channel ID / URL (`youtube.com/...` or `youtu.be/...` or `UC...`)
    if (
        _YT_CHANNEL_ID_RE.fullmatch(text)
        or _YT_ANY_URL_RE.search(text)
        or "youtube.com" in text.lower()
    ):
        return await _resolve_youtube_url_or_handle(text)

    # 4. Bare `@handle` or `username`: try YouTube first, then fall back to TikTok
    bare_m = _BARE_HANDLE_RE.fullmatch(text)
    if bare_m:
        yt_res = await _resolve_youtube_url_or_handle(f"@{bare_m.group(1)}")
        if yt_res is not None:
            return yt_res
        return await _resolve_tiktok_handle(bare_m.group(1))

    return None


async def fetch_latest_youtube_item(feed_url: str) -> tuple[str | None, FeedItem | None]:
    """Fetch the latest video entry from a YouTube Atom RSS feed."""
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(feed_url) as resp:
                if resp.status != 200:
                    return None, None
                xml_text = await resp.text(errors="replace")

        root = ET.fromstring(xml_text)
        feed_title_el = root.find("atom:title", _ATOM_NS)
        feed_title = (
            feed_title_el.text.strip() if feed_title_el is not None and feed_title_el.text else None
        )

        entry = root.find("atom:entry", _ATOM_NS)
        if entry is None:
            return feed_title, None

        vid_el = entry.find("yt:videoId", _ATOM_NS)
        title_el = entry.find("atom:title", _ATOM_NS)
        link_el = entry.find("atom:link", _ATOM_NS)

        vid = vid_el.text.strip() if vid_el is not None and vid_el.text else ""
        title = title_el.text.strip() if title_el is not None and title_el.text else "New Video"
        link = link_el.attrib.get("href", "") if link_el is not None else ""
        if not link and vid:
            link = f"https://www.youtube.com/watch?v={vid}"
        if not vid:
            return feed_title, None
        return feed_title, FeedItem(item_id=vid, title=title, url=link)
    except Exception as exc:
        logger.debug("YouTube RSS fetch failed for %s: %s", feed_url, exc)
        return None, None


async def _fetch_tiktok_via_tikwm(handle: str) -> FeedItem | None:
    """Fallback #2: fetch latest TikTok post via lightweight TikWM JSON API."""
    api_url = "https://www.tikwm.com/api/user/posts"
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(
            headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout
        ) as session:
            async with session.get(api_url, params={"unique_id": handle, "count": "1"}) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
        if not isinstance(data, dict) or data.get("code") != 0:
            return None
        videos = (data.get("data") or {}).get("videos") or []
        if not videos:
            return None
        first = videos[0] or {}
        vid = str(first.get("video_id") or first.get("id") or "").strip()
        if not vid:
            return None
        title = str(first.get("title") or "New TikTok").strip()[:140]
        url = f"https://www.tiktok.com/@{handle}/video/{vid}"
        return FeedItem(item_id=vid, title=title, url=url)
    except Exception as exc:
        logger.debug("TikWM fallback failed for @%s: %s", handle, exc)
        return None


def _extract_tiktok_item_from_html(
    html_text: str, handle: str
) -> tuple[FeedItem | None, str | None]:
    """Parse TikTok profile HTML for embedded video items or secUid."""
    import json

    sec_uid: str | None = None
    sec_m = re.search(r'"secUid"\s*:\s*"([^"]+)"', html_text)
    if sec_m:
        sec_uid = sec_m.group(1)

    for script_id in ("__UNIVERSAL_DATA_FOR_REHYDRATION__", "SIGI_STATE"):
        m = re.search(
            rf'<script[^>]+id="{script_id}"[^>]*>(.*?)</script>',
            html_text,
            re.S | re.I,
        )
        if not m:
            continue
        try:
            blob = json.loads(m.group(1))
        except Exception:
            continue
        if not isinstance(blob, dict):
            continue
        item_module = blob.get("ItemModule")
        if isinstance(item_module, dict) and item_module:
            first_key = next(iter(item_module))
            item = item_module.get(first_key) or {}
            vid = str(item.get("id") or first_key).strip()
            if vid:
                desc = str(item.get("desc") or "New TikTok").strip()[:140]
                return (
                    FeedItem(
                        item_id=vid,
                        title=desc,
                        url=f"https://www.tiktok.com/@{handle}/video/{vid}",
                    ),
                    sec_uid,
                )
    return None, sec_uid


async def fetch_latest_tiktok_item(profile_url: str) -> FeedItem | None:
    """Fetch the latest TikTok video ID from a creator profile.
    3-tier fallback chain:
      1. yt-dlp flat-playlist (with cookies + Chrome impersonation)
      2. curl_cffi Chrome HTML fetch (parses embedded JSON or extracts `secUid` for `tiktokuser:<secUid>`)
      3. TikWM public JSON API (`unique_id=<handle>&count=1`)
    """
    import yt_dlp

    from utils.cookies import resolve_cookies_path

    tt_m = _TT_USER_RE.search(profile_url)
    handle = tt_m.group(1) if tt_m else profile_url.rstrip("/").split("@")[-1].split("?")[0]

    def _pick_newest_entry(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
        valid = [e for e in entries if isinstance(e, dict) and str(e.get("id") or "").strip()]
        if not valid:
            return None

        def _sort_key(e: dict[str, Any]) -> tuple[int, int]:
            ts = 0
            try:
                ts = int(e.get("timestamp") or 0)
            except (TypeError, ValueError):
                ts = 0
            vid_num = 0
            try:
                vid_num = int(str(e.get("id") or "0"))
            except ValueError:
                vid_num = 0
            return (ts, vid_num)

        return max(valid, key=_sort_key)

    def _run_ytdlp(target_url: str, *, use_cookies: bool = False) -> FeedItem | None:
        opts: dict[str, Any] = {
            "extract_flat": True,
            "playlistend": 5,
            "quiet": True,
            "no_warnings": True,
        }
        if use_cookies:
            cookies_path = resolve_cookies_path()
            if cookies_path.is_file() and cookies_path.stat().st_size > 0:
                opts["cookiefile"] = str(cookies_path)
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget

            opts["impersonate"] = ImpersonateTarget("chrome")
        except Exception:
            pass

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target_url, download=False) or {}
            entries = info.get("entries") or []
            newest = _pick_newest_entry(entries)
            if not newest:
                return None
            vid = str(newest.get("id") or "").strip()
            if not vid:
                return None
            title = str(newest.get("title") or newest.get("description") or "New TikTok")[:140]
            url = str(newest.get("webpage_url") or newest.get("url") or profile_url)
            return FeedItem(item_id=vid, title=title, url=url)

    # Tier 1: yt-dlp directly on profile URL (cookie-less first so stale cookies don't break JS challenge)
    for use_ck in (False, True):
        try:
            item = await asyncio.to_thread(_run_ytdlp, profile_url, use_cookies=use_ck)
            if item is not None:
                return item
        except Exception as exc:
            logger.debug(
                "TikTok yt-dlp check (cookies=%s) failed for %s: %s", use_ck, profile_url, exc
            )

    # Tier 2: curl_cffi Chrome TLS fetch -> parse HTML / retry yt-dlp with tiktokuser:<secUid>
    def _fetch_html_curl_cffi() -> str:
        from curl_cffi import requests as cffi_requests

        resp = cffi_requests.get(profile_url, impersonate="chrome", timeout=15)
        return resp.text if resp.status_code == 200 else ""

    try:
        html_text = await asyncio.to_thread(_fetch_html_curl_cffi)
        if html_text:
            parsed_item, sec_uid = _extract_tiktok_item_from_html(html_text, handle)
            if parsed_item is not None:
                return parsed_item
            if sec_uid:
                try:
                    item = await asyncio.to_thread(_run_ytdlp, f"tiktokuser:{sec_uid}")
                    if item is not None:
                        return item
                except Exception as exc:
                    logger.debug("TikTok tiktokuser:%s fallback failed: %s", sec_uid, exc)
    except Exception as exc:
        logger.debug("TikTok curl_cffi HTML fallback failed for %s: %s", profile_url, exc)

    # Tier 3: TikWM lightweight JSON API
    if handle:
        return await _fetch_tiktok_via_tikwm(handle)
    return None


def _build_youtube_subscription_keyboard(video_id: str) -> Any:
    """Build inline download/summary prompt keyboard for a new YouTube subscription upload."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎬 720p", callback_data=f"yt:720:{video_id}"),
                InlineKeyboardButton(text="🎬 1080p", callback_data=f"yt:1080:{video_id}"),
                InlineKeyboardButton(text="🎵 Аудио", callback_data=f"yt:audio:{video_id}"),
            ],
            [
                InlineKeyboardButton(text="📝 Пересказ", callback_data=f"yt:sum:{video_id}"),
                InlineKeyboardButton(text="📄 Субтитры", callback_data=f"yt:subs:{video_id}"),
            ],
        ]
    )


async def _deliver_tiktok_subscription(
    bot_instance: Any,
    sub: MediaSubscription,
    latest: FeedItem,
    *,
    platform_registry: Any,
    worker_limiter: Any = None,
    max_payload_bytes: int = 50 * 1024 * 1024,
) -> bool:
    """
    Download and send a new TikTok video/carousel directly to the subscribed chat.
    Returns True if media was delivered, False to fall back to text + link notification.
    """
    if platform_registry is None or not latest.url:
        return False

    service = platform_registry.get_service_for_url(
        latest.url
    ) or platform_registry.get_service_by_name("tiktok")
    if service is None:
        return False

    from aiogram.types import FSInputFile, InputMediaPhoto, InputMediaVideo

    async def _do_download() -> Any:
        return await asyncio.wait_for(service.download(latest.url), timeout=180.0)

    try:
        if worker_limiter is not None:
            async with worker_limiter.acquire_download():
                downloaded = await _do_download()
        else:
            downloaded = await _do_download()
    except Exception as exc:
        logger.warning(
            "TikTok subscription auto-download failed for sub #%d (%s): %s",
            sub.sub_id,
            latest.url,
            exc,
        )
        return False

    try:
        async with downloaded:
            if downloaded.filesize > max_payload_bytes:
                logger.info(
                    "TikTok subscription file too large (%d > %d) for sub #%d; falling back to link",
                    downloaded.filesize,
                    max_payload_bytes,
                    sub.sub_id,
                )
                return False

            caption = (
                f"🎵 <b>Новое видео от {html.escape(sub.channel_name)}!</b>\n"
                f"{html.escape(latest.title)}\n"
                f"{latest.url}"
            )[:1024]

            if downloaded.is_gallery and downloaded.gallery_items:
                items = downloaded.gallery_items
                if len(items) == 1:
                    m_type, path = items[0]
                    if m_type == "video":
                        await bot_instance.send_video(
                            chat_id=sub.chat_id,
                            video=FSInputFile(path),
                            caption=caption,
                            parse_mode="HTML",
                            supports_streaming=True,
                        )
                    else:
                        await bot_instance.send_photo(
                            chat_id=sub.chat_id,
                            photo=FSInputFile(path),
                            caption=caption,
                            parse_mode="HTML",
                        )
                else:
                    chunks = [items[i : i + 10] for i in range(0, len(items), 10)]
                    for chunk_idx, chunk in enumerate(chunks):
                        media_group: list[InputMediaPhoto | InputMediaVideo] = []
                        for item_idx, (m_type, path) in enumerate(chunk):
                            item_cap = caption if (chunk_idx == 0 and item_idx == 0) else None
                            item_pm = "HTML" if item_cap else None
                            if m_type == "video":
                                media_group.append(
                                    InputMediaVideo(
                                        media=FSInputFile(path),
                                        caption=item_cap,
                                        parse_mode=item_pm,
                                    )
                                )
                            else:
                                media_group.append(
                                    InputMediaPhoto(
                                        media=FSInputFile(path),
                                        caption=item_cap,
                                        parse_mode=item_pm,
                                    )
                                )
                        await bot_instance.send_media_group(
                            chat_id=sub.chat_id,
                            media=media_group,
                        )

                if downloaded.extra_audio_path and downloaded.extra_audio_path.exists():
                    await bot_instance.send_audio(
                        chat_id=sub.chat_id,
                        audio=FSInputFile(downloaded.extra_audio_path),
                        title=downloaded.track or downloaded.title,
                        performer=downloaded.artist or sub.channel_name,
                    )
                return True

            ext = downloaded.filepath.suffix.lower()
            if ext in {".jpg", ".jpeg", ".png", ".webp"}:
                await bot_instance.send_photo(
                    chat_id=sub.chat_id,
                    photo=FSInputFile(downloaded.filepath),
                    caption=caption,
                    parse_mode="HTML",
                )
                return True

            await bot_instance.send_video(
                chat_id=sub.chat_id,
                video=FSInputFile(downloaded.filepath),
                caption=caption,
                parse_mode="HTML",
                supports_streaming=True,
                duration=int(round(downloaded.duration)) if downloaded.duration else None,
                width=downloaded.width or None,
                height=downloaded.height or None,
            )
            return True
    except Exception as exc:
        logger.warning(
            "TikTok subscription media send failed for sub #%d (%s): %s",
            sub.sub_id,
            latest.url,
            exc,
        )
        return False


async def poll_subscriptions_once(
    bot_instance: Any,
    dl_extras: DownloaderExtrasService,
    *,
    platform_registry: Any = None,
    worker_limiter: Any = None,
    max_payload_bytes: int = 50 * 1024 * 1024,
) -> int:
    """
    Check all active subscriptions once and notify chats of new uploads:
    - TikTok: auto-downloads and delivers the video/carousel directly (falling back to text+link).
    - YouTube: sends notification with inline prompt buttons to download video/audio or summarize.
    """
    subs: list[MediaSubscription] = await dl_extras.list_subscriptions()
    if not subs:
        return 0

    notified = 0
    for sub in subs:
        try:
            latest: FeedItem | None = None
            if sub.platform == "youtube":
                _, latest = await fetch_latest_youtube_item(sub.feed_url)
            elif sub.platform == "tiktok":
                latest = await fetch_latest_tiktok_item(sub.feed_url)

            if latest is None:
                continue

            if sub.last_item_id is None:
                # First poll seeds baseline without spamming old videos
                await dl_extras.update_last_item(sub.sub_id, latest.item_id)
                continue

            if latest.item_id != sub.last_item_id:
                await dl_extras.update_last_item(sub.sub_id, latest.item_id)

                if sub.platform == "tiktok":
                    delivered = await _deliver_tiktok_subscription(
                        bot_instance,
                        sub,
                        latest,
                        platform_registry=platform_registry,
                        worker_limiter=worker_limiter,
                        max_payload_bytes=max_payload_bytes,
                    )
                    if delivered:
                        notified += 1
                        continue

                icon = "📺" if sub.platform == "youtube" else "🎵"
                prompt_line = "\n\nСкачать видео в чат?" if sub.platform == "youtube" else ""
                msg_text = (
                    f"{icon} <b>Новое видео от {html.escape(sub.channel_name)}!</b>\n"
                    f"{html.escape(latest.title)}\n\n"
                    f"{latest.url}{prompt_line}"
                )
                reply_markup = (
                    _build_youtube_subscription_keyboard(latest.item_id)
                    if sub.platform == "youtube" and latest.item_id
                    else None
                )
                await bot_instance.send_message(
                    chat_id=sub.chat_id,
                    text=msg_text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )
                notified += 1
        except Exception as exc:
            logger.debug("Subscription poll error for sub #%d: %s", sub.sub_id, exc)
    return notified
