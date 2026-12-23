"""Seed-derived world latitude bands for the terrain-v2 climate layer.

The layout is a small immutable world configuration, not a spatial field:
widths and the equator position are derived once per world from the existing
:class:`~adventure.terrain.root.derive.SeedTree` (which already carries the
generator ID).  Sampling a coordinate is pure O(1) arithmetic and never draws
random numbers again.  PlateField remains the only spatial root entropy.

The layout still supplies the signed latitude degrees and band labels used
for climate and presentation.  ``temperature_at`` and
``PLATEAU_TEMPERATURES`` are retained as legacy band-reference metadata; the
climate layer now derives temperature from annual solar energy, elevation
lapse and static water/land moderation instead of reading that table.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType

from ..core.chunk import CHUNK_SIZE
from ..root.derive import SeedTree, unit_from_seed

#: Baseline width of each finite latitude band, in world cells.  The user
#: specification uses 1024 chunks of 16 cells, i.e. 16384 cells per band.
BASE_BAND_WIDTH = float(1024 * CHUNK_SIZE)
#: Each finite band width is independently drawn within +/- this fraction.
BAND_WIDTH_JITTER = 0.02
#: Half-width of a band-boundary transition as a fraction of the narrower of
#: the two adjacent bands.  The approved default is 0.15 (a game-readability
#: parameter, not an Earth-observation constant); 0.12-0.18 is the suggested
#: usable range.  Above 0.25 transitions would shrink or overlap plateaus, so
#: the layout rejects those values.
TRANSITION_FRACTION = 0.15

TROPICAL = "tropical"
TEMPERATE = "temperate"
COLD = "cold"
POLAR = "polar"
REMOTE_LANDS = "remote_lands"

#: Ordered from the equator outward; north and south are symmetric.
BAND_KEYS = (TROPICAL, TEMPERATE, COLD, POLAR, REMOTE_LANDS)
BAND_NAMES = MappingProxyType(
    {
        TROPICAL: "热带",
        TEMPERATE: "温带",
        COLD: "寒带",
        POLAR: "极地",
        REMOTE_LANDS: "遥远之地",
    }
)
#: Legacy band-reference temperature keyed by band.  ``temperature_at`` is
#: kept for metadata/calibration tests; ``ClimateField`` no longer uses it.
PLATEAU_TEMPERATURES = MappingProxyType(
    {
        TROPICAL: 1.0,
        TEMPERATE: 0.70,
        COLD: 0.40,
        POLAR: 0.15,
        REMOTE_LANDS: 0.05,
    }
)
_PLATEAU_VALUES = tuple(PLATEAU_TEMPERATURES[key] for key in BAND_KEYS)

_WIDTH_LABELS = (
    "latitude:width:tropical",
    "latitude:width:temperate",
    "latitude:width:cold",
    "latitude:width:polar",
)
_CENTER_LABEL = "latitude:center"


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _coordinate(value: object, label: str = "y") -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be an integer or finite float")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
        if value.is_integer():
            return int(value)
    return value


def _smoothstep(value: float) -> float:
    return value * value * (3.0 - 2.0 * value)


@dataclass(frozen=True, slots=True)
class LatitudeBand:
    """Public metadata for one latitude band."""

    key: str
    name: str
    plateau_temperature: float
    width: float

    def __post_init__(self) -> None:
        if self.key not in BAND_KEYS:
            raise ValueError(f"unknown latitude band key {self.key!r}")
        if not isinstance(self.name, str) or self.name.strip() == "":
            raise ValueError("latitude band name must be a non-empty string")
        plateau = _finite_number(
            self.plateau_temperature, f"band {self.key!r} plateau_temperature"
        )
        if not 0.0 <= plateau <= 1.0:
            raise ValueError("latitude band plateau_temperature must be in 0..1")
        if isinstance(self.width, bool) or not isinstance(self.width, (int, float)):
            raise ValueError("latitude band width must be a number")
        width = float(self.width)
        if math.isnan(width) or width <= 0.0:
            raise ValueError("latitude band width must be positive")
        if self.key != REMOTE_LANDS and not math.isfinite(width):
            raise ValueError("only remote_lands may have infinite width")
        if self.key == REMOTE_LANDS and not (math.isfinite(width) or width == math.inf):
            raise ValueError("remote_lands width must be finite or infinite")
        object.__setattr__(self, "plateau_temperature", plateau)
        object.__setattr__(self, "width", width)


@dataclass(frozen=True, slots=True)
class LatitudeLayout:
    """Immutable symmetric five-band latitude layout.

    ``widths`` are the full widths in cells of tropical, temperate, cold and
    polar bands, in that order.  Remote lands extend forever beyond polar.
    ``center`` is the equator / centre of the tropical band.  ``band_at`` uses
    the geometric band boundaries (the boundary midpoint belongs to the band
    nearer the equator); ``temperature_at`` smooths across each boundary.
    """

    widths: tuple[float, float, float, float]
    center: float
    transition_fraction: float = TRANSITION_FRACTION

    def __post_init__(self) -> None:
        if isinstance(self.widths, (str, bytes)) or not isinstance(
            self.widths, Sequence
        ):
            raise TypeError("latitude widths must be a sequence of four numbers")
        widths = tuple(self.widths)
        if len(widths) != 4:
            raise ValueError("latitude widths must contain exactly four values")
        clean_widths = tuple(
            _finite_number(value, f"latitude width {index}")
            for index, value in enumerate(widths)
        )
        if any(width <= 0.0 for width in clean_widths):
            raise ValueError("latitude widths must be positive")
        center = _finite_number(self.center, "latitude center")
        fraction = _finite_number(
            self.transition_fraction, "latitude transition_fraction"
        )
        if not 0.0 < fraction <= 0.25:
            raise ValueError(
                "latitude transition_fraction must be greater than 0 and at most 0.25"
            )
        object.__setattr__(self, "widths", clean_widths)
        object.__setattr__(self, "center", center)
        object.__setattr__(self, "transition_fraction", fraction)

    @classmethod
    def reference(
        cls,
        center: float = 0.0,
        *,
        transition_fraction: float = TRANSITION_FRACTION,
    ) -> "LatitudeLayout":
        """Return a deterministic baseline-width layout for tests/tools."""
        return cls(
            widths=(BASE_BAND_WIDTH,) * 4,
            center=center,
            transition_fraction=transition_fraction,
        )

    @classmethod
    def from_seed_tree(cls, seed_tree: SeedTree) -> "LatitudeLayout":
        """Derive one world's layout once from its existing SeedTree."""
        if not isinstance(seed_tree, SeedTree):
            raise TypeError("seed_tree must be a SeedTree")
        widths = tuple(
            BASE_BAND_WIDTH
            * (
                1.0
                + (2.0 * unit_from_seed(seed_tree.derive(label)) - 1.0)
                * BAND_WIDTH_JITTER
            )
            for label in _WIDTH_LABELS
        )
        center_unit = unit_from_seed(seed_tree.derive(_CENTER_LABEL))
        center = center_unit * (5.0 * widths[0])
        return cls(widths=widths, center=center)

    @classmethod
    def for_seed(cls, seed_int: int, generator_id: str) -> "LatitudeLayout":
        """Convenience factory constructing the SeedTree first."""
        return cls.from_seed_tree(SeedTree(seed_int, generator_id))

    @property
    def equator(self) -> float:
        """Alias for the tropical-band centre ``center``."""
        return self.center

    @property
    def boundary_distances(self) -> tuple[float, float, float, float]:
        """Distances from the equator to the four finite band boundaries."""
        tropical_half = self.widths[0] / 2.0
        temperate_end = tropical_half + self.widths[1]
        cold_end = temperate_end + self.widths[2]
        polar_end = cold_end + self.widths[3]
        return tropical_half, temperate_end, cold_end, polar_end

    @property
    def north_boundaries(self) -> tuple[float, float, float, float]:
        return tuple(self.center + distance for distance in self.boundary_distances)

    @property
    def south_boundaries(self) -> tuple[float, float, float, float]:
        return tuple(self.center - distance for distance in self.boundary_distances)

    @property
    def boundaries(self) -> tuple[float, ...]:
        """All eight finite boundaries sorted from south to north."""
        return tuple(reversed(self.south_boundaries)) + self.north_boundaries

    @property
    def transition_half_widths(self) -> tuple[float, float, float, float]:
        """Half-width of each boundary transition, equator outward.

        Each is ``transition_fraction`` times the narrower adjacent band.
        Remote lands has no finite width, so at the polar/remote boundary the
        polar width is the narrower band.
        """
        widths = self.widths + (math.inf,)
        return tuple(
            self.transition_fraction * min(widths[index], widths[index + 1])
            for index in range(4)
        )

    @property
    def bands(self) -> tuple[LatitudeBand, ...]:
        widths = self.widths + (math.inf,)
        return tuple(
            LatitudeBand(key, BAND_NAMES[key], PLATEAU_TEMPERATURES[key], width)
            for key, width in zip(BAND_KEYS, widths)
        )

    def band_for_key(self, key: str) -> LatitudeBand:
        if not isinstance(key, str) or key not in BAND_NAMES:
            raise ValueError(f"unknown latitude band key {key!r}")
        width = math.inf if key == REMOTE_LANDS else self.widths[BAND_KEYS.index(key)]
        return LatitudeBand(key, BAND_NAMES[key], PLATEAU_TEMPERATURES[key], width)

    def plateau_temperature(self, key: str) -> float:
        if not isinstance(key, str) or key not in PLATEAU_TEMPERATURES:
            raise ValueError(f"unknown latitude band key {key!r}")
        return PLATEAU_TEMPERATURES[key]

    def latitude_degrees_at(self, y: float) -> float:
        """Return signed latitude in ``[-90, 90]`` for world row ``y``.

        The equator is ``center``.  Rows below it (smaller ``y``, north on the
        map) are positive northern latitude; rows above it are negative
        southern latitude.  The polar / remote-lands boundary (the outermost
        finite boundary, ``boundary_distances[3]``) maps to ``+/-90`` degrees
        and remote lands beyond it stay clamped to the nearer pole.  This is a
        pure O(1) classification like the band and temperature helpers; it
        does not draw random numbers again.
        """
        y = _coordinate(y)
        polar_distance = self.boundary_distances[3]
        degrees = (self.center - float(y)) * 90.0 / polar_distance
        return max(-90.0, min(90.0, degrees))

    def band_at(self, y: float) -> LatitudeBand:
        """Return the geometric band containing world y."""
        y = _coordinate(y)
        distance = abs(y - self.center)
        boundaries = self.boundary_distances
        for index, boundary in enumerate(boundaries):
            if distance <= boundary:
                return self.bands[index]
        return self.bands[4]

    def band_key_at(self, y: float) -> str:
        return self.band_at(y).key

    def temperature_at(self, y: float) -> float:
        """Return the legacy band-reference temperature for world row ``y``.

        Each band holds its plateau until a transition centred on its boundary
        begins.  The transition spans ``+/- transition_half_widths[i]`` around
        boundary ``i`` and uses smoothstep between the two plateau values.
        This is metadata only and is not the generation temperature.
        """
        y = _coordinate(y)
        distance = abs(y - self.center)
        boundaries = self.boundary_distances
        half_widths = self.transition_half_widths
        for index in range(4):
            boundary = boundaries[index]
            half = half_widths[index]
            high = _PLATEAU_VALUES[index]
            low = _PLATEAU_VALUES[index + 1]
            if distance <= boundary - half:
                return high
            if distance < boundary + half:
                fraction = (distance - (boundary - half)) / (2.0 * half)
                return high + (low - high) * _smoothstep(fraction)
        return _PLATEAU_VALUES[4]


__all__ = [
    "BAND_KEYS",
    "BAND_NAMES",
    "BAND_WIDTH_JITTER",
    "BASE_BAND_WIDTH",
    "COLD",
    "LatitudeBand",
    "LatitudeLayout",
    "PLATEAU_TEMPERATURES",
    "POLAR",
    "REMOTE_LANDS",
    "TEMPERATE",
    "TRANSITION_FRACTION",
    "TROPICAL",
]
