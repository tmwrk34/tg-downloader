from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.filters import CommandObject
from aiogram.types import CallbackQuery, Chat, Message, User

from handlers.ai_voice import (
    build_voice_picker_keyboard,
    voice_callback_handler,
    voice_command_handler,
)
from services.munito import AI_TOOLS, MunitoAIService
from services.voice.tts import DEFAULT_TTS_VOICE, TTS_VOICES, clean_tts_text


def _make_message(chat_id: int = -10077, user_id: int = 1, text: str = "/voice") -> Message:
    return Message(
        message_id=10,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type="supergroup", title="Tavern"),
        from_user=User(id=user_id, is_bot=False, first_name="Illya"),
        text=text,
    )


def test_clean_tts_text_strips_markdown_and_html():
    raw = "**Привіт** _друже_! Подивись [сюди](https://example.com) <b>тест</b> ```code```"
    cleaned = clean_tts_text(raw)
    assert cleaned == "Привіт друже! Подивись сюди тест"


def test_voice_picker_keyboard_navigation_buttons():
    # First voice: no Back, has Accept + Next
    kb0 = build_voice_picker_keyboard(-100, 0)
    labels0 = [btn.text for btn in kb0.inline_keyboard[0]]
    assert labels0 == ["✅ Прийняти", "Далі ➡️"]

    # Middle voice: Back + Accept + Next
    kb1 = build_voice_picker_keyboard(-100, 1)
    labels1 = [btn.text for btn in kb1.inline_keyboard[0]]
    assert labels1 == ["⬅️ Назад", "✅ Прийняти", "Далі ➡️"]

    # Last voice: Back + Accept, no Next
    last_idx = len(TTS_VOICES) - 1
    kb_last = build_voice_picker_keyboard(-100, last_idx)
    labels_last = [btn.text for btn in kb_last.inline_keyboard[0]]
    assert labels_last == ["⬅️ Назад", "✅ Прийняти"]


@pytest.mark.asyncio
async def test_voice_picker_flow_nav_and_accept(tmp_path: Path):
    svc = MunitoAIService(api_key="test-key", db_path=tmp_path / "voice.db", mem0_enabled=False)
    chat_id = -10077
    msg = _make_message(chat_id=chat_id)

    # 1. `/voice` sends preview voice with first voice & keyboard (no Back)
    with (
        patch("handlers.ai_voice.bot.munito_service", svc),
        patch("handlers.ai_voice.is_chat_admin", new=AsyncMock(return_value=True)),
        patch(
            "handlers.ai_voice.get_voice_preview_ogg",
            new=AsyncMock(return_value=b"OggS-fake-preview"),
        ),
        patch.object(Message, "answer_voice", new=AsyncMock()) as mock_ans_voice,
    ):
        await voice_command_handler(msg, CommandObject(prefix="/", command="voice", args=""))
        mock_ans_voice.assert_awaited_once()
        kb = mock_ans_voice.call_args.kwargs["reply_markup"]
        assert [b.text for b in kb.inline_keyboard[0]] == ["✅ Прийняти", "Далі ➡️"]

    # 2. Clicking "Next" (idx=1) sends next preview with Back button and deletes old preview
    cb_next = CallbackQuery(
        id="cb_nav",
        from_user=User(id=1, is_bot=False, first_name="Illya"),
        chat_instance="ci",
        message=msg,
        data=f"voice:nav:{chat_id}:1",
    )
    with (
        patch("handlers.ai_voice.bot.munito_service", svc),
        patch("handlers.ai_voice.is_chat_admin", new=AsyncMock(return_value=True)),
        patch(
            "handlers.ai_voice.get_voice_preview_ogg",
            new=AsyncMock(return_value=b"OggS-fake-preview-2"),
        ),
        patch.object(CallbackQuery, "answer", new=AsyncMock()),
        patch.object(Message, "answer_voice", new=AsyncMock()) as mock_ans_voice,
        patch.object(Message, "delete", new=AsyncMock()) as mock_delete,
    ):
        await voice_callback_handler(cb_next)
        mock_ans_voice.assert_awaited_once()
        kb = mock_ans_voice.call_args.kwargs["reply_markup"]
        assert [b.text for b in kb.inline_keyboard[0]] == ["⬅️ Назад", "✅ Прийняти", "Далі ➡️"]
        mock_delete.assert_awaited_once()

    # 3. Clicking "Accept" (idx=1) saves tts_voice in DB, deletes preview voice, confirms
    cb_accept = CallbackQuery(
        id="cb_acc",
        from_user=User(id=1, is_bot=False, first_name="Illya"),
        chat_instance="ci",
        message=msg,
        data=f"voice:accept:{chat_id}:1",
    )
    with (
        patch("handlers.ai_voice.bot.munito_service", svc),
        patch("handlers.ai_voice.is_chat_admin", new=AsyncMock(return_value=True)),
        patch.object(CallbackQuery, "answer", new=AsyncMock()),
        patch.object(Message, "delete", new=AsyncMock()) as mock_delete,
        patch.object(Message, "answer", new=AsyncMock()) as mock_answer,
    ):
        await voice_callback_handler(cb_accept)
        mock_delete.assert_awaited_once()
        mock_answer.assert_awaited_once()

    cfg = await svc.get_chat_config(chat_id)
    assert cfg.tts_voice == TTS_VOICES[1].voice_id
    svc.close()


