"""D8 flow accumulation on fixed world-aligned tiles.

This field is conceptually *flow*, not just drainage: every land node starts
with a source mass derived from a humidity-like source strength, and each step
down the D8 path retains only a configurable fraction of the mass that reaches
it.  Dry or weak sources therefore fade out instead of creating arbitrary long
rivers.  It is still a bounded local field built only from elevation and that
source strength: there is no seed, noise source, independent channel
centreline, or stored watershed.  Every tile is a pure function of its world
coordinates, the elevation source and the source callable.

Source model
------------
``HydrologyField(elevation, source=None, retention=None)``:

* With no ``source`` callable, the legacy unit source is used: 1.0 source mass
  per land node and full downstream retention, preserving the earlier
  accumulation field.
* With a source callable (``source(x, y) -> mass`` in ``0..1``), a land node's
  mass is used directly.  The source callable is expected to return the final
  effective-moisture mass; this field does not square it a second time.
* ``retention`` may be a second callable (``retention(x, y) -> fraction`` in
  ``0..1``) applied to each node before its flow enters the single downstream
  receiver.  When omitted, downstream flow is fully conserved.  The climate
  layer supplies a humidity-dependent retention so wet regions conserve mass
  while drier regions lose a small fraction per D8 step.
* Below-sea-level nodes are outlets and always contribute/receive zero output;
  neither callable is invoked for them.

D8 has exactly one receiver per node, so water is never copied to multiple
downstream cells.  At a confluence the upstream contributions simply add at the
receiving node, each already attenuated by one step of retention.  A node with
no source and no upstream flow is exactly zero.

Tile model
----------
The world is covered by fixed square tiles of ``HYDROLOGY_TILE_SIZE`` world
cells.  A tile samples elevation on a regular D8 node lattice of
``HYDROLOGY_NODE_SPACING`` cells.  The tile's base grid has
``HYDROLOGY_TILE_NODES + 1`` nodes per axis (so the right/top tile edge node is
included for bilinear interpolation), plus ``HYDROLOGY_HALO_NODES`` nodes of
context on every side.  Tiles are anchored at ``HYDROLOGY_TILE_ANCHOR`` so the
initial viewport sits inside one tile.

Elevation is read through the elevation source's fast ``elevation(x, y)``
method when available, otherwise through ``sample(x, y).elevation``.

Routing algorithm
-----------------
1. Tile nodes are loaded into a height grid; with a source callable, land-node
   source masses are loaded at the same time.
2. A priority flood (min-heap) fills closed depressions.  The grid perimeter and
   every node below sea level act as outlets; filled cells are raised by the
   tiny ``HYDROLOGY_DEPRESSION_EPSILON`` so the filled surface has a
   deterministic downhill path to an outlet.
3. D8 steepest descent is chosen on the filled surface with a fixed neighbour
   order for ties.  Boundary and below-sea-level nodes are outlets.
4. Flow is accumulated in reverse priority-flood order: each node starts with
   its source mass, and when it routes to its receiver the receiver gains
   ``retention * flow``.  Each step down the path therefore attenuates by the
   retention factor.
5. For nodes at or above sea level, flow is normalised by

   ``clamp(log1p(flow) / log1p(reference), 0, 1)``

   and below-sea-level nodes return ``0.0``.  The legacy unit-source field uses
   ``HYDROLOGY_ACCUMULATION_REFERENCE`` (4096); a source-driven field uses
   ``HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE`` (1024), because humidity-driven
   sources carry less mass.  Both are exposed so terrain-band thresholds can be
   chosen against a stable scale.

Sampling and caching
--------------------
Tile results (full halo grid values) are cached in a bounded per-field
insertion-ordered cache.  The cache is pure memoisation; recomputing an evicted
tile gives exactly the same values.  Arbitrary sample coordinates, including
floats, are bilinearly interpolated from the containing tile's node grid.

Within ``HYDROLOGY_BLEND_CELLS`` of a tile edge, values from the tiles on both
sides are cross-faded with a smoothstep weight.  The halo supplies the needed
context on each side, so the output is continuous rather than jumping at the
tile boundary.  Only tiles actually intersecting the sample are generated.
Nothing is materialised for the world, no tile depends on chunk order, and no
generated state is intended for saves.
"""

from __future__ import annotations

import heapq
import math

