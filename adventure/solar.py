"""Latitude- and season-aware local solar time and daylight for Windless Land.

This module is stdlib-only and deliberately stateless.  Local solar time is a
pure function of the server snapshot's absolute ``epoch`` (unix seconds, the
ecology clock's time base) and a world column ``x``::

    phase = ((epoch / SOLAR_DAY_SECONDS)
             + (x / LONGITUDE_PERIOD_CELLS)) % 1.0

Phase 0 is local midnight and 0.5 local noon.  Eastward (higher ``x``) is later
in the day, and longitude wraps after ``LONGITUDE_PERIOD_CELLS`` columns.  The
longitude/local-time convention is unchanged by latitude and season.

Sun elevation uses the real solar-geometry identity::

    sin(elevation) = sin(lat) * sin(decl)
                     + cos(lat) * cos(decl) * cos(H)
    H = tau * (phase - 0.5)
    decl = asin(sin(AXIAL_TILT_DEGREES) * sin(season_angle))
    season_angle = tau * (epoch / SOLAR_YEAR_SECONDS) % tau

``latitude_degrees`` is the signed world latitude of the sample (north
positive; see
:meth:`adventure.terrain.fields.latitude.LatitudeLayout.latitude_degrees_at`).
``AXIAL_TILT_DEGREES`` is 23.44 degrees.  The game-scaled year preserves the
Earth day/year ratio: ``SOLAR_YEAR_DAYS`` = 365.2422 solar days of
``SOLAR_DAY_SECONDS``.  ``epoch = 0`` is the northern spring equinox, so the
season is purely derived from ``epoch`` and is not aligned to a real Gregorian
calendar.  There is no per-world or persisted season state.

Daylight still smoothsteps on sun elevation in +/- ``TWILIGHT_ELEVATION``:
``period`` is ``night`` at or below -0.12, ``day`` at or above +0.12 and
``twilight`` in between.  ``day_length_hours`` and the local sunrise/sunset
hours use geometric horizon crossings (sun elevation 0 degrees); polar day and
polar night report 24 or 0 hours with ``None`` sunrise/sunset.  The degenerate
exact-pole equinox keeps the 12-hour limit of the horizon-crossing formula.

A :class:`SolarSnapshot` is a frozen, validated sample at one epoch, x and
latitude.  It can be resampled at another x (:meth:`SolarSnapshot.sample_at`,
same epoch and latitude), advanced in time (:meth:`SolarSnapshot.advance`,
re-deriving declination and daylight at the new epoch), and converted to / from
the JSON and MessagePack-friendly API payload.  The API payload has exactly
these string keys: ``epoch``, ``x``, ``latitudeDegrees``, ``longitudeDegrees``,
``longitudePeriodCells``, ``dayLengthSeconds``, ``phase``, ``localHour``,
``localClock``, ``sunElevation``, ``daylight``, ``period``,
``seasonAngleDegrees``, ``declinationDegrees``, ``dayLengthHours``,
``sunriseLocalHour`` and ``sunsetLocalHour``.  ``dayLengthSeconds`` is the
constant length of a full solar day cycle; ``dayLengthHours`` is the daylight
duration for this latitude and season.

Climatological insolation
    :func:`annual_mean_clear_sky_insolation` provides the annual-mean
    clear-sky (top-of-atmosphere) daily insolation in kWh/m^2/day from the same
    axial-tilt and declination geometry.  It integrates the analytic daily
    hour-angle result over a full season cycle and is independent of epoch,
    longitude and current season.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Game-scale length of one full day/night cycle in real seconds (24 minutes).
SOLAR_DAY_SECONDS = 24 * 60.0
#: Game-scaled seasonal year in solar days; preserves the Earth day/year ratio.
SOLAR_YEAR_DAYS = 365.2422
#: One full seasonal cycle in real seconds (SOLAR_YEAR_DAYS * SOLAR_DAY_SECONDS).
SOLAR_YEAR_SECONDS = SOLAR_DAY_SECONDS * SOLAR_YEAR_DAYS
#: Earth's axial obliquity; sets the maximum solar declination (+/- degrees).
AXIAL_TILT_DEGREES = 23.44
#: Total solar irradiance at one astronomical unit, in W/m^2.  This is the
#: clear-sky (top-of-atmosphere, no cloud/aerosol/albedo attenuation) reference
#: used by the climatological annual insolation helper below.
SOLAR_CONSTANT_W_PER_M2 = 1361.0
#: Season samples used by the annual insolation quadrature.  The helper is
#: cached per world row by the climate field, so this is never evaluated once
#: per terrain pixel.
ANNUAL_INSOLATION_SAMPLES = 180
#: One macro-region column (1024 cells) is 15 degrees / one solar hour.
CELLS_PER_SOLAR_HOUR = 1024.0
#: 24 solar hours of longitude, after which local solar time repeats.
LONGITUDE_PERIOD_CELLS = 24 * 1024.0
#: Sun elevation band over which daylight smoothsteps between night and day.
TWILIGHT_ELEVATION = 0.12

_SOLAR_PERIODS = ("night", "twilight", "day")
_PAYLOAD_KEYS = (
    "epoch",
    "x",
    "latitudeDegrees",
    "longitudeDegrees",
    "longitudePeriodCells",
    "dayLengthSeconds",
    "phase",
    "localHour",
    "localClock",
    "sunElevation",
    "daylight",
    "period",
    "seasonAngleDegrees",
    "declinationDegrees",
    "dayLengthHours",
    "sunriseLocalHour",
    "sunsetLocalHour",
)
_OPTIONAL_NUMBER_KEYS = ("sunriseLocalHour", "sunsetLocalHour")


def _number(value: Any, label: str) -> float:
    """Return a finite float, rejecting booleans and non-numeric values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    return number


