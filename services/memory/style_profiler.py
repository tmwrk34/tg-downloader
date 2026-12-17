"""
Living Style & Persona Profiler for Telegram Group Chats.

Continuously observes real group chat messages (ignoring bot replies and noise)
and periodically runs a background LLM pass (via Munito API) to distill:
1. `style_rules`: concise living description of the chat's authentic slang, tone,
   sentence length, punctuation habits, humor, and current running memes.
2. `exemplar_quotes`: short real messages/exchanges from chat members used as
   authentic style anchors in the system prompt.

Persisted in the existing SQLite `ai.db` (`ai_chat_style_profiles` table).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import aiohttp

from services.memory.models import is_meaningful_message

logger = logging.getLogger(__name__)

DEFAULT_STYLE_UPDATE_INTERVAL = 15
MAX_BUFFER_MESSAGES = 30
MAX_EXEMPLARS = 8

_STYLE_ANALYSIS_PROMPT = """Ты анализируешь стиль общения участников одного Telegram-чата, чтобы бот мог органично вписаться в компанию и звучать как «свой», а не как шаблонный AI или фэнтези-NPC.

Ниже дан текущий профиль стиля чата (если уже есть) и свежий фрагмент реальной переписки участников.

Задача:
1. Обнови краткие правила стиля (`style_rules`, максимум 7 коротких буллитов на основном языке чата):
   - язык / смесь языков / допустимость мата и сленга;
   - длина фраз, регистр, пунктуация (пишут с маленькой, без точек, короткими репликами и т.п.);
   - тип юмора, подколов, иронии;
   - актуальные локальные мемы, словечки и темы прямо сейчас.
2. Выбери 5–7 лучших коротких живых реплик от реальных участников (НЕ бота), которые лучше всего передают вайб чата (`exemplars`).

Верни СТРОГО валидный JSON без markdown-обёрток:
{
  "style_rules": ["правило 1", "правило 2"],
  "exemplars": ["Имя: короткая живая фраза", "Имя: другая фраза"]
}"""


@dataclass(frozen=True)
class ChatStyleProfile:
    chat_id: int
    style_rules: list[str]
    exemplars: list[str]
    updated_at: float
    sample_count: int


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extract a JSON object from LLM output, tolerating markdown code fences."""
    text = (raw_text or "").strip()
    if not text:
        return None
    # Strip ```json ... ``` wrappers if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


