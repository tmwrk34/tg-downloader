"""
Server-authoritative Crash (Tavern Rocket) Engine.

Mechanics:
- Cryptographic inverse-CDF crash point with ~3% house edge:
  `crash_point = max(1.00, floor(97 / (1 - u)) / 100)` capped at `100.00x`.
- Exponential real-time growth curve: `multiplier(t) = exp(GROWTH_RATE * t)`.
- Server records exact monotonic `started_at` timestamp; when the player sends
  `cashout` (or reaches their `auto_cashout`), the server computes the exact
  current multiplier from elapsed time and validates `current_mult < crash_point`.
"""

from __future__ import annotations

import math
import secrets
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

CRASH_START_MULTIPLIER = 0.50
CRASH_GROWTH_RATE = 0.14  # ~5.0s to 1.00x (break-even), ~9.9s to 2.00x, ~16.5s to 5.00x
MAX_CRASH_MULTIPLIER = 100.0


def generate_crash_point() -> float:
    """Generate a provably fair crash multiplier (>= 0.50, ~3% crash before 1.00x, 97% RTP)."""
    # 52-bit uniform float in [0, 1)
    u = secrets.randbits(52) / float(1 << 52)
    if u < 0.03:
        # Early pre-breakeven crash between 0.50x and 0.99x
        return round(CRASH_START_MULTIPLIER + (u / 0.03) * 0.49, 2)
    raw = 0.97 / (1.0 - u)
    return min(MAX_CRASH_MULTIPLIER, max(1.00, math.floor(raw * 100.0) / 100.0))


def multiplier_at_elapsed(elapsed_sec: float) -> float:
    if elapsed_sec <= 0:
        return CRASH_START_MULTIPLIER
    return round(CRASH_START_MULTIPLIER * math.exp(CRASH_GROWTH_RATE * elapsed_sec), 2)


def elapsed_for_multiplier(mult: float) -> float:
    if mult <= CRASH_START_MULTIPLIER:
        return 0.0
    return math.log(mult / CRASH_START_MULTIPLIER) / CRASH_GROWTH_RATE


@dataclass
class CrashSession:
    user_id: int
    chat_id: int
    bet: int
    crash_point: float
    started_at: float
    auto_cashout: float | None = None
    status: str = "flying"  # flying | cashed_out | crashed
    cashed_multiplier: float = 0.0
    payout: int = 0

    @classmethod
    def create(
        cls,
        user_id: int,
        chat_id: int,
        bet: int,
        *,
        auto_cashout: float | None = None,
        forced_crash_point: float | None = None,
        now_ts: float | None = None,
    ) -> CrashSession:
        cp = (
            max(CRASH_START_MULTIPLIER, round(float(forced_crash_point), 2))
            if forced_crash_point is not None
            else generate_crash_point()
        )
        ac = (
            round(float(auto_cashout), 2)
            if auto_cashout is not None and float(auto_cashout) >= 1.05
            else None
        )
        return cls(
            user_id=user_id,
            chat_id=chat_id,
            bet=int(bet),
            crash_point=cp,
            started_at=time.monotonic() if now_ts is None else now_ts,
            auto_cashout=ac,
        )

    @property
    def crash_duration_sec(self) -> float:
        return elapsed_for_multiplier(self.crash_point)

    @property
    def is_finished(self) -> bool:
        return self.status != "flying"

    def current_multiplier(self, now_ts: float | None = None) -> float:
        now = time.monotonic() if now_ts is None else now_ts
        return multiplier_at_elapsed(max(0.0, now - self.started_at))

    def try_cashout(
        self,
        *,
        requested_multiplier: float | None = None,
        now_ts: float | None = None,
    ) -> tuple[bool, str]:
        if self.status != "flying":
            return False, "Раунд уже завершён."

        cur = self.current_multiplier(now_ts=now_ts)

        # Honor auto-cashout if reached before crash
        if self.auto_cashout is not None and self.auto_cashout < self.crash_point:
            if cur >= self.auto_cashout or (
                requested_multiplier is not None and requested_multiplier >= self.auto_cashout
            ):
                self.status = "cashed_out"
                self.cashed_multiplier = self.auto_cashout
                self.payout = int(round(self.bet * self.cashed_multiplier))
                return True, "cashed_out"

        if cur >= self.crash_point:
            self.status = "crashed"
            self.payout = 0
            return True, "crashed"

        # Clamp to server elapsed multiplier (never trust a higher client value)
        min_cash = round(CRASH_START_MULTIPLIER + 0.01, 2)
        target_mult = cur
        if requested_multiplier is not None and min_cash <= requested_multiplier <= cur:
            target_mult = round(float(requested_multiplier), 2)
        target_mult = max(min_cash, min(target_mult, round(self.crash_point - 0.01, 2)))

        self.status = "cashed_out"
        self.cashed_multiplier = target_mult
        self.payout = int(round(self.bet * target_mult))
        return True, "cashed_out"

    def settle_crash(self, now_ts: float | None = None) -> bool:
        """Mark session crashed if elapsed time has reached `crash_point`."""
        if self.status != "flying":
            return True
        if self.current_multiplier(now_ts=now_ts) >= self.crash_point:
            self.status = "crashed"
            self.payout = 0
            return True
        return False

    def to_view_dict(
        self,
        *,
        balance: int | None = None,
        history: list[float] | None = None,
    ) -> dict[str, Any]:
        return {
            "status": self.status,
            "finished": self.is_finished,
            "bet": self.bet,
            "start_multiplier": CRASH_START_MULTIPLIER,
            "growth_rate": CRASH_GROWTH_RATE,
            "auto_cashout": self.auto_cashout,
            # Only reveal crash_point once finished (prevents client inspection!)
            "crash_point": self.crash_point if self.is_finished else None,
            "cashed_multiplier": self.cashed_multiplier,
            "payout": self.payout,
            "net_delta": (self.payout - self.bet) if self.is_finished else 0,
            "balance": balance,
            "history": history if history is not None else [],
        }


class CrashHistory:
    def __init__(self, max_items: int = 16) -> None:
        self._max_items = max_items
        self._bufs: dict[int, deque[float]] = {}

    def record(self, chat_id: int, crash_point: float) -> list[float]:
        buf = self._bufs.setdefault(chat_id, deque(maxlen=self._max_items))
        buf.appendleft(round(float(crash_point), 2))
        return list(buf)

    def get(self, chat_id: int) -> list[float]:
        return list(self._bufs.get(chat_id, ()))


__all__ = [
    "CRASH_GROWTH_RATE",
    "CRASH_START_MULTIPLIER",
    "CrashHistory",
    "CrashSession",
    "elapsed_for_multiplier",
    "generate_crash_point",
    "multiplier_at_elapsed",
]