def _wrap_unit(value: float) -> float:
    """Wrap to [0, 1), treating floating-point edge spill as zero."""
    wrapped = value % 1.0
    if wrapped < 0.0 or wrapped >= 1.0:
        return 0.0
    return 0.0 if wrapped == 0.0 else wrapped


def _wrap_angle(value: float) -> float:
    """Wrap to [0, tau), treating floating-point edge spill as zero."""
    wrapped = value % math.tau
    if wrapped < 0.0 or wrapped >= math.tau:
        return 0.0
    return 0.0 if wrapped == 0.0 else wrapped


def local_phase(epoch: float, x: float) -> float:
    """Return local solar phase in [0, 1) for world column ``x`` at ``epoch``."""
    return _wrap_unit(
        float(epoch) / SOLAR_DAY_SECONDS + float(x) / LONGITUDE_PERIOD_CELLS
    )


def longitude_degrees(x: float) -> float:
    """Return the wrapped longitude in [0, 360) for world column ``x``."""
    fraction = _wrap_unit(float(x) / LONGITUDE_PERIOD_CELLS)
    degrees = fraction * 360.0
    if degrees < 0.0 or degrees >= 360.0:
        return 0.0
    return 0.0 if degrees == 0.0 else degrees


def season_angle(epoch: float) -> float:
    """Return the season angle in [0, tau); 0 is northern spring equinox.

    The angle advances uniformly with the game-scaled ``epoch`` and repeats
    every ``SOLAR_YEAR_SECONDS``; it is never stored in a world or save.
    """
    return _wrap_angle(float(epoch) / SOLAR_YEAR_SECONDS * math.tau)


def solar_declination(epoch: float) -> float:
    """Return solar declination in degrees for ``epoch``.

    ``declination = asin(sin(obliquity) * sin(season_angle))``; the result is
    always within +/- ``AXIAL_TILT_DEGREES``.  Positive declination means the
    sun is over the northern hemisphere (northern summer half of the year).
    """
    obliquity = math.radians(AXIAL_TILT_DEGREES)
    return math.degrees(
        math.asin(math.sin(obliquity) * math.sin(season_angle(epoch)))
    )


