"""Longitude-based local solar time and daylight for Windless Land.

This module is stdlib-only and deliberately stateless.  Local solar time is a
pure function of the server snapshot's absolute ``epoch`` (unix seconds, the
ecology clock's time base) and a world column ``x``::

    phase = ((epoch / SOLAR_DAY_SECONDS)
             + (x / LONGITUDE_PERIOD_CELLS)) % 1.0

Phase 0 is local midnight, 0.25 sunrise, 0.5 noon and 0.75 sunset.  Eastward
(higher ``x``) is later in the day, and longitude wraps after
``LONGITUDE_PERIOD_CELLS`` columns.  Time is identical for every ``y``.

The scale is a game-scale convention, not an Earth claim: one in-game day is
24 real minutes (accelerated for gameplay), one 1024-column macro-region
column is 15 degrees / one solar hour, and 24 such columns wrap the longitude
circle.  Nothing here is stored in a save and there is no per-world mutable
``is_day`` or phase field; callers derive a fresh snapshot for a request or a
position from the current server time.

A :class:`SolarSnapshot` is a frozen, validated sample at one epoch and x.  It
can be resampled at another x (:meth:`SolarSnapshot.sample_at`), advanced in
time (:meth:`SolarSnapshot.advance`), and converted to / from the JSON and
MessagePack-friendly API payload.  The API payload has exactly these string
keys: ``epoch``, ``x``, ``longitudeDegrees``, ``longitudePeriodCells``,
``dayLengthSeconds``, ``phase``, ``localHour``, ``localClock``,
``sunElevation``, ``daylight`` and ``period``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Game-scale length of one full day/night cycle in real seconds (24 minutes).
SOLAR_DAY_SECONDS = 24 * 60.0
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
    "longitudeDegrees",
    "longitudePeriodCells",
    "dayLengthSeconds",
    "phase",
    "localHour",
    "localClock",
    "sunElevation",
    "daylight",
    "period",
)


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


def sun_elevation(phase: float) -> float:
    """Return the sun elevation for ``phase``: -1 midnight .. +1 noon."""
    return math.sin(math.tau * (float(phase) - 0.25))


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


@dataclass(frozen=True, slots=True)
class SolarSnapshot:
    """Frozen sample of local solar conditions at one epoch and world column.

    Only ``epoch`` and ``x`` are stored; every other value is derived with pure
    functions, so a snapshot can never drift into an inconsistent cached state.
    ``epoch`` is the server snapshot's absolute time base (unix seconds), not a
    persisted save field.
    """

    epoch: float
    x: float

    def __post_init__(self) -> None:
        epoch = _number(self.epoch, "epoch")
        x = self.x
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise ValueError("x must be a finite number")
        if not math.isfinite(float(x)):
            raise ValueError("x must be a finite number")
        object.__setattr__(self, "epoch", epoch)
        # Preserve integer cells as ints so the API payload stays compact and
        # JSON round-trips do not turn actor columns into floats.
        if not isinstance(x, int):
            object.__setattr__(self, "x", float(x))

    @classmethod
    def sample(cls, epoch: float, x: float) -> "SolarSnapshot":
        """Return a fresh snapshot for ``x`` at absolute server time ``epoch``."""
        return cls(epoch=epoch, x=x)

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
    def sun_elevation(self) -> float:
        return sun_elevation(self.phase)

    @property
    def daylight(self) -> float:
        return daylight_from_elevation(self.sun_elevation)

    @property
    def period(self) -> str:
        return period_from_elevation(self.sun_elevation)

    def sample_at(self, x: float) -> "SolarSnapshot":
        """Return a snapshot for another world column at this same epoch."""
        return SolarSnapshot.sample(self.epoch, x)

    def advance(self, seconds: float) -> "SolarSnapshot":
        """Return a snapshot at this column ``seconds`` later (negative allowed)."""
        return SolarSnapshot.sample(self.epoch + _number(seconds, "seconds"), self.x)

    def to_payload(self) -> dict[str, Any]:
        """Return the exact string-key API payload for this snapshot."""
        return {
            "epoch": self.epoch,
            "x": self.x,
            "longitudeDegrees": self.longitude_degrees,
            "longitudePeriodCells": self.longitude_period_cells,
            "dayLengthSeconds": self.day_length_seconds,
            "phase": self.phase,
            "localHour": self.local_hour,
            "localClock": self.local_clock,
            "sunElevation": self.sun_elevation,
            "daylight": self.daylight,
            "period": self.period,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> "SolarSnapshot | None":
        """Parse a solar payload, returning ``None`` when it is absent or invalid.

        This is intentionally robust for view decoding: a missing, truncated or
        inconsistent optional ``solar`` object must not break a normal view.
        Unknown extra keys are ignored, but every documented key is required
        and the derived values must agree with the recalculated epoch/x sample.
        """
        if not isinstance(payload, Mapping):
            return None
        try:
            if any(key not in payload for key in _PAYLOAD_KEYS):
                return None
            snapshot = cls(epoch=payload["epoch"], x=payload["x"])
            expected = snapshot.to_payload()
            clock = payload["localClock"]
            if not isinstance(clock, str) or clock != expected["localClock"]:
                return None
            period = payload["period"]
            if not isinstance(period, str) or period not in _SOLAR_PERIODS:
                return None
            if period != expected["period"]:
                return None
            for key in _PAYLOAD_KEYS:
                if key in ("epoch", "x", "localClock", "period"):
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

    Without a solar snapshot there is no tint information, so this reports full
    daylight (1.0) and callers draw no night tint.
    """
    if not isinstance(snapshot, SolarSnapshot):
        return 1.0
    return snapshot.sample_at(x).daylight
