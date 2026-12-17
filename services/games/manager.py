"""
Tavern Games Table Registry.
Maintains active poker tables per chat_id, including a default main table and
optional custom/separate rooms created from the Poker Lobby.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from typing import Any

from services.games.poker.engine import PokerTable
from services.games.poker.models import TableConfig

logger = logging.getLogger(__name__)

MAX_CUSTOM_ROOMS_PER_CHAT = 8


@dataclass
class PokerRoomMeta:
    room_id: str
    chat_id: int
    name: str
    is_main: bool
    creator_name: str
    table: PokerTable

    def to_summary_dict(self) -> dict[str, Any]:
        seated = sum(1 for s in self.table.seats if s is not None)
        players = [p.display_name for p in self.table.seats if p is not None]
        return {
            "room_id": self.room_id,
            "chat_id": self.chat_id,
            "name": self.name,
            "is_main": self.is_main,
            "creator_name": self.creator_name,
            "seated": seated,
            "max_seats": self.table.config.max_seats,
            "players": players,
            "stage": self.table.stage.value,
            "small_blind": self.table.config.small_blind,
            "big_blind": self.table.config.big_blind,
            "pot": self.table.pot,
        }


class GamesTableManager:
    """Manages active poker tables and custom rooms across chats."""

    def __init__(self) -> None:
        # Backward-compatible main table map: chat_id -> PokerTable
        self._tables: dict[int, PokerTable] = {}
        # Full room registry: room_id -> PokerRoomMeta
        self._rooms: dict[str, PokerRoomMeta] = {}

    @staticmethod
    def main_room_id(chat_id: int) -> str:
        return f"{chat_id}:main"

    def get_or_create_poker_table(
        self, chat_id: int, config: TableConfig | None = None
    ) -> PokerTable:
        rid = self.main_room_id(chat_id)
        if chat_id not in self._tables:
            table = PokerTable(chat_id=chat_id, config=config)
            self._tables[chat_id] = table
            self._rooms[rid] = PokerRoomMeta(
                room_id=rid,
                chat_id=chat_id,
                name="Основной стол",
                is_main=True,
                creator_name="Таверна",
                table=table,
            )
            logger.info("Created new PokerTable for chat_id=%s", chat_id)
        return self._tables[chat_id]

    def create_poker_room(
        self,
        chat_id: int,
        name: str,
        creator_name: str = "Игрок",
        *,
        small_blind: int = 10,
        big_blind: int = 20,
    ) -> tuple[PokerRoomMeta | None, str]:
        """Create a separate custom poker room for `chat_id`."""
        self.get_or_create_poker_table(chat_id)
        existing_custom = [
            r for r in self._rooms.values() if r.chat_id == chat_id and not r.is_main
        ]
        if len(existing_custom) >= MAX_CUSTOM_ROOMS_PER_CHAT:
            return None, f"Максимум {MAX_CUSTOM_ROOMS_PER_CHAT} отдельных столов в одном чате."

        clean_name = (name or "").strip()[:32] or f"Стол #{len(existing_custom) + 2}"
        sb = max(5, min(500, int(small_blind)))
        bb = max(sb * 2, min(1000, int(big_blind)))
        slug = secrets.token_hex(3)
        rid = f"{chat_id}:{slug}"
        cfg = TableConfig(small_blind=sb, big_blind=bb)
        table = PokerTable(chat_id=chat_id, config=cfg)
        meta = PokerRoomMeta(
            room_id=rid,
            chat_id=chat_id,
            name=clean_name,
            is_main=False,
            creator_name=(creator_name or "Игрок")[:32],
            table=table,
        )
        self._rooms[rid] = meta
        logger.info("Created custom poker room %s (%s) for chat_id=%s", rid, clean_name, chat_id)
        return meta, "OK"

    def get_poker_room(self, room_id: str) -> PokerRoomMeta | None:
        return self._rooms.get(room_id)

    def get_or_create_room_for_chat(
        self, chat_id: int, room_id: str | None = None
    ) -> PokerRoomMeta:
        self.get_or_create_poker_table(chat_id)
        if room_id and room_id in self._rooms and self._rooms[room_id].chat_id == chat_id:
            return self._rooms[room_id]
        return self._rooms[self.main_room_id(chat_id)]

    def list_poker_rooms(self, chat_id: int) -> list[PokerRoomMeta]:
        self.get_or_create_poker_table(chat_id)
        rooms = [r for r in self._rooms.values() if r.chat_id == chat_id]
        rooms.sort(key=lambda r: (not r.is_main, r.room_id))
        return rooms

    @property
    def poker_tables(self) -> dict[int, PokerTable]:
        return self._tables

    def get_poker_table(self, chat_id: int) -> PokerTable | None:
        return self._tables.get(chat_id)

    def reset_poker_table(self, chat_id: int) -> tuple[PokerTable, int]:
        """Reset an existing main table in-place (preserving active WS references) or create a fresh one."""
        table = self.get_or_create_poker_table(chat_id)
        removed = table.reset_table()
        logger.info("Reset PokerTable for chat_id=%s (removed %d players)", chat_id, removed)
        return table, removed

    def close_table(self, chat_id: int) -> bool:
        table = self._tables.pop(chat_id, None)
        for rid in [k for k, v in self._rooms.items() if v.chat_id == chat_id]:
            room = self._rooms.pop(rid, None)
            if room:
                room.table._cancel_turn_timer()
        if table:
            table._cancel_turn_timer()
            return True
        return False


games_manager = GamesTableManager()
