"""
Server-authoritative Mines (5x5 Grid) Engine for Tavern Casino.

Rules:
- 5x5 grid (25 tiles) with configurable `mines_count` (1..24).
- Cryptographic placement of mines (`secrets.SystemRandom().sample`).
- Fair combinatoric multiplier progression with 3% house edge (`0.97`):
  `mult(k) = 0.97 * prod_{i=0..k-1} ((25 - i) / (25 - mines - i))`.
- Player can cash out after revealing >= 1 safe diamond tile, or wins automatically
  when all safe tiles are revealed.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

GRID_SIZE = 25
HOUSE_EDGE = 0.97
_RNG = secrets.SystemRandom()


def compute_mines_multiplier(mines_count: int, safe_revealed: int) -> float:
    """Compute exact payout multiplier after revealing `safe_revealed` diamonds."""
    if safe_revealed <= 0:
        return 1.0
    m = max(1, min(GRID_SIZE - 1, int(mines_count)))
    safe_total = GRID_SIZE - m
    if safe_revealed > safe_total:
        safe_revealed = safe_total

    fair = 1.0
    for i in range(safe_revealed):
        fair *= (GRID_SIZE - i) / (safe_total - i)
    return round(max(1.01, fair * HOUSE_EDGE), 2)


@dataclass
class MinesSession:
    user_id: int
    chat_id: int
    bet: int
    mines_count: int
    mines: frozenset[int] = field(default_factory=frozenset)
    revealed: set[int] = field(default_factory=set)
    status: str = "playing"  # playing | cashed_out | exploded | cleared
    hit_mine: int | None = None
    payout: int = 0

    @classmethod
    def create(
        cls,
        user_id: int,
        chat_id: int,
        bet: int,
        mines_count: int,
        *,
        forced_mines: set[int] | None = None,
    ) -> MinesSession:
        m = max(1, min(GRID_SIZE - 1, int(mines_count)))
        mine_set = (
            frozenset(forced_mines)
            if forced_mines is not None
            else frozenset(_RNG.sample(range(GRID_SIZE), m))
        )
        return cls(
            user_id=user_id,
            chat_id=chat_id,
            bet=int(bet),
            mines_count=len(mine_set),
            mines=mine_set,
        )

    @property
    def safe_total(self) -> int:
        return GRID_SIZE - self.mines_count

    @property
    def multiplier(self) -> float:
        return compute_mines_multiplier(self.mines_count, len(self.revealed))

    @property
    def next_multiplier(self) -> float:
        if len(self.revealed) >= self.safe_total:
            return self.multiplier
        return compute_mines_multiplier(self.mines_count, len(self.revealed) + 1)

    @property
    def current_cashout_amount(self) -> int:
        if not self.revealed:
            return self.bet
        return int(round(self.bet * self.multiplier))

    @property
    def is_finished(self) -> bool:
        return self.status != "playing"

    def reveal(self, tile_index: int) -> tuple[bool, str]:
        if self.status != "playing":
            return False, "Раунд уже завершён."
        if not (0 <= tile_index < GRID_SIZE):
            return False, "Неверный номер клетки."
        if tile_index in self.revealed:
            return False, "Клетка уже открыта."

        if tile_index in self.mines:
            self.hit_mine = tile_index
            self.status = "exploded"
            self.payout = 0
            return True, "boom"

        self.revealed.add(tile_index)
        if len(self.revealed) >= self.safe_total:
            self.status = "cleared"
            self.payout = self.current_cashout_amount
            return True, "cleared"
        return True, "safe"

    def cashout(self) -> tuple[bool, str]:
        if self.status != "playing":
            return False, "Раунд уже завершён."
        if not self.revealed:
            return False, "Откройте хотя бы одну клетку перед выводом."
        self.status = "cashed_out"
        self.payout = self.current_cashout_amount
        return True, "OK"

    def to_view_dict(self, *, balance: int | None = None) -> dict[str, Any]:
        return {
            "status": self.status,
            "finished": self.is_finished,
            "bet": self.bet,
            "mines_count": self.mines_count,
            "revealed": sorted(self.revealed),
            "mines": sorted(self.mines) if self.is_finished else [],
            "hit_mine": self.hit_mine,
            "multiplier": self.multiplier,
            "next_multiplier": self.next_multiplier,
            "cashout_amount": self.current_cashout_amount if self.revealed else 0,
            "payout": self.payout,
            "net_delta": (self.payout - self.bet) if self.is_finished else 0,
            "balance": balance,
        }


__all__ = [
    "GRID_SIZE",
    "MinesSession",
    "compute_mines_multiplier",
]
