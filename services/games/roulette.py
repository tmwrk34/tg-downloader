"""
Full European Single-Zero (0–36) Roulette Engine.

Supports authentic casino bets and exact payout odds:
- Inside bets:
  - straight (1 number): 35:1
  - split (2 adjacent numbers on the 3x12 layout or 0 + {1,2,3}): 17:1
  - street (3-number row, or 0-1-2 / 0-2-3): 11:1
  - corner (4-number square, or 0-1-2-3 first four): 8:1
- Outside bets:
  - dozen (1st 12 / 2nd 12 / 3rd 12): 2:1
  - column (col 1 / col 2 / col 3): 2:1
  - red / black, even / odd, low (1-18) / high (19-36): 1:1
"""

from __future__ import annotations

import secrets
from collections import deque
from dataclasses import dataclass
from typing import Any

# Authentic European single-zero wheel sequence (clockwise)
EUROPEAN_WHEEL_ORDER: tuple[int, ...] = (
    0,
    32,
    15,
    19,
    4,
    21,
    2,
    25,
    17,
    34,
    6,
    27,
    13,
    36,
    11,
    30,
    8,
    23,
    10,
    5,
    24,
    16,
    33,
    1,
    20,
    14,
    31,
    9,
    22,
    18,
    29,
    7,
    28,
    12,
    35,
    3,
    26,
)

