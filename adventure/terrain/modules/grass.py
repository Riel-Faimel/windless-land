"""The base grassland terrain.

Grassland is the mild-climate land cover.  Earlier revisions accepted every
land cell, which was harmless only while ``temperature`` was the old plateau
table: it let grass (and vegetation keyed to grass) survive on cold and polar
land.  The habitat now explicitly requires a mild temperature.

* ``elevation`` 0..+inf, softness 0.08 -- land only, with the shared coastal
  shoulder;
* ``temperature`` 0.45..1.0, softness 0.05 -- full grass at or above 0.45,
  fading to zero at 0.40.  The cold margin below that is tundra/snow habitat
  (tundra is full through 0.40, snow through 0.12).  The temperature field is
  now derived from annual insolation plus the elevation lapse and static
  water moderation, so this single gate encodes both the radiative climate
  and the altitude lapse.  A 77 degN row receives about 4.37 kWh/m^2/day and
  its land temperature tops out near 0.17, well below the grass floor.

The bands multiply, and the hard zero of the temperature band makes
``_candidate_claims`` skip grass before any integrity weighting.  Warm
temperate lowlands still accept grass, so global coverage does not depend on
it being a catch-all: tundra and snow cover the cold and polar temperatures.
There is deliberately no ``solar_energy`` band here: legacy ``FieldSample``
construction defaults that field to zero, and the derived temperature already
contains the solar signal without creating a hole in synthetic samples.
"""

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
            FieldBand("temperature", 0.45, 1.0, softness=0.05),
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
