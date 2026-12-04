from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.types import InlineQuery, InlineQueryResultCachedVideo, User

from downloader import MediaDownloaderCore, PlatformServiceRegistry
from downloader.platforms.youtube import YouTubeService, parse_time_range, vtt_to_srt_and_text
from filters.patterns import MEDIA_PATTERNS, Platform
from handlers.dice import inline_dice_handler
from services.cache import CachedMedia
from services.dl_extras import DownloaderExtrasService, format_time_ago_uk


@pytest.mark.parametrize(
    ("platform", "sample_url"),
    [
        (Platform.TWITTER, "https://x.com/elonmusk/status/1842123456789012345"),
        (Platform.TWITTER, "https://vxtwitter.com/user/status/123456789"),
        (Platform.REDDIT, "https://www.reddit.com/r/ukraine/comments/abc123/cool_post/"),
        (Platform.REDDIT, "https://v.redd.it/xyz987abc"),
        (Platform.THREADS, "https://www.threads.net/@zuck/post/C9AbCdEf123"),
        (Platform.BLUESKY, "https://bsky.app/profile/jay.bsky.team/post/3k7abc123"),
        (Platform.SOUNDCLOUD, "https://soundcloud.com/artist-name/track-name"),
        (Platform.BANDCAMP, "https://artist.bandcamp.com/track/epic-song"),
        (Platform.TWITCH, "https://clips.twitch.tv/FunnyClipName123"),
        (Platform.STREAMABLE, "https://streamable.com/abc123"),
        (Platform.IMGUR, "https://imgur.com/gallery/aBcDeF1"),
        (Platform.COUB, "https://coub.com/view/3abcde"),
        (Platform.VIMEO, "https://vimeo.com/123456789"),
        (Platform.FACEBOOK, "https://www.facebook.com/reel/123456789012345"),
        (Platform.INSTAGRAM, "https://www.instagram.com/stories/highlights/17987654321012345/"),
    ],
)
def test_extended_platform_patterns_and_registry(
    tmp_path: Path, platform: Platform, sample_url: str
):
    pattern = MEDIA_PATTERNS[platform]
    assert pattern.search(sample_url), f"{platform} pattern did not match {sample_url}"

    core = MediaDownloaderCore(download_dir=str(tmp_path), cleanup_stale=False)
    registry = PlatformServiceRegistry(core)
    svc = registry.get_service_by_name(platform.value)
    assert svc is not None
    assert svc.is_supported(sample_url)


def test_youtube_time_range_and_vtt_conversion():
    assert parse_time_range("1:20-1:45") == (80.0, 105.0)
    assert parse_time_range("0:05-0:15") == (5.0, 15.0)
    assert parse_time_range("1:45-1:20") is None
    assert parse_time_range("0:00-30:00") is None  # > 15 min cap

    vtt = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.500\n"
        "<c>Привіт</c> таверно!\n\n"
        "00:00:03.500 --> 00:00:06.000\n"
        "Привіт таверно!\n"
        "Сьогодні чудовий день.\n"
    )
    srt, plain = vtt_to_srt_and_text(vtt)
    assert "00:00:01,000 --> 00:00:03,500" in srt
    assert "Привіт таверно!" in plain
    assert "Сьогодні чудовий день." in plain

    yt = YouTubeService(MediaDownloaderCore(cleanup_stale=False))
    opts = yt.build_section_options(80.0, 105.0, quality="720")
    assert "download_ranges" in opts
    assert opts["force_keyframes_at_cuts"] is True


@pytest.mark.asyncio
async def test_dl_extras_settings_repost_stats_and_subscriptions(tmp_path: Path):
    svc = DownloaderExtrasService(db_path=str(tmp_path / "dl_extras.db"))
    chat_id = -100123

    # Settings toggle
    cfg = await svc.get_settings(chat_id)
    assert cfg.quiet_mode is False
    assert cfg.repeat_guard is True
    cfg2 = await svc.update_settings(chat_id, quiet_mode=True, repeat_guard=False)
    assert cfg2.quiet_mode is True
    assert cfg2.repeat_guard is False

    # Download history + repost detection + stats
    assert await svc.find_previous_share(chat_id, "tiktok:111") is None
    await svc.record_download(chat_id, "tiktok:111", "tiktok", 1, "Петро", "Смішний кіт")
    await svc.record_download(chat_id, "tiktok:111", "tiktok", 2, "Іван", "Смішний кіт")
    await svc.record_download(chat_id, "youtube:abc", "youtube", 1, "Петро", "Гайд")

    prev = await svc.find_previous_share(chat_id, "tiktok:111")
    assert prev is not None
    assert prev.user_name == "Петро"
    assert format_time_ago_uk(time.time() - 3 * 86400) == "3 дні тому"

    stats = await svc.get_stats(chat_id, days=7)
    assert stats.total_downloads == 3
    assert stats.top_platforms[0] == ("tiktok", 2)
    assert stats.top_users[0] == ("Петро", 2)
    assert stats.meme_of_week == ("Смішний кіт", "tiktok", 2)

    # Subscriptions CRUD
    sub = await svc.add_subscription(
        chat_id,
        "youtube",
        "UC1234567890123456789012",
        "Cool Channel",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UC1234567890123456789012",
        last_item_id="vid1",
    )
    subs = await svc.list_subscriptions(chat_id)
    assert len(subs) == 1
    assert subs[0].channel_name == "Cool Channel"
    await svc.update_last_item(sub.sub_id, "vid2")
    assert (await svc.list_subscriptions(chat_id))[0].last_item_id == "vid2"
    assert await svc.remove_subscription(chat_id, str(sub.sub_id)) is True
    assert await svc.list_subscriptions(chat_id) == []
    svc.close()


@pytest.mark.asyncio
async def test_inline_cached_url_delivery():
    cached = CachedMedia(
        cache_key="tiktok:12345",
        media_type="video",
        file_id="BAACAgIAAxkBAA_CACHED_VID",
        caption="Cool TikTok",
        extra_data={},
        created_at=time.time(),
    )
    iq = InlineQuery(
        id="iq_url_1",
        from_user=User(id=1, is_bot=False, first_name="Illya"),
        query="https://www.tiktok.com/@u/video/12345",
        offset="",
    )
    with (
        patch("services.cache.get_canonical_cache_key", new=AsyncMock(return_value="tiktok:12345")),
        patch("handlers.dice.bot.media_cache.get", new=AsyncMock(return_value=cached)),
        patch.object(InlineQuery, "answer", new=AsyncMock()) as mock_answer,
    ):
        await inline_dice_handler(iq)
        mock_answer.assert_awaited_once()
        results = mock_answer.call_args.kwargs["results"]
        assert len(results) == 1
        assert isinstance(results[0], InlineQueryResultCachedVideo)
        assert results[0].video_file_id == "BAACAgIAAxkBAA_CACHED_VID"
