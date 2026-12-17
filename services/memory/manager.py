"""Hybrid Long-Term Memory Manager (SQLite WAL + FTS5 BM25 + 384-d cosine vector search)."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from services.memory.dossiers import _DossierMixin
from services.memory.embedder import HybridEmbedder
from services.memory.models import (
    _COMMAND_RE,
    _URL_RE,
    _WORD_RE,
    DEFAULT_DEDUP_THRESHOLD,
    DEFAULT_RAG_MIN_SCORE,
    EMBEDDING_DIM,
    MemoryEntry,
    MemoryStats,
    _BufferedTurn,
    is_bot_identity,
    is_meaningful_message,
)

logger = logging.getLogger(__name__)


class HybridMemoryManager(_DossierMixin):
    """
    Manages long-term episodic memories, tavern lore, and user dossiers
    using SQLite WAL + FTS5 BM25 + 384-d vector embeddings.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        lock: threading.RLock,
        db_path: str | Path | None = None,
        embedder: HybridEmbedder | None = None,
        episode_chunk_size: int = 5,
        episode_max_gap_seconds: float = 600.0,
    ) -> None:
        self._conn = conn
        self._lock = lock
        self._embedder = embedder or HybridEmbedder()
        self.episode_chunk_size = episode_chunk_size
        self.episode_max_gap_seconds = episode_max_gap_seconds
        self._episode_buffers: dict[int, list[_BufferedTurn]] = {}
        self._db_path = str(db_path) if db_path else ":memory:"

        self._init_tables()

    def _init_tables(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    category TEXT NOT NULL DEFAULT 'episodic',
                    subject TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    participants TEXT NOT NULL DEFAULT '',
                    embedding BLOB NOT NULL,
                    importance REAL NOT NULL DEFAULT 1.0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_memories_chat ON ai_memories (chat_id, category, updated_at DESC);"
            )

            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS ai_memories_fts USING fts5(
                    content,
                    subject,
                    category,
                    participants,
                    chat_id UNINDEXED,
                    memory_id UNINDEXED,
                    tokenize='unicode61'
                )
                """
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_user_dossiers (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    display_name TEXT NOT NULL,
                    traits_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, user_id)
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_dossiers_chat ON ai_user_dossiers (chat_id, display_name);"
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_chat_style (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    user_id INTEGER,
                    phrase TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_style_chat ON ai_chat_style (chat_id, created_at DESC);"
            )
            self._conn.commit()

    def add_memory(
        self,
        chat_id: int,
        content: str,
        category: str = "episodic",
        subject: str = "",
        participants: str = "",
        importance: float | None = None,
        dedup_threshold: float = DEFAULT_DEDUP_THRESHOLD,
        max_memories_per_chat: int = 500,
    ) -> tuple[MemoryEntry, bool]:
        """
        Store a memory or fact in the hybrid index.
        Deduplicates against existing memories in `chat_id`: if cosine similarity > `dedup_threshold`,
        updates the existing record instead of inserting a duplicate.
        Returns `(MemoryEntry, is_new)`.
        """
        clean_content = content.strip()
        clean_subject = subject.strip()
        clean_category = (category or "episodic").strip().lower()
        if importance is None:
            importance = 1.5 if clean_category in ("lore", "fact", "inside_joke", "rule") else 1.0

        embed_text = f"{clean_subject}: {clean_content}" if clean_subject else clean_content
        vec = self._embedder.embed(embed_text)
        vec_bytes = vec.tobytes()
        now = time.time()

        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT id, category, subject, content, participants, embedding, importance, created_at
                FROM ai_memories
                WHERE chat_id = ?
                """,
                (chat_id,),
            )
            rows = cursor.fetchall()

            best_match_id: int | None = None
            best_sim = -1.0
            best_row: tuple[Any, ...] | None = None

            for row in rows:
                existing_vec = np.frombuffer(row[5], dtype=np.float32)
                if existing_vec.size == EMBEDDING_DIM:
                    sim = float(np.dot(vec, existing_vec))
                    if sim > best_sim:
                        best_sim = sim
                        best_match_id = int(row[0])
                        best_row = row

            if best_match_id is not None and best_row is not None and best_sim >= dedup_threshold:
                merged_importance = max(float(best_row[6]), importance)
                merged_subject = clean_subject or str(best_row[2])
                merged_participants = participants.strip() or str(best_row[4])
                merged_category = (
                    clean_category if clean_category != "episodic" else str(best_row[1])
                )

                self._conn.execute(
                    """
                    UPDATE ai_memories
                    SET category = ?, subject = ?, content = ?, participants = ?,
                        embedding = ?, importance = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        merged_category,
                        merged_subject,
                        clean_content,
                        merged_participants,
                        vec_bytes,
                        merged_importance,
                        now,
                        best_match_id,
                    ),
                )
                self._conn.execute(
                    "DELETE FROM ai_memories_fts WHERE memory_id = ?",
                    (best_match_id,),
                )
                self._conn.execute(
                    """
                    INSERT INTO ai_memories_fts (content, subject, category, participants, chat_id, memory_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_content,
                        merged_subject,
                        merged_category,
                        merged_participants,
                        chat_id,
                        best_match_id,
                    ),
                )
                self._conn.commit()
                return (
                    MemoryEntry(
                        id=best_match_id,
                        chat_id=chat_id,
                        category=merged_category,
                        subject=merged_subject,
                        content=clean_content,
                        participants=merged_participants,
                        importance=merged_importance,
                        created_at=float(best_row[7]),
                        updated_at=now,
                        score=best_sim,
                    ),
                    False,
                )

            cursor.execute(
                """
                INSERT INTO ai_memories (
                    chat_id, category, subject, content, participants, embedding, importance, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    clean_category,
                    clean_subject,
                    clean_content,
                    participants.strip(),
                    vec_bytes,
                    importance,
                    now,
                    now,
                ),
            )
            mem_id = int(cursor.lastrowid or 0)
            self._conn.execute(
                """
                INSERT INTO ai_memories_fts (content, subject, category, participants, chat_id, memory_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_content,
                    clean_subject,
                    clean_category,
                    participants.strip(),
                    chat_id,
                    mem_id,
                ),
            )

            cursor.execute(
                "SELECT COUNT(*) FROM ai_memories WHERE chat_id = ?",
                (chat_id,),
            )
            total_row = cursor.fetchone()
            if total_row and int(total_row[0]) > max_memories_per_chat:
                cursor.execute(
                    """
                    SELECT id FROM ai_memories
                    WHERE chat_id = ?
                    ORDER BY importance ASC, updated_at ASC
                    LIMIT ?
                    """,
                    (chat_id, int(total_row[0]) - max_memories_per_chat),
                )
                to_prune = [int(r[0]) for r in cursor.fetchall()]
                for pid in to_prune:
                    self._conn.execute("DELETE FROM ai_memories WHERE id = ?", (pid,))
                    self._conn.execute("DELETE FROM ai_memories_fts WHERE memory_id = ?", (pid,))

            self._conn.commit()

            return (
                MemoryEntry(
                    id=mem_id,
                    chat_id=chat_id,
                    category=clean_category,
                    subject=clean_subject,
                    content=clean_content,
                    participants=participants.strip(),
                    importance=importance,
                    created_at=now,
                    updated_at=now,
                    score=1.0,
                ),
                True,
            )

    def search_memories(
        self,
        chat_id: int,
        query: str,
        top_k: int = 3,
        min_score: float = DEFAULT_RAG_MIN_SCORE,
        exclude_exact: str | None = None,
    ) -> list[MemoryEntry]:
        """
        Execute hybrid search combining:
        1. Dense 384-d cosine similarity
        2. SQLite FTS5 BM25 lexical matching (including prefix stems for morphology)
        3. Subject/keyword overlap and importance calibration
        Returns top-K memories with calibrated hybrid score >= `min_score`.
        """
        if not query or not query.strip() or top_k <= 0:
            return []

        q_clean = query.strip()
        q_vec = self._embedder.embed(q_clean)
        q_words = [w.lower() for w in _WORD_RE.findall(q_clean) if len(w) >= 3]
        q_stems = {w[:4] for w in q_words if len(w) >= 4}

        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT id, chat_id, category, subject, content, participants, embedding, importance, created_at, updated_at
                FROM ai_memories
                WHERE chat_id = ?
                """,
                (chat_id,),
            )
            rows = cursor.fetchall()
            if not rows:
                return []

            bm25_scores: dict[int, float] = {}
            if q_words:
                fts_terms: list[str] = []
                for w in q_words[:10]:
                    safe_w = re.sub(r"[^a-zA-Zа-яА-ЯіїєґІЇЄҐёЁ0-9]", "", w)
                    if len(safe_w) >= 4:
                        fts_terms.append(f'"{safe_w[:4]}"*')
                    elif len(safe_w) >= 2:
                        fts_terms.append(f'"{safe_w}"*')

                if fts_terms:
                    fts_query = " OR ".join(fts_terms)
                    try:
                        cursor.execute(
                            """
                            SELECT memory_id, bm25(ai_memories_fts)
                            FROM ai_memories_fts
                            WHERE ai_memories_fts MATCH ? AND CAST(chat_id AS INTEGER) = ?
                            LIMIT 30
                            """,
                            (fts_query, int(chat_id)),
                        )
                        for m_id, raw_bm25 in cursor.fetchall():
                            pos_bm25 = abs(float(raw_bm25))
                            bm25_scores[int(m_id)] = min(1.0, (pos_bm25 + 0.5) / (pos_bm25 + 1.2))
                    except sqlite3.OperationalError as e:
                        logger.debug("FTS5 query fallback: %s", e)

            scored_entries: list[MemoryEntry] = []
            exclude_norm = exclude_exact.strip().lower() if exclude_exact else None

            for row in rows:
                mem_id = int(row[0])
                content_str = str(row[4])
                if exclude_norm and content_str.strip().lower() == exclude_norm:
                    continue

                subject_str = str(row[3])
                participants_str = str(row[5])
                emb_bytes = row[6]
                importance = float(row[7])

                mem_vec = np.frombuffer(emb_bytes, dtype=np.float32)
                vec_sim = (
                    max(0.0, float(np.dot(q_vec, mem_vec)))
                    if mem_vec.size == EMBEDDING_DIM
                    else 0.0
                )
                lex_score = bm25_scores.get(mem_id, 0.0)

                doc_text_lower = f"{subject_str} {content_str} {participants_str}".lower()
                doc_words = _WORD_RE.findall(doc_text_lower)
                doc_stems = {w[:4] for w in doc_words if len(w) >= 4}

                stem_overlap = 0.0
                if q_stems and doc_stems:
                    matched_stems = len(q_stems & doc_stems)
                    if matched_stems > 0:
                        stem_overlap = min(1.0, matched_stems / max(1, min(len(q_stems), 3)))

                raw_hybrid = (
                    0.50 * min(1.0, vec_sim * 1.45) + 0.30 * lex_score + 0.20 * stem_overlap
                )
                if vec_sim >= 0.12 and (lex_score > 0.0 or stem_overlap > 0.0):
                    raw_hybrid = max(
                        raw_hybrid,
                        0.72 + 0.15 * min(1.0, vec_sim) + 0.10 * stem_overlap,
                    )
                elif vec_sim >= 0.55:
                    raw_hybrid = max(raw_hybrid, min(0.98, vec_sim * 1.25))

                calibrated_score = min(1.0, raw_hybrid * min(1.15, 0.90 + 0.10 * importance))

                if calibrated_score >= min_score:
                    scored_entries.append(
                        MemoryEntry(
                            id=mem_id,
                            chat_id=int(row[1]),
                            category=str(row[2]),
                            subject=subject_str,
                            content=content_str,
                            participants=participants_str,
                            importance=importance,
                            created_at=float(row[8]),
                            updated_at=float(row[9]),
                            score=round(calibrated_score, 4),
                        )
                    )

            scored_entries.sort(key=lambda e: (e.score, e.updated_at), reverse=True)
            return scored_entries[:top_k]

    def forget_memory(self, chat_id: int, query: str) -> list[MemoryEntry]:
        """
        Find and delete memories matching `query` in `chat_id`.
        Returns the list of removed MemoryEntry items.
        """
        matches = self.search_memories(chat_id, query, top_k=3, min_score=0.45)
        if not matches:
            q_low = query.strip().lower()
            with self._lock:
                cursor = self._conn.cursor()
                cursor.execute(
                    """
                    SELECT id, chat_id, category, subject, content, participants, importance, created_at, updated_at
                    FROM ai_memories
                    WHERE chat_id = ? AND (LOWER(content) LIKE ? OR LOWER(subject) LIKE ?)
                    ORDER BY updated_at DESC LIMIT 3
                    """,
                    (chat_id, f"%{q_low}%", f"%{q_low}%"),
                )
                matches = [
                    MemoryEntry(
                        id=int(r[0]),
                        chat_id=int(r[1]),
                        category=str(r[2]),
                        subject=str(r[3]),
                        content=str(r[4]),
                        participants=str(r[5]),
                        importance=float(r[6]),
                        created_at=float(r[7]),
                        updated_at=float(r[8]),
                        score=1.0,
                    )
                    for r in cursor.fetchall()
                ]

        if not matches:
            return []

        to_remove = [matches[0]] + [m for m in matches[1:] if m.score >= 0.80]
        with self._lock:
            for item in to_remove:
                self._conn.execute(
                    "DELETE FROM ai_memories WHERE id = ? AND chat_id = ?",
                    (item.id, chat_id),
                )
                self._conn.execute(
                    "DELETE FROM ai_memories_fts WHERE memory_id = ?",
                    (item.id,),
                )
            self._conn.commit()
        return to_remove

    def get_chat_lore(self, chat_id: int, limit: int = 8) -> list[MemoryEntry]:
        """Fetch distilled tavern lore, facts, and inside jokes for `chat_id`."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT id, chat_id, category, subject, content, participants, importance, created_at, updated_at
                FROM ai_memories
                WHERE chat_id = ? AND category IN ('lore', 'fact', 'inside_joke', 'rule', 'preference', 'event')
                ORDER BY importance DESC, updated_at DESC
                LIMIT ?
                """,
                (chat_id, limit),
            )
            return [
                MemoryEntry(
                    id=int(r[0]),
                    chat_id=int(r[1]),
                    category=str(r[2]),
                    subject=str(r[3]),
                    content=str(r[4]),
                    participants=str(r[5]),
                    importance=float(r[6]),
                    created_at=float(r[7]),
                    updated_at=float(r[8]),
                    score=1.0,
                )
                for r in cursor.fetchall()
            ]

    def record_chat_style(
        self,
        chat_id: int,
        user_name: str,
        phrase: str,
        user_id: int | None = None,
        max_samples_per_chat: int = 40,
    ) -> bool:
        """
        Record a distinctive short chat turn into the chat's vernacular & style memory.
        Filters out bot's own outputs and repetitive phrases.
        """
        clean_name = (user_name or "").strip()
        clean_phrase = phrase.strip()
        if not clean_phrase or is_bot_identity(clean_name):
            return False

        if len(clean_phrase) < 8 or len(clean_phrase) > 180:
            return False

        words = _WORD_RE.findall(clean_phrase)
        if len(words) < 2 or len(words) > 25:
            return False

        if _COMMAND_RE.match(clean_phrase) or _URL_RE.search(clean_phrase):
            return False

        now = time.time()
        phrase_low = clean_phrase.lower()

        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT id, phrase FROM ai_chat_style
                WHERE chat_id = ?
                ORDER BY created_at DESC LIMIT 20
                """,
                (chat_id,),
            )
            recent = cursor.fetchall()
            for _r_id, r_phrase in recent:
                r_low = str(r_phrase).strip().lower()
                if phrase_low == r_low or phrase_low in r_low or r_low in phrase_low:
                    return False

            cursor.execute(
                """
                INSERT INTO ai_chat_style (chat_id, user_name, user_id, phrase, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chat_id, clean_name, user_id, clean_phrase, now),
            )

            cursor.execute("SELECT COUNT(*) FROM ai_chat_style WHERE chat_id = ?", (chat_id,))
            cnt_row = cursor.fetchone()
            if cnt_row and int(cnt_row[0]) > max_samples_per_chat:
                cursor.execute(
                    """
                    DELETE FROM ai_chat_style
                    WHERE id IN (
                        SELECT id FROM ai_chat_style
                        WHERE chat_id = ?
                        ORDER BY created_at ASC
                        LIMIT ?
                    )
                    """,
                    (chat_id, int(cnt_row[0]) - max_samples_per_chat),
                )
            self._conn.commit()
            return True

    def get_chat_style_samples(self, chat_id: int, limit: int = 6) -> list[dict[str, str]]:
        """Retrieve recent vernacular and style pearls for `chat_id`."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT user_name, phrase
                FROM ai_chat_style
                WHERE chat_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (chat_id, limit),
            )
            return [{"user_name": str(r[0]), "phrase": str(r[1])} for r in cursor.fetchall()]

    def get_recent_events(self, chat_id: int, limit: int = 2) -> list[MemoryEntry]:
        """Fetch the most recent episodic scene chunks or events for `chat_id`."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT id, chat_id, category, subject, content, participants, importance, created_at, updated_at
                FROM ai_memories
                WHERE chat_id = ? AND category IN ('episodic', 'event')
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (chat_id, limit),
            )
            return [
                MemoryEntry(
                    id=int(r[0]),
                    chat_id=int(r[1]),
                    category=str(r[2]),
                    subject=str(r[3]),
                    content=str(r[4]),
                    participants=str(r[5]),
                    importance=float(r[6]),
                    created_at=float(r[7]),
                    updated_at=float(r[8]),
                    score=1.0,
                )
                for r in cursor.fetchall()
            ]

    def ingest_passive_turn(
        self,
        chat_id: int,
        user_name: str | None,
        user_id: int | None,
        content: str,
    ) -> MemoryEntry | None:
        """
        Passively evaluate an incoming turn via Smart Noise Gate.
        Captures chat style / vernacular pearls and buffers turns into episodic scenes.
        """
        if not is_meaningful_message(content):
            return None

        now = time.time()
        speaker = (user_name or "User").strip()

        if not is_bot_identity(speaker):
            self.record_chat_style(chat_id, speaker, content, user_id=user_id)

        buf = self._episode_buffers.setdefault(chat_id, [])

        flushed_entry: MemoryEntry | None = None
        if buf and (now - buf[-1].timestamp) > self.episode_max_gap_seconds:
            flushed_entry = self.flush_episode_buffer(chat_id)
            buf = self._episode_buffers.setdefault(chat_id, [])

        buf.append(
            _BufferedTurn(
                user_name=speaker,
                user_id=user_id,
                content=content.strip(),
                timestamp=now,
            )
        )

        if len(buf) >= self.episode_chunk_size:
            return self.flush_episode_buffer(chat_id)

        return flushed_entry

    def flush_episode_buffer(self, chat_id: int) -> MemoryEntry | None:
        """Flush buffered turns for `chat_id` into a single coherent episodic memory chunk."""
        buf = self._episode_buffers.pop(chat_id, [])
        if not buf:
            return None

        participants_ordered: list[str] = []
        lines: list[str] = []
        for t in buf:
            if t.user_name not in participants_ordered:
                participants_ordered.append(t.user_name)
            lines.append(f"[{t.user_name}]: {t.content}")

        chunk_text = "\n".join(lines)
        participants_str = ", ".join(participants_ordered)
        subject_str = f"Діалог ({participants_str})"
        entry, _ = self.add_memory(
            chat_id=chat_id,
            content=chunk_text,
            category="episodic",
            subject=subject_str,
            participants=participants_str,
            importance=1.0,
        )
        return entry

    def get_stats(self, chat_id: int) -> MemoryStats:
        """Return memory counts for `chat_id`."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT
                    COUNT(*),
                    SUM(CASE WHEN category != 'episodic' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN category = 'episodic' THEN 1 ELSE 0 END)
                FROM ai_memories
                WHERE chat_id = ?
                """,
                (chat_id,),
            )
            row = cursor.fetchone()
            total_mem = int(row[0] or 0) if row else 0
            lore_cnt = int(row[1] or 0) if row else 0
            ep_cnt = int(row[2] or 0) if row else 0

            cursor.execute(
                "SELECT COUNT(*) FROM ai_user_dossiers WHERE chat_id = ?",
                (chat_id,),
            )
            d_row = cursor.fetchone()
            dossier_cnt = int(d_row[0] or 0) if d_row else 0

            cursor.execute(
                "SELECT COUNT(*) FROM ai_chat_style WHERE chat_id = ?",
                (chat_id,),
            )
            s_row = cursor.fetchone()
            style_cnt = int(s_row[0] or 0) if s_row else 0

            buffered_cnt = len(self._episode_buffers.get(chat_id, []))
            return MemoryStats(
                chat_id=chat_id,
                total_memories=total_mem,
                lore_count=lore_cnt,
                episodic_count=ep_cnt,
                dossier_count=dossier_cnt,
                buffered_turns=buffered_cnt,
                style_count=style_cnt,
            )

    def clear_long_term_memory(self, chat_id: int) -> int:
        """Delete all long-term memories, FTS entries, dossiers, style samples, and buffers for `chat_id`."""
        self._episode_buffers.pop(chat_id, None)
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute("DELETE FROM ai_memories WHERE chat_id = ?", (chat_id,))
            deleted_mem = cursor.rowcount
            self._conn.execute("DELETE FROM ai_memories_fts WHERE chat_id = ?", (chat_id,))
            cursor.execute("DELETE FROM ai_user_dossiers WHERE chat_id = ?", (chat_id,))
            deleted_dos = cursor.rowcount
            cursor.execute("DELETE FROM ai_chat_style WHERE chat_id = ?", (chat_id,))
            deleted_style = cursor.rowcount
            self._conn.commit()
            return deleted_mem + deleted_dos + deleted_style

    def build_memory_context_block(
        self,
        chat_id: int,
        query: str,
        active_user_id: int | None = None,
        active_user_name: str | None = None,
        max_lore_chars: int = 500,
        max_dossier_chars: int = 500,
        max_style_chars: int = 400,
        max_events_chars: int = 500,
        max_memories_chars: int = 800,
        include_style: bool = True,
        include_retrieved: bool = True,
    ) -> str:
        """
        Build the dynamic XML memory injection block:
        <chat_vernacular_and_style>, <recent_chat_events>, <tavern_lore>, <user_dossiers>, <retrieved_memories>
        strictly bounded by token/character budgets.
        Returns an empty string if no memories exist for the chat.
        """
        sections: list[str] = []

        if include_style:
            style_samples = self.get_chat_style_samples(chat_id, limit=6)
            if style_samples:
                style_lines: list[str] = []
                used_chars = 0
                for s in style_samples:
                    line = f'- [{s["user_name"]}]: "{s["phrase"]}"'
                    if used_chars + len(line) > max_style_chars and style_lines:
                        break
                    style_lines.append(line)
                    used_chars += len(line) + 1
                if style_lines:
                    sections.append(
                        "<chat_vernacular_and_style>\n"
                        "Characteristic speech patterns, humor, and quotes from chat regulars (adopt this tone, slang, vocabulary, and conciseness):\n"
                        + "\n".join(style_lines)
                        + "\n</chat_vernacular_and_style>"
                    )

        recent_events = self.get_recent_events(chat_id, limit=2)
        if recent_events:
            events_lines: list[str] = []
            used_chars = 0
            for ev in recent_events:
                line = f"- [{ev.subject}]\n{ev.content}" if ev.subject else f"- {ev.content}"
                if used_chars + len(line) > max_events_chars and events_lines:
                    break
                events_lines.append(line)
                used_chars += len(line) + 1
            if events_lines:
                sections.append(
                    "<recent_chat_events>\n"
                    "Recent discussions, events, and dialogue in the tavern:\n"
                    + "\n".join(events_lines)
                    + "\n</recent_chat_events>"
                )

        lore_items = self.get_chat_lore(chat_id, limit=6)
        if lore_items:
            lore_lines: list[str] = []
            used_chars = 0
            for item in lore_items:
                line = f"- [{item.subject}] {item.content}" if item.subject else f"- {item.content}"
                if used_chars + len(line) > max_lore_chars and lore_lines:
                    break
                lore_lines.append(line)
                used_chars += len(line) + 1
            if lore_lines:
                sections.append("<tavern_lore>\n" + "\n".join(lore_lines) + "\n</tavern_lore>")

        dossiers = self.get_user_dossiers(
            chat_id,
            active_user_id=active_user_id,
            active_user_name=active_user_name,
            query_text=query,
            limit=3,
        )
        if dossiers:
            dossier_lines: list[str] = []
            used_chars = 0
            for d in dossiers:
                uname = f" (@{d.username})" if d.username else ""
                traits_joined = "; ".join(d.traits[-6:])
                line = f"- {d.display_name}{uname}: {traits_joined}"
                if used_chars + len(line) > max_dossier_chars and dossier_lines:
                    break
                dossier_lines.append(line)
                used_chars += len(line) + 1
            if dossier_lines:
                sections.append(
                    "<user_dossiers>\n" + "\n".join(dossier_lines) + "\n</user_dossiers>"
                )

        if include_retrieved:
            shown_ids = {item.id for item in lore_items} | {ev.id for ev in recent_events}
            retrieved = self.search_memories(
                chat_id,
                query=query,
                top_k=3,
                min_score=DEFAULT_RAG_MIN_SCORE,
                exclude_exact=query,
            )
            filtered_retrieved = [m for m in retrieved if m.id not in shown_ids]
            if filtered_retrieved:
                mem_lines: list[str] = []
                used_chars = 0
                for m in filtered_retrieved:
                    prefix = f"[{m.category}: {m.subject}] " if m.subject else f"[{m.category}] "
                    line = f"- {prefix}{m.content}"
                    if used_chars + len(line) > max_memories_chars and mem_lines:
                        break
                    mem_lines.append(line)
                    used_chars += len(line) + 1
                if mem_lines:
                    sections.append(
                        "<retrieved_memories>\n" + "\n".join(mem_lines) + "\n</retrieved_memories>"
                    )

        return "\n".join(sections)
