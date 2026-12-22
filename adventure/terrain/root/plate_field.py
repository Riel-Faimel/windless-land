"""The single root random field: an infinite jittered-Voronoi plate field.

Every plate attribute and every later terrain detail is derived from the one
:class:`~adventure.terrain.root.derive.SeedTree` given to :class:`PlateField`.
There is no global plate table and no second noise/random source: the map is
addressed lazily by integer lattice coordinates, so the field is well defined
at any world coordinate.

One jittered plate seed lives in each lattice cell of ``PLATE_CELL_SIZE`` world
cells.  Sampling evaluates the 25 cells of the 5x5 neighbourhood around the
sample.  The nearest seed owns the sample; the boundary neighbour is the seed
whose bisector half-plane is closest to the sample, i.e. the seed defining the
nearest Voronoi edge rather than simply the second-nearest seed by distance.
For the constants below the 5x5 neighbourhood is sufficient: the nearest and
second-nearest seeds are at most ``(0.5 + PLATE_JITTER) * sqrt(2)`` cells away,
while any seed outside the neighbourhood is at least
``2.5 - PLATE_JITTER`` cells away in one axis (about 2.08 cells).

Boundary kind is *causal*: it is the projection of the two plates' relative
motion onto the edge normal (the unit vector from the owning seed to the
boundary-neighbour seed).  Closing motion is a collision, opening motion is a
rift and motion mostly along the edge is a transform boundary.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

from .derive import SeedTree, derive_child, unit_from_seed

#: Side length of one plate lattice cell, in world cells.
PLATE_CELL_SIZE = 256
#: Maximum seed displacement from its cell centre, as a fraction of the cell.
PLATE_JITTER = 0.42
#: Lattice radius searched around the cell containing the sample.
PLATE_SEARCH_RADIUS = 2
#: Share of plates that are continental; the rest are oceanic.
CONTINENTAL_SHARE = 0.5
#: Minimum speed of a plate motion vector, in world cells per motion unit.
MIN_MOTION_SPEED = 0.35
#: Maximum speed of a plate motion vector.
MAX_MOTION_SPEED = 1.0
#: A boundary is transform while its normal motion is at most this fraction
#: of the relative speed.  The rest is split into collision and rift.
TRANSFORM_BAND = 0.35

#: Boundary kinds returned by :meth:`PlateField.sample`.
COLLISION = "collision"
RIFT = "rift"
TRANSFORM = "transform"
BOUNDARY_KINDS = (COLLISION, RIFT, TRANSFORM)

_PLATE_ID_LABEL = "plate:id"
_PAIR_LABEL = "plate:pair"
_MIN_RELATIVE_SPEED = 1e-12

# Child labels below a plate key.  They are only ever used through
# derive_child(plate_id, ...), never with the world root.
_SEED_X_LABEL = "seed-x"
_SEED_Y_LABEL = "seed-y"
_TYPE_LABEL = "type"
_AGE_LABEL = "age"
_THICKNESS_LABEL = "thickness"
_MOTION_ANGLE_LABEL = "motion-angle"
_MOTION_SPEED_LABEL = "motion-speed"

Coordinate = int | float


def _normalize_coordinate(value: object, name: str) -> Coordinate:
    """Validate one world coordinate.

    Integer coordinates address exact world cells.  Finite floats sample the
    same continuous field; integral floats are folded to integers so they take
    the exact integer path.  Booleans and non-finite values are rejected.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be an integer or finite float")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
        if value.is_integer():
            return int(value)
    return value


@dataclass(frozen=True, slots=True)
class _Plate:
    """Internal immutable plate record (one per lattice cell)."""

    plate_id: int
    lattice_x: int
    lattice_y: int
    offset_x: float
    offset_y: float
    seed_x: float
    seed_y: float
    continental: bool
    age: float
    thickness: float
    motion_x: float
    motion_y: float


