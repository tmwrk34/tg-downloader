"""
Downloader Extras SQLite WAL Service:
- Per-chat downloader settings (`quiet_mode` auto-delete link, `repeat_guard` repost alert).
- Download history for repost/bayan detection ("це вже скидав Петро 3 дні тому") and `/dlstats`.
- Author subscriptions for YouTube (Atom RSS) and TikTok (yt-dlp).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from services.db_base import SQLiteWALService, resolve_db_path


def resolve_default_dl_extras_db() -> str:
    return resolve_db_path("DL_EXTRAS_DB", "downloader_extras.db", ".dl_extras_write_test")


@dataclass(frozen=True)
class ChatDownloaderSettings:
    chat_id: int
    quiet_mode: bool = False
    repeat_guard: bool = True


@dataclass(frozen=True)
class PreviousShare:
    user_name: str
    user_id: int | None
    created_at: float
    platform: str


@dataclass(frozen=True)
class ChatDownloadStats:
    total_downloads: int
    top_platforms: list[tuple[str, int]]
    top_users: list[tuple[str, int]]
    meme_of_week: tuple[str, str, int] | None  # (title_or_url, platform, share_count)


@dataclass(frozen=True)
class MediaSubscription:
    sub_id: int
    chat_id: int
    platform: str  # "youtube" | "tiktok"
    channel_id: str
    channel_name: str
    feed_url: str
    last_item_id: str | None


def format_time_ago_uk(timestamp: float, now: float | None = None) -> str:
    """Format elapsed time in natural Ukrainian (e.g. '3 дні тому', '2 години тому')."""
    elapsed = max(0.0, (time.time() if now is None else now) - timestamp)
    minutes = int(elapsed // 60)
    hours = int(elapsed // 3600)
    days = int(elapsed // 86400)
    if days >= 1:
        if days == 1:
            return "1 день тому"
        if 2 <= days % 10 <= 4 and not (12 <= days % 100 <= 14):
            return f"{days} дні тому"
        return f"{days} днів тому"
    if hours >= 1:
        if hours == 1:
            return "1 годину тому"
        if 2 <= hours % 10 <= 4 and not (12 <= hours % 100 <= 14):
            return f"{hours} години тому"
        return f"{hours} годин тому"
    if minutes >= 1:
        return f"{minutes} хв тому"
    return "щойно"


class DownloaderExtrasService(SQLiteWALService):
    """Persistent storage for downloader settings, repost guard, stats, and subscriptions."""

    def __init__(self, db_path: str | None = None) -> None:
        super().__init__(db_path or resolve_default_dl_extras_db())
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_dl_settings (
                    chat_id INTEGER PRIMARY KEY,
                    quiet_mode INTEGER NOT NULL DEFAULT 0,
                    repeat_guard INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS download_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    cache_key TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    user_id INTEGER,
                    user_name TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_dl_hist_chat_key
                    ON download_history (chat_id, cache_key, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_dl_hist_chat_time
                    ON download_history (chat_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS media_subscriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    platform TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_name TEXT NOT NULL,
                    feed_url TEXT NOT NULL,
                    last_item_id TEXT,
                    created_at REAL NOT NULL,
                    UNIQUE(chat_id, platform, channel_id)
                );
                """
            )
            self._conn.commit()

    # --- Settings ---
    def _sync_get_settings(self, chat_id: int) -> ChatDownloaderSettings:
        with self._lock:
            row = self._conn.execute(
                "SELECT quiet_mode, repeat_guard FROM chat_dl_settings WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            if not row:
                return ChatDownloaderSettings(chat_id=chat_id)
            return ChatDownloaderSettings(
                chat_id=chat_id,
                quiet_mode=bool(row[0]),
                repeat_guard=bool(row[1]),
            )

    async def get_settings(self, chat_id: int) -> ChatDownloaderSettings:
        return await asyncio.to_thread(self._sync_get_settings, chat_id)

    def _sync_update_settings(
        self,
        chat_id: int,
        *,
        quiet_mode: bool | None = None,
        repeat_guard: bool | None = None,
    ) -> ChatDownloaderSettings:
        with self._lock:
            row = self._conn.execute(
                "SELECT quiet_mode, repeat_guard FROM chat_dl_settings WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            cur_quiet = bool(row[0]) if row else False
            cur_repeat = bool(row[1]) if row else True
            new_quiet = cur_quiet if quiet_mode is None else bool(quiet_mode)
            new_repeat = cur_repeat if repeat_guard is None else bool(repeat_guard)
            self._conn.execute(
                """
                INSERT INTO chat_dl_settings (chat_id, quiet_mode, repeat_guard, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    quiet_mode = excluded.quiet_mode,
                    repeat_guard = excluded.repeat_guard,
                    updated_at = excluded.updated_at
                """,
                (chat_id, int(new_quiet), int(new_repeat), time.time()),
            )
            self._conn.commit()
            return ChatDownloaderSettings(
                chat_id=chat_id,
                quiet_mode=new_quiet,
                repeat_guard=new_repeat,
            )

    async def update_settings(
        self,
        chat_id: int,
        *,
        quiet_mode: bool | None = None,
        repeat_guard: bool | None = None,
    ) -> ChatDownloaderSettings:
        return await asyncio.to_thread(
            self._sync_update_settings,
            chat_id,
            quiet_mode=quiet_mode,
            repeat_guard=repeat_guard,
        )

    # --- Repost Guard & Stats ---
    def _sync_find_previous_share(
        self,
        chat_id: int,
        cache_key: str,
        within_days: int = 30,
    ) -> PreviousShare | None:
        cutoff = time.time() - within_days * 86400.0
        with self._lock:
            row = self._conn.execute(
                """
                SELECT user_name, user_id, created_at, platform
                FROM download_history
                WHERE chat_id = ? AND cache_key = ? AND created_at >= ?
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (chat_id, cache_key, cutoff),
            ).fetchone()
            if not row:
                return None
            return PreviousShare(
                user_name=str(row[0]),
                user_id=int(row[1]) if row[1] is not None else None,
                created_at=float(row[2]),
                platform=str(row[3]),
            )

    async def find_previous_share(
        self,
        chat_id: int,
        cache_key: str,
        within_days: int = 30,
    ) -> PreviousShare | None:
        return await asyncio.to_thread(
            self._sync_find_previous_share, chat_id, cache_key, within_days
        )

    def _sync_record_download(
        self,
        chat_id: int,
        cache_key: str,
        platform: str,
        user_id: int | None,
        user_name: str,
        title: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO download_history
                    (chat_id, cache_key, platform, user_id, user_name, title, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    cache_key,
                    platform.lower(),
                    user_id,
                    (user_name or "User").strip() or "User",
                    (title or "")[:200],
                    time.time(),
                ),
            )
            self._conn.commit()

    async def record_download(
        self,
        chat_id: int,
        cache_key: str,
        platform: str,
        user_id: int | None,
        user_name: str,
        title: str = "",
    ) -> None:
        await asyncio.to_thread(
            self._sync_record_download,
            chat_id,
            cache_key,
            platform,
            user_id,
            user_name,
            title,
        )

    def _sync_get_stats(self, chat_id: int, days: int = 7) -> ChatDownloadStats:
        cutoff = time.time() - days * 86400.0
        with self._lock:
            total = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM download_history WHERE chat_id = ? AND created_at >= ?",
                    (chat_id, cutoff),
                ).fetchone()[0]
            )
            top_platforms = [
                (str(r[0]), int(r[1]))
                for r in self._conn.execute(
                    """
                    SELECT platform, COUNT(*) AS cnt
                    FROM download_history
                    WHERE chat_id = ? AND created_at >= ?
                    GROUP BY platform
                    ORDER BY cnt DESC
                    LIMIT 6
                    """,
                    (chat_id, cutoff),
                ).fetchall()
            ]
            top_users = [
                (str(r[0]), int(r[1]))
                for r in self._conn.execute(
                    """
                    SELECT user_name, COUNT(*) AS cnt
                    FROM download_history
                    WHERE chat_id = ? AND created_at >= ?
                    GROUP BY COALESCE(CAST(user_id AS TEXT), user_name)
                    ORDER BY cnt DESC
                    LIMIT 5
                    """,
                    (chat_id, cutoff),
                ).fetchall()
            ]
            meme_row = self._conn.execute(
                """
                SELECT COALESCE(NULLIF(title, ''), cache_key), platform, COUNT(*) AS cnt
                FROM download_history
                WHERE chat_id = ? AND created_at >= ?
                GROUP BY cache_key
                ORDER BY cnt DESC, MAX(created_at) DESC
                LIMIT 1
                """,
                (chat_id, cutoff),
            ).fetchone()
            meme = (
                (str(meme_row[0]), str(meme_row[1]), int(meme_row[2]))
                if meme_row and int(meme_row[2]) >= 1
                else None
            )
            return ChatDownloadStats(
                total_downloads=total,
                top_platforms=top_platforms,
                top_users=top_users,
                meme_of_week=meme,
            )

    async def get_stats(self, chat_id: int, days: int = 7) -> ChatDownloadStats:
        return await asyncio.to_thread(self._sync_get_stats, chat_id, days)

    # --- Subscriptions ---
    def _sync_add_subscription(
        self,
        chat_id: int,
        platform: str,
        channel_id: str,
        channel_name: str,
        feed_url: str,
        last_item_id: str | None = None,
    ) -> MediaSubscription:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO media_subscriptions
                    (chat_id, platform, channel_id, channel_name, feed_url, last_item_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, platform, channel_id) DO UPDATE SET
                    channel_name = excluded.channel_name,
                    feed_url = excluded.feed_url,
                    last_item_id = COALESCE(excluded.last_item_id, media_subscriptions.last_item_id)
                """,
                (chat_id, platform, channel_id, channel_name, feed_url, last_item_id, time.time()),
            )
            self._conn.commit()
            row = self._conn.execute(
                """
                SELECT id, chat_id, platform, channel_id, channel_name, feed_url, last_item_id
                FROM media_subscriptions
                WHERE chat_id = ? AND platform = ? AND channel_id = ?
                """,
                (chat_id, platform, channel_id),
            ).fetchone()
            return MediaSubscription(*row)

    async def add_subscription(
        self,
        chat_id: int,
        platform: str,
        channel_id: str,
        channel_name: str,
        feed_url: str,
        last_item_id: str | None = None,
    ) -> MediaSubscription:
        return await asyncio.to_thread(
            self._sync_add_subscription,
            chat_id,
            platform,
            channel_id,
            channel_name,
            feed_url,
            last_item_id,
        )

    def _sync_remove_subscription(self, chat_id: int, identifier: str) -> bool:
        ident = identifier.strip()
        with self._lock:
            if ident.isdigit():
                cur = self._conn.execute(
                    "DELETE FROM media_subscriptions WHERE chat_id = ? AND id = ?",
                    (chat_id, int(ident)),
                )
            else:
                cur = self._conn.execute(
                    """
                    DELETE FROM media_subscriptions
                    WHERE chat_id = ? AND (LOWER(channel_id) = LOWER(?) OR LOWER(channel_name) LIKE LOWER(?))
                    """,
                    (chat_id, ident.lstrip("@"), f"%{ident.lstrip('@')}%"),
                )
            self._conn.commit()
            return cur.rowcount > 0

    async def remove_subscription(self, chat_id: int, identifier: str) -> bool:
        return await asyncio.to_thread(self._sync_remove_subscription, chat_id, identifier)

    def _sync_list_subscriptions(self, chat_id: int | None = None) -> list[MediaSubscription]:
        with self._lock:
            if chat_id is None:
                rows = self._conn.execute(
                    "SELECT id, chat_id, platform, channel_id, channel_name, feed_url, last_item_id "
                    "FROM media_subscriptions ORDER BY id ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, chat_id, platform, channel_id, channel_name, feed_url, last_item_id "
                    "FROM media_subscriptions WHERE chat_id = ? ORDER BY id ASC",
                    (chat_id,),
                ).fetchall()
            return [MediaSubscription(*r) for r in rows]

    async def list_subscriptions(self, chat_id: int | None = None) -> list[MediaSubscription]:
        return await asyncio.to_thread(self._sync_list_subscriptions, chat_id)

    def _sync_update_last_item(self, sub_id: int, last_item_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE media_subscriptions SET last_item_id = ? WHERE id = ?",
                (last_item_id, sub_id),
            )
            self._conn.commit()

    async def update_last_item(self, sub_id: int, last_item_id: str) -> None:
        await asyncio.to_thread(self._sync_update_last_item, sub_id, last_item_id)


# Lightweight bounded in-memory registry for media action buttons (`mact:<op>:<token>`)
_MEDIA_ACTION_STORE: dict[str, dict[str, Any]] = {}
_MAX_ACTION_ITEMS = 300


def register_media_action(
    *,
    file_id: str,
    url: str = "",
    platform: str = "",
    title: str = "",
) -> str:
    """Register a delivered video for 1-click post-download action buttons."""
    import secrets

    while len(_MEDIA_ACTION_STORE) >= _MAX_ACTION_ITEMS:
        oldest = next(iter(_MEDIA_ACTION_STORE))
        _MEDIA_ACTION_STORE.pop(oldest, None)

    token = secrets.token_hex(4)
    _MEDIA_ACTION_STORE[token] = {
        "file_id": file_id,
        "url": url,
        "platform": platform,
        "title": title,
    }
    return token


def get_media_action(token: str) -> dict[str, Any] | None:
    return _MEDIA_ACTION_STORE.get(token)
