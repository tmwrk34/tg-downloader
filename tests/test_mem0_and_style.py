from __future__ import annotations

import json
import sqlite3
import threading
from unittest.mock import AsyncMock, patch

import pytest

from services.memory import EMBEDDING_DIM
from services.memory.mem0 import (
    LocalMem0Service,
    _format_chat_scope,
    _format_user_scope,
    _LocalHybridEmbedder,
)
from services.memory.style_profiler import StyleProfilerService, _parse_json_object
from services.munito import AI_TOOLS, MunitoAIService


def test_ai_tools_include_web_search_and_fetch_url():
    names = {t["function"]["name"] for t in AI_TOOLS}
    assert "web_search" in names
    assert "fetch_url" in names
    assert "search_images" in names
    assert "attach_image" in names


def test_parse_json_object_handles_fences_and_plain():
    raw = '```json\n{"style_rules": ["коротко"], "exemplars": ["Илья: норм"]}\n```'
    parsed = _parse_json_object(raw)
    assert parsed == {"style_rules": ["коротко"], "exemplars": ["Илья: норм"]}

    plain = 'Here is result: {"style_rules": ["без точек"], "exemplars": []}'
    assert _parse_json_object(plain) == {"style_rules": ["без точек"], "exemplars": []}
    assert _parse_json_object("not json") is None


def test_style_profiler_persistence_and_xml_block():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    lock = threading.RLock()
    profiler = StyleProfilerService(conn=conn, lock=lock, api_key="test-key", update_interval=5)

    assert profiler.get_profile(-1001) is None
    assert profiler.build_style_context_block(-1001) == ""

    saved = profiler.save_profile(
        chat_id=-1001,
        style_rules=["пишут с маленькой без точек", "короткие подколы про эллипсы"],
        exemplars=["Illya: четки на телефон", "Illya: масивные шары"],
        increment_samples=10,
    )
    assert saved.sample_count == 10

    xml = profiler.build_style_context_block(-1001)
    assert "<chat_style_profile>" in xml
    assert "пишут с маленькой без точек" in xml
    assert "Illya: четки на телефон" in xml

    profiler.clear_profile(-1001)
    assert profiler.get_profile(-1001) is None
    conn.close()


@pytest.mark.asyncio
async def test_style_profiler_refresh_parses_llm_response():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    lock = threading.RLock()
    profiler = StyleProfilerService(conn=conn, lock=lock, api_key="test-key", update_interval=5)

    class _MockResp:
        status = 200

        async def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "style_rules": ["разговорный русский", "без фэнтези-ролеплея"],
                                    "exemplars": ["Illya: ух сука", "Illya: масивные шары"],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _MockSession:
        def post(self, *args, **kwargs):
            return _MockResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    with patch("services.memory.style_profiler.aiohttp.ClientSession", return_value=_MockSession()):
        profile = await profiler.refresh_style_profile(
            -1001, ["Illya: четки на телефон", "Illya: масивные шары"]
        )

    assert profile is not None
    assert "разговорный русский" in profile.style_rules
    assert "Illya: масивные шары" in profile.exemplars
    conn.close()


def test_local_hybrid_embedder_dimensions():
    embedder = _LocalHybridEmbedder()
    vec = embedder.embed("Привіт, тестуємо локальний Qdrant на Raspberry Pi")
    assert len(vec) == EMBEDDING_DIM
    assert all(isinstance(x, float) for x in vec)


def test_mem0_scope_formatting():
    assert _format_user_scope(-100123, 42) == "chat:-100123:user:42"
    assert _format_chat_scope(-100123) == "chat:-100123"


def test_mem0_local_qdrant_initialization_and_direct_add_search(tmp_path):
    """Verify real local Mem0 + embedded Qdrant boots on disk with _LocalHybridEmbedder."""
    svc = LocalMem0Service(
        api_key="test-key",
        base_url="https://api.munito.ai/inference/v1",
        model="deepseek-ai/deepseek-v4.1-flash-1017",
        qdrant_path=tmp_path / "qdrant",
        mem0_dir=tmp_path / "mem0",
        enabled=True,
    )
    mem = svc._get_memory()
    assert mem is not None, f"Mem0 failed to initialize: {svc._init_error}"

    # infer=False bypasses external LLM call while exercising real local Qdrant + local embedder
    svc._sync_add(
        [{"role": "user", "content": "Illya loves testing Telegram bots on Raspberry Pi"}],
        user_id=_format_user_scope(-1001, 77),
        infer=False,
    )
    results = svc._sync_search(
        "Raspberry Pi Telegram bots",
        user_id=_format_user_scope(-1001, 77),
        limit=3,
    )
    assert len(results) >= 1
    assert "Raspberry Pi" in results[0]["memory"]


@pytest.mark.asyncio
async def test_mem0_build_memory_block_combines_user_and_group(tmp_path):
    svc = LocalMem0Service(
        api_key="test-key",
        base_url="https://api.munito.ai/inference/v1",
        model="deepseek-ai/deepseek-v4.1-flash-1017",
        qdrant_path=tmp_path / "qdrant",
        mem0_dir=tmp_path / "mem0",
        enabled=True,
    )

    def _fake_search(query, *, user_id=None, agent_id=None, limit=5):
        if user_id:
            return [{"memory": "Illya writes bots in Python"}]
        if agent_id:
            return [{"memory": "The group jokes about massive spheres from Reddit"}]
        return []

    with patch.object(svc, "_sync_search", side_effect=_fake_search):
        block = await svc.build_memory_block(
            chat_id=-1001,
            query="python reddit",
            user_id=77,
            user_name="Illya",
        )

    assert "<mem0_long_term_memory>" in block
    assert '<personal_facts user="Illya">' in block
    assert "Illya writes bots in Python" in block
    assert "<group_facts>" in block
    assert "massive spheres from Reddit" in block


