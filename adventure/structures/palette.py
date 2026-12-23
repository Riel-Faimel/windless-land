"""Default stone-remains block palette for the first ruin module."""

from __future__ import annotations

from .specs import StructureBlockSpec

WALL_KIND = "wall"
PILLAR_KIND = "pillar"
FLOOR_KIND = "floor"
RUBBLE_KIND = "rubble"

WALL_VARIANTS = 3
PILLAR_VARIANTS = 2
FLOOR_VARIANTS = 4
RUBBLE_VARIANTS = 4

WALL_BLOCK = StructureBlockSpec(
    key=WALL_KIND, name="残墙", variants=WALL_VARIANTS, blocking=True
)
PILLAR_BLOCK = StructureBlockSpec(
    key=PILLAR_KIND, name="石柱", variants=PILLAR_VARIANTS, blocking=True
)
FLOOR_BLOCK = StructureBlockSpec(
    key=FLOOR_KIND, name="石板", variants=FLOOR_VARIANTS, blocking=False
)
RUBBLE_BLOCK = StructureBlockSpec(
    key=RUBBLE_KIND, name="碎石", variants=RUBBLE_VARIANTS, blocking=False
)

DEFAULT_STRUCTURE_BLOCKS = (
    WALL_BLOCK,
    PILLAR_BLOCK,
    FLOOR_BLOCK,
    RUBBLE_BLOCK,
)

__all__ = [
    "DEFAULT_STRUCTURE_BLOCKS",
    "FLOOR_BLOCK",
    "FLOOR_KIND",
    "FLOOR_VARIANTS",
    "PILLAR_BLOCK",
    "PILLAR_KIND",
    "PILLAR_VARIANTS",
    "RUBBLE_BLOCK",
    "RUBBLE_KIND",
    "RUBBLE_VARIANTS",
    "WALL_BLOCK",
    "WALL_KIND",
    "WALL_VARIANTS",
]
