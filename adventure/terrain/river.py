"""The river terrain and its continuous low-frequency channel field."""

from __future__ import annotations

import math

from .context import GenerationContext
from .spec import TerrainSpec

RIVER_SCALE = 240.0
RIVER_HALF_WIDTH = 3.0
RIVER_OCTAVES = 2
RIVER_SALT = 0xA53C9E1D7B2F4C61
RIVER_VARIANT_SALT = 0x6A09E667F3BCC908


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _field_value(ctx: GenerationContext, x: int, y: int) -> float:
    return ctx.fbm(
        x,
        y,
        scale=RIVER_SCALE,
        octaves=RIVER_OCTAVES,
        salt=RIVER_SALT,
        linear=True,
    )


def river_strength(ctx: GenerationContext, x: int, y: int) -> float:
    """Return 0 outside a river and 1 on the river's center line.

    The river is the zero-contour band of a low-frequency field. The distance
    to that contour is estimated in world cells from the local gradient, so the
    band stays a narrow river rather than widening wherever the field is flat.
    """
    value = _field_value(ctx, x, y)
    gradient_x = (_field_value(ctx, x + 1, y) - _field_value(ctx, x - 1, y)) / 2.0
    gradient_y = (_field_value(ctx, x, y + 1) - _field_value(ctx, x, y - 1)) / 2.0
    gradient = math.hypot(gradient_x, gradient_y)
    distance = abs(value - 0.5) / max(gradient, 1e-9)
    return _clamp(1.0 - distance / RIVER_HALF_WIDTH)


class RiverTerrain:
    spec = TerrainSpec(
        id=1,
        key="river",
        name="河流",
        walkable=False,
        variants=4,
        integrity=0.75,
    )

    def chunk_weight(self, ctx: GenerationContext) -> float:
        return max(river_strength(ctx, x, y) for x, y in ctx.chunk_samples)

    def cell_weight(self, ctx: GenerationContext, x: int, y: int) -> float:
        return 3.0 * river_strength(ctx, x, y)

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        return min(
            self.spec.variants - 1,
            int(ctx.rand(x, y, RIVER_VARIANT_SALT) * self.spec.variants),
        )