@lru_cache(maxsize=8192)
def _plate_from_id(plate_id: int, lattice_x: int, lattice_y: int) -> _Plate:
    """Build (and memoise) a plate record from its plate key.

    All attributes are child keys of the plate ID.  The cache is pure
    memoisation: the same ``(plate_id, lattice_x, lattice_y)`` always yields
    the same record.
    """

    def unit(label: str) -> float:
        return unit_from_seed(derive_child(plate_id, label))

    offset_x = (
        0.5 + (2.0 * unit(_SEED_X_LABEL) - 1.0) * PLATE_JITTER
    ) * PLATE_CELL_SIZE
    offset_y = (
        0.5 + (2.0 * unit(_SEED_Y_LABEL) - 1.0) * PLATE_JITTER
    ) * PLATE_CELL_SIZE
    angle = 2.0 * math.pi * unit(_MOTION_ANGLE_LABEL)
    speed = MIN_MOTION_SPEED + (MAX_MOTION_SPEED - MIN_MOTION_SPEED) * unit(
        _MOTION_SPEED_LABEL
    )
    return _Plate(
        plate_id=plate_id,
        lattice_x=lattice_x,
        lattice_y=lattice_y,
        offset_x=offset_x,
        offset_y=offset_y,
        seed_x=lattice_x * float(PLATE_CELL_SIZE) + offset_x,
        seed_y=lattice_y * float(PLATE_CELL_SIZE) + offset_y,
        continental=unit(_TYPE_LABEL) < CONTINENTAL_SHARE,
        age=unit(_AGE_LABEL),
        thickness=unit(_THICKNESS_LABEL),
        motion_x=math.cos(angle) * speed,
        motion_y=math.sin(angle) * speed,
    )


def _plate_at(seeds: SeedTree, lattice_x: int, lattice_y: int) -> _Plate:
    """Return the plate whose seed lives in one lattice cell."""
    plate_id = seeds.derive(_PLATE_ID_LABEL, lattice_x, lattice_y)
    return _plate_from_id(plate_id, lattice_x, lattice_y)


