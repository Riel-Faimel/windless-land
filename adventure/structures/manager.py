"""Lazy, deterministic, chunk-local structure population and storage."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..terrain import CHUNK_SIZE, Chunk, chunk_key, parse_chunk_key
from ..terrain.fields.sample import FieldSample
from ..terrain.root.derive import SeedTree
from .context import StructureContext
from .registry import DEFAULT_STRUCTURE_REGISTRY, StructureRegistry
from .specs import BlockPlacement, StructureBlockSpec, StructureModule, StructureSpec

STRUCTURE_STATE_VERSION = 1


def structure_chunk_roll(
    seed_tree: SeedTree, spec: StructureSpec, chunk_x: int, chunk_y: int
) -> float:
    """Return the deterministic per-chunk occurrence roll for one module."""
    return seed_tree.unit(f"{spec.seed_label}/chunk", chunk_x, chunk_y)


@dataclass(frozen=True, slots=True)
class StructureBlock:
    """One materialized structure block."""

    kind: str
    x: int
    y: int
    variant: int = 0
    spec: StructureBlockSpec | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        spec = self.spec
        if spec is None:
            spec = DEFAULT_STRUCTURE_REGISTRY.get_block_spec(self.kind)
        elif not isinstance(spec, StructureBlockSpec):
            raise TypeError("structure block spec must be a StructureBlockSpec or None")
        elif spec.key != self.kind:
            raise ValueError("structure block kind does not match its block spec")
        for label in ("x", "y", "variant"):
            value = getattr(self, label)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"structure block {label} must be an integer")
        if not 0 <= self.variant < spec.variants:
            raise ValueError(
                f"structure block variant {self.variant} is outside "
                f"{spec.key!r} (0..{spec.variants - 1})"
            )
        object.__setattr__(self, "spec", spec)

    @property
    def blocking(self) -> bool:
        assert self.spec is not None
        return self.spec.blocking

    def to_dict(self) -> dict[str, Any]:
        """The exact public/persisted payload shape for one block."""
        return {
            "kind": self.kind,
            "x": self.x,
            "y": self.y,
            "variant": self.variant,
        }

    @classmethod
    def from_dict(
        cls,
        payload: Any,
        registry: StructureRegistry | None = None,
    ) -> "StructureBlock":
        if not isinstance(payload, Mapping):
            raise ValueError("structure block payload must be an object")
        required = {"kind", "x", "y", "variant"}
        missing = sorted(required - set(payload))
        if missing:
            raise ValueError(
                f"structure block payload is missing fields: {', '.join(missing)}"
            )
        unknown = sorted(set(payload) - required)
        if unknown:
            raise ValueError(
                f"structure block payload has unknown fields: {', '.join(unknown)}"
            )
        resolved = DEFAULT_STRUCTURE_REGISTRY if registry is None else registry
        if not isinstance(resolved, StructureRegistry):
            raise TypeError("structure registry must be a StructureRegistry or None")
        spec = resolved.get_block_spec(payload["kind"])
        return cls(
            payload["kind"],
            payload["x"],
            payload["y"],
            payload["variant"],
            spec=spec,
        )


def _module_placements(
    module: StructureModule,
    produced: Any,
) -> tuple[BlockPlacement, ...]:
    if produced is None:
        raise ValueError(
            f"structure module {module.spec.key!r} returned None instead of placements"
        )
    try:
        items = tuple(produced)
    except TypeError as error:
        raise ValueError(
            f"structure module {module.spec.key!r} must return an iterable of BlockPlacement"
        ) from error
    for item in items:
        if not isinstance(item, BlockPlacement):
            raise TypeError(
                f"structure module {module.spec.key!r} returned "
                f"{type(item).__name__}, expected BlockPlacement"
            )
    return items


class StructureManager:
    """Owns placed structure blocks and populates chunks once, lazily.

    The manager only writes blocks; it never edits ``Chunk.tiles``.  World
    owns locking, revision accounting and persistence, mirroring how
    :class:`~adventure.entities.EntityManager` is composed.
    """

    def __init__(
        self,
        seed_tree: SeedTree,
        registry: StructureRegistry | None = None,
        *,
        terrain_key_for_code: Callable[[int], str] | None = None,
        field_sampler: Callable[[int, int], FieldSample] | None = None,
        state: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(seed_tree, SeedTree):
            raise TypeError("seed_tree must be a SeedTree")
        resolved_registry = (
            DEFAULT_STRUCTURE_REGISTRY if registry is None else registry
        )
        if not isinstance(resolved_registry, StructureRegistry):
            raise TypeError("structure registry must be a StructureRegistry or None")
        if terrain_key_for_code is not None and not callable(terrain_key_for_code):
            raise TypeError("terrain_key_for_code must be callable or None")
        if field_sampler is not None and not callable(field_sampler):
            raise TypeError("field_sampler must be callable or None")
        self._seed_tree = seed_tree
        self._registry = resolved_registry
        self._terrain_key_for_code = terrain_key_for_code
        self._field_sampler = field_sampler
        self._by_cell: dict[tuple[int, int], StructureBlock] = {}
        self._by_chunk: dict[tuple[int, int], list[StructureBlock]] = {}
        self._populated: set[tuple[int, int]] = set()
        if state is not None:
            self._load(state)

    # ---------------------------------------------------------------- access

    @property
    def registry(self) -> StructureRegistry:
        return self._registry

    @property
    def populated_chunks(self) -> tuple[tuple[int, int], ...]:
        return tuple(sorted(self._populated))

    def is_populated(self, cx: int, cy: int) -> bool:
        return (cx, cy) in self._populated

    @property
    def blocks(self) -> tuple[StructureBlock, ...]:
        """All materialized blocks, ordered by ``(y, x)`` (row-major)."""
        return tuple(sorted(self._by_cell.values(), key=lambda block: (block.y, block.x)))

    def at(self, x: int, y: int) -> StructureBlock | None:
        return self._by_cell.get((x, y))

    def structures_at(self, x: int, y: int) -> tuple[StructureBlock, ...]:
        block = self.at(x, y)
        return () if block is None else (block,)

    def blocking_at(self, x: int, y: int) -> StructureBlock | None:
        block = self.at(x, y)
        if block is not None and block.blocking:
            return block
        return None

    def blocks_in_rect(
        self, x0: int, y0: int, x1: int, y1: int
    ) -> list[StructureBlock]:
        """Blocks inside the inclusive rectangle, ordered by ``(y, x)``."""
        if x1 < x0 or y1 < y0:
            return []
        result: list[StructureBlock] = []
        for cy in range(y0 // CHUNK_SIZE, y1 // CHUNK_SIZE + 1):
            for cx in range(x0 // CHUNK_SIZE, x1 // CHUNK_SIZE + 1):
                for block in self._by_chunk.get((cx, cy), ()):
                    if x0 <= block.x <= x1 and y0 <= block.y <= y1:
                        result.append(block)
        result.sort(key=lambda block: (block.y, block.x))
        return result

    def cells_in_chunk(self, cx: int, cy: int) -> frozenset[tuple[int, int]]:
        """World-coordinate cells in one chunk occupied by structure blocks."""
        return frozenset(
            (block.x, block.y) for block in self._by_chunk.get((cx, cy), ())
        )

    def blocking_cells(self) -> tuple[tuple[int, int], ...]:
        return tuple(
            sorted(
                (block.x, block.y)
                for block in self._by_cell.values()
                if block.blocking
            )
        )

    # ------------------------------------------------------------- population

    def _chunk_terrain_keys(self, chunk: Chunk) -> tuple[tuple[str, ...], ...]:
        resolver = self._terrain_key_for_code
        if resolver is None:
            raise ValueError(
                "structure generation needs a terrain_key_for_code resolver"
            )
        rows: list[tuple[str, ...]] = []
        for row in chunk.tiles:
            keys: list[str] = []
            for code in row:
                key = resolver(code)
                if not isinstance(key, str) or key == "":
                    raise ValueError(
                        "terrain_key_for_code must return non-empty strings"
                    )
                keys.append(key)
            rows.append(tuple(keys))
        return tuple(rows)

    def _validate_placements(
        self,
        module: StructureModule,
        produced: Any,
        chunk: Chunk,
        blocked: set[tuple[int, int]],
    ) -> list[BlockPlacement]:
        spec = module.spec
        items = _module_placements(module, produced)
        origin_x, origin_y = chunk.cx * CHUNK_SIZE, chunk.cy * CHUNK_SIZE
        declared = set(spec.block_kinds)
        seen: set[tuple[int, int]] = set()
        accepted: list[BlockPlacement] = []
        for item in items:
            if not (
                origin_x <= item.x < origin_x + CHUNK_SIZE
                and origin_y <= item.y < origin_y + CHUNK_SIZE
            ):
                raise ValueError(
                    f"structure module {spec.key!r} placed ({item.x},{item.y}) "
                    f"outside chunk ({chunk.cx},{chunk.cy})"
                )
            try:
                block_spec = self._registry.get_block_spec(item.kind)
            except ValueError as error:
                raise ValueError(
                    f"structure module {spec.key!r} placed unknown block kind "
                    f"{item.kind!r}"
                ) from error
            if item.kind not in declared:
                raise ValueError(
                    f"structure module {spec.key!r} placed undeclared block kind "
                    f"{item.kind!r}"
                )
            if item.variant >= block_spec.variants:
                raise ValueError(
                    f"structure module {spec.key!r} placed {item.kind!r} variant "
                    f"{item.variant} outside 0..{block_spec.variants - 1}"
                )
            cell = (item.x - origin_x, item.y - origin_y)
            if cell in blocked or cell in seen:
                raise ValueError(
                    f"structure module {spec.key!r} placed {item.kind!r} on "
                    f"occupied cell ({item.x},{item.y})"
                )
            seen.add(cell)
            accepted.append(item)
        return accepted

    def populate_chunk(
        self,
        chunk: Chunk,
        occupied: Iterable[tuple[int, int]] = (),
    ) -> bool:
        """Populate one chunk exactly once; return whether it was newly populated.

        Modules run in registry order with a deterministic per-chunk roll.
        Their placements are validated before anything is materialized, so a
        rejected module leaves the manager unchanged.  ``occupied`` contains
        world-coordinate actor cells (plus anything else already taken); cells
        placed by earlier modules are added for later modules, and every
        returned placement must avoid both.
        """
        if not isinstance(chunk, Chunk):
            raise TypeError("chunk must be a Chunk")
        key = (chunk.cx, chunk.cy)
        if key in self._populated:
            return False
        origin_x, origin_y = chunk.cx * CHUNK_SIZE, chunk.cy * CHUNK_SIZE
        blocked_local: set[tuple[int, int]] = set()
        for cell in occupied:
            try:
                x, y = cell
            except (TypeError, ValueError) as error:
                raise ValueError("occupied cells must be (x, y) pairs") from error
            if (
                isinstance(x, bool)
                or isinstance(y, bool)
                or not isinstance(x, int)
                or not isinstance(y, int)
            ):
                raise ValueError("occupied cells must contain integer coordinates")
            if (
                origin_x <= x < origin_x + CHUNK_SIZE
                and origin_y <= y < origin_y + CHUNK_SIZE
            ):
                blocked_local.add((x - origin_x, y - origin_y))

        terrain_keys: tuple[tuple[str, ...], ...] | None = None
        accepted: dict[tuple[int, int], BlockPlacement] = {}
        for module in self._registry.modules:
            spec = module.spec
            if (
                structure_chunk_roll(self._seed_tree, spec, chunk.cx, chunk.cy)
                >= spec.chance
            ):
                continue
            if terrain_keys is None:
                terrain_keys = self._chunk_terrain_keys(chunk)
            context = StructureContext(
                chunk=chunk,
                seed_tree=self._seed_tree,
                terrain_keys=terrain_keys,
                occupied=frozenset(blocked_local | accepted.keys()),
                field_sampler=self._field_sampler,
            )
            produced = module.generate(context)
            placements = self._validate_placements(
                module, produced, chunk, blocked_local | accepted.keys()
            )
            for placement in placements:
                accepted[(placement.x - origin_x, placement.y - origin_y)] = placement

        # Atomic materialization: validation above finished for every module.
        for placement in accepted.values():
            block_spec = self._registry.get_block_spec(placement.kind)
            block = StructureBlock(
                placement.kind,
                placement.x,
                placement.y,
                placement.variant,
                spec=block_spec,
            )
            self._by_cell[(block.x, block.y)] = block
            self._by_chunk.setdefault(
                (block.x // CHUNK_SIZE, block.y // CHUNK_SIZE), []
            ).append(block)
        self._populated.add(key)
        return True

    # ------------------------------------------------------------ persistence

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": STRUCTURE_STATE_VERSION,
            "populatedChunks": [
                chunk_key(cx, cy) for cx, cy in sorted(self._populated)
            ],
            "blocks": [block.to_dict() for block in self.blocks],
        }

    def _load(self, state: Mapping[str, Any]) -> None:
        if not isinstance(state, Mapping):
            raise ValueError("structures state must be an object")
        for key in ("version", "populatedChunks", "blocks"):
            if key not in state:
                raise ValueError(f"structures state is missing {key}")
        version = state["version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != STRUCTURE_STATE_VERSION
        ):
            raise ValueError(
                f"unsupported structures version {version!r}; "
                f"expected {STRUCTURE_STATE_VERSION}"
            )
        raw_chunks = state["populatedChunks"]
        if not isinstance(raw_chunks, list):
            raise ValueError("structures.populatedChunks must be a list")
        populated: set[tuple[int, int]] = set()
        for raw_key in raw_chunks:
            try:
                cx, cy = parse_chunk_key(raw_key)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"invalid structures populated chunk {raw_key!r}"
                ) from error
            if (cx, cy) in populated:
                raise ValueError(
                    f"duplicate structures populated chunk {raw_key!r}"
                )
            populated.add((cx, cy))
        raw_blocks = state["blocks"]
        if not isinstance(raw_blocks, list):
            raise ValueError("structures.blocks must be a list")
        by_cell: dict[tuple[int, int], StructureBlock] = {}
        by_chunk: dict[tuple[int, int], list[StructureBlock]] = {}
        for item in raw_blocks:
            block = StructureBlock.from_dict(item, registry=self._registry)
            cell = (block.x, block.y)
            if cell in by_cell:
                raise ValueError(f"duplicate structure block cell {cell!r}")
            by_cell[cell] = block
            by_chunk.setdefault(
                (block.x // CHUNK_SIZE, block.y // CHUNK_SIZE), []
            ).append(block)
            populated.add((block.x // CHUNK_SIZE, block.y // CHUNK_SIZE))
        self._populated = populated
        self._by_cell = by_cell
        self._by_chunk = by_chunk


__all__ = [
    "STRUCTURE_STATE_VERSION",
    "StructureBlock",
    "StructureManager",
    "structure_chunk_roll",
]
