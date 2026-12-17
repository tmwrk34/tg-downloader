"""
Local Mem0 + Embedded Qdrant Memory Engine for Munito AI.

Runs 100% locally on disk (`./data/qdrant` + `./data/mem0`) with zero external
vector-DB containers, using Munito's OpenAI-compatible API for automatic fact
extraction, deduplication, and conflict resolution.

Context separation for Telegram group chats:
- Personal user memory: `user_id = f"chat:{chat_id}:user:{user_id}"`
- Shared group lore/events: `agent_id = f"chat:{chat_id}"`
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from services.memory.embedder import HybridEmbedder
from services.memory.models import EMBEDDING_DIM

logger = logging.getLogger(__name__)

_DEFAULT_MEM0_QDRANT_PATH = "./data/qdrant"
_DEFAULT_MEM0_DIR = "./data/mem0"
_COLLECTION_NAME = "bard_taverna_mem0"

# Custom fact extraction prompt tuned for lively multilingual Telegram group chats
_CUSTOM_FACT_EXTRACTION_PROMPT = """You are a memory extractor for a Telegram group chat assistant.
Extract concise, factual, self-contained memories from the conversation in the SAME language as the chat (Ukrainian, Russian, or English).
Focus on:
- Personal traits, hobbies, jobs, nicknames, RPG characters, preferences, and opinions of specific users.
- Shared group events, plans, inside jokes, running memes, and decisions.
Ignore empty small talk, filler ("ок", "лол", "ахах", "привет"), and generic bot pleasantries.
Return JSON strictly as: {"facts": ["fact 1", "fact 2"]} (or {"facts": []} if nothing worth remembering)."""


def _ensure_mem0_env(mem0_dir: str | Path) -> None:
    """Configure MEM0_DIR and disable PostHog telemetry before importing mem0."""
    target = Path(mem0_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MEM0_DIR", str(target))
    os.environ.setdefault("MEM0_TELEMETRY", "false")


class _LocalHybridEmbedder:
    """
    Lightweight local embedder for Mem0 backed by `HybridEmbedder`.

    Uses ONNX `fastembed` when installed, or falls back to the 384-d deterministic
    multilingual subword + character n-gram projection — zero heavy ML dependencies
    and works out of the box on Raspberry Pi ARM64.
    """

    def __init__(self, config: Any = None) -> None:
        self.config = config
        self._embedder = HybridEmbedder()

    def embed(self, text: str, memory_action: str | None = None) -> list[float]:
        vec = self._embedder.embed(str(text or ""))
        return [float(x) for x in vec.tolist()]

    def embed_batch(self, texts: list[str], memory_action: str = "add") -> list[list[float]]:
        return [self.embed(t, memory_action) for t in texts]


def _format_user_scope(chat_id: int, user_id: int) -> str:
    return f"chat:{chat_id}:user:{user_id}"


def _format_chat_scope(chat_id: int) -> str:
    return f"chat:{chat_id}"


class LocalMem0Service:
    """
    Thread-safe, async-friendly wrapper around local `mem0.Memory` + embedded Qdrant.

    Designed for non-blocking background writes (`asyncio.create_task`) and fast
    context retrieval with graceful degradation if Mem0 is unavailable.
    """

    def __init__(
        self,
        api_key: str | None,
        base_url: str,
        model: str,
        qdrant_path: str | Path = _DEFAULT_MEM0_QDRANT_PATH,
        mem0_dir: str | Path = _DEFAULT_MEM0_DIR,
        enabled: bool = True,
    ) -> None:
        self.api_key = (api_key or "").strip() or None
        self.base_url = (base_url or "https://api.munito.ai/inference/v1").strip().rstrip("/")
        self.model = model
        self.qdrant_path = Path(qdrant_path)
        self.mem0_dir = Path(mem0_dir)
        self.enabled = bool(enabled and self.api_key)

        self._lock = threading.RLock()
        self._memory: Any = None
        self._init_error: str | None = None
        self._passive_buffers: dict[int, list[dict[str, str]]] = {}
        self._exchange_buffers: dict[int, list[dict[str, str]]] = {}
        self._exchange_first_ts: dict[int, float] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._last_bg_write_ts: float = 0.0
        self._bg_min_interval: float = 60.0
        self._exchange_batch_size: int = 3
        self._exchange_max_wait: float = 180.0
        self._max_writes_per_hour: int = max(
            1, int(os.getenv("MEM0_MAX_WRITES_PER_HOUR", "12") or "12")
        )
        self._write_timestamps: deque[float] = deque()
        self._bg_write_lock: asyncio.Lock | None = None

    @property
    def is_available(self) -> bool:
        return self.enabled and self._init_error is None

    def _get_memory(self) -> Any:
        """Lazily initialize Mem0 with local on-disk Qdrant and Munito OpenAI-compatible LLM."""
        if not self.enabled:
            return None
        with self._lock:
            if self._memory is not None:
                return self._memory
            if self._init_error is not None:
                return None
            try:
                _ensure_mem0_env(self.mem0_dir)
                self.qdrant_path.mkdir(parents=True, exist_ok=True)

                from mem0 import Memory

                config: dict[str, Any] = {
                    "version": "v1.1",
                    "custom_fact_extraction_prompt": _CUSTOM_FACT_EXTRACTION_PROMPT,
                    "llm": {
                        "provider": "openai",
                        "config": {
                            "model": self.model,
                            "api_key": self.api_key,
                            "openai_base_url": self.base_url,
                            "temperature": 0.1,
                            "max_tokens": 1000,
                        },
                    },
                    "embedder": {
                        "provider": "openai",
                        "config": {
                            "api_key": self.api_key,
                            "openai_base_url": self.base_url,
                            "embedding_dims": EMBEDDING_DIM,
                        },
                    },
                    "vector_store": {
                        "provider": "qdrant",
                        "config": {
                            "collection_name": _COLLECTION_NAME,
                            "path": str(self.qdrant_path.resolve()),
                            "embedding_model_dims": EMBEDDING_DIM,
                            "on_disk": True,
                        },
                    },
                    "history_db_path": str((self.mem0_dir / "history.db").resolve()),
                }

                mem = Memory.from_config(config)
                # Use our lightweight local 384-d hybrid embedder so Mem0 runs 100% locally
                # without needing an external /embeddings endpoint or heavy PyTorch models.
                mem.embedding_model = _LocalHybridEmbedder()
                self._memory = mem
                logger.info(
                    "Local Mem0 + Qdrant initialized (qdrant=%s, model=%s)",
                    self.qdrant_path,
                    self.model,
                )
                return self._memory
            except Exception as exc:
                self._init_error = str(exc)
                logger.warning("Failed to initialize local Mem0 engine: %s", exc)
                return None

    def _track_task(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _sync_add(
        self,
        messages: list[dict[str, str]],
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        infer: bool = True,
    ) -> dict[str, Any] | None:
        mem = self._get_memory()
        if mem is None:
            return None
        with self._lock:
            kwargs: dict[str, Any] = {"infer": infer}
            if user_id:
                kwargs["user_id"] = user_id
            if agent_id:
                kwargs["agent_id"] = agent_id
            if metadata:
                kwargs["metadata"] = metadata
            return mem.add(messages, **kwargs)

    def _sync_search(
        self,
        query: str,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        mem = self._get_memory()
        if mem is None or not (query or "").strip():
            return []
        with self._lock:
            filters: dict[str, Any] = {}
            if user_id:
                filters["user_id"] = user_id
            if agent_id:
                filters["agent_id"] = agent_id
            kwargs: dict[str, Any] = {"limit": limit}
            if filters:
                kwargs["filters"] = filters
            raw = mem.search(query.strip(), **kwargs)
            if isinstance(raw, dict):
                return list(raw.get("results") or [])
            if isinstance(raw, list):
                return raw
            return []

    def _sync_get_all(
        self,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        mem = self._get_memory()
        if mem is None:
            return []
        with self._lock:
            filters: dict[str, Any] = {}
            if user_id:
                filters["user_id"] = user_id
            if agent_id:
                filters["agent_id"] = agent_id
            kwargs: dict[str, Any] = {"limit": limit}
            if filters:
                kwargs["filters"] = filters
            raw = mem.get_all(**kwargs)
            if isinstance(raw, dict):
                return list(raw.get("results") or [])
            if isinstance(raw, list):
                return raw
            return []

    def _sync_delete_all(
        self,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
    ) -> None:
        mem = self._get_memory()
        if mem is None:
            return
        with self._lock:
            filters: dict[str, Any] = {}
            if user_id:
                filters["user_id"] = user_id
            if agent_id:
                filters["agent_id"] = agent_id
            if filters:
                mem.delete_all(filters=filters)
            else:
                mem.delete_all()

    def _get_bg_lock(self) -> asyncio.Lock:
        if self._bg_write_lock is None:
            self._bg_write_lock = asyncio.Lock()
        return self._bg_write_lock

    def _can_consume_hourly_budget(self, now: float | None = None) -> bool:
        """Check rolling 1-hour Mem0 LLM write budget without consuming a slot."""
        ts = time.monotonic() if now is None else now
        cutoff = ts - 3600.0
        with self._lock:
            while self._write_timestamps and self._write_timestamps[0] < cutoff:
                self._write_timestamps.popleft()
            return len(self._write_timestamps) < self._max_writes_per_hour

    def _record_bg_write(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        cutoff = ts - 3600.0
        with self._lock:
            while self._write_timestamps and self._write_timestamps[0] < cutoff:
                self._write_timestamps.popleft()
            self._write_timestamps.append(ts)
            self._last_bg_write_ts = ts

    def schedule_exchange_extraction(
        self,
        chat_id: int,
        user_id: int | None,
        user_name: str | None,
        user_text: str,
        assistant_text: str,
    ) -> None:
        """
        Buffer bot exchanges per chat and flush in grouped batches to Mem0.
        Throttled by both minimum interval and a rolling hourly LLM write budget
        (`MEM0_MAX_WRITES_PER_HOUR`, default 12/hr) so active chats never spam the API.
        """
        if not self.is_available:
            return

        now = time.monotonic()
        speaker = user_name or "User"
        with self._lock:
            buf = self._exchange_buffers.setdefault(chat_id, [])
            if not buf:
                self._exchange_first_ts[chat_id] = now
            buf.append({"role": "user", "content": f"[{speaker}]: {user_text}"})
            buf.append({"role": "assistant", "content": assistant_text})

            exchanges_count = len(buf) // 2
            waited = now - self._exchange_first_ts.get(chat_id, now)
            ready = (
                exchanges_count >= self._exchange_batch_size or waited >= self._exchange_max_wait
            )
            if not ready or not self._can_consume_hourly_budget(now):
                # Cap buffer size if hourly budget is exhausted so RAM stays bounded
                if len(buf) > self._exchange_batch_size * 4:
                    del buf[: len(buf) - self._exchange_batch_size * 4]
                return

            batch = buf[:]
            buf.clear()
            self._exchange_first_ts.pop(chat_id, None)

        async def _worker() -> None:
            try:
                async with self._get_bg_lock():
                    cur = time.monotonic()
                    if not self._can_consume_hourly_budget(cur):
                        return
                    elapsed = cur - self._last_bg_write_ts
                    if elapsed < self._bg_min_interval:
                        await asyncio.sleep(self._bg_min_interval - elapsed)
                    else:
                        await asyncio.sleep(3.0)
                    if not self._can_consume_hourly_budget():
                        return
                    self._record_bg_write()
                    await asyncio.to_thread(
                        self._sync_add,
                        batch,
                        agent_id=_format_chat_scope(chat_id),
                        metadata={
                            "chat_id": chat_id,
                            "user_id": user_id,
                            "user_name": speaker,
                            "scope": "group",
                        },
                    )
            except Exception as exc:
                logger.debug("Background Mem0 exchange extraction failed: %s", exc)

        try:
            task = asyncio.create_task(_worker())
            self._track_task(task)
        except RuntimeError:
            # No running event loop (e.g. sync unit tests)
            pass

    def buffer_passive_message(
        self,
        chat_id: int,
        user_id: int | None,
        user_name: str,
        content: str,
        batch_size: int = 20,
    ) -> bool:
        """
        Buffer passive group chat messages and trigger background Mem0 extraction
        every `batch_size` meaningful messages within the hourly LLM write cap.
        Returns True if a flush was scheduled.
        """
        if not self.is_available or not (content or "").strip():
            return False

        with self._lock:
            buf = self._passive_buffers.setdefault(chat_id, [])
            buf.append({"role": "user", "content": f"[{user_name}]: {content.strip()}"})
            if len(buf) < batch_size:
                return False
            if not self._can_consume_hourly_budget():
                # Keep only the most recent window while rate-limited
                del buf[: len(buf) - batch_size]
                return False
            batch = buf[:]
            buf.clear()

        async def _worker() -> None:
            try:
                async with self._get_bg_lock():
                    if not self._can_consume_hourly_budget():
                        return
                    elapsed = time.monotonic() - self._last_bg_write_ts
                    if elapsed < self._bg_min_interval:
                        await asyncio.sleep(self._bg_min_interval - elapsed)
                    if not self._can_consume_hourly_budget():
                        return
                    self._record_bg_write()
                    await asyncio.to_thread(
                        self._sync_add,
                        batch,
                        agent_id=_format_chat_scope(chat_id),
                        metadata={"chat_id": chat_id, "scope": "passive_group"},
                    )
            except Exception as exc:
                logger.debug("Background Mem0 passive batch extraction failed: %s", exc)

        try:
            task = asyncio.create_task(_worker())
            self._track_task(task)
            return True
        except RuntimeError:
            return False

    async def build_memory_block(
        self,
        chat_id: int,
        query: str,
        user_id: int | None = None,
        user_name: str | None = None,
        limit_user: int = 5,
        limit_chat: int = 5,
    ) -> str:
        """Retrieve relevant personal + group memories from local Mem0 and format as XML."""
        if not self.is_available or not (query or "").strip():
            return ""

        user_items: list[str] = []
        chat_items: list[str] = []

        try:
            if user_id is not None:
                raw_user = await asyncio.to_thread(
                    self._sync_search,
                    query,
                    user_id=_format_user_scope(chat_id, user_id),
                    limit=limit_user,
                )
                for item in raw_user:
                    text = str(item.get("memory") or "").strip()
                    if text and text not in user_items:
                        user_items.append(text)

            raw_chat = await asyncio.to_thread(
                self._sync_search,
                query,
                agent_id=_format_chat_scope(chat_id),
                limit=limit_chat,
            )
            for item in raw_chat:
                text = str(item.get("memory") or "").strip()
                if text and text not in chat_items and text not in user_items:
                    chat_items.append(text)
        except Exception as exc:
            logger.debug("Mem0 search failed: %s", exc)
            return ""

        if not user_items and not chat_items:
            return ""

        parts: list[str] = ["<mem0_long_term_memory>"]
        if user_items:
            label = user_name or f"user_{user_id}"
            parts.append(f'  <personal_facts user="{label}">')
            for fact in user_items:
                parts.append(f"    - {fact}")
            parts.append("  </personal_facts>")
        if chat_items:
            parts.append("  <group_facts>")
            for fact in chat_items:
                parts.append(f"    - {fact}")
            parts.append("  </group_facts>")
        parts.append("</mem0_long_term_memory>")
        return "\n".join(parts)

    async def search_memories(
        self,
        chat_id: int,
        query: str,
        user_id: int | None = None,
        limit: int = 6,
    ) -> list[str]:
        """Search both group and optional user memories for tool calls."""
        if not self.is_available:
            return []
        found: list[str] = []
        try:
            raw_chat = await asyncio.to_thread(
                self._sync_search,
                query,
                agent_id=_format_chat_scope(chat_id),
                limit=limit,
            )
            for item in raw_chat:
                t = str(item.get("memory") or "").strip()
                if t and t not in found:
                    found.append(t)
            if user_id is not None:
                raw_user = await asyncio.to_thread(
                    self._sync_search,
                    query,
                    user_id=_format_user_scope(chat_id, user_id),
                    limit=limit,
                )
                for item in raw_user:
                    t = str(item.get("memory") or "").strip()
                    if t and t not in found:
                        found.append(t)
        except Exception as exc:
            logger.debug("Mem0 search_memories failed: %s", exc)
        return found[:limit]

    async def clear_chat(self, chat_id: int) -> None:
        """Delete group memories for a chat from local Mem0."""
        if not self.is_available:
            return
        try:
            await asyncio.to_thread(self._sync_delete_all, agent_id=_format_chat_scope(chat_id))
        except Exception as exc:
            logger.debug("Mem0 clear_chat failed: %s", exc)

    async def aclose(self) -> None:
        """Cancel pending background extraction tasks and release embedded Qdrant file lock."""
        pending = list(self._bg_tasks)
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()

        with self._lock:
            mem = self._memory
            self._memory = None
            if mem is not None:
                vs = getattr(mem, "vector_store", None)
                client = getattr(vs, "client", None)
                close_fn = getattr(client, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception as exc:
                        logger.debug("Qdrant client close warning: %s", exc)
