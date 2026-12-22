"""Elevation and slope derived from the root plate field.

Height units
------------
Elevation is measured in *normalised height units*: sea level is exactly
``0.0``, ocean shelves are only slightly below it, an oceanic abyssal interior
is around ``-0.4`` to ``-0.8``, a continental interior around ``+0.25`` to
``+0.55`` and collision belts and their ridged detail reach roughly ``+0.7``
to ``+0.9``.  Values are clamped to ``[-1.0, 1.0]`` purely as a numerical
safety bound; the natural range is narrower.  One unit is not a real-world
distance.  These are the same normalised height units used by the terrain
module field bands (roughly 0 at sea level to 1 at the highest highland).

Entropy ownership
-----------------
The plate field is the only entropy owner.  This module never receives a
:class:`~adventure.terrain.root.derive.SeedTree` or the world root.  Every
noise call uses a key derived from the sampled :class:`PlateSample`:

* interior detail: ``sample.plate_key(label, octave)``;
* coastal and collision-ridge detail: ``sample.boundary_key(label, octave)``.

Each octave calls the pure :func:`~adventure.terrain.core.context.value_noise`
primitive with that derived key and no additional salt.  Interior and boundary
detail are cross-faded by distance to the nearest Voronoi edge, so at a plate
boundary the plate-scoped texture vanishes and only pair-scoped texture
remains.  Both sides of a boundary share the same pair key, boundary distance
and causal collision/rift classification, which keeps the field continuous
across the edge.

Slope
-----
Slope is computed from the elevation field itself with a central finite
difference of ``SLOPE_STEP`` world cells.  The gradient magnitude is in height
units per world cell and is mapped to ``[0, 1]`` by
``slope = tanh(|grad(elevation)| / SLOPE_REFERENCE)``.  The reference gradient
is the scale at which a slope is considered steep; plains sit well below it
while collision belts approach and exceed it.

Performance
-----------
There is no map materialisation and no chunk-order state.  Only a bounded
number of value-noise octaves is evaluated per coordinate (interior 3, coast
3, ridge 3; ridge is skipped away from collisions).  The implementation is
pure, so callers may add any memoisation they like.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

from ..core.context import value_noise
from ..root.plate_field import (
    COLLISION,
    RIFT,
    TRANSFORM_BAND,
    PlateField,
    PlateSample,
)

#: Sea level in height units.  Everything above is land, below is water.
SEA_LEVEL = 0.0
#: Distance from the nearest Voronoi edge at which a plate reaches its
#: interior character.  Also the width of the interior/boundary detail blend.
INTERIOR_DISTANCE = 64.0

#: Nominal height of a continental interior before age/thickness adjustment.
CONTINENTAL_BASE = 0.26
#: Extra height for a thick continental plate.
CONTINENTAL_THICKNESS_RISE = 0.16
#: Extra height for an old continental plate.
CONTINENTAL_AGE_RISE = 0.12
#: Nominal depth of an oceanic interior before age/thickness adjustment.
OCEAN_BASE_DEPTH = 0.42
#: Extra depth for an old oceanic plate.
OCEAN_AGE_DEEPEN = 0.22
#: Extra depth for a thick oceanic plate.
OCEAN_THICKNESS_DEEPEN = 0.12

#: Maximum uplift at a fully convergent boundary.
COLLISION_UPLIFT = 0.42
#: Maximum depression at a fully rifting boundary.
RIFT_DEPRESSION = 0.26

#: Amplitude of plate-scoped interior detail.
INTERIOR_NOISE_AMPLITUDE = 0.06
#: Amplitude of pair-scoped coastal detail near any boundary.
COAST_NOISE_AMPLITUDE = 0.12
#: Extra amplitude of pair-scoped ridged detail at convergent boundaries.
RIDGE_NOISE_AMPLITUDE = 0.28

#: Base scale and octave count of the interior value-noise detail (world cells).
INTERIOR_NOISE_SCALE = 160.0
INTERIOR_NOISE_OCTAVES = 3
#: Base scale and octave count of boundary coastal detail (world cells).
COAST_NOISE_SCALE = 48.0
COAST_NOISE_OCTAVES = 3
#: Base scale and octave count of collision ridge detail (world cells).
RIDGE_NOISE_SCALE = 64.0
RIDGE_NOISE_OCTAVES = 3

#: Shared fBm-like octave weighting (the keys are already per octave).
NOISE_PERSISTENCE = 0.5
NOISE_LACUNARITY = 2.0

#: Finite-difference step for slope, in world cells.
SLOPE_STEP = 4.0
#: Gradient magnitude mapped to slope ~0.76 by tanh.
SLOPE_REFERENCE = 0.04

#: Numerical safety bounds for the returned height.
ELEVATION_MIN = -1.0
ELEVATION_MAX = 1.0

#: Labels used inside plate/pair keys.  Each octave appends its index.
INTERIOR_DETAIL_LABEL = "elevation:interior"
COAST_DETAIL_LABEL = "elevation:coast"
RIDGE_DETAIL_LABEL = "elevation:ridge"

_EPSILON = 1e-12
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


def _clamp01(value: float) -> float:
    return _clamp(value, 0.0, 1.0)


def _smoothstep(value: float) -> float:
    return value * value * (3.0 - 2.0 * value)


def _octave_noise(
    key_for_octave,
    x: float,
    y: float,
    *,
    scale: float,
    octaves: int,
    ridged: bool = False,
) -> float:
    """Average value noise over octaves, one plate/boundary key per octave."""
    total = 0.0
    weight = 1.0
    total_weight = 0.0
    current_scale = float(scale)
    for octave in range(octaves):
        seed = key_for_octave(octave)
        value = value_noise(seed, x, y, current_scale)
        if ridged:
            value = 1.0 - abs(2.0 * value - 1.0)
        total += weight * value
        total_weight += weight
        weight *= NOISE_PERSISTENCE
        current_scale /= NOISE_LACUNARITY
    return total / total_weight


def _normal_motion_strength(sample: PlateSample, *, collision: bool) -> float:
    """Return the causal strength of a collision or rift boundary in 0..1.

    Both plates of an unordered pair compute the same value: reversing the
    owning side negates both the boundary normal and the relative motion.
    """
    speed = math.hypot(sample.relative_motion_x, sample.relative_motion_y)
    if speed <= _EPSILON:
        return 0.0
    if collision:
        projected = -sample.relative_normal_motion / speed
    else:
        projected = sample.relative_normal_motion / speed
    if projected <= TRANSFORM_BAND:
        return 0.0
    return _clamp01((projected - TRANSFORM_BAND) / (1.0 - TRANSFORM_BAND))


def _collision_strength(sample: PlateSample) -> float:
    if sample.boundary_kind != COLLISION:
        return 0.0
    return _normal_motion_strength(sample, collision=True)


def _rift_strength(sample: PlateSample) -> float:
    if sample.boundary_kind != RIFT:
        return 0.0
    return _normal_motion_strength(sample, collision=False)


def _plate_interior_height(sample: PlateSample) -> float:
    """Return the plate's interior height before detail and boundary effects."""
    if sample.continental:
        return (
            CONTINENTAL_BASE
            + CONTINENTAL_THICKNESS_RISE * sample.thickness
            + CONTINENTAL_AGE_RISE * sample.age
        )
    depth = (
        OCEAN_BASE_DEPTH
        + OCEAN_AGE_DEEPEN * sample.age
        + OCEAN_THICKNESS_DEEPEN * sample.thickness
    )
    return -depth


