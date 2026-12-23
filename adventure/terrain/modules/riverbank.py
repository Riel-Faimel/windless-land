"""The sandy/gravelly riverbank terrain.

Riverbank is a walkable alluvial margin: a sand, gravel or mud bank or shoal
left where moving water loses competence.  It is land and never blocks a
water cell.

Field-based approximation
-------------------------
Terrain selection is cell-local and reads only :class:`FieldSample` values.
There is no distance-to-channel field, and ``TerrainSpec.habitat`` cannot
inspect final neighbouring terrain, so true adjacency to a final river or
stream cannot be expressed without changing the selection architecture.
Instead this module approximates an alluvial margin from the fields that
already drive the climate-source D8 hydrology:

* ``elevation`` 0.0..0.32, softness 0.03 -- low-lying but at or above sea level;
* ``slope`` 0.0..0.20, softness 0.04 -- a depositional flat rather than a cliff;
* ``flow`` 0.14..0.27, softness 0.02 -- low-to-moderate normalised discharge
  just below the stream core (0.28..0.40) and below the river (0.40..0.55) and
  great-river (0.55..1.0) cores, overlapping the moderate-flow part of wetland;
* ``humidity`` 0.62..1.0, softness 0.08 -- a wet, humid lowland.
* ``temperature`` 0.45..1.0, softness 0.05 -- an ice-free, mild-climate
  alluvial margin.  Riverbanks are no longer accepted on cold/polar land,
  which is left to tundra and snow.

The temperature band matches grass (full at 0.45, zero at 0.40) so the two
mild-climate land covers share the same acceptance floor and cannot leave a
gap between them.  The bands are a proxy, not a shoreline mask.  A candidate
may appear on an isolated wet lowland that has no adjacent water tile, and a
real narrow bank whose point flow falls outside the band can be missed.  This
limitation is intentional under the current pure-field architecture.

Compatibility
-------------
Riverbank declares HIGH compatibility with river, stream, great_river, ocean
and wetland, and those modules declare the same back to riverbank.  That lets
the terrain share coastal lowlands and wetland/stream margins when both
modules are candidates at one cell.  Compatibility only biases arbitration
between same-cell candidates; it cannot enforce a border with water and does
not make the disjoint river/great-river flow cores co-candidates.  The
grassland pair is left with no compatibility declaration on either side, so
the field bands, not a random shared draw, bound riverbank against dry grass.

The base weight, integrity and local integrity are kept below the dedicated
water/wetland modules so the narrow habitat adds a bank class without
replacing water or wetland.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .spec import COMPATIBILITY_HIGH, FieldBand, TerrainSpec

if TYPE_CHECKING:
    from ..core.context import GenerationContext

RIVERBANK_VARIANT_SALT = 0x5BE0CD19137E2179


class RiverbankTerrain:
    spec = TerrainSpec(
        id=8,
        key="riverbank",
        name="河滩",
        walkable=True,
        variants=4,
        integrity=0.20,
        local_integrity=0.25,
        base_weight=0.68,
        habitat=(
            FieldBand("elevation", 0.0, 0.32, softness=0.03),
            FieldBand("slope", 0.0, 0.20, softness=0.04),
            FieldBand("flow", 0.14, 0.27, softness=0.02),
            FieldBand("humidity", 0.62, 1.0, softness=0.08),
            FieldBand("temperature", 0.45, 1.0, softness=0.05),
        ),
        compatibility={
            "river": COMPATIBILITY_HIGH,
            "stream": COMPATIBILITY_HIGH,
            "great_river": COMPATIBILITY_HIGH,
            "ocean": COMPATIBILITY_HIGH,
            "wetland": COMPATIBILITY_HIGH,
        },
    )

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, RIVERBANK_VARIANT_SALT)
        return min(self.spec.variants - 1, int(roll * self.spec.variants))
