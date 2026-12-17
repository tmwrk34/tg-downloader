"""Route handler mixins for the Tavern Casino & Games aiohttp server."""

from services.games.routes.hub import _HubRoutesMixin
from services.games.routes.poker import _PokerRoutesMixin
from services.games.routes.roulette import _RouletteRoutesMixin
from services.games.routes.solo_games import _SoloGamesRoutesMixin

__all__ = [
    "_HubRoutesMixin",
    "_PokerRoutesMixin",
    "_RouletteRoutesMixin",
    "_SoloGamesRoutesMixin",
]
