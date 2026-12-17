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

import asyncio
import secrets
import time
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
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
    "DEFAULT_ROULETTE_BETTING_SECONDS",
    "EUROPEAN_WHEEL_ORDER",
    "RED_NUMBERS",
    "RouletteRoom",
    "RouletteSeatPlayer",
    "RouletteTableHistory",
    "ValidatedBet",
    "number_color",
    "parse_and_validate_bets",
    "spin_european_wheel",
]


DEFAULT_ROULETTE_BETTING_SECONDS = 30.0
DEFAULT_ROULETTE_SPIN_DURATION_SECONDS = 6.2


@dataclass
class RouletteSeatPlayer:
    user_id: int
    display_name: str
    username: str | None = None
    bets: list[ValidatedBet] = field(default_factory=list)
    is_ready: bool = False

    @property
    def total_bet(self) -> int:
        return sum(b.amount for b in self.bets)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "total_bet": self.total_bet,
            "bets_count": len(self.bets),
            "is_ready": self.is_ready,
        }


class RouletteRoom:
    """
    Shared multiplayer European Roulette table for a chat.
    - Tracks all connected players at the table.
    - Starts a 30-second dealer betting countdown as soon as the first bet is placed.
    - Spins automatically when the countdown expires, immediately when a solo player
      clicks Spin, or early when all seated players click Ready.
    """

    def __init__(
        self,
        chat_id: int,
        *,
        betting_seconds: float = DEFAULT_ROULETTE_BETTING_SECONDS,
        spin_duration_seconds: float = DEFAULT_ROULETTE_SPIN_DURATION_SECONDS,
        on_state_change: Callable[[RouletteRoom], Coroutine[Any, Any, None]] | None = None,
        on_spin_trigger: Callable[[RouletteRoom], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self.chat_id = chat_id
        self.betting_seconds = betting_seconds
        self.spin_duration_seconds = spin_duration_seconds
        self._on_state_change = on_state_change
        self._on_spin_trigger = on_spin_trigger

        self.stage: str = "waiting"  # waiting | betting | spinning
        self.betting_deadline: float | None = None
        self.players: dict[int, RouletteSeatPlayer] = {}
        self._timer_task: asyncio.Task[None] | None = None
        self._reset_task: asyncio.Task[None] | None = None
        self.last_spin: dict[str, Any] | None = None

    def join(self, user_id: int, display_name: str, username: str | None = None) -> None:
        existing = self.players.get(user_id)
        if existing:
            existing.display_name = display_name or existing.display_name
            existing.username = username if username is not None else existing.username
        else:
            self.players[user_id] = RouletteSeatPlayer(
                user_id=user_id,
                display_name=display_name or f"Player {user_id}",
                username=username,
            )

    def leave(self, user_id: int) -> None:
        self.players.pop(user_id, None)
        if self.stage == "betting" and not self.has_any_bets():
            self._cancel_betting_timer()
            self.stage = "waiting"
            self.betting_deadline = None

    def has_any_bets(self) -> bool:
        return any(p.total_bet > 0 for p in self.players.values())

    def set_player_bets(
        self,
        user_id: int,
        raw_bets: list[dict[str, Any]],
        *,
        max_balance: int | None = None,
    ) -> tuple[bool, str]:
        if self.stage == "spinning":
            return False, "Ставки закрыты — колесо уже крутится!"
        player = self.players.get(user_id)
        if player is None:
            return False, "Вы не за столом рулетки."

        if not raw_bets:
            player.bets = []
            player.is_ready = False
            if self.stage == "betting" and not self.has_any_bets():
                self._cancel_betting_timer()
                self.stage = "waiting"
                self.betting_deadline = None
            return True, "Ставки очищены."

        validated, err = parse_and_validate_bets(raw_bets)
        if err:
            return False, err

        total = sum(b.amount for b in validated)
        if max_balance is not None and total > max_balance:
            return False, f"Недостаточно кредитов (баланс: {max_balance} 🪙)."

        player.bets = validated
        if self.stage == "waiting":
            self.stage = "betting"
            self._start_betting_timer()
        return True, "OK"

    def toggle_ready(self, user_id: int) -> tuple[bool, str, bool]:
        """Toggle player's ready state. Returns `(ok, msg, should_spin_now)`."""
        if self.stage == "spinning":
            return False, "Колесо уже крутится!", False
        player = self.players.get(user_id)
        if player is None:
            return False, "Вы не за столом.", False
        if not self.has_any_bets():
            return False, "Сначала сделайте хотя бы одну ставку!", False

        player.is_ready = not player.is_ready
        all_ready = len(self.players) > 0 and all(p.is_ready for p in self.players.values())
        if all_ready:
            return True, "Все готовы! Дилер запускает рулетку!", True
        return True, "Готовность обновлена.", False

    def can_spin_immediately(self, user_id: int) -> tuple[bool, str]:
        if self.stage == "spinning":
            return False, "Колесо уже крутится!"
        if not self.has_any_bets():
            return False, "Сделайте хотя бы одну ставку!"
        if len(self.players) <= 1:
            return True, "OK"
        # Multiplayer: allow immediate spin only if everyone is ready
        player = self.players.get(user_id)
        if player:
            player.is_ready = True
        if all(p.is_ready for p in self.players.values()):
            return True, "OK"
        return False, "Ждём других игроков или окончания таймера дилера (30с)."

    def _start_betting_timer(self) -> None:
        self._cancel_betting_timer()
        self.betting_deadline = time.time() + self.betting_seconds
        try:
            loop = asyncio.get_running_loop()
            self._timer_task = loop.create_task(self._betting_countdown_coro())
        except RuntimeError:
            self._timer_task = None

    def _cancel_betting_timer(self) -> None:
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()
        self._timer_task = None

    async def _betting_countdown_coro(self) -> None:
        try:
            await asyncio.sleep(self.betting_seconds)
            if self.stage == "betting" and self.has_any_bets() and self._on_spin_trigger:
                await self._on_spin_trigger(self)
        except asyncio.CancelledError:
            return

    def begin_spin_lock(self) -> dict[int, list[ValidatedBet]]:
        """Transition room to `spinning` and snapshot all players' bets."""
        self._cancel_betting_timer()
        self.stage = "spinning"
        self.betting_deadline = None
        snapshot = {uid: list(p.bets) for uid, p in self.players.items() if p.bets}
        return snapshot

    def schedule_post_spin_reset(self) -> None:
        if self._reset_task and not self._reset_task.done():
            self._reset_task.cancel()
        try:
            loop = asyncio.get_running_loop()
            self._reset_task = loop.create_task(self._post_spin_reset_coro())
        except RuntimeError:
            self._finish_spin_reset()

    def _finish_spin_reset(self) -> None:
        self.stage = "waiting"
        self.betting_deadline = None
        for p in self.players.values():
            p.bets = []
            p.is_ready = False

    async def _post_spin_reset_coro(self) -> None:
        try:
            await asyncio.sleep(self.spin_duration_seconds)
            self._finish_spin_reset()
            if self._on_state_change:
                await self._on_state_change(self)
        except asyncio.CancelledError:
            return

    def close(self) -> None:
        self._cancel_betting_timer()
        if self._reset_task and not self._reset_task.done():
            self._reset_task.cancel()
        self._reset_task = None

    def to_state_dict(
        self,
        *,
        history: list[dict[str, Any]],
        viewer_user_id: int | None = None,
        wallet_balance: int | None = None,
    ) -> dict[str, Any]:
        remaining = 0.0
        if self.stage == "betting" and self.betting_deadline is not None:
            remaining = max(0.0, self.betting_deadline - time.time())
        viewer = self.players.get(viewer_user_id) if viewer_user_id is not None else None
        return {
            "chat_id": self.chat_id,
            "stage": self.stage,
            "betting_seconds": self.betting_seconds,
            "betting_remaining": round(remaining, 2),
            "betting_deadline": self.betting_deadline,
            "players": [p.to_public_dict() for p in self.players.values()],
            "players_count": len(self.players),
            "ready_count": sum(1 for p in self.players.values() if p.is_ready),
            "total_table_bet": sum(p.total_bet for p in self.players.values()),
            "viewer_is_ready": bool(viewer.is_ready) if viewer else False,
            "viewer_bets": [
                {"type": b.bet_type, "value": b.value, "amount": b.amount}
                for b in (viewer.bets if viewer else [])
            ],
            "wallet_balance": wallet_balance,
            "history": history,
        }
