"""
SQLite persistence mixin for AI per-chat settings, token usage statistics, and dialogue history.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
import time
from dataclasses import replace
from typing import Any

from services.munito_ui import AIChatConfig, AIChatStats, AIChatTurn
from services.voice.avatar_renderer import DEFAULT_AVATAR_ID
from services.voice.tts import DEFAULT_TTS_VOICE


class AIChatStorageMixin:
    """Mixin providing thread-safe SQLite CRUD for AI chat settings, stats, and short-term history."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    default_model: str
    memory_manager: Any
    _config_cache: dict[int, AIChatConfig]
    _stats_cache: dict[int, AIChatStats]

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_chat_settings (
                    chat_id INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    model TEXT NOT NULL DEFAULT 'deepseek-ai/deepseek-v4.1-flash-1017',
                    system_prompt TEXT,
                    reasoning_effort TEXT NOT NULL DEFAULT 'low',
                    context_mode TEXT NOT NULL DEFAULT 'mentions',
                    context_size INTEGER NOT NULL DEFAULT 10,
                    tts_voice TEXT NOT NULL DEFAULT 'uk-UA-OstapNeural',
                    avatar_id TEXT NOT NULL DEFAULT 'elio'
                )
                """
            )
            for col_ddl in (
                "ALTER TABLE ai_chat_settings ADD COLUMN reasoning_effort TEXT NOT NULL DEFAULT 'low'",
                "ALTER TABLE ai_chat_settings ADD COLUMN context_mode TEXT NOT NULL DEFAULT 'mentions'",
                "ALTER TABLE ai_chat_settings ADD COLUMN context_size INTEGER NOT NULL DEFAULT 10",
                "ALTER TABLE ai_chat_settings ADD COLUMN tts_voice TEXT NOT NULL DEFAULT 'uk-UA-OstapNeural'",
                "ALTER TABLE ai_chat_settings ADD COLUMN avatar_id TEXT NOT NULL DEFAULT 'elio'",
            ):
                with contextlib.suppress(sqlite3.OperationalError):
                    self._conn.execute(col_ddl)

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER,
                    user_name TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    has_image INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_history_chat ON ai_chat_history (chat_id, id);"
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_chat_usage (
                    chat_id INTEGER PRIMARY KEY,
                    request_count INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.commit()

    def _sync_get_chat_config(self, chat_id: int) -> AIChatConfig:
        with self._lock:
            if chat_id in self._config_cache:
                return self._config_cache[chat_id]

            cursor = self._conn.cursor()
            cursor.execute(
                "SELECT enabled, model, system_prompt, reasoning_effort, context_mode, context_size, tts_voice, avatar_id "
                "FROM ai_chat_settings WHERE chat_id = ?",
                (chat_id,),
            )
            row = cursor.fetchone()
            if row:
                effort = str(row[3]) if len(row) > 3 and row[3] else "low"
                ctx_mode = str(row[4]) if len(row) > 4 and row[4] else "mentions"
                ctx_size = int(row[5]) if len(row) > 5 and row[5] is not None else 10
                tts_voice = str(row[6]) if len(row) > 6 and row[6] else DEFAULT_TTS_VOICE
                avatar_id = str(row[7]) if len(row) > 7 and row[7] else DEFAULT_AVATAR_ID
                cfg = AIChatConfig(
                    chat_id=chat_id,
                    enabled=bool(row[0]),
                    model=str(row[1]) if row[1] else self.default_model,
                    system_prompt=row[2],
                    reasoning_effort=effort,
                    context_mode=ctx_mode,
                    context_size=ctx_size,
                    tts_voice=tts_voice,
                    avatar_id=avatar_id,
                )
            else:
                cfg = AIChatConfig(
                    chat_id=chat_id,
                    model=self.default_model,
                    reasoning_effort="low",
                    context_mode="mentions",
                    context_size=10,
                    tts_voice=DEFAULT_TTS_VOICE,
                    avatar_id=DEFAULT_AVATAR_ID,
                )
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO ai_chat_settings (
                        chat_id, enabled, model, system_prompt, reasoning_effort, context_mode, context_size, tts_voice, avatar_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chat_id,
                        int(cfg.enabled),
                        cfg.model,
                        cfg.system_prompt,
                        cfg.reasoning_effort,
                        cfg.context_mode,
                        cfg.context_size,
                        cfg.tts_voice,
                        cfg.avatar_id,
                    ),
                )
                self._conn.commit()

            self._config_cache[chat_id] = cfg
            return cfg

    def _sync_update_chat_config(self, chat_id: int, **kwargs: Any) -> AIChatConfig:
        base_cfg = self._sync_get_chat_config(chat_id)
        with self._lock:
            valid_updates = {k: v for k, v in kwargs.items() if hasattr(base_cfg, k)}
            cfg = replace(base_cfg, **valid_updates)

            self._conn.execute(
                """
                INSERT OR REPLACE INTO ai_chat_settings (
                    chat_id, enabled, model, system_prompt, reasoning_effort, context_mode, context_size, tts_voice, avatar_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    int(cfg.enabled),
                    cfg.model,
                    cfg.system_prompt,
                    cfg.reasoning_effort,
                    cfg.context_mode,
                    cfg.context_size,
                    cfg.tts_voice,
                    cfg.avatar_id,
                ),
            )
            self._conn.commit()
            self._config_cache[chat_id] = cfg
            return cfg

    def _sync_get_chat_stats(self, chat_id: int) -> AIChatStats:
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT request_count, prompt_tokens, completion_tokens, total_tokens
                FROM ai_chat_usage WHERE chat_id = ?
                """,
                (chat_id,),
            )
            row = cursor.fetchone()
            if row:
                stats = AIChatStats(
                    chat_id=chat_id,
                    request_count=int(row[0]),
                    prompt_tokens=int(row[1]),
                    completion_tokens=int(row[2]),
                    total_tokens=int(row[3]),
                )
            else:
                stats = AIChatStats(chat_id=chat_id)
            self._stats_cache[chat_id] = stats
            return stats

    def _sync_record_usage(
        self, chat_id: int, prompt_tokens: int, completion_tokens: int, total_tokens: int
    ) -> AIChatStats:
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                INSERT INTO ai_chat_usage (chat_id, request_count, prompt_tokens, completion_tokens, total_tokens)
                VALUES (?, 1, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    request_count = request_count + 1,
                    prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                    completion_tokens = completion_tokens + excluded.completion_tokens,
                    total_tokens = total_tokens + excluded.total_tokens
                """,
                (chat_id, prompt_tokens, completion_tokens, total_tokens),
            )
            self._conn.commit()
            self._stats_cache.pop(chat_id, None)

        return self._sync_get_chat_stats(chat_id)

    def _sync_reset_chat_stats(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM ai_chat_usage WHERE chat_id = ?", (chat_id,))
            self._conn.commit()
            self._stats_cache.pop(chat_id, None)

    def _sync_record_turn(
        self,
        chat_id: int,
        role: str,
        content: str,
        user_id: int | None = None,
        user_name: str | None = None,
        has_image: bool = False,
    ) -> None:
        """Record a single dialogue turn into ai_chat_history with pruning to 50 entries."""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ai_chat_history (chat_id, user_id, user_name, role, content, has_image, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (chat_id, user_id, user_name, role, content, int(has_image), time.time()),
            )
            self._conn.execute(
                """
                DELETE FROM ai_chat_history
                WHERE chat_id = ? AND id NOT IN (
                    SELECT id FROM ai_chat_history WHERE chat_id = ? ORDER BY id DESC LIMIT 50
                )
                """,
                (chat_id, chat_id),
            )
            self._conn.commit()

        if role == "user":
            self.memory_manager.ingest_passive_turn(
                chat_id=chat_id,
                user_name=user_name,
                user_id=user_id,
                content=content,
            )

    def _sync_get_chat_history(self, chat_id: int, limit: int = 10) -> list[AIChatTurn]:
        """Fetch the most recent turns for a chat in chronological order."""
        if limit <= 0:
            return []
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT id, chat_id, user_id, user_name, role, content, has_image, created_at
                FROM ai_chat_history
                WHERE chat_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, limit),
            )
            rows = cursor.fetchall()
            return [
                AIChatTurn(
                    id=row[0],
                    chat_id=row[1],
                    user_id=row[2],
                    user_name=row[3],
                    role=row[4],
                    content=row[5],
                    has_image=bool(row[6]),
                    created_at=row[7],
                )
                for row in reversed(rows)
            ]

    def _sync_get_history_count(self, chat_id: int) -> int:
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM ai_chat_history WHERE chat_id = ?",
                (chat_id,),
            )
            row = cursor.fetchone()
            return int(row[0]) if row else 0

    def _sync_clear_chat_history(self, chat_id: int) -> int:
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute("DELETE FROM ai_chat_history WHERE chat_id = ?", (chat_id,))
            deleted = cursor.rowcount
            self._conn.commit()
            return deleted

    async def get_chat_config(self, chat_id: int) -> AIChatConfig:
        return await asyncio.to_thread(self._sync_get_chat_config, chat_id)

    async def update_chat_config(self, chat_id: int, **kwargs: Any) -> AIChatConfig:
        return await asyncio.to_thread(self._sync_update_chat_config, chat_id, **kwargs)

    async def get_chat_stats(self, chat_id: int) -> AIChatStats:
        return await asyncio.to_thread(self._sync_get_chat_stats, chat_id)

    async def record_usage(
        self, chat_id: int, prompt_tokens: int, completion_tokens: int, total_tokens: int
    ) -> AIChatStats:
        return await asyncio.to_thread(
            self._sync_record_usage, chat_id, prompt_tokens, completion_tokens, total_tokens
        )

    async def reset_chat_stats(self, chat_id: int) -> None:
        await asyncio.to_thread(self._sync_reset_chat_stats, chat_id)

    async def record_turn(
        self,
        chat_id: int,
        role: str,
        content: str,
        user_id: int | None = None,
        user_name: str | None = None,
        has_image: bool = False,
    ) -> None:
        await asyncio.to_thread(
            self._sync_record_turn,
            chat_id,
            role,
            content,
            user_id,
            user_name,
            has_image,
        )

    async def get_chat_history(self, chat_id: int, limit: int = 10) -> list[AIChatTurn]:
        return await asyncio.to_thread(self._sync_get_chat_history, chat_id, limit)

    async def get_history_count(self, chat_id: int) -> int:
        return await asyncio.to_thread(self._sync_get_history_count, chat_id)

    async def clear_chat_history(self, chat_id: int) -> int:
        return await asyncio.to_thread(self._sync_clear_chat_history, chat_id)
