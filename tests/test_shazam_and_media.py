from __future__ import annotations

import datetime
import io
import json
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.filters import CommandObject
from aiogram.types import Chat, Message, User
from PIL import Image

from handlers.shazam import shazam_command_handler
from services.media.shazam import (
    _parse_shazam_response,
    format_shazam_track_html,
    identify_track_from_bytes,
    parse_timestamp_arg,
    search_tracks_by_query,
)
from services.munito import AI_TOOLS, MunitoAIService
from utils.telegram_media import _compute_video_chunk_plan, _stitch_frames_grid


def test_ai_tools_includes_identify_music():
    names = {t["function"]["name"] for t in AI_TOOLS}
    assert "identify_music" in names


def test_parse_shazam_response_extracts_metadata():
    raw = {
        "track": {
            "title": "Sandstorm",
            "subtitle": "Darude",
            "url": "https://www.shazam.com/track/12345",
            "genres": {"primary": "Electronic"},
            "images": {"coverarthq": "https://cdn.example.com/cover.jpg"},
            "sections": [
                {
                    "type": "SONG",
                    "metadata": [
                        {"title": "Album", "text": "Before the Storm"},
                        {"title": "Released", "text": "1999"},
                    ],
                },
                {"type": "LYRICS", "text": ["Du du du du du", "Du du du du"]},
            ],
        }
    }
    parsed = _parse_shazam_response(raw)
    assert parsed is not None
    assert parsed["matched"] is True
    assert parsed["title"] == "Sandstorm"
    assert parsed["artist"] == "Darude"
    assert parsed["album"] == "Before the Storm"
    assert parsed["year"] == "1999"
    assert parsed["genre"] == "Electronic"
    assert parsed["cover_url"] == "https://cdn.example.com/cover.jpg"
    assert "Du du du" in parsed["lyrics_snippet"]

    assert _parse_shazam_response({}) is None


@pytest.mark.asyncio
async def test_identify_track_retries_middle_of_long_clip():
    fake_shazam = AsyncMock()
    fake_shazam.recognize = AsyncMock(
        side_effect=[
            {},  # Intro silence / talking -> no match
            {"track": {"title": "Nightcall", "subtitle": "Kavinsky"}},
        ]
    )

    with (
        patch("services.media.shazam.Shazam", return_value=fake_shazam),
        patch(
            "services.media.shazam._slice_audio_clip_sync",
            side_effect=[(b"clip1", 30.0), (b"clip2", 30.0)],
        ),
    ):
        res = await identify_track_from_bytes(b"fake_audio_bytes")

    assert res["matched"] is True
    assert res["title"] == "Nightcall"
    assert res["artist"] == "Kavinsky"
    assert "matched_at_seconds" in res
    assert fake_shazam.recognize.await_count == 2


@pytest.mark.asyncio
async def test_munito_executes_identify_music_tool():
    svc = MunitoAIService(api_key="test-key", db_path=":memory:")
    messages: list[dict] = []

    with patch(
        "services.ai.tools.identify_track_from_bytes",
        new=AsyncMock(return_value={"matched": True, "title": "Resonance", "artist": "HOME"}),
    ):
        await svc._execute_tool_calls(
            [
                {
                    "id": "call_shazam_1",
                    "function": {"name": "identify_music", "arguments": json.dumps({})},
                }
            ],
            messages,
            chat_id=-1001,
            input_audio_bytes=b"fake_mp3_data",
        )

    assert len(messages) == 1
    assert messages[0]["name"] == "identify_music"
    out = json.loads(messages[0]["content"])
    assert out["matched"] is True
    assert out["title"] == "Resonance"

    # Without audio bytes -> clean error
    messages2: list[dict] = []
    await svc._execute_tool_calls(
        [{"id": "call_shazam_2", "function": {"name": "identify_music", "arguments": "{}"}}],
        messages2,
        chat_id=-1001,
        input_audio_bytes=None,
    )
    out2 = json.loads(messages2[0]["content"])
    assert out2["matched"] is False
    assert "No audio" in out2["error"]
    svc.close()


