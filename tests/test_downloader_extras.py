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
from services.media.cache import CachedMedia
from services.media.dl_extras import DownloaderExtrasService, format_time_ago_uk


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
        patch(
            "services.media.cache.get_canonical_cache_key",
            new=AsyncMock(return_value="tiktok:12345"),
        ),
        patch("handlers.dice.bot.media_cache.get", new=AsyncMock(return_value=cached)),
        patch.object(InlineQuery, "answer", new=AsyncMock()) as mock_answer,
    ):
        await inline_dice_handler(iq)
        mock_answer.assert_awaited_once()
        results = mock_answer.call_args.kwargs["results"]
        assert len(results) == 1
        assert isinstance(results[0], InlineQueryResultCachedVideo)
        assert results[0].video_file_id == "BAACAgIAAxkBAA_CACHED_VID"


@pytest.mark.asyncio
async def test_reddit_download_accepts_extra_opts_and_returns_valid_gallery(tmp_path: Path):
    from downloader.platforms.reddit import RedditService

    core = MediaDownloaderCore(download_dir=str(tmp_path), cleanup_stale=False)
    svc = RedditService(core)

    # 1. Verify yt-dlp path passes extra_opts (not extra_options)
    fake_media_path = tmp_path / "vid.mp4"
    fake_media_path.write_bytes(b"video")
    with (
        patch.object(
            svc,
            "_resolve_reddit_url",
            new=AsyncMock(return_value="https://www.reddit.com/r/ukraine/comments/abc/test"),
        ),
        patch.object(core, "download", new=AsyncMock()) as mock_core_dl,
    ):
        await svc.download(
            "https://www.reddit.com/r/reddit_ukr/s/4TGTpYR7ps",
            extra_opts={"quiet": True},
        )
        mock_core_dl.assert_awaited_once()
        assert (
            "https://www.reddit.com/r/ukraine/comments/abc/test" == mock_core_dl.call_args.args[0]
        )

    # 2. Verify JSON gallery fallback produces a valid DownloadedMedia that cleans up properly
    class _FakeResp:
        def __init__(self, status: int, json_data=None, raw_bytes: bytes = b""):
            self.status = status
            self._json = json_data
            self._bytes = raw_bytes

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def json(self, content_type=None):
            return self._json

        async def read(self):
            return self._bytes

    class _FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def get(self, url: str, **kwargs):
            if url.endswith(".json"):
                return _FakeResp(
                    200,
                    json_data=[
                        {
                            "data": {
                                "children": [
                                    {
                                        "data": {
                                            "title": "Cool Gallery",
                                            "author": "tester",
                                            "gallery_data": {
                                                "items": [{"media_id": "m1"}, {"media_id": "m2"}]
                                            },
                                            "media_metadata": {
                                                "m1": {"s": {"u": "https://i.redd.it/a.jpg"}},
                                                "m2": {"s": {"u": "https://i.redd.it/b.png"}},
                                            },
                                        }
                                    }
                                ]
                            }
                        }
                    ],
                )
            return _FakeResp(200, raw_bytes=b"imgbytes")

    with (
        patch.object(
            svc,
            "_resolve_reddit_url",
            new=AsyncMock(return_value="https://www.reddit.com/r/ukraine/comments/abc/test"),
        ),
        patch.object(core, "download", new=AsyncMock(side_effect=RuntimeError("no video"))),
        patch("downloader.platforms.reddit.aiohttp.ClientSession", _FakeSession),
    ):
        media = await svc.download("https://www.reddit.com/r/reddit_ukr/s/4TGTpYR7ps")
        assert media.is_gallery is True
        assert len(media.gallery_items) == 2
        assert media.artist == "tester"
        assert media.filesize == 16
        assert media.source_url == "https://www.reddit.com/r/reddit_ukr/s/4TGTpYR7ps"
        assert media.temp_dir is not None and media.temp_dir.exists()
        media.cleanup()
        assert not media.temp_dir.exists()


