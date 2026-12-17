"""Constants, data models, noise gate, and bot identity helpers for Hybrid Long-Term Memory."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

EMBEDDING_DIM = 384
DEFAULT_DEDUP_THRESHOLD = 0.90
DEFAULT_RAG_MIN_SCORE = 0.72

# Noise filtering regexes and stop-reactions
_URL_RE = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
_COMMAND_RE = re.compile(r"^/[a-zA-Z0-9_а-яА-ЯіїєґІЇЄҐ]+")
_WORD_RE = re.compile(r"[a-zA-Zа-яА-ЯіїєґІЇЄҐёЁ0-9_]{2,}", re.UNICODE)

_NOISE_EXACT = frozenset(
    {
        "ок",
        "окей",
        "пон",
        "поняв",
        "зрозумів",
        "зрозуміло",
        "ахах",
        "ахаха",
        "ахахах",
        "хаха",
        "хахах",
        "хіхі",
        "лол",
        "кек",
        "база",
        "жиза",
        "імба",
        "крінж",
        "дякую",
        "спс",
        "спасибі",
        "так",
        "ні",
        "да",
        "нет",
        "неа",
        "угу",
        "ага",
        "ну",
        "хз",
        "норм",
        "супер",
        "клас",
        "кайф",
        "ok",
        "okay",
        "lol",
        "lmao",
        "rofl",
        "nice",
        "cool",
        "yes",
        "no",
        "yep",
        "nope",
        "thanks",
        "thx",
        "ty",
        "+",
        "++",
        "+++",
        "-",
        "--",
        "100%",
    }
)

BOT_NAME_VARIANTS = {
    "бард",
    "bard",
    "bard-bot",
    "bard_bot",
    "bard_taverna_bot",
    "@bard_taverna_bot",
    "бард-бот",
    "муніто",
    "бармен",
    "bard (@bard_taverna_bot)",
    "бард (@bard_taverna_bot)",
}


@dataclass(frozen=True)
class MemoryEntry:
    """Represents an episodic memory chunk or distilled tavern lore/fact."""

    id: int
    chat_id: int
    category: str
    subject: str
    content: str
    participants: str
    importance: float
    created_at: float
    updated_at: float
    score: float = 0.0


@dataclass(frozen=True)
class UserDossier:
    """Represents structured traits and notes about a specific chat member."""

    chat_id: int
    user_id: int
    username: str | None
    display_name: str
    traits: list[str]
    updated_at: float


@dataclass(frozen=True)
class MemoryStats:
    """Summary statistics of long-term memory for a chat."""

    chat_id: int
    total_memories: int = 0
    lore_count: int = 0
    episodic_count: int = 0
    dossier_count: int = 0
    buffered_turns: int = 0
    style_count: int = 0


@dataclass
class _BufferedTurn:
    user_name: str
    user_id: int | None
    content: str
    timestamp: float


def is_meaningful_message(text: str, min_chars: int = 8, min_words: int = 2) -> bool:
    """
    Smart Noise Gate: filters out commands, pure URLs, short one-word reactions,
    and low-signal chatter before indexing into long-term episodic and style memory.
    """
    if not text or not text.strip():
        return False

    stripped = text.strip()
    if _COMMAND_RE.match(stripped):
        return False

    without_urls = _URL_RE.sub("", stripped).strip()
    if not without_urls:
        return False

    clean_lower = re.sub(r"[^\w\s+]", "", without_urls.lower()).strip()
    if not clean_lower or clean_lower in _NOISE_EXACT:
        return False

    if re.fullmatch(r"[ахa-z0-9)+_-]+", clean_lower) and len(set(clean_lower)) <= 3:
        return False

    if len(without_urls) < min_chars:
        return False

    words = _WORD_RE.findall(without_urls)
    return len(words) >= min_words


def is_bot_identity(name: str) -> bool:
    """Check if the given display name or username refers to Bard himself."""
    clean = (name or "").strip().lower().lstrip("@")
    if not clean:
        return False
    if clean in BOT_NAME_VARIANTS:
        return True
    if "bard" in clean and "taverna" in clean:
        return True
    if clean.startswith("бард") or clean.startswith("bard"):
        return True
    return False


class ExceptionSuppressor:
    """Lightweight context manager for suppressing JSON parse errors."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return exc_type is not None