class StyleProfilerService:
    """Observes chat speech patterns and evolves a living style profile in SQLite."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        lock: threading.RLock,
        api_key: str | None = None,
        base_url: str = "https://api.munito.ai/inference/v1",
        model: str = "deepseek-ai/deepseek-v4.1-flash-1017",
        update_interval: int = DEFAULT_STYLE_UPDATE_INTERVAL,
    ) -> None:
        self._conn = conn
        self._lock = lock
        self.api_key = (api_key or "").strip() or None
        self.base_url = (base_url or "https://api.munito.ai/inference/v1").strip().rstrip("/")
        self.model = model
        self.update_interval = max(5, int(update_interval))

        self._buffers: dict[int, list[str]] = {}
        self._in_progress: set[int] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._session: aiohttp.ClientSession | None = None
        self._init_table()

    @contextlib.asynccontextmanager
    async def _client_session(
        self, timeout: aiohttp.ClientTimeout
    ) -> AsyncIterator[aiohttp.ClientSession]:
        """Reuse a pooled aiohttp ClientSession in production; stay per-call in pytest for mock compatibility."""
        if "PYTEST_CURRENT_TEST" in os.environ:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                yield session
            return
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(limit=8, ttl_dns_cache=300)
            self._session = aiohttp.ClientSession(connector=connector)
        yield self._session

    async def aclose(self) -> None:
        pending = list(self._bg_tasks)
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def _init_table(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_chat_style_profiles (
                    chat_id INTEGER PRIMARY KEY,
                    style_rules_json TEXT NOT NULL DEFAULT '[]',
                    exemplars_json TEXT NOT NULL DEFAULT '[]',
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.commit()

    def get_profile(self, chat_id: int) -> ChatStyleProfile | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT style_rules_json, exemplars_json, sample_count, updated_at "
                "FROM ai_chat_style_profiles WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            if not row:
                return None
            try:
                rules = json.loads(row[0]) if row[0] else []
                exemplars = json.loads(row[1]) if row[1] else []
            except json.JSONDecodeError:
                rules, exemplars = [], []
            return ChatStyleProfile(
                chat_id=chat_id,
                style_rules=[str(r).strip() for r in rules if str(r).strip()][:8],
                exemplars=[str(e).strip() for e in exemplars if str(e).strip()][:MAX_EXEMPLARS],
                sample_count=int(row[2] or 0),
                updated_at=float(row[3] or 0.0),
            )

    def save_profile(
        self,
        chat_id: int,
        style_rules: list[str],
        exemplars: list[str],
        increment_samples: int = 0,
    ) -> ChatStyleProfile:
        clean_rules = [str(r).strip() for r in style_rules if str(r).strip()][:8]
        clean_exemplars = [str(e).strip() for e in exemplars if str(e).strip()][:MAX_EXEMPLARS]
        now = time.time()
        with self._lock:
            existing = self.get_profile(chat_id)
            new_count = (existing.sample_count if existing else 0) + increment_samples
            self._conn.execute(
                """
                INSERT INTO ai_chat_style_profiles
                    (chat_id, style_rules_json, exemplars_json, sample_count, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    style_rules_json = excluded.style_rules_json,
                    exemplars_json = excluded.exemplars_json,
                    sample_count = excluded.sample_count,
                    updated_at = excluded.updated_at
                """,
                (
                    chat_id,
                    json.dumps(clean_rules, ensure_ascii=False),
                    json.dumps(clean_exemplars, ensure_ascii=False),
                    new_count,
                    now,
                ),
            )
            self._conn.commit()
        return ChatStyleProfile(
            chat_id=chat_id,
            style_rules=clean_rules,
            exemplars=clean_exemplars,
            sample_count=new_count,
            updated_at=now,
        )

    def clear_profile(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM ai_chat_style_profiles WHERE chat_id = ?",
                (chat_id,),
            )
            self._conn.commit()
            self._buffers.pop(chat_id, None)

    def observe_message(
        self,
        chat_id: int,
        user_name: str,
        text: str,
        *,
        is_bot: bool = False,
    ) -> bool:
        """
        Observe a real user message and schedule a background LLM style refresh
        once enough messages accumulate. Returns True if a refresh task was scheduled.
        """
        if is_bot or not self.api_key:
            return False
        cleaned = (text or "").strip()
        if not cleaned or cleaned.startswith("/") or not is_meaningful_message(cleaned):
            return False
        # Skip raw links with no commentary
        if re.fullmatch(r"https?://\S+", cleaned):
            return False

        speaker = (user_name or "User").strip()
        line = f"{speaker}: {cleaned[:240]}"

        with self._lock:
            buf = self._buffers.setdefault(chat_id, [])
            buf.append(line)
            if len(buf) > MAX_BUFFER_MESSAGES:
                del buf[: len(buf) - MAX_BUFFER_MESSAGES]

            if len(buf) < self.update_interval or chat_id in self._in_progress:
                return False

            snapshot = buf[:]
            buf.clear()
            self._in_progress.add(chat_id)

        async def _worker() -> None:
            try:
                await self.refresh_style_profile(chat_id, snapshot)
            except Exception as exc:
                logger.debug(
                    "Background style profile refresh failed for chat %s: %s", chat_id, exc
                )
            finally:
                with self._lock:
                    self._in_progress.discard(chat_id)

        try:
            task = asyncio.create_task(_worker())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
            return True
        except RuntimeError:
            with self._lock:
                self._in_progress.discard(chat_id)
            return False

    async def refresh_style_profile(
        self,
        chat_id: int,
        recent_lines: list[str],
    ) -> ChatStyleProfile | None:
        """Call Munito API to distill updated style rules and exemplars from recent chat lines."""
        if not self.api_key or not recent_lines:
            return None

        existing = await asyncio.to_thread(self.get_profile, chat_id)
        existing_block = ""
        if existing and (existing.style_rules or existing.exemplars):
            existing_block = (
                "Текущий профиль стиля:\n"
                + json.dumps(
                    {"style_rules": existing.style_rules, "exemplars": existing.exemplars},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n\n"
            )

        user_payload = f"{existing_block}Свежие сообщения участников чата:\n" + "\n".join(
            recent_lines
        )

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": _STYLE_ANALYSIS_PROMPT},
                {"role": "user", "content": user_payload},
            ],
            "temperature": 0.2,
            "max_tokens": 700,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "munito-service-tier": "flex",
        }
        url = f"{self.base_url}/chat/completions"
        timeout = aiohttp.ClientTimeout(total=45.0)

        async with self._client_session(timeout) as session:
            async with session.post(url, json=payload, headers=headers, timeout=timeout) as resp:
                if resp.status >= 400:
                    logger.debug("Style profiler HTTP %d", resp.status)
                    return None
                data = await resp.json()

        choices = data.get("choices") or []
        if not choices:
            return None
        content = (choices[0].get("message") or {}).get("content") or ""
        parsed = _parse_json_object(str(content))
        if not parsed:
            return None

        rules = parsed.get("style_rules")
        exemplars = parsed.get("exemplars")
        if not isinstance(rules, list) or not isinstance(exemplars, list):
            return None

        saved = await asyncio.to_thread(
            self.save_profile,
            chat_id,
            [str(r) for r in rules],
            [str(e) for e in exemplars],
            len(recent_lines),
        )
        logger.info(
            "Updated living chat style profile (chat_id=%s, rules=%d, exemplars=%d)",
            chat_id,
            len(saved.style_rules),
            len(saved.exemplars),
        )
        return saved

    def build_style_context_block(self, chat_id: int) -> str:
        """Render the learned chat style profile as an XML prompt block."""
        profile = self.get_profile(chat_id)
        if not profile or (not profile.style_rules and not profile.exemplars):
            return ""

        lines: list[str] = ["<chat_style_profile>"]
        if profile.style_rules:
            lines.append("  <learned_style_rules>")
            for rule in profile.style_rules:
                lines.append(f"    - {rule}")
            lines.append("  </learned_style_rules>")
        if profile.exemplars:
            lines.append("  <real_chat_examples>")
            for ex in profile.exemplars:
                lines.append(f"    - {ex}")
            lines.append("  </real_chat_examples>")
        lines.append("</chat_style_profile>")
        return "\n".join(lines)
