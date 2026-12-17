"""User Dossier management mixin for HybridMemoryManager."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from typing import Any

from services.memory.embedder import HybridEmbedder, cosine_similarity
from services.memory.models import ExceptionSuppressor, UserDossier, is_bot_identity


class _DossierMixin:
    """Provides structured user dossier CRUD, semantic deduplication, and merging."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    _embedder: HybridEmbedder

    def _trait_matches_query(self, query: str, trait: str) -> bool:
        """Check if a trait matches a query string via substring, Slavic stems, or semantic vector."""
        q_low = query.strip().lower()
        t_low = trait.strip().lower()
        if not q_low or not t_low:
            return False
        if q_low in t_low or t_low in q_low:
            return True
        q_words = re.findall(r"[\w]+", q_low)
        t_words = re.findall(r"[\w]+", t_low)
        q_stems = {w[:4] for w in q_words if len(w) >= 3}
        t_stems = {w[:4] for w in t_words if len(w) >= 3}
        if q_stems and (q_stems & t_stems):
            return True
        q_vec = self._embedder.embed(q_low)
        t_vec = self._embedder.embed(t_low)
        return cosine_similarity(q_vec, t_vec) >= 0.55

    def _dedup_traits_list(self, traits: list[str]) -> list[str]:
        """Deduplicate traits semantically and remove obsolete or redundant entries."""
        if not traits:
            return []
        unique_traits: list[str] = []
        for t in reversed(traits):
            clean_t = t.strip()
            if not clean_t:
                continue
            is_dup = False
            t_vec = self._embedder.embed(clean_t)
            for idx, existing in enumerate(unique_traits):
                if clean_t.lower() == existing.lower() or clean_t.lower() in existing.lower():
                    is_dup = True
                    break
                if existing.lower() in clean_t.lower():
                    unique_traits[idx] = clean_t
                    is_dup = True
                    break
                e_vec = self._embedder.embed(existing)
                if cosine_similarity(t_vec, e_vec) >= 0.78:
                    if len(clean_t) > len(existing):
                        unique_traits[idx] = clean_t
                    is_dup = True
                    break
            if not is_dup:
                unique_traits.append(clean_t)

        unique_traits.reverse()
        return unique_traits

    def deduplicate_user_dossiers(self, chat_id: int) -> int:
        """
        Deduplicate member dossiers in chat_id:
        - Merges multiple bot dossiers into a single canonical 'Бард' (username: 'bard_taverna_bot', user_id: -999999).
        - Merges multiple dossiers of the same user (e.g. 'Illya' and 'Illya (@username)').
        - Removes duplicate, redundant, or conflicting traits within each dossier.
        Returns total number of cleaned/merged entries.
        """
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT user_id, username, display_name, traits_json
                FROM ai_user_dossiers
                WHERE chat_id = ?
                """,
                (chat_id,),
            )
            rows = cursor.fetchall()
            if not rows:
                return 0

            cleaned_count = 0
            bot_rows: list[tuple[int, str | None, str, list[str]]] = []
            user_rows_by_key: dict[str, list[tuple[int, str | None, str, list[str]]]] = {}

            for row in rows:
                uid, uname, dname, traits_raw = row[0], row[1], row[2], row[3]
                try:
                    traits = json.loads(traits_raw)
                except Exception:
                    traits = []

                if is_bot_identity(dname) or is_bot_identity(uname or "") or uid == -999999:
                    bot_rows.append((uid, uname, dname, traits))
                else:
                    norm_key = (uname or dname or "").strip().lower().lstrip("@")
                    if norm_key not in user_rows_by_key:
                        user_rows_by_key[norm_key] = []
                    user_rows_by_key[norm_key].append((uid, uname, dname, traits))

            if len(bot_rows) > 1 or (
                bot_rows and (bot_rows[0][0] != -999999 or bot_rows[0][2] != "Бард")
            ):
                all_bot_traits: list[str] = []
                for b_uid, _b_uname, _b_dname, b_traits in bot_rows:
                    all_bot_traits.extend(b_traits)
                    cursor.execute(
                        "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                        (chat_id, b_uid),
                    )
                    cleaned_count += 1
                deduped_bot_traits = self._dedup_traits_list(all_bot_traits)
                cursor.execute(
                    """
                    INSERT INTO ai_user_dossiers (chat_id, user_id, username, display_name, traits_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        username = excluded.username,
                        display_name = excluded.display_name,
                        traits_json = excluded.traits_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        chat_id,
                        -999999,
                        "bard_taverna_bot",
                        "Бард",
                        json.dumps(deduped_bot_traits, ensure_ascii=False),
                        time.time(),
                    ),
                )
            elif bot_rows:
                b_uid, _b_uname, _b_dname, b_traits = bot_rows[0]
                deduped = self._dedup_traits_list(b_traits)
                if len(deduped) != len(b_traits):
                    cursor.execute(
                        "UPDATE ai_user_dossiers SET traits_json = ? WHERE chat_id = ? AND user_id = ?",
                        (json.dumps(deduped, ensure_ascii=False), chat_id, b_uid),
                    )
                    cleaned_count += len(b_traits) - len(deduped)

            for _norm_key, u_list in user_rows_by_key.items():
                if len(u_list) > 1:
                    primary_uid = u_list[0][0]
                    primary_uname = u_list[0][1]
                    primary_dname = u_list[0][2]
                    all_traits: list[str] = []
                    for uid, uname, _dname, traits in u_list:
                        all_traits.extend(traits)
                        if uid != primary_uid:
                            cursor.execute(
                                "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                                (chat_id, uid),
                            )
                            cleaned_count += 1
                        if uname and not primary_uname:
                            primary_uname = uname
                    deduped = self._dedup_traits_list(all_traits)
                    cursor.execute(
                        """
                        UPDATE ai_user_dossiers
                        SET username = ?, display_name = ?, traits_json = ?, updated_at = ?
                        WHERE chat_id = ? AND user_id = ?
                        """,
                        (
                            primary_uname,
                            primary_dname,
                            json.dumps(deduped, ensure_ascii=False),
                            time.time(),
                            chat_id,
                            primary_uid,
                        ),
                    )
                else:
                    uid, _uname, _dname, traits = u_list[0]
                    deduped = self._dedup_traits_list(traits)
                    if len(deduped) != len(traits):
                        cursor.execute(
                            "UPDATE ai_user_dossiers SET traits_json = ? WHERE chat_id = ? AND user_id = ?",
                            (json.dumps(deduped, ensure_ascii=False), chat_id, uid),
                        )
                        cleaned_count += len(traits) - len(deduped)

            self._conn.commit()
            return cleaned_count

    def update_user_dossier(
        self,
        chat_id: int,
        user_name: str,
        trait_or_note: str,
        user_id: int | None = None,
        username: str | None = None,
        max_traits: int = 15,
        action: str = "add",
    ) -> UserDossier:
        """Add, replace, delete, or merge a member's traits in their Tavern Dossier."""
        clean_name = (user_name or "Traveler").strip().lstrip("@")
        clean_note = trait_or_note.strip()
        now = time.time()
        act = action.lower()

        if is_bot_identity(clean_name):
            clean_name = "Бард"
            username = username or "bard_taverna_bot"
            user_id = -999999

        with self._lock:
            cursor = self._conn.cursor()
            resolved_uid = user_id
            resolved_username = username
            existing_traits: list[str] = []

            if resolved_uid is not None:
                cursor.execute(
                    """
                    SELECT user_id, username, display_name, traits_json
                    FROM ai_user_dossiers
                    WHERE chat_id = ? AND user_id = ?
                    """,
                    (chat_id, resolved_uid),
                )
                row = cursor.fetchone()
                if row:
                    resolved_username = resolved_username or row[1]
                    clean_name = clean_name or row[2]
                    with ExceptionSuppressor():
                        existing_traits = json.loads(row[3])
            else:
                cursor.execute(
                    """
                    SELECT user_id, username, display_name, traits_json
                    FROM ai_user_dossiers
                    WHERE chat_id = ? AND (
                        LOWER(display_name) = LOWER(?) OR
                        LOWER(username) = LOWER(?) OR
                        LOWER(display_name) LIKE LOWER(?) || ' %' OR
                        LOWER(?) LIKE LOWER(display_name) || ' %'
                    )
                    ORDER BY CASE WHEN LOWER(display_name) = LOWER(?) THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (chat_id, clean_name, clean_name, clean_name, clean_name, clean_name),
                )
                row = cursor.fetchone()
                if row:
                    resolved_uid = int(row[0])
                    resolved_username = resolved_username or row[1]
                    clean_name = row[2]
                    with ExceptionSuppressor():
                        existing_traits = json.loads(row[3])
                else:
                    digest = hashlib.blake2b(
                        clean_name.lower().encode("utf-8"), digest_size=6
                    ).digest()
                    resolved_uid = -abs(int.from_bytes(digest, "little"))

            if act == "replace":
                if clean_note:
                    parts = [p.strip() for p in clean_note.split(";") if p.strip()]
                    existing_traits = parts if parts else [clean_note]
                else:
                    existing_traits = []
            elif act == "delete":
                if clean_note:
                    remaining = [
                        t for t in existing_traits if not self._trait_matches_query(clean_note, t)
                    ]
                    existing_traits = remaining
                else:
                    existing_traits = []
            else:
                if clean_note:
                    new_vec = self._embedder.embed(clean_note)
                    merged = False
                    for idx, old_trait in enumerate(existing_traits):
                        old_vec = self._embedder.embed(old_trait)
                        if (
                            clean_note.lower() in old_trait.lower()
                            or old_trait.lower() in clean_note.lower()
                            or cosine_similarity(new_vec, old_vec) >= 0.80
                        ):
                            existing_traits[idx] = (
                                clean_note if len(clean_note) >= len(old_trait) else old_trait
                            )
                            merged = True
                            break
                    if not merged:
                        existing_traits.append(clean_note)
                    if len(existing_traits) > max_traits:
                        existing_traits = existing_traits[-max_traits:]

            existing_traits = self._dedup_traits_list(existing_traits)

            if not existing_traits:
                cursor.execute(
                    "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                    (chat_id, resolved_uid),
                )
                self._conn.commit()
                return UserDossier(
                    chat_id=chat_id,
                    user_id=resolved_uid,
                    username=resolved_username,
                    display_name=clean_name,
                    traits=[],
                    updated_at=now,
                )

            traits_str = json.dumps(existing_traits, ensure_ascii=False)
            self._conn.execute(
                """
                INSERT INTO ai_user_dossiers (chat_id, user_id, username, display_name, traits_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    username = COALESCE(excluded.username, ai_user_dossiers.username),
                    display_name = excluded.display_name,
                    traits_json = excluded.traits_json,
                    updated_at = excluded.updated_at
                """,
                (chat_id, resolved_uid, resolved_username, clean_name, traits_str, now),
            )
            self._conn.commit()

            return UserDossier(
                chat_id=chat_id,
                user_id=resolved_uid,
                username=resolved_username,
                display_name=clean_name,
                traits=existing_traits,
                updated_at=now,
            )

    def delete_user_dossier(
        self,
        chat_id: int,
        user_name: str,
        trait_query: str | None = None,
    ) -> tuple[bool, int, list[str]]:
        """
        Delete a member's entire dossier or specific traits matching `trait_query`.
        Returns (success, deleted_traits_count, remaining_traits).
        """
        clean_name = (user_name or "").strip().lstrip("@")
        if not clean_name:
            return False, 0, []

        if is_bot_identity(clean_name):
            target_filter = "(user_id = -999999 OR LOWER(display_name) LIKE '%бард%' OR LOWER(display_name) LIKE '%bard%')"
            args: tuple[Any, ...] = (chat_id,)
        else:
            target_filter = "(LOWER(display_name) = LOWER(?) OR LOWER(username) = LOWER(?))"
            args = (chat_id, clean_name, clean_name)

        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                f"SELECT user_id, display_name, traits_json FROM ai_user_dossiers WHERE chat_id = ? AND {target_filter}",
                args,
            )
            rows = cursor.fetchall()
            if not rows:
                return False, 0, []

            total_deleted = 0
            remaining_traits_res: list[str] = []

            for r in rows:
                uid, _dname, traits_raw = r[0], r[1], r[2]
                try:
                    traits = json.loads(traits_raw)
                except Exception:
                    traits = []

                if not trait_query:
                    cursor.execute(
                        "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                        (chat_id, uid),
                    )
                    total_deleted += len(traits) or 1
                else:
                    kept = []
                    for t in traits:
                        if self._trait_matches_query(trait_query, t):
                            total_deleted += 1
                        else:
                            kept.append(t)
                    if kept:
                        cursor.execute(
                            "UPDATE ai_user_dossiers SET traits_json = ? WHERE chat_id = ? AND user_id = ?",
                            (json.dumps(kept, ensure_ascii=False), chat_id, uid),
                        )
                        remaining_traits_res = kept
                    else:
                        cursor.execute(
                            "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                            (chat_id, uid),
                        )

            self._conn.commit()
            return True, total_deleted, remaining_traits_res

    def merge_user_dossiers(
        self,
        chat_id: int,
        source_name: str,
        target_name: str,
    ) -> UserDossier:
        """Merge source member profile into target member profile."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT user_id, display_name, traits_json
                FROM ai_user_dossiers
                WHERE chat_id = ? AND (LOWER(display_name) = LOWER(?) OR LOWER(username) = LOWER(?))
                """,
                (chat_id, source_name.strip().lstrip("@"), source_name.strip().lstrip("@")),
            )
            s_row = cursor.fetchone()
            s_traits = []
            if s_row:
                try:
                    s_traits = json.loads(s_row[2])
                except Exception:
                    s_traits = []
                cursor.execute(
                    "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                    (chat_id, s_row[0]),
                )
                self._conn.commit()

        target_dossier = self.update_user_dossier(chat_id, target_name, "")
        for st in s_traits:
            target_dossier = self.update_user_dossier(chat_id, target_name, st, action="add")

        return target_dossier

    def forget_dossier_traits(
        self,
        chat_id: int,
        query: str,
    ) -> list[dict[str, str]]:
        """
        Scan all dossiers in chat_id and remove traits matching `query`.
        Returns list of deleted traits: [{'user_name': ..., 'trait': ...}].
        """
        clean_q = query.strip().lower()
        if not clean_q:
            return []
        deleted: list[dict[str, str]] = []

        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                "SELECT user_id, display_name, traits_json FROM ai_user_dossiers WHERE chat_id = ?",
                (chat_id,),
            )
            rows = cursor.fetchall()
            for r in rows:
                uid, dname, traits_raw = r[0], r[1], r[2]
                try:
                    traits = json.loads(traits_raw)
                except Exception:
                    continue
                remaining = []
                modified = False
                for t in traits:
                    if self._trait_matches_query(clean_q, t):
                        deleted.append({"user_name": dname, "trait": t})
                        modified = True
                    else:
                        remaining.append(t)
                if modified:
                    if remaining:
                        cursor.execute(
                            "UPDATE ai_user_dossiers SET traits_json = ? WHERE chat_id = ? AND user_id = ?",
                            (json.dumps(remaining, ensure_ascii=False), chat_id, uid),
                        )
                    else:
                        cursor.execute(
                            "DELETE FROM ai_user_dossiers WHERE chat_id = ? AND user_id = ?",
                            (chat_id, uid),
                        )
            self._conn.commit()

        return deleted

    def get_user_dossiers(
        self,
        chat_id: int,
        active_user_id: int | None = None,
        active_user_name: str | None = None,
        query_text: str | None = None,
        limit: int = 5,
        only_matching: bool = False,
    ) -> list[UserDossier]:
        """
        Retrieve relevant user dossiers for a chat: prioritizes active speaker
        and any users mentioned in `query_text`. Automatically deduplicates on fetch.
        When `only_matching=True`, only dossiers whose name/username or traits
        match `query_text` are returned (no unrelated fallback dossiers).
        """
        self.deduplicate_user_dossiers(chat_id)
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT chat_id, user_id, username, display_name, traits_json, updated_at
                FROM ai_user_dossiers
                WHERE chat_id = ?
                ORDER BY updated_at DESC
                """,
                (chat_id,),
            )
            all_dossiers: list[UserDossier] = []
            for r in cursor.fetchall():
                try:
                    traits = json.loads(r[4])
                except Exception:
                    traits = []
                if traits:
                    all_dossiers.append(
                        UserDossier(
                            chat_id=int(r[0]),
                            user_id=int(r[1]),
                            username=r[2],
                            display_name=str(r[3]),
                            traits=traits,
                            updated_at=float(r[5]),
                        )
                    )

            if not all_dossiers:
                return []

            if active_user_id is None and not active_user_name and not query_text:
                return [] if only_matching else all_dossiers[:limit]

            prioritized: list[UserDossier] = []
            others: list[UserDossier] = []
            q_low = (query_text or "").strip().lower()
            act_name_low = (active_user_name or "").strip().lower()

            for d in all_dossiers:
                is_active = (active_user_id is not None and d.user_id == active_user_id) or (
                    act_name_low and d.display_name.lower() == act_name_low
                )
                d_name_low = d.display_name.lower()
                d_uname_low = (d.username or "").lower()
                is_mentioned = bool(
                    q_low
                    and (
                        d_name_low in q_low
                        or (len(q_low) >= 3 and q_low in d_name_low)
                        or (
                            d_uname_low
                            and (d_uname_low in q_low or (len(q_low) >= 3 and q_low in d_uname_low))
                        )
                    )
                )
                trait_match = bool(
                    only_matching
                    and q_low
                    and any(self._trait_matches_query(q_low, t) for t in d.traits)
                )
                if is_active or is_mentioned or trait_match:
                    prioritized.append(d)
                else:
                    others.append(d)

            if only_matching:
                return prioritized[:limit]
            return (prioritized + others)[:limit]