#: Side length of one fixed world-aligned hydrology tile, in world cells.
HYDROLOGY_TILE_SIZE = 256.0
#: D8 node spacing, in world cells.
HYDROLOGY_NODE_SPACING = 4.0
#: Number of D8 intervals/nodes across the base tile (256 / 4).
HYDROLOGY_TILE_NODES = 64
#: Fixed lattice anchor.  Tile boundaries lie at ``-anchor + k * size``.
#: Anchoring the world origin at the centre of a tile keeps the initial
#: viewport inside one hydrology tile (avoiding a four-tile cold start).
HYDROLOGY_TILE_ANCHOR = 64.0
#: Context nodes computed beyond each side of the base tile.
HYDROLOGY_HALO_NODES = 8
#: Full node-grid side used while computing a tile (base + both halos + edge).
HYDROLOGY_GRID_NODES = (
    HYDROLOGY_TILE_NODES + 2 * HYDROLOGY_HALO_NODES + 1
)
#: Width of the cross-fade band either side of a tile edge, in world cells.
#: Must not exceed the halo (HYDROLOGY_HALO_NODES * HYDROLOGY_NODE_SPACING).
HYDROLOGY_BLEND_CELLS = 16.0
#: Maximum number of cached tile grids per HydrologyField.
HYDROLOGY_TILE_CACHE_SIZE = 32
#: Flow at which the legacy unit-source log1p normalisation reaches 1.
HYDROLOGY_ACCUMULATION_REFERENCE = 4096.0
#: Flow at which the source-driven log1p normalisation reaches 1.
#: Humidity-driven sources carry less mass than the legacy unit source, so a
#: lower reference keeps typical wet catchments spread across 0..1.
HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE = 1024.0
#: Small fill increment that gives filled flats a deterministic descent.
HYDROLOGY_DEPRESSION_EPSILON = 1e-6
#: Downstream retention used when no climate retention callable is supplied.
#: One means mass-conserving accumulation.  A universal loss factor is not
#: assumed; the climate layer supplies the optional dry-region loss instead.
HYDROLOGY_RETENTION = 1.0

_NEIGHBORS = (
    (1, 0, 1.0),
    (-1, 0, 1.0),
    (0, 1, 1.0),
    (0, -1, 1.0),
    (1, 1, math.sqrt(2.0)),
    (1, -1, math.sqrt(2.0)),
    (-1, 1, math.sqrt(2.0)),
    (-1, -1, math.sqrt(2.0)),
)


def _validate_coordinate(value: object, name: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be an integer or finite float")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def _fill_and_route(
    heights: list[float],
    side: int,
    source_masses: list[float] | None = None,
    retention: float | list[float] | tuple[float, ...] = 1.0,
    *,
    reference: float = HYDROLOGY_ACCUMULATION_REFERENCE,
) -> list[float]:
    """Fill depressions, route D8 flow and return normalised flow per node.

    ``heights`` is a row-major ``side x side`` grid of elevation values.
    ``source_masses`` is an optional parallel grid of per-node source strength
    in ``0..1``; when omitted every land node has unit source and every
    below-sea-level node has zero source.  ``retention`` is either one scalar
    fraction applied at every node or a parallel grid of per-node fractions; it
    is the fraction of a node's flow that reaches its single downstream
    receiver per D8 step.  ``reference`` is the flow value mapped to 1 by the
    log1p normalisation.  The return value is a parallel list of flow values in
    ``0..1``.
    """
    count = side * side
    filled = list(heights)
    visited = [False] * count
    is_outlet = [False] * count
    heap: list[tuple[float, int]] = []

    # The perimeter is always an outlet.  Every below-sea-level node is also an
    # outlet so land drains to the sea without needing flow across ocean.
    for j in range(side):
        row = j * side
        for i in range(side):
            index = row + i
            boundary = i == 0 or i == side - 1 or j == 0 or j == side - 1
            if heights[index] < 0.0 or boundary:
                is_outlet[index] = True
                visited[index] = True
                heap.append((heights[index], index))
    heapq.heapify(heap)

    # Priority-flood depression filling.  The tuple (height, index) tie-break
    # makes the pop order deterministic.
    flood_order: list[int] = []
    epsilon = HYDROLOGY_DEPRESSION_EPSILON
    while heap:
        current_height, index = heapq.heappop(heap)
        flood_order.append(index)
        j = index // side
        i = index - j * side
        for dx, dy, _ in _NEIGHBORS:
            ni = i + dx
            nj = j + dy
            if ni < 0 or ni >= side or nj < 0 or nj >= side:
                continue
            neighbor = nj * side + ni
            if visited[neighbor]:
                continue
            visited[neighbor] = True
            original = heights[neighbor]
            if original > current_height:
                filled_height = original
            else:
                filled_height = current_height + epsilon
            filled[neighbor] = filled_height
            heapq.heappush(heap, (filled_height, neighbor))

    # D8 steepest descent on the filled surface.  Ties keep the first direction
    # in the fixed _NEIGHBORS order.  Outlets never receive flow direction.
    receivers = [-1] * count
    for index in range(count):
        if is_outlet[index]:
            continue
        j = index // side
        i = index - j * side
        current_height = filled[index]
        best_slope = 0.0
        best_receiver = -1
        for dx, dy, distance in _NEIGHBORS:
            ni = i + dx
            nj = j + dy
            if ni < 0 or ni >= side or nj < 0 or nj >= side:
                continue
            neighbor = nj * side + ni
            drop = current_height - filled[neighbor]
            if drop <= 0.0:
                continue
            slope = drop / distance
            if slope > best_slope:
                best_slope = slope
                best_receiver = neighbor
        receivers[index] = best_receiver

    # Source mass per node.  Below-sea-level nodes never carry source mass.
    if source_masses is None:
        flow = [0.0 if height < 0.0 else 1.0 for height in heights]
    else:
        if len(source_masses) != count:
            raise ValueError("source_masses must match the height grid")
        flow = []
        for height, mass in zip(heights, source_masses):
            if height < 0.0:
                flow.append(0.0)
                continue
            value = float(mass)
            if value <= 0.0:
                flow.append(0.0)
            elif value >= 1.0:
                flow.append(1.0)
            else:
                flow.append(value)

    # Reverse flood order is a valid downstream topological order because each
    # node's receiver was popped earlier at a strictly lower filled height.
    # Each node has one receiver, so flow is never duplicated; branches add
    # their own already-attenuated flow at the receiving node.
    if isinstance(retention, (int, float)) and not isinstance(retention, bool):
        retention_value = float(retention)
        if not math.isfinite(retention_value) or not 0.0 <= retention_value <= 1.0:
            raise ValueError("retention must be finite and between 0 and 1")
        retention_grid = None
    else:
        retention_grid = list(retention)
        if len(retention_grid) != count:
            raise ValueError("retention grid must match the height grid")
        for value in retention_grid:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("retention values must be numbers")
            if not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0:
                raise ValueError("retention must be finite and between 0 and 1")
        retention_value = 0.0

    for index in reversed(flood_order):
        receiver = receivers[index]
        if receiver >= 0:
            fraction = (
                retention_value
                if retention_grid is None
                else float(retention_grid[index])
            )
            flow[receiver] += fraction * flow[index]

    log_reference = math.log1p(reference)
    values = [0.0] * count
    for index, height in enumerate(heights):
        if height < 0.0:
            continue
        value = math.log1p(flow[index]) / log_reference
        values[index] = 0.0 if value < 0.0 else 1.0 if value > 1.0 else value
    return values