@dataclass(frozen=True, slots=True)
class PlateSample:
    """Immutable result of sampling the plate field at one position.

    Coordinates, lattice cells and seed positions are in world cells.  Motion
    vectors point in world directions with magnitude between
    ``MIN_MOTION_SPEED`` and ``MAX_MOTION_SPEED``.  The neighbour is the seed
    whose bisector half-plane is nearest to the sample, so
    ``boundary_distance`` is the minimum half-plane distance (the distance to
    the nearest Voronoi edge).  ``relative_motion_*`` is neighbour motion minus
    own motion; ``boundary_normal_*`` is the unit vector from the own seed to
    the neighbour seed, so
    ``relative_normal_motion = relative_motion . boundary_normal``.  A negative
    normal motion is closing (collision), a positive one is opening (rift).

    ``plate_key`` derives interior details from this plate's ID;
    ``boundary_key`` derives details of the *unordered* plate pair from a
    canonical pair ID.  Neither ever uses the world root directly.
    """

    x: Coordinate
    y: Coordinate
    plate_id: int
    neighbor_id: int
    lattice_x: int
    lattice_y: int
    neighbor_lattice_x: int
    neighbor_lattice_y: int
    seed_x: float
    seed_y: float
    neighbor_seed_x: float
    neighbor_seed_y: float
    continental: bool
    neighbor_continental: bool
    age: float
    neighbor_age: float
    thickness: float
    neighbor_thickness: float
    motion_x: float
    motion_y: float
    neighbor_motion_x: float
    neighbor_motion_y: float
    boundary_distance: float
    boundary_kind: str
    boundary_normal_x: float
    boundary_normal_y: float
    boundary_tangent_x: float
    boundary_tangent_y: float
    relative_motion_x: float
    relative_motion_y: float
    relative_normal_motion: float
    pair_id: int

    def plate_key(self, label: str, *parts: int) -> int:
        """Derive an interior detail key for this plate.

        The result is stable for the same label/parts anywhere inside the
        plate and differs between plates (it is a child of ``plate_id``).
        """
        return derive_child(self.plate_id, label, *parts)

    def boundary_key(self, label: str, *parts: int) -> int:
        """Derive a boundary detail key for this unordered plate pair.

        The result is stable for the same pair regardless of which plate owns
        the sample (it is a child of the canonical ``pair_id``).
        """
        return derive_child(self.pair_id, label, *parts)

    @property
    def plate_type(self) -> str:
        """``"continental"`` or ``"oceanic"`` for the owning plate."""
        return "continental" if self.continental else "oceanic"

    @property
    def neighbor_plate_type(self) -> str:
        """``"continental"`` or ``"oceanic"`` for the neighbour plate."""
        return "continental" if self.neighbor_continental else "oceanic"

    @property
    def lattice(self) -> tuple[int, int]:
        """Lattice coordinates of the owning plate."""
        return (self.lattice_x, self.lattice_y)

    @property
    def neighbor_lattice(self) -> tuple[int, int]:
        """Lattice coordinates of the neighbour plate."""
        return (self.neighbor_lattice_x, self.neighbor_lattice_y)

    @property
    def seed(self) -> tuple[float, float]:
        """World position of the owning plate's seed."""
        return (self.seed_x, self.seed_y)

    @property
    def neighbor_seed(self) -> tuple[float, float]:
        """World position of the neighbour plate's seed."""
        return (self.neighbor_seed_x, self.neighbor_seed_y)

    @property
    def motion(self) -> tuple[float, float]:
        """Motion vector ``(x, y)`` of the owning plate."""
        return (self.motion_x, self.motion_y)

    @property
    def neighbor_motion(self) -> tuple[float, float]:
        """Motion vector ``(x, y)`` of the neighbour plate."""
        return (self.neighbor_motion_x, self.neighbor_motion_y)

    @property
    def relative_motion(self) -> tuple[float, float]:
        """Neighbour motion minus own motion, ``(x, y)``."""
        return (self.relative_motion_x, self.relative_motion_y)

    @property
    def boundary_normal(self) -> tuple[float, float]:
        """Unit edge normal pointing from the own seed to the neighbour seed."""
        return (self.boundary_normal_x, self.boundary_normal_y)

    @property
    def boundary_tangent(self) -> tuple[float, float]:
        """Unit edge tangent (the normal rotated a quarter turn)."""
        return (self.boundary_tangent_x, self.boundary_tangent_y)

    # British-spelling aliases matching the design notes' "neighbour" usage.
    @property
    def neighbour_id(self) -> int:
        """Alias of :attr:`neighbor_id`."""
        return self.neighbor_id

    @property
    def neighbour_continental(self) -> bool:
        """Alias of :attr:`neighbor_continental`."""
        return self.neighbor_continental

    @property
    def neighbour_lattice_x(self) -> int:
        """Alias of :attr:`neighbor_lattice_x`."""
        return self.neighbor_lattice_x

    @property
    def neighbour_lattice_y(self) -> int:
        """Alias of :attr:`neighbor_lattice_y`."""
        return self.neighbor_lattice_y

    @property
    def neighbour_seed_x(self) -> float:
        """Alias of :attr:`neighbor_seed_x`."""
        return self.neighbor_seed_x

    @property
    def neighbour_seed_y(self) -> float:
        """Alias of :attr:`neighbor_seed_y`."""
        return self.neighbor_seed_y

    @property
    def neighbour_motion_x(self) -> float:
        """Alias of :attr:`neighbor_motion_x`."""
        return self.neighbor_motion_x

    @property
    def neighbour_motion_y(self) -> float:
        """Alias of :attr:`neighbor_motion_y`."""
        return self.neighbor_motion_y

    @property
    def neighbour_age(self) -> float:
        """Alias of :attr:`neighbor_age`."""
        return self.neighbor_age

    @property
    def neighbour_thickness(self) -> float:
        """Alias of :attr:`neighbor_thickness`."""
        return self.neighbor_thickness


