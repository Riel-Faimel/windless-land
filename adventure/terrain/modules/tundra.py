"""The cold, treeless tundra terrain.

Tundra is open, walkable high-latitude or high-elevation ground that is colder
than ordinary grassland but not permanently snow-covered.  The habitat uses
the temperature field rather than latitude alone, so cold-band and polar
lowlands qualify while the coldest snow belt and warm temperate land do not.
Humidity and flow are deliberately left unconstrained: both dry and moist cold
ground is tundra, and the hydrology terrains keep their own flow bands.

The temperature band is 0.15-0.40 with a 0.05 shoulder (full through 0.40,
zero at 0.45, and zero below 0.10).  This was recalibrated for the
insolation-driven temperature field: polar land (for example a 77 degN row,
where land temperature tops out around 0.17) is now solid tundra/snow
territory, while the old 0.35 upper edge would have left the warmer part of
that band to the new grass gate.  Grass is full only from 0.45, so the two
bands butt together without a gap or a warm-temperature hole.

The slope band prefers gentle to moderate ground (full through 0.55) but has
a long 0.50 shoulder that stays positive all the way to slope 1.0.  Cold
cliffs therefore still have a land cover: with grass climate-gated, a hard
slope cut-off here would create no-candidate holes at cold, steep cells.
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
            FieldBand("temperature", 0.15, 0.40, softness=0.05),
            FieldBand("slope", 0.0, 0.55, softness=0.50),
        ),
        compatibility={
            "grass": COMPATIBILITY_HIGH,
        },
    )

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, TUNDRA_VARIANT_SALT)
        return min(self.spec.variants - 1, int(roll * self.spec.variants))
