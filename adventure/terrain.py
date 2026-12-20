"""Terrain objects and their manager.

``Chunk`` is a managed object; ``ChunkManager`` owns Chunk instances and lazily
materializes them from the seed. The manager does not know about actors, saves,
or UI state.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .managed import ManagedObject
from .seeds import MASK64, mix64, normalize_seed, seed_value

CHUNK_SIZE = 16
GENERATOR_ID = "empty-v1"
TERRAIN_EMPTY = 0
VARIANTS_PER_TERRAIN = 16
EMPTY_VARIANTS = 4


def tile_terrain(code: int) -> int:
    return code // VARIANTS_PER_TERRAIN


def tile_variant(code: int) -> int:
    return code % VARIANTS_PER_TERRAIN


def is_walkable(code: int) -> bool:
    return tile_terrain(code) == TERRAIN_EMPTY


def terrain_name(code: int) -> str:
    return "empty" if tile_terrain(code) == TERRAIN_EMPTY else "unknown"


def _validate_tile_code(code: Any) -> int:
    if isinstance(code, bool) or not isinstance(code, int):
        raise ValueError(f"invalid tile code: {code!r}")
    # Only the current empty-v1 generator's variants are legal in a save.
    if code < 0 or code >= EMPTY_VARIANTS:
        raise ValueError(f"tile code out of range for {GENERATOR_ID}: {code!r}")
    return code


def ground_variant(seed_int: int, world_x: int, world_y: int) -> int:
    """Return a deterministic empty-ground visual variant (0..3)."""
    value = seed_int
    value ^= (world_x * 0x9E3779B97F4A7C15) & MASK64
    value ^= (world_y * 0xC2B2AE3D27D4EB4F) & MASK64
    value = mix64(value)
    bucket = (value >> 32) & 0xFF
    if bucket < 150:
        return 0
    if bucket < 205:
        return 1
    if bucket < 236:
        return 2
    return 3


@dataclass(frozen=True, slots=True)
class Chunk(ManagedObject):
    """A fixed-size square of generated tiles."""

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
            rows.append(tuple(_validate_tile_code(code) for code in row))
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


def generate_chunk(seed: str, cx: int, cy: int, *, seed_int: int | None = None) -> Chunk:
    """Generate one chunk deterministically from the seed and chunk coordinates.

    Nothing outside the requested chunk is inspected or generated, so this is
    safe to call lazily in any order.
    """
    base = seed_value(seed) if seed_int is None else seed_int
    rows: list[tuple[int, ...]] = []
    for local_y in range(CHUNK_SIZE):
        world_y = cy * CHUNK_SIZE + local_y
        rows.append(tuple(
            ground_variant(base, cx * CHUNK_SIZE + local_x, world_y)
            for local_x in range(CHUNK_SIZE)
        ))
    return Chunk(cx, cy, tuple(rows))


def chunk_key(cx: int, cy: int) -> str:
    return f"{cx},{cy}"


def parse_chunk_key(key: str) -> tuple[int, int]:
    if not isinstance(key, str):
        raise ValueError("chunk key must be a string")
    parts = key.split(",")
    if len(parts) != 2 or not all(part.strip() for part in parts):
        raise ValueError(f"invalid chunk key: {key!r}")
    return int(parts[0]), int(parts[1])


class ChunkManager:
    """Owns the generated chunk map for one world seed.

    Persistence, revision accounting and locking are deliberately coordinated
    by the higher-level World manager; this manager only materializes/returns
    chunks and answers walkability probes.
    """

    def __init__(
        self,
        seed: str | int | None,
        chunks: dict[tuple[int, int], Chunk] | None = None,
    ) -> None:
        self._seed = normalize_seed(seed)
        self._seed_int = seed_value(self._seed)
        self._chunks: dict[tuple[int, int], Chunk] = dict(chunks or {})

    @property
    def seed(self) -> str:
        return self._seed

    @property
    def seed_int(self) -> int:
        return self._seed_int

    @property
    def chunks(self) -> Mapping[tuple[int, int], Chunk]:
        """A read-only view of the owned chunks."""
        return MappingProxyType(self._chunks)

    @property
    def count(self) -> int:
        return len(self._chunks)

    def put_chunk(self, chunk: Chunk) -> None:
        """Insert or replace one chunk explicitly."""
        if not isinstance(chunk, Chunk):
            raise TypeError("chunk must be a Chunk")
        self._chunks[(chunk.cx, chunk.cy)] = chunk

    def ensure_chunk(self, cx: int, cy: int) -> tuple[Chunk, bool]:
        chunk = self._chunks.get((cx, cy))
        if chunk is not None:
            return chunk, False
        chunk = generate_chunk(self._seed, cx, cy, seed_int=self._seed_int)
        self._chunks[(cx, cy)] = chunk
        return chunk, True

    def ensure_rect(self, x0: int, y0: int, width: int, height: int) -> int:
        """Materialize every missing chunk intersecting the rectangle."""
        if width < 1 or height < 1:
            raise ValueError("rectangle must have positive width and height")
        cx0, cy0 = x0 // CHUNK_SIZE, y0 // CHUNK_SIZE
        cx1, cy1 = (x0 + width - 1) // CHUNK_SIZE, (y0 + height - 1) // CHUNK_SIZE
        created = 0
        for cy in range(cy0, cy1 + 1):
            for cx in range(cx0, cx1 + 1):
                _, new = self.ensure_chunk(cx, cy)
                if new:
                    created += 1
        return created

    def probe_walkable(self, x: int, y: int) -> tuple[bool, bool]:
        """Return ``(walkable, generated)`` for a world coordinate.

        ``generated`` tells the calling manager that this probe added a chunk,
        so the coordinator can update its revision and persist it.
        """
        cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
        chunk, created = self.ensure_chunk(cx, cy)
        return is_walkable(chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)), created

    def tile_code(self, x: int, y: int) -> int:
        cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
        chunk, _ = self.ensure_chunk(cx, cy)
        return chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)

    def save_payload(self) -> dict[str, dict[str, Any]]:
        return {
            chunk_key(cx, cy): self._chunks[(cx, cy)].to_dict()
            for cx, cy in sorted(self._chunks)
        }