@pytest.mark.asyncio
async def test_twitter_url_normalization_and_fxtwitter_fallback(tmp_path: Path):
    from downloader.platforms.social import TwitterService

    core = MediaDownloaderCore(download_dir=str(tmp_path), cleanup_stale=False)
    svc = TwitterService(core)

    canon, user, tid = svc.normalize_tweet_url(
        "https://x.com/HansAFNCRranger/status/2130375337036955875/video/1?a=5-PIDtZd4wZ0hGB-pUQ&s=35"
    )
    assert canon == "https://x.com/HansAFNCRranger/status/2130375337036955875"
    assert user == "HansAFNCRranger"
    assert tid == "2130375337036955875"

    canon2, _, _ = svc.normalize_tweet_url("https://vxtwitter.com/alice/status/999")
    assert canon2 == "https://x.com/alice/status/999"

    class _FakeResp:
        def __init__(self, status: int, json_data=None, raw_bytes: bytes = b""):
            self.status = status
            self._json = json_data
            self._bytes = raw_bytes

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def json(self, content_type=None):
            return self._json

        async def read(self):
            return self._bytes

    class _FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def get(self, url: str, **kwargs):
            if "api.fxtwitter.com" in url:
                return _FakeResp(
                    200,
                    json_data={
                        "code": 200,
                        "tweet": {
                            "text": "Photo tweet",
                            "author": {"name": "Hans"},
                            "media": {
                                "all": [
                                    {"type": "photo", "url": "https://pbs.twimg.com/media/1.jpg"}
                                ]
                            },
                        },
                    },
                )
            return _FakeResp(200, raw_bytes=b"jpegdata")

    with (
        patch.object(
            core,
            "download",
            new=AsyncMock(
                side_effect=RuntimeError(
                    "ERROR: [twitter] 2130375337036955875: Media #1 is not a video"
                )
            ),
        ),
        patch("downloader.platforms.social.aiohttp.ClientSession", _FakeSession),
    ):
        media = await svc.download(
            "https://x.com/HansAFNCRranger/status/2130375337036955875/video/1?a=5-PIDtZd4wZ0hGB-pUQ&s=35"
        )
        assert media.is_gallery is False
        assert media.filepath.suffix == ".jpg"
        assert media.title == "Photo tweet"
        assert media.artist == "Hans"
        assert media.filesize == 8
        media.cleanup()


@pytest.mark.asyncio
async def test_vimeo_retries_via_player_embed_on_login_error(tmp_path: Path):
    from downloader.platforms.video_hosts import VimeoService

    core = MediaDownloaderCore(download_dir=str(tmp_path), cleanup_stale=False)
    svc = VimeoService(core)

    calls: list[tuple[str, dict | None]] = []

    async def _fake_download(url: str, custom_opts=None):
        calls.append((url, custom_opts))
        if "player.vimeo.com" not in url:
            raise RuntimeError("The web client only works when logged-in.")
        p = tmp_path / "vimeo.mp4"
        p.write_bytes(b"mp4")
        from downloader.models import DownloadedMedia

        return DownloadedMedia(filepath=p, title="Vimeo", filesize=3)

    with patch.object(core, "download", side_effect=_fake_download):
        media = await svc.download("https://vimeo.com/76979871")
        assert media.title == "Vimeo"
        assert len(calls) == 2
        assert calls[1][0] == "https://player.vimeo.com/video/76979871"
        assert calls[1][1]["http_headers"]["Referer"] == "https://vimeo.com/"


@pytest.mark.asyncio
async def test_download_telegram_file_to_path_copies_local_bot_api_file(tmp_path: Path):
    from types import SimpleNamespace

    from utils.telegram_media import download_telegram_file_to_path

    local_src = tmp_path / "file_65.mp4"
    local_src.write_bytes(b"fake_video_bytes")
    dest = tmp_path / "copied.mp4"

    fake_bot = SimpleNamespace(
        get_file=AsyncMock(return_value=SimpleNamespace(file_path=str(local_src))),
        download=AsyncMock(side_effect=AssertionError("Should not HTTP-download local file")),
        token="123:ABC",
    )
    ok = await download_telegram_file_to_path(fake_bot, "file_id_123", dest)
    assert ok is True
    assert dest.read_bytes() == b"fake_video_bytes"


@pytest.mark.asyncio
async def test_poll_subscriptions_tiktok_auto_sends_video(tmp_path: Path):
    from unittest.mock import MagicMock

    from downloader.models import DownloadedMedia
    from services.media.dl_extras import DownloaderExtrasService
    from services.media.subscriptions import FeedItem, poll_subscriptions_once

    extras = DownloaderExtrasService(db_path=str(tmp_path / "subs.db"))
    try:
        await extras.add_subscription(
            chat_id=-1001,
            platform="tiktok",
            channel_id="@67tsunavohka",
            channel_name="@67tsunavohka",
            feed_url="https://www.tiktok.com/@67tsunavohka",
            last_item_id="old_vid_1",
        )

        video_file = tmp_path / "tiktok_new.mp4"
        video_file.write_bytes(b"fake-mp4-bytes")
        fake_downloaded = DownloadedMedia(
            filepath=video_file,
            title="New Dance",
            filesize=video_file.stat().st_size,
            duration=15.0,
            width=720,
            height=1280,
        )

        fake_service = MagicMock()
        fake_service.download = AsyncMock(return_value=fake_downloaded)
        fake_registry = MagicMock()
        fake_registry.get_service_for_url.return_value = fake_service

        fake_bot = MagicMock()
        fake_bot.send_video = AsyncMock()
        fake_bot.send_message = AsyncMock()

        with patch(
            "services.media.subscriptions.fetch_latest_tiktok_item",
            new=AsyncMock(
                return_value=FeedItem(
                    item_id="new_vid_2",
                    title="New Dance",
                    url="https://www.tiktok.com/@67tsunavohka/video/new_vid_2",
                )
            ),
        ):
            notified = await poll_subscriptions_once(
                fake_bot,
                extras,
                platform_registry=fake_registry,
                max_payload_bytes=50 * 1024 * 1024,
            )

        assert notified == 1
        fake_bot.send_video.assert_awaited_once()
        fake_bot.send_message.assert_not_awaited()
        kwargs = fake_bot.send_video.call_args.kwargs
        assert kwargs["chat_id"] == -1001
        assert "@67tsunavohka" in kwargs["caption"]
        assert "New Dance" in kwargs["caption"]
        assert not video_file.exists()
    finally:
        extras.close()


