"""Unit tests for shared Casino Economy (Daily Payday + Leaderboard), European Roulette, and Multi-Room Poker."""

from __future__ import annotations

from pathlib import Path

import pytest

from services.games.economy import CasinoEconomyService
from services.games.manager import GamesTableManager
from services.games.roulette import (
    EUROPEAN_WHEEL_ORDER,
    number_color,
    parse_and_validate_bets,
    spin_european_wheel,
)


@pytest.mark.asyncio
async def test_economy_daily_payday_and_leaderboard(tmp_path: Path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    eco = CasinoEconomyService(db_path=str(tmp_path / "games.db"), starting_credits=1000)
    try:
        # Today at 12:00 Europe/Kyiv so `day1 + 3600` never crosses midnight and matches settle_game()
        day1 = (
            datetime.now(ZoneInfo("Europe/Kyiv"))
            .replace(hour=12, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        day2 = day1 + 86_400.0

        # New player starts with 1000
        p1 = await eco.get_or_create_profile(101, "Alice", "alice", chat_id=-100, now_ts=day1)
        assert p1.balance == 1000
        assert p1.payday_granted is False

        # Alice loses 800 -> balance 200
        ok, bal, _ = await eco.settle_game(
            101, wager=800, payout=0, display_name="Alice", chat_id=-100
        )
        assert ok is True
        assert bal == 200

        # Same day: still 200 (no payday yet)
        p1_same = await eco.get_or_create_profile(
            101, "Alice", "alice", chat_id=-100, now_ts=day1 + 3600
        )
        assert p1_same.balance == 200
        assert p1_same.payday_granted is False

        # Next day: balance < 1000 -> topped back up to 1000
        p1_next = await eco.get_or_create_profile(101, "Alice", "alice", chat_id=-100, now_ts=day2)
        assert p1_next.balance == 1000
        assert p1_next.payday_granted is True
        assert p1_next.payday_amount == 800

        # Bob wins +1500 -> balance 2500 -> next day stays 2500 (never reset down!)
        await eco.get_or_create_profile(202, "Bob", "bob", chat_id=-100, now_ts=day1)
        ok_bob, bal_bob, _ = await eco.settle_game(
            202, wager=500, payout=2000, display_name="Bob", chat_id=-100
        )
        assert ok_bob is True
        assert bal_bob == 2500

        p2_next = await eco.get_or_create_profile(202, "Bob", "bob", chat_id=-100, now_ts=day2)
        assert p2_next.balance == 2500
        assert p2_next.payday_granted is False

        # Leaderboard ranks Bob #1 (+1500) ahead of Alice (-800)
        lb = await eco.get_leaderboard(chat_id=-100)
        assert len(lb) == 2
        assert lb[0].user_id == 202
        assert lb[0].net_profit == 1500
        assert lb[1].user_id == 101
        assert lb[1].net_profit == -800
    finally:
        eco.close()


@pytest.mark.asyncio
async def test_economy_poker_table_withdraw_and_deposit(tmp_path: Path):
    eco = CasinoEconomyService(db_path=str(tmp_path / "poker_eco.db"), starting_credits=1000)
    try:
        taken, rem = await eco.withdraw_for_table(7, 1000, "Illya", chat_id=-55)
        assert taken == 1000
        assert rem == 0

        # Player leaves table with 1450 chips (+450 profit)
        new_bal = await eco.deposit_from_table(
            7, chips_returned=1450, session_buyin=1000, display_name="Illya", chat_id=-55
        )
        assert new_bal == 1450

        lb = await eco.get_leaderboard(chat_id=-55)
        assert lb[0].net_profit == 450
        assert lb[0].balance == 1450
    finally:
        eco.close()


def test_european_roulette_all_bet_types_and_payouts():
    assert len(EUROPEAN_WHEEL_ORDER) == 37
    assert set(EUROPEAN_WHEEL_ORDER) == set(range(37))
    assert number_color(0) == "green"
    assert number_color(17) == "black"
    assert number_color(32) == "red"

    raw_bets = [
        {"type": "straight", "value": "17", "amount": 10},  # wins 360
        {"type": "split", "value": "14,17", "amount": 10},  # wins 180
        {"type": "street", "value": "16,17,18", "amount": 10},  # wins 120
        {"type": "corner", "value": "13,14,16,17", "amount": 10},  # wins 90
        {"type": "dozen", "value": "2", "amount": 10},  # 13..24 -> wins 30
        {"type": "column", "value": "2", "amount": 10},  # 2,5,8,11,14,17... -> wins 30
        {"type": "black", "value": "black", "amount": 10},  # 17 is black -> wins 20
        {"type": "odd", "value": "odd", "amount": 10},  # 17 is odd -> wins 20
        {"type": "low", "value": "low", "amount": 10},  # 1..18 -> wins 20
        {"type": "red", "value": "red", "amount": 10},  # loses -> 0
    ]
    bets, err = parse_and_validate_bets(raw_bets)
    assert err is None
    assert len(bets) == 10

    res = spin_european_wheel(bets, forced_number=17)
    assert res["winning_number"] == 17
    assert res["color"] == "black"
    assert res["total_bet"] == 100
    assert res["total_payout"] == 360 + 180 + 120 + 90 + 30 + 30 + 20 + 20 + 20
    assert res["net_delta"] == res["total_payout"] - 100


def test_european_roulette_zero_and_validation_errors():
    # Zero beats outside bets (red/black/even/odd/low/high/dozen/column) but pays straight 0 and 0-1 split
    bets, err = parse_and_validate_bets(
        [
            {"type": "straight", "value": "0", "amount": 10},
            {"type": "split", "value": "0,1", "amount": 10},
            {"type": "even", "value": "even", "amount": 50},
            {"type": "red", "value": "red", "amount": 50},
        ]
    )
    assert err is None
    res = spin_european_wheel(bets, forced_number=0)
    assert res["total_payout"] == 360 + 180

    # Invalid non-adjacent split rejected
    _, err_bad = parse_and_validate_bets([{"type": "split", "value": "1,36", "amount": 10}])
    assert err_bad is not None

    # Out-of-range number rejected
    _, err_range = parse_and_validate_bets([{"type": "straight", "value": "37", "amount": 10}])
    assert err_range is not None


def test_multi_room_poker_manager():
    mgr = GamesTableManager()
    rooms = mgr.list_poker_rooms(-777)
    assert len(rooms) == 1
    assert rooms[0].is_main is True

    custom, msg = mgr.create_poker_room(-777, "VIP 1v1", "Illya", small_blind=25, big_blind=50)
    assert custom is not None
    assert msg == "OK"
    assert custom.name == "VIP 1v1"
    assert custom.table.config.small_blind == 25
    assert custom.table.config.big_blind == 50

    rooms_after = mgr.list_poker_rooms(-777)
    assert len(rooms_after) == 2
    assert mgr.get_or_create_room_for_chat(-777, custom.room_id) is custom


@pytest.mark.asyncio
async def test_multiplayer_roulette_room_30s_dealer_timer_and_ready():
    import asyncio

    from services.games.roulette import RouletteRoom

    triggered = asyncio.Event()

    async def _on_spin(r: RouletteRoom) -> None:
        triggered.set()

    room = RouletteRoom(
        chat_id=-500,
        betting_seconds=0.15,
        spin_duration_seconds=0.05,
        on_spin_trigger=_on_spin,
    )
    try:
        room.join(1, "Illya")
        room.join(2, "Cipher")
        assert room.stage == "waiting"

        # First player places a bet -> dealer starts countdown
        ok, _ = room.set_player_bets(
            1, [{"type": "red", "value": "red", "amount": 50}], max_balance=1000
        )
        assert ok is True
        assert room.stage == "betting"
        assert room.betting_deadline is not None

        # Second player joins with a bet; cannot spin immediately until both ready or timer expires
        ok2, _ = room.set_player_bets(
            2, [{"type": "straight", "value": "17", "amount": 25}], max_balance=1000
        )
        assert ok2 is True
        can_now, _ = room.can_spin_immediately(1)
        assert can_now is False

        # Wait for dealer countdown to close bets and trigger spin
        await asyncio.wait_for(triggered.wait(), timeout=1.5)
        snap = room.begin_spin_lock()
        assert set(snap.keys()) == {1, 2}
        assert room.stage == "spinning"
    finally:
        room.close()


def test_multiplayer_roulette_solo_spin_and_all_ready():
    from services.games.roulette import RouletteRoom

    room = RouletteRoom(chat_id=-501, betting_seconds=30.0)
    try:
        room.join(1, "Illya")
        ok, _ = room.set_player_bets(
            1, [{"type": "black", "value": "black", "amount": 25}], max_balance=500
        )
        assert ok is True
        # Solo player can spin immediately without waiting 30s
        can_solo, _ = room.can_spin_immediately(1)
        assert can_solo is True

        # Add second player: toggling ready on both triggers early spin
        room.join(2, "Cipher")
        ok_r1, _, spin1 = room.toggle_ready(1)
        assert ok_r1 is True and spin1 is False
        ok_r2, _, spin2 = room.toggle_ready(2)
        assert ok_r2 is True and spin2 is True
    finally:
        room.close()


def test_blackjack_engine_rules_and_payouts():
    from services.games.blackjack import BlackjackSession, hand_value

    assert hand_value(["A♠", "K♦"]) == (21, True)
    assert hand_value(["A♠", "9♦", "5♣"]) == (15, False)

    # Natural Blackjack pays 3:2 (2.5x return)
    sess = BlackjackSession(
        user_id=1,
        chat_id=-10,
        bet=100,
        # draw() pops from the end: p1, p2, d1, d2 (pad >=15 so shoe doesn't auto-reshuffle)
        shoe=["2♣"] * 15 + ["9♥", "8♦", "K♠", "A♠"],
    )
    sess.deal_initial()
    assert sess.status == "blackjack"
    assert sess.payout == 250

    # Double down doubles bet, draws 1 card, and stands
    sess2 = BlackjackSession(
        user_id=1,
        chat_id=-10,
        bet=50,
        # p1=6, p2=5, d1=10, d2=7 (dealer stands at 17), double draw=10 -> player 21 wins!
        shoe=["2♣"] * 15 + ["10♣", "7♦", "10♠", "5♥", "6♠"],
    )
    sess2.deal_initial()
    assert sess2.status == "playing"
    sess2.double_down()
    assert sess2.bet == 100
    assert sess2.status == "win"
    assert sess2.payout == 200


def test_mines_engine_reveal_cashout_and_boom():
    from services.games.mines import MinesSession, compute_mines_multiplier

    assert compute_mines_multiplier(3, 1) > 1.0
    assert compute_mines_multiplier(3, 3) > compute_mines_multiplier(3, 1)

    sess = MinesSession.create(
        user_id=1, chat_id=-10, bet=100, mines_count=3, forced_mines={0, 1, 2}
    )
    ok1, res1 = sess.reveal(5)
    assert ok1 is True and res1 == "safe"
    ok2, res2 = sess.reveal(10)
    assert ok2 is True and res2 == "safe"
    assert sess.current_cashout_amount > 100

    ok_cash, _ = sess.cashout()
    assert ok_cash is True
    assert sess.status == "cashed_out"
    assert sess.payout == sess.current_cashout_amount

    # Hitting a mine explodes and pays 0
    sess_boom = MinesSession.create(
        user_id=1, chat_id=-10, bet=100, mines_count=3, forced_mines={0, 1, 2}
    )
    ok_b, res_b = sess_boom.reveal(1)
    assert ok_b is True and res_b == "boom"
    assert sess_boom.status == "exploded"
    assert sess_boom.payout == 0


@pytest.mark.asyncio
async def test_economy_escrow_recovers_chips_after_restart(tmp_path: Path):
    db_file = str(tmp_path / "escrow_recovery.db")
    eco1 = CasinoEconomyService(db_path=db_file, starting_credits=1000)
    try:
        taken, rem = await eco1.withdraw_for_table(
            42, 1000, "Illya", chat_id=-100, escrow_key="poker:-100:main"
        )
        assert taken == 1000
        assert rem == 0
    finally:
        # Simulate sudden container restart without stand_up / deposit
        eco1.close()

    # Reopen economy on startup -> escrowed 1000 must be automatically refunded!
    eco2 = CasinoEconomyService(db_path=db_file, starting_credits=1000)
    try:
        prof = await eco2.get_or_create_profile(42, "Illya", chat_id=-100)
        assert prof.balance == 1000
    finally:
        eco2.close()


@pytest.mark.asyncio
async def test_economy_admin_give_set_and_season_reset(tmp_path: Path):
    eco = CasinoEconomyService(db_path=str(tmp_path / "admin_eco.db"), starting_credits=1000)
    try:
        await eco.get_or_create_profile(10, "Illya", "Illya_li", chat_id=-77)
        await eco.settle_game(10, wager=600, payout=0, display_name="Illya", chat_id=-77)

        found = await eco.find_user_by_username("@illya_li")
        assert found == (10, "Illya")

        old_b, new_b = await eco.admin_update_balance(
            10, mode="give", amount=750, display_name="Illya", chat_id=-77
        )
        assert old_b == 400 and new_b == 1150

        old_b2, new_b2 = await eco.admin_update_balance(
            10, mode="set", amount=2500, display_name="Illya", chat_id=-77
        )
        assert old_b2 == 1150 and new_b2 == 2500

        count = await eco.reset_season(chat_id=-77)
        assert count == 1
        prof = await eco.get_or_create_profile(10, "Illya", chat_id=-77)
        assert prof.balance == 1000
        assert prof.net_profit == 0
        assert prof.games_played == 0
    finally:
        eco.close()


def test_crash_engine_cashout_and_explosion():
    from services.games.crash import CrashSession, elapsed_for_multiplier

    t0 = 1000.0
    sess = CrashSession.create(user_id=1, chat_id=-10, bet=100, forced_crash_point=3.50, now_ts=t0)
    # Cash out cleanly at 2.00x before 3.50x crash
    t_2x = t0 + elapsed_for_multiplier(2.00)
    ok, state = sess.try_cashout(now_ts=t_2x)
    assert ok is True and state == "cashed_out"
    assert sess.payout == 200

    # Early salvage cashout below 1.00x (at 0.75x) returns 75% of stake
    sess_early = CrashSession.create(
        user_id=1, chat_id=-10, bet=100, forced_crash_point=1.50, now_ts=t0
    )
    t_075 = t0 + elapsed_for_multiplier(0.75)
    ok_e, state_e = sess_early.try_cashout(now_ts=t_075)
    assert ok_e is True and state_e == "cashed_out"
    assert sess_early.payout == 75

    # Too late -> crashes at 3.50x with 0 payout
    sess2 = CrashSession.create(user_id=1, chat_id=-10, bet=100, forced_crash_point=2.00, now_ts=t0)
    t_late = t0 + elapsed_for_multiplier(2.50)
    ok2, state2 = sess2.try_cashout(now_ts=t_late)
    assert ok2 is True and state2 == "crashed"
    assert sess2.payout == 0


def test_plinko_engine_path_and_multipliers():
    from services.games.plinko import PLINKO_MULTIPLIERS, drop_plinko_ball

    # All-right path (12 rights -> bucket 12 -> outer jackpot 55x on high risk!)
    res = drop_plinko_ball(bet=10, risk="high", forced_path=[1] * 12)
    assert res["bucket"] == 12
    assert res["multiplier"] == PLINKO_MULTIPLIERS["high"][12]
    assert res["payout"] == 550

    # Center path (6 lefts, 6 rights -> bucket 6 -> 0.5x on low risk)
    res_mid = drop_plinko_ball(bet=100, risk="low", forced_path=[0, 1] * 6)
    assert res_mid["bucket"] == 6
    assert res_mid["multiplier"] == 0.5
    assert res_mid["payout"] == 50
