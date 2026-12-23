"""The river terrain."""

from __future__ import annotations

from ..spec import (
    COMPATIBILITY_HIGH,
    COMPATIBILITY_MEDIUM,
    FieldBand,
)
from .base import WaterSystemTerrain


class RiverTerrain(WaterSystemTerrain):
    terrain_id = 1
    key = "river"
    name = "河流"
    walkable = False
    integrity = 0.75
    local_integrity = 0.75
    habitat = (
        FieldBand("elevation", 0.02, 0.85, softness=0.0),
        FieldBand("slope", 0.0, 0.55, softness=0.0),
        FieldBand("flow", 0.40, 0.55, softness=0.0),
    )
    compatibility = {
        "wetland": COMPATIBILITY_MEDIUM,
        "stream": COMPATIBILITY_MEDIUM,
        "great_river": COMPATIBILITY_MEDIUM,
        "riverbank": COMPATIBILITY_HIGH,
    }

    @classmethod
    def _variant_salt(cls) -> int:
        return 0x6A09E667F3BCC908
