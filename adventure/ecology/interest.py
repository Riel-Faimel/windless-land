"""Active-interest union, TTL and deterministic active-region cap for P2.

``view``/``observe`` rectangles register every local region they intersect.
Repeated requests refresh a region's TTL; different requests therefore form a
union of active local regions.  Expired regions are frozen.  When more than
the configured maximum are active, the least-recently-interested regions are
evicted deterministically (oldest interest first, then insertion sequence and
region key).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .core.region import LOCAL_REGION_SIZE, RegionKey

DEFAULT_INTEREST_TTL_SECONDS = 60.0
DEFAULT_MAX_ACTIVE_LOCAL_REGIONS = 16


def _positive_finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{label} must be finite and positive")
    return number


def _nonnegative_finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{label} must be finite and non-negative")
    return number


@dataclass(frozen=True, slots=True)
class InterestRecord:
    last_at: float
    sequence: int


class InterestTracker:
    """Tracks recent interest for local regions."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_INTEREST_TTL_SECONDS,
        max_active_local_regions: int = DEFAULT_MAX_ACTIVE_LOCAL_REGIONS,
    ) -> None:
        self._ttl_seconds = _positive_finite(ttl_seconds, "interest ttl_seconds")
        self._max_active = self._validate_max(max_active_local_regions)
        self._records: dict[RegionKey, InterestRecord] = {}
        self._sequence = 0
        self._evictions = 0

    @staticmethod
    def _validate_max(value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("max active local regions must be a positive integer")
        return value

    # -------------------------------------------------------------- configuration

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    @ttl_seconds.setter
    def ttl_seconds(self, value: object) -> None:
        self._ttl_seconds = _positive_finite(value, "interest ttl_seconds")

    @property
    def max_active_local_regions(self) -> int:
        return self._max_active

    @max_active_local_regions.setter
    def max_active_local_regions(self, value: object) -> None:
        self._max_active = self._validate_max(value)
        while len(self._records) > self._max_active:
            self._evict_oldest()

    # -------------------------------------------------------------- queries

    @staticmethod
    def _order(key: RegionKey) -> tuple[str, int, int]:
        return (key.scale, key.x, key.y)

    def active_keys(self, now: float) -> tuple[RegionKey, ...]:
        self.prune(now)
        return tuple(sorted(self._records, key=self._order))

    def records(self, now: float) -> dict[RegionKey, InterestRecord]:
        self.prune(now)
        return dict(self._records)

    def peek_active_keys(self, now: float) -> tuple[RegionKey, ...]:
        """Non-mutating active view for read-only diagnostics."""
        return tuple(
            sorted(
                (
                    key
                    for key, record in self._records.items()
                    if now < record.last_at + self._ttl_seconds
                ),
                key=self._order,
            )
        )

    def peek_records(self, now: float) -> dict[RegionKey, InterestRecord]:
        """Non-mutating snapshot of records alive at *now*."""
        return {
            key: record
            for key, record in self._records.items()
            if now < record.last_at + self._ttl_seconds
        }

    def is_active(self, key: RegionKey, now: float) -> bool:
        if self._records.get(key) is None:
            return False
        self.prune(now)
        return key in self._records

    def prune(self, now: float) -> tuple[RegionKey, ...]:
        """Remove expired interest records at *now* and return them."""
        removed: list[RegionKey] = []
        for key, record in list(self._records.items()):
            if now >= record.last_at + self._ttl_seconds:
                del self._records[key]
                removed.append(key)
        return tuple(sorted(removed, key=self._order))

    def _evict_oldest(self) -> RegionKey | None:
        if not self._records:
            return None
        oldest = min(
            self._records.items(),
            key=lambda item: (
                item[1].last_at,
                item[1].sequence,
                item[0].x,
                item[0].y,
            ),
        )[0]
        del self._records[oldest]
        self._evictions += 1
        return oldest

    @property
    def sequence(self) -> int:
        """Monotonic touch sequence, used for deterministic eviction order."""
        return self._sequence

    @property
    def evictions(self) -> int:
        """Total number of deterministic cap evictions (including restores)."""
        return self._evictions

    def clear(self) -> int:
        """Drop all records; return how many were present."""
        removed = len(self._records)
        self._records.clear()
        self._sequence = 0
        return removed

    def to_payload(self) -> dict[str, object]:
        """Serialize records and the cap/sequence needed for deterministic resume."""
        return {
            "ttlSeconds": self._ttl_seconds,
            "maxActiveLocalRegions": self._max_active,
            "sequence": self._sequence,
            "evictions": self._evictions,
            "records": [
                {
                    "x": key.x,
                    "y": key.y,
                    "lastAt": record.last_at,
                    "sequence": record.sequence,
                }
                for key, record in sorted(
                    self._records.items(), key=lambda item: self._order(item[0])
                )
            ],
        }

    def restore_payload(
        self, payload: object, *, now: float | None = None
    ) -> tuple[RegionKey, ...]:
        """Restore saved records and cap; optionally prune at *now*."""
        if not isinstance(payload, dict):
            raise ValueError("interest payload must be an object")
        required = {
            "ttlSeconds",
            "maxActiveLocalRegions",
            "sequence",
            "evictions",
            "records",
        }
        missing = sorted(required - set(payload))
        if missing:
            raise ValueError(
                f"interest payload missing fields: {', '.join(missing)}"
            )
        self._ttl_seconds = _positive_finite(
            payload["ttlSeconds"], "interest ttlSeconds"
        )
        self._max_active = self._validate_max(payload["maxActiveLocalRegions"])
        raw_sequence = payload["sequence"]
        if (
            isinstance(raw_sequence, bool)
            or not isinstance(raw_sequence, int)
            or raw_sequence < 0
        ):
            raise ValueError("interest sequence must be a non-negative integer")
        raw_evictions = payload["evictions"]
        if (
            isinstance(raw_evictions, bool)
            or not isinstance(raw_evictions, int)
            or raw_evictions < 0
        ):
            raise ValueError("interest evictions must be a non-negative integer")
        raw_records = payload["records"]
        if not isinstance(raw_records, list):
            raise ValueError("interest records must be a list")
        records: dict[RegionKey, InterestRecord] = {}
        max_seen_sequence = raw_sequence
        for item in raw_records:
            if not isinstance(item, dict):
                raise ValueError("interest record must be an object")
            x, y = item.get("x"), item.get("y")
            if (
                isinstance(x, bool)
                or not isinstance(x, int)
                or isinstance(y, bool)
                or not isinstance(y, int)
            ):
                raise ValueError("interest record x/y must be integers")
            last_at = _nonnegative_finite(
                item.get("lastAt"), "interest record lastAt"
            )
            record_sequence = item.get("sequence")
            if (
                isinstance(record_sequence, bool)
                or not isinstance(record_sequence, int)
                or record_sequence < 0
            ):
                raise ValueError("interest record sequence must be non-negative")
            key = RegionKey("local", x, y)
            if key in records:
                raise ValueError("duplicate interest record region")
            records[key] = InterestRecord(last_at, record_sequence)
            max_seen_sequence = max(max_seen_sequence, record_sequence)
        self._records = records
        self._sequence = max_seen_sequence
        self._evictions = raw_evictions
        while len(self._records) > self._max_active:
            self._evict_oldest()
        return self.prune(now) if now is not None else ()

    # -------------------------------------------------------------- updates

    def touch(self, keys: object, now: float) -> tuple[RegionKey, ...]:
        """Refresh *keys* at *now*; return the deterministic evicted keys."""
        if isinstance(keys, (str, bytes)):
            raise TypeError("interest keys must be an iterable of RegionKey")
        unique: set[RegionKey] = set()
        for key in keys:
            if not isinstance(key, RegionKey) or key.scale != "local":
                raise ValueError("interest records only accept local RegionKey values")
            unique.add(key)
        ordered = sorted(unique, key=self._order)
        for key in ordered:
            self._sequence += 1
            self._records[key] = InterestRecord(now, self._sequence)
        evicted: list[RegionKey] = []
        while len(self._records) > self._max_active:
            removed = self._evict_oldest()
            if removed is None:
                break
            evicted.append(removed)
        return tuple(evicted)

    def interest_rect_keys(
        self, x0: int, y0: int, x1: int, y1: int
    ) -> tuple[RegionKey, ...]:
        """Return all local regions intersecting an inclusive cell rectangle."""
        for label, value in (("x0", x0), ("y0", y0), ("x1", x1), ("y1", y1)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{label} must be an integer")
        if x1 < x0 or y1 < y0:
            raise ValueError("interest rectangle must not be inverted")
        rx0, ry0 = x0 // LOCAL_REGION_SIZE, y0 // LOCAL_REGION_SIZE
        rx1, ry1 = x1 // LOCAL_REGION_SIZE, y1 // LOCAL_REGION_SIZE
        return tuple(
            RegionKey("local", rx, ry)
            for ry in range(ry0, ry1 + 1)
            for rx in range(rx0, rx1 + 1)
        )


__all__ = [
    "DEFAULT_INTEREST_TTL_SECONDS",
    "DEFAULT_MAX_ACTIVE_LOCAL_REGIONS",
    "InterestRecord",
    "InterestTracker",
]
