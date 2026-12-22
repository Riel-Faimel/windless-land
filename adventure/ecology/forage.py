"""Finite regional forage fields with logistic regeneration and consumption.

P0's aggregate grass update is::

    G += g * G_max * (1 - G / G_max) * dt - consumption

The field is deliberately regional (one aggregate per producer species and
local/macro region), not per cell and not per agent.  ``consume`` is the P5
feeding hook; P2 exposes it without running the full energy/reproduction
cycle.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _nonnegative(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if number < 0.0:
        raise ValueError(f"{label} must be non-negative")
    return number


@dataclass(slots=True)
class ForageField:
    """One producer guild's finite standing biomass inside one region."""

    key: str
    g_max: float
    biomass: float
    regeneration_rate: float

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key:
            raise ValueError("forage key must be a non-empty string")
        g_max = _nonnegative(self.g_max, "forage g_max")
        biomass = _nonnegative(self.biomass, "forage biomass")
        regeneration_rate = _nonnegative(
            self.regeneration_rate, "forage regeneration_rate"
        )
        self.g_max = g_max
        self.biomass = min(biomass, g_max) if g_max > 0.0 else 0.0
        self.regeneration_rate = regeneration_rate

    @property
    def max_biomass(self) -> float:
        return self.g_max

    @property
    def production_per_day(self) -> float:
        """Maximum daily production at the current depletion (P0 formula)."""
        if self.g_max <= 0.0:
            return 0.0
        self._validate_biomass()
        return self.regeneration_rate * self.g_max * (
            1.0 - self.biomass / self.g_max
        )

    def _validate_biomass(self) -> None:
        if self.biomass < 0.0:
            self.biomass = 0.0
        if self.biomass > self.g_max:
            self.biomass = self.g_max

    def regrow(self, days: float) -> float:
        """Apply the P0 aggregate regeneration for *days* days.

        Returns the signed biomass change.  Regeneration is bounded by
        ``G_max``; consumption is applied separately through :meth:`consume`.
        """
        if isinstance(days, bool) or not isinstance(days, (int, float)):
            raise ValueError("forage days must be a number")
        day_count = float(days)
        if not math.isfinite(day_count) or day_count <= 0.0 or self.g_max <= 0.0:
            return 0.0
        self._validate_biomass()
        before = self.biomass
        delta = (
            self.regeneration_rate
            * self.g_max
            * (1.0 - self.biomass / self.g_max)
            * day_count
        )
        self.biomass = min(self.g_max, max(0.0, self.biomass + delta))
        return self.biomass - before

    def consume(self, amount: float) -> float:
        """Remove up to *amount* biomass; return what was actually consumed."""
        requested = _finite_number(amount, "forage consumption")
        if requested < 0.0:
            raise ValueError("forage consumption must be non-negative")
        taken = min(self.biomass, requested)
        self.biomass -= taken
        if self.g_max > 0.0:
            self.biomass = min(self.g_max, max(0.0, self.biomass))
        else:
            self.biomass = 0.0
        return taken

    def to_payload(self) -> dict[str, Any]:
        return {
            "gMax": self.g_max,
            "biomass": self.biomass,
            "regenerationRate": self.regeneration_rate,
        }

    @classmethod
    def from_payload(cls, key: str, payload: Any) -> "ForageField":
        if not isinstance(payload, dict):
            raise ValueError(f"forage field {key!r} payload must be an object")
        required = {"gMax", "biomass", "regenerationRate"}
        missing = sorted(required - set(payload))
        if missing:
            raise ValueError(
                f"forage field {key!r} missing fields: {', '.join(missing)}"
            )
        return cls(
            key=key,
            g_max=payload["gMax"],
            biomass=payload["biomass"],
            regeneration_rate=payload["regenerationRate"],
        )


__all__ = ["ForageField"]
