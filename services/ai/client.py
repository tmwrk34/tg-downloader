"""
HTTP completion transport, rate-limit cooldown parsing, and flex/standard tier fallback
for the Munito OpenAI-compatible API.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

VISION_CAPABLE_MODELS = frozenset(
    {
        "deepseek-ai/deepseek-v4.1-flash-1017",
        "qwen/qwen3.8-27b",
        "google/gemma-4-12b",
    }
)

_RESET_UTC_RE = re.compile(r"resets?\s+at\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*UTC", re.IGNORECASE)


def _parse_model_reset_ts(error_body: str) -> tuple[float | None, str | None]:
    """
    Parse a daily/quota reset timestamp from a provider 429 error body, e.g.
    'It resets at 2026-12-05 00:00 UTC.'
    Returns `(epoch_seconds, display_utc_str)` or `(None, None)`.
    """
    match = _RESET_UTC_RE.search(error_body or "")
    if not match:
        return None, None
    raw_dt = match.group(1).strip()
    try:
        dt = datetime.strptime(raw_dt, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        return dt.timestamp(), f"{raw_dt} UTC"
    except ValueError:
        return None, None


class _ModelUnavailableError(RuntimeError):
    """Raised when a specific model returns HTTP 429 (rate limit) or 503 (overloaded)."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        model: str,
        reset_ts: float | None = None,
        reset_label: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.model = model
        self.reset_ts = reset_ts
        self.reset_label = reset_label


async def send_completion_request(
    session: aiohttp.ClientSession,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    chat_id: int | None,
    target_model: str,
    reasoning_info: str,
    vision_info: str,
) -> tuple[dict[str, Any], tuple[int, int, int]]:
    """Execute a single HTTP chat completion request against Munito API with 429/503 retry logic."""
    max_attempts = 1 if "PYTEST_CURRENT_TEST" in os.environ else 3
    start_time = asyncio.get_event_loop().time()

    for attempt in range(max_attempts):
        try:
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status == 401:
                    logger.error("Munito AI error: 401 Unauthorized (invalid API key)")
                    raise RuntimeError("Invalid or unauthorized Munito API key (HTTP 401).")
                if resp.status == 429:
                    err_body = ""
                    try:
                        raw_text = await resp.text()
                        err_body = raw_text if isinstance(raw_text, str) else ""
                    except Exception:
                        err_body = ""
                    reset_ts, reset_label = _parse_model_reset_ts(err_body)
                    is_daily_limit = bool(reset_ts is not None or "daily" in err_body.lower())
                    if is_daily_limit:
                        if reset_ts is None:
                            reset_ts = time.time() + 3600.0
                        logger.warning(
                            "Munito AI daily limit reached for %s (resets=%s): %s",
                            target_model,
                            reset_label or "unknown",
                            err_body[:200],
                        )
                        raise _ModelUnavailableError(
                            "Munito AI rate limit reached. Please wait a minute before retrying.",
                            status=429,
                            model=target_model,
                            reset_ts=reset_ts,
                            reset_label=reset_label,
                        )
                    if attempt < max_attempts - 1:
                        retry_hdr = resp.headers.get("Retry-After") if resp.headers else None
                        try:
                            wait_s = (
                                min(15.0, max(2.0, float(retry_hdr)))
                                if retry_hdr
                                else 4.0 * (attempt + 1)
                            )
                        except ValueError:
                            wait_s = 4.0 * (attempt + 1)
                        logger.warning(
                            "Munito AI 429 rate limit (attempt %d/%d), retrying in %.1fs...",
                            attempt + 1,
                            max_attempts,
                            wait_s,
                        )
                        await asyncio.sleep(wait_s)
                        continue
                    logger.warning(
                        "Munito AI error: 429 Rate limit exceeded (model=%s)", target_model
                    )
                    raise _ModelUnavailableError(
                        "Munito AI rate limit reached. Please wait a minute before retrying.",
                        status=429,
                        model=target_model,
                        reset_ts=time.time() + 120.0,
                    )
                if resp.status in (500, 502, 503, 504):
                    err_body = ""
                    try:
                        raw_err = await resp.text()
                        err_body = raw_err if isinstance(raw_err, str) else ""
                    except Exception:
                        err_body = ""
                    if attempt < max_attempts - 1:
                        # If running on cheaper `flex` tier and upstream fails, switch to `standard`
                        if headers.get("munito-service-tier") == "flex":
                            logger.info(
                                "Munito AI `flex` tier failed (HTTP %d) for %s — retrying on `standard` tier (attempt %d/%d)",
                                resp.status,
                                target_model,
                                attempt + 1,
                                max_attempts,
                            )
                            headers = {**headers, "munito-service-tier": "standard"}
                        else:
                            wait_s = 1.5 * (attempt + 1)
                            logger.warning(
                                "Munito AI transient HTTP %d for %s (attempt %d/%d), retrying in %.1fs...",
                                resp.status,
                                target_model,
                                attempt + 1,
                                max_attempts,
                                wait_s,
                            )
                            await asyncio.sleep(wait_s)
                        continue
                    logger.warning(
                        "Munito AI upstream error HTTP %d (model=%s): %s",
                        resp.status,
                        target_model,
                        err_body[:200],
                    )
                    detail = f" — {err_body[:180].strip()}" if err_body.strip() else ""
                    msg = (
                        "The model is currently overloaded on Munito servers. Please try again later."
                        if resp.status == 503 and not detail
                        else f"Munito AI upstream error (HTTP {resp.status}){detail}."
                    )
                    raise _ModelUnavailableError(
                        msg,
                        status=resp.status,
                        model=target_model,
                    )
                if resp.status >= 400:
                    err_body = ""
                    try:
                        raw_err = await resp.text()
                        err_body = raw_err if isinstance(raw_err, str) else ""
                    except Exception:
                        err_body = ""
                    logger.error("Munito AI error HTTP %d: %s", resp.status, err_body)
                    detail = f" — {err_body[:180].strip()}" if err_body.strip() else ""
                    raise RuntimeError(f"Munito AI service error (HTTP {resp.status}){detail}.")

                data = await resp.json()
                elapsed = asyncio.get_event_loop().time() - start_time
                usage = data.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or 0)
                c_tok = int(usage.get("completion_tokens") or 0)
                t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))

                logger.info(
                    "Munito AI responded in %.2fs (chat_id=%s, model=%s, reasoning_effort=%s, vision=%s, tokens: total=%d [prompt=%d, completion=%d])",
                    elapsed,
                    chat_id,
                    target_model,
                    reasoning_info,
                    vision_info,
                    t_tok,
                    p_tok,
                    c_tok,
                )
                return data, (p_tok, c_tok, t_tok)
        except TimeoutError as err:
            elapsed = asyncio.get_event_loop().time() - start_time
            logger.error(
                "Munito AI request timed out after %.2fs (chat_id=%s, model=%s, reasoning_effort=%s, vision=%s)",
                elapsed,
                chat_id,
                target_model,
                reasoning_info,
                vision_info,
            )
            raise RuntimeError(
                f"Munito AI request timed out after {int(elapsed)}s. "
                "The model is taking too long to think or process the image. "
                "Try lowering thinking effort (/ai effort low) or switching model (/ai)."
            ) from err
        except aiohttp.ClientError as err:
            logger.error("Munito AI network connection error: %s", err)
            raise RuntimeError(f"Failed to connect to Munito AI: {err}") from err

    raise RuntimeError("Munito AI rate limit reached. Please wait a minute before retrying.")
