"""The ocean terrain."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from .spec import COMPATIBILITY_HIGH, FieldBand, TerrainSpec

if TYPE_CHECKING:
    from ..core.context import GenerationContext

OCEAN_VARIANT_SALT = 0x510E527FADE682D1


class OceanTerrain:
    spec = TerrainSpec(
        id=5,
        key="ocean",
        name="海洋",
        walkable=False,
        variants=4,
        integrity=0.75,
        local_integrity=0.75,
        base_weight=1.00,
        habitat=(
            FieldBand("elevation", -math.inf, 0.0, softness=0.08),
        ),
        compatibility={
            "riverbank": COMPATIBILITY_HIGH,
        },
    )

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, OCEAN_VARIANT_SALT)
        return min(self.spec.variants - 1, int(roll * self.spec.variants))