def _clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


def _axis_blend(position: float) -> tuple[tuple[int, float, float], ...]:
    """Return ``(tile_index, local_coordinate, weight)`` along one axis."""
    shifted = position + HYDROLOGY_TILE_ANCHOR
    tile = math.floor(shifted / HYDROLOGY_TILE_SIZE)
    local = shifted - tile * HYDROLOGY_TILE_SIZE
    blend = HYDROLOGY_BLEND_CELLS
    if blend > 0.0 and local < blend:
        # Near the low edge: share with the previous tile.
        t = local / blend
        smooth = t * t * (3.0 - 2.0 * t)
        current_weight = 0.5 + 0.5 * smooth
        return (
            (tile - 1, local + HYDROLOGY_TILE_SIZE, 1.0 - current_weight),
            (tile, local, current_weight),
        )
    if blend > 0.0 and local > HYDROLOGY_TILE_SIZE - blend:
        # Near the high edge: share with the next tile.
        t = (HYDROLOGY_TILE_SIZE - local) / blend
        smooth = t * t * (3.0 - 2.0 * t)
        current_weight = 0.5 + 0.5 * smooth
        return (
            (tile, local, current_weight),
            (tile + 1, local - HYDROLOGY_TILE_SIZE, 1.0 - current_weight),
        )
    return ((tile, local, 1.0),)


def _sample_tile_grid(
    values: tuple[float, ...], local_x: float, local_y: float
) -> float:
    """Bilinearly sample one tile's stored halo grid at local coordinates."""
    side = HYDROLOGY_GRID_NODES
    halo = HYDROLOGY_HALO_NODES
    node_limit = HYDROLOGY_TILE_NODES + halo
    u = local_x / HYDROLOGY_NODE_SPACING
    v = local_y / HYDROLOGY_NODE_SPACING
    i = math.floor(u)
    j = math.floor(v)
    if i < -halo:
        i = -halo
        fx = 0.0
    elif i >= node_limit:
        i = node_limit - 1
        fx = 1.0
    else:
        fx = u - i
    if j < -halo:
        j = -halo
        fy = 0.0
    elif j >= node_limit:
        j = node_limit - 1
        fy = 1.0
    else:
        fy = v - j
    index = (j + halo) * side + (i + halo)
    v00 = values[index]
    v10 = values[index + 1]
    v01 = values[index + side]
    v11 = values[index + side + 1]
    left = v00 + (v10 - v00) * fx
    right = v01 + (v11 - v01) * fx
    return left + (right - left) * fy


