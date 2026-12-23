"""The cold, treeless tundra terrain.

Tundra is open, walkable high-latitude or high-elevation ground that is colder
than ordinary grassland but not permanently snow-covered.  The habitat uses
the temperature field (0.15-0.35, with a soft shoulder) rather than latitude
alone, so cold-band lowlands qualify while the much colder polar / snow belt
and warm temperate land do not.  Land elevation and a moderate-slope band
keep tundra off water and cliffs.  Humidity and flow are deliberately left
unconstrained: both dry and moist cold ground is tundra, and the hydrology
terrains keep their own flow bands.

The temperature bounds were calibrated on sampled ``terrain-v2`` fields for
several real seeds: in the "cold" latitude band roughly three quarters of land
samples fall inside the core temperature band, while only a few percent of
"polar" land does.  That leaves the coldest terrain to snow while still making
tundra a meaningful, bounded part of a world rather than replacing grassland
or wetland everywhere.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from .spec import COMPATIBILITY_HIGH, FieldBand, TerrainSpec

if TYPE_CHECKING:
    from ..core.context import GenerationContext

TUNDRA_VARIANT_SALT = 0xA54FF53A5F1D36F1


class TundraTerrain:
    spec = TerrainSpec(
        id=6,
        key="tundra",
        name="苔原",
        walkable=True,
        variants=4,
        integrity=0.20,
        local_integrity=0.20,
        base_weight=1.00,
        habitat=(
            FieldBand("elevation", 0.0, math.inf, softness=0.08),
            FieldBand("temperature", 0.15, 0.35, softness=0.05),
            FieldBand("slope", 0.0, 0.55, softness=0.10),
        ),
        compatibility={
            "grass": COMPATIBILITY_HIGH,
        },
    )

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, TUNDRA_VARIANT_SALT)
        return min(self.spec.variants - 1, int(roll * self.spec.variants))
