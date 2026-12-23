"""Immutable output of the causal world-field graph."""

from __future__ import annotations

import math
from dataclasses import dataclass

FIELD_NAMES = (
    "elevation",
    "slope",
    "temperature",
    "humidity",
    "flow",
    "wind_x",
    "wind_y",
    "solar_energy",
)


@dataclass(frozen=True, slots=True)
class FieldSample:
    """One cell's derived fields.

    ``elevation`` is signed (sea level is zero).  ``slope``, ``temperature``,
    ``humidity`` and ``flow`` are normalised to ``0..1``.  Wind is a
    normalised vector.  ``flow`` is the climate-sourced D8 discharge field.
    ``solar_energy`` is the climatological annual-mean clear-sky daily
    insolation in kWh/m^2/day.  It is appended with a default of zero so
    positional construction written before the field existed stays valid.
    """

    elevation: float
    slope: float
    temperature: float
    humidity: float
    flow: float
    wind_x: float
    wind_y: float
    solar_energy: float = 0.0

    def __post_init__(self) -> None:
        values = (
            self.elevation,
            self.slope,
            self.temperature,
            self.humidity,
            self.flow,
            self.wind_x,
            self.wind_y,
            self.solar_energy,
        )
        for name, value in zip(FIELD_NAMES, values):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"field {name!r} must be a number")
            if not math.isfinite(float(value)):
                raise ValueError(f"field {name!r} must be finite")
        if not 0.0 <= self.slope <= 1.0:
            raise ValueError("field 'slope' must be between 0 and 1")
        if not 0.0 <= self.temperature <= 1.0:
            raise ValueError("field 'temperature' must be between 0 and 1")
        if not 0.0 <= self.humidity <= 1.0:
            raise ValueError("field 'humidity' must be between 0 and 1")
        if not 0.0 <= self.flow <= 1.0:
            raise ValueError("field 'flow' must be between 0 and 1")
        if abs(self.wind_x) > 1.0 or abs(self.wind_y) > 1.0:
            raise ValueError("wind vector components must be between -1 and 1")
        if self.solar_energy < 0.0:
            raise ValueError("field 'solar_energy' must be non-negative")

    def value(self, name: str) -> float:
        if name not in FIELD_NAMES:
            raise KeyError(f"unknown field {name!r}")
        return float(getattr(self, name))


__all__ = ["FIELD_NAMES", "FieldSample"]
