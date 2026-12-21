"""Registered terrain generators.

A generator ID identifies the complete set of terrain modules and their
compatibility rules. Add a new ID when terrain rules or modules change; older
IDs are not kept as runtime compatibility paths.
"""

from __future__ import annotations

from .generator import GeneratorSpec
from .grass import GrassTerrain
from .river import RiverTerrain

TERRAIN_V1 = GeneratorSpec(
    id="terrain-v1",
    modules=(GrassTerrain(), RiverTerrain()),
    compatibility={(0, 1): 0.90},
)
DEFAULT_GENERATOR_ID = TERRAIN_V1.id

_GENERATORS = {TERRAIN_V1.id: TERRAIN_V1}


def generator_ids() -> tuple[str, ...]:
    return tuple(_GENERATORS)


def get_generator(generator_id: str) -> GeneratorSpec:
    if not isinstance(generator_id, str) or generator_id == "":
        raise ValueError("generator id must be a non-empty string")
    try:
        return _GENERATORS[generator_id]
    except KeyError as error:
        available = ", ".join(generator_ids())
        raise ValueError(
            f"unsupported terrain generator {generator_id!r}; available: {available}"
        ) from error
