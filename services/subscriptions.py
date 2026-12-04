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

from services.dl_extras import DownloaderExtrasService, MediaSubscription

logger = logging.getLogger(__name__)

_YT_CHANNEL_ID_RE = re.compile(r"UC[a-zA-Z0-9_-]{22}")
_YT_HANDLE_RE = re.compile(r"youtube\.com/(@[a-zA-Z0-9_.-]+|channel/(UC[a-zA-Z0-9_-]{22}))", re.I)
_TT_USER_RE = re.compile(r"tiktok\.com/@([a-zA-Z0-9_.-]+)", re.I)
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


@dataclass(frozen=True)
class FeedItem:
    item_id: str
    title: str
    url: str


async def resolve_subscription_target(
    raw_input: str,
) -> tuple[str, str, str, str, str | None] | None:
    """
    Resolve a user-supplied YouTube/TikTok channel URL or handle into:
    `(platform, channel_id, channel_name, feed_url, latest_item_id)`.
    """
    text = (raw_input or "").strip()
    if not text:
        return None

    # 1. TikTok profile URL or `tiktok:@user`
    tt_match = _TT_USER_RE.search(text)
    if tt_match or text.lower().startswith("tiktok:"):
        handle = tt_match.group(1) if tt_match else text.split(":", 1)[1].strip().lstrip("@")
        if not handle:
            return None
        profile_url = f"https://www.tiktok.com/@{handle}"
        latest = await fetch_latest_tiktok_item(profile_url)
        return (
            "tiktok",
            handle.lower(),
            f"@{handle}",
            profile_url,
            latest.item_id if latest else None,
        )

    # 2. YouTube channel ID / URL / @handle
    yt_match = _YT_HANDLE_RE.search(text)
    channel_id: str | None = None
    channel_name = text

    if yt_match and yt_match.group(2):
        channel_id = yt_match.group(2)
    elif _YT_CHANNEL_ID_RE.fullmatch(text):
        channel_id = text
    elif "youtube.com" in text.lower() or text.startswith("@"):
        target_url = text if text.startswith("http") else f"https://www.youtube.com/{text}"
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


async def fetch_latest_tiktok_item(profile_url: str) -> FeedItem | None:
    """Fetch the latest TikTok video ID from a creator profile using yt-dlp flat-playlist."""
    import yt_dlp

    def _sync_check() -> FeedItem | None:
        opts: dict[str, Any] = {
            "extract_flat": True,
            "playlistend": 1,
            "quiet": True,
            "no_warnings": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(profile_url, download=False) or {}
            entries = info.get("entries") or []
            if not entries:
                return None
            first = entries[0] or {}
            vid = str(first.get("id") or "").strip()
            if not vid:
                return None
            title = str(first.get("title") or first.get("description") or "New TikTok")[:140]
            url = str(first.get("webpage_url") or first.get("url") or profile_url)
            return FeedItem(item_id=vid, title=title, url=url)

    try:
        return await asyncio.to_thread(_sync_check)
    except Exception as exc:
        logger.debug("TikTok subscription check failed for %s: %s", profile_url, exc)
        return None


async def poll_subscriptions_once(
    bot_instance: Any,
    dl_extras: DownloaderExtrasService,
) -> int:
    """Check all active subscriptions once and notify chats of new uploads."""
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
                icon = "📺" if sub.platform == "youtube" else "🎵"
                msg_text = (
                    f"{icon} <b>Нове відео від {html.escape(sub.channel_name)}!</b>\n"
                    f"{html.escape(latest.title)}\n\n"
                    f"{latest.url}"
                )
                await bot_instance.send_message(
                    chat_id=sub.chat_id,
                    text=msg_text,
                    parse_mode="HTML",
                )
                notified += 1
        except Exception as exc:
            logger.debug("Subscription poll error for sub #%d: %s", sub.sub_id, exc)
    return notified
