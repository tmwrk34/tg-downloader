"""
Shared Tavern Casino Economy (SQLite WAL):
- Persistent per-user credit wallets shared across Poker, Roulette, and future games.
- Automatic Daily Payday: once per calendar day, if a player's balance is below
  `STARTING_CREDITS` (1000), it is topped back up to 1000. Players with >= 1000 keep
  their full balance untouched.
- Leaderboard tracking net earnings (`net_profit`), current balance, and games played.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from services.db_base import SQLiteWALService, resolve_db_path

STARTING_CREDITS = 1000


def resolve_default_games_db() -> str:
    return resolve_db_path("GAMES_DB", "games.db", ".games_write_test")


def _get_casino_tz() -> timezone | ZoneInfo:
    tz_name = (os.getenv("CHAT_TIMEZONE") or "Europe/Kyiv").strip()
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return UTC


def _current_day_and_seconds_left(now_ts: float | None = None) -> tuple[str, int]:
    tz = _get_casino_tz()
    dt = datetime.fromtimestamp(time.time() if now_ts is None else now_ts, tz=tz)
    day_str = dt.strftime("%Y-%m-%d")
    next_midnight = (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    seconds_left = max(1, int((next_midnight - dt).total_seconds()))
    return day_str, seconds_left


@dataclass(frozen=True)
class WalletProfile:
    user_id: int
    display_name: str
    username: str | None
    balance: int
    starting_min: int
    net_profit: int
    total_wagered: int
    total_won: int
    games_played: int
    best_balance: int
    last_payday_date: str
    payday_granted: bool
    payday_amount: int
    next_payday_seconds: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "username": self.username,
            "balance": self.balance,
            "starting_min": self.starting_min,
            "net_profit": self.net_profit,
            "total_wagered": self.total_wagered,
            "total_won": self.total_won,
            "games_played": self.games_played,
            "best_balance": self.best_balance,
            "last_payday_date": self.last_payday_date,
            "payday_granted": self.payday_granted,
            "payday_amount": self.payday_amount,
            "next_payday_seconds": self.next_payday_seconds,
        }


@dataclass(frozen=True)
class LeaderboardEntry:
    rank: int
    user_id: int
    display_name: str
    username: str | None
    balance: int
    net_profit: int
    games_played: int
    best_balance: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "user_id": self.user_id,
            "display_name": self.display_name,
            "username": self.username,
            "balance": self.balance,
            "net_profit": self.net_profit,
            "games_played": self.games_played,
            "best_balance": self.best_balance,
        }


class CasinoEconomyService(SQLiteWALService):
    """Persistent SQLite WAL credit wallet, daily payday, and leaderboard service."""

    def __init__(
        self,
        db_path: str | None = None,
        starting_credits: int = STARTING_CREDITS,
    ) -> None:
        self.starting_credits = max(100, int(starting_credits))
        super().__init__(db_path or resolve_default_games_db())
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS casino_wallets (
                    user_id INTEGER PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    username TEXT,
                    balance INTEGER NOT NULL,
                    last_payday_date TEXT NOT NULL,
                    total_wagered INTEGER NOT NULL DEFAULT 0,
                    total_won INTEGER NOT NULL DEFAULT 0,
                    net_profit INTEGER NOT NULL DEFAULT 0,
                    games_played INTEGER NOT NULL DEFAULT 0,
                    best_balance INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS casino_chat_members (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (chat_id, user_id)
                );

                CREATE INDEX IF NOT EXISTS idx_casino_wallets_rank
                    ON casino_wallets(net_profit DESC, balance DESC);

                CREATE TABLE IF NOT EXISTS casino_table_escrow (
                    scope_key TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    amount INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (scope_key, user_id)
                );
                """
            )
            # Recover any escrowed chips left over from a previous container run/deploy
            leftover = self._conn.execute(
                "SELECT user_id, SUM(amount) FROM casino_table_escrow GROUP BY user_id"
            ).fetchall()
            if leftover:
                ts = time.time()
                for uid, refund_amt in leftover:
                    if refund_amt and refund_amt > 0:
                        self._conn.execute(
                            """
                            UPDATE casino_wallets
                            SET balance = balance + ?,
                                best_balance = MAX(best_balance, balance + ?),
                                updated_at = ?
                            WHERE user_id = ?
                            """,
                            (int(refund_amt), int(refund_amt), ts, int(uid)),
                        )
                self._conn.execute("DELETE FROM casino_table_escrow")
            self._conn.commit()

    def _sync_ensure_wallet(
        self,
        user_id: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
        now_ts: float | None = None,
    ) -> WalletProfile:
        ts = time.time() if now_ts is None else now_ts
        today, seconds_left = _current_day_and_seconds_left(ts)
        clean_name = (display_name or f"Player {user_id}").strip()[:64]

        with self._lock:
            row = self._conn.execute(
                """
                SELECT display_name, username, balance, last_payday_date,
                       total_wagered, total_won, net_profit, games_played, best_balance
                FROM casino_wallets
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()

            payday_granted = False
            payday_amount = 0

            if row is None:
                balance = self.starting_credits
                last_payday = today
                total_wagered = 0
                total_won = 0
                net_profit = 0
                games_played = 0
                best_balance = balance
                self._conn.execute(
                    """
                    INSERT INTO casino_wallets (
                        user_id, display_name, username, balance, last_payday_date,
                        total_wagered, total_won, net_profit, games_played, best_balance, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?)
                    """,
                    (user_id, clean_name, username, balance, last_payday, best_balance, ts),
                )
            else:
                (
                    old_name,
                    old_username,
                    balance,
                    last_payday,
                    total_wagered,
                    total_won,
                    net_profit,
                    games_played,
                    best_balance,
                ) = row
                if not (display_name or "").strip():
                    clean_name = old_name
                username = username if username is not None else old_username

                if last_payday < today:
                    last_payday = today
                    if balance < self.starting_credits:
                        payday_amount = self.starting_credits - balance
                        balance = self.starting_credits
                        payday_granted = True
                        best_balance = max(best_balance, balance)

                self._conn.execute(
                    """
                    UPDATE casino_wallets
                    SET display_name = ?, username = ?, balance = ?, last_payday_date = ?,
                        best_balance = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (clean_name, username, balance, last_payday, best_balance, ts, user_id),
                )

            if chat_id is not None:
                self._conn.execute(
                    """
                    INSERT INTO casino_chat_members (chat_id, user_id, last_seen)
                    VALUES (?, ?, ?)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET last_seen = excluded.last_seen
                    """,
                    (chat_id, user_id, ts),
                )

            self._conn.commit()

        return WalletProfile(
            user_id=user_id,
            display_name=clean_name,
            username=username,
            balance=balance,
            starting_min=self.starting_credits,
            net_profit=net_profit,
            total_wagered=total_wagered,
            total_won=total_won,
            games_played=games_played,
            best_balance=best_balance,
            last_payday_date=last_payday,
            payday_granted=payday_granted,
            payday_amount=payday_amount,
            next_payday_seconds=seconds_left,
        )

    async def get_or_create_profile(
        self,
        user_id: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
        now_ts: float | None = None,
    ) -> WalletProfile:
        return await asyncio.to_thread(
            self._sync_ensure_wallet, user_id, display_name, username, chat_id, now_ts
        )

    def _sync_withdraw_for_table(
        self,
        user_id: int,
        max_amount: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
        escrow_key: str | None = None,
    ) -> tuple[int, int]:
        """Withdraw up to `max_amount` from the user's wallet for a Poker/Blackjack/Mines buy-in.
        Optionally records `escrow_key` in SQLite so a crash or deploy auto-refunds the chips.
        Returns `(withdrawn_amount, remaining_wallet_balance)`.
        """
        profile = self._sync_ensure_wallet(user_id, display_name, username, chat_id)
        if max_amount <= 0 or profile.balance <= 0:
            return 0, profile.balance

        with self._lock:
            row = self._conn.execute(
                "SELECT balance FROM casino_wallets WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            cur_balance = int(row[0]) if row else 0
            take = min(cur_balance, max_amount)
            new_balance = cur_balance - take
            if take > 0:
                ts = time.time()
                self._conn.execute(
                    "UPDATE casino_wallets SET balance = ?, updated_at = ? WHERE user_id = ?",
                    (new_balance, ts, user_id),
                )
                if escrow_key:
                    self._conn.execute(
                        """
                        INSERT INTO casino_table_escrow (scope_key, user_id, amount, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(scope_key, user_id) DO UPDATE SET
                            amount = amount + excluded.amount,
                            updated_at = excluded.updated_at
                        """,
                        (escrow_key, user_id, take, ts),
                    )
                self._conn.commit()
            return take, new_balance

    async def withdraw_for_table(
        self,
        user_id: int,
        max_amount: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
        escrow_key: str | None = None,
    ) -> tuple[int, int]:
        return await asyncio.to_thread(
            self._sync_withdraw_for_table,
            user_id,
            max_amount,
            display_name,
            username,
            chat_id,
            escrow_key,
        )

    def _sync_deposit_from_table(
        self,
        user_id: int,
        chips_returned: int,
        session_buyin: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
        played_hand: bool = True,
        escrow_key: str | None = None,
    ) -> int:
        """Return remaining table chips to wallet, clear escrow, and record session profit/loss."""
        self._sync_ensure_wallet(user_id, display_name, username, chat_id)
        safe_returned = max(0, int(chips_returned))
        safe_buyin = max(0, int(session_buyin))
        delta = safe_returned - safe_buyin

        with self._lock:
            row = self._conn.execute(
                """
                SELECT balance, total_wagered, total_won, net_profit, games_played, best_balance
                FROM casino_wallets
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            if row is None:
                return safe_returned
            bal, wagered, won, profit, games, best = row
            new_bal = bal + safe_returned
            new_wagered = wagered + (safe_buyin if played_hand else 0)
            new_won = won + (safe_returned if played_hand else 0)
            new_profit = profit + (delta if played_hand else 0)
            new_games = games + (1 if played_hand and delta != 0 else 0)
            new_best = max(best, new_bal)
            self._conn.execute(
                """
                UPDATE casino_wallets
                SET balance = ?, total_wagered = ?, total_won = ?, net_profit = ?,
                    games_played = ?, best_balance = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    new_bal,
                    new_wagered,
                    new_won,
                    new_profit,
                    new_games,
                    new_best,
                    time.time(),
                    user_id,
                ),
            )
            if escrow_key:
                self._conn.execute(
                    "DELETE FROM casino_table_escrow WHERE scope_key = ? AND user_id = ?",
                    (escrow_key, user_id),
                )
            self._conn.commit()
            return new_bal

    async def deposit_from_table(
        self,
        user_id: int,
        chips_returned: int,
        session_buyin: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
        played_hand: bool = True,
        escrow_key: str | None = None,
    ) -> int:
        return await asyncio.to_thread(
            self._sync_deposit_from_table,
            user_id,
            chips_returned,
            session_buyin,
            display_name,
            username,
            chat_id,
            played_hand,
            escrow_key,
        )

    def _sync_settle_game(
        self,
        user_id: int,
        wager: int,
        payout: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
    ) -> tuple[bool, int, str]:
        """Atomically deduct `wager` and credit `payout` for instant casino games (Roulette)."""
        self._sync_ensure_wallet(user_id, display_name, username, chat_id)
        w = int(wager)
        p = max(0, int(payout))
        if w <= 0:
            return False, 0, "Ставка должна быть больше 0."

        with self._lock:
            row = self._conn.execute(
                """
                SELECT balance, total_wagered, total_won, net_profit, games_played, best_balance
                FROM casino_wallets
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            if row is None:
                return False, 0, "Кошелёк не найден."

            bal, wagered, won, profit, games, best = row
            if bal < w:
                return False, bal, f"Недостаточно кредитов (баланс: {bal} 🪙)."

            new_bal = bal - w + p
            delta = p - w
            new_wagered = wagered + w
            new_won = won + p
            new_profit = profit + delta
            new_games = games + 1
            new_best = max(best, new_bal)
            self._conn.execute(
                """
                UPDATE casino_wallets
                SET balance = ?, total_wagered = ?, total_won = ?, net_profit = ?,
                    games_played = ?, best_balance = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    new_bal,
                    new_wagered,
                    new_won,
                    new_profit,
                    new_games,
                    new_best,
                    time.time(),
                    user_id,
                ),
            )
            self._conn.commit()
            return True, new_bal, "OK"

    async def settle_game(
        self,
        user_id: int,
        wager: int,
        payout: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
    ) -> tuple[bool, int, str]:
        return await asyncio.to_thread(
            self._sync_settle_game, user_id, wager, payout, display_name, username, chat_id
        )

    def _sync_get_leaderboard(
        self, chat_id: int | None = None, limit: int = 25
    ) -> list[LeaderboardEntry]:
        with self._lock:
            if chat_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT w.user_id, w.display_name, w.username, w.balance,
                           w.net_profit, w.games_played, w.best_balance
                    FROM casino_wallets w
                    INNER JOIN casino_chat_members m ON m.user_id = w.user_id
                    WHERE m.chat_id = ?
                    ORDER BY w.net_profit DESC, w.balance DESC
                    LIMIT ?
                    """,
                    (chat_id, limit),
                ).fetchall()
            else:
                rows = []

            if not rows:
                rows = self._conn.execute(
                    """
                    SELECT user_id, display_name, username, balance,
                           net_profit, games_played, best_balance
                    FROM casino_wallets
                    ORDER BY net_profit DESC, balance DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        return [
            LeaderboardEntry(
                rank=idx,
                user_id=r[0],
                display_name=r[1],
                username=r[2],
                balance=r[3],
                net_profit=r[4],
                games_played=r[5],
                best_balance=r[6],
            )
            for idx, r in enumerate(rows, 1)
        ]

    async def get_leaderboard(
        self, chat_id: int | None = None, limit: int = 25
    ) -> list[LeaderboardEntry]:
        return await asyncio.to_thread(self._sync_get_leaderboard, chat_id, limit)

    def _sync_reset_season(self, chat_id: int | None = None) -> int:
        """Reset all players' balances to `starting_credits` and zero leaderboard stats."""
        ts = time.time()
        today, _ = _current_day_and_seconds_left(ts)
        with self._lock:
            if chat_id is not None and chat_id < 0:
                cur = self._conn.execute(
                    """
                    UPDATE casino_wallets
                    SET balance = ?, last_payday_date = ?, total_wagered = 0,
                        total_won = 0, net_profit = 0, games_played = 0,
                        best_balance = ?, updated_at = ?
                    WHERE user_id IN (
                        SELECT user_id FROM casino_chat_members WHERE chat_id = ?
                    )
                    """,
                    (self.starting_credits, today, self.starting_credits, ts, chat_id),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE casino_wallets
                    SET balance = ?, last_payday_date = ?, total_wagered = 0,
                        total_won = 0, net_profit = 0, games_played = 0,
                        best_balance = ?, updated_at = ?
                    """,
                    (self.starting_credits, today, self.starting_credits, ts),
                )
            self._conn.execute("DELETE FROM casino_table_escrow")
            self._conn.commit()
            return int(cur.rowcount or 0)

    async def reset_season(self, chat_id: int | None = None) -> int:
        return await asyncio.to_thread(self._sync_reset_season, chat_id)

    def _sync_find_user_by_username(self, username: str) -> tuple[int, str] | None:
        clean = username.lstrip("@").strip().lower()
        if not clean:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT user_id, display_name
                FROM casino_wallets
                WHERE LOWER(username) = ?
                LIMIT 1
                """,
                (clean,),
            ).fetchone()
        return (int(row[0]), str(row[1])) if row else None

    async def find_user_by_username(self, username: str) -> tuple[int, str] | None:
        return await asyncio.to_thread(self._sync_find_user_by_username, username)

    def _sync_admin_update_balance(
        self,
        user_id: int,
        *,
        mode: str,
        amount: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
    ) -> tuple[int, int]:
        """Admin helper: `mode='give'` adds `amount`, `mode='set'` sets exact balance.
        Returns `(old_balance, new_balance)`.
        """
        prof = self._sync_ensure_wallet(user_id, display_name, username, chat_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT balance, best_balance FROM casino_wallets WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            old_bal = int(row[0]) if row else prof.balance
            best = int(row[1]) if row else old_bal
            new_bal = max(0, old_bal + amount) if mode == "give" else max(0, amount)
            new_best = max(best, new_bal)
            self._conn.execute(
                """
                UPDATE casino_wallets
                SET balance = ?, best_balance = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (new_bal, new_best, time.time(), user_id),
            )
            self._conn.commit()
            return old_bal, new_bal

    async def admin_update_balance(
        self,
        user_id: int,
        *,
        mode: str,
        amount: int,
        display_name: str,
        username: str | None = None,
        chat_id: int | None = None,
    ) -> tuple[int, int]:
        return await asyncio.to_thread(
            self._sync_admin_update_balance,
            user_id,
            mode=mode,
            amount=amount,
            display_name=display_name,
            username=username,
            chat_id=chat_id,
        )


__all__ = [
    "STARTING_CREDITS",
    "CasinoEconomyService",
    "LeaderboardEntry",
    "WalletProfile",
    "resolve_default_games_db",
]
