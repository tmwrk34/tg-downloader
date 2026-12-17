"""Medieval parchment quote card & 3D molten wax seal renderer package."""

from __future__ import annotations

from services.quotes.generator import TEMPLATE_CONFIGS, QuoteGeneratorService
from services.quotes.wax_seal import (
    NOBLE_PAIRS,
    composite_seal_and_shadows,
    extract_noble_colors,
    render_3d_wax_seal,
)

__all__ = [
    "NOBLE_PAIRS",
    "TEMPLATE_CONFIGS",
    "QuoteGeneratorService",
    "composite_seal_and_shadows",
    "extract_noble_colors",
    "render_3d_wax_seal",
]