def test_stitch_frames_grid_supports_9_and_12_timestamped_frames():
    frames_9 = [Image.new("RGB", (160, 90), color=(i * 25, 100, 150)) for i in range(9)]
    grid_9 = _stitch_frames_grid(frames_9, tile_width=200, timestamps=[i * 1.5 for i in range(9)])
    assert grid_9 is not None
    with Image.open(io.BytesIO(grid_9)) as im9:
        # 3x3 layout -> width ~= 3*200 + 4*4 = 616
        assert im9.width >= 600

    frames_12 = [Image.new("RGB", (160, 90), color=(i * 20, 80, 120)) for i in range(12)]
    grid_12 = _stitch_frames_grid(
        frames_12, tile_width=200, timestamps=[i * 2.0 for i in range(12)]
    )
    assert grid_12 is not None
    with Image.open(io.BytesIO(grid_12)) as im12:
        # 4x3 layout -> width ~= 4*200 + 5*4 = 820
        assert im12.width >= 800


def test_parse_timestamp_arg_and_format_html():
    assert parse_timestamp_arg("0:20") == 20.0
    assert parse_timestamp_arg("1:05") == 65.0
    assert parse_timestamp_arg("15") == 15.0
    assert parse_timestamp_arg("12.5s") == 12.5
    assert parse_timestamp_arg("Darude Sandstorm") is None

    card = format_shazam_track_html(
        {
            "title": "Nightcall",
            "artist": "Kavinsky",
            "album": "OutRun",
            "year": "2010",
            "genre": "Electronic",
            "shazam_url": "https://www.shazam.com/track/999",
        }
    )
    assert "Kavinsky — Nightcall" in card
    assert "OutRun" in card
    assert "shazam.com" not in card


@pytest.mark.asyncio
async def test_search_tracks_by_query_and_shazam_command():
    fake_shazam = AsyncMock()
    fake_shazam.search_tracks_via_itunes = AsyncMock(
        return_value=[
            {
                "title": "Nightcall",
                "subtitle": "Kavinsky",
                "url": "https://www.shazam.com/track/999",
            }
        ]
    )
    with patch("services.media.shazam.Shazam", return_value=fake_shazam):
        res = await search_tracks_by_query("Kavinsky Nightcall", limit=3)

    assert res["matched"] is True
    assert res["result_count"] == 1
    assert res["tracks"][0]["title"] == "Nightcall"

    # Test `/track Kavinsky Nightcall` directly downloads and sends MP3
    fake_bot = AsyncMock()
    msg = Message(
        message_id=10,
        date=datetime.datetime.now(datetime.UTC),
        chat=Chat(id=-1001, type="supergroup", title="Test"),
        from_user=User(id=1, is_bot=False, first_name="Illya"),
        text="/track Kavinsky Nightcall",
    ).as_(fake_bot)

    fake_audio = {
        "bytes": b"ID3fake-mp3",
        "filename": "Kavinsky - Nightcall.mp3",
        "title": "Nightcall",
        "performer": "Kavinsky",
        "duration": 258,
        "thumbnail_bytes": None,
    }

    with (
        patch("handlers.shazam.search_tracks_by_query", new=AsyncMock(return_value=res)),
        patch(
            "handlers.shazam.bot.munito_service.web_tools.search_and_download_audio",
            new=AsyncMock(return_value=({"status": "attached"}, fake_audio)),
        ),
        patch.object(Message, "reply_audio", new_callable=AsyncMock) as mock_reply_audio,
    ):
        await shazam_command_handler(
            msg, CommandObject(prefix="/", command="track", args="Kavinsky Nightcall")
        )
        assert mock_reply_audio.await_count == 1
        kwargs = mock_reply_audio.await_args.kwargs
        assert "Kavinsky — Nightcall" in kwargs["caption"]
        assert kwargs["title"] == "Nightcall"
        assert kwargs["performer"] == "Kavinsky"


