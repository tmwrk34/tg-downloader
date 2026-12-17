"""
aiohttp Web & WebSocket server for Telegram Mini Apps (TWA) Tavern Casino & Games.
Serves the Casino Hub (Texas Hold'em Poker, European Roulette, Blackjack, Mines, Crash, Plinko)
and manages shared SQLite WAL credits with Daily Payday.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from services.games.auth import ValidatedWebUser, validate_telegram_init_data
from services.games.blackjack import BlackjackSession
from services.games.crash import CrashHistory, CrashSession
from services.games.economy import CasinoEconomyService
from services.games.manager import games_manager
from services.games.mines import MinesSession
from services.games.roulette import RouletteRoom, RouletteTableHistory
from services.games.routes import (
    _HubRoutesMixin,
    _PokerRoutesMixin,
    _RouletteRoutesMixin,
    _SoloGamesRoutesMixin,
)

logger = logging.getLogger(__name__)

STATIC_WEBAPP_DIR = Path(__file__).resolve().parent.parent.parent / "webapp"
WEBAPP_ASSET_VERSION = "14"


class GamesWebServer(
    _HubRoutesMixin,
    _PokerRoutesMixin,
    _RouletteRoutesMixin,
    _SoloGamesRoutesMixin,
):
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
        self.crash_history = CrashHistory(max_items=16)
        self._static_webapp_dir = STATIC_WEBAPP_DIR
        self._asset_version = WEBAPP_ASSET_VERSION
        self.app = web.Application(middlewares=[self._no_cache_middleware])
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

        # Poker rooms: room_id -> active WS connections, ws -> user_id, buy-in ledger
        self._table_connections: dict[str, set[web.WebSocketResponse]] = {}
        self._ws_user_map: dict[web.WebSocketResponse, int] = {}
        self._table_buyins: dict[tuple[str, int], int] = {}
        self._table_room_ids: dict[int, str] = {}
        # Multiplayer Roulette tables: chat_id -> RouletteRoom & WS connections
        self._roulette_rooms: dict[int, RouletteRoom] = {}
        self._roulette_connections: dict[int, set[web.WebSocketResponse]] = {}
        self._roulette_ws_user_map: dict[web.WebSocketResponse, int] = {}
        # Active solo sessions keyed by user_id (survive page reloads)
        self._blackjack_sessions: dict[int, BlackjackSession] = {}
        self._mines_sessions: dict[int, MinesSession] = {}
        self._crash_sessions: dict[int, CrashSession] = {}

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

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        logger.info("Tavern Games WebApp Server running on http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        # Refund all in-memory Poker stacks, Blackjack, Mines, and Crash bets before shutdown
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

        for prefix, store in (
            ("bj", self._blackjack_sessions),
            ("mines", self._mines_sessions),
            ("crash", self._crash_sessions),
        ):
            for uid, sess in list(store.items()):
                if not sess.is_finished:
                    try:
                        await self.economy.deposit_from_table(
                            uid,
                            sess.bet,
                            sess.bet,
                            display_name="",
                            chat_id=sess.chat_id,
                            played_hand=False,
                            escrow_key=f"{prefix}:{uid}",
                        )
                    except Exception:
                        pass
            store.clear()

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
