"""Per-chunk, read-only context handed to structure modules."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from ..terrain import CHUNK_SIZE, Chunk
from ..terrain.fields.sample import FieldSample
from ..terrain.root.derive import SeedTree
from .specs import BlockPlacement


def _check_local(value: object, label: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value < CHUNK_SIZE
    ):
        raise ValueError(
            f"{label} must be a chunk-local coordinate in 0..{CHUNK_SIZE - 1}"
        )
    return value


@dataclass(frozen=True, slots=True)
class StructureContext:
    """Everything a structure module may read for one chunk.

    All lookups are restricted to the finalized terrain chunk being populated:
    terrain keys come from ``chunk.tiles`` via the manager's resolver, field
    samples are pure functions of the world seed and world coordinates, and
    ``occupied`` is a set of chunk-local cells already taken by actors or by
    structures placed earlier in this chunk.  Modules cannot write terrain or
    query other chunks in this first chunk-local version.
    """

    chunk: Chunk
    seed_tree: SeedTree
    terrain_keys: tuple[tuple[str, ...], ...]
    occupied: frozenset[tuple[int, int]] = frozenset()
    field_sampler: Callable[[int, int], FieldSample] | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.chunk, Chunk):
            raise TypeError("structure context chunk must be a Chunk")
        if not isinstance(self.seed_tree, SeedTree):
            raise TypeError("structure context seed_tree must be a SeedTree")
        if len(self.terrain_keys) != CHUNK_SIZE:
            raise ValueError(f"structure context needs {CHUNK_SIZE} terrain rows")
        rows: list[tuple[str, ...]] = []
        for row in self.terrain_keys:
            if len(row) != CHUNK_SIZE:
                raise ValueError(
                    f"structure context terrain rows need {CHUNK_SIZE} keys"
                )
            keys: list[str] = []
            for key in row:
                if not isinstance(key, str) or key == "":
                    raise ValueError(
                        "structure context terrain keys must be non-empty strings"
                    )
                keys.append(key)
            rows.append(tuple(keys))
        occupied: set[tuple[int, int]] = set()
        for cell in self.occupied:
            if not isinstance(cell, (tuple, list)) or len(cell) != 2:
                raise ValueError("structure context occupied cells must be (x, y)")
            local_x = _check_local(cell[0], "occupied x")
            local_y = _check_local(cell[1], "occupied y")
            occupied.add((local_x, local_y))
        if self.field_sampler is not None and not callable(self.field_sampler):
            raise TypeError("structure context field_sampler must be callable or None")
        object.__setattr__(self, "terrain_keys", tuple(rows))
        object.__setattr__(self, "occupied", frozenset(occupied))

    # --------------------------------------------------------------- geometry

    @property
    def chunk_x(self) -> int:
        return self.chunk.cx

    @property
    def chunk_y(self) -> int:
        return self.chunk.cy

    @property
    def origin_x(self) -> int:
        return self.chunk.cx * CHUNK_SIZE

    @property
    def origin_y(self) -> int:
        return self.chunk.cy * CHUNK_SIZE

    @property
    def size(self) -> int:
        return CHUNK_SIZE

    def world_x(self, local_x: int) -> int:
        return self.origin_x + _check_local(local_x, "local_x")

    def world_y(self, local_y: int) -> int:
        return self.origin_y + _check_local(local_y, "local_y")

    def world_cell(self, local_x: int, local_y: int) -> tuple[int, int]:
        return self.world_x(local_x), self.world_y(local_y)

    @staticmethod
    def in_bounds(local_x: object, local_y: object) -> bool:
        return (
            not isinstance(local_x, bool)
            and not isinstance(local_y, bool)
            and isinstance(local_x, int)
            and isinstance(local_y, int)
            and 0 <= local_x < CHUNK_SIZE
            and 0 <= local_y < CHUNK_SIZE
        )

    def cells(self) -> Iterator[tuple[int, int]]:
        """Yield every chunk-local cell in row-major order."""
        for local_y in range(CHUNK_SIZE):
            for local_x in range(CHUNK_SIZE):
                yield local_x, local_y

    # ---------------------------------------------------------- read-only data

    def unit(self, label: str, x: int, y: int, *parts: int) -> float:
        """Return a SeedTree-derived deterministic value in ``[0, 1)``."""
        return self.seed_tree.unit(label, x, y, *parts)

    def terrain_key(self, local_x: int, local_y: int) -> str:
        return self.terrain_keys[
            _check_local(local_y, "local_y")
        ][_check_local(local_x, "local_x")]

    def field_sample(self, local_x: int, local_y: int) -> FieldSample:
        """Sample finalized world fields at a chunk-local cell (not terrain)."""
        if self.field_sampler is None:
            raise ValueError(
                "structure context has no field sampler configured"
            )
        return self.field_sampler(self.world_x(local_x), self.world_y(local_y))

    def is_occupied(self, local_x: int, local_y: int) -> bool:
        return (
            _check_local(local_x, "local_x"),
            _check_local(local_y, "local_y"),
        ) in self.occupied

    # ---------------------------------------------------------------- helpers

    def place(
        self, kind: str, local_x: int, local_y: int, variant: int = 0
    ) -> BlockPlacement:
        """Build a world-coordinate placement for one in-chunk local cell."""
        return BlockPlacement(
            kind, self.world_x(local_x), self.world_y(local_y), variant
        )


__all__ = ["StructureContext"]
