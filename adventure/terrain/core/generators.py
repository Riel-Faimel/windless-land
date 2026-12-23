"""Registered terrain generators.

A generator ID identifies the registered set of terrain modules and their
contract.  Older IDs are not kept as runtime compatibility paths.

The latitude-band climate revision updates ``terrain-v2`` in place without a
new generator ID or save-format change.  Already saved chunks keep their tiles;
chunks generated later with the same world seed use the new temperature field.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ..modules.grass import GrassTerrain
from ..modules.ocean import OceanTerrain
from ..modules.riverbank import RiverbankTerrain
from ..modules.snow import SnowTerrain
from ..modules.spec import TerrainModule
from ..modules.tundra import TundraTerrain
from ..modules.water.great_river import GreatRiverTerrain
from ..modules.water.river import RiverTerrain
from ..modules.water.stream import StreamTerrain
from ..modules.water.wetland import WetlandTerrain
from ..selection.compatibility import build_compatibility
from .registry import TerrainRegistry


@dataclass(frozen=True, slots=True)
class GeneratorSpec:
    """A registered terrain generator and its modules."""

    id: str
    modules: tuple[TerrainModule, ...]
    registry: TerrainRegistry = field(init=False, repr=False, compare=False)
    compatibility: Mapping[tuple[int, int], float] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or self.id.strip() == "":
            raise ValueError("generator id must be a non-empty string")
        if self.id != self.id.strip():
            raise ValueError("generator id must not have surrounding whitespace")
        modules = tuple(self.modules)
        registry = TerrainRegistry(modules)
        compatibility = build_compatibility(registry)
        object.__setattr__(self, "modules", modules)
        object.__setattr__(self, "registry", registry)
        object.__setattr__(
            self, "compatibility", MappingProxyType(dict(compatibility))
        )

    def new_field_model(self, seed_int: int):
        """Create the pure field model for one world seed."""
        from ..fields.model import make_world_model

        return make_world_model(seed_int, self.id)


TERRAIN_V2 = GeneratorSpec(
    id="terrain-v2",
    modules=(
        GrassTerrain(),
        RiverTerrain(),
        WetlandTerrain(),
        StreamTerrain(),
        GreatRiverTerrain(),
        OceanTerrain(),
        TundraTerrain(),
        SnowTerrain(),
        RiverbankTerrain(),
    ),
)
DEFAULT_GENERATOR_ID = TERRAIN_V2.id

_GENERATORS = {TERRAIN_V2.id: TERRAIN_V2}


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


__all__ = [
    "DEFAULT_GENERATOR_ID",
    "GeneratorSpec",
    "TERRAIN_V2",
    "generator_ids",
    "get_generator",
]