def sun_elevation(
    phase: float,
    latitude_degrees: float = 0.0,
    declination_degrees: float = 0.0,
) -> float:
    """Return the sine of solar elevation ("sun altitude") at local ``phase``.

    ``sin(elevation) = sin(lat) * sin(decl)
    + cos(lat) * cos(decl) * cos(2*pi*(phase - 0.5))``.  Latitude is
    north-positive; declination is the sun's angle north of the celestial
    equator.  At latitude 0 and declination 0 this reduces to the
    longitude-only ``sin(tau * (phase - 0.25))``.  The result is in [-1, 1]:
    -1 is sun straight below (midnight at the equator), +1 straight overhead
    (noon at the equator).
    """
    latitude = math.radians(float(latitude_degrees))
    declination = math.radians(float(declination_degrees))
    hour_angle = math.tau * ((float(phase) % 1.0) - 0.5)
    sine = (
        math.sin(latitude) * math.sin(declination)
        + math.cos(latitude) * math.cos(declination) * math.cos(hour_angle)
    )
    return max(-1.0, min(1.0, sine))


def daylight_from_elevation(elevation: float) -> float:
    """Smoothstep daylight in [0, 1]; 0 below -0.12, 1 above +0.12."""
    elevation = float(elevation)
    if elevation <= -TWILIGHT_ELEVATION:
        return 0.0
    if elevation >= TWILIGHT_ELEVATION:
        return 1.0
    amount = (elevation + TWILIGHT_ELEVATION) / (2.0 * TWILIGHT_ELEVATION)
    return amount * amount * (3.0 - 2.0 * amount)


def period_from_elevation(elevation: float) -> str:
    """Return ``night``, ``twilight`` or ``day`` for a sun elevation."""
    elevation = float(elevation)
    if elevation <= -TWILIGHT_ELEVATION:
        return "night"
    if elevation >= TWILIGHT_ELEVATION:
        return "day"
    return "twilight"


def local_hour_from_phase(phase: float) -> float:
    """Return local solar hour in [0, 24) for a phase."""
    hour = (float(phase) % 1.0) * 24.0
    hour %= 24.0
    if hour < 0.0 or hour >= 24.0:
        return 0.0
    return 0.0 if hour == 0.0 else hour


def format_local_clock(hour: float) -> str:
    """Format a local hour as a floor-to-minute 24h ``HH:MM`` string."""
    wrapped = float(hour) % 24.0
    if wrapped < 0.0 or wrapped >= 24.0:
        wrapped = 0.0
    minutes = int(math.floor(wrapped * 60.0)) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _daylight_window(
    latitude_degrees: float, declination_degrees: float
) -> tuple[float, float | None, float | None]:
    """Return ``(day_length_hours, sunrise, sunset)`` at geometric sunrise.

    Sunrise/sunset are the two local solar hours where the sun's elevation is
    0 degrees (the geometric horizon), symmetric around local noon.  Very high
    latitudes can have no crossing: polar day returns 24 hours and polar night
    0 hours, both with ``None`` sunrise/sunset.  The exact pole at the equinox
    is degenerate (sun on the horizon all day) and keeps the 12-hour limiting
    value with sunrise 06:00 and sunset 18:00.
    """
    latitude = math.radians(float(latitude_degrees))
    declination = math.radians(float(declination_degrees))
    constant = math.sin(latitude) * math.sin(declination)
    amplitude = math.cos(latitude) * math.cos(declination)
    if amplitude > 1e-15:
        cos_hour_angle = -constant / amplitude
        if cos_hour_angle <= -1.0:
            return 24.0, None, None
        if cos_hour_angle >= 1.0:
            return 0.0, None, None
        hour_angle = math.acos(cos_hour_angle)
        hours = 24.0 * hour_angle / math.pi
        return hours, 12.0 - hours / 2.0, 12.0 + hours / 2.0
    # No hour-angle variation (exact pole): elevation is constant all day.
    if constant > 0.0:
        return 24.0, None, None
    if constant < 0.0:
        return 0.0, None, None
    return 12.0, 6.0, 18.0


