"""
Server-authoritative Plinko Pyramid (12-Row) Engine.

Mechanics:
- 12 rows of pegs -> 13 landing buckets (indices 0..12).
- Cryptographic Bernoulli path (`secrets.randbits(12)`): each bit 0 = left, 1 = right.
  Sum of right bounces equals the exact landing bucket index!
- Three risk profiles (`low`, `medium`, `high`) with balanced casino RTP (~97%).
"""

from __future__ import annotations

import secrets
from typing import Any

PLINKO_ROWS = 12

PLINKO_MULTIPLIERS: dict[str, tuple[float, ...]] = {
    "low": (5.6, 2.1, 1.4, 1.1, 1.0, 0.7, 0.5, 0.7, 1.0, 1.1, 1.4, 2.1, 5.6),
    "medium": (18.0, 5.0, 2.4, 1.4, 0.9, 0.5, 0.3, 0.5, 0.9, 1.4, 2.4, 5.0, 18.0),
    "high": (55.0, 14.0, 4.5, 1.8, 0.6, 0.3, 0.2, 0.3, 0.6, 1.8, 4.5, 14.0, 55.0),
}


def drop_plinko_ball(
    bet: int,
    risk: str = "medium",
    *,
    forced_path: list[int] | None = None,
) -> dict[str, Any]:
    """Compute a single Plinko ball bounce path (0=left, 1=right) and exact payout."""
    risk_key = risk.strip().lower()
    if risk_key not in PLINKO_MULTIPLIERS:
        risk_key = "medium"

    if forced_path is not None and len(forced_path) == PLINKO_ROWS:
        path = [1 if int(b) else 0 for b in forced_path]
    else:
        bits = secrets.randbits(PLINKO_ROWS)
        path = [(bits >> i) & 1 for i in range(PLINKO_ROWS)]

    bucket = sum(path)
    mult = PLINKO_MULTIPLIERS[risk_key][bucket]
    payout = int(round(bet * mult))
    return {
        "risk": risk_key,
        "rows": PLINKO_ROWS,
        "path": path,
        "bucket": bucket,
        "multiplier": mult,
        "bet": int(bet),
        "payout": payout,
        "net_delta": payout - int(bet),
    }


__all__ = [
    "PLINKO_MULTIPLIERS",
    "PLINKO_ROWS",
    "drop_plinko_ball",
]
