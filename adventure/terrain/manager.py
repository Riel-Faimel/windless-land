"""Per-world chunk storage and terrain probes."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from types import MappingProxyType

from ..seeds import normalize_seed, seed_value
from .chunk import CHUNK_SIZE, Chunk, chunk_key
from .generator import ChunkGenerator, GeneratorSpec
from .generators import DEFAULT_GENERATOR_ID, get_generator
from .registry import TerrainRegistry


def _ring_cells(radius: int) -> Iterator[tuple[int, int]]:
    if radius == 1:
        yield from (
            (1, 0), (-1, 0), (0, 1), (0, -1),
            (1, 1), (-1, 1), (1, -1), (-1, -1),
        )
        return
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if max(abs(dx), abs(dy)) == radius:
                yield dx, dy


class ChunkManager:
    """Owns a world's chunks and answers terrain/walkability probes.

    Persistence, revision accounting and locking stay with the higher-level
    World manager. This manager only materializes and validates chunks.
    """

    def __init__(
        self,
        seed: str | int | None,
        chunks: Mapping[tuple[int, int], Chunk] | None = None,
        *,
        generator: GeneratorSpec | None = None,
    ) -> None:
        self._seed = normalize_seed(seed)
        self._seed_int = seed_value(self._seed)
        self._generator = generator if generator is not None else get_generator(DEFAULT_GENERATOR_ID)
        self._chunk_generator = ChunkGenerator(self._generator, self._seed_int)
        self._chunks: dict[tuple[int, int], Chunk] = {}
        if chunks is not None:
            for key, chunk in chunks.items():
                if not isinstance(chunk, Chunk):
                    raise TypeError("chunks must contain Chunk instances")
                if (
                    not isinstance(key, tuple)
                    or len(key) != 2
                    or key != (chunk.cx, chunk.cy)
                ):
                    raise ValueError("chunk map key does not match chunk coordinates")
                self._generator.registry.validate_chunk(chunk)
                self._chunks[key] = chunk

    # -------------------------------------------------------------- identity

    @property
    def generator(self) -> GeneratorSpec:
        return self._generator

    @property
    def generator_id(self) -> str:
        return self._generator.id

    @property
    def registry(self) -> TerrainRegistry:
        return self._generator.registry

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

    # -------------------------------------------------------------- chunks

    def validate_chunk(self, chunk: Chunk) -> None:
        self._generator.registry.validate_chunk(chunk)

    def put_chunk(self, chunk: Chunk) -> None:
        """Insert or replace one chunk explicitly."""
        if not isinstance(chunk, Chunk):
            raise TypeError("chunk must be a Chunk")
        self.validate_chunk(chunk)
        self._chunks[(chunk.cx, chunk.cy)] = chunk

    def ensure_chunk(self, cx: int, cy: int) -> tuple[Chunk, bool]:
        chunk = self._chunks.get((cx, cy))
        if chunk is not None:
            return chunk, False
        chunk = self._chunk_generator.generate_chunk(cx, cy)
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

    def is_walkable(self, code: int) -> bool:
        return self._generator.registry.is_walkable(code)

    def probe_walkable(self, x: int, y: int) -> tuple[bool, bool]:
        """Return ``(walkable, generated)`` for one world coordinate."""
        cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
        chunk, created = self.ensure_chunk(cx, cy)
        return self.is_walkable(chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)), created

    def tile_code(self, x: int, y: int) -> int:
        cx, cy = x // CHUNK_SIZE, y // CHUNK_SIZE
        chunk, _ = self.ensure_chunk(cx, cy)
        return chunk.tile(x % CHUNK_SIZE, y % CHUNK_SIZE)

    def find_walkable_near(
        self,
        x: int,
        y: int,
        *,
        max_radius: int = 64,
    ) -> tuple[int, int] | None:
        """Find the nearest walkable cell, checking the origin first."""
        if isinstance(max_radius, bool) or not isinstance(max_radius, int) or max_radius < 0:
            raise ValueError("max_radius must be a non-negative integer")
        if self.is_walkable(self.tile_code(x, y)):
            return x, y
        for radius in range(1, max_radius + 1):
            for dx, dy in _ring_cells(radius):
                candidate_x, candidate_y = x + dx, y + dy
                if self.is_walkable(self.tile_code(candidate_x, candidate_y)):
                    return candidate_x, candidate_y
        return None

    def save_payload(self) -> dict[str, dict[str, object]]:
        return {
            chunk_key(cx, cy): self._chunks[(cx, cy)].to_dict()
            for cx, cy in sorted(self._chunks)
        }
