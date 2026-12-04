from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.filters import CommandObject
from aiogram.types import Chat, Message, User

from handlers.downloader_extras import cookies_command_handler
from utils.cookies import (
    clear_cookies_file,
    get_cookies_stats,
    parse_netscape_cookies,
    save_cookies_text,
)

IG_COOKIES = (
    "# Netscape HTTP Cookie File\n"
    ".instagram.com\tTRUE\t/\tTRUE\t1999999999\tsessionid\tabc123\n"
    "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t1999999999\tcsrftoken\txyz789\n"
)

YT_COOKIES = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\tyt_sid_1\n"
    "www.youtube.com\tFALSE\t/\tTRUE\t1999999999\tHSID\tyt_hsid_2\n"
)


def test_parse_and_smart_merge_cookies(tmp_path: Path):
    cookie_file = tmp_path / "cookies.txt"

    assert len(parse_netscape_cookies(IG_COOKIES)) == 2
    st1 = save_cookies_text(IG_COOKIES, mode="merge", path=cookie_file)
    assert st1.exists is True
    assert st1.total_cookies == 2
    assert dict(st1.domain_counts)["instagram.com"] == 2
    assert (cookie_file.stat().st_mode & 0o777) == 0o600

    # Uploading YouTube cookies in merge mode preserves Instagram cookies!
    st2 = save_cookies_text(YT_COOKIES, mode="merge", path=cookie_file)
    assert st2.total_cookies == 4
    doms = dict(st2.domain_counts)
    assert doms["instagram.com"] == 2
    assert doms["youtube.com"] == 2

    # Replace mode wipes previous domains
    st3 = save_cookies_text(YT_COOKIES, mode="replace", path=cookie_file)
    assert st3.total_cookies == 2
    assert "instagram.com" not in dict(st3.domain_counts)

    # Invalid file raises ValueError
    with pytest.raises(ValueError):
        save_cookies_text("not a valid cookie file", path=cookie_file)

    assert clear_cookies_file(cookie_file) is True
    assert get_cookies_stats(cookie_file).exists is False


@pytest.mark.asyncio
async def test_cookies_command_blocks_group_chats_and_deletes_message():
    from types import SimpleNamespace

    group_msg = Message(
        message_id=50,
        date=datetime.now(UTC),
        chat=Chat(id=-100123, type="supergroup", title="Tavern"),
        from_user=User(id=1, is_bot=False, first_name="Admin"),
        text="/cookies",
    )
    with (
        patch("handlers.downloader_extras.bot.config", SimpleNamespace(admin_user_ids={1})),
        patch.object(Message, "delete", new=AsyncMock()) as mock_del,
        patch("handlers.downloader_extras.safe_reply", new=AsyncMock()) as mock_reply,
    ):
        await cookies_command_handler(
            group_msg, CommandObject(prefix="/", command="cookies", args="")
        )
        mock_del.assert_awaited_once()
        mock_reply.assert_awaited_once()
        assert "приватні" in mock_reply.call_args.args[1]