def _elevation_from_sample(sample: PlateSample) -> float:
    """Pure elevation function of one :class:`PlateSample`.

    Exposed at module level so tests (and callers that already hold a plate
    sample) can evaluate the elevation contract without re-sampling plates.
    """
    x = sample.x
    y = sample.y
    interiorness = _smoothstep(
        _clamp01(sample.boundary_distance / INTERIOR_DISTANCE)
    )
    boundary_weight = 1.0 - interiorness

    elevation = SEA_LEVEL + _plate_interior_height(sample) * interiorness

    if boundary_weight > 0.0:
        collision = _collision_strength(sample)
        rift = _rift_strength(sample)
        elevation += COLLISION_UPLIFT * collision * boundary_weight
        elevation -= RIFT_DEPRESSION * rift * boundary_weight
        coast = _octave_noise(
            lambda octave: sample.boundary_key(COAST_DETAIL_LABEL, octave),
            x,
            y,
            scale=COAST_NOISE_SCALE,
            octaves=COAST_NOISE_OCTAVES,
        )
        elevation += COAST_NOISE_AMPLITUDE * (2.0 * coast - 1.0) * boundary_weight
        if collision > 0.0:
            ridge = _octave_noise(
                lambda octave: sample.boundary_key(RIDGE_DETAIL_LABEL, octave),
                x,
                y,
                scale=RIDGE_NOISE_SCALE,
                octaves=RIDGE_NOISE_OCTAVES,
                ridged=True,
            )
            elevation += RIDGE_NOISE_AMPLITUDE * collision * ridge * boundary_weight

    if interiorness > 0.0:
        detail = _octave_noise(
            lambda octave: sample.plate_key(INTERIOR_DETAIL_LABEL, octave),
            x,
            y,
            scale=INTERIOR_NOISE_SCALE,
            octaves=INTERIOR_NOISE_OCTAVES,
        )
        elevation += INTERIOR_NOISE_AMPLITUDE * (2.0 * detail - 1.0) * interiorness

    return _clamp(elevation, ELEVATION_MIN, ELEVATION_MAX)


