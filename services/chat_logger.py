"""
Per-Chat Event & Trace Logger with Rotating File Storage and Admin Alerts.

Records what the bot hears, sees (media/vision), executes (tool calls, sandbox/Sculta
errors, model fallbacks), replies, and fails on — isolated per `chat_id` in
`./data/logs/chat_<chat_id>.log` (5 MB x 3 rotating files).
"""

from __future__ import annotations

import html
import logging
import os
import threading
import time
from collections import deque
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from aiogram import Bot

logger = logging.getLogger(__name__)

DEFAULT_LOG_DIR = Path("data/logs")
DEFAULT_MAX_TOTAL_MB = 100
BACKUP_COUNT = 3
ALERT_COOLDOWN_SECONDS = 10.0


def _compact(text: str | None, max_len: int = 200) -> str:
    """Collapse newlines/whitespace into a single readable line and truncate."""
    if not text:
        return ""
    cleaned = " ".join(str(text).split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3].rstrip() + "..."


class ChatLoggerService:
    """Thread-safe per-chat rotating log manager + optional Telegram admin error alerts."""

    def __init__(
        self,
        log_dir: str | Path | None = None,
        tracked_chat_ids: set[int] | None = None,
        alert_chat_id: int | None = None,
        max_total_mb: int = DEFAULT_MAX_TOTAL_MB,
    ) -> None:
        self._disabled = log_dir is None and "PYTEST_CURRENT_TEST" in os.environ
        self.log_dir = Path(log_dir) if log_dir is not None else DEFAULT_LOG_DIR
        self.tracked_chat_ids: set[int] | None = set(tracked_chat_ids) if tracked_chat_ids else None
        self.alert_chat_id = alert_chat_id
        self.max_total_mb = max(1, int(max_total_mb or DEFAULT_MAX_TOTAL_MB))
        # Total cap = active file + BACKUP_COUNT rotated backups -> divide evenly
        self.max_bytes_per_file = max(
            256 * 1024, (self.max_total_mb * 1024 * 1024) // (BACKUP_COUNT + 1)
        )

        self._lock = threading.RLock()
        self._handlers: dict[int, RotatingFileHandler] = {}
        self._last_alert_ts: dict[int, float] = {}

        if not self._disabled:
            try:
                self.log_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning("Could not create chat log directory %s: %s", self.log_dir, exc)
                self._disabled = True

    def is_chat_tracked(self, chat_id: int | None) -> bool:
        if self._disabled or chat_id is None:
            return False
        if self.tracked_chat_ids is None:
            return True
        return chat_id in self.tracked_chat_ids

    def get_log_file_path(self, chat_id: int) -> Path:
        return self.log_dir / f"chat_{chat_id}.log"

    def _get_handler(self, chat_id: int) -> RotatingFileHandler | None:
        if not self.is_chat_tracked(chat_id):
            return None
        with self._lock:
            handler = self._handlers.get(chat_id)
            if handler is not None:
                return handler
            try:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                path = self.get_log_file_path(chat_id)
                handler = RotatingFileHandler(
                    filename=str(path),
                    maxBytes=self.max_bytes_per_file,
                    backupCount=BACKUP_COUNT,
                    encoding="utf-8",
                )
                handler.setFormatter(logging.Formatter("%(message)s"))
                self._handlers[chat_id] = handler
                return handler
            except OSError as exc:
                logger.warning("Failed to open chat log for %s: %s", chat_id, exc)
                return None

    def log_event(
        self,
        chat_id: int | None,
        event: str,
        message: str,
        *,
        level: str = "INFO",
    ) -> None:
        """Append a single formatted event line to the chat's rotating log file."""
        if chat_id is None or not self.is_chat_tracked(chat_id):
            return
        handler = self._get_handler(chat_id)
        if handler is None:
            return

        ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        lvl = (level or "INFO").upper()[:5]
        ev = (event or "EVENT").upper()[:12]
        line = f"[{ts}] [{lvl}] [{ev}] {_compact(message, max_len=500)}"
        record = logging.LogRecord(
            name=f"chat.{chat_id}",
            level=getattr(logging, lvl, logging.INFO),
            pathname="",
            lineno=0,
            msg=line,
            args=(),
            exc_info=None,
        )
        with self._lock:
            try:
                handler.emit(record)
            except Exception as exc:
                logger.debug("Chat log emit failed for %s: %s", chat_id, exc)

    def log_heard(
        self,
        chat_id: int | None,
        user_name: str,
        text: str,
        media_kind: str | None = None,
    ) -> None:
        media_part = f" media={media_kind}" if media_kind else ""
        self.log_event(
            chat_id,
            "HEARD",
            f"from={user_name}{media_part} text={_compact(text, 160)!r}",
        )

    def log_mention(
        self,
        chat_id: int | None,
        user_name: str | None,
        prompt: str,
        *,
        has_image: bool = False,
        media_note: str | None = None,
        context_preview: str | None = None,
    ) -> None:
        parts = [f"from={user_name or 'User'}"]
        if has_image:
            parts.append("vision=yes")
        if media_note:
            parts.append(f"media={_compact(media_note, 60)!r}")
        if context_preview:
            parts.append(f"ctx={_compact(context_preview, 100)!r}")
        parts.append(f"prompt={_compact(prompt, 200)!r}")
        self.log_event(chat_id, "MENTION", " ".join(parts))

    def log_tool(
        self,
        chat_id: int | None,
        tool_name: str,
        args: dict[str, Any],
        output: dict[str, Any],
    ) -> None:
        has_err = bool(output.get("error")) or (output.get("ok") is False)
        lvl = "WARN" if has_err else "INFO"

        # Summarize args cleanly without dumping giant scripts
        arg_parts: list[str] = []
        for k, v in list(args.items())[:4]:
            s = _compact(str(v), 80)
            arg_parts.append(f"{k}={s!r}")
        arg_str = ", ".join(arg_parts)

        if output.get("error"):
            out_summary = f"error={_compact(str(output['error']), 200)!r}"
        elif output.get("ok") is False:
            err_detail = output.get("stderr") or output.get("stdout") or "failed"
            out_summary = f"ok=False detail={_compact(str(err_detail), 200)!r}"
        else:
            status = output.get("status")
            if status:
                out_summary = f"status={status}"
            elif "result_count" in output:
                out_summary = f"results={output['result_count']}"
            elif "stdout" in output:
                out_summary = f"ok=True stdout={_compact(str(output['stdout']), 140)!r}"
            else:
                out_summary = "ok"

        self.log_event(
            chat_id,
            "TOOL",
            f"{tool_name}({arg_str}) -> {out_summary}",
            level=lvl,
        )

    def log_model(
        self,
        chat_id: int | None,
        model: str,
        detail: str,
        *,
        level: str = "INFO",
    ) -> None:
        short_model = model.split("/")[-1] if model else "unknown"
        self.log_event(chat_id, "MODEL", f"{short_model}: {detail}", level=level)

    def log_reply(
        self,
        chat_id: int | None,
        reply_text: str,
        *,
        images: int = 0,
        files: int = 0,
        audio: int = 0,
        voices: int = 0,
        circles: int = 0,
    ) -> None:
        att_parts = []
        if images:
            att_parts.append(f"images={images}")
        if files:
            att_parts.append(f"files={files}")
        if audio:
            att_parts.append(f"audio={audio}")
        if voices:
            att_parts.append(f"voices={voices}")
        if circles:
            att_parts.append(f"circles={circles}")
        att_str = f" [{', '.join(att_parts)}]" if att_parts else ""
        self.log_event(chat_id, "REPLY", f"{_compact(reply_text, 220)!r}{att_str}")

    def log_error(
        self,
        chat_id: int | None,
        context: str,
        error: Exception | str,
    ) -> None:
        err_text = (
            f"{type(error).__name__}: {error}" if isinstance(error, Exception) else str(error)
        )
        self.log_event(chat_id, "ERROR", f"{context}: {_compact(err_text, 300)}", level="ERROR")

    def get_recent_lines(
        self,
        chat_id: int,
        limit: int = 25,
        *,
        errors_only: bool = False,
    ) -> list[str]:
        path = self.get_log_file_path(chat_id)
        if not path.is_file():
            return []
        cap = max(1, min(int(limit or 25), 100))
        buf: deque[str] = deque(maxlen=cap)
        with self._lock:
            try:
                with path.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw_line in fh:
                        line = raw_line.rstrip("\r\n")
                        if not line:
                            continue
                        if errors_only and "[ERROR]" not in line and "[WARN]" not in line:
                            continue
                        buf.append(line)
            except OSError as exc:
                logger.warning("Failed to read chat log %s: %s", path, exc)
                return []
        return list(buf)

    def get_log_stats(self, chat_id: int) -> dict[str, Any]:
        path = self.get_log_file_path(chat_id)
        if not path.is_file():
            return {"exists": False, "size_bytes": 0, "total_lines": 0, "error_lines": 0}
        total = 0
        errors = 0
        with self._lock:
            try:
                size = path.stat().st_size
                with path.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.strip():
                            total += 1
                            if "[ERROR]" in line or "[WARN]" in line:
                                errors += 1
                return {
                    "exists": True,
                    "size_bytes": size,
                    "total_lines": total,
                    "error_lines": errors,
                }
            except OSError:
                return {"exists": False, "size_bytes": 0, "total_lines": 0, "error_lines": 0}

    def clear_chat_log(self, chat_id: int) -> bool:
        with self._lock:
            handler = self._handlers.pop(chat_id, None)
            if handler is not None:
                try:
                    handler.close()
                except Exception:
                    pass
            path = self.get_log_file_path(chat_id)
            existed = path.is_file()
            for idx in range(BACKUP_COUNT + 1):
                candidate = path if idx == 0 else Path(f"{path}.{idx}")
                if candidate.is_file():
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
            return existed

    async def send_error_alert(
        self,
        active_bot: Bot | None,
        source_chat_id: int,
        chat_title: str,
        summary: str,
    ) -> None:
        """Forward a concise error alert to ALERT_CHAT_ID (rate-limited per source chat)."""
        if not active_bot or not self.alert_chat_id or source_chat_id == self.alert_chat_id:
            return
        now = time.monotonic()
        with self._lock:
            last_ts = self._last_alert_ts.get(source_chat_id, 0.0)
            if now - last_ts < ALERT_COOLDOWN_SECONDS:
                return
            self._last_alert_ts[source_chat_id] = now

        safe_title = html.escape(chat_title or str(source_chat_id))
        safe_err = html.escape(_compact(summary, 500))
        text = (
            f"🚨 <b>Bot Error Alert</b>\n"
            f"Chat: <b>{safe_title}</b> (<code>{source_chat_id}</code>)\n"
            f"<pre>{safe_err}</pre>"
        )
        try:
            await active_bot.send_message(self.alert_chat_id, text, parse_mode="HTML")
        except Exception as exc:
            logger.debug("Failed to send error alert to %s: %s", self.alert_chat_id, exc)

    def close(self) -> None:
        with self._lock:
            for handler in self._handlers.values():
                try:
                    handler.close()
                except Exception:
                    pass
            self._handlers.clear()
