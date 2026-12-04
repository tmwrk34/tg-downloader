"""
Munito AI Service — Grok-style LLM and Vision assistant via OpenAI-compatible API
with per-chat SQLite configuration, model selection, and token usage tracking.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import sqlite3
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

from services.db_base import SQLiteWALService, resolve_db_path
from services.dice import DiceParser
from services.mem0_memory import LocalMem0Service
from services.memory import (
    HybridMemoryManager,
    MemoryEntry,
    MemoryStats,
    UserDossier,
    is_meaningful_message,
)
from services.munito_ui import (
    AI_TOOLS,
    AVAILABLE_MODELS,
    CONTEXT_MODE_OPTIONS,
    CONTEXT_SIZE_OPTIONS,
    DEFAULT_MODEL,
    REASONING_EFFORT_LEVELS,
    AIChatConfig,
    AIChatStats,
    AIChatTurn,
    build_ai_keyboard,
    format_ai_card,
    format_memory_card,
    get_next_context_mode,
    get_next_context_size,
    get_next_model,
    get_next_reasoning_effort,
    markdown_to_telegram_html,
    split_telegram_message,
)
from services.prompt import (
    DEFAULT_SYSTEM_PROMPT,
    is_custom_prompt_active,
    load_system_prompt,
    reset_system_prompt,
    save_system_prompt,
)
from services.sandbox_client import DEFAULT_PYTHON_SANDBOX_URL, PythonSandboxClient
from services.style_profiler import ChatStyleProfile, StyleProfilerService
from services.web_tools import DEFAULT_SEARXNG_URL, WebToolsService

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS_HARD_CAP = 60
DEFAULT_MAX_TOOL_ROUNDS = 60

VISION_CAPABLE_MODELS = frozenset(
    {
        "deepseek-ai/deepseek-v4.1-flash-1017",
        "qwen/qwen3.8-27b",
        "google/gemma-4-12b",
    }
)

_RESET_UTC_RE = re.compile(r"resets?\s+at\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*UTC", re.IGNORECASE)


def _parse_model_reset_ts(error_body: str) -> tuple[float | None, str | None]:
    """
    Parse a daily/quota reset timestamp from a provider 429 error body, e.g.
    'It resets at 2026-12-05 00:00 UTC.'
    Returns `(epoch_seconds, display_utc_str)` or `(None, None)`.
    """
    match = _RESET_UTC_RE.search(error_body or "")
    if not match:
        return None, None
    raw_dt = match.group(1).strip()
    try:
        dt = datetime.strptime(raw_dt, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        return dt.timestamp(), f"{raw_dt} UTC"
    except ValueError:
        return None, None


class _ModelUnavailableError(RuntimeError):
    """Raised when a specific model returns HTTP 429 (rate limit) or 503 (overloaded)."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        model: str,
        reset_ts: float | None = None,
        reset_label: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.model = model
        self.reset_ts = reset_ts
        self.reset_label = reset_label


def resolve_default_ai_db() -> str:
    """Resolve the default SQLite path for AI assistant, falling back to local dir if data/ is not writable."""
    return resolve_db_path("AI_DB", "ai.db", ".write_test_ai")


