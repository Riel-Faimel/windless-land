"""Deterministic climate layer for the terrain-v2 field model.

The climate layer is a pure function of the elevation field and the constants
below: there is no random source, noise, or seed-tree access.  All spatial
randomness belongs to the root plate field; this module only shapes its
elevation and slope.

Temperature
    Latitude bands depend only on ``y`` (equator at ``y = 0``, north/south
    symmetric).  ``|y| <= TROPICAL_HALF_WIDTH`` is tropical,
    ``TROPICAL_HALF_WIDTH < |y| < POLAR_START`` is a linear temperate band,
    and ``|y| >= POLAR_START`` stays at the polar floor forever.  Elevation
    lapse then cools land above sea level; the result is clamped to ``0..1``.
    There is no longitude term and no wrap-around.

Wind
    The wind vector points uphill along a broad central-difference elevation
    gradient with radius ``WIND_GRADIENT_RADIUS``: from low ocean toward high
    land.  The local slope reduces the speed (at ``slope == 1`` the speed is
    ``1 - WIND_BLOCKING_STRENGTH``) while leaving the direction unchanged.  A
    zero gradient yields exactly ``(0, 0)``.

Humidity
    A backward trace follows the wind direction to the ocean
    (``elevation < 0``).  Ocean cells have humidity 1.  Moving inland, each
    cell loses ``HUMIDITY_DISTANCE_DECAY`` and each unit of forward climb
    loses ``HUMIDITY_OROGRAPHIC_LOSS`` extra, so the lee side of a ridge is
    drier than the windward side.  Traces are bounded to
    ``HUMIDITY_MAX_STEPS`` steps and ``HUMIDITY_MAX_DISTANCE`` cells.  Land
    that cannot reach ocean inside that bound, and any land point whose
    trace meets zero wind, gets ``HUMIDITY_DRY_FALLBACK``.

Performance
    Only the humidity trace is expensive.  It is evaluated on a fixed,
    world-aligned lattice of ``HUMIDITY_LATTICE_STEP`` cells, and all other
    points bilinearly interpolate the four surrounding lattice values.  The
    lattice is a function of world coordinates only, never of chunks or
    generated state.  Memoising lattice values is pure: a coordinate always
    produces the same humidity regardless of sampling order.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

# ---------------------------------------------------------------------------
# Temperature constants
# ---------------------------------------------------------------------------

#: Half-width of the equatorial tropical band, in world cells.
TROPICAL_HALF_WIDTH = 1024.0
#: Latitude at which the polar zone starts, in world cells.
POLAR_START = 3072.0
#: Sea-level temperature at the equator and throughout the tropical band.
TROPICAL_TEMPERATURE = 1.0
#: Latitude-only temperature floor once ``|y| >= POLAR_START``.
POLAR_FLOOR_TEMPERATURE = 0.05
#: Maximum temperature drop produced by elevation lapse.
LAPSE_MAX = 0.65
#: Elevation at which the saturating lapse reaches half of ``LAPSE_MAX``.
#: Elevation is expected to be normalised around sea level (0) to highland
#: (1); the saturating form keeps lapse monotonic for larger raw values too.
LAPSE_SCALE = 1.0

# ---------------------------------------------------------------------------
# Wind constants
# ---------------------------------------------------------------------------

#: Radius of the broad central-difference elevation gradient, in world cells.
WIND_GRADIENT_RADIUS = 512.0
#: Fixed world-aligned coarse lattice for the broad wind direction.  The
#: broad gradient is smooth at this scale; interpolation keeps field sampling
#: cheap without reading generated chunks.
WIND_LATTICE_STEP = 64.0
#: Fraction of wind speed removed at ``slope == 1``.
WIND_BLOCKING_STRENGTH = 0.75
#: Gradient magnitude at or below which wind is the documented zero fallback.
WIND_GRADIENT_EPSILON = 1e-12

# ---------------------------------------------------------------------------
# Humidity constants
# ---------------------------------------------------------------------------

#: Spacing of the world-aligned coarse humidity lattice, in cells.
HUMIDITY_LATTICE_STEP = 8
#: Distance moved per backward-trace step, in world cells.
HUMIDITY_TRACE_STEP = 24.0
#: Hard bound on backward-trace iterations.
HUMIDITY_MAX_STEPS = 64
#: Hard bound on total backward-trace distance, in world cells.
HUMIDITY_MAX_DISTANCE = HUMIDITY_TRACE_STEP * HUMIDITY_MAX_STEPS
#: Humidity lost per cell travelled inland.
HUMIDITY_DISTANCE_DECAY = 0.00035
#: Extra humidity lost per unit of forward (upwind) climb.
HUMIDITY_OROGRAPHIC_LOSS = 0.60
#: Dry fallback when no ocean is reached inside the trace bound or wind is 0.
HUMIDITY_DRY_FALLBACK = 0.05
#: Humidity of ocean cells (the moisture source).
OCEAN_HUMIDITY = 1.0

# ---------------------------------------------------------------------------
# Hydrology source constants
# ---------------------------------------------------------------------------

#: Fraction of temperature subtracted from squared humidity when deriving the
#: effective-moisture source strength.  The report in ``LITERATURE.md`` gives a
#: physically motivated range of roughly 0.3-0.6; this value was calibrated so
#: that the source mass stays close to the earlier H**4 distribution once the
#: hydrology field stops squaring the callable's result.
SOURCE_TEMPERATURE_LOSS = 0.30
#: Maximum fractional transmission loss per D8 step in completely dry air.
#: Wet regions retain all flow (the literature's default), while progressively
#: drier regions lose a climate-dependent fraction of it downstream.
FLOW_RETENTION_DRY_LOSS = 0.05
#: World-aligned lattice used only for the hydrology source/retention inputs.
#: Humidity itself stays on its finer 8-cell lattice for terrain habitat
#: sampling; the D8 tiles cover hundreds of cells and only need the smooth
#: moisture supply, so a 16-cell source lattice cuts cold-tile tracing cost
#: substantially without changing the broad climate pattern.
SOURCE_LATTICE_STEP = 16.0


class ElevationSample(Protocol):
    """The two elevation-derived values climate needs from one sample."""

    @property
    def elevation(self) -> float: ...

    @property
    def slope(self) -> float: ...


class ElevationSource(Protocol):
    """Duck-typed elevation field; ``sample`` accepts ints or floats."""

    def sample(self, x: float, y: float) -> ElevationSample: ...


@dataclass(frozen=True, slots=True)
class ClimateSample:
    """One cell's climate.

    ``temperature`` and ``humidity`` are normalised to ``0..1``.  Wind and
    humidity coordinates are the same world coordinates as the elevation
    field: wind points in the direction the air travels, and its components
    stay within ``-1..1``.
    """

    temperature: float
    humidity: float
    wind_x: float
    wind_y: float

    def __post_init__(self) -> None:
        for name, value in (
            ("temperature", self.temperature),
            ("humidity", self.humidity),
            ("wind_x", self.wind_x),
            ("wind_y", self.wind_y),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"climate field {name!r} must be a number")
            if not math.isfinite(float(value)):
                raise ValueError(f"climate field {name!r} must be finite")
        if not 0.0 <= self.temperature <= 1.0:
            raise ValueError("climate field 'temperature' must be between 0 and 1")
        if not 0.0 <= self.humidity <= 1.0:
            raise ValueError("climate field 'humidity' must be between 0 and 1")
        if abs(self.wind_x) > 1.0 or abs(self.wind_y) > 1.0:
            raise ValueError("wind components must be between -1 and 1")


def _clamp01(value: float) -> float:
    if value <= 0.0:
        return 0.0
    if value >= 1.0:
        return 1.0
    return value


def _normalize_coordinate(value: object, name: str) -> int | float:
    """Validate a world coordinate, folding integral floats to integers.

    Integer and finite float coordinates both address the same continuous
    field.  Booleans, strings, and non-finite values are rejected.
    """

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be an integer or finite float")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
        if value.is_integer():
            return int(value)
    return value


def _latitude_temperature(y: float) -> float:
    """Latitude-only temperature before elevation lapse."""

    latitude = abs(y)
    if latitude <= TROPICAL_HALF_WIDTH:
        return TROPICAL_TEMPERATURE
    if latitude >= POLAR_START:
        return POLAR_FLOOR_TEMPERATURE
    span = POLAR_START - TROPICAL_HALF_WIDTH
    fraction = (latitude - TROPICAL_HALF_WIDTH) / span
    return (
        TROPICAL_TEMPERATURE
        + (POLAR_FLOOR_TEMPERATURE - TROPICAL_TEMPERATURE) * fraction
    )


def _temperature_lapse(elevation: float) -> float:
    """Saturating cooling above sea level; zero at or below sea level."""

    if elevation <= 0.0:
        return 0.0
    return LAPSE_MAX * elevation / (elevation + LAPSE_SCALE)


def _wind_speed_factor(slope: float) -> float:
    """Terrain blocking keeps direction and shrinks speed with slope."""

    if slope <= 0.0:
        return 1.0
    if slope >= 1.0:
        return 1.0 - WIND_BLOCKING_STRENGTH
    return 1.0 - WIND_BLOCKING_STRENGTH * slope


def _lattice_position(
    value: int | float, step: int | float = HUMIDITY_LATTICE_STEP
) -> tuple[int, float]:
    """Return ``(floor(value / step), fractional_position)``.

    The integer branch avoids float precision loss for very large integer
    world coordinates.
    """

    if isinstance(value, int):
        if isinstance(step, int):
            index = value // step
            return index, (value - index * step) / step
        scaled = value / step
        index = math.floor(scaled)
        return index, scaled - index
    scaled = value / step
    index = math.floor(scaled)
    return index, scaled - index


class ClimateField:
    """Deterministic temperature, wind, and humidity over an elevation field."""

    __slots__ = (
        "_elevation",
        "_humidity_lattice",
        "_source_lattice",
        "_wind_lattice",
    )

    def __init__(self, elevation: ElevationSource) -> None:
        if not callable(getattr(elevation, "sample", None)):
            raise TypeError(
                "elevation source must provide a callable sample(x, y) method"
            )
        self._elevation: ElevationSource = elevation
        self._humidity_lattice: dict[tuple[int, int], float] = {}
        self._source_lattice: dict[tuple[int, int], tuple[float, float]] = {}
        self._wind_lattice: dict[tuple[int, int], tuple[float, float] | None] = {}

    def sample(self, x: float, y: float) -> ClimateSample:
        """Return the climate at one world coordinate (integer or float)."""

        x = _normalize_coordinate(x, "x")
        y = _normalize_coordinate(y, "y")

        local = self._elevation.sample(x, y)
        elevation = float(local.elevation)
        slope = float(local.slope)

        temperature = _clamp01(_latitude_temperature(y) - _temperature_lapse(elevation))

        direction = self._wind_direction(x, y)
        if direction is None:
            wind_x = 0.0
            wind_y = 0.0
        else:
            factor = _wind_speed_factor(slope)
            wind_x = max(-1.0, min(1.0, direction[0] * factor))
            wind_y = max(-1.0, min(1.0, direction[1] * factor))

        humidity = self._humidity(x, y, elevation)
        return ClimateSample(temperature, humidity, wind_x, wind_y)

    def humidity(self, x: float, y: float) -> float:
        """Return only humidity (the source-strength input for hydrology)."""
        x = _normalize_coordinate(x, "x")
        y = _normalize_coordinate(y, "y")
        return self._humidity(x, y, self._height(x, y))

    def source_strength(self, x: float, y: float) -> float:
        """Return the effective-moisture source mass for hydrology.

        The value is ``clamp(H**2 - k*T, 0, 1)`` using the humidity and
        temperature at the same point.  Temperature already includes the
        elevation lapse, so no extra elevation term is applied.  This is a
        directional effective-moisture proxy, not a calibrated runoff model.
        """
        return self._source_values(x, y)[0]

    def flow_retention(self, x: float, y: float) -> float:
        """Return climate-dependent transmission per D8 step.

        Wet air (and therefore most humid regions) conserves flow exactly;
        drier regions lose a small fraction per step.  The report in
        ``LITERATURE.md`` warns against a universal constant loss, so this
        deliberately vanishes as humidity approaches one.
        """
        return self._source_values(x, y)[1]

    def hydrology_source(self, x: float, y: float) -> float:
        """Return the source mass on the coarse hydrology input lattice."""
        return self._source_lattice_value(x, y)[0]

    def hydrology_retention(self, x: float, y: float) -> float:
        """Return retention on the coarse hydrology input lattice."""
        return self._source_lattice_value(x, y)[1]

    def _source_values(self, x: float, y: float) -> tuple[float, float]:
        x = _normalize_coordinate(x, "x")
        y = _normalize_coordinate(y, "y")
        elevation = self._height(x, y)
        humidity = self._humidity(x, y, elevation)
        temperature = _clamp01(
            _latitude_temperature(y) - _temperature_lapse(elevation)
        )
        source = _clamp01(
            humidity * humidity - SOURCE_TEMPERATURE_LOSS * temperature
        )
        retention = _clamp01(
            1.0 - FLOW_RETENTION_DRY_LOSS * (1.0 - humidity)
        )
        return source, retention

    def _source_node(self, index_x: int, index_y: int) -> tuple[float, float]:
        """Memoised source/retention pair at one coarse lattice node."""
        key = (index_x, index_y)
        cached = self._source_lattice.get(key)
        if cached is not None:
            return cached
        value = self._source_values(
            index_x * SOURCE_LATTICE_STEP, index_y * SOURCE_LATTICE_STEP
        )
        self._source_lattice[key] = value
        return value

    def _source_lattice_value(self, x: float, y: float) -> tuple[float, float]:
        index_x, fraction_x = _lattice_position(x, SOURCE_LATTICE_STEP)
        index_y, fraction_y = _lattice_position(y, SOURCE_LATTICE_STEP)
        s00, r00 = self._source_node(index_x, index_y)
        s10, r10 = self._source_node(index_x + 1, index_y)
        s01, r01 = self._source_node(index_x, index_y + 1)
        s11, r11 = self._source_node(index_x + 1, index_y + 1)
        lower_source = s00 + (s10 - s00) * fraction_x
        upper_source = s01 + (s11 - s01) * fraction_x
        lower_retention = r00 + (r10 - r00) * fraction_x
        upper_retention = r01 + (r11 - r01) * fraction_x
        return (
            _clamp01(lower_source + (upper_source - lower_source) * fraction_y),
            _clamp01(
                lower_retention
                + (upper_retention - lower_retention) * fraction_y
            ),
        )

    # ------------------------------------------------------------------
    # Wind
    # ------------------------------------------------------------------
    def _height(self, x: float, y: float) -> float:
        """Use the elevation source's height-only fast path when available."""
        fast = getattr(self._elevation, "elevation", None)
        if callable(fast):
            return float(fast(x, y))
        return float(self._elevation.sample(x, y).elevation)

    def _raw_wind_direction(self, x: float, y: float) -> tuple[float, float] | None:
        """Unit uphill gradient across a broad radius, or ``None`` if flat."""

        radius = WIND_GRADIENT_RADIUS
        east = self._height(x + radius, y)
        west = self._height(x - radius, y)
        south = self._height(x, y + radius)
        north = self._height(x, y - radius)
        gradient_x = east - west
        gradient_y = south - north
        length = math.hypot(gradient_x, gradient_y)
        if length <= WIND_GRADIENT_EPSILON:
            return None
        return gradient_x / length, gradient_y / length

    def _wind_node(
        self, index_x: int, index_y: int
    ) -> tuple[float, float] | None:
        key = (index_x, index_y)
        if key in self._wind_lattice:
            return self._wind_lattice[key]
        value = self._raw_wind_direction(
            index_x * WIND_LATTICE_STEP, index_y * WIND_LATTICE_STEP
        )
        self._wind_lattice[key] = value
        return value

    def _wind_direction(self, x: float, y: float) -> tuple[float, float] | None:
        """Interpolated broad wind direction on a fixed world-aligned lattice.

        The underlying gradient is a function of a 1024-cell broad difference;
        evaluating it on a 64-cell lattice and interpolating its vector avoids
        four far-field elevation samples for every integrity point.  The
        lattice is independent of chunk boundaries and generated terrain.
        """
        index_x, fraction_x = _lattice_position(x, WIND_LATTICE_STEP)
        index_y, fraction_y = _lattice_position(y, WIND_LATTICE_STEP)
        corners = (
            self._wind_node(index_x, index_y),
            self._wind_node(index_x + 1, index_y),
            self._wind_node(index_x, index_y + 1),
            self._wind_node(index_x + 1, index_y + 1),
        )
        if all(corner is None for corner in corners):
            return None
        vectors = tuple(corner or (0.0, 0.0) for corner in corners)
        lower_x = vectors[0][0] + (vectors[1][0] - vectors[0][0]) * fraction_x
        lower_y = vectors[0][1] + (vectors[1][1] - vectors[0][1]) * fraction_x
        upper_x = vectors[2][0] + (vectors[3][0] - vectors[2][0]) * fraction_x
        upper_y = vectors[2][1] + (vectors[3][1] - vectors[2][1]) * fraction_x
        wind_x = lower_x + (upper_x - lower_x) * fraction_y
        wind_y = lower_y + (upper_y - lower_y) * fraction_y
        length = math.hypot(wind_x, wind_y)
        if length <= WIND_GRADIENT_EPSILON:
            return None
        return wind_x / length, wind_y / length

    # ------------------------------------------------------------------
    # Humidity
    # ------------------------------------------------------------------
    def _humidity(
        self, x: int | float, y: int | float, local_elevation: float
    ) -> float:
        if local_elevation < 0.0:
            return OCEAN_HUMIDITY

        index_x, fraction_x = _lattice_position(x)
        index_y, fraction_y = _lattice_position(y)
        h00 = self._coarse_humidity(index_x, index_y)
        h10 = self._coarse_humidity(index_x + 1, index_y)
        h01 = self._coarse_humidity(index_x, index_y + 1)
        h11 = self._coarse_humidity(index_x + 1, index_y + 1)
        lower = h00 + (h10 - h00) * fraction_x
        upper = h01 + (h11 - h01) * fraction_x
        return _clamp01(lower + (upper - lower) * fraction_y)

    def _coarse_humidity(self, index_x: int, index_y: int) -> float:
        """Memoised humidity at one lattice point (pure cache)."""

        key = (index_x, index_y)
        cached = self._humidity_lattice.get(key)
        if cached is not None:
            return cached
        value = self._trace_humidity(
            index_x * HUMIDITY_LATTICE_STEP,
            index_y * HUMIDITY_LATTICE_STEP,
        )
        self._humidity_lattice[key] = value
        return value

    def _trace_humidity(self, x: float, y: float) -> float:
        """Backward-trace humidity from one point to the sea, if reachable."""

        elevation = self._height(x, y)
        if elevation < 0.0:
            return OCEAN_HUMIDITY

        loss = 0.0
        travelled = 0.0
        for _ in range(HUMIDITY_MAX_STEPS):
            direction = self._wind_direction(x, y)
            if direction is None:
                # A stationary point cannot backtrack to its moisture source.
                return HUMIDITY_DRY_FALLBACK

            remaining = HUMIDITY_MAX_DISTANCE - travelled
            if remaining <= 0.0:
                break
            step = min(HUMIDITY_TRACE_STEP, remaining)
            next_x = x - direction[0] * step
            next_y = y - direction[1] * step
            next_elevation = self._height(next_x, next_y)

            loss += HUMIDITY_DISTANCE_DECAY * step
            if next_elevation < 0.0:
                # The air entered the land at this ocean point with humidity 1.
                return _clamp01(1.0 - loss)
            if elevation > next_elevation:
                # Backward downhill is forward climb, so rain out here.
                loss += HUMIDITY_OROGRAPHIC_LOSS * (elevation - next_elevation)
            if loss >= 1.0:
                return 0.0

            x = next_x
            y = next_y
            elevation = next_elevation
            travelled += step

        # No ocean inside the step/distance bound: the documented dry fallback.
        return HUMIDITY_DRY_FALLBACK


__all__ = [
    "ClimateField",
    "ClimateSample",
    "ElevationSample",
    "ElevationSource",
    "FLOW_RETENTION_DRY_LOSS",
    "HUMIDITY_DRY_FALLBACK",
    "HUMIDITY_DISTANCE_DECAY",
    "HUMIDITY_LATTICE_STEP",
    "HUMIDITY_MAX_DISTANCE",
    "HUMIDITY_MAX_STEPS",
    "HUMIDITY_OROGRAPHIC_LOSS",
    "HUMIDITY_TRACE_STEP",
    "LAPSE_MAX",
    "LAPSE_SCALE",
    "OCEAN_HUMIDITY",
    "POLAR_FLOOR_TEMPERATURE",
    "POLAR_START",
    "SOURCE_LATTICE_STEP",
    "SOURCE_TEMPERATURE_LOSS",
    "TROPICAL_HALF_WIDTH",
    "TROPICAL_TEMPERATURE",
    "WIND_BLOCKING_STRENGTH",
    "WIND_GRADIENT_EPSILON",
    "WIND_GRADIENT_RADIUS",
]