def day_length_hours(latitude_degrees: float, declination_degrees: float) -> float:
    """Return daylight hours in [0, 24] between geometric horizon crossings."""
    return _daylight_window(latitude_degrees, declination_degrees)[0]


def sunrise_sunset_local_hours(
    latitude_degrees: float, declination_degrees: float
) -> tuple[float | None, float | None]:
    """Return local solar sunrise/sunset hours, or ``(None, None)`` if polar.

    Crossings are where the sun's elevation is 0 degrees, not the +/-0.12
    smoothstep band used by ``daylight`` and ``period``.  A 24-hour day has no
    rising or setting sun and therefore reports ``None`` for both.
    """
    _, sunrise, sunset = _daylight_window(latitude_degrees, declination_degrees)
    return sunrise, sunset


@dataclass(frozen=True, slots=True)
class SolarSnapshot:
    """Frozen sample of local solar conditions at one epoch, column and latitude.

    Only ``epoch``, ``x`` and ``latitude_degrees`` are stored; every other
    value is derived with pure functions, so a snapshot can never drift into an
    inconsistent cached state.  ``epoch`` is the server snapshot's absolute
    time base (unix seconds), not a persisted save field.  ``latitude_degrees``
    is north-positive in [-90, 90]; all other season values come from
    ``epoch``.  Latitude belongs to the location, so :meth:`sample_at` keeps it
    while :meth:`advance` re-derives the season at the new epoch.
    """

    epoch: float
    x: float
    latitude_degrees: float = 0.0

    def __post_init__(self) -> None:
        epoch = _number(self.epoch, "epoch")
        x = self.x
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise ValueError("x must be a finite number")
        if not math.isfinite(float(x)):
            raise ValueError("x must be a finite number")
        latitude = _number(self.latitude_degrees, "latitudeDegrees")
        if latitude < -90.0 or latitude > 90.0:
            raise ValueError("latitudeDegrees must be within [-90, 90]")
        object.__setattr__(self, "epoch", epoch)
        # Preserve integer cells as ints so the API payload stays compact and
        # JSON round-trips do not turn actor columns into floats.
        if not isinstance(x, int):
            object.__setattr__(self, "x", float(x))
        object.__setattr__(self, "latitude_degrees", latitude)

    @classmethod
    def sample(
        cls, epoch: float, x: float, latitude_degrees: float = 0.0
    ) -> "SolarSnapshot":
        """Return a fresh snapshot for ``x`` and a latitude at ``epoch``.

        ``latitude_degrees`` defaults to 0 (the equator) for pure
        longitude-only sampling; :class:`adventure.world.World` always passes
        the latitude derived from its seeded layout and the actor's row.
        """
        return cls(epoch=epoch, x=x, latitude_degrees=latitude_degrees)

    @property
    def day_length_seconds(self) -> float:
        return SOLAR_DAY_SECONDS

    @property
    def longitude_period_cells(self) -> float:
        return LONGITUDE_PERIOD_CELLS

    @property
    def longitude_degrees(self) -> float:
        return longitude_degrees(self.x)

    @property
    def phase(self) -> float:
        return local_phase(self.epoch, self.x)

    @property
    def local_hour(self) -> float:
        return local_hour_from_phase(self.phase)

    @property
    def local_clock(self) -> str:
        return format_local_clock(self.local_hour)

    @property
    def season_angle(self) -> float:
        return season_angle(self.epoch)

    @property
    def season_angle_degrees(self) -> float:
        return math.degrees(self.season_angle)

    @property
    def declination_degrees(self) -> float:
        return solar_declination(self.epoch)

    @property
    def sun_elevation(self) -> float:
        return sun_elevation(
            self.phase, self.latitude_degrees, self.declination_degrees
        )

    @property
    def daylight(self) -> float:
        return daylight_from_elevation(self.sun_elevation)

    @property
    def period(self) -> str:
        return period_from_elevation(self.sun_elevation)

    @property
    def day_length_hours(self) -> float:
        return day_length_hours(self.latitude_degrees, self.declination_degrees)

    @property
    def sunrise_local_hour(self) -> float | None:
        sunrise, _ = sunrise_sunset_local_hours(
            self.latitude_degrees, self.declination_degrees
        )
        return sunrise

    @property
    def sunset_local_hour(self) -> float | None:
        _, sunset = sunrise_sunset_local_hours(
            self.latitude_degrees, self.declination_degrees
        )
        return sunset

    def sample_at(self, x: float) -> "SolarSnapshot":
        """Return a snapshot for another world column at this epoch/latitude."""
        return SolarSnapshot.sample(self.epoch, x, self.latitude_degrees)

    def advance(self, seconds: float) -> "SolarSnapshot":
        """Return a snapshot at this column ``seconds`` later (negative allowed)."""
        return SolarSnapshot.sample(
            self.epoch + _number(seconds, "seconds"), self.x, self.latitude_degrees
        )

    def to_payload(self) -> dict[str, Any]:
        """Return the exact string-key API payload for this snapshot."""
        return {
            "epoch": self.epoch,
            "x": self.x,
            "latitudeDegrees": self.latitude_degrees,
            "longitudeDegrees": self.longitude_degrees,
            "longitudePeriodCells": self.longitude_period_cells,
            "dayLengthSeconds": self.day_length_seconds,
            "phase": self.phase,
            "localHour": self.local_hour,
            "localClock": self.local_clock,
            "sunElevation": self.sun_elevation,
            "daylight": self.daylight,
            "period": self.period,
            "seasonAngleDegrees": self.season_angle_degrees,
            "declinationDegrees": self.declination_degrees,
            "dayLengthHours": self.day_length_hours,
            "sunriseLocalHour": self.sunrise_local_hour,
            "sunsetLocalHour": self.sunset_local_hour,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "SolarSnapshot | None":
        """Parse a solar payload, returning ``None`` when it is absent or invalid.

        This is intentionally robust for view decoding: a missing, truncated or
        inconsistent optional ``solar`` object must not break a normal view.
        Unknown extra keys are ignored, but every documented key is required
        and the derived values must agree with the recalculated epoch/x/latitude
        sample.  ``sunriseLocalHour``/``sunsetLocalHour`` must be ``None``
        exactly when this latitude/season has polar day or night, and finite
        numbers otherwise.
        """
        if not isinstance(payload, Mapping):
            return None
        try:
            if any(key not in payload for key in _PAYLOAD_KEYS):
                return None
            snapshot = cls(
                epoch=payload["epoch"],
                x=payload["x"],
                latitude_degrees=payload["latitudeDegrees"],
            )
            expected = snapshot.to_payload()
            clock = payload["localClock"]
            if not isinstance(clock, str) or clock != expected["localClock"]:
                return None
            period = payload["period"]
            if not isinstance(period, str) or period not in _SOLAR_PERIODS:
                return None
            if period != expected["period"]:
                return None
            for key in _OPTIONAL_NUMBER_KEYS:
                value = payload[key]
                ideal = expected[key]
                if ideal is None:
                    if value is not None:
                        return None
                    continue
                if value is None:
                    return None
                if not math.isclose(
                    _number(value, key),
                    float(ideal),
                    rel_tol=1e-9,
                    abs_tol=1e-9,
                ):
                    return None
            for key in _PAYLOAD_KEYS:
                if key in ("epoch", "x", "localClock", "period"):
                    continue
                if key in _OPTIONAL_NUMBER_KEYS:
                    continue
                value = _number(payload[key], key)
                if not math.isclose(
                    value,
                    float(expected[key]),
                    rel_tol=1e-9,
                    abs_tol=1e-9,
                ):
                    return None
            return snapshot
        except (TypeError, ValueError, OverflowError):
            return None


def daylight_at(snapshot: SolarSnapshot | None, x: float) -> float:
    """Return smooth daylight at arbitrary column ``x`` for a snapshot's epoch.

    Resampling keeps the snapshot's latitude, so every column of a gradient
    sees the same season and latitude.  Without a solar snapshot there is no
    tint information, so this reports full daylight (1.0) and callers draw no
    night tint.
    """
    if not isinstance(snapshot, SolarSnapshot):
        return 1.0
    return snapshot.sample_at(x).daylight


def _daily_clear_sky_insolation_kwh(
    latitude_radians: float, declination_radians: float
) -> float:
    """Daily mean horizontal clear-sky insolation, in kWh/m^2/day.

    This is the top-of-atmosphere shortwave flux integrated over one solar day
    using the same ``sin(elev) = sin(lat) sin(decl) + cos(lat) cos(decl) cos(H)``
    geometry as :func:`sun_elevation`.  The integral is analytic in hour angle:
    with the sunrise hour angle ``H0`` it is

    ``S0 * 24 / (pi * 1000) * (H0 sin(lat) sin(decl)
    + cos(lat) cos(decl) sin(H0))``

    with ``H0 = acos(-tan(lat) tan(decl))``.  Polar day uses ``H0 = pi`` and
    polar night ``H0 = 0``.  No clouds, atmosphere or surface albedo are
    applied; the clear-sky value is the geometric upper bound.
    """

    sin_latitude = math.sin(latitude_radians)
    cos_latitude = math.cos(latitude_radians)
    sin_declination = math.sin(declination_radians)
    cos_declination = math.cos(declination_radians)
    if abs(cos_latitude) <= 1e-12:
        # Exact pole: elevation is constant over a day.  The equinox measure
        # zero case is harmless in the annual average.
        horizon = (
            math.pi if sin_latitude * sin_declination > 0.0 else 0.0
        )
    else:
        cosine = (
            -sin_latitude * sin_declination
            / (cos_latitude * cos_declination)
        )
        if cosine <= -1.0:
            horizon = math.pi
        elif cosine >= 1.0:
            horizon = 0.0
        else:
            horizon = math.acos(cosine)
    daily = (
        SOLAR_CONSTANT_W_PER_M2
        * 24.0
        / (math.pi * 1000.0)
        * (
            horizon * sin_latitude * sin_declination
            + cos_latitude * cos_declination * math.sin(horizon)
        )
    )
    return max(0.0, daily)


def annual_mean_clear_sky_insolation(
    latitude_degrees: float, *, samples: int = ANNUAL_INSOLATION_SAMPLES
) -> float:
    """Return climatological annual-mean clear-sky daily insolation.

    The result is in **kWh/m^2/day** and is independent of epoch, season and
    longitude.  It averages the analytic daily mean of
    :func:`_daily_clear_sky_insolation_kwh` over a full seasonal cycle using
    the existing axial tilt and declination identity
    ``decl = asin(sin(obliquity) * sin(season_angle))``.  ``samples`` is the
    deterministic midpoint quadrature size over that cycle (default 180); it is
    only an accuracy parameter and is not time- or seed-dependent.
    """

    latitude = _number(latitude_degrees, "latitudeDegrees")
    if latitude < -90.0 or latitude > 90.0:
        raise ValueError("latitudeDegrees must be within [-90, 90]")
    if isinstance(samples, bool) or not isinstance(samples, int) or samples <= 0:
        raise ValueError("samples must be a positive integer")
    latitude_radians = math.radians(latitude)
    obliquity = math.radians(AXIAL_TILT_DEGREES)
    total = 0.0
    for index in range(samples):
        season = math.tau * (index + 0.5) / samples
        declination = math.asin(math.sin(obliquity) * math.sin(season))
        total += _daily_clear_sky_insolation_kwh(
            latitude_radians, declination
        )
    return total / samples