RED_NUMBERS: frozenset[int] = frozenset(
    {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
)
BLACK_NUMBERS: frozenset[int] = frozenset(n for n in range(1, 37) if n not in RED_NUMBERS)

MAX_BETS_PER_SPIN = 40
MAX_BET_PER_SPOT = 100_000


def number_color(num: int) -> str:
    if num == 0:
        return "green"
    return "red" if num in RED_NUMBERS else "black"


def _build_valid_splits() -> frozenset[frozenset[int]]:
    splits: set[frozenset[int]] = {
        frozenset({0, 1}),
        frozenset({0, 2}),
        frozenset({0, 3}),
    }
    for n in range(1, 37):
        # Horizontal neighbor in the same 3-number column (n and n+3)
        if n + 3 <= 36:
            splits.add(frozenset({n, n + 3}))
        # Vertical neighbor in the same street (1-2, 2-3, 4-5, 5-6, ...)
        if n % 3 != 0:
            splits.add(frozenset({n, n + 1}))
    return frozenset(splits)


def _build_valid_streets() -> frozenset[frozenset[int]]:
    streets: set[frozenset[int]] = {
        frozenset({0, 1, 2}),
        frozenset({0, 2, 3}),
    }
    for start in range(1, 35, 3):
        streets.add(frozenset({start, start + 1, start + 2}))
    return frozenset(streets)


def _build_valid_corners() -> frozenset[frozenset[int]]:
    corners: set[frozenset[int]] = {frozenset({0, 1, 2, 3})}
    for start in range(1, 34, 3):
        corners.add(frozenset({start, start + 1, start + 3, start + 4}))
        corners.add(frozenset({start + 1, start + 2, start + 4, start + 5}))
    return frozenset(corners)


VALID_SPLITS = _build_valid_splits()
VALID_STREETS = _build_valid_streets()
VALID_CORNERS = _build_valid_corners()

DOZEN_SETS: dict[str, frozenset[int]] = {
    "1": frozenset(range(1, 13)),
    "2": frozenset(range(13, 25)),
    "3": frozenset(range(25, 37)),
}

COLUMN_SETS: dict[str, frozenset[int]] = {
    "1": frozenset(range(1, 37, 3)),
    "2": frozenset(range(2, 37, 3)),
    "3": frozenset(range(3, 37, 3)),
}


@dataclass(frozen=True)
class ValidatedBet:
    bet_type: str
    value: str
    numbers: frozenset[int]
    amount: int
    odds: int  # profit multiplier (e.g., 35 for straight -> total return = amount * 36)

    def payout_for(self, winning_number: int) -> int:
        if winning_number in self.numbers:
            return self.amount * (self.odds + 1)
        return 0


def parse_and_validate_bets(
    raw_bets: list[dict[str, Any]],
) -> tuple[list[ValidatedBet], str | None]:
    """Validate a list of client bet dicts into canonical `ValidatedBet` objects."""
    if not isinstance(raw_bets, list) or not raw_bets:
        return [], "Сделайте хотя бы одну ставку."
    if len(raw_bets) > MAX_BETS_PER_SPIN:
        return [], f"Максимум {MAX_BETS_PER_SPIN} ставок за один спин."

    validated: list[ValidatedBet] = []
    for item in raw_bets:
        if not isinstance(item, dict):
            return [], "Неверный формат ставки."
        bet_type = str(item.get("type") or "").strip().lower()
        raw_val = item.get("value")
        try:
            amount = int(item.get("amount", 0))
        except (TypeError, ValueError):
            return [], "Некорректная сумма ставки."

        if amount <= 0 or amount > MAX_BET_PER_SPOT:
            return [], "Сумма ставки должна быть положительной."

        if bet_type == "straight":
            try:
                num = int(raw_val)
            except (TypeError, ValueError):
                return [], "Неверный номер для прямой ставки."
            if not (0 <= num <= 36):
                return [], "Номер должен быть от 0 до 36."
            validated.append(ValidatedBet("straight", str(num), frozenset({num}), amount, odds=35))

        elif bet_type in ("split", "street", "corner"):
            nums_list: list[int] = []
            if isinstance(raw_val, list):
                raw_parts = raw_val
            else:
                raw_parts = [
                    p for p in str(raw_val or "").replace("-", ",").split(",") if p.strip()
                ]
            try:
                nums_list = [int(x) for x in raw_parts]
            except (TypeError, ValueError):
                return [], f"Неверные номера для ставки {bet_type}."
            num_set = frozenset(nums_list)
            if bet_type == "split":
                if num_set not in VALID_SPLITS:
                    return [], f"Недопустимый сплит: {sorted(num_set)}."
                odds = 17
            elif bet_type == "street":
                if num_set not in VALID_STREETS:
                    return [], f"Недопустимый стрит: {sorted(num_set)}."
                odds = 11
            else:
                if num_set not in VALID_CORNERS:
                    return [], f"Недопустимое каре: {sorted(num_set)}."
                odds = 8
            key = ",".join(str(n) for n in sorted(num_set))
            validated.append(ValidatedBet(bet_type, key, num_set, amount, odds=odds))

        elif bet_type == "dozen":
            key = str(raw_val or "").strip()
            if key not in DOZEN_SETS:
                return [], "Неверная дюжина (1, 2 или 3)."
            validated.append(ValidatedBet("dozen", key, DOZEN_SETS[key], amount, odds=2))

        elif bet_type == "column":
            key = str(raw_val or "").strip()
            if key not in COLUMN_SETS:
                return [], "Неверная колонна (1, 2 или 3)."
            validated.append(ValidatedBet("column", key, COLUMN_SETS[key], amount, odds=2))

        elif bet_type == "red":
            validated.append(ValidatedBet("red", "red", RED_NUMBERS, amount, odds=1))
        elif bet_type == "black":
            validated.append(ValidatedBet("black", "black", BLACK_NUMBERS, amount, odds=1))
        elif bet_type == "even":
            validated.append(
                ValidatedBet("even", "even", frozenset(range(2, 37, 2)), amount, odds=1)
            )
        elif bet_type == "odd":
            validated.append(ValidatedBet("odd", "odd", frozenset(range(1, 36, 2)), amount, odds=1))
        elif bet_type == "low":
            validated.append(ValidatedBet("low", "low", frozenset(range(1, 19)), amount, odds=1))
        elif bet_type == "high":
            validated.append(ValidatedBet("high", "high", frozenset(range(19, 37)), amount, odds=1))
        else:
            return [], f"Неизвестный тип ставки: {bet_type}"

    return validated, None


class RouletteTableHistory:
    """In-memory ring buffer of recent roulette spin outcomes per chat."""

    def __init__(self, max_items: int = 20) -> None:
        self._max_items = max_items
        self._history: dict[int, deque[dict[str, Any]]] = {}

    def record(self, chat_id: int, number: int) -> list[dict[str, Any]]:
        buf = self._history.setdefault(chat_id, deque(maxlen=self._max_items))
        buf.appendleft({"number": number, "color": number_color(number)})
        return list(buf)

    def get(self, chat_id: int) -> list[dict[str, Any]]:
        return list(self._history.get(chat_id, ()))


def spin_european_wheel(
    bets: list[ValidatedBet],
    *,
    forced_number: int | None = None,
) -> dict[str, Any]:
    """Spin the European wheel and compute total bet, payout, and winning bet breakdown."""
    winning_number = (
        int(forced_number)
        if forced_number is not None and 0 <= int(forced_number) <= 36
        else secrets.randbelow(37)
    )
    total_bet = sum(b.amount for b in bets)
    total_payout = 0
    winning_bets: list[dict[str, Any]] = []

    for b in bets:
        pay = b.payout_for(winning_number)
        if pay > 0:
            total_payout += pay
            winning_bets.append(
                {
                    "type": b.bet_type,
                    "value": b.value,
                    "amount": b.amount,
                    "payout": pay,
                    "odds": b.odds,
                }
            )

    return {
        "winning_number": winning_number,
        "color": number_color(winning_number),
        "wheel_index": EUROPEAN_WHEEL_ORDER.index(winning_number),
        "total_bet": total_bet,
        "total_payout": total_payout,
        "net_delta": total_payout - total_bet,
        "winning_bets": winning_bets,
    }


__all__ = [
    "BLACK_NUMBERS",
    "EUROPEAN_WHEEL_ORDER",
    "RED_NUMBERS",
    "RouletteTableHistory",
    "ValidatedBet",
    "number_color",
    "parse_and_validate_bets",
    "spin_european_wheel",
]