@pytest.mark.asyncio
async def test_poll_subscriptions_tiktok_falls_back_to_link_on_download_error(tmp_path: Path):
    from unittest.mock import MagicMock

    from services.media.dl_extras import DownloaderExtrasService
    from services.media.subscriptions import FeedItem, poll_subscriptions_once

    extras = DownloaderExtrasService(db_path=str(tmp_path / "subs_fb.db"))
    try:
        await extras.add_subscription(
            chat_id=-1002,
            platform="tiktok",
            channel_id="@creator",
            channel_name="@creator",
            feed_url="https://www.tiktok.com/@creator",
            last_item_id="v1",
        )

        fake_service = MagicMock()
        fake_service.download = AsyncMock(side_effect=RuntimeError("blocked"))
        fake_registry = MagicMock()
        fake_registry.get_service_for_url.return_value = fake_service

        fake_bot = MagicMock()
        fake_bot.send_video = AsyncMock()
        fake_bot.send_message = AsyncMock()

        with patch(
            "services.media.subscriptions.fetch_latest_tiktok_item",
            new=AsyncMock(
                return_value=FeedItem(
                    item_id="v2",
                    title="Clip",
                    url="https://www.tiktok.com/@creator/video/v2",
                )
            ),
        ):
            notified = await poll_subscriptions_once(
                fake_bot,
                extras,
                platform_registry=fake_registry,
            )

        assert notified == 1
        fake_bot.send_video.assert_not_awaited()
        fake_bot.send_message.assert_awaited_once()
        assert (
            "https://www.tiktok.com/@creator/video/v2"
            in fake_bot.send_message.call_args.kwargs["text"]
        )
    finally:
        extras.close()


@pytest.mark.asyncio
async def test_poll_subscriptions_youtube_sends_download_prompt_keyboard(tmp_path: Path):
    from unittest.mock import MagicMock

    from services.media.dl_extras import DownloaderExtrasService
    from services.media.subscriptions import FeedItem, poll_subscriptions_once

    extras = DownloaderExtrasService(db_path=str(tmp_path / "subs_yt.db"))
    try:
        await extras.add_subscription(
            chat_id=-1003,
            platform="youtube",
            channel_id="UC1234567890123456789012",
            channel_name="TechChannel",
            feed_url="https://www.youtube.com/feeds/videos.xml?channel_id=UC1234567890123456789012",
            last_item_id="old11111111",
        )

        fake_bot = MagicMock()
        fake_bot.send_message = AsyncMock()

        with patch(
            "services.media.subscriptions.fetch_latest_youtube_item",
            new=AsyncMock(
                return_value=(
                    "TechChannel",
                    FeedItem(
                        item_id="dQw4w9WgXcQ",
                        title="Big Review",
                        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    ),
                )
            ),
        ):
            notified = await poll_subscriptions_once(fake_bot, extras)

        assert notified == 1
        fake_bot.send_message.assert_awaited_once()
        kwargs = fake_bot.send_message.call_args.kwargs
        assert kwargs["chat_id"] == -1003
        assert "Скачать видео в чат?" in kwargs["text"]
        kb = kwargs["reply_markup"]
        callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        assert "yt:720:dQw4w9WgXcQ" in callbacks
        assert "yt:1080:dQw4w9WgXcQ" in callbacks
        assert "yt:audio:dQw4w9WgXcQ" in callbacks
        assert "yt:sum:dQw4w9WgXcQ" in callbacks
        assert "yt:subs:dQw4w9WgXcQ" in callbacks
    finally:
        extras.close()


