"""Hub, health, wallet profile, leaderboard, and poker room directory routes."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from services.games.manager import games_manager
from services.games.roulette import EUROPEAN_WHEEL_ORDER


class _HubRoutesMixin:
    """HTTP endpoints for Mini-App entry, Casino Hub profile, leaderboard, and room lobby."""

    allowed_chat_ids: set[int] | None
    economy: Any
    _roulette_rooms: dict[int, Any]
    _table_room_ids: dict[int, str]
    _static_webapp_dir: Any
    _asset_version: str

    def _auth_request(self, request: web.Request) -> Any: ...
    def _resolve_chat_id(self, raw_chat_id: Any, user_id: int) -> int | None: ...

    async def _handle_root_redirect(self, request: web.Request) -> web.StreamResponse:
        qs = (
            f"?v={self._asset_version}&{request.query_string}"
            if request.query_string
            else f"?v={self._asset_version}"
        )
        return web.HTTPFound(location=f"/poker/index.html{qs}")

    async def _handle_poker_index(self, request: web.Request) -> web.StreamResponse:
        if request.query.get("v") != self._asset_version:
            qs = (
                f"?v={self._asset_version}&{request.query_string}"
                if request.query_string
                else f"?v={self._asset_version}"
            )
            return web.HTTPFound(location=f"/poker/index.html{qs}")
        return web.FileResponse(self._static_webapp_dir / "poker" / "index.html")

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
