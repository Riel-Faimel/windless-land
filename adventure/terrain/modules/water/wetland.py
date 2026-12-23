"""The wetland terrain."""

from __future__ import annotations

from ..spec import (
    COMPATIBILITY_HIGH,
    FieldBand,
)
from .base import WaterSystemTerrain


class WetlandTerrain(WaterSystemTerrain):
    terrain_id = 2
    key = "wetland"
    name = "湿地"
    walkable = True
    integrity = 0.20
    local_integrity = 0.20
    habitat = (
        FieldBand("elevation", 0.0, 0.35, softness=0.0),
        FieldBand("slope", 0.0, 0.12, softness=0.0),
        FieldBand("flow", 0.10, 0.50, softness=0.0),
        FieldBand("humidity", 0.55, 1.0, softness=0.0),
    )
    compatibility = {
        "grass": COMPATIBILITY_HIGH,
        "stream": COMPATIBILITY_HIGH,
        "river": COMPATIBILITY_HIGH,
        "riverbank": COMPATIBILITY_HIGH,
    }

    @classmethod
    def _variant_salt(cls) -> int:
        return 0x3C6EF372FE94F82B
