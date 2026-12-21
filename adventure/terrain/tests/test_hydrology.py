"""Unit tests for the fixed-tile D8 flow field."""

from __future__ import annotations

import math
import time
import unittest

from adventure.terrain.fields import hydrology as hydrology_module
from adventure.terrain.fields.elevation import ElevationField
from adventure.terrain.fields.hydrology import (
    HYDROLOGY_ACCUMULATION_REFERENCE,
    HYDROLOGY_BLEND_CELLS,
    HYDROLOGY_GRID_NODES,
    HYDROLOGY_HALO_NODES,
    HYDROLOGY_NODE_SPACING,
    HYDROLOGY_RETENTION,
    HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE,
    HYDROLOGY_TILE_ANCHOR,
    HYDROLOGY_TILE_CACHE_SIZE,
    HYDROLOGY_TILE_NODES,
    HYDROLOGY_TILE_SIZE,
    HydrologyField,
    _fill_and_route,
)
from adventure.terrain.root import PlateField
from adventure.terrain.root.derive import SeedTree

SEED = 0x5EED_2026_12
GENERATOR = "terrain-v2"

# A single tile loads one height for each node of its halo grid.
_HEIGHT_CALLS_PER_TILE = HYDROLOGY_GRID_NODES ** 2
# The tile containing the synthetic features has edges at -64 and 192.
_TILE_EDGE = HYDROLOGY_TILE_SIZE - HYDROLOGY_TILE_ANCHOR


class _Height:
    __slots__ = ("elevation", "slope")

    def __init__(self, elevation: float, slope: float) -> None:
        self.elevation = float(elevation)
        self.slope = float(slope)


class _FakeElevation:
    """Only the documented ``sample(x, y).elevation`` protocol is required."""

    def __init__(self, function, *, seed: int = 0, slope: float = 0.0) -> None:
        self.function = function
        self.seed = seed
        self.slope = slope
        self.calls = 0

    def sample(self, x: float, y: float) -> _Height:
        self.calls += 1
        return _Height(self.function(float(x), float(y)), self.slope)


class _CountingSource:
    def __init__(self, function) -> None:
        self.function = function
        self.calls = 0

    def __call__(self, x: float, y: float) -> float:
        self.calls += 1
        return self.function(x, y)


class _FakeClimate:
    """Climate-style provider exposing a bound humidity(x, y) callable."""

    def __init__(self) -> None:
        self.calls = 0

    def humidity(self, x: float, y: float) -> float:
        self.calls += 1
        return min(1.0, max(0.0, 0.2 + 0.7 * (x - 64.0) / 128.0))


def _accumulation(value: float, reference: float) -> float:
    return math.expm1(value * math.log1p(reference))


# ----------------------------------------------------------------------
# Synthetic reliefs.  All heights stay well above sea level so every node
# is land unless a test deliberately returns a negative height.
# ----------------------------------------------------------------------
def _open_valley(x: float, y: float) -> float:
    """A graded valley running down the -y direction at x=128."""
    return 100.0 + 0.002 * (y - 128.0) + 0.05 * abs(x - 128.0)


def _ridge(x: float, y: float) -> float:
    """The mirror image: a crest at x=128 draining sideways."""
    return 100.0 + 0.002 * (y - 128.0) - 0.05 * abs(x - 128.0)


def _valley_with_pit(x: float, y: float) -> float:
    radius_squared = (x - 128.0) ** 2 + (y - 128.0) ** 2
    return _open_valley(x, y) - 5.0 * math.exp(-radius_squared / 300.0)


def _valley_across_tile_edge(x: float, y: float) -> float:
    return 100.0 + 0.002 * (y - 128.0) + 0.05 * abs(x - _TILE_EDGE)


def _flat(x: float, y: float) -> float:
    return 100.0


def _sloped_plane(x: float, y: float) -> float:
    return 100.0 + 0.01 * (x - 128.0) + 0.01 * (y - 128.0)


def _ocean(x: float, y: float) -> float:
    return -5.0


def _coast(x: float, y: float) -> float:
    return -1.0 if x < 128.0 else _open_valley(x, y)