def test_youtube_is_music_detection():
    from downloader.platforms.youtube import YouTubeService

    assert YouTubeService.is_music("https://music.youtube.com/watch?v=dQw4w9WgXcQ") is True
    assert YouTubeService.is_music("http://MUSIC.YOUTUBE.COM/watch?v=dQw4w9WgXcQ&si=abc") is True
    assert YouTubeService.is_music("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is False
    assert YouTubeService.is_music("https://youtu.be/dQw4w9WgXcQ") is False


@pytest.mark.asyncio
async def test_media_url_handler_auto_downloads_youtube_music_as_audio(tmp_path: Path):
    from unittest.mock import MagicMock

    import bot as bot_mod
    from downloader.models import DownloadedMedia
    from downloader.platforms.youtube import YouTubeService
    from handlers.downloader import media_url_handler

    url = "https://music.youtube.com/watch?v=dQw4w9WgXcQ&si=test123"
    mp3_file = tmp_path / "song.mp3"
    mp3_file.write_bytes(b"ID3fakeaudio")
    fake_downloaded = DownloadedMedia(
        filepath=mp3_file,
        title="Never Gonna Give You Up",
        artist="Rick Astley",
        track="Never Gonna Give You Up",
        filesize=mp3_file.stat().st_size,
        duration=212.0,
    )

    yt_service = YouTubeService(
        MediaDownloaderCore(download_dir=str(tmp_path), cleanup_stale=False)
    )
    yt_service.download = AsyncMock(return_value=fake_downloaded)  # type: ignore[method-assign]
    yt_service.extract_metadata = AsyncMock(
        side_effect=AssertionError("Should not prompt metadata menu")
    )  # type: ignore[method-assign]

    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()
    status_msg.delete = AsyncMock()

    message = MagicMock()
    message.chat = MagicMock(id=-1009)
    message.from_user = MagicMock(id=42, first_name="Illya")
    message.bot = MagicMock()
    message.bot.send_chat_action = AsyncMock()
    message.react = AsyncMock()
    message.answer = AsyncMock(return_value=status_msg)
    message.reply = AsyncMock(return_value=status_msg)

    fake_registry = MagicMock()
    fake_registry.get_service_by_name.return_value = yt_service

    fake_cache = MagicMock()
    fake_cache.get = AsyncMock(return_value=None)

    send_mock = AsyncMock(return_value=True)

    with (
        patch.object(bot_mod, "platform_registry", fake_registry),
        patch.object(bot_mod, "media_cache", fake_cache),
        patch.object(bot_mod, "send_downloaded_media", send_mock),
        patch("handlers.downloader._check_repeat_guard", new=AsyncMock()),
        patch("handlers.downloader._post_download_hooks", new=AsyncMock()),
    ):
        await media_url_handler(message, url=url, platform="youtube")

    yt_service.extract_metadata.assert_not_awaited()
    yt_service.download.assert_awaited_once()
    call_kwargs = yt_service.download.call_args.kwargs
    assert call_kwargs["extra_opts"]["format"] == "bestaudio/best"
    send_mock.assert_awaited_once()
    assert send_mock.call_args.kwargs["is_audio_only"] is True
    assert send_mock.call_args.kwargs["cache_key"] == "youtube:dQw4w9WgXcQ:audio"
    status_msg.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_sub_list_and_del_subcommands_do_not_subscribe_to_channel():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from handlers.subscriptions import subscribe_command_handler

    msg = AsyncMock()
    msg.chat = SimpleNamespace(id=-100123)
    msg.from_user = SimpleNamespace(id=42)
    msg.bot = AsyncMock()
    msg.reply_to_message = None

    with (
        patch("handlers.subscriptions.is_chat_admin", new=AsyncMock(return_value=True)),
        patch(
            "handlers.subscriptions.resolve_subscription_target", new=AsyncMock()
        ) as mock_resolve,
        patch(
            "handlers.subscriptions.list_subscriptions_command_handler", new=AsyncMock()
        ) as mock_list,
    ):
        await subscribe_command_handler(msg, SimpleNamespace(args="list"))
        mock_list.assert_awaited_once_with(msg)
        mock_resolve.assert_not_awaited()

    with (
        patch("handlers.subscriptions.is_chat_admin", new=AsyncMock(return_value=True)),
        patch(
            "handlers.subscriptions.bot.dl_extras.remove_subscription",
            new=AsyncMock(return_value=True),
        ) as mock_rm,
        patch("handlers.subscriptions.safe_reply", new=AsyncMock()) as mock_reply,
        patch(
            "handlers.subscriptions.resolve_subscription_target", new=AsyncMock()
        ) as mock_resolve,
    ):
        await subscribe_command_handler(msg, SimpleNamespace(args="del 2"))
        mock_rm.assert_awaited_once_with(-100123, "2")
        mock_resolve.assert_not_awaited()
        assert "удалена" in mock_reply.await_args.args[1]