@dataclass(frozen=True, slots=True)
class ElevationSample:
    """One cell's elevation and normalised slope."""

    elevation: float
    slope: float


class ElevationField:
    """Elevation and slope for one :class:`PlateField`.

    The field keeps no per-chunk or per-sample state; it is a pure function of
    the plate field and the requested world coordinate.
    """

    __slots__ = ("_plates", "_native")

    def __init__(self, plates: PlateField) -> None:
        if not isinstance(plates, PlateField):
            raise TypeError("plates must be a PlateField")
        self._plates = plates
        self._native = None

    def _native_field(self):
        """Lazily construct the optional native sampler for this field."""
        native = self._native
        if native is None:
            from ...native import terrain as native_terrain

            native = native_terrain.field_for_root(self._plates.root_key)
            # False is the cached "unavailable" sentinel.
            self._native = native if native is not None else False
        return None if native is False else native

    @staticmethod
    def _native_coordinate_safe(x, y) -> bool:
        """Avoid narrowing Python's arbitrary integer / huge-float domain."""
        for value in (x, y):
            if isinstance(value, bool):
                return True  # let the reference path raise TypeError
            if isinstance(value, int):
                if value < _INT64_MIN or value > _INT64_MAX:
                    return False
            elif isinstance(value, float):
                if not math.isfinite(value) or abs(value) >= float(1 << 62):
                    return False
            else:
                return True  # let the reference path raise TypeError
        return True

    @lru_cache(maxsize=65536)
    def elevation(self, x: float, y: float) -> float:
        """Return elevation in normalised height units at one world position."""
        if self._native_coordinate_safe(x, y):
            native = self._native_field()
            if native is not None:
                return float(native.elevation(x, y))
        return _elevation_from_sample(self._plates.sample(x, y))

    def _slope(self, x: float, y: float) -> float:
        step = SLOPE_STEP
        two_step = 2.0 * step
        east = self.elevation(x + step, y)
        west = self.elevation(x - step, y)
        north = self.elevation(x, y + step)
        south = self.elevation(x, y - step)
        gradient_x = (east - west) / two_step
        gradient_y = (north - south) / two_step
        gradient = math.hypot(gradient_x, gradient_y)
        return _clamp(math.tanh(gradient / SLOPE_REFERENCE), 0.0, 1.0)

    @lru_cache(maxsize=65536)
    def sample(self, x: float, y: float) -> ElevationSample:
        """Sample elevation and finite-difference slope at one position."""
        if self._native_coordinate_safe(x, y):
            native = self._native_field()
            if native is not None:
                elevation, slope = native.sample(x, y)
                return ElevationSample(elevation=float(elevation), slope=float(slope))
        elevation = self.elevation(x, y)
        return ElevationSample(
            elevation=elevation,
            slope=self._slope(x, y),
        )


__all__ = [
    "COAST_DETAIL_LABEL",
    "CONTINENTAL_AGE_RISE",
    "CONTINENTAL_BASE",
    "CONTINENTAL_THICKNESS_RISE",
    "COLLISION_UPLIFT",
    "ELEVATION_MAX",
    "ELEVATION_MIN",
    "INTERIOR_DETAIL_LABEL",
    "INTERIOR_DISTANCE",
    "INTERIOR_NOISE_AMPLITUDE",
    "INTERIOR_NOISE_OCTAVES",
    "INTERIOR_NOISE_SCALE",
    "OCEAN_AGE_DEEPEN",
    "OCEAN_BASE_DEPTH",
    "OCEAN_THICKNESS_DEEPEN",
    "RIDGE_DETAIL_LABEL",
    "RIDGE_NOISE_AMPLITUDE",
    "RIDGE_NOISE_OCTAVES",
    "RIDGE_NOISE_SCALE",
    "RIFT_DEPRESSION",
    "SEA_LEVEL",
    "SLOPE_REFERENCE",
    "SLOPE_STEP",
    "ElevationField",
    "ElevationSample",
]
