"""Cheap deterministic regional land/forage estimation for P2.

P2 must not materialize a whole 256x256 local region (or simulate 65k cells)
to estimate its resources.  The estimator below uses a small deterministic
grid of pure elevation samples per region: elevation is the only field needed
for the approved P2 land/forage proxy and is far cheaper than the full
climate/hydrology field sample.  It never creates or reads chunks.

The P4 food-web pass can replace or refine the per-region suitability inputs;
P2 only needs a stable, seed-derived estimate with no chunk side effects.
"""

from __future__ import annotations

from dataclasses import dataclass

from .core.region import RegionKey, RegionRandom


@dataclass(frozen=True, slots=True)
class LandEstimate:
    """Sparse deterministic land estimate for one region."""

    land_fraction: float
    anchor: tuple[int, int] | None


class RegionLandEstimator:
    """Deterministic elevation-only sampling over local/macro regions."""

    def __init__(self, seed_tree, elevation_field, *, stream: str = "ecology-p2/land") -> None:
        self._seed_tree = seed_tree
        self._elevation = elevation_field
        self._stream = stream

    def _is_land(self, x: int, y: int) -> bool:
        return float(self._elevation.elevation(x, y)) > 0.0

    def is_land(self, x: int, y: int) -> bool:
        """Cheap pure land probe used by agent placement/movement fallback."""
        return self._is_land(x, y)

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
            elevation = float(self._elevation.elevation(x, y))
            if elevation > 0.0:
                land += 1
                if anchor is None or elevation > anchor_elevation:
                    anchor = (x, y)
                    anchor_elevation = elevation
        return LandEstimate(land_fraction=land / (side * side), anchor=anchor)

    def land_fraction(self, region: RegionKey, side: int) -> float:
        return self.land_estimate(region, side).land_fraction


__all__ = ["LandEstimate", "RegionLandEstimator"]
