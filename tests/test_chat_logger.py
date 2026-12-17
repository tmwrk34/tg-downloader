from __future__ import annotations

import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.filters import CommandObject
from aiogram.types import Chat, Message, User

from handlers.logs import logs_command_handler
from services.chat_logger import ChatLoggerService


def test_chat_logger_writes_isolated_per_chat_logs_and_filters(tmp_path: Path):
    svc = ChatLoggerService(log_dir=tmp_path, tracked_chat_ids={-1001})

    svc.log_heard(-1001, "Illya", "привіт, тестуємо логи", media_kind="photo")
    svc.log_mention(-1001, "Illya", "зроби 3д модель", has_image=True)
    svc.log_tool(
        -1001,
        "run_python",
        {"code": "print(1/0)"},
        {"ok": False, "stderr": "ZeroDivisionError: division by zero"},
    )
    svc.log_error(-1001, "AI generation failed", RuntimeError("HTTP 503"))
    svc.log_reply(-1001, "Готово!", images=1, files=1)

    # Untracked chat should not create a log file
    svc.log_heard(-9999, "Other", "ignored")
    assert not svc.get_log_file_path(-9999).exists()

    lines = svc.get_recent_lines(-1001, limit=20)
    assert len(lines) == 5
    assert "[HEARD]" in lines[0]
    assert "media=photo" in lines[0]
    assert "[MENTION]" in lines[1]
    assert "vision=yes" in lines[1]
    assert "[WARN] [TOOL]" in lines[2]
    assert "ZeroDivisionError" in lines[2]
    assert "[ERROR] [ERROR]" in lines[3]
    assert "[REPLY]" in lines[4]
    assert "images=1, files=1" in lines[4]

    err_lines = svc.get_recent_lines(-1001, limit=20, errors_only=True)
    assert len(err_lines) == 2

    stats = svc.get_log_stats(-1001)
    assert stats["exists"] is True
    assert stats["total_lines"] == 5
    assert stats["error_lines"] == 2

    assert svc.clear_chat_log(-1001) is True
    assert svc.get_recent_lines(-1001) == []
    svc.close()


@pytest.mark.asyncio
async def test_chat_logger_send_error_alert_respects_cooldown_and_self_chat(tmp_path: Path):
    svc = ChatLoggerService(log_dir=tmp_path, alert_chat_id=777)
    fake_bot = AsyncMock()

    # Should NOT alert when source_chat_id == alert_chat_id
    await svc.send_error_alert(fake_bot, 777, "Private", "self error")
    fake_bot.send_message.assert_not_called()

    # First group error alerts
    await svc.send_error_alert(fake_bot, -1001, "Taverna", "HTTP 503 overloaded")
    assert fake_bot.send_message.call_count == 1
    sent_chat_id, sent_text = fake_bot.send_message.call_args[0]
    assert sent_chat_id == 777
    assert "Taverna" in sent_text
    assert "HTTP 503" in sent_text

    # Immediate second alert from same chat is rate-limited
    await svc.send_error_alert(fake_bot, -1001, "Taverna", "HTTP 503 again")
    assert fake_bot.send_message.call_count == 1
    svc.close()


@pytest.mark.asyncio
async def test_logs_command_handler_views_and_clears(tmp_path: Path):
    svc = ChatLoggerService(log_dir=tmp_path)
    chat_id = -100555
    svc.log_mention(chat_id, "Illya", "test prompt")
    svc.log_error(chat_id, "sandbox", "timeout")

    fake_bot = AsyncMock()
    msg = Message(
        message_id=1,
        date=datetime.datetime.now(datetime.UTC),
        chat=Chat(id=chat_id, type="supergroup", title="Test Chat"),
        from_user=User(id=123, is_bot=False, first_name="Admin"),
        text="/logs",
    ).as_(fake_bot)

    with (
        patch("handlers.logs.is_chat_admin", new=AsyncMock(return_value=True)),
        patch("handlers.logs.bot.chat_logger", svc),
        patch("handlers.logs.safe_reply", new=AsyncMock()) as mock_reply,
    ):
        await logs_command_handler(msg, CommandObject(prefix="/", command="logs", args=""))
        assert mock_reply.await_count == 1
        out_html = mock_reply.await_args[0][1]
        assert "test prompt" in out_html
        assert "timeout" in out_html

        await logs_command_handler(msg, CommandObject(prefix="/", command="logs", args="errors"))
        out_err_html = mock_reply.await_args[0][1]
        assert "timeout" in out_err_html
        assert "test prompt" not in out_err_html

        await logs_command_handler(msg, CommandObject(prefix="/", command="logs", args="clear"))
        assert svc.get_recent_lines(chat_id) == []

    svc.close()