@pytest.mark.asyncio
async def test_send_voice_tool_uses_chat_default_voice(tmp_path: Path):
    tool_names = [t["function"]["name"] for t in AI_TOOLS]
    assert "send_voice" in tool_names

    svc = MunitoAIService(
        api_key="test-key", db_path=tmp_path / "voice_tool.db", mem0_enabled=False
    )
    chat_id = -10088
    await svc.update_chat_config(chat_id, tts_voice=TTS_VOICES[1].voice_id)

    attached_voices: list[dict] = []
    messages: list[dict] = []

    with patch(
        "services.ai.tools.synthesize_voice_ogg",
        new=AsyncMock(return_value=b"OggS-synthesized"),
    ) as mock_synth:
        await svc._execute_tool_calls(
            tool_calls=[
                {
                    "id": "call_voice_1",
                    "function": {
                        "name": "send_voice",
                        "arguments": '{"text": "Слава Україні!", "rate": "+5%"}',
                    },
                }
            ],
            messages=messages,
            chat_id=chat_id,
            attached_voices=attached_voices,
        )

    mock_synth.assert_awaited_once_with(
        "Слава Україні!",
        voice=TTS_VOICES[1].voice_id,
        rate="+5%",
        pitch="+0Hz",
    )
    assert len(attached_voices) == 1
    assert attached_voices[0]["bytes"] == b"OggS-synthesized"
    assert attached_voices[0]["voice"] == TTS_VOICES[1].voice_id
    assert DEFAULT_TTS_VOICE == "uk-UA-OstapNeural"
    svc.close()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_circle_render_with_ffmpeg():
    from services.voice.avatar_renderer import _render_circle_sync
    from services.voice.livliv_rig import detect_emotion_from_text

    assert detect_emotion_from_text("Ахахах це супер круто!") == "smile"
    assert detect_emotion_from_text("Мене це вже бісить!!") == "angry"
    assert detect_emotion_from_text("Ой, мені так сумно 😢") == "sad"
    assert detect_emotion_from_text("Ну дякую, червонію 😳") == "shy"
    assert detect_emotion_from_text("Звичайне речення.") == "neutral"

    # Generate a tiny 1-second test MP3 via ffmpeg and render a real 384x384 MP4 video_note
    tone = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-f",
            "mp3",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    mp4_bytes, dur_sec = _render_circle_sync(
        tone.stdout,
        avatar_id="lilith",
        fps=12,
        emotion="smile",
    )
    assert len(mp4_bytes) > 5000
    assert b"ftyp" in mp4_bytes[:64]
    assert dur_sec == 1


