"""The base grassland terrain and its existing visual variants."""

from __future__ import annotations

from ..seeds import MASK64, mix64
from .context import GenerationContext
from .spec import TerrainSpec


def ground_variant(seed_int: int, world_x: int, world_y: int) -> int:
    """Return the deterministic grass/flower visual variant (0..3)."""
    value = seed_int
    value ^= (world_x * 0x9E3779B97F4A7C15) & MASK64
    value ^= (world_y * 0xC2B2AE3D27D4EB4F) & MASK64
    value = mix64(value)
    bucket = (value >> 32) & 0xFF
    if bucket < 150:
        return 0
    if bucket < 205:
        return 1
    if bucket < 236:
        return 2
    return 3


class GrassTerrain:
    spec = TerrainSpec(
        id=0,
        key="grass",
        name="草地",
        walkable=True,
        variants=4,
        integrity=0.20,
    )

    def chunk_weight(self, ctx: GenerationContext) -> float:
        return 0.60

    def cell_weight(self, ctx: GenerationContext, x: int, y: int) -> float:
        return 1.0

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        return ground_variant(ctx.seed_int, x, y)
