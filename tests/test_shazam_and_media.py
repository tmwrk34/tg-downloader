from __future__ import annotations

import io
import json
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from services.munito import AI_TOOLS, MunitoAIService
from services.shazam import _parse_shazam_response, identify_track_from_bytes
from utils.telegram_media import _stitch_frames_grid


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
        patch("services.shazam.Shazam", return_value=fake_shazam),
        patch(
            "services.shazam._slice_audio_clip_sync",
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