class HydrologyField:
    """Fixed-tile D8 flow driven by elevation and an optional source callable."""

    __slots__ = ("_height", "_source", "_retention", "_tiles")

    def __init__(self, elevation, source=None, retention=None) -> None:
        sample = getattr(elevation, "sample", None)
        if not callable(sample):
            raise TypeError("elevation must provide sample(x, y)")
        if source is not None and not callable(source):
            raise TypeError("source must be callable or None")
        if retention is not None and not callable(retention):
            raise TypeError("retention must be callable or None")
        if retention is not None and source is None:
            raise ValueError("retention requires a source callable")
        fast_height = getattr(elevation, "elevation", None)
        if callable(fast_height):
            self._height = fast_height
        else:
            self._height = lambda x, y: float(sample(x, y).elevation)
        self._source = source
        self._retention = retention
        self._tiles: dict[tuple[int, int], tuple[float, ...]] = {}

    def _build_tile(self, tile_x: int, tile_y: int) -> tuple[float, ...]:
        side = HYDROLOGY_GRID_NODES
        spacing = HYDROLOGY_NODE_SPACING
        origin_x = tile_x * HYDROLOGY_TILE_SIZE - HYDROLOGY_TILE_ANCHOR
        origin_y = tile_y * HYDROLOGY_TILE_SIZE - HYDROLOGY_TILE_ANCHOR
        first_x = origin_x - HYDROLOGY_HALO_NODES * spacing
        first_y = origin_y - HYDROLOGY_HALO_NODES * spacing
        height = self._height
        source = self._source
        heights = [0.0] * (side * side)
        if source is None:
            for j in range(side):
                y = first_y + j * spacing
                row = j * side
                for i in range(side):
                    heights[row + i] = height(first_x + i * spacing, y)
            return tuple(_fill_and_route(heights, side))

        source_masses = [0.0] * (side * side)
        retention_callback = self._retention
        retention_grid = (
            [0.0] * (side * side) if retention_callback is not None else None
        )
        for j in range(side):
            y = first_y + j * spacing
            row = j * side
            for i in range(side):
                x = first_x + i * spacing
                elevation = height(x, y)
                index = row + i
                heights[index] = elevation
                if elevation < 0.0:
                    continue
                strength = float(source(x, y))
                if not math.isfinite(strength):
                    raise ValueError("source must return a finite mass")
                if strength <= 0.0:
                    source_masses[index] = 0.0
                elif strength >= 1.0:
                    source_masses[index] = 1.0
                else:
                    source_masses[index] = strength
                if retention_grid is not None:
                    fraction = float(retention_callback(x, y))
                    if not math.isfinite(fraction):
                        raise ValueError("retention must return a finite fraction")
                    retention_grid[index] = _clamp01(fraction)
        return tuple(
            _fill_and_route(
                heights,
                side,
                source_masses,
                retention_grid if retention_grid is not None else HYDROLOGY_RETENTION,
                reference=HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE,
            )
        )

    def _tile(self, tile_x: int, tile_y: int) -> tuple[float, ...]:
        key = (tile_x, tile_y)
        values = self._tiles.get(key)
        if values is not None:
            return values
        values = self._build_tile(tile_x, tile_y)
        if len(self._tiles) >= HYDROLOGY_TILE_CACHE_SIZE:
            # Insertion-ordered dict: drop the oldest memoised tile.
            self._tiles.pop(next(iter(self._tiles)))
        self._tiles[key] = values
        return values

    def sample(self, x: int | float, y: int | float) -> float:
        """Return flow in ``0..1`` at one world coordinate."""
        x = _validate_coordinate(x, "x")
        y = _validate_coordinate(y, "y")
        x_samples = _axis_blend(x)
        y_samples = _axis_blend(y)
        value = 0.0
        for tile_x, local_x, weight_x in x_samples:
            for tile_y, local_y, weight_y in y_samples:
                weight = weight_x * weight_y
                if weight <= 0.0:
                    continue
                values = self._tile(tile_x, tile_y)
                value += weight * _sample_tile_grid(values, local_x, local_y)
        return _clamp01(value)


__all__ = [
    "HYDROLOGY_ACCUMULATION_REFERENCE",
    "HYDROLOGY_BLEND_CELLS",
    "HYDROLOGY_DEPRESSION_EPSILON",
    "HYDROLOGY_GRID_NODES",
    "HYDROLOGY_HALO_NODES",
    "HYDROLOGY_NODE_SPACING",
    "HYDROLOGY_RETENTION",
    "HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE",
    "HYDROLOGY_TILE_ANCHOR",
    "HYDROLOGY_TILE_CACHE_SIZE",
    "HYDROLOGY_TILE_NODES",
    "HYDROLOGY_TILE_SIZE",
    "HydrologyField",
]