class HydrologyFieldTests(unittest.TestCase):
    # ------------------------------------------------------------------
    # River-network shape
    # ------------------------------------------------------------------
    def test_open_valley_forms_a_high_accumulation_channel(self) -> None:
        valley = HydrologyField(_FakeElevation(_open_valley))
        ridge = HydrologyField(_FakeElevation(_ridge))
        for y in (176, 160, 144, 128, 112, 96):
            with self.subTest(y=y):
                channel = valley.sample(128, y)
                flank = valley.sample(160, y)
                crest = ridge.sample(128, y)
                # The valley axis is a connected high-accumulation chain.
                self.assertGreater(channel, 0.8)
                # It is much wetter than its flank and the ridge crest.
                self.assertGreater(channel - flank, 0.3)
                self.assertGreater(channel - crest, 0.5)
                self.assertLess(crest, 0.2)

    def test_accumulation_increases_downstream_along_the_channel(self) -> None:
        field = HydrologyField(_FakeElevation(_open_valley))
        upstream_to_downstream = (176, 160, 144, 128, 112, 96, 80, 64, 48, 32, 16)
        values = [field.sample(128, y) for y in upstream_to_downstream]
        for upstream, downstream in zip(values, values[1:]):
            self.assertLessEqual(upstream, downstream)
        self.assertGreater(values[-1], values[0] + 0.05)

    def test_ridges_and_interfluves_score_lower(self) -> None:
        valley = HydrologyField(_FakeElevation(_open_valley))
        ridge = HydrologyField(_FakeElevation(_ridge))
        for y in (160, 128, 96):
            with self.subTest(y=y):
                channel = valley.sample(128, y)
                interfluve = valley.sample(176, y)
                ridge_crest = ridge.sample(128, y)
                self.assertGreater(channel, interfluve)
                self.assertGreater(channel, ridge_crest)
                self.assertLess(ridge_crest, 0.2)

    # ------------------------------------------------------------------
    # Source strength and downstream retention
    # ------------------------------------------------------------------
    def test_wet_source_produces_more_flow_than_dry_source(self) -> None:
        wet = HydrologyField(
            _FakeElevation(_open_valley), source=lambda x, y: 1.0
        )
        dry = HydrologyField(
            _FakeElevation(_open_valley), source=lambda x, y: 0.2
        )
        for y in (176, 128, 80):
            with self.subTest(y=y):
                wet_channel = wet.sample(128, y)
                dry_channel = dry.sample(128, y)
                self.assertGreater(wet_channel, dry_channel)
                self.assertGreater(wet_channel - dry_channel, 0.05)
                self.assertGreater(wet.sample(160, y), dry.sample(160, y))

    def test_zero_and_very_dry_sources_produce_zero_or_weak_flow(self) -> None:
        zero = HydrologyField(
            _FakeElevation(_open_valley), source=lambda x, y: 0.0
        )
        for point in ((128, 128), (160, 128), (128, 64), (0, 0), (-100, 50)):
            with self.subTest(point=point):
                self.assertEqual(zero.sample(*point), 0.0)

        low = HydrologyField(
            _FakeElevation(_open_valley), source=lambda x, y: 0.0005
        )
        low_value = low.sample(128, 32)
        self.assertGreater(low_value, 0.0)
        self.assertLess(low_value, 0.5)

    def test_source_and_retention_defaults_preserve_legacy_accumulation(self) -> None:
        side = 5
        heights = [
            10.0 - 0.5 * j for j in range(side) for _ in range(side)
        ]
        implicit = _fill_and_route(heights, side)
        explicit = _fill_and_route(
            heights,
            side,
            [1.0] * (side * side),
            HYDROLOGY_RETENTION,
            reference=HYDROLOGY_ACCUMULATION_REFERENCE,
        )
        self.assertEqual(implicit, explicit)
        # Climate may supply a dry-region retention callable, but the field's
        # own default conserves mass exactly.
        self.assertEqual(HYDROLOGY_RETENTION, 1.0)
        self.assertGreater(HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE, 0.0)
        self.assertLess(
            HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE,
            HYDROLOGY_ACCUMULATION_REFERENCE,
        )

    def test_source_mass_is_not_squared_a_second_time(self) -> None:
        # The source callable already returns final source mass.  Accumulation
        # is linear in that mass, so doubling the source must double raw flow.
        weak = HydrologyField(
            _FakeElevation(_open_valley), source=lambda x, y: 0.10
        )
        strong = HydrologyField(
            _FakeElevation(_open_valley), source=lambda x, y: 0.20
        )
        point = (128, 64)
        reference = HYDROLOGY_SOURCE_ACCUMULATION_REFERENCE
        weak_raw = _accumulation(weak.sample(*point), reference)
        strong_raw = _accumulation(strong.sample(*point), reference)
        self.assertGreater(weak_raw, 0.0)
        self.assertLess(strong_raw, reference)
        self.assertAlmostEqual(strong_raw, 2.0 * weak_raw, places=6)

    def test_retention_reduces_downstream_flow(self) -> None:
        side = 11
        heights = [
            10.0 - 0.5 * j for j in range(side) for _ in range(side)
        ]
        sources = [1.0] * (side * side)
        reference = HYDROLOGY_ACCUMULATION_REFERENCE
        retention = 0.99
        unit = _fill_and_route(
            heights, side, sources, 1.0, reference=reference
        )
        retained = _fill_and_route(
            heights,
            side,
            sources,
            retention,
            reference=reference,
        )
        index = (side - 1) * side + side // 2
        unit_accumulation = _accumulation(unit[index], reference)
        retained_accumulation = _accumulation(retained[index], reference)
        # The top row is an outlet, so the bottom node receives 10 unit
        # sources with unit retention, each further attenuated for retention.
        self.assertAlmostEqual(unit_accumulation, side - 1, places=5)
        expected = sum(retention ** k for k in range(side - 1))
        self.assertAlmostEqual(retained_accumulation, expected, places=5)
        self.assertLess(retained[index], unit[index])

    def test_per_node_retention_grid_is_applied_per_step(self) -> None:
        side = 5
        heights = [
            10.0 - 0.5 * j for j in range(side) for _ in range(side)
        ]
        sources = [1.0] * (side * side)
        reference = HYDROLOGY_ACCUMULATION_REFERENCE
        # Only the top row is an outlet; interiors keep full or half their
        # flow depending on the per-node grid.
        full = _fill_and_route(
            heights, side, sources, [1.0] * (side * side), reference=reference
        )
        half = _fill_and_route(
            heights, side, sources, [0.5] * (side * side), reference=reference
        )
        index = (side - 1) * side + side // 2
        self.assertLess(
            _accumulation(half[index], reference),
            _accumulation(full[index], reference),
        )

    def test_retention_callable_and_validation(self) -> None:
        source = lambda x, y: 0.2
        conserved = HydrologyField(_FakeElevation(_open_valley), source=source)
        lossy = HydrologyField(
            _FakeElevation(_open_valley),
            source=source,
            retention=lambda x, y: 0.5,
        )
        point = (128, 64)
        self.assertGreater(conserved.sample(*point), lossy.sample(*point))
        with self.assertRaises(TypeError):
            HydrologyField(_FakeElevation(_open_valley), retention=0.9)
        with self.assertRaises(TypeError):
            HydrologyField(_FakeElevation(_open_valley), source=source, retention=0.9)
        with self.assertRaises(ValueError):
            HydrologyField(
                _FakeElevation(_open_valley),
                source=source,
                retention=lambda x, y: float("nan"),
            ).sample(128, 64)

    def test_confluences_add_without_duplication(self) -> None:
        side = 7
        heights = [
            10.0 + 0.5 * (6 - j) + 2.0 * abs(i - 3)
            for j in range(side)
            for i in range(side)
        ]
        count = side * side
        left = [0.0] * count
        right = [0.0] * count
        both = [0.0] * count
        left[3 * side + 2] = 0.5
        right[3 * side + 4] = 0.25
        both[3 * side + 2] = 0.5
        both[3 * side + 4] = 0.25

        reference = HYDROLOGY_ACCUMULATION_REFERENCE
        retention = 0.98
        left_values = _fill_and_route(
            heights, side, left, retention, reference=reference
        )
        right_values = _fill_and_route(
            heights, side, right, retention, reference=reference
        )
        both_values = _fill_and_route(
            heights, side, both, retention, reference=reference
        )
        center = 3 * side + 3
        left_accumulation = _accumulation(left_values[center], reference)
        right_accumulation = _accumulation(right_values[center], reference)
        both_accumulation = _accumulation(both_values[center], reference)
        self.assertGreater(left_accumulation, 0.0)
        self.assertGreater(right_accumulation, 0.0)
        self.assertAlmostEqual(
            both_accumulation,
            left_accumulation + right_accumulation,
            places=5,
        )
        self.assertAlmostEqual(
            both_accumulation,
            retention * (0.5 + 0.25),
            places=5,
        )

        # With unit retention, every source's mass reaches exactly one outlet:
        # D8 has one receiver, so flow is never copied downstream.
        uniform = [0.1] * count
        values = _fill_and_route(
            heights, side, uniform, 1.0, reference=reference
        )
        accumulations = [
            _accumulation(value, reference) for value in values
        ]
        boundary_total = sum(
            accumulations[j * side + i]
            for j in range(side)
            for i in range(side)
            if i in (0, side - 1) or j in (0, side - 1)
        )
        self.assertAlmostEqual(boundary_total, count * 0.1, places=5)

    def test_climate_style_source_callable_is_deterministic_and_cached(self) -> None:
        climate = _FakeClimate()
        field = HydrologyField(
            _FakeElevation(_open_valley), source=climate.humidity
        )
        points = [(128, 128), (160, 128), (64, 160), (128, 64)]
        values = [field.sample(x, y) for x, y in points]
        self.assertGreater(climate.calls, 0)
        for value in values:
            self.assertTrue(math.isfinite(value))
            self.assertGreaterEqual(value, 0.0)
            self.assertLessEqual(value, 1.0)

        calls = climate.calls
        self.assertEqual(field.sample(128, 128), values[0])
        self.assertEqual(climate.calls, calls)

        def humidity(x: float, y: float) -> float:
            return min(1.0, max(0.0, 0.2 + 0.7 * (x - 64.0) / 128.0))

        second = HydrologyField(_FakeElevation(_open_valley), source=humidity)
        reversed_field = HydrologyField(
            _FakeElevation(_open_valley), source=humidity
        )
        self.assertEqual(values, [second.sample(x, y) for x, y in points])
        self.assertEqual(
            list(
                reversed(
                    [reversed_field.sample(x, y) for x, y in reversed(points)]
                )
            ),
            values,
        )
        with self.assertRaises(TypeError):
            HydrologyField(_FakeElevation(_open_valley), source=1.0)

    def test_depression_filling_keeps_the_channel_connected(self) -> None:
        open_valley = HydrologyField(_FakeElevation(_open_valley))
        pitted = HydrologyField(_FakeElevation(_valley_with_pit))
        # A pit on the channel must be filled and passed through: the
        # downstream channel remains strong rather than dying at the pit.
        for y in (96, 64, 32):
            with self.subTest(y=y):
                self.assertGreater(pitted.sample(128, y), 0.8)
                self.assertGreaterEqual(
                    pitted.sample(128, y),
                    open_valley.sample(128, y) - 0.1,
                )
        self.assertGreater(pitted.sample(128, 128), 0.8)

    def test_depression_filling_routes_all_land_to_outlets(self) -> None:
        # Small grid with a deep interior pit and high perimeter outlets.
        side = 5
        heights = [2.0] * (side * side)
        for j in range(1, side - 1):
            for i in range(1, side - 1):
                heights[j * side + i] = 1.0
        heights[2 * side + 2] = 0.0
        values = _fill_and_route(heights, side)
        self.assertEqual(values, _fill_and_route(list(heights), side))

        log_reference = math.log1p(HYDROLOGY_ACCUMULATION_REFERENCE)
        accumulations = [
            math.expm1(value * log_reference) for value in values
        ]
        boundary_total = sum(
            accumulations[j * side + i]
            for j in range(side)
            for i in range(side)
            if i in (0, side - 1) or j in (0, side - 1)
        )
        # Every node's unit of upstream area reaches an outlet; a trapped
        # interior pit would make the boundary total smaller than 25.
        self.assertAlmostEqual(boundary_total, side * side, places=6)

    # ------------------------------------------------------------------
    # Ranges, oceans and coordinate handling
    # ------------------------------------------------------------------
    def test_flow_is_bounded_finite_and_ocean_is_zero(self) -> None:
        surfaces = (
            _open_valley,
            _ridge,
            _valley_with_pit,
            _flat,
            _sloped_plane,
            _ocean,
        )
        for function in surfaces:
            field = HydrologyField(_FakeElevation(function))
            for y in range(-128, 129, 64):
                for x in range(-128, 129, 64):
                    with self.subTest(function=function, x=x, y=y):
                        value = field.sample(x, y)
                        self.assertTrue(math.isfinite(value))
                        self.assertGreaterEqual(value, 0.0)
                        self.assertLessEqual(value, 1.0)

        ocean = HydrologyField(_FakeElevation(_ocean))
        for x, y in ((0, 0), (128, 128), (-200.5, 300.25)):
            with self.subTest(x=x, y=y):
                self.assertEqual(ocean.sample(x, y), 0.0)

    def test_coastal_land_drains_while_negative_cells_are_outlets(self) -> None:
        field = HydrologyField(_FakeElevation(_coast))
        self.assertEqual(field.sample(64, 128), 0.0)
        self.assertEqual(field.sample(120, 128), 0.0)
        self.assertGreater(field.sample(128, 128), 0.0)
        self.assertGreater(field.sample(132, 128), 0.0)

    def test_below_sea_level_contributes_and_routes_zero_with_source(self) -> None:
        ocean_source = _CountingSource(lambda x, y: 1.0)
        ocean = HydrologyField(
            _FakeElevation(_ocean), source=ocean_source
        )
        for x, y in ((0, 0), (128, 128), (-200.5, 300.25)):
            with self.subTest(x=x, y=y):
                self.assertEqual(ocean.sample(x, y), 0.0)
        # Source strength is never sampled for below-sea-level nodes.
        self.assertEqual(ocean_source.calls, 0)

        coast_source = _CountingSource(lambda x, y: 1.0)
        coast = HydrologyField(_FakeElevation(_coast), source=coast_source)
        self.assertEqual(coast.sample(64, 128), 0.0)
        self.assertGreater(coast.sample(128, 128), 0.0)
        self.assertGreater(coast_source.calls, 0)

    def test_flat_surface_is_bounded_and_repeatable(self) -> None:
        field = HydrologyField(_FakeElevation(_flat))
        values = [field.sample(x, y) for x, y in ((0, 0), (128, 128), (192, 192))]
        for value in values:
            self.assertTrue(math.isfinite(value))
            self.assertGreaterEqual(value, 0.0)
            self.assertLessEqual(value, 1.0)
        self.assertEqual(
            values,
            [field.sample(x, y) for x, y in ((0, 0), (128, 128), (192, 192))],
        )

    def test_determinism_float_coordinates_and_order_independence(self) -> None:
        points = [
            (0, 0),
            (13.5, -7.25),
            (-100.125, 64.0),
            (128, 128),
            (128.0, 128.0),
            (250.25, 128.75),
            (255.999, 127.001),
            (256.001, 127.001),
        ]
        first = HydrologyField(_FakeElevation(_open_valley))
        second = HydrologyField(_FakeElevation(_open_valley))
        first_values = [first.sample(x, y) for x, y in points]
        second_values = [second.sample(x, y) for x, y in points]
        self.assertEqual(first_values, second_values)
        self.assertEqual(first.sample(128, 128), first.sample(128.0, 128.0))

        reversed_field = HydrologyField(_FakeElevation(_open_valley))
        reversed_values = [
            reversed_field.sample(x, y) for x, y in reversed(points)
        ]
        self.assertEqual(list(reversed(reversed_values)), first_values)

    def test_tile_boundary_is_cross_faded(self) -> None:
        field = HydrologyField(_FakeElevation(_valley_across_tile_edge))
        boundary = _TILE_EDGE
        for y in (32, 96, 160):
            with self.subTest(y=y):
                left = field.sample(boundary - 1e-3, y)
                right = field.sample(boundary + 1e-3, y)
                # A hard tile seam would jump by ~0.25 here; the cross-fade
                # keeps the field continuous enough for terrain bands.
                self.assertLess(abs(left - right), 0.01)
        # The same cross-fade applies on the horizontal tile boundary.
        for x in (64, 160):
            with self.subTest(x=x):
                below = field.sample(x, boundary - 1e-3)
                above = field.sample(x, boundary + 1e-3)
                self.assertLess(abs(below - above), 0.01)

    # ------------------------------------------------------------------
    # Entropy ownership
    # ------------------------------------------------------------------
    def test_has_no_seed_noise_or_plate_dependency(self) -> None:
        for name in (
            "value_noise",
            "fractal_noise",
            "SeedTree",
            "derive_child",
            "PlateField",
        ):
            self.assertFalse(hasattr(hydrology_module, name))

        field = HydrologyField(_FakeElevation(_open_valley, seed=1))
        for name in ("root", "seed", "seeds", "noise", "_seed", "plates"):
            self.assertFalse(hasattr(field, name))

        # Hidden context (seed, slope) is ignored: only heights matter.
        left = HydrologyField(
            _FakeElevation(_open_valley, seed=1, slope=0.0)
        )
        right = HydrologyField(
            _FakeElevation(_open_valley, seed=999, slope=1.0)
        )
        for x, y in ((0, 0), (17.5, -3.25), (128, 128), (255.5, 128.5)):
            with self.subTest(x=x, y=y):
                self.assertEqual(left.sample(x, y), right.sample(x, y))

        with self.assertRaises(TypeError):
            HydrologyField(object())

    # ------------------------------------------------------------------
    # Sampling cost and pure caching
    # ------------------------------------------------------------------
    def test_sampling_is_cached_and_bounded(self) -> None:
        source = _FakeElevation(_open_valley)
        field = HydrologyField(source)
        first = field.sample(128.25, 128.5)
        first_calls = source.calls
        # One interior sample needs exactly one tile and no more.
        self.assertEqual(first_calls, _HEIGHT_CALLS_PER_TILE)

        self.assertEqual(field.sample(128.25, 128.5), first)
        self.assertEqual(source.calls, first_calls)
        field.sample(140.0, 140.0)  # same tile
        self.assertEqual(source.calls, first_calls)

        # Near an edge the adjacent tile is also needed, but only once.
        field.sample(_TILE_EDGE - 2.0, 128.0)
        after_edge = source.calls
        self.assertLessEqual(after_edge, first_calls + _HEIGHT_CALLS_PER_TILE)
        field.sample(_TILE_EDGE - 2.0, 128.0)
        self.assertEqual(source.calls, after_edge)

        self.assertGreater(HYDROLOGY_TILE_CACHE_SIZE, 0)
        # The result is reproducible by a fresh field with a fresh cache.
        fresh = HydrologyField(_FakeElevation(_open_valley))
        self.assertEqual(fresh.sample(128.25, 128.5), first)

    def test_real_elevation_source_integrates(self) -> None:
        plates = PlateField(SeedTree(SEED, GENERATOR))
        elevation = ElevationField(plates)
        field = HydrologyField(elevation)
        points = [(0, 0), (8, 0), (0, 8), (8, 8), (4.5, 4.5), (123.5, -456.25)]
        first_values = [field.sample(x, y) for x, y in points]
        for (x, y), value in zip(points, first_values):
            with self.subTest(x=x, y=y):
                self.assertTrue(math.isfinite(value))
                self.assertGreaterEqual(value, 0.0)
                self.assertLessEqual(value, 1.0)
                self.assertEqual(value, field.sample(x, y))

        other = HydrologyField(elevation)
        self.assertEqual(
            first_values, [other.sample(x, y) for x, y in points]
        )

    def test_one_real_tile_is_interactive(self) -> None:
        plates = PlateField(SeedTree(SEED + 1, GENERATOR))
        elevation = ElevationField(plates)
        field = HydrologyField(elevation)
        started = time.perf_counter()
        value = field.sample(128.0, 128.0)
        elapsed = time.perf_counter() - started
        self.assertTrue(math.isfinite(value))
        # Generous sanity bound: the measured local cost is about one second.
        self.assertLess(elapsed, 5.0)

    def test_coordinate_validation(self) -> None:
        field = HydrologyField(_FakeElevation(_open_valley))
        with self.assertRaises(TypeError):
            field.sample("123", 0)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            field.sample(True, 0)
        with self.assertRaises(ValueError):
            field.sample(float("nan"), 0)
        with self.assertRaises(ValueError):
            field.sample(0, float("inf"))

    def test_constant_tile_geometry_is_consistent(self) -> None:
        # Guard the documented tile geometry against accidental drift.
        self.assertEqual(
            HYDROLOGY_TILE_SIZE / HYDROLOGY_NODE_SPACING,
            HYDROLOGY_TILE_NODES,
        )
        self.assertEqual(
            HYDROLOGY_GRID_NODES,
            HYDROLOGY_TILE_NODES + 2 * HYDROLOGY_HALO_NODES + 1,
        )
        self.assertLessEqual(
            HYDROLOGY_BLEND_CELLS,
            HYDROLOGY_HALO_NODES * HYDROLOGY_NODE_SPACING,
        )


if __name__ == "__main__":
    unittest.main()