def test_compute_video_chunk_plan_scales_with_duration():
    assert _compute_video_chunk_plan(10.0) == (1, 9)
    assert _compute_video_chunk_plan(25.0) == (2, 9)
    assert _compute_video_chunk_plan(60.0) == (3, 9)
    assert _compute_video_chunk_plan(150.0) == (4, 9)


@pytest.mark.asyncio
async def test_munito_transcribe_audio_and_multi_image_vision():
    svc = MunitoAIService(api_key="test-key", db_path=":memory:")

    class _MockSTTResp:
        status = 200

        async def json(self, content_type=None):
            return {"text": "Привет, это тест транскрипции видео"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _MockSTTSession:
        def post(self, *args, **kwargs):
            return _MockSTTResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    with patch("services.munito.aiohttp.ClientSession", return_value=_MockSTTSession()):
        transcript = await svc.transcribe_audio(b"fake_mp3_bytes", filename="video_audio.mp3")
    assert transcript == "Привет, это тест транскрипции видео"

    # Verify extra_images sends multiple image_url blocks in Vision payload
    captured_payloads: list[dict] = []

    class _MockChatResp:
        status = 200

        async def json(self, content_type=None):
            return {
                "choices": [{"message": {"role": "assistant", "content": "Вижу оба чанка!"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _MockChatSession:
        def post(self, url, **kwargs):
            captured_payloads.append(kwargs.get("json") or {})
            return _MockChatResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    with patch("aiohttp.ClientSession", return_value=_MockChatSession()):
        reply = await svc.generate_reply(
            prompt="Что в видео?",
            image_bytes=b"\xff\xd8chunk1",
            extra_images=[b"\xff\xd8chunk2", b"\xff\xd8chunk3"],
        )

    assert reply == "Вижу оба чанка!"
    user_msg = captured_payloads[0]["messages"][-1]["content"]
    img_blocks = [b for b in user_msg if b.get("type") == "image_url"]
    assert len(img_blocks) == 3
    svc.close()


@pytest.mark.asyncio
async def test_munito_pooled_session_reuse_and_aclose():
    import aiohttp

    svc = MunitoAIService(api_key="test-key", db_path=":memory:")
    svc._force_pool_in_tests = True
    try:
        timeout = aiohttp.ClientTimeout(total=10.0)
        async with svc._client_session(timeout) as s1:
            async with svc._client_session(timeout) as s2:
                assert s1 is s2
                assert not s1.closed
        await svc.aclose()
        assert svc._http_session is None
        assert s1.closed
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_extract_message_media_multi_throttles_ffmpeg_via_worker_limiter():
    import contextlib
    from types import SimpleNamespace

    from utils.telegram_media import extract_message_media_multi

    acquired = {"count": 0}

    class _FakeLimiter:
        @contextlib.asynccontextmanager
        async def acquire_transcode(self):
            acquired["count"] += 1
            yield 1

    fake_video = SimpleNamespace(file_id="vid_123", file_size=2048, thumbnail=None)
    fake_msg = SimpleNamespace(
        photo=None,
        audio=None,
        voice=None,
        animation=None,
        video=fake_video,
        video_note=None,
    )

    with (
        patch("bot.worker_limiter", _FakeLimiter()),
        patch(
            "utils.telegram_media.download_telegram_file_id",
            new=AsyncMock(return_value=b"fake_mp4_bytes"),
        ),
        patch(
            "utils.telegram_media.extract_video_storyboards_sync",
            return_value=[b"\xff\xd8grid1"],
        ),
        patch(
            "utils.telegram_media.extract_audio_track_sync",
            return_value=b"fake_mp3",
        ),
    ):
        chunks, note, audio, audio_name = await extract_message_media_multi(
            SimpleNamespace(),  # type: ignore[arg-type]
            fake_msg,  # type: ignore[arg-type]
        )

    assert acquired["count"] == 1
    assert chunks == [b"\xff\xd8grid1"]
    assert audio == b"fake_mp3"
    assert audio_name == "video_audio.mp3"
    assert note is not None and "storyboard" in note
