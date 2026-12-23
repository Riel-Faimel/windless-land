"""The permanent-snow terrain: the coldest walkable land cover.

Snow is deliberately defined by the climate layer rather than by latitude
alone.  Its temperature band (0.00-0.12 with a 0.03 soft shoulder) sits at the
bottom of the field's range and below the tundra band, so only the coldest
land qualifies.  ``temperature`` already includes the elevation lapse, which
gives the expected snowline: high ground in a marginally cold band is colder
than the lowlands around it and becomes snow without any separate altitude
term in the habitat.  The elevation band only keeps snow on land (the shared
coastline softness lets gravity-style arbitration settle the shore), and the
slope band keeps it off cliff faces.

Habitat bands are field driven and multiplicative:

* elevation ``[0, +inf)``, softness 0.06 -- land only, fading in at the coast;
* temperature ``[0, 0.12]``, softness 0.03 -- full snow at or below 0.12,
  zero at or above 0.15 (the coldest band of the field model);
* slope ``[0, 0.55]``, softness 0.50 -- snow accumulates most readily on
  gentle ground; the long shoulder keeps steep cold land covered (membership
  stays positive through slope 1.0) instead of leaving a no-candidate cliff
  hole now that grass is climate-gated.

Calibration on sampled ``terrain-v2`` fields for several real seeds put the
cold band's land temperatures roughly at 0.21-0.50 and the polar band at
0.00-0.17 after the insolation climate revision, so this band remains the
polar/remote snow belt plus high-elevation snowline caps in colder bands; the
warm lowlands never qualify.  It ends at 0.12, below the tundra core
([0.15, 0.40], soft at 0.10-0.15): in the shared 0.10-0.15 shoulder tundra's
higher base weight takes over, leaving the colder frozen core to snow.

Snow still declares two-sided HIGH compatibility with grassland (``grass``
also lists ``snow``); the declaration is kept so the compatibility matrix is
stable.  The climate gates no longer overlap, however: grass is zero below
temperature 0.40, so the cold cells snow competes for are settled against
tundra (and the water systems), not grass.  Snow's base weight of 0.85 is
below the water systems' 1.00, so streams, rivers and wetlands are never
erased by snow.  The module only declares its spec and the deterministic
visual variant; selection stays in the shared arbitration code.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from .spec import COMPATIBILITY_HIGH, FieldBand, TerrainSpec

if TYPE_CHECKING:
    from ..core.context import GenerationContext

SNOW_VARIANT_SALT = 0x5BE0CD19137E2179


class SnowTerrain:
    spec = TerrainSpec(
        id=7,
        key="snow",
        name="雪地",
        walkable=True,
        variants=4,
        integrity=0.20,
        local_integrity=0.20,
        base_weight=0.85,
        habitat=(
            FieldBand("elevation", 0.0, math.inf, softness=0.06),
            FieldBand("temperature", 0.0, 0.12, softness=0.03),
            FieldBand("slope", 0.0, 0.55, softness=0.50),
        ),
        compatibility={
            "grass": COMPATIBILITY_HIGH,
        },
    )

    def generate(self, ctx: GenerationContext, x: int, y: int) -> int:
        roll = ctx.rand(x, y, SNOW_VARIANT_SALT)
        return min(self.spec.variants - 1, int(roll * self.spec.variants))
