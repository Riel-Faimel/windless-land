"""Cheap deterministic regional land/forage/habitat estimation.

P2/P4b must not materialize a whole 256x256 local region (or simulate 65k
cells) to estimate its resources.  The estimator below uses a small
deterministic grid of pure elevation samples per region: elevation is the only
terrain field sampled, and ``ElevationField.sample`` gives elevation and slope
without the expensive climate/hydrology tiles.  It never creates or reads
chunks.

P4's :class:`RegionHabitat` only needs every field referenced by a species'
``HabitatRule.field_bands``.  The default species use terrain rules only, and
their grass/wetland rule is covered for every region with a positive land
estimate.  For custom rules the habitat supplies all terrain field names with
explicitly approximate values:

* ``elevation`` / ``slope``: means of the sparse samples;
* ``temperature``: the field model's ``ClimateField`` evaluated at the region
  centre, so it uses the same seeded latitude layout and elevation lapse as
  the world climate;
* ``humidity`` / ``flow``: coarse land-fraction proxies, not climate/hydrology
  samples;
* ``wind_x`` / ``wind_y``: neutral ``0.0`` placeholders (not sampled).

Terrain presence is likewise approximated from the land estimate: any land
means ``grass``/``wetland`` are offered, cold land also offers ``tundra``
(temperature is sampled at the region centre), and any non-full land offers
``ocean``.  Hydrology-only terrains (river/stream/great_river) are not
inferred.  A custom species that depends on those exact fields/terrains is
therefore only filtered approximately until a later stage adds a cheap
hydrological habitat sample.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..terrain.fields.climate import ClimateField
from ..terrain.fields.latitude import LatitudeLayout
from .core.region import RegionKey, RegionRandom
from .foodweb import RegionHabitat


@dataclass(frozen=True, slots=True)
class LandEstimate:
    """Sparse deterministic land/habitat estimate for one region."""

    land_fraction: float
    anchor: tuple[int, int] | None
    mean_elevation: float = 0.0
    mean_slope: float = 0.0


class RegionLandEstimator:
    """Deterministic elevation-only sampling over local/macro regions."""

    def __init__(
        self,
        seed_tree,
        elevation_field,
        climate_field: ClimateField | None = None,
        *,
        stream: str = "ecology-p2/land",
    ) -> None:
        self._seed_tree = seed_tree
        self._elevation = elevation_field
        self._stream = stream
        if climate_field is None:
            # Backward-compatible direct construction: derive the same layout
            # from the world seed tree.  EcologyManager passes field_model.climate.
            climate_field = ClimateField(
                elevation_field,
                LatitudeLayout.from_seed_tree(seed_tree),
            )
        elif not isinstance(climate_field, ClimateField):
            raise TypeError("climate_field must be a ClimateField or None")
        self._climate = climate_field

    def _is_land(self, x: int, y: int) -> bool:
        return float(self._elevation.elevation(x, y)) > 0.0

    def is_land(self, x: int, y: int) -> bool:
        """Cheap pure land probe used by agent placement/movement fallback."""
        return self._is_land(x, y)

    def _elevation_and_slope(self, x: int, y: int) -> tuple[float, float]:
        sample_method = getattr(self._elevation, "sample", None)
        if callable(sample_method):
            sample = sample_method(x, y)
            return float(sample.elevation), float(sample.slope)
        return float(self._elevation.elevation(x, y)), 0.0

    def land_estimate(self, region: RegionKey, side: int) -> LandEstimate:
        if isinstance(side, bool) or not isinstance(side, int) or side < 1:
            raise ValueError("land sample side must be a positive integer")
        rng = RegionRandom(self._seed_tree, region)
        origin_x, origin_y = region.origin
        step_x = region.size / side
        step_y = region.size / side
        land = 0
        anchor: tuple[int, int] | None = None
        anchor_elevation = 0.0
        total_elevation = 0.0
        total_slope = 0.0
        for index in range(side * side):
            grid_x = index % side
            grid_y = index // side
            x = origin_x + min(
                region.size - 1,
                int((grid_x + rng.unit(self._stream + "/x", index)) * step_x),
            )
            y = origin_y + min(
                region.size - 1,
                int((grid_y + rng.unit(self._stream + "/y", index)) * step_y),
            )
            elevation, slope = self._elevation_and_slope(x, y)
            total_elevation += elevation
            total_slope += slope
            if elevation > 0.0:
                land += 1
                if anchor is None or elevation > anchor_elevation:
                    anchor = (x, y)
                    anchor_elevation = elevation
        count = float(side * side)
        return LandEstimate(
            land_fraction=land / count,
            anchor=anchor,
            mean_elevation=total_elevation / count,
            mean_slope=total_slope / count,
        )

    def land_fraction(self, region: RegionKey, side: int) -> float:
        return self.land_estimate(region, side).land_fraction

    def habitat(self, region: RegionKey, estimate: LandEstimate) -> RegionHabitat:
        """Build the P4 region habitat from a sparse land estimate.

        See the module docstring for the exact approximations and limits.
        """
        land = max(0.0, min(1.0, float(estimate.land_fraction)))
        center_x = region.origin[0] + region.size / 2.0
        center_y = region.origin[1] + region.size / 2.0
        temperature = self._climate.temperature(center_x, center_y)
        terrains: list[str] = []
        if land > 0.0:
            terrains.extend(("grass", "wetland"))
            if temperature <= 0.35:
                terrains.append("tundra")
        if land < 1.0:
            terrains.append("ocean")
        fields = {
            "elevation": float(estimate.mean_elevation),
            "slope": float(estimate.mean_slope),
            "temperature": temperature,
            "humidity": max(0.0, min(1.0, 1.0 - 0.5 * land)),
            "flow": max(0.0, min(1.0, 1.0 - land)),
            "wind_x": 0.0,
            "wind_y": 0.0,
            "solar_energy": self._climate.solar_energy(center_x, center_y),
        }
        return RegionHabitat(terrains=tuple(sorted(set(terrains))), fields=fields)


__all__ = ["LandEstimate", "RegionLandEstimator"]