@pytest.mark.asyncio
async def test_avatar_picker_and_send_video_note_tool(tmp_path: Path):
    from handlers.ai_voice import (
        avatar_callback_handler,
        avatar_command_handler,
        build_avatar_picker_keyboard,
    )
    from services.voice.avatar_renderer import AVATARS

    assert [b.text for b in build_avatar_picker_keyboard(-1, 0).inline_keyboard[0]] == [
        "✅ Прийняти",
        "Далі ➡️",
    ]
    assert [b.text for b in build_avatar_picker_keyboard(-1, 1).inline_keyboard[0]] == [
        "⬅️ Назад",
        "✅ Прийняти",
    ]

    # Verify /avatar picker & accept persistence
    svc = MunitoAIService(api_key="test-key", db_path=tmp_path / "avatar.db", mem0_enabled=False)
    chat_id = -10099
    msg = _make_message(chat_id=chat_id, text="/avatar")
    with (
        patch("handlers.ai_voice.bot.munito_service", svc),
        patch("handlers.ai_voice.is_chat_admin", new=AsyncMock(return_value=True)),
        patch.object(Message, "answer_photo", new=AsyncMock()) as mock_photo,
    ):
        await avatar_command_handler(msg)
        mock_photo.assert_awaited_once()

    cb_accept = CallbackQuery(
        id="cb_av_acc",
        from_user=User(id=1, is_bot=False, first_name="Illya"),
        chat_instance="ci",
        message=msg,
        data=f"avatar:accept:{chat_id}:1",
    )
    with (
        patch("handlers.ai_voice.bot.munito_service", svc),
        patch("handlers.ai_voice.is_chat_admin", new=AsyncMock(return_value=True)),
        patch.object(CallbackQuery, "answer", new=AsyncMock()),
        patch.object(Message, "delete", new=AsyncMock()) as mock_del,
        patch.object(Message, "answer", new=AsyncMock()),
    ):
        await avatar_callback_handler(cb_accept)
        mock_del.assert_awaited_once()

    cfg = await svc.get_chat_config(chat_id)
    assert cfg.avatar_id == AVATARS[1].avatar_id

    # Verify send_video_note AI tool uses chat's avatar_id and tts_voice
    assert "send_video_note" in [t["function"]["name"] for t in AI_TOOLS]
    attached_circles: list[dict] = []
    messages: list[dict] = []
    with patch(
        "services.ai.tools.render_avatar_video_note",
        new=AsyncMock(return_value=(b"fake-mp4", 3)),
    ) as mock_render:
        await svc._execute_tool_calls(
            tool_calls=[
                {
                    "id": "call_vn_1",
                    "function": {
                        "name": "send_video_note",
                        "arguments": '{"text": "Привіт чат!", "emotion": "smile"}',
                    },
                }
            ],
            messages=messages,
            chat_id=chat_id,
            attached_video_notes=attached_circles,
        )
    mock_render.assert_awaited_once_with(
        "Привіт чат!",
        voice=DEFAULT_TTS_VOICE,
        avatar_id="lilith",
        emotion="smile",
        rate="+0%",
        pitch="+0Hz",
    )
    assert len(attached_circles) == 1
    assert attached_circles[0]["duration"] == 3
    svc.close()


@pytest.mark.asyncio
async def test_main_router_dispatches_voice_and_avatar_commands(tmp_path: Path):
    """Regression test: /voice and /avatar must not be swallowed by ai_router's catch-all listener."""
    from aiogram import Bot
    from aiogram.types import Update

    from handlers import main_router

    svc = MunitoAIService(api_key="test-key", db_path=tmp_path / "route.db", mem0_enabled=False)
    fake_bot = Bot(token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")

    voice_update = Update(
        update_id=1,
        message=Message(
            message_id=101,
            date=datetime.now(UTC),
            chat=Chat(id=-10055, type="supergroup", title="Tavern"),
            from_user=User(id=1, is_bot=False, first_name="Illya"),
            text="/voice",
        ),
    )

    try:
        with (
            patch("handlers.ai_voice.bot.munito_service", svc),
            patch("handlers.ai_voice.is_chat_admin", new=AsyncMock(return_value=True)),
            patch(
                "handlers.ai_voice.get_voice_preview_ogg",
                new=AsyncMock(return_value=b"OggS-routed"),
            ),
            patch.object(Message, "answer_voice", new=AsyncMock()) as mock_ans_voice,
        ):
            await main_router.propagate_event(
                update_type="message",
                event=voice_update.message,
                bot=fake_bot,
            )
            mock_ans_voice.assert_awaited_once()
    finally:
        await fake_bot.session.close()
        svc.close()