class PlateField:
    """The infinite plate field for one root :class:`SeedTree`.

    The field keeps no per-chunk or per-sample state.  Plate records are
    memoised with a module-level LRU cache keyed by the plate key, which is a
    pure function of the root seed and the lattice cell.
    """

    __slots__ = ("_seeds", "_neighborhoods")

    def __init__(self, seeds: SeedTree) -> None:
        if not isinstance(seeds, SeedTree):
            raise TypeError("seeds must be a SeedTree")
        self._seeds = seeds
        self._neighborhoods: dict[
            tuple[int, int], tuple[tuple[_Plate, float, float], ...]
        ] = {}

    @property
    def root_key(self) -> int:
        """Root key of the owning SeedTree (for optional native sampling)."""
        return self._seeds.root

    @lru_cache(maxsize=65536)
    def _neighborhood(
        self, base_x: int, base_y: int
    ) -> tuple[tuple[_Plate, float, float], ...]:
        """Return the 5x5 plate records around one lattice cell.

        Entries are positioned relative to the base lattice cell so very large
        world coordinates retain local precision.  This is pure memoisation:
        the same base cell always produces the same records.
        """
        key = (base_x, base_y)
        cached = self._neighborhoods.get(key)
        if cached is not None:
            return cached
        cell = float(PLATE_CELL_SIZE)
        entries: list[tuple[_Plate, float, float]] = []
        radius = PLATE_SEARCH_RADIUS
        for cell_y in range(base_y - radius, base_y + radius + 1):
            for cell_x in range(base_x - radius, base_x + radius + 1):
                plate = _plate_at(self._seeds, cell_x, cell_y)
                entries.append(
                    (
                        plate,
                        (cell_x - base_x) * cell + plate.offset_x,
                        (cell_y - base_y) * cell + plate.offset_y,
                    )
                )
        values = tuple(entries)
        if len(self._neighborhoods) >= 1024:
            self._neighborhoods.pop(next(iter(self._neighborhoods)))
        self._neighborhoods[key] = values
        return values

    def sample(self, x: Coordinate, y: Coordinate) -> PlateSample:
        """Sample the plate field at one world position.

        Integer coordinates address world cells exactly; finite floats sample
        the same continuous field.  The returned sample holds the owning plate,
        the nearest Voronoi-edge neighbour, the distance to that edge and the
        causal boundary kind.
        """
        px = _normalize_coordinate(x, "x")
        py = _normalize_coordinate(y, "y")

        if isinstance(px, int):
            base_x = px // PLATE_CELL_SIZE
            local_x = float(px - base_x * PLATE_CELL_SIZE)
        else:
            base_x = math.floor(px / PLATE_CELL_SIZE)
            local_x = px - base_x * PLATE_CELL_SIZE
        if isinstance(py, int):
            base_y = py // PLATE_CELL_SIZE
            local_y = float(py - base_y * PLATE_CELL_SIZE)
        else:
            base_y = math.floor(py / PLATE_CELL_SIZE)
            local_y = py - base_y * PLATE_CELL_SIZE

        entries = self._neighborhood(base_x, base_y)
        own_entry = min(
            entries,
            key=lambda item: (
                (item[1] - local_x) * (item[1] - local_x)
                + (item[2] - local_y) * (item[2] - local_y),
                item[0].plate_id,
            ),
        )
        own, own_x, own_y = own_entry

        # The owning seed is the closest seed.  The Voronoi cell is the
        # intersection of the half-planes closer to the own seed than to every
        # other seed, so the nearest cell edge is the half-plane boundary with
        # minimum distance.  That site need not be the second-nearest seed by
        # raw seed distance, so evaluate every candidate's half-plane instead
        # of taking candidates[1].
        edge_candidates: list[tuple[float, int, _Plate, float, float]] = []
        for plate, other_x, other_y in entries:
            if plate.plate_id == own.plate_id:
                continue
            edge_x = other_x - own_x
            edge_y = other_y - own_y
            separation = math.hypot(edge_x, edge_y)
            if separation <= 0.0:
                # Two seeds cannot coincide, but keep the geometry total.
                continue
            normal_x = edge_x / separation
            normal_y = edge_y / separation
            mid_x = 0.5 * (own_x + other_x)
            mid_y = 0.5 * (own_y + other_y)
            # Signed distance to the bisector, positive on the neighbour side.
            signed = (local_x - mid_x) * normal_x + (local_y - mid_y) * normal_y
            edge_candidates.append(
                (max(0.0, -signed), plate.plate_id, plate, normal_x, normal_y)
            )
        boundary_distance, _, other, normal_x, normal_y = min(
            edge_candidates, key=lambda item: (item[0], item[1])
        )
        tangent_x = -normal_y
        tangent_y = normal_x

        relative_x = other.motion_x - own.motion_x
        relative_y = other.motion_y - own.motion_y
        relative_speed = math.hypot(relative_x, relative_y)
        relative_normal = relative_x * normal_x + relative_y * normal_y
        if relative_speed <= _MIN_RELATIVE_SPEED:
            boundary_kind = TRANSFORM
        elif relative_normal < -TRANSFORM_BAND * relative_speed:
            boundary_kind = COLLISION
        elif relative_normal > TRANSFORM_BAND * relative_speed:
            boundary_kind = RIFT
        else:
            boundary_kind = TRANSFORM

        if own.plate_id < other.plate_id:
            pair_id = derive_child(own.plate_id, _PAIR_LABEL, other.plate_id)
        else:
            pair_id = derive_child(other.plate_id, _PAIR_LABEL, own.plate_id)

        return PlateSample(
            x=px,
            y=py,
            plate_id=own.plate_id,
            neighbor_id=other.plate_id,
            lattice_x=own.lattice_x,
            lattice_y=own.lattice_y,
            neighbor_lattice_x=other.lattice_x,
            neighbor_lattice_y=other.lattice_y,
            seed_x=own.seed_x,
            seed_y=own.seed_y,
            neighbor_seed_x=other.seed_x,
            neighbor_seed_y=other.seed_y,
            continental=own.continental,
            neighbor_continental=other.continental,
            age=own.age,
            neighbor_age=other.age,
            thickness=own.thickness,
            neighbor_thickness=other.thickness,
            motion_x=own.motion_x,
            motion_y=own.motion_y,
            neighbor_motion_x=other.motion_x,
            neighbor_motion_y=other.motion_y,
            boundary_distance=boundary_distance,
            boundary_kind=boundary_kind,
            boundary_normal_x=normal_x,
            boundary_normal_y=normal_y,
            boundary_tangent_x=tangent_x,
            boundary_tangent_y=tangent_y,
            relative_motion_x=relative_x,
            relative_motion_y=relative_y,
            relative_normal_motion=relative_normal,
            pair_id=pair_id,
        )

    def continental_seed_candidates(
        self,
        x: Coordinate,
        y: Coordinate,
        *,
        search_radius: int = 4,
        limit: int = 8,
    ) -> tuple[tuple[int, int], ...]:
        """Return nearby continental plate seed positions, nearest first.

        This is a spawn-assistance query, not a terrain field.  It does not
        consume or expose the root seed.  Plate seed centres are usually
        interior land, so a caller can probe around them when the world origin
        itself is ocean.  Results are rounded to integer world cells.
        """
        if isinstance(search_radius, bool) or not isinstance(search_radius, int) or search_radius < 0:
            raise ValueError("search_radius must be a non-negative integer")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        px = _normalize_coordinate(x, "x")
        py = _normalize_coordinate(y, "y")
        base_x = math.floor(px / PLATE_CELL_SIZE)
        base_y = math.floor(py / PLATE_CELL_SIZE)
        found: list[tuple[float, int, float, float]] = []
        for cell_y in range(base_y - search_radius, base_y + search_radius + 1):
            for cell_x in range(base_x - search_radius, base_x + search_radius + 1):
                plate = _plate_at(self._seeds, cell_x, cell_y)
                if not plate.continental:
                    continue
                dx = plate.seed_x - px
                dy = plate.seed_y - py
                found.append((dx * dx + dy * dy, plate.plate_id, plate.seed_x, plate.seed_y))
        found.sort(key=lambda item: (item[0], item[1]))
        result: list[tuple[int, int]] = []
        for _distance, _plate_id, seed_x, seed_y in found[:limit]:
            result.append((math.floor(seed_x + 0.5), math.floor(seed_y + 0.5)))
        return tuple(result)


__all__ = [
    "BOUNDARY_KINDS",
    "COLLISION",
    "CONTINENTAL_SHARE",
    "MAX_MOTION_SPEED",
    "MIN_MOTION_SPEED",
    "PLATE_CELL_SIZE",
    "PLATE_JITTER",
    "PLATE_SEARCH_RADIUS",
    "RIFT",
    "TRANSFORM",
    "TRANSFORM_BAND",
    "PlateField",
    "PlateSample",
]
