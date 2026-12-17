"""
aiohttp Web & WebSocket server for Telegram Mini Apps (TWA) Tavern Casino & Games.
Serves the Casino Hub (Texas Hold'em Poker Lobby + Tables, European Roulette, Leaderboard)
and manages shared SQLite WAL credits with Daily Payday.
"""

from __future__ import annotations

import json
import logging
import secrets
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from services.games.auth import ValidatedWebUser, validate_telegram_init_data
from services.games.blackjack import BlackjackSession
from services.games.crash import CrashHistory, CrashSession
from services.games.economy import CasinoEconomyService
from services.games.manager import PokerRoomMeta, games_manager
from services.games.mines import MinesSession
from services.games.plinko import PLINKO_MULTIPLIERS, drop_plinko_ball
from services.games.poker.engine import PokerTable
from services.games.poker.evaluator import evaluate_hand
from services.games.roulette import (
    EUROPEAN_WHEEL_ORDER,
    RouletteRoom,
    RouletteTableHistory,
    number_color,
    parse_and_validate_bets,
    spin_european_wheel,
)

logger = logging.getLogger(__name__)

STATIC_WEBAPP_DIR = Path(__file__).resolve().parent.parent.parent / "webapp"
WEBAPP_ASSET_VERSION = "13"


class GamesWebServer:
    def __init__(
        self,
        bot_token: str,
        host: str = "0.0.0.0",
        port: int = 8080,
        allowed_chat_ids: set[int] | None = None,
        economy: CasinoEconomyService | None = None,
    ) -> None:
        self.bot_token = bot_token
        self.host = host
        self.port = port
        self.allowed_chat_ids = set(allowed_chat_ids) if allowed_chat_ids else None
        self.economy = economy or CasinoEconomyService()
        self.roulette_history = RouletteTableHistory(max_items=20)
        self.app = web.Application(middlewares=[self._no_cache_middleware])
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

        # room_id -> set of active WebSocket connections
        self._table_connections: dict[str, set[web.WebSocketResponse]] = {}
        # ws -> user_id
        self._ws_user_map: dict[web.WebSocketResponse, int] = {}
        # (room_id, user_id) -> cumulative wallet credits bought into the table
        self._table_buyins: dict[tuple[str, int], int] = {}
        # id(table) -> room_id lookup for broadcast_table_state
        self._table_room_ids: dict[int, str] = {}
        # Multiplayer Roulette tables: chat_id -> RouletteRoom & WS connections
        self._roulette_rooms: dict[int, RouletteRoom] = {}
        self._roulette_connections: dict[int, set[web.WebSocketResponse]] = {}
        self._roulette_ws_user_map: dict[web.WebSocketResponse, int] = {}
        # Active solo sessions keyed by user_id (survive page reloads)
        self._blackjack_sessions: dict[int, BlackjackSession] = {}
        self._mines_sessions: dict[int, MinesSession] = {}
        self._crash_sessions: dict[int, CrashSession] = {}
        self.crash_history = CrashHistory(max_items=16)

        self._setup_routes()

    @web.middleware
    async def _no_cache_middleware(self, request: web.Request, handler: Any) -> web.StreamResponse:
        resp = await handler(request)
        if request.path.startswith("/poker") or request.path == "/":
            resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Expires"] = "0"
            resp.headers.pop("ETag", None)
            resp.headers.pop("Last-Modified", None)
        return resp

    def _setup_routes(self) -> None:
        self.app.router.add_get("/", self._handle_root_redirect)
        self.app.router.add_get("/poker", self._handle_root_redirect)
        self.app.router.add_get("/poker/", self._handle_root_redirect)
        self.app.router.add_get("/poker/index.html", self._handle_poker_index)
        self.app.router.add_get("/api/health", self._handle_health)
        self.app.router.add_get("/api/tables", self._handle_list_tables)
        self.app.router.add_get("/api/casino/profile", self._handle_casino_profile)
        self.app.router.add_get("/api/casino/leaderboard", self._handle_casino_leaderboard)
        self.app.router.add_get("/api/poker/rooms", self._handle_list_poker_rooms)
        self.app.router.add_post("/api/poker/rooms", self._handle_create_poker_room)
        self.app.router.add_get("/api/roulette/history", self._handle_roulette_history)
        self.app.router.add_post("/api/roulette/spin", self._handle_roulette_spin)
        self.app.router.add_get("/api/blackjack/state", self._handle_blackjack_state)
        self.app.router.add_post("/api/blackjack/start", self._handle_blackjack_start)
        self.app.router.add_post("/api/blackjack/action", self._handle_blackjack_action)
        self.app.router.add_get("/api/mines/state", self._handle_mines_state)
        self.app.router.add_post("/api/mines/start", self._handle_mines_start)
        self.app.router.add_post("/api/mines/reveal", self._handle_mines_reveal)
        self.app.router.add_post("/api/mines/cashout", self._handle_mines_cashout)
        self.app.router.add_get("/api/crash/history", self._handle_crash_history)
        self.app.router.add_post("/api/crash/start", self._handle_crash_start)
        self.app.router.add_post("/api/crash/tick", self._handle_crash_tick)
        self.app.router.add_post("/api/crash/cashout", self._handle_crash_cashout)
        self.app.router.add_post("/api/plinko/drop", self._handle_plinko_drop)
        self.app.router.add_get("/ws/poker", self._handle_poker_ws)
        self.app.router.add_get("/ws/roulette", self._handle_roulette_ws)

        # Serve static WebApp files without directory listing
        poker_webapp_dir = STATIC_WEBAPP_DIR / "poker"
        poker_webapp_dir.mkdir(parents=True, exist_ok=True)
        self.app.router.add_static("/poker", poker_webapp_dir, show_index=False)

    def _auth_request(self, request: web.Request) -> ValidatedWebUser | None:
        init_data_raw = request.query.get("init_data") or request.headers.get(
            "X-Telegram-Init-Data", ""
        )
        return validate_telegram_init_data(init_data_raw, self.bot_token)

    def _resolve_chat_id(self, raw_chat_id: Any, user_id: int) -> int | None:
        if raw_chat_id is not None and str(raw_chat_id).strip():
            try:
                cid = int(str(raw_chat_id).strip())
            except ValueError:
                return None
            if self.allowed_chat_ids is not None and cid not in self.allowed_chat_ids:
                return None
            return cid
        group_ids = sorted(cid for cid in (self.allowed_chat_ids or set()) if cid < 0)
        return group_ids[0] if group_ids else user_id

    async def _handle_root_redirect(self, request: web.Request) -> web.StreamResponse:
        qs = (
            f"?v={WEBAPP_ASSET_VERSION}&{request.query_string}"
            if request.query_string
            else f"?v={WEBAPP_ASSET_VERSION}"
        )
        return web.HTTPFound(location=f"/poker/index.html{qs}")

    async def _handle_poker_index(self, request: web.Request) -> web.StreamResponse:
        if request.query.get("v") != WEBAPP_ASSET_VERSION:
            qs = (
                f"?v={WEBAPP_ASSET_VERSION}&{request.query_string}"
                if request.query_string
                else f"?v={WEBAPP_ASSET_VERSION}"
            )
            return web.HTTPFound(location=f"/poker/index.html{qs}")
        return web.FileResponse(STATIC_WEBAPP_DIR / "poker" / "index.html")

    async def _handle_health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "tavern-games-server"})

    async def _handle_list_tables(self, request: web.Request) -> web.Response:
        """Return allowed chat contexts for an authenticated Telegram WebApp user."""
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        group_ids = sorted(cid for cid in (self.allowed_chat_ids or set()) if cid < 0)
        if not group_ids:
            group_ids = [validated.user_id]

        tables = []
        for idx, cid in enumerate(group_ids, 1):
            rooms = games_manager.list_poker_rooms(cid)
            seated = sum(sum(1 for s in r.table.seats if s is not None) for r in rooms)
            label = f"Чат #{idx}" if cid < 0 else "Приватный зал"
            tables.append({"chat_id": cid, "label": label, "seated": seated, "rooms": len(rooms)})

        return web.json_response(
            {
                "user_id": validated.user_id,
                "default_chat_id": group_ids[0],
                "tables": tables,
            }
        )

    async def _handle_casino_profile(self, request: web.Request) -> web.Response:
        """Fetch/initialize user's shared credit wallet and apply Daily Payday if eligible."""
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        profile = await self.economy.get_or_create_profile(
            user_id=validated.user_id,
            display_name=validated.first_name,
            username=validated.username,
            chat_id=chat_id,
        )
        rooms = games_manager.list_poker_rooms(chat_id)
        active_poker_players = sum(sum(1 for s in r.table.seats if s is not None) for r in rooms)
        rl_room = self._roulette_rooms.get(chat_id)

        return web.json_response(
            {
                "profile": profile.to_dict(),
                "chat_id": chat_id,
                "poker_rooms_count": len(rooms),
                "poker_players_count": active_poker_players,
                "roulette_players_count": len(rl_room.players) if rl_room else 0,
                "wheel_order": list(EUROPEAN_WHEEL_ORDER),
            }
        )

    async def _handle_casino_leaderboard(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        entries = await self.economy.get_leaderboard(chat_id=chat_id, limit=25)
        return web.json_response(
            {
                "chat_id": chat_id,
                "leaderboard": [e.to_dict() for e in entries],
            }
        )

    async def _handle_list_poker_rooms(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        rooms = games_manager.list_poker_rooms(chat_id)
        return web.json_response(
            {
                "chat_id": chat_id,
                "rooms": [r.to_summary_dict() for r in rooms],
            }
        )

    async def _handle_create_poker_room(self, request: web.Request) -> web.Response:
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

        name = str(payload.get("name") or "").strip()
        try:
            sb = int(payload.get("small_blind", 10))
            bb = int(payload.get("big_blind", sb * 2))
        except (TypeError, ValueError):
            sb, bb = 10, 20

        room, msg = games_manager.create_poker_room(
            chat_id=chat_id,
            name=name,
            creator_name=validated.first_name,
            small_blind=sb,
            big_blind=bb,
        )
        if room is None:
            return web.json_response({"error": msg}, status=400)

        self._table_room_ids[id(room.table)] = room.room_id
        return web.json_response({"room": room.to_summary_dict()}, status=201)

    async def _handle_roulette_history(self, request: web.Request) -> web.Response:
        validated = self._auth_request(request)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        chat_id = self._resolve_chat_id(request.query.get("chat_id"), validated.user_id)
        if chat_id is None:
            return web.json_response({"error": "Forbidden chat"}, status=403)

        return web.json_response({"history": self.roulette_history.get(chat_id)})

    async def _handle_roulette_spin(self, request: web.Request) -> web.Response:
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

        raw_bets = payload.get("bets")
        bets, err = parse_and_validate_bets(raw_bets)
        if err:
            return web.json_response({"error": err}, status=400)

        spin = spin_european_wheel(bets)
        ok, new_balance, settle_msg = await self.economy.settle_game(
            user_id=validated.user_id,
            wager=spin["total_bet"],
            payout=spin["total_payout"],
            display_name=validated.first_name,
            username=validated.username,
            chat_id=chat_id,
        )
        if not ok:
            return web.json_response({"error": settle_msg, "balance": new_balance}, status=400)

        history = self.roulette_history.record(chat_id, spin["winning_number"])
        return web.json_response(
            {
                **spin,
                "balance": new_balance,
                "history": history,
            }
        )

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

        # Clean up any stale finished/crashed session for this user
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
        # Instant 1.00x crash edge case
        if sess.crash_point <= 1.00:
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

        # Clean up any stale finished/crashed session for this user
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
        # Instant 1.00x crash edge case
        if sess.crash_point <= 1.00:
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

    @staticmethod
    def _serialize_state(
        table: PokerTable,
        viewer_user_id: int | None,
        *,
        room_meta: PokerRoomMeta | None = None,
        wallet_balance: int | None = None,
    ) -> dict[str, Any]:
        state = table.to_view_dict(viewer_user_id=viewer_user_id)
        state["small_blind"] = table.config.small_blind
        state["big_blind"] = table.config.big_blind
        state["turn_timeout_seconds"] = table.config.turn_timeout_seconds
        if room_meta is not None:
            state["room_id"] = room_meta.room_id
            state["room_name"] = room_meta.name
            state["is_main_room"] = room_meta.is_main
        if wallet_balance is not None:
            state["wallet_balance"] = wallet_balance
        hand_rank_ru = ""
        hand_rank_en = ""
        if viewer_user_id is not None:
            player = table.get_player(viewer_user_id)
            if player and player.hole_cards and table.community_cards:
                try:
                    ev = evaluate_hand(player.hole_cards + table.community_cards)
                    hand_rank_ru = ev.rank.label_ru
                    hand_rank_en = ev.rank.label_en
                except Exception:
                    hand_rank_ru = ""
                    hand_rank_en = ""
        state["viewer_hand_rank"] = hand_rank_ru
        state["viewer_hand_rank_ru"] = hand_rank_ru
        state["viewer_hand_rank_en"] = hand_rank_en
        return state

    async def refund_and_reset_table(self, chat_id: int) -> tuple[PokerTable, int]:
        """Refund all seated players' chips to their shared wallets and reset the main table."""
        room_id = games_manager.main_room_id(chat_id)
        table = games_manager.get_or_create_poker_table(chat_id)
        for p in list(table.get_occupied_seats()):
            buyin = self._table_buyins.pop((room_id, p.user_id), p.chips)
            await self.economy.deposit_from_table(
                user_id=p.user_id,
                chips_returned=p.chips,
                session_buyin=buyin,
                display_name=p.display_name,
                username=p.username,
                chat_id=chat_id,
                played_hand=(p.chips != buyin),
                escrow_key=f"poker:{room_id}",
            )
        return games_manager.reset_poker_table(chat_id)

    async def _sit_with_wallet(
        self,
        room_id: str,
        chat_id: int,
        user_id: int,
        display_name: str,
        username: str | None,
        table: PokerTable,
        preferred_seat: int | None = None,
    ) -> tuple[bool, str]:
        if table.get_player(user_id) is not None:
            return False, "Вы уже сидите за этим столом!"

        escrow_key = f"poker:{room_id}"
        withdrawn, _remaining = await self.economy.withdraw_for_table(
            user_id=user_id,
            max_amount=table.config.starting_chips,
            display_name=display_name,
            username=username,
            chat_id=chat_id,
            escrow_key=escrow_key,
        )
        if withdrawn < table.config.big_blind:
            if withdrawn > 0:
                await self.economy.deposit_from_table(
                    user_id=user_id,
                    chips_returned=withdrawn,
                    session_buyin=withdrawn,
                    display_name=display_name,
                    username=username,
                    chat_id=chat_id,
                    played_hand=False,
                    escrow_key=escrow_key,
                )
            return (
                False,
                f"Недостаточно кредитов для входа (нужно ≥ {table.config.big_blind} 🪙). "
                "Дождитесь ежедневного пейдея!",
            )

        ok, msg = table.sit_down(
            user_id=user_id,
            display_name=display_name,
            username=username,
            preferred_seat=preferred_seat,
            initial_chips=withdrawn,
        )
        if not ok:
            await self.economy.deposit_from_table(
                user_id=user_id,
                chips_returned=withdrawn,
                session_buyin=withdrawn,
                display_name=display_name,
                username=username,
                chat_id=chat_id,
                played_hand=False,
                escrow_key=escrow_key,
            )
            return False, msg

        self._table_buyins[(room_id, user_id)] = (
            self._table_buyins.get((room_id, user_id), 0) + withdrawn
        )
        return True, msg

    async def _handle_poker_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)

        chat_id_raw = request.query.get("chat_id")
        room_id_raw = (request.query.get("room_id") or "").strip() or None
        validated_user = self._auth_request(request)

        try:
            chat_id = int(chat_id_raw or 0)
        except ValueError:
            await ws.send_json({"type": "error", "message": "Неверный chat_id"})
            await ws.close()
            return ws

        if self.allowed_chat_ids is not None and chat_id not in self.allowed_chat_ids:
            logger.warning("Unauthorized poker WS chat_id=%s rejected", chat_id)
            await ws.send_json({"type": "error", "message": "Доступ к этому чату запрещён"})
            await ws.close()
            return ws

        if not validated_user:
            await ws.send_json({"type": "error", "message": "Ошибка авторизации Telegram WebApp"})
            await ws.close()
            return ws

        user_id = validated_user.user_id
        display_name = validated_user.first_name
        username = validated_user.username

        room_meta = games_manager.get_or_create_room_for_chat(chat_id, room_id_raw)
        room_id = room_meta.room_id
        table = room_meta.table
        self._table_room_ids[id(table)] = room_id

        # Register connection
        if room_id not in self._table_connections:
            self._table_connections[room_id] = set()
        self._table_connections[room_id].add(ws)
        self._ws_user_map[ws] = user_id

        table._on_state_change = self._broadcast_table_state

        # Ensure wallet + daily payday before auto-sitting
        profile = await self.economy.get_or_create_profile(
            user_id=user_id,
            display_name=display_name,
            username=username,
            chat_id=chat_id,
        )

        # Auto-sit player at the first available seat when entering the room
        auto_sat = False
        sit_err: str | None = None
        if table.get_player(user_id) is None:
            auto_sat, sit_msg = await self._sit_with_wallet(
                room_id, chat_id, user_id, display_name, username, table
            )
            if not auto_sat and sit_msg:
                sit_err = sit_msg

        if auto_sat:
            await self._broadcast_table_state(table)
        else:
            await ws.send_json(
                {
                    "type": "state",
                    "data": self._serialize_state(
                        table,
                        viewer_user_id=user_id,
                        room_meta=room_meta,
                        wallet_balance=profile.balance,
                    ),
                }
            )
            if sit_err:
                await ws.send_json({"type": "notify", "success": False, "message": sit_err})

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        await self._process_ws_command(
                            room_id, chat_id, user_id, display_name, username, table, data, ws
                        )
                    except json.JSONDecodeError:
                        await ws.send_json({"type": "error", "message": "Невалідний JSON"})
                elif msg.type == WSMsgType.ERROR:
                    logger.debug("WS error: %s", ws.exception())
        finally:
            if room_id in self._table_connections:
                self._table_connections[room_id].discard(ws)
                if not self._table_connections[room_id]:
                    del self._table_connections[room_id]
            self._ws_user_map.pop(ws, None)

            # If player leaves/refreshes while table is idle (no hand in progress),
            # automatically stand up and return their stack to the shared wallet!
            still_connected = any(
                self._ws_user_map.get(c) == user_id
                for c in self._table_connections.get(room_id, set())
            )
            if not still_connected and table.stage.value in ("waiting", "ended"):
                p = table.get_player(user_id)
                if p is not None:
                    chips_before = p.chips
                    ok_stand, _ = table.stand_up(user_id=user_id)
                    if ok_stand:
                        buyin = self._table_buyins.pop((room_id, user_id), chips_before)
                        await self.economy.deposit_from_table(
                            user_id=user_id,
                            chips_returned=chips_before,
                            session_buyin=buyin,
                            display_name=display_name,
                            username=username,
                            chat_id=chat_id,
                            played_hand=(chips_before != buyin),
                            escrow_key=f"poker:{room_id}",
                        )
                        await self._broadcast_table_state(table)

        return ws

    async def _process_ws_command(
        self,
        room_id: str,
        chat_id: int,
        user_id: int,
        display_name: str,
        username: str | None,
        table: PokerTable,
        data: dict[str, Any],
        ws: web.WebSocketResponse,
    ) -> None:
        action = data.get("action")

        if action == "sit":
            seat = data.get("seat")
            ok, msg = await self._sit_with_wallet(
                room_id, chat_id, user_id, display_name, username, table, preferred_seat=seat
            )
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

        elif action == "stand":
            player = table.get_player(user_id)
            chips_before = player.chips if player else 0
            ok, msg = table.stand_up(user_id=user_id)
            if ok:
                buyin = self._table_buyins.pop((room_id, user_id), chips_before)
                await self.economy.deposit_from_table(
                    user_id=user_id,
                    chips_returned=chips_before,
                    session_buyin=buyin,
                    display_name=display_name,
                    username=username,
                    chat_id=chat_id,
                    played_hand=(chips_before != buyin),
                    escrow_key=f"poker:{room_id}",
                )
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

        elif action == "toggle_ready":
            ok, msg, _ = table.toggle_ready(user_id=user_id)
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

        elif action == "start_hand":
            ok, msg = table.start_hand()
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

        elif action == "bet_action":
            move_str = data.get("move", "")
            amount = data.get("amount")
            ok, msg = table.player_move(user_id, move_str, raise_amount=amount)
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

        elif action == "rebuy":
            player = table.get_player(user_id)
            if not player or player.chips > 0:
                ok, msg = table.rebuy(user_id=user_id)
            else:
                withdrawn, _rem = await self.economy.withdraw_for_table(
                    user_id=user_id,
                    max_amount=table.config.starting_chips,
                    display_name=display_name,
                    username=username,
                    chat_id=chat_id,
                    escrow_key=f"poker:{room_id}",
                )
                ok, msg = table.rebuy(user_id=user_id, amount=withdrawn)
                if ok:
                    self._table_buyins[(room_id, user_id)] = (
                        self._table_buyins.get((room_id, user_id), 0) + withdrawn
                    )
                elif withdrawn > 0:
                    await self.economy.deposit_from_table(
                        user_id=user_id,
                        chips_returned=withdrawn,
                        session_buyin=withdrawn,
                        display_name=display_name,
                        username=username,
                        chat_id=chat_id,
                        played_hand=False,
                        escrow_key=f"poker:{room_id}",
                    )
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

    async def broadcast_table_state(self, table: PokerTable) -> None:
        """Public helper to broadcast state updates to all active WebApp clients."""
        await self._broadcast_table_state(table)

    async def _broadcast_table_state(self, table: PokerTable) -> None:
        """Broadcast state updates to all active WebApp clients with their individual hole cards."""
        room_id = self._table_room_ids.get(id(table)) or games_manager.main_room_id(table.chat_id)
        room_meta = games_manager.get_poker_room(room_id)
        connections = self._table_connections.get(room_id, set())
        if not connections:
            return

        dead_connections = set()
        for ws in list(connections):
            if ws.closed:
                dead_connections.add(ws)
                continue
            viewer_uid = self._ws_user_map.get(ws)
            wallet_bal: int | None = None
            if viewer_uid is not None:
                try:
                    prof = await self.economy.get_or_create_profile(
                        user_id=viewer_uid,
                        display_name="",
                        chat_id=table.chat_id,
                    )
                    wallet_bal = prof.balance
                except Exception:
                    wallet_bal = None
            state_dict = self._serialize_state(
                table,
                viewer_user_id=viewer_uid,
                room_meta=room_meta,
                wallet_balance=wallet_bal,
            )
            try:
                await ws.send_json({"type": "state", "data": state_dict})
            except Exception as e:
                logger.debug("Failed sending WS update: %s", e)
                dead_connections.add(ws)

        for dead_ws in dead_connections:
            connections.discard(dead_ws)
            self._ws_user_map.pop(dead_ws, None)

    def _get_or_create_roulette_room(self, chat_id: int) -> RouletteRoom:
        room = self._roulette_rooms.get(chat_id)
        if room is None:
            room = RouletteRoom(
                chat_id=chat_id,
                on_state_change=self._broadcast_roulette_state,
                on_spin_trigger=self._execute_roulette_room_spin,
            )
            self._roulette_rooms[chat_id] = room
        return room

    async def _handle_roulette_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)

        chat_id_raw = request.query.get("chat_id")
        validated_user = self._auth_request(request)

        try:
            chat_id = int(chat_id_raw or 0)
        except ValueError:
            await ws.send_json({"type": "error", "message": "Неверный chat_id"})
            await ws.close()
            return ws

        if self.allowed_chat_ids is not None and chat_id not in self.allowed_chat_ids:
            await ws.send_json({"type": "error", "message": "Доступ к этому чату запрещён"})
            await ws.close()
            return ws

        if not validated_user:
            await ws.send_json({"type": "error", "message": "Ошибка авторизации Telegram WebApp"})
            await ws.close()
            return ws

        user_id = validated_user.user_id
        display_name = validated_user.first_name
        username = validated_user.username

        room = self._get_or_create_roulette_room(chat_id)
        room.join(user_id=user_id, display_name=display_name, username=username)

        if chat_id not in self._roulette_connections:
            self._roulette_connections[chat_id] = set()
        self._roulette_connections[chat_id].add(ws)
        self._roulette_ws_user_map[ws] = user_id

        await self.economy.get_or_create_profile(
            user_id=user_id,
            display_name=display_name,
            username=username,
            chat_id=chat_id,
        )
        await self._broadcast_roulette_state(room)

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        await self._process_roulette_ws_command(
                            room, user_id, display_name, username, data, ws
                        )
                    except json.JSONDecodeError:
                        await ws.send_json({"type": "error", "message": "Невалидный JSON"})
                elif msg.type == WSMsgType.ERROR:
                    logger.debug("Roulette WS error: %s", ws.exception())
        finally:
            if chat_id in self._roulette_connections:
                self._roulette_connections[chat_id].discard(ws)
                if not self._roulette_connections[chat_id]:
                    del self._roulette_connections[chat_id]
            self._roulette_ws_user_map.pop(ws, None)

            # Remove player from seat only if they have no other open WS tab for this chat
            still_connected = any(
                self._roulette_ws_user_map.get(c) == user_id
                for c in self._roulette_connections.get(chat_id, set())
            )
            if not still_connected and room.stage != "spinning":
                room.leave(user_id)
                await self._broadcast_roulette_state(room)

        return ws

    async def _process_roulette_ws_command(
        self,
        room: RouletteRoom,
        user_id: int,
        display_name: str,
        username: str | None,
        data: dict[str, Any],
        ws: web.WebSocketResponse,
    ) -> None:
        action = data.get("action")

        if action == "set_bets":
            raw_bets = data.get("bets")
            if not isinstance(raw_bets, list):
                raw_bets = []
            prof = await self.economy.get_or_create_profile(
                user_id=user_id,
                display_name=display_name,
                username=username,
                chat_id=room.chat_id,
            )
            ok, msg = room.set_player_bets(user_id, raw_bets, max_balance=prof.balance)
            if not ok:
                await ws.send_json({"type": "notify", "success": False, "message": msg})
            await self._broadcast_roulette_state(room)

        elif action == "toggle_ready":
            ok, msg, should_spin = room.toggle_ready(user_id)
            if not ok:
                await ws.send_json({"type": "notify", "success": False, "message": msg})
                return
            if should_spin:
                await self._execute_roulette_room_spin(room)
            else:
                await self._broadcast_roulette_state(room)

        elif action == "spin_now":
            ok, msg = room.can_spin_immediately(user_id)
            if ok:
                await self._execute_roulette_room_spin(room)
            else:
                await ws.send_json({"type": "notify", "success": False, "message": msg})
                await self._broadcast_roulette_state(room)

    async def _execute_roulette_room_spin(self, room: RouletteRoom) -> None:
        if room.stage == "spinning":
            return
        snapshot = room.begin_spin_lock()
        if not snapshot:
            room._finish_spin_reset()
            await self._broadcast_roulette_state(room)
            return

        winning_number = secrets.randbelow(37)
        color = number_color(winning_number)
        wheel_index = EUROPEAN_WHEEL_ORDER.index(winning_number)

        player_outcomes: dict[int, dict[str, Any]] = {}
        table_results: list[dict[str, Any]] = []

        for uid, bets in snapshot.items():
            seat = room.players.get(uid)
            dname = seat.display_name if seat else f"Player {uid}"
            uname = seat.username if seat else None
            res = spin_european_wheel(bets, forced_number=winning_number)
            ok, new_bal, _msg = await self.economy.settle_game(
                user_id=uid,
                wager=res["total_bet"],
                payout=res["total_payout"],
                display_name=dname,
                username=uname,
                chat_id=room.chat_id,
            )
            if ok:
                outcome = {
                    "user_id": uid,
                    "display_name": dname,
                    "total_bet": res["total_bet"],
                    "total_payout": res["total_payout"],
                    "net_delta": res["net_delta"],
                    "balance": new_bal,
                }
                player_outcomes[uid] = outcome
                table_results.append(outcome)

        history = self.roulette_history.record(room.chat_id, winning_number)
        conns = self._roulette_connections.get(room.chat_id, set())
        dead = set()
        for ws in list(conns):
            if ws.closed:
                dead.add(ws)
                continue
            uid = self._roulette_ws_user_map.get(ws)
            mine = player_outcomes.get(uid) if uid is not None else None
            my_bal = mine["balance"] if mine else None
            if my_bal is None and uid is not None:
                try:
                    prof = await self.economy.get_or_create_profile(
                        user_id=uid, display_name="", chat_id=room.chat_id
                    )
                    my_bal = prof.balance
                except Exception:
                    my_bal = None
            payload = {
                "type": "spin",
                "data": {
                    "winning_number": winning_number,
                    "color": color,
                    "wheel_index": wheel_index,
                    "history": history,
                    "table_results": table_results,
                    "my_bet": mine["total_bet"] if mine else 0,
                    "my_payout": mine["total_payout"] if mine else 0,
                    "my_net_delta": mine["net_delta"] if mine else 0,
                    "balance": my_bal,
                },
            }
            try:
                await ws.send_json(payload)
            except Exception:
                dead.add(ws)

        for dws in dead:
            conns.discard(dws)
            self._roulette_ws_user_map.pop(dws, None)

        room.schedule_post_spin_reset()

    async def _broadcast_roulette_state(self, room: RouletteRoom) -> None:
        conns = self._roulette_connections.get(room.chat_id, set())
        if not conns:
            return
        history = self.roulette_history.get(room.chat_id)
        dead = set()
        for ws in list(conns):
            if ws.closed:
                dead.add(ws)
                continue
            uid = self._roulette_ws_user_map.get(ws)
            wallet_bal: int | None = None
            if uid is not None:
                try:
                    prof = await self.economy.get_or_create_profile(
                        user_id=uid, display_name="", chat_id=room.chat_id
                    )
                    wallet_bal = prof.balance
                except Exception:
                    wallet_bal = None
            state_dict = room.to_state_dict(
                history=history,
                viewer_user_id=uid,
                wallet_balance=wallet_bal,
            )
            try:
                await ws.send_json({"type": "state", "data": state_dict})
            except Exception:
                dead.add(ws)
        for dws in dead:
            conns.discard(dws)
            self._roulette_ws_user_map.pop(dws, None)

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        logger.info("Tavern Games WebApp Server running on http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        # Refund all in-memory Poker stacks, Blackjack bets, and Mines bets before shutdown/deploy
        for room_id, room_meta in list(games_manager._rooms.items()):
            for p in list(room_meta.table.get_occupied_seats()):
                buyin = self._table_buyins.pop((room_id, p.user_id), p.chips)
                try:
                    await self.economy.deposit_from_table(
                        user_id=p.user_id,
                        chips_returned=p.chips,
                        session_buyin=buyin,
                        display_name=p.display_name,
                        username=p.username,
                        chat_id=room_meta.chat_id,
                        played_hand=(p.chips != buyin),
                        escrow_key=f"poker:{room_id}",
                    )
                except Exception:
                    pass
            room_meta.table.reset_table()

        for uid, bj in list(self._blackjack_sessions.items()):
            if not bj.is_finished:
                try:
                    await self.economy.deposit_from_table(
                        uid,
                        bj.bet,
                        bj.bet,
                        display_name="",
                        chat_id=bj.chat_id,
                        played_hand=False,
                        escrow_key=f"bj:{uid}",
                    )
                except Exception:
                    pass
        self._blackjack_sessions.clear()

        for uid, ms in list(self._mines_sessions.items()):
            if not ms.is_finished:
                try:
                    await self.economy.deposit_from_table(
                        uid,
                        ms.bet,
                        ms.bet,
                        display_name="",
                        chat_id=ms.chat_id,
                        played_hand=False,
                        escrow_key=f"mines:{uid}",
                    )
                except Exception:
                    pass
        self._mines_sessions.clear()

        for uid, cr in list(self._crash_sessions.items()):
            if not cr.is_finished:
                try:
                    await self.economy.deposit_from_table(
                        uid,
                        cr.bet,
                        cr.bet,
                        display_name="",
                        chat_id=cr.chat_id,
                        played_hand=False,
                        escrow_key=f"crash:{uid}",
                    )
                except Exception:
                    pass
        self._crash_sessions.clear()

        for conns in list(self._table_connections.values()):
            for ws in list(conns):
                await ws.close()
        self._table_connections.clear()
        self._ws_user_map.clear()
        for conns in list(self._roulette_connections.values()):
            for ws in list(conns):
                await ws.close()
        self._roulette_connections.clear()
        self._roulette_ws_user_map.clear()
        for room in self._roulette_rooms.values():
            room.close()
        self._roulette_rooms.clear()
        if self._runner:
            await self._runner.cleanup()
        self.economy.close()
        logger.info("Tavern Games WebApp Server stopped.")
