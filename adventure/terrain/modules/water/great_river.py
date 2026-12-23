"""The great-river terrain."""

from __future__ import annotations

from ..spec import (
    COMPATIBILITY_HIGH,
    COMPATIBILITY_LOW,
    FieldBand,
)
from .base import WaterSystemTerrain


class GreatRiverTerrain(WaterSystemTerrain):
    terrain_id = 4
    key = "great_river"
    name = "江"
    walkable = False
    integrity = 0.75
    local_integrity = 0.75
    habitat = (
        FieldBand("elevation", 0.0, 0.85, softness=0.0),
        FieldBand("slope", 0.0, 0.70, softness=0.0),
        FieldBand("flow", 0.55, 1.0, softness=0.0),
    )
    compatibility = {
        "river": COMPATIBILITY_LOW,
        "riverbank": COMPATIBILITY_HIGH,
    }

    @classmethod
    def _variant_salt(cls) -> int:
        return 0xA54FF53A5F1D36F1
