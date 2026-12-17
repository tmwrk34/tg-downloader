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
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

from services.ai import (
    VISION_CAPABLE_MODELS,
    AIChatStorageMixin,
    _ModelUnavailableError,
    _parse_model_reset_ts,
    execute_tool_calls,
    send_completion_request,
)
from services.db_base import SQLiteWALService, resolve_db_path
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


def resolve_default_ai_db() -> str:
    """Resolve the default SQLite path for AI assistant, falling back to local dir if data/ is not writable."""
    return resolve_db_path("AI_DB", "ai.db", ".write_test_ai")


class MunitoAIService(AIChatStorageMixin, SQLiteWALService):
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
        chat_logger: Any = None,
    ) -> None:
        self.api_key = api_key
        self.chat_logger = chat_logger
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
        self._http_session: aiohttp.ClientSession | None = None
        self._force_pool_in_tests: bool = False

    @property
    def model(self) -> str:
        return self.default_model

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    def _on_close(self) -> None:
        self._config_cache.clear()
        self._stats_cache.clear()

    @contextlib.asynccontextmanager
    async def _client_session(
        self, timeout: aiohttp.ClientTimeout
    ) -> AsyncIterator[aiohttp.ClientSession]:
        """Reuse a pooled aiohttp ClientSession in production; stay per-call in pytest for mock compatibility."""
        if "PYTEST_CURRENT_TEST" in os.environ and not self._force_pool_in_tests:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                yield session
            return
        if self._http_session is None or self._http_session.closed:
            connector = aiohttp.TCPConnector(limit=16, ttl_dns_cache=300)
            default_timeout = aiohttp.ClientTimeout(total=180.0, connect=15.0)
            self._http_session = aiohttp.ClientSession(
                connector=connector,
                timeout=default_timeout,
            )
        yield self._http_session

    async def aclose(self) -> None:
        """Close pooled HTTP sessions, background tasks, and embedded Qdrant storage."""
        await self.mem0_service.aclose()
        await self.style_profiler.aclose()
        if self._http_session is not None and not self._http_session.closed:
            await self._http_session.close()
            self._http_session = None
        await self.web_tools.aclose()
        await self.sandbox_client.aclose()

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
        """Get the current active system prompt (chat override if present, else global)."""
        if chat_id is not None:
            cfg = self._config_cache.get(chat_id)
            if cfg and cfg.system_prompt:
                return cfg.system_prompt
        return self.system_prompt

    def set_system_prompt(self, new_prompt: str, chat_id: int | None = None) -> Path:
        """Set and persist a new system prompt to storage (survives restarts/redeployments)."""
        cleaned = new_prompt.strip()
        saved_path = save_system_prompt(cleaned)
        self.system_prompt = cleaned
        return saved_path

    def reset_system_prompt(self, chat_id: int | None = None) -> str:
        """Reset system prompt to the factory default template in prompts/system_prompt.txt."""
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
        return await send_completion_request(
            session=session,
            url=url,
            payload=payload,
            headers=headers,
            chat_id=chat_id,
            target_model=target_model,
            reasoning_info=reasoning_info,
            vision_info=vision_info,
        )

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
        attached_voices: list[dict[str, Any]] | None = None,
        attached_video_notes: list[dict[str, Any]] | None = None,
        input_audio_bytes: bytes | None = None,
    ) -> None:
        await execute_tool_calls(
            service=self,
            tool_calls=tool_calls,
            messages=messages,
            chat_id=chat_id,
            user_id=user_id,
            user_name=user_name,
            attached_images=attached_images,
            attached_files=attached_files,
            attached_audio=attached_audio,
            attached_voices=attached_voices,
            attached_video_notes=attached_video_notes,
            input_audio_bytes=input_audio_bytes,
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
        """Fire-and-forget background Vision pass storing concise visual descriptions in long-term memory."""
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
                async with self._client_session(timeout) as session:
                    async with session.post(
                        url, json=payload, headers=headers, timeout=timeout
                    ) as resp:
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

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        filename: str = "audio.mp3",
        *,
        language: str | None = None,
        model: str = "google/gemma-4-12b",
    ) -> str | None:
        """
        Transcribe speech from audio/video/voice bytes using Munito's OpenAI-compatible
        `/audio/transcriptions` endpoint (`google/gemma-4-12b` on `flex` tier).
        """
        if not self.is_configured or not audio_bytes:
            return None
        url = f"{self.base_url}/audio/transcriptions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "munito-service-tier": "flex",
        }
        form = aiohttp.FormData()
        ctype = "audio/ogg" if filename.lower().endswith(".ogg") else "audio/mpeg"
        form.add_field("file", audio_bytes, filename=filename, content_type=ctype)
        form.add_field("model", model)
        form.add_field("response_format", "json")
        if language:
            form.add_field("language", language)

        timeout = aiohttp.ClientTimeout(total=45.0, connect=15.0)
        try:
            async with self._client_session(timeout) as session:
                async with session.post(url, data=form, headers=headers, timeout=timeout) as resp:
                    if resp.status >= 400:
                        err_txt = (await resp.text())[:200]
                        logger.warning("Munito STT HTTP %d: %s", resp.status, err_txt)
                        return None
                    data = await resp.json(content_type=None)
                    text = str(data.get("text") or "").strip() if isinstance(data, dict) else ""
                    return text or None
        except Exception as exc:
            logger.warning("Munito STT transcription failed: %s", exc)
            return None

    async def translate_text(
        self,
        text: str,
        target_language: str,
        *,
        model: str | None = None,
    ) -> str | None:
        """Translate a transcript cleanly into `target_language` without commentary."""
        if not self.is_configured or not text.strip() or not target_language.strip():
            return None

        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model or self.default_model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"You are a precise translator. Translate the user's speech transcript "
                        f"naturally and accurately into {target_language}. Preserve tone, slang, "
                        f"and meaning. Output ONLY the translated text without quotes, prefixes, "
                        f"or explanations."
                    ),
                },
                {"role": "user", "content": text},
            ],
            "temperature": 0.2,
            "stream": False,
        }
        timeout = aiohttp.ClientTimeout(total=45.0, connect=15.0)
        for tier in ("flex", "standard"):
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "munito-service-tier": tier,
            }
            try:
                async with self._client_session(timeout) as session:
                    async with session.post(
                        url, json=payload, headers=headers, timeout=timeout
                    ) as resp:
                        if resp.status in (500, 502, 503, 504) and tier == "flex":
                            continue
                        if resp.status >= 400:
                            err_txt = (await resp.text())[:200]
                            logger.warning("Munito translate HTTP %d: %s", resp.status, err_txt)
                            return None
                        data = await resp.json(content_type=None)
                        choices = data.get("choices") or []
                        if not choices:
                            return None
                        translated = str(
                            (choices[0].get("message") or {}).get("content") or ""
                        ).strip()
                        return translated or None
            except Exception as exc:
                logger.warning("Munito translation (%s) failed: %s", tier, exc)
                if tier == "flex":
                    continue
        return None

    async def generate_reply(
        self,
        prompt: str,
        context_text: str | None = None,
        image_bytes: bytes | None = None,
        image_mime: str = "image/jpeg",
        extra_images: list[bytes] | None = None,
        model: str | None = None,
        chat_id: int | None = None,
        user_id: int | None = None,
        user_name: str | None = None,
        attached_images: list[dict[str, Any]] | None = None,
        attached_files: list[dict[str, Any]] | None = None,
        attached_audio: list[dict[str, Any]] | None = None,
        attached_voices: list[dict[str, Any]] | None = None,
        attached_video_notes: list[dict[str, Any]] | None = None,
        audio_bytes: bytes | None = None,
        audio_filename: str | None = None,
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

        tz_name = (os.getenv("BOT_TIMEZONE") or "Europe/Kyiv").strip() or "Europe/Kyiv"
        try:
            from zoneinfo import ZoneInfo

            tz = ZoneInfo(tz_name)
            now_local = datetime.now(tz)
            tz_abbr = now_local.tzname() or tz_name
            current_dt_block = (
                f"<current_datetime>{now_local.strftime('%Y-%m-%d %H:%M')} "
                f"{tz_abbr} ({tz_name}, {now_local.strftime('%A')})</current_datetime>"
            )
        except Exception:
            now_utc = datetime.now(UTC)
            current_dt_block = f"<current_datetime>{now_utc.strftime('%Y-%m-%d %H:%M UTC (%A)')}</current_datetime>"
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
            memory_block = await asyncio.to_thread(
                self.memory_manager.build_memory_context_block,
                chat_id,
                full_text_prompt,
                user_id,
                user_name,
                include_style=not bool(style_block),
                include_retrieved=not bool(mem0_block),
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

        # Auto-transcribe speech from attached video/voice/audio via Munito STT
        if audio_bytes and "PYTEST_CURRENT_TEST" not in os.environ:
            transcript = await self.transcribe_audio(
                audio_bytes,
                filename=audio_filename or "audio.mp3",
            )
            if transcript:
                user_display_prompt += f"\n\n[Audio speech transcript]:\n{transcript[:3000]}"
                if self.chat_logger and chat_id is not None:
                    self.chat_logger.log_event(
                        chat_id,
                        "STT",
                        f"transcribed {len(transcript)} chars: {transcript[:120]!r}",
                    )

        # Stage extracted audio into sandbox workspace so run_python can inspect it too
        if audio_bytes and chat_id is not None and "PYTEST_CURRENT_TEST" not in os.environ:
            staged_audio = await self.sandbox_client.upload_file(
                session_id=f"chat_{chat_id}",
                filename=audio_filename or "input_audio.mp3",
                raw_bytes=audio_bytes,
            )
            if staged_audio:
                user_display_prompt += (
                    f"\n\n[Audio ready: '{staged_audio}' is available for `identify_music` (Shazam) "
                    f"and in your sandbox workspace.]"
                )

        user_content: list[dict[str, Any]] = []
        if user_display_prompt:
            user_content.append({"type": "text", "text": user_display_prompt})

        all_vision_images: list[bytes] = []
        if image_bytes:
            all_vision_images.append(image_bytes)
        if extra_images:
            all_vision_images.extend(img for img in extra_images[:3] if img)

        for img_raw in all_vision_images:
            b64_image = base64.b64encode(img_raw).decode("ascii")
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
        expired = [m for m, (exp_ts, _) in self._model_cooldowns.items() if now_ts >= exp_ts]
        for m in expired:
            self._model_cooldowns.pop(m, None)
        if self._announced_cooldowns:
            self._announced_cooldowns = {
                key for key in self._announced_cooldowns if key[2] == 0.0 or key[2] > now_ts
            }
            if len(self._announced_cooldowns) > 256:
                self._announced_cooldowns.clear()

        if image_bytes and use_fallback and target_model not in VISION_CAPABLE_MODELS:
            all_candidates = [m for m in AVAILABLE_MODELS if m in VISION_CAPABLE_MODELS]
            if not all_candidates:
                all_candidates = [target_model]
            else:
                logger.info(
                    "Auto-routing vision request away from non-vision model %s -> %s",
                    target_model,
                    all_candidates[0],
                )
        else:
            all_candidates = [target_model]
            if use_fallback:
                for m in AVAILABLE_MODELS:
                    if m in all_candidates:
                        continue
                    if image_bytes and m not in VISION_CAPABLE_MODELS:
                        continue
                    all_candidates.append(m)

        active_candidates = (
            [m for m in all_candidates if m not in self._model_cooldowns]
            if use_fallback
            else all_candidates
        )
        candidate_models = active_candidates or all_candidates

        original_model = target_model
        fallback_reason: str | None = None

        async with self._client_session(timeout) as session:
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
                if self.chat_logger:
                    self.chat_logger.log_model(
                        chat_id,
                        target_model,
                        "reasoning loop stall -> retrying with reasoning_effort=none",
                        level="WARN",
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
                    attached_voices=attached_voices,
                    attached_video_notes=attached_video_notes,
                    input_audio_bytes=audio_bytes,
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
            if self.chat_logger:
                self.chat_logger.log_model(
                    chat_id,
                    target_model,
                    f"tokens={t_tok} (in={p_tok}, out={c_tok})"
                    + (f" fallback={fallback_reason}" if fallback_reason else ""),
                )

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
    "VISION_CAPABLE_MODELS",
    "AIChatConfig",
    "AIChatStats",
    "AIChatTurn",
    "HybridMemoryManager",
    "MemoryEntry",
    "MemoryStats",
    "MunitoAIService",
    "UserDossier",
    "_ModelUnavailableError",
    "_parse_model_reset_ts",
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
