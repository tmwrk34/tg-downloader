"""Texas Hold'em Poker WebSocket & table state synchronization routes."""

from __future__ import annotations

import json
import logging
from typing import Any

from aiohttp import WSMsgType, web

from services.games.manager import PokerRoomMeta, games_manager
from services.games.poker.engine import PokerTable
from services.games.poker.evaluator import evaluate_hand

logger = logging.getLogger(__name__)


class _PokerRoutesMixin:
    """WebSocket lifecycle, wallet buy-in/cash-out, and state broadcasts for Poker rooms."""

    allowed_chat_ids: set[int] | None
    economy: Any
    _table_connections: dict[str, set[web.WebSocketResponse]]
    _ws_user_map: dict[web.WebSocketResponse, int]
    _table_buyins: dict[tuple[str, int], int]
    _table_room_ids: dict[int, str]

    def _auth_request(self, request: web.Request) -> Any: ...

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

        if room_id not in self._table_connections:
            self._table_connections[room_id] = set()
        self._table_connections[room_id].add(ws)
        self._ws_user_map[ws] = user_id

        table._on_state_change = self._broadcast_table_state

        profile = await self.economy.get_or_create_profile(
            user_id=user_id,
            display_name=display_name,
            username=username,
            chat_id=chat_id,
        )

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
