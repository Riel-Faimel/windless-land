"""Region keys and deterministic per-region random streams."""

from __future__ import annotations

from dataclasses import dataclass

from ...terrain.root.derive import SeedTree, unit_from_seed

LOCAL_REGION_SIZE = 256
MACRO_REGION_SIZE = 1024

SCALE_LOCAL = "local"
SCALE_MACRO = "macro"
SCALES = (SCALE_LOCAL, SCALE_MACRO)

_REGION_SIZES = {
    SCALE_LOCAL: LOCAL_REGION_SIZE,
    SCALE_MACRO: MACRO_REGION_SIZE,
}
_SCALE_IDS = {SCALE_LOCAL: 0, SCALE_MACRO: 1}
_STREAM_DOMAIN = "ecology-region-random:"


def _require_scale(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("region scale must be a string")
    if value not in SCALES:
        raise ValueError(f"unknown region scale {value!r}; expected one of {SCALES}")
    return value


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    return value


def _validate_stream(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("random stream must be a string")
    if value.strip() == "":
        raise ValueError("random stream must be a non-empty string")
    return value


@dataclass(frozen=True, slots=True)
class RegionKey:
    """One local (256-cell) or macro (1024-cell) square region.

    ``RegionKey.local(x, y)`` and :meth:`RegionKey.macro` take *cell*
    coordinates and use floor division, so negative cells map to the region
    containing them.  Direct construction takes region coordinates.
    """

    scale: str
    x: int
    y: int

    def __post_init__(self) -> None:
        scale = _require_scale(self.scale)
        x = _require_int(self.x, "region x")
        y = _require_int(self.y, "region y")
        object.__setattr__(self, "scale", scale)
        object.__setattr__(self, "x", x)
        object.__setattr__(self, "y", y)

    @classmethod
    def local(cls, cell_x: int, cell_y: int) -> "RegionKey":
        """Return the local region containing a cell."""
        return cls._from_cell(SCALE_LOCAL, cell_x, cell_y)

    @classmethod
    def macro(cls, cell_x: int, cell_y: int) -> "RegionKey":
        """Return the macro region containing a cell."""
        return cls._from_cell(SCALE_MACRO, cell_x, cell_y)

    @classmethod
    def _from_cell(cls, scale: str, cell_x: int, cell_y: int) -> "RegionKey":
        cell_x = _require_int(cell_x, "cell x")
        cell_y = _require_int(cell_y, "cell y")
        size = _REGION_SIZES[scale]
        return cls(scale, cell_x // size, cell_y // size)

    @property
    def size(self) -> int:
        return _REGION_SIZES[self.scale]

    @property
    def origin(self) -> tuple[int, int]:
        """Return the inclusive lower-left cell origin of the region."""
        return self.x * self.size, self.y * self.size

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        """Return ``(min_x, min_y, max_x, max_y)`` in cell coordinates."""
        origin_x, origin_y = self.origin
        return origin_x, origin_y, origin_x + self.size, origin_y + self.size

    def contains(self, cell_x: int, cell_y: int) -> bool:
        cell_x = _require_int(cell_x, "cell x")
        cell_y = _require_int(cell_y, "cell y")
        return self.x == cell_x // self.size and self.y == cell_y // self.size


def region_key_for_cell(
    cell_x: int, cell_y: int, scale: str = SCALE_LOCAL
) -> RegionKey:
    """Return the region at ``scale`` containing a cell."""
    scale = _require_scale(scale)
    cell_x = _require_int(cell_x, "cell x")
    cell_y = _require_int(cell_y, "cell y")
    size = _REGION_SIZES[scale]
    return RegionKey(scale, cell_x // size, cell_y // size)


class RegionRandom:
    """Pure, order-independent random draws scoped to one region.

    Every draw is derived from the supplied :class:`SeedTree` and the region
    key.  The object holds no evolving random state, so repeated draws and
    draws made in a different order are identical.
    """

    __slots__ = ("_tree", "_region")

    def __init__(self, seed_tree: SeedTree, region: RegionKey) -> None:
        if not isinstance(seed_tree, SeedTree):
            raise TypeError("seed_tree must be a SeedTree")
        if not isinstance(region, RegionKey):
            raise TypeError("region must be a RegionKey")
        self._tree = seed_tree
        self._region = region

    @property
    def region(self) -> RegionKey:
        return self._region

    def derive_key(self, stream: str, *parts: int) -> int:
        """Return a stable 64-bit key for this region/stream/parts tuple."""
        stream = _validate_stream(stream)
        return self._tree.derive(
            _STREAM_DOMAIN + stream,
            self._region.x,
            self._region.y,
            _SCALE_IDS[self._region.scale],
            *parts,
        )

    def unit(self, stream: str, *parts: int) -> float:
        """Return a deterministic value in ``[0, 1)``."""
        return unit_from_seed(self.derive_key(stream, *parts))


__all__ = [
    "LOCAL_REGION_SIZE",
    "MACRO_REGION_SIZE",
    "SCALE_LOCAL",
    "SCALE_MACRO",
    "SCALES",
    "RegionKey",
    "RegionRandom",
    "region_key_for_cell",
]
