"""Unit tests for elevation and slope derived from the root plate field."""

from __future__ import annotations

import math
import statistics
import unittest
from dataclasses import FrozenInstanceError, replace
from unittest import mock

from adventure.terrain.fields import elevation as elevation_module
from adventure.terrain.fields.elevation import (
    COAST_DETAIL_LABEL,
    COAST_NOISE_OCTAVES,
    COLLISION_UPLIFT,
    ELEVATION_MAX,
    ELEVATION_MIN,
    INTERIOR_DETAIL_LABEL,
    INTERIOR_DISTANCE,
    INTERIOR_NOISE_OCTAVES,
    RIDGE_DETAIL_LABEL,
    RIDGE_NOISE_OCTAVES,
    ElevationField,
    ElevationSample,
    _elevation_from_sample,
)
from adventure.terrain.root import (
    COLLISION,
    PLATE_CELL_SIZE,
    RIFT,
    TRANSFORM,
    PlateField,
)
from adventure.terrain.root.derive import SeedTree, derive_child

SEED = 0x5EED_2026_12
GENERATOR = "terrain-v2"

_GRID_EXTENT = 512
_GRID_STEP = 32
_NEAR_BOUNDARY = 8.0
_INTERIOR_MARGIN = INTERIOR_DISTANCE


def _grid_points():
    for y in range(-_GRID_EXTENT, _GRID_EXTENT + 1, _GRID_STEP):
        for x in range(-_GRID_EXTENT, _GRID_EXTENT + 1, _GRID_STEP):
            yield x, y


def _edge_sample(
    sample, kind: str, *, fraction: float = 0.9, distance: float = 0.0
):
    """Return the real sample at a chosen edge distance and boundary kind."""
    speed = math.hypot(sample.relative_motion_x, sample.relative_motion_y)
    if kind == COLLISION:
        normal_motion = -fraction * speed
    elif kind == RIFT:
        normal_motion = fraction * speed
    else:
        normal_motion = 0.0
    return replace(
        sample,
        boundary_distance=distance,
        boundary_kind=kind,
        relative_normal_motion=normal_motion,
    )


class ElevationFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seeds = SeedTree(SEED, GENERATOR)
        cls.plates = PlateField(cls.seeds)
        cls.field = ElevationField(cls.plates)
        cls.rows = []
        for x, y in _grid_points():
            plate_sample = cls.plates.sample(x, y)
            cls.rows.append((x, y, plate_sample, cls.field.sample(x, y)))

    # ------------------------------------------------------------------
    # Determinism, interface and ranges
    # ------------------------------------------------------------------
    def test_same_root_is_deterministic_and_float_folded(self) -> None:
        other = ElevationField(PlateField(SeedTree(SEED, GENERATOR)))
        points = [
            (0, 0),
            (123, -456),
            (-70_000, 90_000),
            (10**12 + 7, -(10**12) - 9),
        ]
        for x, y in points:
            with self.subTest(x=x, y=y):
                first = self.field.sample(x, y)
                self.assertEqual(first, self.field.sample(x, y))
                self.assertEqual(first, other.sample(x, y))
                self.assertEqual(
                    self.field.sample(float(x), float(y)).elevation,
                    first.elevation,
                )
                self.assertIsInstance(first, ElevationSample)
                self.assertEqual(
                    self.field.sample(x + 0.5, y - 0.25),
                    other.sample(x + 0.5, y - 0.25),
                )

    def test_different_root_changes_the_field(self) -> None:
        other = ElevationField(
            PlateField(SeedTree(SEED + 1, GENERATOR))
        )
        points = [(0, 0), (123, 456), (-300, 200), (17, -88)]
        changed = 0
        for x, y in points:
            with self.subTest(x=x, y=y):
                first = self.field.sample(x, y)
                second = other.sample(x, y)
                if (
                    abs(first.elevation - second.elevation) > 1e-12
                    or abs(first.slope - second.slope) > 1e-12
                ):
                    changed += 1
        self.assertGreater(changed, 0)

    def test_elevation_and_slope_ranges(self) -> None:
        for x, y, _, sample in self.rows:
            with self.subTest(x=x, y=y):
                self.assertTrue(math.isfinite(sample.elevation))
                self.assertTrue(math.isfinite(sample.slope))
                self.assertGreaterEqual(sample.elevation, ELEVATION_MIN)
                self.assertLessEqual(sample.elevation, ELEVATION_MAX)
                self.assertGreaterEqual(sample.slope, 0.0)
                self.assertLessEqual(sample.slope, 1.0)

    def test_plains_have_much_lower_slope_than_collision_belts(self) -> None:
        plains = [
            sample.slope
            for _, _, plate_sample, sample in self.rows
            if plate_sample.continental
            and plate_sample.boundary_distance > _INTERIOR_MARGIN
        ]
        collision_belts = [
            sample.slope
            for _, _, plate_sample, sample in self.rows
            if plate_sample.continental
            and plate_sample.boundary_distance < _NEAR_BOUNDARY
            and plate_sample.boundary_kind == COLLISION
        ]
        self.assertGreater(len(plains), 0)
        self.assertGreater(len(collision_belts), 0)
        plain_slope = statistics.mean(plains)
        mountain_slope = statistics.mean(collision_belts)
        self.assertGreater(mountain_slope, plain_slope * 2.0)
        # A documented tanh normalisation keeps both groups strictly in 0..1.
        self.assertLess(plain_slope, 0.5)
        self.assertLess(plain_slope, mountain_slope)

    def test_sample_is_frozen_and_validates_coordinates(self) -> None:
        sample = self.field.sample(0, 0)
        with self.assertRaises(FrozenInstanceError):
            sample.elevation = 1.0  # type: ignore[misc]
        with self.assertRaises(TypeError):
            self.field.sample("123", -456)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            self.field.sample(True, -456)
        with self.assertRaises(ValueError):
            self.field.sample(float("nan"), 0)
        with self.assertRaises(ValueError):
            self.field.sample(0, float("inf"))
        with self.assertRaises(TypeError):
            ElevationField(object())  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Plate-type interior invariants
    # ------------------------------------------------------------------
    def _deep_samples(self):
        return [
            (plate_sample, sample)
            for _, _, plate_sample, sample in self.rows
            if plate_sample.boundary_distance > _INTERIOR_MARGIN
        ]

    def test_continental_and_oceanic_interiors_are_both_represented(self) -> None:
        deep = self._deep_samples()
        continental = [s for p, s in deep if p.continental]
        oceanic = [s for p, s in deep if not p.continental]
        self.assertGreater(len(continental), 10)
        self.assertGreater(len(oceanic), 10)

    def test_continental_interiors_stay_above_sea(self) -> None:
        deep = self._deep_samples()
        continental = [s.elevation for p, s in deep if p.continental]
        self.assertGreater(len(continental), 0)
        # No large inland seas: every deep continental point is land.
        self.assertTrue(all(value > 0.0 for value in continental))
        self.assertGreater(statistics.mean(continental), 0.2)

    def test_oceanic_interiors_stay_below_sea(self) -> None:
        deep = self._deep_samples()
        oceanic = [s.elevation for p, s in deep if not p.continental]
        self.assertGreater(len(oceanic), 0)
        # No large land areas inside oceanic interiors.
        self.assertTrue(all(value < 0.0 for value in oceanic))
        self.assertLess(statistics.mean(oceanic), -0.2)

    def test_plate_interior_average_differs_by_plate_type(self) -> None:
        deep = self._deep_samples()
        continental = [s.elevation for p, s in deep if p.continental]
        oceanic = [s.elevation for p, s in deep if not p.continental]
        self.assertGreater(
            statistics.mean(continental), statistics.mean(oceanic) + 0.4
        )

    # ------------------------------------------------------------------
    # Causal boundaries and seams
    # ------------------------------------------------------------------
    def test_collision_raises_and_rift_lowers_near_boundary(self) -> None:
        base = self.plates.sample(123, -456)
        point = replace(base, x=333.5, y=-777.25)
        collision = _edge_sample(point, COLLISION)
        transform = _edge_sample(point, TRANSFORM)
        rift = _edge_sample(point, RIFT)

        collision_height = _elevation_from_sample(collision)
        transform_height = _elevation_from_sample(transform)
        rift_height = _elevation_from_sample(rift)

        self.assertGreater(collision_height, transform_height)
        self.assertGreater(transform_height, rift_height)
        # Collision uplift is substantial relative to the flat transform case.
        self.assertGreater(
            collision_height - transform_height, 0.2 * COLLISION_UPLIFT
        )

        # The same causal shift must fade out in the plate interior.
        deep_distance = INTERIOR_DISTANCE + 16.0
        deep_collision = _elevation_from_sample(
            _edge_sample(point, COLLISION, distance=deep_distance)
        )
        deep_rift = _elevation_from_sample(
            _edge_sample(point, RIFT, distance=deep_distance)
        )
        self.assertAlmostEqual(deep_collision, deep_rift, places=12)

    def test_boundary_elevation_does_not_depend_on_owning_plate_type(self) -> None:
        # At the edge the plate-type base has faded to zero and only pair-scoped
        # detail remains, so both sides of a boundary see the same height.
        base = self.plates.sample(123, -456)
        edge = _edge_sample(
            replace(base, x=333.5, y=-777.25), COLLISION
        )
        continental_side = replace(
            edge,
            continental=True,
            neighbor_continental=False,
            plate_id=edge.plate_id ^ 0x1111,
            age=0.1,
            thickness=0.1,
        )
        oceanic_side = replace(
            edge,
            continental=False,
            neighbor_continental=True,
            plate_id=edge.plate_id ^ 0x2222,
            age=0.9,
            thickness=0.9,
        )
        self.assertAlmostEqual(
            _elevation_from_sample(continental_side),
            _elevation_from_sample(oceanic_side),
            places=12,
        )

    # ------------------------------------------------------------------
    # Entropy ownership
    # ------------------------------------------------------------------
    def test_interior_and_boundary_keys_own_their_own_detail(self) -> None:
        base = self.plates.sample(123, -456)
        point = replace(base, x=333.5, y=-777.25)
        edge = _edge_sample(point, COLLISION)
        deep = replace(edge, boundary_distance=INTERIOR_DISTANCE + 16.0)

        # Deep interior: pair-scoped boundary keys cannot affect the height...
        self.assertEqual(
            _elevation_from_sample(deep),
            _elevation_from_sample(replace(deep, pair_id=deep.pair_id ^ 0xABCD)),
        )
        # ...but the plate-scoped interior key does.
        self.assertNotEqual(
            _elevation_from_sample(deep),
            _elevation_from_sample(replace(deep, plate_id=deep.plate_id ^ 0xABCD)),
        )

        # At the boundary the relationship is reversed.
        self.assertEqual(
            _elevation_from_sample(edge),
            _elevation_from_sample(replace(edge, plate_id=edge.plate_id ^ 0xABCD)),
        )
        self.assertNotEqual(
            _elevation_from_sample(edge),
            _elevation_from_sample(replace(edge, pair_id=edge.pair_id ^ 0xABCD)),
        )

    def test_noise_seeds_are_plate_and_boundary_keys_not_root(self) -> None:
        base = self.plates.sample(123, -456)
        point = replace(base, x=333.5, y=-777.25)
        edge = _edge_sample(point, COLLISION)
        deep = replace(edge, boundary_distance=INTERIOR_DISTANCE + 16.0)

        def collect_seeds(sample):
            seeds: list[int] = []

            def fake_value_noise(seed, x, y, scale, salt=0, *, linear=False):
                seeds.append(seed)
                return 0.5

            with mock.patch.object(
                elevation_module, "value_noise", side_effect=fake_value_noise
            ):
                _elevation_from_sample(sample)
            return seeds

        interior_seeds = collect_seeds(deep)
        expected_interior = {
            deep.plate_key(INTERIOR_DETAIL_LABEL, octave)
            for octave in range(INTERIOR_NOISE_OCTAVES)
        }
        self.assertEqual(
            len(interior_seeds), INTERIOR_NOISE_OCTAVES
        )
        self.assertEqual(set(interior_seeds), expected_interior)

        edge_seeds = collect_seeds(edge)
        expected_edge = {
            edge.boundary_key(COAST_DETAIL_LABEL, octave)
            for octave in range(COAST_NOISE_OCTAVES)
        } | {
            edge.boundary_key(RIDGE_DETAIL_LABEL, octave)
            for octave in range(RIDGE_NOISE_OCTAVES)
        }
        self.assertEqual(len(edge_seeds), len(expected_edge))
        self.assertEqual(set(edge_seeds), expected_edge)

        # None of the keys is the raw world root or a child of it.
        for seed in interior_seeds + edge_seeds:
            self.assertNotEqual(seed, self.seeds.root)
            self.assertNotEqual(seed, derive_child(self.seeds.root, "elevation", 0))

    def test_field_does_not_hold_or_expose_a_root(self) -> None:
        for name in ("root", "_root", "seeds", "_seeds", "seed_tree"):
            self.assertFalse(hasattr(self.field, name))
        self.assertNotIn("root", ElevationField.__slots__)
        for name in ("root", "seeds", "seed_tree"):
            self.assertFalse(hasattr(self.field.sample(0, 0), name))


if __name__ == "__main__":
    unittest.main()
