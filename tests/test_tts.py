from __future__ import annotations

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
from services.tts import DEFAULT_TTS_VOICE, TTS_VOICES, clean_tts_text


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
