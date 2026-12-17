"""Solo Casino REST endpoints: Blackjack (21), Mines 5x5, Crash Rocket, and Plinko."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from services.games.blackjack import BlackjackSession
from services.games.crash import CrashHistory, CrashSession
from services.games.mines import MinesSession
from services.games.plinko import PLINKO_MULTIPLIERS, drop_plinko_ball


class _SoloGamesRoutesMixin:
    """HTTP endpoints for solo casino sessions backed by SQLite escrow."""

    economy: Any
    crash_history: CrashHistory
    _blackjack_sessions: dict[int, BlackjackSession]
    _mines_sessions: dict[int, MinesSession]
    _crash_sessions: dict[int, CrashSession]

    def _auth_request(self, request: web.Request) -> Any: ...
    def _resolve_chat_id(self, raw_chat_id: Any, user_id: int) -> int | None: ...

    # ------------------------------------------------------------------
    # Blackjack (21) REST Endpoints
    # ------------------------------------------------------------------
    async def _handle_blackjack_state(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        prof = await self.economy.get_or_create_profile(
            validated.user_id, validated.first_name, validated.username, chat_id=chat_id
        )
        sess = self._blackjack_sessions.get(validated.user_id)
        if sess is None or sess.is_finished:
            return web.json_response({"session": None, "balance": prof.balance})
        return web.json_response(
            {"session": sess.to_view_dict(balance=prof.balance), "balance": prof.balance}
        )

    async def _handle_blackjack_start(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        chat_id = self._resolve_chat_id(payload.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        existing = self._blackjack_sessions.get(validated.user_id)
        if existing and not existing.is_finished:
            return web.json_response(
                {"error": "Завершите текущую раздачу!", "session": existing.to_view_dict()},
                status=400,
            )

        try:
            bet = int(payload.get("bet", 0))
        except (TypeError, ValueError):
            bet = 0
        if bet <= 0 or bet > 100_000:
            return web.json_response({"error": "Некорректная сумма ставки."}, status=400)

        taken, rem = await self.economy.withdraw_for_table(
            validated.user_id,
            bet,
            validated.first_name,
            validated.username,
            chat_id=chat_id,
            escrow_key=f"bj:{validated.user_id}",
        )
        if taken < bet:
            if taken > 0:
                await self.economy.deposit_from_table(
                    validated.user_id,
                    taken,
                    taken,
                    validated.first_name,
                    validated.username,
                    chat_id=chat_id,
                    played_hand=False,
                    escrow_key=f"bj:{validated.user_id}",
                )
            return web.json_response(
                {"error": f"Недостаточно кредитов (баланс: {rem + taken} 🪙)."}, status=400
            )

        sess = BlackjackSession(user_id=validated.user_id, chat_id=chat_id, bet=bet)
        sess.deal_initial()
        new_bal = rem
        if sess.is_finished:
            new_bal = await self.economy.deposit_from_table(
                validated.user_id,
                chips_returned=sess.payout,
                session_buyin=sess.bet,
                display_name=validated.first_name,
                username=validated.username,
                chat_id=chat_id,
                played_hand=True,
                escrow_key=f"bj:{validated.user_id}",
            )
        else:
            self._blackjack_sessions[validated.user_id] = sess

        return web.json_response(sess.to_view_dict(balance=new_bal))

    async def _handle_blackjack_action(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        sess = self._blackjack_sessions.get(validated.user_id)
        if sess is None or sess.is_finished:
            return web.json_response({"error": "Нет активной раздачи."}, status=400)

        action = str(payload.get("action") or "").strip().lower()
        prof = await self.economy.get_or_create_profile(
            validated.user_id, validated.first_name, validated.username, chat_id=sess.chat_id
        )
        cur_bal = prof.balance

        if action == "hit":
            sess.hit()
        elif action == "stand":
            sess.stand()
        elif action == "double":
            if len(sess.player_cards) != 2:
                return web.json_response(
                    {"error": "Удвоение доступно только на первых 2 картах."}, status=400
                )
            extra = sess.bet
            taken, rem = await self.economy.withdraw_for_table(
                validated.user_id,
                extra,
                validated.first_name,
                validated.username,
                chat_id=sess.chat_id,
                escrow_key=f"bj:{validated.user_id}",
            )
            if taken < extra:
                if taken > 0:
                    await self.economy.deposit_from_table(
                        validated.user_id,
                        taken,
                        taken,
                        validated.first_name,
                        validated.username,
                        chat_id=sess.chat_id,
                        played_hand=False,
                        escrow_key=f"bj:{validated.user_id}",
                    )
                return web.json_response(
                    {"error": "Недостаточно кредитов для удвоения."}, status=400
                )
            cur_bal = rem
            sess.double_down()
        else:
            return web.json_response({"error": "Неизвестное действие."}, status=400)

        if sess.is_finished:
            self._blackjack_sessions.pop(validated.user_id, None)
            cur_bal = await self.economy.deposit_from_table(
                validated.user_id,
                chips_returned=sess.payout,
                session_buyin=sess.bet,
                display_name=validated.first_name,
                username=validated.username,
                chat_id=sess.chat_id,
                played_hand=True,
                escrow_key=f"bj:{validated.user_id}",
            )

        return web.json_response(sess.to_view_dict(balance=cur_bal))

    # ------------------------------------------------------------------
    # Mines (5x5 Grid) REST Endpoints
    # ------------------------------------------------------------------
    async def _handle_mines_state(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        prof = await self.economy.get_or_create_profile(
            validated.user_id, validated.first_name, validated.username, chat_id=chat_id
        )
        sess = self._mines_sessions.get(validated.user_id)
        if sess is None or sess.is_finished:
            return web.json_response({"session": None, "balance": prof.balance})
        return web.json_response(
            {"session": sess.to_view_dict(balance=prof.balance), "balance": prof.balance}
        )

    async def _handle_mines_start(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        chat_id = self._resolve_chat_id(payload.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        existing = self._mines_sessions.get(validated.user_id)
        if existing and not existing.is_finished:
            return web.json_response(
                {"error": "Завершите текущий раунд Мины!", "session": existing.to_view_dict()},
                status=400,
            )

        try:
            bet = int(payload.get("bet", 0))
            mines_count = int(payload.get("mines_count", 3))
        except (TypeError, ValueError):
            return web.json_response({"error": "Некорректные параметры."}, status=400)
        if bet <= 0 or bet > 100_000:
            return web.json_response({"error": "Некорректная сумма ставки."}, status=400)
        if not (1 <= mines_count <= 24):
            return web.json_response(
                {"error": "Количество мин должно быть от 1 до 24."}, status=400
            )

        taken, rem = await self.economy.withdraw_for_table(
            validated.user_id,
            bet,
            validated.first_name,
            validated.username,
            chat_id=chat_id,
            escrow_key=f"mines:{validated.user_id}",
        )
        if taken < bet:
            if taken > 0:
                await self.economy.deposit_from_table(
                    validated.user_id,
                    taken,
                    taken,
                    validated.first_name,
                    validated.username,
                    chat_id=chat_id,
                    played_hand=False,
                    escrow_key=f"mines:{validated.user_id}",
                )
            return web.json_response(
                {"error": f"Недостаточно кредитов (баланс: {rem + taken} 🪙)."}, status=400
            )

        sess = MinesSession.create(
            user_id=validated.user_id,
            chat_id=chat_id,
            bet=bet,
            mines_count=mines_count,
        )
        self._mines_sessions[validated.user_id] = sess
        return web.json_response(sess.to_view_dict(balance=rem))

    async def _handle_mines_reveal(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
            tile = int(payload.get("tile", -1))
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        sess = self._mines_sessions.get(validated.user_id)
        if sess is None or sess.is_finished:
            return web.json_response({"error": "Нет активного раунда."}, status=400)

        ok, msg = sess.reveal(tile)
        if not ok:
            return web.json_response({"error": msg}, status=400)

        prof = await self.economy.get_or_create_profile(
            validated.user_id, validated.first_name, validated.username, chat_id=sess.chat_id
        )
        cur_bal = prof.balance
        if sess.is_finished:
            self._mines_sessions.pop(validated.user_id, None)
            cur_bal = await self.economy.deposit_from_table(
                validated.user_id,
                chips_returned=sess.payout,
                session_buyin=sess.bet,
                display_name=validated.first_name,
                username=validated.username,
                chat_id=sess.chat_id,
                played_hand=True,
                escrow_key=f"mines:{validated.user_id}",
            )
        return web.json_response(sess.to_view_dict(balance=cur_bal))

    async def _handle_mines_cashout(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        sess = self._mines_sessions.get(validated.user_id)
        if sess is None or sess.is_finished:
            return web.json_response({"error": "Нет активного раунда."}, status=400)

        ok, msg = sess.cashout()
        if not ok:
            return web.json_response({"error": msg}, status=400)

        self._mines_sessions.pop(validated.user_id, None)
        new_bal = await self.economy.deposit_from_table(
            validated.user_id,
            chips_returned=sess.payout,
            session_buyin=sess.bet,
            display_name=validated.first_name,
            username=validated.username,
            chat_id=sess.chat_id,
            played_hand=True,
            escrow_key=f"mines:{validated.user_id}",
        )
        return web.json_response(sess.to_view_dict(balance=new_bal))

    # ------------------------------------------------------------------
    # Crash (Tavern Rocket) REST Endpoints
    # ------------------------------------------------------------------
    async def _handle_crash_history(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)
        return web.json_response({"history": self.crash_history.get(chat_id)})

    async def _handle_crash_start(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        chat_id = self._resolve_chat_id(payload.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        existing = self._crash_sessions.get(validated.user_id)
        if existing and not existing.is_finished:
            if existing.settle_crash():
                self._crash_sessions.pop(validated.user_id, None)
                self.crash_history.record(existing.chat_id, existing.crash_point)
                await self.economy.deposit_from_table(
                    validated.user_id,
                    0,
                    existing.bet,
                    validated.first_name,
                    validated.username,
                    chat_id=existing.chat_id,
                    played_hand=True,
                    escrow_key=f"crash:{validated.user_id}",
                )
            else:
                return web.json_response({"error": "Ракета уже в полёте!"}, status=400)

        try:
            bet = int(payload.get("bet", 0))
        except (TypeError, ValueError):
            bet = 0
        if bet <= 0 or bet > 100_000:
            return web.json_response({"error": "Некорректная сумма ставки."}, status=400)

        auto_raw = payload.get("auto_cashout")
        auto_val: float | None = None
        if auto_raw is not None and str(auto_raw).strip():
            try:
                auto_val = float(auto_raw)
            except (TypeError, ValueError):
                auto_val = None

        taken, rem = await self.economy.withdraw_for_table(
            validated.user_id,
            bet,
            validated.first_name,
            validated.username,
            chat_id=chat_id,
            escrow_key=f"crash:{validated.user_id}",
        )
        if taken < bet:
            if taken > 0:
                await self.economy.deposit_from_table(
                    validated.user_id,
                    taken,
                    taken,
                    validated.first_name,
                    validated.username,
                    chat_id=chat_id,
                    played_hand=False,
                    escrow_key=f"crash:{validated.user_id}",
                )
            return web.json_response(
                {"error": f"Недостаточно кредитов (баланс: {rem + taken} 🪙)."}, status=400
            )

        sess = CrashSession.create(
            user_id=validated.user_id,
            chat_id=chat_id,
            bet=bet,
            auto_cashout=auto_val,
        )
        if sess.crash_point <= 0.50:
            sess.status = "crashed"
            sess.payout = 0
            hist = self.crash_history.record(chat_id, sess.crash_point)
            new_bal = await self.economy.deposit_from_table(
                validated.user_id,
                0,
                bet,
                validated.first_name,
                validated.username,
                chat_id=chat_id,
                played_hand=True,
                escrow_key=f"crash:{validated.user_id}",
            )
            return web.json_response(sess.to_view_dict(balance=new_bal, history=hist))

        self._crash_sessions[validated.user_id] = sess
        return web.json_response(
            sess.to_view_dict(balance=rem, history=self.crash_history.get(chat_id))
        )

    async def _handle_crash_tick(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        sess = self._crash_sessions.get(validated.user_id)
        if sess is None:
            return web.json_response({"status": "idle", "finished": True})

        cur = sess.current_multiplier()
        if sess.auto_cashout is not None and cur >= sess.auto_cashout < sess.crash_point:
            sess.try_cashout(requested_multiplier=sess.auto_cashout)
        elif cur >= sess.crash_point:
            sess.settle_crash()

        if sess.is_finished:
            self._crash_sessions.pop(validated.user_id, None)
            hist = self.crash_history.record(sess.chat_id, sess.crash_point)
            new_bal = await self.economy.deposit_from_table(
                validated.user_id,
                chips_returned=sess.payout,
                session_buyin=sess.bet,
                display_name=validated.first_name,
                username=validated.username,
                chat_id=sess.chat_id,
                played_hand=True,
                escrow_key=f"crash:{validated.user_id}",
            )
            return web.json_response(sess.to_view_dict(balance=new_bal, history=hist))

        return web.json_response(
            {
                "status": "flying",
                "finished": False,
                "current_multiplier": cur,
                "potential_payout": int(round(sess.bet * cur)),
            }
        )

    async def _handle_crash_cashout(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            payload = {}

        sess = self._crash_sessions.get(validated.user_id)
        if sess is None or sess.is_finished:
            return web.json_response({"error": "Нет активного полёта."}, status=400)

        req_mult = payload.get("multiplier")
        try:
            req_val = float(req_mult) if req_mult is not None else None
        except (TypeError, ValueError):
            req_val = None

        sess.try_cashout(requested_multiplier=req_val)
        self._crash_sessions.pop(validated.user_id, None)
        hist = self.crash_history.record(sess.chat_id, sess.crash_point)
        new_bal = await self.economy.deposit_from_table(
            validated.user_id,
            chips_returned=sess.payout,
            session_buyin=sess.bet,
            display_name=validated.first_name,
            username=validated.username,
            chat_id=sess.chat_id,
            played_hand=True,
            escrow_key=f"crash:{validated.user_id}",
        )
        return web.json_response(sess.to_view_dict(balance=new_bal, history=hist))

    # ------------------------------------------------------------------
    # Plinko Pyramid REST Endpoint
    # ------------------------------------------------------------------
    async def _handle_plinko_drop(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)

        chat_id = self._resolve_chat_id(payload.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        try:
            bet = int(payload.get("bet", 0))
        except (TypeError, ValueError):
            bet = 0
        if bet <= 0 or bet > 100_000:
            return web.json_response({"error": "Некорректная сумма ставки."}, status=400)

        risk = str(payload.get("risk") or "medium").strip().lower()
        drop = drop_plinko_ball(bet=bet, risk=risk)
        ok, new_bal, msg = await self.economy.settle_game(
            user_id=validated.user_id,
            wager=drop["bet"],
            payout=drop["payout"],
            display_name=validated.first_name,
            username=validated.username,
            chat_id=chat_id,
        )
        if not ok:
            return web.json_response({"error": msg, "balance": new_bal}, status=400)

        return web.json_response(
            {
                **drop,
                "balance": new_bal,
                "multipliers": list(PLINKO_MULTIPLIERS[drop["risk"]]),
            }
        )
