"""
aiohttp Web & WebSocket server for Telegram Mini Apps (TWA) Tavern Games.
Serves static WebApp files and streams real-time poker game state updates over WebSockets.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from services.games.auth import validate_telegram_init_data
from services.games.manager import games_manager
from services.games.poker.engine import PokerTable
from services.games.poker.evaluator import evaluate_hand

logger = logging.getLogger(__name__)

STATIC_WEBAPP_DIR = Path(__file__).resolve().parent.parent.parent / "webapp"


class GamesWebServer:
    def __init__(
        self,
        bot_token: str,
        host: str = "0.0.0.0",
        port: int = 8080,
        allowed_chat_ids: set[int] | None = None,
    ) -> None:
        self.bot_token = bot_token
        self.host = host
        self.port = port
        self.allowed_chat_ids = set(allowed_chat_ids) if allowed_chat_ids else None
        self.app = web.Application(middlewares=[self._no_cache_middleware])
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

        # chat_id -> set of active WebSocket connections
        self._table_connections: dict[int, set[web.WebSocketResponse]] = {}
        # ws -> user_id
        self._ws_user_map: dict[web.WebSocketResponse, int] = {}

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
        self.app.router.add_get("/ws/poker", self._handle_poker_ws)

        # Serve static WebApp files without directory listing
        poker_webapp_dir = STATIC_WEBAPP_DIR / "poker"
        poker_webapp_dir.mkdir(parents=True, exist_ok=True)
        self.app.router.add_static("/poker", poker_webapp_dir, show_index=False)

    async def _handle_root_redirect(self, request: web.Request) -> web.StreamResponse:
        qs = f"?v=6&{request.query_string}" if request.query_string else "?v=6"
        return web.HTTPFound(location=f"/poker/index.html{qs}")

    async def _handle_poker_index(self, request: web.Request) -> web.StreamResponse:
        if request.query.get("v") != "6":
            qs = f"?v=6&{request.query_string}" if request.query_string else "?v=6"
            return web.HTTPFound(location=f"/poker/index.html{qs}")
        return web.FileResponse(STATIC_WEBAPP_DIR / "poker" / "index.html")

    async def _handle_health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "tavern-games-server"})

    async def _handle_list_tables(self, request: web.Request) -> web.Response:
        """Return allowed poker tables for an authenticated Telegram WebApp user."""
        init_data_raw = request.query.get("init_data") or request.headers.get(
            "X-Telegram-Init-Data", ""
        )
        validated = validate_telegram_init_data(init_data_raw, self.bot_token)
        if not validated:
            return web.json_response({"error": "Unauthorized"}, status=401)

        # Prefer negative (group) chats from whitelist, then user's personal chat
        group_ids = sorted(cid for cid in (self.allowed_chat_ids or set()) if cid < 0)
        if not group_ids:
            group_ids = [validated.user_id]

        tables = []
        for idx, cid in enumerate(group_ids, 1):
            table = games_manager.poker_tables.get(cid)
            seated = sum(1 for s in table.seats if s is not None) if table else 0
            label = f"Стол #{idx}" if cid < 0 else "Приватный стол"
            tables.append({"chat_id": cid, "label": label, "seated": seated})

        return web.json_response(
            {
                "user_id": validated.user_id,
                "default_chat_id": group_ids[0],
                "tables": tables,
            }
        )

    @staticmethod
    def _serialize_state(table: PokerTable, viewer_user_id: int | None) -> dict[str, Any]:
        state = table.to_view_dict(viewer_user_id=viewer_user_id)
        state["small_blind"] = table.config.small_blind
        state["big_blind"] = table.config.big_blind
        state["turn_timeout_seconds"] = table.config.turn_timeout_seconds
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

    async def _handle_poker_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)

        chat_id_raw = request.query.get("chat_id")
        init_data_raw = request.query.get("init_data") or request.headers.get(
            "X-Telegram-Init-Data", ""
        )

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

        validated_user = validate_telegram_init_data(init_data_raw, self.bot_token)
        if not validated_user:
            await ws.send_json({"type": "error", "message": "Ошибка авторизации Telegram WebApp"})
            await ws.close()
            return ws

        user_id = validated_user.user_id
        display_name = validated_user.first_name
        username = validated_user.username

        # Register connection
        if chat_id not in self._table_connections:
            self._table_connections[chat_id] = set()
        self._table_connections[chat_id].add(ws)
        self._ws_user_map[ws] = user_id

        table = games_manager.get_or_create_poker_table(chat_id)
        # Wire table state change broadcast
        table._on_state_change = self._broadcast_table_state

        # Auto-sit player at the first available seat when entering the room
        auto_sat = False
        if table.get_player(user_id) is None:
            auto_sat, _ = table.sit_down(
                user_id=user_id,
                display_name=display_name,
                username=username,
            )

        if auto_sat:
            await self._broadcast_table_state(table)
        else:
            await ws.send_json(
                {
                    "type": "state",
                    "data": self._serialize_state(table, viewer_user_id=user_id),
                }
            )

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        await self._process_ws_command(
                            chat_id, user_id, display_name, username, table, data, ws
                        )
                    except json.JSONDecodeError:
                        await ws.send_json({"type": "error", "message": "Невалідний JSON"})
                elif msg.type == WSMsgType.ERROR:
                    logger.debug("WS error: %s", ws.exception())
        finally:
            # Unregister connection
            if chat_id in self._table_connections:
                self._table_connections[chat_id].discard(ws)
                if not self._table_connections[chat_id]:
                    del self._table_connections[chat_id]
            self._ws_user_map.pop(ws, None)

        return ws

    async def _process_ws_command(
        self,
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
            ok, msg = table.sit_down(
                user_id=user_id, display_name=display_name, username=username, preferred_seat=seat
            )
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

        elif action == "stand":
            ok, msg = table.stand_up(user_id=user_id)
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
            ok, msg = table.rebuy(user_id=user_id)
            await ws.send_json({"type": "notify", "success": ok, "message": msg})
            await self._broadcast_table_state(table)

    async def broadcast_table_state(self, table: PokerTable) -> None:
        """Public helper to broadcast state updates to all active WebApp clients."""
        await self._broadcast_table_state(table)

    async def _broadcast_table_state(self, table: PokerTable) -> None:
        """Broadcast state updates to all active WebApp clients with their individual hole cards."""
        chat_id = table.chat_id
        connections = self._table_connections.get(chat_id, set())
        if not connections:
            return

        dead_connections = set()
        for ws in connections:
            if ws.closed:
                dead_connections.add(ws)
                continue
            viewer_uid = self._ws_user_map.get(ws)
            state_dict = self._serialize_state(table, viewer_user_id=viewer_uid)
            try:
                await ws.send_json({"type": "state", "data": state_dict})
            except Exception as e:
                logger.debug("Failed sending WS update: %s", e)
                dead_connections.add(ws)

        for dead_ws in dead_connections:
            connections.discard(dead_ws)
            self._ws_user_map.pop(dead_ws, None)

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        logger.info("Tavern Games WebApp Server running on http://%s:%s", self.host, self.port)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            logger.info("Tavern Games WebApp Server stopped.")
