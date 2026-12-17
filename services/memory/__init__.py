"""
Hybrid Long-Term Memory package for Munito AI.

Exports the public models, embedder, helpers, and `HybridMemoryManager`.
"""

from __future__ import annotations

from services.memory.embedder import HybridEmbedder, cosine_similarity
from services.memory.manager import HybridMemoryManager
from services.memory.models import (
    BOT_NAME_VARIANTS,
    DEFAULT_DEDUP_THRESHOLD,
    DEFAULT_RAG_MIN_SCORE,
    EMBEDDING_DIM,
    ExceptionSuppressor,
    MemoryEntry,
    MemoryStats,
    UserDossier,
    _BufferedTurn,
    is_bot_identity,
    is_meaningful_message,
)

__all__ = [
    "BOT_NAME_VARIANTS",
    "DEFAULT_DEDUP_THRESHOLD",
    "DEFAULT_RAG_MIN_SCORE",
    "EMBEDDING_DIM",
    "ExceptionSuppressor",
    "HybridEmbedder",
    "HybridMemoryManager",
    "MemoryEntry",
    "MemoryStats",
    "UserDossier",
    "_BufferedTurn",
    "cosine_similarity",
    "is_bot_identity",
    "is_meaningful_message",
]
