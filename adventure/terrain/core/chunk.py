"""Chunk tile storage and tile-code packing.

The chunk does not know which terrains exist. It stores non-negative integer
codes; ``TerrainRegistry`` decides whether those codes are valid for the active
generator.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...managed import ManagedObject

CHUNK_SIZE = 16
VARIANTS_PER_TERRAIN = 16


def _validate_raw_code(code: Any) -> int:
    if isinstance(code, bool) or not isinstance(code, int):
        raise ValueError(f"invalid tile code: {code!r}")
    if code < 0:
        raise ValueError(f"tile code must not be negative: {code!r}")
    return code


@dataclass(frozen=True, slots=True)
class Chunk(ManagedObject):
    """A fixed-size square of generated tile codes."""

    cx: int
    cy: int
    tiles: tuple[tuple[int, ...], ...]

    def __post_init__(self) -> None:
        if len(self.tiles) != CHUNK_SIZE:
            raise ValueError(f"chunk must have {CHUNK_SIZE} rows")
        rows: list[tuple[int, ...]] = []
        for row in self.tiles:
            if len(row) != CHUNK_SIZE:
                raise ValueError(f"chunk row must have {CHUNK_SIZE} cells")
            rows.append(tuple(_validate_raw_code(code) for code in row))
        object.__setattr__(self, "tiles", tuple(rows))

    @property
    def kind(self) -> str:
        return "chunk"

    def tile(self, local_x: int, local_y: int) -> int:
        return self.tiles[local_y][local_x]

    def to_dict(self) -> dict[str, Any]:
        return {"tiles": [list(row) for row in self.tiles]}

    @classmethod
    def from_dict(cls, cx: int, cy: int, payload: Any) -> "Chunk":
        if not isinstance(payload, dict):
            raise ValueError("chunk payload must be an object")
        rows = payload.get("tiles")
        if not isinstance(rows, list) or len(rows) != CHUNK_SIZE:
            raise ValueError(f"chunk tiles must contain {CHUNK_SIZE} rows")
        normalized: list[tuple[int, ...]] = []
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) != CHUNK_SIZE:
                raise ValueError(f"chunk row must contain {CHUNK_SIZE} cells")
            normalized.append(tuple(row))
        return cls(cx, cy, tuple(normalized))


def chunk_key(cx: int, cy: int) -> str:
    return f"{cx},{cy}"


def parse_chunk_key(key: str) -> tuple[int, int]:
    if not isinstance(key, str):
        raise ValueError("chunk key must be a string")
    parts = key.split(",")
    if len(parts) != 2 or not all(part.strip() for part in parts):
        raise ValueError(f"invalid chunk key: {key!r}")
    return int(parts[0]), int(parts[1])
