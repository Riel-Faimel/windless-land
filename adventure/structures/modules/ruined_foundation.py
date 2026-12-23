"""荒原残垣 (``ruined_foundation``): the first concrete structure module.

A chunk-local, deterministic broken stone enclosure: a colonnaded back wall
that always stands, decaying side/front walls, a guaranteed walkable stone
floor with a doorway path, scattered rubble and a few loose stones outside.
It is only placed on the walkable ``grass`` / ``wetland`` terrain keys that
the wasteland biome produces; water and blocked terrain are skipped.

Frequency is the per-chunk ``RUINED_FOUNDATION_CHANCE`` below.  Occupied
cells (actors or structures from an earlier module) are simply left as holes
in the layout, so output stays deterministic for a given seed and terrain.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..palette import (
    FLOOR_KIND,
    FLOOR_VARIANTS,
    PILLAR_KIND,
    PILLAR_VARIANTS,
    RUBBLE_KIND,
    RUBBLE_VARIANTS,
    WALL_KIND,
    WALL_VARIANTS,
)
from ..specs import BlockPlacement, StructureSpec

if TYPE_CHECKING:
    from ..context import StructureContext

RUINED_FOUNDATION_KEY = "ruined_foundation"
RUINED_FOUNDATION_NAME = "荒原残垣"
RUINED_FOUNDATION_SEED_LABEL = "structures/v1/ruined_foundation"
#: Probability that a chunk attempts one ruin.  Tune this to make ruins
#: denser/rarer; 0.06 is roughly one ruin per 17 chunks on average.
RUINED_FOUNDATION_CHANCE = 0.06
#: Dry meadow and wetland-like terrain keys; never water or other blocked land.
RUINED_FOUNDATION_TERRAINS = ("grass", "wetland")

RUIN_WIDTH = 9
RUIN_HEIGHT = 7
RUIN_WALL_KEEP = 0.62
RUIN_FLOOR_KEEP = 0.66
RUIN_WALL_RUBBLE = 0.34
RUIN_FLOOR_RUBBLE = 0.55
RUIN_OUTER_RUBBLE = 0.10
RUIN_MIN_BLOCKS = 14
RUIN_MIN_FLOOR_BLOCKS = 6

_CORE_FLOOR_X = (3, 4, 5)
_CORE_FLOOR_Y = (2, 3, 4, 5)
_DOOR_X = (3, 4, 5)

RUINED_FOUNDATION_SPEC = StructureSpec(
    key=RUINED_FOUNDATION_KEY,
    name=RUINED_FOUNDATION_NAME,
    seed_label=RUINED_FOUNDATION_SEED_LABEL,
    chance=RUINED_FOUNDATION_CHANCE,
    block_kinds=(WALL_KIND, PILLAR_KIND, FLOOR_KIND, RUBBLE_KIND),
)


def _role_at(dx: int, dy: int) -> str | None:
    """Classify a canonical footprint cell, or None for the doorway."""
    if dy == 0:
        # Back wall / colonnade: always intact (pillars every other bay).
        return "pillar" if dx % 2 == 0 else "wall"
    if dy == RUIN_HEIGHT - 1:
        if dx in _DOOR_X:
            return None
        return "pillar" if dx in (0, RUIN_WIDTH - 1) else "wall"
    if dx in (0, RUIN_WIDTH - 1):
        return "pillar" if dy == 3 else "wall"
    if dx in _CORE_FLOOR_X and dy in _CORE_FLOOR_Y:
        return "core_floor"
    return "floor"


class RuinedFoundationModule:
    """Deterministic broken enclosure made only of structure blocks."""

    spec: StructureSpec = RUINED_FOUNDATION_SPEC

    def __init__(self, spec: StructureSpec | None = None) -> None:
        if spec is not None:
            self.spec = spec

    def generate(self, ctx: "StructureContext") -> tuple[BlockPlacement, ...]:
        label = self.spec.seed_label
        cx, cy = ctx.chunk_x, ctx.chunk_y
        orientation = int(ctx.unit(f"{label}/orientation", cx, cy) * 4) % 4
        if orientation in (0, 1):
            width, height = RUIN_WIDTH, RUIN_HEIGHT
        else:
            width, height = RUIN_HEIGHT, RUIN_WIDTH
        origin_x = int(
            ctx.unit(f"{label}/origin-x", cx, cy) * (ctx.size - width + 1)
        )
        origin_y = int(
            ctx.unit(f"{label}/origin-y", cx, cy) * (ctx.size - height + 1)
        )

        def to_chunk(dx: int, dy: int) -> tuple[int, int]:
            # Four orientations: canonical, mirrored, transposed and
            # transposed+mirrored.  The same map also transforms the outer
            # ring around the footprint.
            if orientation == 0:
                tx, ty = dx, dy
            elif orientation == 1:
                tx, ty = RUIN_WIDTH - 1 - dx, dy
            elif orientation == 2:
                tx, ty = dy, dx
            else:
                tx, ty = RUIN_HEIGHT - 1 - dy, dx
            return origin_x + tx, origin_y + ty

        def usable(local_x: int, local_y: int) -> bool:
            return (
                ctx.in_bounds(local_x, local_y)
                and not ctx.is_occupied(local_x, local_y)
                and ctx.terrain_key(local_x, local_y) in RUINED_FOUNDATION_TERRAINS
            )

        placements: list[BlockPlacement] = []
        blocking_count = 0
        floor_count = 0

        for dy in range(RUIN_HEIGHT):
            for dx in range(RUIN_WIDTH):
                role = _role_at(dx, dy)
                if role is None:
                    continue
                local_x, local_y = to_chunk(dx, dy)
                if not usable(local_x, local_y):
                    continue
                wx, wy = ctx.world_cell(local_x, local_y)
                if role in ("wall", "pillar"):
                    if dy == 0 or ctx.unit(f"{label}/decay/wall", wx, wy) < RUIN_WALL_KEEP:
                        kind = WALL_KIND if role == "wall" else PILLAR_KIND
                    elif ctx.unit(f"{label}/rubble/wall", wx, wy) < RUIN_WALL_RUBBLE:
                        kind = RUBBLE_KIND
                    else:
                        continue
                elif role == "core_floor":
                    kind = FLOOR_KIND
                elif ctx.unit(f"{label}/decay/floor", wx, wy) < RUIN_FLOOR_KEEP:
                    kind = FLOOR_KIND
                elif ctx.unit(f"{label}/rubble/floor", wx, wy) < RUIN_FLOOR_RUBBLE:
                    kind = RUBBLE_KIND
                else:
                    continue
                variants = {
                    WALL_KIND: WALL_VARIANTS,
                    PILLAR_KIND: PILLAR_VARIANTS,
                    FLOOR_KIND: FLOOR_VARIANTS,
                    RUBBLE_KIND: RUBBLE_VARIANTS,
                }[kind]
                variant = int(ctx.unit(f"{label}/variant", wx, wy) * variants)
                placements.append(ctx.place(kind, local_x, local_y, variant))
                if kind in (WALL_KIND, PILLAR_KIND):
                    blocking_count += 1
                if kind == FLOOR_KIND:
                    floor_count += 1

        # A sparse ring of loose rubble just outside the walls sells the decay
        # without changing the footprint or blocking the doorway.
        for dy in range(-1, RUIN_HEIGHT + 1):
            for dx in range(-1, RUIN_WIDTH + 1):
                if 0 <= dx < RUIN_WIDTH and 0 <= dy < RUIN_HEIGHT:
                    continue
                local_x, local_y = to_chunk(dx, dy)
                if not usable(local_x, local_y):
                    continue
                wx, wy = ctx.world_cell(local_x, local_y)
                if ctx.unit(f"{label}/rubble/outer", wx, wy) >= RUIN_OUTER_RUBBLE:
                    continue
                variant = int(ctx.unit(f"{label}/variant", wx, wy) * RUBBLE_VARIANTS)
                placements.append(ctx.place(RUBBLE_KIND, local_x, local_y, variant))

        # Do not leave a mostly-water site half-built: require a real
        # enclosure, a walkable interior, and clearly blocking wall/pillar.
        if len(placements) < RUIN_MIN_BLOCKS:
            return ()
        if blocking_count < 1:
            return ()
        if floor_count < RUIN_MIN_FLOOR_BLOCKS:
            return ()
        placements.sort(key=lambda placement: (placement.y, placement.x))
        return tuple(placements)


DEFAULT_RUINED_FOUNDATION_MODULE = RuinedFoundationModule()

__all__ = [
    "DEFAULT_RUINED_FOUNDATION_MODULE",
    "RUINED_FOUNDATION_CHANCE",
    "RUINED_FOUNDATION_KEY",
    "RUINED_FOUNDATION_NAME",
    "RUINED_FOUNDATION_SEED_LABEL",
    "RUINED_FOUNDATION_SPEC",
    "RUINED_FOUNDATION_TERRAINS",
    "RUIN_HEIGHT",
    "RUIN_WIDTH",
    "RuinedFoundationModule",
]