class MunitoAIService(SQLiteWALService):
    """Async client for Munito AI OpenAI-compatible chat completions with persistent config."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        base_url: str = "https://api.munito.ai/inference/v1",
        system_prompt: str | None = None,
        timeout_seconds: float = 180.0,
        db_path: str | Path | None = None,
        searxng_url: str | None = None,
        python_sandbox_url: str | None = None,
        mem0_enabled: bool | None = None,
        mem0_qdrant_path: str | Path = "./data/qdrant",
        mem0_dir: str | Path = "./data/mem0",
        max_tool_rounds: int | None = None,
    ) -> None:
        self.api_key = api_key
        self.default_model = model
        clean_base = (base_url or "https://api.munito.ai/inference/v1").strip().rstrip("/")
        if clean_base.endswith("/chat/completions"):
            clean_base = clean_base.removesuffix("/chat/completions").rstrip("/")
        self.base_url = clean_base
        self.system_prompt = system_prompt or load_system_prompt()
        self.timeout_seconds = timeout_seconds
        self.service_tier = (os.getenv("MUNITO_SERVICE_TIER", "flex") or "flex").strip().lower()
        raw_rounds = max_tool_rounds
        if raw_rounds is None:
            env_rounds = os.getenv("MUNITO_MAX_TOOL_ROUNDS")
            if env_rounds and env_rounds.strip().isdigit():
                raw_rounds = int(env_rounds.strip())
            else:
                raw_rounds = DEFAULT_MAX_TOOL_ROUNDS
        self.max_tool_rounds = max(1, min(int(raw_rounds), MAX_TOOL_ROUNDS_HARD_CAP))

        resolved = str(db_path) if db_path is not None else resolve_default_ai_db()
        super().__init__(resolved)
        self._init_db()
        self.memory_manager = HybridMemoryManager(
            conn=self._conn,
            lock=self._lock,
            db_path=resolved,
        )
        self.web_tools = WebToolsService(searxng_url=searxng_url or DEFAULT_SEARXNG_URL)
        self.sandbox_client = PythonSandboxClient(
            sandbox_url=python_sandbox_url or DEFAULT_PYTHON_SANDBOX_URL
        )
        self.style_profiler = StyleProfilerService(
            conn=self._conn,
            lock=self._lock,
            api_key=self.api_key,
            base_url=self.base_url,
            model=self.default_model,
        )
        # Auto-disable on-disk Mem0 during unit tests unless explicitly requested
        use_mem0 = (
            (resolved != ":memory:" and "PYTEST_CURRENT_TEST" not in os.environ)
            if mem0_enabled is None
            else bool(mem0_enabled)
        )
        self.mem0_service = LocalMem0Service(
            api_key=self.api_key,
            base_url=self.base_url,
            model=self.default_model,
            qdrant_path=mem0_qdrant_path,
            mem0_dir=mem0_dir,
            enabled=use_mem0,
        )

        self._config_cache: dict[int, AIChatConfig] = {}
        self._stats_cache: dict[int, AIChatStats] = {}
        self._model_cooldowns: dict[str, tuple[float, str]] = {}
        self._announced_cooldowns: set[tuple[int, str, float]] = set()

    @property
    def model(self) -> str:
        return self.default_model

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    def _on_close(self) -> None:
        self._config_cache.clear()
        self._stats_cache.clear()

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
                    context_size INTEGER NOT NULL DEFAULT 10
                )
                """
            )
            for col_ddl in (
                "ALTER TABLE ai_chat_settings ADD COLUMN reasoning_effort TEXT NOT NULL DEFAULT 'low'",
                "ALTER TABLE ai_chat_settings ADD COLUMN context_mode TEXT NOT NULL DEFAULT 'mentions'",
                "ALTER TABLE ai_chat_settings ADD COLUMN context_size INTEGER NOT NULL DEFAULT 10",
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
                "SELECT enabled, model, system_prompt, reasoning_effort, context_mode, context_size "
                "FROM ai_chat_settings WHERE chat_id = ?",
                (chat_id,),
            )
            row = cursor.fetchone()
            if row:
                effort = str(row[3]) if len(row) > 3 and row[3] else "low"
                ctx_mode = str(row[4]) if len(row) > 4 and row[4] else "mentions"
                ctx_size = int(row[5]) if len(row) > 5 and row[5] is not None else 10
                cfg = AIChatConfig(
                    chat_id=chat_id,
                    enabled=bool(row[0]),
                    model=str(row[1]) if row[1] else self.default_model,
                    system_prompt=row[2],
                    reasoning_effort=effort,
                    context_mode=ctx_mode,
                    context_size=ctx_size,
                )
            else:
                cfg = AIChatConfig(
                    chat_id=chat_id,
                    model=self.default_model,
                    reasoning_effort="low",
                    context_mode="mentions",
                    context_size=10,
                )
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO ai_chat_settings (
                        chat_id, enabled, model, system_prompt, reasoning_effort, context_mode, context_size
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chat_id,
                        int(cfg.enabled),
                        cfg.model,
                        cfg.system_prompt,
                        cfg.reasoning_effort,
                        cfg.context_mode,
                        cfg.context_size,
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
                    chat_id, enabled, model, system_prompt, reasoning_effort, context_mode, context_size
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    int(cfg.enabled),
                    cfg.model,
                    cfg.system_prompt,
                    cfg.reasoning_effort,
                    cfg.context_mode,
                    cfg.context_size,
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

    async def remember_fact(
        self,
        chat_id: int,
        content: str,
        category: str = "fact",
        subject: str = "",
        participants: str = "",
        importance: float | None = None,
    ) -> tuple[MemoryEntry, bool]:
        return await asyncio.to_thread(
            self.memory_manager.add_memory,
            chat_id,
            content,
            category,
            subject,
            participants,
            importance,
        )

    async def search_memories(
        self,
        chat_id: int,
        query: str,
        top_k: int = 3,
        min_score: float = 0.72,
    ) -> list[MemoryEntry]:
        return await asyncio.to_thread(
            self.memory_manager.search_memories,
            chat_id,
            query,
            top_k,
            min_score,
        )

    async def forget_memory(self, chat_id: int, query: str) -> list[MemoryEntry]:
        return await asyncio.to_thread(self.memory_manager.forget_memory, chat_id, query)

    async def update_user_dossier(
        self,
        chat_id: int,
        user_name: str,
        trait_or_note: str,
        user_id: int | None = None,
        username: str | None = None,
        action: str = "add",
    ) -> UserDossier:
        return await asyncio.to_thread(
            self.memory_manager.update_user_dossier,
            chat_id,
            user_name,
            trait_or_note,
            user_id,
            username,
            15,
            action,
        )

    async def get_user_dossiers(
        self,
        chat_id: int,
        active_user_id: int | None = None,
        active_user_name: str | None = None,
        query_text: str | None = None,
        limit: int = 5,
    ) -> list[UserDossier]:
        return await asyncio.to_thread(
            self.memory_manager.get_user_dossiers,
            chat_id,
            active_user_id,
            active_user_name,
            query_text,
            limit,
        )

    async def delete_user_dossier(
        self,
        chat_id: int,
        user_name: str,
        trait_query: str | None = None,
    ) -> tuple[bool, int, list[str]]:
        return await asyncio.to_thread(
            self.memory_manager.delete_user_dossier,
            chat_id,
            user_name,
            trait_query,
        )

    async def merge_user_dossiers(
        self,
        chat_id: int,
        source_name: str,
        target_name: str,
    ) -> UserDossier:
        return await asyncio.to_thread(
            self.memory_manager.merge_user_dossiers,
            chat_id,
            source_name,
            target_name,
        )

    async def deduplicate_user_dossiers(self, chat_id: int) -> int:
        return await asyncio.to_thread(self.memory_manager.deduplicate_user_dossiers, chat_id)

    async def forget_dossier_traits(
        self,
        chat_id: int,
        query: str,
    ) -> list[dict[str, str]]:
        return await asyncio.to_thread(self.memory_manager.forget_dossier_traits, chat_id, query)

    async def get_chat_lore(self, chat_id: int, limit: int = 8) -> list[MemoryEntry]:
        return await asyncio.to_thread(self.memory_manager.get_chat_lore, chat_id, limit)

    async def get_chat_style_samples(self, chat_id: int, limit: int = 6) -> list[dict[str, str]]:
        return await asyncio.to_thread(self.memory_manager.get_chat_style_samples, chat_id, limit)

    async def record_chat_style(
        self,
        chat_id: int,
        user_name: str,
        phrase: str,
        user_id: int | None = None,
    ) -> bool:
        return await asyncio.to_thread(
            self.memory_manager.record_chat_style,
            chat_id,
            user_name,
            phrase,
            user_id,
        )

    async def get_recent_events(self, chat_id: int, limit: int = 2) -> list[MemoryEntry]:
        return await asyncio.to_thread(self.memory_manager.get_recent_events, chat_id, limit)

    async def get_memory_stats(self, chat_id: int) -> MemoryStats:
        return await asyncio.to_thread(self.memory_manager.get_stats, chat_id)

    async def clear_long_term_memory(self, chat_id: int) -> int:
        deleted = await asyncio.to_thread(self.memory_manager.clear_long_term_memory, chat_id)
        await self.mem0_service.clear_chat(chat_id)
        await asyncio.to_thread(self.style_profiler.clear_profile, chat_id)
        return deleted

    def observe_passive_message(
        self,
        chat_id: int,
        user_name: str,
        content: str,
        user_id: int | None = None,
    ) -> None:
        """Feed a passive group chat message into Style Profiler and Mem0 batch buffer."""
        self.style_profiler.observe_message(
            chat_id=chat_id,
            user_name=user_name,
            text=content,
            is_bot=False,
        )
        if is_meaningful_message(content):
            self.mem0_service.buffer_passive_message(
                chat_id=chat_id,
                user_id=user_id,
                user_name=user_name,
                content=content,
            )

    async def get_style_profile(self, chat_id: int) -> ChatStyleProfile | None:
        return await asyncio.to_thread(self.style_profiler.get_profile, chat_id)

    async def flush_episode_buffer(self, chat_id: int) -> MemoryEntry | None:
        return await asyncio.to_thread(self.memory_manager.flush_episode_buffer, chat_id)

    def get_system_prompt(self, chat_id: int | None = None) -> str:
        """
        Get the current active system prompt.
        If a chat_id has a chat-specific override, returns that.
        Otherwise returns the global system prompt.
        """
        if chat_id is not None:
            cfg = self._config_cache.get(chat_id)
            if cfg and cfg.system_prompt:
                return cfg.system_prompt
        return self.system_prompt

    def set_system_prompt(self, new_prompt: str, chat_id: int | None = None) -> Path:
        """
        Set and persist a new system prompt to storage.
        Survives restarts and redeployments (saved to data/system_prompt.txt).
        """
        cleaned = new_prompt.strip()
        saved_path = save_system_prompt(cleaned)
        self.system_prompt = cleaned
        return saved_path

    def reset_system_prompt(self, chat_id: int | None = None) -> str:
        """
        Reset system prompt to the factory default template in prompts/system_prompt.txt.
        Removes the persistent custom file.
        """
        reloaded = reset_system_prompt()
        self.system_prompt = reloaded
        return reloaded

    def is_custom_prompt(self) -> bool:
        """Check if custom system prompt is currently active."""
        return is_custom_prompt_active()

    async def _send_completion_request(
        self,
        session: aiohttp.ClientSession,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        chat_id: int | None,
        target_model: str,
        reasoning_info: str,
        vision_info: str,
    ) -> tuple[dict[str, Any], tuple[int, int, int]]:
        """Execute a single HTTP chat completion request against Munito API with 429 retry backoff."""
        max_attempts = 1 if "PYTEST_CURRENT_TEST" in os.environ else 3
        start_time = asyncio.get_event_loop().time()

        for attempt in range(max_attempts):
            try:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status == 401:
                        logger.error("Munito AI error: 401 Unauthorized (invalid API key)")
                        raise RuntimeError("Invalid or unauthorized Munito API key (HTTP 401).")
                    if resp.status == 429:
                        err_body = ""
                        try:
                            raw_text = await resp.text()
                            err_body = raw_text if isinstance(raw_text, str) else ""
                        except Exception:
                            err_body = ""
                        reset_ts, reset_label = _parse_model_reset_ts(err_body)
                        is_daily_limit = bool(reset_ts is not None or "daily" in err_body.lower())
                        if is_daily_limit:
                            if reset_ts is None:
                                reset_ts = time.time() + 3600.0
                            logger.warning(
                                "Munito AI daily limit reached for %s (resets=%s): %s",
                                target_model,
                                reset_label or "unknown",
                                err_body[:200],
                            )
                            raise _ModelUnavailableError(
                                "Munito AI rate limit reached. Please wait a minute before retrying.",
                                status=429,
                                model=target_model,
                                reset_ts=reset_ts,
                                reset_label=reset_label,
                            )
                        if attempt < max_attempts - 1:
                            retry_hdr = resp.headers.get("Retry-After") if resp.headers else None
                            try:
                                wait_s = (
                                    min(15.0, max(2.0, float(retry_hdr)))
                                    if retry_hdr
                                    else 4.0 * (attempt + 1)
                                )
                            except ValueError:
                                wait_s = 4.0 * (attempt + 1)
                            logger.warning(
                                "Munito AI 429 rate limit (attempt %d/%d), retrying in %.1fs...",
                                attempt + 1,
                                max_attempts,
                                wait_s,
                            )
                            await asyncio.sleep(wait_s)
                            continue
                        logger.warning(
                            "Munito AI error: 429 Rate limit exceeded (model=%s)", target_model
                        )
                        raise _ModelUnavailableError(
                            "Munito AI rate limit reached. Please wait a minute before retrying.",
                            status=429,
                            model=target_model,
                            reset_ts=time.time() + 120.0,
                        )
                    if resp.status == 503:
                        # If running on cheaper `flex` tier and servers are busy, retry once on `standard`
                        if (
                            headers.get("munito-service-tier") == "flex"
                            and attempt < max_attempts - 1
                        ):
                            logger.info(
                                "Munito AI `flex` tier busy (503) for %s — retrying on `standard` tier",
                                target_model,
                            )
                            headers = {**headers, "munito-service-tier": "standard"}
                            continue
                        logger.warning(
                            "Munito AI error: 503 Service unavailable / no capacity (model=%s)",
                            target_model,
                        )
                        raise _ModelUnavailableError(
                            "The model is currently overloaded on Munito servers. Please try again later.",
                            status=503,
                            model=target_model,
                        )
                    if resp.status >= 400:
                        err_body = ""
                        try:
                            raw_err = await resp.text()
                            err_body = raw_err if isinstance(raw_err, str) else ""
                        except Exception:
                            err_body = ""
                        logger.error("Munito AI error HTTP %d: %s", resp.status, err_body)
                        detail = f" — {err_body[:180].strip()}" if err_body.strip() else ""
                        raise RuntimeError(f"Munito AI service error (HTTP {resp.status}){detail}.")

                    data = await resp.json()
                    elapsed = asyncio.get_event_loop().time() - start_time
                    usage = data.get("usage") or {}
                    p_tok = int(usage.get("prompt_tokens") or 0)
                    c_tok = int(usage.get("completion_tokens") or 0)
                    t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))

                    logger.info(
                        "Munito AI responded in %.2fs (chat_id=%s, model=%s, reasoning_effort=%s, vision=%s, tokens: total=%d [prompt=%d, completion=%d])",
                        elapsed,
                        chat_id,
                        target_model,
                        reasoning_info,
                        vision_info,
                        t_tok,
                        p_tok,
                        c_tok,
                    )
                    return data, (p_tok, c_tok, t_tok)
            except TimeoutError as err:
                elapsed = asyncio.get_event_loop().time() - start_time
                logger.error(
                    "Munito AI request timed out after %.2fs (chat_id=%s, model=%s, reasoning_effort=%s, vision=%s)",
                    elapsed,
                    chat_id,
                    target_model,
                    reasoning_info,
                    vision_info,
                )
                raise RuntimeError(
                    f"Munito AI request timed out after {int(elapsed)}s. "
                    "The model is taking too long to think or process the image. "
                    "Try lowering thinking effort (/ai effort low) or switching model (/ai)."
                ) from err
            except aiohttp.ClientError as err:
                logger.error("Munito AI network connection error: %s", err)
                raise RuntimeError(f"Failed to connect to Munito AI: {err}") from err

        raise RuntimeError("Munito AI rate limit reached. Please wait a minute before retrying.")

    async def _execute_tool_calls(
        self,
        tool_calls: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        chat_id: int | None = None,
        user_id: int | None = None,
        user_name: str | None = None,
        attached_images: list[dict[str, Any]] | None = None,
        attached_files: list[dict[str, Any]] | None = None,
        attached_audio: list[dict[str, Any]] | None = None,
    ) -> None:
        """Evaluate requested tool calls (dice, memory, web search, URL fetch) and append outputs to `messages`."""
        target_chat_id = chat_id if chat_id is not None else 0

        for tc in tool_calls:
            call_id = tc.get("id") or "call_default"
            func_info = tc.get("function") or {}
            func_name = func_info.get("name")
            raw_args = func_info.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except Exception:
                args = {}

            tool_output: dict[str, Any] = {}

            if func_name == "roll_dice":
                expr = str(args.get("expression") or "1d20").strip()
                reason = args.get("reason")
                try:
                    roll_res = DiceParser.parse_and_roll(expr)
                    crit_label = None
                    if roll_res.is_crit_hit:
                        crit_label = "CRITICAL HIT (Natural 20!)"
                    elif roll_res.is_crit_fail:
                        crit_label = "CRITICAL FAIL (Natural 1!)"

                    tool_output = {
                        "expression": roll_res.normalized_expression,
                        "total": roll_res.total,
                        "constant_modifier": roll_res.constant_modifier,
                        "critical": crit_label,
                        "plain_summary": roll_res.format_plain_text(),
                        "reason": reason,
                    }
                except Exception as exc:
                    tool_output = {
                        "error": f"Failed to parse or roll dice expression '{expr}': {exc}"
                    }

            elif func_name == "remember_fact":
                category = str(args.get("category") or "fact").strip()
                subject = str(args.get("subject") or "").strip()
                fact = str(args.get("fact") or "").strip()
                if not fact:
                    tool_output = {"error": "Missing 'fact' content to remember."}
                else:
                    entry, is_new = self.memory_manager.add_memory(
                        chat_id=target_chat_id,
                        content=fact,
                        category=category,
                        subject=subject,
                        participants=user_name or "",
                    )
                    if category.lower() in ("style", "стиль", "pearl", "перл"):
                        self.memory_manager.record_chat_style(
                            chat_id=target_chat_id,
                            user_name=user_name or "Traveler",
                            phrase=fact,
                            user_id=user_id,
                        )
                    tool_output = {
                        "status": "saved" if is_new else "deduplicated_updated",
                        "id": entry.id,
                        "category": entry.category,
                        "subject": entry.subject,
                        "fact": entry.content,
                    }

            elif func_name == "update_user_dossier":
                target_user = str(args.get("user_name") or user_name or "Traveler").strip()
                trait = str(args.get("trait_or_note") or "").strip()
                action = str(args.get("action") or "add").lower()
                matched_uid = (
                    user_id
                    if user_name and target_user.lower() == user_name.strip().lower()
                    else None
                )
                dossier = self.memory_manager.update_user_dossier(
                    chat_id=target_chat_id,
                    user_name=target_user,
                    trait_or_note=trait,
                    user_id=matched_uid,
                    action=action,
                )
                tool_output = {
                    "status": "updated" if action == "add" else action,
                    "user_name": dossier.display_name,
                    "traits": dossier.traits,
                }

            elif func_name == "manage_user_dossier":
                target_user = str(args.get("user_name") or user_name or "Traveler").strip()
                action = str(args.get("action") or "add").lower()
                trait = str(args.get("trait_or_note") or "").strip()
                merge_target = str(args.get("merge_target") or "").strip()

                if action == "merge":
                    if not merge_target:
                        tool_output = {"error": "Missing 'merge_target' for merge action."}
                    else:
                        dossier = self.memory_manager.merge_user_dossiers(
                            chat_id=target_chat_id,
                            source_name=target_user,
                            target_name=merge_target,
                        )
                        tool_output = {
                            "status": "merged",
                            "user_name": dossier.display_name,
                            "traits": dossier.traits,
                        }
                elif action == "delete":
                    success, del_count, rem_traits = self.memory_manager.delete_user_dossier(
                        chat_id=target_chat_id,
                        user_name=target_user,
                        trait_query=trait or None,
                    )
                    tool_output = {
                        "status": "deleted" if success else "not_found",
                        "user_name": target_user,
                        "deleted_count": del_count,
                        "remaining_traits": rem_traits,
                    }
                elif action in ("add", "replace"):
                    matched_uid = (
                        user_id
                        if user_name and target_user.lower() == user_name.strip().lower()
                        else None
                    )
                    dossier = self.memory_manager.update_user_dossier(
                        chat_id=target_chat_id,
                        user_name=target_user,
                        trait_or_note=trait,
                        user_id=matched_uid,
                        action=action,
                    )
                    tool_output = {
                        "status": "replaced" if action == "replace" else "updated",
                        "user_name": dossier.display_name,
                        "traits": dossier.traits,
                    }
                else:
                    tool_output = {"error": f"Unknown action: {action}"}

            elif func_name == "forget_fact":
                query = str(args.get("query") or "").strip()
                if not query:
                    tool_output = {"error": "Missing 'query' to forget."}
                else:
                    removed_memories = self.memory_manager.forget_memory(
                        chat_id=target_chat_id, query=query
                    )
                    removed_dossier_traits = self.memory_manager.forget_dossier_traits(
                        chat_id=target_chat_id, query=query
                    )
                    total_removed = len(removed_memories) + len(removed_dossier_traits)
                    tool_output = {
                        "status": "deleted" if total_removed > 0 else "not_found",
                        "deleted_count": total_removed,
                        "deleted_memories": [r.content for r in removed_memories],
                        "deleted_dossier_traits": removed_dossier_traits,
                    }

            elif func_name == "search_tavern_archives":
                query = str(args.get("query") or "").strip()
                results = self.memory_manager.search_memories(
                    chat_id=target_chat_id,
                    query=query,
                    top_k=5,
                    min_score=0.35,
                )
                dossiers = self.memory_manager.get_user_dossiers(
                    chat_id=target_chat_id,
                    query_text=query,
                    limit=3,
                )
                mem0_hits = await self.mem0_service.search_memories(
                    chat_id=target_chat_id,
                    query=query,
                    user_id=user_id,
                    limit=5,
                )
                tool_output = {
                    "query": query,
                    "memories": [
                        {
                            "category": m.category,
                            "subject": m.subject,
                            "content": m.content,
                            "score": m.score,
                        }
                        for m in results
                    ],
                    "mem0_memories": mem0_hits,
                    "dossiers": [
                        {"user_name": d.display_name, "traits": d.traits} for d in dossiers
                    ],
                }

            elif func_name == "web_search":
                query = str(args.get("query") or "").strip()
                raw_max = args.get("max_results", 5)
                try:
                    max_res = int(raw_max)
                except (TypeError, ValueError):
                    max_res = 5
                tool_output = await self.web_tools.web_search(query=query, max_results=max_res)

            elif func_name == "fetch_url":
                target_url = str(args.get("url") or "").strip()
                tool_output = await self.web_tools.fetch_url(url=target_url)

            elif func_name == "search_images":
                query = str(args.get("query") or "").strip()
                raw_max = args.get("max_results", 5)
                try:
                    max_res = int(raw_max)
                except (TypeError, ValueError):
                    max_res = 5
                tool_output = await self.web_tools.search_images(query=query, max_results=max_res)

            elif func_name == "attach_image":
                img_url = str(args.get("url") or "").strip()
                caption = str(args.get("caption") or "").strip()
                if not img_url.startswith(("http://", "https://")):
                    tool_output = {"error": "Image URL must start with http:// or https://."}
                elif attached_images is not None and len(attached_images) >= 4:
                    tool_output = {"error": "Maximum of 4 attached images per reply reached."}
                else:
                    if attached_images is not None:
                        attached_images.append({"url": img_url, "caption": caption})
                    tool_output = {"status": "attached", "url": img_url}

            elif func_name == "run_python":
                code = str(args.get("code") or "")
                raw_timeout = args.get("timeout", 25)
                try:
                    t_sec = int(raw_timeout)
                except (TypeError, ValueError):
                    t_sec = 25
                tool_output, gen_images = await self.sandbox_client.execute_python(
                    code=code,
                    timeout=t_sec,
                    session_id=f"chat_{target_chat_id}",
                )
                if attached_images is not None and gen_images:
                    for img_bytes, fname in gen_images:
                        if len(attached_images) >= 4:
                            break
                        attached_images.append(
                            {"bytes": img_bytes, "filename": fname, "caption": ""}
                        )

            elif func_name == "forma_spec":
                tool_output = await self.sandbox_client.get_forma_spec()

            elif func_name == "generate_3d_model":
                script = str(args.get("script") or "")
                out_fmt = str(args.get("output_format") or "stl").strip().lower()
                fname = str(args.get("filename") or "model").strip()
                inc_bp = bool(args.get("include_blueprint", False))
                tool_output, prev_images, model_files = await self.sandbox_client.execute_forma(
                    script=script,
                    output_format=out_fmt,
                    filename=fname,
                    include_blueprint=inc_bp,
                    session_id=f"chat_{target_chat_id}",
                )
                if attached_images is not None and prev_images:
                    for img_bytes, img_name in prev_images:
                        if len(attached_images) >= 4:
                            break
                        attached_images.append(
                            {"bytes": img_bytes, "filename": img_name, "caption": ""}
                        )
                if attached_files is not None and model_files:
                    for file_bytes, file_name in model_files:
                        if len(attached_files) >= 4:
                            break
                        attached_files.append({"bytes": file_bytes, "filename": file_name})

            elif func_name == "reset_sandbox":
                tool_output = await self.sandbox_client.reset_workspace(
                    session_id=f"chat_{target_chat_id}"
                )

            elif func_name == "send_audio":
                audio_query = str(args.get("query") or "").strip()
                audio_caption = str(args.get("caption") or "").strip()
                if not audio_query:
                    tool_output = {"error": "Missing 'query' for send_audio."}
                elif attached_audio is not None and len(attached_audio) >= 2:
                    tool_output = {"error": "Maximum of 2 audio tracks per reply reached."}
                else:
                    tool_output, audio_item = await self.web_tools.search_and_download_audio(
                        query=audio_query
                    )
                    if audio_item and attached_audio is not None:
                        if audio_caption:
                            audio_item["caption"] = audio_caption
                        attached_audio.append(audio_item)
            else:
                continue

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": func_name,
                    "content": json.dumps(tool_output, ensure_ascii=False),
                }
            )

    def _schedule_visual_memory_capture(
        self,
        chat_id: int,
        image_bytes: bytes,
        image_mime: str,
        user_prompt: str,
        user_id: int | None,
        user_name: str | None,
        model: str,
    ) -> None:
        """
        Fire-and-forget background Vision pass that extracts a concise factual visual
        description (e.g. a person's appearance or key scene details) and stores it in
        long-term memory (Mem0 + SQLite) so the bot remembers images across turns.
        """
        if not self.is_configured or not image_bytes:
            return
        if "PYTEST_CURRENT_TEST" in os.environ:
            return

        async def _worker() -> None:
            try:
                b64_img = base64.b64encode(image_bytes).decode("ascii")
                prompt_text = (
                    "Опиши кратко и фактологически (2–4 предложения, на языке контекста ниже), "
                    "что изображено на картинке, чтобы это можно было запомнить в долгосрочной памяти. "
                    "Если в контексте назван конкретный человек (например, имя участника чата), "
                    "обязательно опиши его внешность (причёска, очки, борода, черты лица, одежда). "
                    "Без вводных фраз вроде 'На изображении показано'.\n\n"
                    f"Контекст сообщения: {user_prompt[:400]}"
                )
                payload = {
                    "model": model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt_text},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:{image_mime};base64,{b64_img}"},
                                },
                            ],
                        }
                    ],
                    "max_tokens": 350,
                    "temperature": 0.2,
                    "stream": False,
                }
                headers = {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "munito-service-tier": "flex",
                }
                url = f"{self.base_url}/chat/completions"
                timeout = aiohttp.ClientTimeout(total=45.0)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(url, json=payload, headers=headers) as resp:
                        if resp.status >= 400:
                            return
                        data = await resp.json()

                choices = data.get("choices") or []
                if not choices:
                    return
                desc = str((choices[0].get("message") or {}).get("content") or "").strip()
                if not desc:
                    return

                await asyncio.to_thread(
                    self.memory_manager.add_memory,
                    chat_id,
                    desc,
                    "fact",
                    "Визуальная память",
                    user_name or "",
                    0.85,
                )
                self.mem0_service.schedule_exchange_extraction(
                    chat_id=chat_id,
                    user_id=user_id,
                    user_name=user_name,
                    user_text=f"Визуальное описание фото ({user_prompt[:120]}): {desc}",
                    assistant_text="Запомнил визуальные детали.",
                )
                logger.info("Captured visual memory for chat_id=%s (%d chars)", chat_id, len(desc))
            except Exception as exc:
                logger.debug("Background visual memory capture failed: %s", exc)

        try:
            task = asyncio.create_task(_worker())
            self.mem0_service._track_task(task)
        except RuntimeError:
            pass

    async def generate_reply(
        self,
        prompt: str,
        context_text: str | None = None,
        image_bytes: bytes | None = None,
        image_mime: str = "image/jpeg",
        model: str | None = None,
        chat_id: int | None = None,
        user_id: int | None = None,
        user_name: str | None = None,
        attached_images: list[dict[str, Any]] | None = None,
        attached_files: list[dict[str, Any]] | None = None,
        attached_audio: list[dict[str, Any]] | None = None,
        allow_fallback: bool | None = None,
    ) -> str:
        """
        Generate completion from Munito AI with optional referenced text or image context.
        Tracks token usage in SQLite and maintains conversation memory when chat_id is provided.
        """
        if not self.is_configured:
            raise RuntimeError("Munito API key is not configured (MUNITO_API_KEY is missing)")

        target_model = model or self.default_model
        system_prompt = self.system_prompt
        cfg: AIChatConfig | None = None

        if chat_id is not None:
            cfg = await self.get_chat_config(chat_id)
            if not cfg.enabled:
                raise RuntimeError("AI assistant is disabled for this chat by administrator.")
            if not model:
                target_model = cfg.model
            if cfg.system_prompt:
                system_prompt = cfg.system_prompt

        now_utc = datetime.now(UTC)
        current_dt_block = (
            f"<current_datetime>{now_utc.strftime('%Y-%m-%d %H:%M UTC (%A)')}</current_datetime>"
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": f"{system_prompt}\n\n{current_dt_block}"}
        ]

        if chat_id is not None and cfg is not None and cfg.context_size > 0:
            history = await self.get_chat_history(chat_id, limit=cfg.context_size)
            for turn in history:
                if turn.role == "assistant":
                    messages.append({"role": "assistant", "content": turn.content})
                else:
                    prefix = f"[{turn.user_name}]: " if turn.user_name else ""
                    messages.append({"role": "user", "content": f"{prefix}{turn.content}"})

        full_text_prompt = ""
        if context_text and context_text.strip():
            full_text_prompt += f"[Referenced chat message]:\n{context_text.strip()}\n\n"

        if prompt and prompt.strip():
            full_text_prompt += prompt.strip()
        elif not image_bytes:
            full_text_prompt += "Explain or reply to this message."

        if chat_id is not None and cfg is not None and cfg.context_size > 0:
            memory_block = await asyncio.to_thread(
                self.memory_manager.build_memory_context_block,
                chat_id,
                full_text_prompt,
                user_id,
                user_name,
            )
            style_block = await asyncio.to_thread(
                self.style_profiler.build_style_context_block,
                chat_id,
            )
            mem0_block = await self.mem0_service.build_memory_block(
                chat_id=chat_id,
                query=full_text_prompt,
                user_id=user_id,
                user_name=user_name,
            )
            extra_blocks = [b for b in (style_block, mem0_block, memory_block) if b]
            if extra_blocks and messages and messages[0].get("role") == "system":
                messages[0]["content"] += "\n\n" + "\n\n".join(extra_blocks)

        user_display_prompt = (
            f"[{user_name}]: {full_text_prompt}" if user_name else full_text_prompt
        )

        # Stage attached image into the chat's persistent sandbox workspace so run_python can process real pixels
        if image_bytes and chat_id is not None and "PYTEST_CURRENT_TEST" not in os.environ:
            ext = ".png" if "png" in (image_mime or "").lower() else ".jpg"
            staged_name = await self.sandbox_client.upload_file(
                session_id=f"chat_{chat_id}",
                filename=f"input_image{ext}",
                raw_bytes=image_bytes,
            )
            if staged_name:
                user_display_prompt += (
                    f"\n\n[Sandbox file ready: '{staged_name}' is saved in your persistent "
                    f"sandbox workspace — you can open it directly in run_python with Pillow/numpy, "
                    f"e.g. Image.open('{staged_name}').]"
                )

        user_content: list[dict[str, Any]] = []
        if user_display_prompt:
            user_content.append({"type": "text", "text": user_display_prompt})

        if image_bytes:
            b64_image = base64.b64encode(image_bytes).decode("ascii")
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{image_mime};base64,{b64_image}"},
                }
            )

        if not user_content:
            return "No prompt or message was provided to answer."

        messages.append({"role": "user", "content": user_content})

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "max_tokens": 8192,
            "stream": False,
            "tools": AI_TOOLS,
            "tool_choice": "auto",
        }

        _reasoning_models = ("deepseek", "qwen", "glm")
        if any(k in target_model.lower() for k in _reasoning_models):
            raw_effort = (
                (cfg.reasoning_effort or "low").lower() if (chat_id is not None and cfg) else "low"
            )
            effort = "low" if raw_effort in {"none", "low"} else raw_effort
            if effort not in {"low", "medium", "high"}:
                effort = "low"
            payload["reasoning_effort"] = effort
            if raw_effort in {"none", "low"} and messages and messages[0].get("role") == "system":
                messages[0]["content"] += (
                    "\nKeep responses concise and direct without unnecessary filler."
                )

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "munito-service-tier": self.service_tier,
        }
        url = f"{self.base_url}/chat/completions"
        timeout = aiohttp.ClientTimeout(
            total=self.timeout_seconds,
            connect=30.0,
            sock_read=self.timeout_seconds,
        )
        vision_info = f"yes ({len(image_bytes) // 1024}KB)" if image_bytes else "no"
        reasoning_info = payload.get("reasoning_effort", "n/a")

        logger.info(
            "Munito AI request started (chat_id=%s, model=%s, reasoning_effort=%s, vision=%s, max_tokens=%s)",
            chat_id,
            target_model,
            reasoning_info,
            vision_info,
            payload.get("max_tokens"),
        )

        use_fallback = (
            ("PYTEST_CURRENT_TEST" not in os.environ)
            if allow_fallback is None
            else bool(allow_fallback)
        )
        now_ts = time.time()
        # Purge expired model cooldowns
        expired = [m for m, (exp_ts, _) in self._model_cooldowns.items() if now_ts >= exp_ts]
        for m in expired:
            self._model_cooldowns.pop(m, None)

        all_candidates = [target_model]
        if use_fallback:
            for m in AVAILABLE_MODELS:
                if m in all_candidates:
                    continue
                if image_bytes and m not in VISION_CAPABLE_MODELS:
                    continue
                all_candidates.append(m)

        # Skip models currently in cooldown (unless all models are cooled down)
        active_candidates = (
            [m for m in all_candidates if m not in self._model_cooldowns]
            if use_fallback
            else all_candidates
        )
        candidate_models = active_candidates or all_candidates

        original_model = target_model
        fallback_reason: str | None = None

        async with aiohttp.ClientSession(timeout=timeout) as session:
            data: dict[str, Any] | None = None
            p_tok = c_tok = t_tok = 0
            last_unavail_err: _ModelUnavailableError | None = None

            for idx, cand_model in enumerate(candidate_models):
                attempt_payload = dict(payload)
                attempt_payload["model"] = cand_model
                if any(k in cand_model.lower() for k in _reasoning_models):
                    attempt_payload.setdefault(
                        "reasoning_effort",
                        payload.get("reasoning_effort") or "low",
                    )
                else:
                    attempt_payload.pop("reasoning_effort", None)
                cand_reasoning = attempt_payload.get("reasoning_effort", "n/a")
                try:
                    data, (p_tok, c_tok, t_tok) = await self._send_completion_request(
                        session=session,
                        url=url,
                        payload=attempt_payload,
                        headers=headers,
                        chat_id=chat_id,
                        target_model=cand_model,
                        reasoning_info=cand_reasoning,
                        vision_info=vision_info,
                    )
                    target_model = cand_model
                    payload = attempt_payload
                    reasoning_info = cand_reasoning
                    if target_model != original_model and last_unavail_err is not None:
                        cooldown_key = (
                            chat_id or 0,
                            original_model,
                            round(last_unavail_err.reset_ts or 0.0, 0),
                        )
                        if cooldown_key not in self._announced_cooldowns:
                            self._announced_cooldowns.add(cooldown_key)
                            if last_unavail_err.reset_label:
                                reason_word = f"daily limit until {last_unavail_err.reset_label}"
                            elif last_unavail_err.status == 429:
                                reason_word = "rate limit (429)"
                            else:
                                reason_word = "overloaded (503)"
                            fallback_reason = (
                                f"⚠️ *`{original_model.split('/')[-1]}` failed ({reason_word}) "
                                f"— switched to `{target_model.split('/')[-1]}`.*"
                            )
                    break
                except _ModelUnavailableError as err:
                    last_unavail_err = err
                    if use_fallback and err.reset_ts and err.reset_ts > time.time():
                        self._model_cooldowns[cand_model] = (
                            err.reset_ts,
                            err.reset_label or "rate limit",
                        )
                    if idx < len(candidate_models) - 1:
                        logger.warning(
                            "Model %s unavailable (HTTP %d), falling back to %s",
                            cand_model,
                            err.status,
                            candidate_models[idx + 1],
                        )
                        continue
                    raise

            assert data is not None

            choices = data.get("choices") or []
            if not choices:
                raise RuntimeError("Munito AI returned an empty response.")

            message_obj = choices[0].get("message") or {}
            tool_calls = message_obj.get("tool_calls") or []

            # Anti-thinking-loop recovery: if model burned all tokens in internal `reasoning`
            # with empty `content` and no `tool_calls`, retry once with `reasoning_effort="none"`.
            if (
                not tool_calls
                and not (message_obj.get("content") or "").strip()
                and message_obj.get("reasoning")
                and "qwen" in target_model.lower()
                and "PYTEST_CURRENT_TEST" not in os.environ
            ):
                logger.warning(
                    "Model %s stalled in reasoning loop (chat_id=%s) — retrying with reasoning_effort='none'",
                    target_model,
                    chat_id,
                )
                retry_payload = dict(payload)
                retry_payload["reasoning_effort"] = "none"
                data_r, (pr, cr, tr) = await self._send_completion_request(
                    session=session,
                    url=url,
                    payload=retry_payload,
                    headers=headers,
                    chat_id=chat_id,
                    target_model=target_model,
                    reasoning_info="none",
                    vision_info=vision_info,
                )
                p_tok += pr
                c_tok += cr
                t_tok += tr
                choices_r = data_r.get("choices") or []
                if choices_r:
                    message_obj = choices_r[0].get("message") or {}
                    tool_calls = message_obj.get("tool_calls") or []

            max_tool_rounds = self.max_tool_rounds
            recent_signatures: list[str] = []
            for round_idx in range(max_tool_rounds):
                if not tool_calls:
                    break
                logger.info(
                    "Munito AI invoked %d tool call(s) (round=%d/%d, chat_id=%s)",
                    len(tool_calls),
                    round_idx + 1,
                    max_tool_rounds,
                    chat_id,
                )
                sig = json.dumps(
                    [
                        (
                            (tc.get("function") or {}).get("name"),
                            (tc.get("function") or {}).get("arguments"),
                        )
                        for tc in tool_calls
                    ],
                    sort_keys=True,
                )
                recent_signatures.append(sig)
                is_stalled = (
                    len(recent_signatures) >= 3
                    and recent_signatures[-1] == recent_signatures[-2] == recent_signatures[-3]
                )

                messages.append(message_obj)
                await self._execute_tool_calls(
                    tool_calls,
                    messages,
                    chat_id=chat_id,
                    user_id=user_id,
                    user_name=user_name,
                    attached_images=attached_images,
                    attached_files=attached_files,
                    attached_audio=attached_audio,
                )
                if is_stalled:
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                "You repeated the exact same tool call 3 times. "
                                "Change your approach or give your final response now."
                            ),
                        }
                    )

                followup_payload = dict(payload)
                followup_payload["messages"] = messages
                if round_idx == max_tool_rounds - 1 or is_stalled:
                    followup_payload.pop("tools", None)
                    followup_payload.pop("tool_choice", None)

                data2, (p2, c2, t2) = await self._send_completion_request(
                    session=session,
                    url=url,
                    payload=followup_payload,
                    headers=headers,
                    chat_id=chat_id,
                    target_model=target_model,
                    reasoning_info=reasoning_info,
                    vision_info="no",
                )
                p_tok += p2
                c_tok += c2
                t_tok += t2

                choices2 = data2.get("choices") or []
                if not choices2:
                    break
                message_obj = choices2[0].get("message") or {}
                tool_calls = message_obj.get("tool_calls") or []

        if chat_id is not None:
            await self.record_usage(chat_id, p_tok, c_tok, t_tok)

        raw_content = message_obj.get("content")
        # Never dump raw internal chain-of-thought (`reasoning`) into Telegram chat
        if not raw_content or not str(raw_content).strip():
            if message_obj.get("reasoning"):
                logger.warning(
                    "Model %s exhausted output tokens in internal reasoning without producing content (chat_id=%s)",
                    target_model,
                    chat_id,
                )
                reply_result = (
                    "⚠️ Модель занадто довго думала і не встигла видати фінальну відповідь "
                    "(вичерпано ліміт токенів відповіді). Спробуй ще раз або спрости запит."
                )
            else:
                reply_result = "<i>(Model returned an empty response)</i>"
        else:
            reply_result = str(raw_content).strip()

        if fallback_reason:
            reply_result = f"{fallback_reason}\n\n{reply_result}"

        if chat_id is not None and cfg is not None and cfg.context_size > 0:
            hist_user_text = (
                f"[Photo attached] {full_text_prompt}".strip() if image_bytes else full_text_prompt
            )
            await self.record_turn(
                chat_id=chat_id,
                role="user",
                content=hist_user_text,
                user_id=user_id,
                user_name=user_name,
                has_image=bool(image_bytes),
            )
            await self.record_turn(
                chat_id=chat_id,
                role="assistant",
                content=reply_result,
                user_id=None,
                user_name="Bard-Bot",
                has_image=False,
            )
            self.mem0_service.schedule_exchange_extraction(
                chat_id=chat_id,
                user_id=user_id,
                user_name=user_name,
                user_text=hist_user_text,
                assistant_text=reply_result,
            )
            if image_bytes:
                self._schedule_visual_memory_capture(
                    chat_id=chat_id,
                    image_bytes=image_bytes,
                    image_mime=image_mime,
                    user_prompt=full_text_prompt,
                    user_id=user_id,
                    user_name=user_name,
                    model=target_model,
                )

        return reply_result


__all__ = [
    "AI_TOOLS",
    "AVAILABLE_MODELS",
    "CONTEXT_MODE_OPTIONS",
    "CONTEXT_SIZE_OPTIONS",
    "DEFAULT_MODEL",
    "DEFAULT_SYSTEM_PROMPT",
    "REASONING_EFFORT_LEVELS",
    "AIChatConfig",
    "AIChatStats",
    "AIChatTurn",
    "HybridMemoryManager",
    "MemoryEntry",
    "MemoryStats",
    "MunitoAIService",
    "UserDossier",
    "build_ai_keyboard",
    "format_ai_card",
    "format_memory_card",
    "get_next_context_mode",
    "get_next_context_size",
    "get_next_model",
    "get_next_reasoning_effort",
    "is_custom_prompt_active",
    "is_meaningful_message",
    "load_system_prompt",
    "markdown_to_telegram_html",
    "reset_system_prompt",
    "resolve_default_ai_db",
    "save_system_prompt",
    "split_telegram_message",
]
