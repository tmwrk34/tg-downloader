"""European Roulette REST & multiplayer WebSocket routes."""

from __future__ import annotations

import json
import logging
import secrets
from typing import Any

from aiohttp import WSMsgType, web

from services.games.roulette import (
    EUROPEAN_WHEEL_ORDER,
    RouletteRoom,
    RouletteTableHistory,
    number_color,
    parse_and_validate_bets,
    spin_european_wheel,
)

logger = logging.getLogger(__name__)


class _RouletteRoutesMixin:
    """HTTP history/spin endpoints and synchronized multiplayer Roulette WS room."""

    allowed_chat_ids: set[int] | None
    economy: Any
    roulette_history: RouletteTableHistory
    _roulette_rooms: dict[int, RouletteRoom]
    _roulette_connections: dict[int, set[web.WebSocketResponse]]
    _roulette_ws_user_map: dict[web.WebSocketResponse, int]

    def _auth_request(self, request: web.Request) -> Any: ...
    def _resolve_chat_id(self, raw_chat_id: Any, user_id: int) -> int | None: ...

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
