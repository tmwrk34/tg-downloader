from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from services.media.cache import MediaCache
from services.memory.mem0 import LocalMem0Service
from utils.maintenance import cleanup_bot_api_media, run_maintenance_cycle


def test_cleanup_bot_api_media_prunes_stale_only_and_preserves_binlog(tmp_path: Path):
    bot_dir = tmp_path / "123456:TOKEN"
    videos_dir = bot_dir / "videos"
    videos_dir.mkdir(parents=True)

    # Stale video (48h old) -> must be deleted
    stale_vid = videos_dir / "old.mp4"
    stale_vid.write_bytes(b"0" * 4096)
    old_ts = time.time() - 48 * 3600
    os.utime(stale_vid, (old_ts, old_ts))

    # Fresh video (1h old) -> must be preserved
    fresh_vid = videos_dir / "fresh.mp4"
    fresh_vid.write_bytes(b"1" * 2048)

    # TDLib binlog state file (even if 48h old!) -> must NEVER be deleted
    binlog = bot_dir / "td.binlog"
    binlog.write_bytes(b"binlog")
    os.utime(binlog, (old_ts, old_ts))

    deleted, freed = cleanup_bot_api_media(tmp_path, max_age_hours=24.0)
    assert deleted == 1
    assert freed == 4096
    assert not stale_vid.exists()
    assert fresh_vid.exists()
    assert binlog.exists()


@pytest.mark.asyncio
async def test_run_maintenance_cycle_clears_expired_cache_and_stale_files(tmp_path: Path):
    cache = MediaCache(db_path=str(tmp_path / "cache.db"))
    await cache.set("https://example.com/v1", "video", file_id="file_1")
    # Force entry expiration (>30 days old) in SQLite
    cache._conn.execute("UPDATE media_cache SET created_at = 1")
    cache._conn.commit()

    expired_rows, deleted_files, _ = await run_maintenance_cycle(
        cache,
        bot_api_dir=tmp_path / "nonexistent_api_dir",
    )
    assert expired_rows == 1
    assert deleted_files == 0
    cache.close()


def test_mem0_hourly_rate_limit_and_exchange_batching(tmp_path: Path):
    svc = LocalMem0Service(
        api_key="test-key",
        base_url="https://api.example.com/v1",
        model="test-model",
        qdrant_path=tmp_path / "qdrant",
        mem0_dir=tmp_path / "mem0",
        enabled=True,
    )
    svc._max_writes_per_hour = 2
    svc._exchange_batch_size = 3

    # First 2 exchanges stay buffered without hitting hourly budget
    svc.schedule_exchange_extraction(-100, 1, "Alice", "hi", "hello")
    svc.schedule_exchange_extraction(-100, 1, "Alice", "how are you", "good")
    assert len(svc._exchange_buffers[-100]) == 4
    assert svc._can_consume_hourly_budget()

    # Simulate exhausting the hourly write budget
    now = time.monotonic()
    svc._record_bg_write(now)
    svc._record_bg_write(now)
    assert not svc._can_consume_hourly_budget(now)

    # After 3601s, rolling hourly window clears automatically
    assert svc._can_consume_hourly_budget(now + 3601.0)
