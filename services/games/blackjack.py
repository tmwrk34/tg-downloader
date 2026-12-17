"""
Server-authoritative Blackjack (21) Engine for Tavern Casino.

Rules:
- Standard 6-deck shuffled shoe (cryptographic `secrets.SystemRandom`).
- Natural Blackjack (21 on initial 2 cards) pays 3:2 (2.5x total return).
- Actions: `hit`, `stand`, `double` (doubles bet on 2-card hand, draws 1 card, stands).
- Dealer hits on <= 16 and stands on all 17s.
- Push returns original bet (1x).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

_SUITS = ("♠", "♥", "♦", "♣")
_RANKS = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
_RNG = secrets.SystemRandom()


def _new_shoe(num_decks: int = 6) -> list[str]:
    cards = [f"{r}{s}" for _ in range(num_decks) for s in _SUITS for r in _RANKS]
    _RNG.shuffle(cards)
    return cards


def hand_value(cards: list[str]) -> tuple[int, bool]:
    """Return `(best_total, is_soft)` for a Blackjack hand."""
    total = 0
    aces = 0
    for c in cards:
        rank = c[:-1]
        if rank in ("J", "Q", "K"):
            total += 10
        elif rank == "A":
            total += 11
            aces += 1
        else:
            total += int(rank)
    while total > 21 and aces > 0:
        total -= 10
        aces -= 1
    return total, (aces > 0 and total <= 21)


def is_natural_blackjack(cards: list[str]) -> bool:
    total, _ = hand_value(cards)
    return len(cards) == 2 and total == 21


@dataclass
class BlackjackSession:
    user_id: int
    chat_id: int
    bet: int
    shoe: list[str] = field(default_factory=_new_shoe)
    player_cards: list[str] = field(default_factory=list)
    dealer_cards: list[str] = field(default_factory=list)
    status: str = "playing"  # playing | blackjack | win | lose | push | bust
    doubled: bool = False
    payout: int = 0

    def draw(self) -> str:
        if len(self.shoe) < 15:
            self.shoe = _new_shoe()
        return self.shoe.pop()

    def deal_initial(self) -> None:
        self.player_cards = [self.draw(), self.draw()]
        self.dealer_cards = [self.draw(), self.draw()]
        p_bj = is_natural_blackjack(self.player_cards)
        d_bj = is_natural_blackjack(self.dealer_cards)
        if p_bj and d_bj:
            self.status = "push"
            self.payout = self.bet
        elif p_bj:
            self.status = "blackjack"
            self.payout = int(self.bet * 2.5)
        elif d_bj:
            self.status = "lose"
            self.payout = 0
        else:
            self.status = "playing"
            self.payout = 0

    def hit(self) -> None:
        if self.status != "playing":
            return
        self.player_cards.append(self.draw())
        total, _ = hand_value(self.player_cards)
        if total > 21:
            self.status = "bust"
            self.payout = 0
        elif total == 21:
            self.stand()

    def stand(self) -> None:
        if self.status != "playing":
            return
        while True:
            d_total, _ = hand_value(self.dealer_cards)
            if d_total < 17:
                self.dealer_cards.append(self.draw())
            else:
                break

        p_total, _ = hand_value(self.player_cards)
        d_total, _ = hand_value(self.dealer_cards)

        if d_total > 21 or p_total > d_total:
            self.status = "win"
            self.payout = self.bet * 2
        elif p_total == d_total:
            self.status = "push"
            self.payout = self.bet
        else:
            self.status = "lose"
            self.payout = 0

    def double_down(self) -> None:
        if self.status != "playing" or len(self.player_cards) != 2:
            return
        self.bet *= 2
        self.doubled = True
        self.player_cards.append(self.draw())
        total, _ = hand_value(self.player_cards)
        if total > 21:
            self.status = "bust"
            self.payout = 0
        else:
            self.stand()

    @property
    def is_finished(self) -> bool:
        return self.status != "playing"

    def to_view_dict(self, *, balance: int | None = None) -> dict[str, Any]:
        p_total, p_soft = hand_value(self.player_cards)
        if self.is_finished:
            visible_dealer = list(self.dealer_cards)
            d_total, _ = hand_value(self.dealer_cards)
        else:
            visible_dealer = [self.dealer_cards[0], "??"] if self.dealer_cards else []
            d_total, _ = hand_value(self.dealer_cards[:1]) if self.dealer_cards else (0, False)

        return {
            "status": self.status,
            "finished": self.is_finished,
            "bet": self.bet,
            "payout": self.payout,
            "net_delta": (self.payout - self.bet) if self.is_finished else 0,
            "doubled": self.doubled,
            "can_double": (self.status == "playing" and len(self.player_cards) == 2),
            "player_cards": list(self.player_cards),
            "player_total": p_total,
            "player_soft": p_soft,
            "dealer_cards": visible_dealer,
            "dealer_total": d_total,
            "balance": balance,
        }


__all__ = [
    "BlackjackSession",
    "hand_value",
    "is_natural_blackjack",
]
