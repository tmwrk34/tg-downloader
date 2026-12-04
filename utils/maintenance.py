"""
Periodic background maintenance utilities:
- Prunes expired rows from `MediaCache` (`media_cache.db`).
- Prunes stale cached media files from the local Telegram Bot API volume
  (`/var/lib/telegram-bot-api`) without touching TDLib `.binlog` / state files.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Only prune media cache subdirectories inside local telegram-bot-api work dir;
# never touch TDLib binlogs or database state files.
_BOT_API_MEDIA_SUBDIRS: frozenset[str] = frozenset(
    {
        "animations",
        "documents",
        "music",
        "photos",
        "temp",
        "thumbnails",
        "video_notes",
        "videos",
        "voice",
    }
)


def cleanup_bot_api_media(
    base_dir: str | Path = "/var/lib/telegram-bot-api",
    *,
    max_age_hours: float = 24.0,
) -> tuple[int, int]:
    """
    Remove cached media files older than `max_age_hours` from the local Bot API volume.
    Returns `(files_deleted, bytes_freed)`.
    """
    root = Path(base_dir)
    if not root.is_dir():
        return 0, 0

    cutoff = time.time() - max(0.0, max_age_hours) * 3600.0
    deleted = 0
    freed_bytes = 0

    try:
        entries = list(root.iterdir())
    except OSError:
        return 0, 0

    for entry in entries:
        if not entry.is_dir():
            continue
        # Local Bot API creates per-bot directories (e.g. `<bot_id>:<token>/videos/...`)
        # or top-level `temp/`
        candidate_dirs: list[Path] = []
        if entry.name in _BOT_API_MEDIA_SUBDIRS:
            candidate_dirs.append(entry)
        else:
            for sub_name in _BOT_API_MEDIA_SUBDIRS:
                sub = entry / sub_name
                if sub.is_dir():
                    candidate_dirs.append(sub)

        for media_dir in candidate_dirs:
            for dirpath, _dirnames, filenames in os.walk(media_dir):
                for fname in filenames:
                    fpath = Path(dirpath) / fname
                    try:
                        st = fpath.stat()
                        if st.st_mtime < cutoff:
                            size = st.st_size
                            fpath.unlink(missing_ok=True)
                            deleted += 1
                            freed_bytes += size
                    except OSError:
                        continue

    return deleted, freed_bytes


async def run_maintenance_cycle(
    media_cache: Any,
    *,
    bot_api_dir: str | Path = "/var/lib/telegram-bot-api",
    max_age_hours: float = 24.0,
) -> tuple[int, int, int]:
    """Run one maintenance pass: prune expired SQLite cache rows and stale Bot API files."""
    expired_rows = 0
    try:
        expired_rows = await media_cache.clear_expired()
    except Exception as exc:
        logger.warning("MediaCache.clear_expired() failed: %s", exc)

    deleted_files, freed_bytes = await asyncio.to_thread(
        cleanup_bot_api_media,
        bot_api_dir,
        max_age_hours=max_age_hours,
    )

    if expired_rows > 0 or deleted_files > 0:
        logger.info(
            "Maintenance cleanup: pruned %d expired media_cache rows, %d stale Bot API files (%.2f MB freed)",
            expired_rows,
            deleted_files,
            freed_bytes / (1024 * 1024),
        )
    return expired_rows, deleted_files, freed_bytes


async def maintenance_loop(
    media_cache: Any,
    *,
    interval_seconds: float = 6 * 3600.0,
    initial_delay_seconds: float = 30.0,
    bot_api_dir: str | Path = "/var/lib/telegram-bot-api",
    max_age_hours: float = 24.0,
) -> None:
    """Periodic background loop for database and Bot API disk hygiene."""
    try:
        if initial_delay_seconds > 0:
            await asyncio.sleep(initial_delay_seconds)
        while True:
            await run_maintenance_cycle(
                media_cache,
                bot_api_dir=bot_api_dir,
                max_age_hours=max_age_hours,
            )
            await asyncio.sleep(interval_seconds)
    except asyncio.CancelledError:
        return
