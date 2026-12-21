"""Function-sampled integrity support; never reads generated terrain."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.chunk import CHUNK_SIZE
from ..core.context import CHUNK_SAMPLE_POINTS
from ..modules.spec import TerrainModule

if TYPE_CHECKING:
    from ..fields.model import WorldModel

_NEIGHBOR_CHUNKS = (
    (-1, -1, 0.5),
    (0, -1, 1.0),
    (1, -1, 0.5),
    (-1, 0, 1.0),
    (1, 0, 1.0),
    (-1, 1, 0.5),
    (0, 1, 1.0),
    (1, 1, 0.5),
)
_LOCAL_OFFSETS = (
    (-1, -1),
    (0, -1),
    (1, -1),
    (-1, 0),
    (1, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
)

CHUNK_SAMPLE_COUNT = len(CHUNK_SAMPLE_POINTS)


def membership_at(
    module: TerrainModule,
    model: "WorldModel",
    x: int,
    y: int,
) -> float:
    """Evaluate one module's field membership at a world cell."""
    return module.spec.membership(model.sample(x, y))


def chunk_support(
    module: TerrainModule,
    model: "WorldModel",
    chunk_x: int,
    chunk_y: int,
) -> float:
    """Mean membership on the canonical 5x5 sample grid of one chunk."""
    origin_x = chunk_x * CHUNK_SIZE
    origin_y = chunk_y * CHUNK_SIZE
    total = 0.0
    for offset_x, offset_y in CHUNK_SAMPLE_POINTS:
        total += membership_at(module, model, origin_x + offset_x, origin_y + offset_y)
    return total / CHUNK_SAMPLE_COUNT


def neighbor_chunk_support(
    module: TerrainModule,
    model: "WorldModel",
    chunk_x: int,
    chunk_y: int,
) -> float:
    """Weighted mean field support over the eight neighbouring chunks."""
    total = 0.0
    used = 0.0
    for dx, dy, weight in _NEIGHBOR_CHUNKS:
        total += weight * chunk_support(module, model, chunk_x + dx, chunk_y + dy)
        used += weight
    if used <= 0.0:
        return 0.0
    return total / used


def local_support(
    module: TerrainModule,
    model: "WorldModel",
    x: int,
    y: int,
) -> float:
    """Mean field membership on the eight surrounding cells."""
    total = 0.0
    for dx, dy in _LOCAL_OFFSETS:
        total += membership_at(module, model, x + dx, y + dy)
    return total / len(_LOCAL_OFFSETS)


__all__ = [
    "CHUNK_SAMPLE_COUNT",
    "chunk_support",
    "local_support",
    "membership_at",
    "neighbor_chunk_support",
]
