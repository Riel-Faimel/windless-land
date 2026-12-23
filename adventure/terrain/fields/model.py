"""Pure composition of the terrain-v2 field graph."""

from __future__ import annotations

from functools import lru_cache

from ..root.derive import SeedTree
from ..root.plate_field import PlateField
from .climate import ClimateField
from .elevation import ElevationField
from .hydrology import HydrologyField
from .latitude import LatitudeLayout
from .sample import FieldSample

_FIELD_CACHE_SIZE = 65536


class WorldModel:
    """Sample the full causal world field for one world seed.

    Construction follows the one-root rule.  The single ``SeedTree`` supplies
    both the unique spatial root (``PlateField``) and one small world-level
    configuration (``LatitudeLayout``)::

        SeedTree -> PlateField -> ElevationField -> ClimateField/HydrologyField
                 \\-> LatitudeLayout -----------------> ClimateField

    The latitude layout is derived once, not per sample.  Climate is a
    deterministic function of elevation and that layout (solar energy depends
    only on the row's latitude), and hydrology is a deterministic function of
    elevation plus the climate source and retention callables.  All public
    sampling is pure; the instance LRU caches are only memoisation and never
    read generated chunks.
    """

    __slots__ = (
        "seed_tree",
        "latitude_layout",
        "plates",
        "elevation",
        "climate",
        "hydrology",
    )

    def __init__(self, seed_int: int, generator_id: str) -> None:
        self.seed_tree = SeedTree(seed_int, generator_id)
        self.latitude_layout = LatitudeLayout.from_seed_tree(self.seed_tree)
        self.plates = PlateField(self.seed_tree)
        self.elevation = ElevationField(self.plates)
        self.climate = ClimateField(self.elevation, self.latitude_layout)
        self.hydrology = HydrologyField(
            self.elevation,
            source=self.climate.hydrology_source,
            retention=self.climate.hydrology_retention,
        )

    @property
    def latitude(self) -> LatitudeLayout:
        """Alias for the world's seeded latitude layout."""
        return self.latitude_layout

    @lru_cache(maxsize=_FIELD_CACHE_SIZE)
    def sample(self, x: float, y: float) -> FieldSample:
        """Return all derived fields at one world coordinate."""
        elevation = self.elevation.sample(x, y)
        climate = self.climate.sample(x, y)
        flow = self.hydrology.sample(x, y)
        return FieldSample(
            elevation=float(elevation.elevation),
            slope=float(elevation.slope),
            temperature=float(climate.temperature),
            humidity=float(climate.humidity),
            flow=float(flow),
            wind_x=float(climate.wind_x),
            wind_y=float(climate.wind_y),
            solar_energy=float(climate.solar_energy),
        )


def make_world_model(seed_int: int, generator_id: str) -> WorldModel:
    return WorldModel(seed_int, generator_id)


__all__ = ["WorldModel", "make_world_model"]