@pytest.mark.asyncio
async def test_munito_executes_web_search_and_fetch_url_tools():
    svc = MunitoAIService(api_key="test-key", db_path=":memory:")
    messages: list[dict] = []

    with (
        patch.object(
            svc.web_tools,
            "web_search",
            new=AsyncMock(
                return_value={
                    "query": "reddit sideproject",
                    "result_count": 1,
                    "results": [{"title": "SideProject", "url": "https://reddit.com/r/test"}],
                }
            ),
        ),
        patch.object(
            svc.web_tools,
            "fetch_url",
            new=AsyncMock(
                return_value={
                    "url": "https://reddit.com/r/test",
                    "source": "jina_reader",
                    "content": "# Post content",
                }
            ),
        ),
    ):
        await svc._execute_tool_calls(
            [
                {
                    "id": "call_ws",
                    "function": {
                        "name": "web_search",
                        "arguments": json.dumps({"query": "reddit sideproject"}),
                    },
                },
                {
                    "id": "call_fu",
                    "function": {
                        "name": "fetch_url",
                        "arguments": json.dumps({"url": "https://reddit.com/r/test"}),
                    },
                },
            ],
            messages,
            chat_id=-1001,
        )

    assert len(messages) == 2
    assert messages[0]["name"] == "web_search"
    assert "SideProject" in messages[0]["content"]
    assert messages[1]["name"] == "fetch_url"
    assert "Post content" in messages[1]["content"]

    attached: list[dict[str, str]] = []
    await svc._execute_tool_calls(
        [
            {
                "id": "call_img",
                "function": {
                    "name": "attach_image",
                    "arguments": json.dumps(
                        {"url": "https://i.redd.it/example.jpg", "caption": "Check this out"}
                    ),
                },
            }
        ],
        messages,
        chat_id=-1001,
        attached_images=attached,
    )
    assert attached == [{"url": "https://i.redd.it/example.jpg", "caption": "Check this out"}]
    svc.close()


def test_sqlite_wal_service_sets_busy_timeout():
    from services.db_base import SQLiteWALService

    svc = SQLiteWALService(":memory:")
    try:
        row = svc._conn.execute("PRAGMA busy_timeout;").fetchone()
        assert row is not None and row[0] == 5000
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_mem0_aclose_cancels_tasks_and_closes_qdrant():
    import asyncio
    from types import SimpleNamespace

    from services.memory.mem0 import LocalMem0Service

    closed = {"called": False}

    def _close_qdrant():
        closed["called"] = True

    svc = LocalMem0Service(api_key="k", base_url="https://example.com", model="m", enabled=False)
    svc._memory = SimpleNamespace(
        vector_store=SimpleNamespace(client=SimpleNamespace(close=_close_qdrant))
    )

    async def _never_ends():
        await asyncio.sleep(60)

    task = asyncio.create_task(_never_ends())
    svc._track_task(task)
    await svc.aclose()

    assert task.cancelled()
    assert closed["called"] is True
    assert svc._memory is None
    assert not svc._bg_tasks


@pytest.mark.asyncio
async def test_nightly_ytdlp_updater_includes_ytdlp_ejs():
    from utils.maintenance import maybe_update_yt_dlp

    captured_cmd: list[str] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def _fake_exec(*cmd, **kwargs):
        captured_cmd.extend(cmd)
        return _FakeProc()

    with patch("utils.maintenance.asyncio.create_subprocess_exec", side_effect=_fake_exec):
        ok = await maybe_update_yt_dlp()

    assert ok is True
    assert "yt-dlp" in captured_cmd
    assert "yt-dlp-ejs" in captured_cmd


@pytest.mark.asyncio
async def test_mem0_forget_and_score_filter_and_noise_guard(tmp_path):
    from types import SimpleNamespace

    svc = LocalMem0Service(
        api_key="test-key",
        base_url="https://api.munito.ai/inference/v1",
        model="deepseek-ai/deepseek-v4.1-flash-1017",
        qdrant_path=tmp_path / "qdrant",
        mem0_dir=tmp_path / "mem0",
        enabled=True,
    )

    deleted_ids: list[str] = []
    fake_mem = SimpleNamespace(
        search=lambda q, **kw: {
            "results": [
                {"id": "m1", "memory": "Песочница не работает на втором файле", "score": 0.62},
                {"id": "m2", "memory": "Illya loves espresso", "score": 0.12},
            ]
        },
        get_all=lambda **kw: {
            "results": [
                {"id": "m1", "memory": "Песочница не работает на втором файле"},
                {"id": "m3", "memory": "Старая песочница падала"},
            ]
        },
        delete=lambda mid: deleted_ids.append(mid),
    )
    svc._memory = fake_mem

    # Low-score item (0.12 < 0.35) should be excluded from both memory block and search_memories
    block = await svc.build_memory_block(chat_id=-1001, query="песочница", min_score=0.35)
    assert "Песочница не работает" in block
    assert "espresso" not in block

    hits = await svc.search_memories(chat_id=-1001, query="песочница", min_score=0.35)
    assert hits == ["Песочница не работает на втором файле"]

    # Transient error replies must not be buffered into passive or exchange extraction
    assert (
        svc.buffer_passive_message(-1001, 1, "Bot", "❌ AI Error: HTTP 502", batch_size=1) is False
    )

    # forget_memories deletes both semantic & keyword matches from Mem0
    removed = await svc.forget_memories(chat_id=-1001, query="песочница", user_id=77)
    assert "m1" in deleted_ids
    assert "m3" in deleted_ids
    assert any("песочница" in r.lower() for r in removed)
