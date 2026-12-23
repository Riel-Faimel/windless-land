"""The base grassland terrain."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from .spec import COMPATIBILITY_HIGH, FieldBand, TerrainSpec

if TYPE_CHECKING:
    from ..core.context import GenerationContext

GRASS_VARIANT_SALT = 0x9B05688C2B3E6C1F


class GrassTerrain:
    spec = TerrainSpec(
        id=0,
        key="grass",
        name="草地",
        walkable=True,
        variants=4,
        integrity=0.20,
        local_integrity=0.20,
        base_weight=0.60,
        habitat=(
            FieldBand("elevation", 0.0, math.inf, softness=0.08),
        ),
        compatibility={
            "wetland": COMPATIBILITY_HIGH,
            "stream": COMPATIBILITY_HIGH,
            "tundra": COMPATIBILITY_HIGH,
            "snow": COMPATIBILITY_HIGH,
        },
    )

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, GRASS_VARIANT_SALT)
        return min(self.spec.variants - 1, int(roll * self.spec.variants))
