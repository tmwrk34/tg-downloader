"""
Memory package for Munito AI (Hybrid SQLite+FTS5+384d, Mem0+Qdrant, Living Style Profiler).
"""

from __future__ import annotations

from services.memory.embedder import HybridEmbedder, cosine_similarity
from services.memory.manager import HybridMemoryManager
from services.memory.mem0 import LocalMem0Service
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
from services.memory.style_profiler import ChatStyleProfile, StyleProfilerService

__all__ = [
    "BOT_NAME_VARIANTS",
    "ChatStyleProfile",
    "DEFAULT_DEDUP_THRESHOLD",
    "DEFAULT_RAG_MIN_SCORE",
    "EMBEDDING_DIM",
    "ExceptionSuppressor",
    "HybridEmbedder",
    "HybridMemoryManager",
    "LocalMem0Service",
    "MemoryEntry",
    "MemoryStats",
    "StyleProfilerService",
    "UserDossier",
    "_BufferedTurn",
    "cosine_similarity",
    "is_bot_identity",
    "is_meaningful_message",
]
