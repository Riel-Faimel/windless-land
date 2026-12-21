"""The stream terrain."""

from __future__ import annotations

from ..spec import (
    COMPATIBILITY_HIGH,
    FieldBand,
)
from .base import WaterSystemTerrain


class StreamTerrain(WaterSystemTerrain):
    terrain_id = 3
    key = "stream"
    name = "小溪"
    walkable = True
    integrity = 0.50
    local_integrity = 0.75
    habitat = (
        FieldBand("elevation", 0.05, 0.90, softness=0.0),
        FieldBand("slope", 0.05, 1.0, softness=0.0),
        FieldBand("flow", 0.28, 0.60, softness=0.0),
    )
    compatibility = {
        "grass": COMPATIBILITY_HIGH,
        "wetland": COMPATIBILITY_HIGH,
        "river": COMPATIBILITY_HIGH,
    }

    @classmethod
    def _variant_salt(cls) -> int:
        return 0xBB67AE8584CAA73B
