"""Unit tests for the root plate field."""

from __future__ import annotations

import math
import unittest
from dataclasses import FrozenInstanceError

from adventure.terrain.root import (
    BOUNDARY_KINDS,
    COLLISION,
    MAX_MOTION_SPEED,
    MIN_MOTION_SPEED,
    PLATE_CELL_SIZE,
    PLATE_JITTER,
    RIFT,
    TRANSFORM,
    TRANSFORM_BAND,
    PlateField,
    PlateSample,
)
from adventure.terrain.root.derive import SeedTree, derive_child
from adventure.terrain.root.plate_field import _plate_at

SEED = 0x5EED_2026_12
GENERATOR = "terrain-v2"

# Grid used by the locality, ownership and classification tests.  Sampling a
# 1024x1024-cell region (step 32) covers dozens of plates and their edges.
_GRID_EXTENT = 512
_GRID_STEP = 32
# Wider than the field's 5x5 search, used to verify that the selected edge is
# the true nearest half-plane boundary and not an artefact of the search box.
_BRUTE_FORCE_RADIUS = 4


def _grid_points():
    for y in range(-_GRID_EXTENT, _GRID_EXTENT + 1, _GRID_STEP):
        for x in range(-_GRID_EXTENT, _GRID_EXTENT + 1, _GRID_STEP):
            yield x, y


def _brute_force_edges(seeds: SeedTree, x: int, y: int, radius: int):
    """Return own/second-nearest seeds plus the true nearest-edge seed.

    This is a test oracle built from the same seed records but a larger
    lattice neighbourhood than the implementation searches.  It returns
    ``(own, second, edge, edge_distance, second_distance)`` where ``second``
    is the second-nearest seed by raw distance and ``edge`` is the seed whose
    bisector half-plane is closest.
    """
    cell = PLATE_CELL_SIZE
    base_x = x // cell
    base_y = y // cell
    candidates = []
    for cell_y in range(base_y - radius, base_y + radius + 1):
        for cell_x in range(base_x - radius, base_x + radius + 1):
            plate = _plate_at(seeds, cell_x, cell_y)
            dx = plate.seed_x - x
            dy = plate.seed_y - y
            candidates.append((dx * dx + dy * dy, plate.plate_id, plate))
    candidates.sort(key=lambda item: (item[0], item[1]))
    own = candidates[0][2]
    own_distance_sq = candidates[0][0]
    second = candidates[1][2]
    edges = []
    second_distance = 0.0
    for distance_sq, plate_id, plate in candidates[1:]:
        separation = math.hypot(plate.seed_x - own.seed_x, plate.seed_y - own.seed_y)
        # Half-plane distance: (|p-s|^2 - |p-own|^2) / (2 * |s-own|).
        distance = max(0.0, (distance_sq - own_distance_sq) / (2.0 * separation))
        edges.append((distance, plate_id, plate))
        if plate_id == second.plate_id:
            second_distance = distance
    edges.sort(key=lambda item: (item[0], item[1]))
    edge_distance, _, edge = edges[0]
    return own, second, edge, edge_distance, second_distance


class PlateFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seeds = SeedTree(SEED, GENERATOR)
        cls.field = PlateField(cls.seeds)
        cls.grid = tuple(cls.field.sample(x, y) for x, y in _grid_points())

    # ------------------------------------------------------------------
    # Determinism and infinite map
    # ------------------------------------------------------------------
    def test_same_root_seed_is_deterministic(self) -> None:
        other = PlateField(SeedTree(SEED, GENERATOR))
        points = [
            (0, 0),
            (1, 1),
            (-1, -1),
            (123, 456),
            (-70_000, 90_000),
            (10**12 + 7, -(10**12) - 9),
        ]
        for x, y in points:
            with self.subTest(x=x, y=y):
                first = self.field.sample(x, y)
                self.assertEqual(first, self.field.sample(x, y))
                self.assertEqual(first, other.sample(x, y))
                self.assertIsInstance(first, PlateSample)

    def test_different_root_seeds_change_the_field(self) -> None:
        other = PlateField(SeedTree(SEED + 1, GENERATOR))
        self.assertNotEqual(
            self.field.sample(0, 0).plate_id, other.sample(0, 0).plate_id
        )
        self.assertNotEqual(self.field.sample(0, 0), other.sample(0, 0))
        # The generator ID is part of the root domain as well.
        other_generator = PlateField(SeedTree(SEED, "terrain-v3"))
        self.assertNotEqual(
            self.field.sample(0, 0).plate_id,
            other_generator.sample(0, 0).plate_id,
        )

    def test_far_coordinates_are_well_defined(self) -> None:
        points = [
            (10**9, 10**9),
            (-(10**12), 10**12 + 12_345),
            (2**61, -(2**61)),
            (10**30, -(10**30)),
        ]
        origin = self.field.sample(0, 0)
        far_ids = set()
        for x, y in points:
            with self.subTest(x=x, y=y):
                sample = self.field.sample(x, y)
                self.assertEqual(sample.x, x)
                self.assertEqual(sample.y, y)
                self.assertEqual(sample, self.field.sample(x, y))
                self.assertGreaterEqual(sample.boundary_distance, 0.0)
                self.assertIn(sample.boundary_kind, BOUNDARY_KINDS)
                self.assertNotEqual(sample.plate_id, origin.plate_id)
                far_ids.add(sample.plate_id)
                for value in (
                    sample.seed_x,
                    sample.seed_y,
                    sample.neighbor_seed_x,
                    sample.neighbor_seed_y,
                    sample.boundary_distance,
                ):
                    self.assertTrue(math.isfinite(value))
                for value in (
                    sample.age,
                    sample.neighbor_age,
                    sample.thickness,
                    sample.neighbor_thickness,
                    sample.motion_x,
                    sample.motion_y,
                    sample.neighbor_motion_x,
                    sample.neighbor_motion_y,
                    sample.boundary_normal_x,
                    sample.boundary_normal_y,
                ):
                    self.assertTrue(math.isfinite(value))
        # A finite global plate table would repeat; an infinite field does not.
        self.assertEqual(len(far_ids), len(points))

    # ------------------------------------------------------------------
    # Plate attributes and lattice placement
    # ------------------------------------------------------------------
    def test_both_plate_types_occur_broadly(self) -> None:
        continental = 0
        oceanic = 0
        total = 0
        for lattice_y in range(-12, 12):
            for lattice_x in range(-12, 12):
                x = lattice_x * PLATE_CELL_SIZE + PLATE_CELL_SIZE // 2
                y = lattice_y * PLATE_CELL_SIZE + PLATE_CELL_SIZE // 2
                sample = self.field.sample(x, y)
                total += 1
                if sample.continental:
                    continental += 1
                else:
                    oceanic += 1
                self.assertEqual(
                    sample.plate_type,
                    "continental" if sample.continental else "oceanic",
                )
        self.assertGreater(continental, total // 4)
        self.assertGreater(oceanic, total // 4)

    def test_seed_is_inside_its_lattice_cell_and_jitter_is_bounded(self) -> None:
        cell = float(PLATE_CELL_SIZE)
        for sample in self.grid:
            with self.subTest(x=sample.x, y=sample.y):
                self.assertEqual(sample.lattice_x, math.floor(sample.seed_x / cell))
                self.assertEqual(sample.lattice_y, math.floor(sample.seed_y / cell))
                self.assertEqual(
                    sample.neighbor_lattice_x,
                    math.floor(sample.neighbor_seed_x / cell),
                )
                self.assertEqual(
                    sample.neighbor_lattice_y,
                    math.floor(sample.neighbor_seed_y / cell),
                )
                center_x = (sample.lattice_x + 0.5) * cell
                center_y = (sample.lattice_y + 0.5) * cell
                self.assertLessEqual(
                    abs(sample.seed_x - center_x), PLATE_JITTER * cell + 1e-6
                )
                self.assertLessEqual(
                    abs(sample.seed_y - center_y), PLATE_JITTER * cell + 1e-6
                )
                self.assertEqual(
                    sample.neighbor_lattice,
                    (
                        sample.neighbor_lattice_x,
                        sample.neighbor_lattice_y,
                    ),
                )

    def test_attribute_ranges_and_motion_bounds(self) -> None:
        for sample in self.grid:
            with self.subTest(x=sample.x, y=sample.y):
                self.assertGreaterEqual(sample.age, 0.0)
                self.assertLess(sample.age, 1.0)
                self.assertGreaterEqual(sample.neighbor_age, 0.0)
                self.assertLess(sample.neighbor_age, 1.0)
                self.assertGreaterEqual(sample.thickness, 0.0)
                self.assertLess(sample.thickness, 1.0)
                for motion_x, motion_y in (
                    (sample.motion_x, sample.motion_y),
                    (sample.neighbor_motion_x, sample.neighbor_motion_y),
                ):
                    speed = math.hypot(motion_x, motion_y)
                    self.assertGreaterEqual(speed, MIN_MOTION_SPEED - 1e-12)
                    self.assertLessEqual(speed, MAX_MOTION_SPEED + 1e-12)
                self.assertNotEqual(sample.plate_id, sample.neighbor_id)
                self.assertEqual(sample.motion, (sample.motion_x, sample.motion_y))
                self.assertEqual(
                    sample.neighbor_motion,
                    (sample.neighbor_motion_x, sample.neighbor_motion_y),
                )
                # British-spelling aliases stay in sync.
                self.assertEqual(sample.neighbour_id, sample.neighbor_id)
                self.assertEqual(
                    sample.neighbour_continental, sample.neighbor_continental
                )
                self.assertEqual(sample.neighbour_motion_x, sample.neighbor_motion_x)
                self.assertEqual(sample.neighbour_motion_y, sample.neighbor_motion_y)

    def test_own_plate_is_nearest_and_boundary_neighbour_is_distinct(self) -> None:
        for sample in self.grid:
            with self.subTest(x=sample.x, y=sample.y):
                own_dx = sample.x - sample.seed_x
                own_dy = sample.y - sample.seed_y
                neighbor_dx = sample.x - sample.neighbor_seed_x
                neighbor_dy = sample.y - sample.neighbor_seed_y
                own_distance = math.hypot(own_dx, own_dy)
                neighbor_distance = math.hypot(neighbor_dx, neighbor_dy)
                self.assertLessEqual(own_distance, neighbor_distance + 1e-9)
                self.assertEqual(sample.neighbor_id != sample.plate_id, True)
                self.assertGreaterEqual(sample.boundary_distance, 0.0)
                self.assertNotEqual(sample.pair_id, sample.plate_id)

    def test_boundary_neighbour_is_the_nearest_voronoi_edge(self) -> None:
        differs_from_second = 0
        for x, y in _grid_points():
            own, second, edge, edge_distance, second_distance = _brute_force_edges(
                self.seeds, x, y, _BRUTE_FORCE_RADIUS
            )
            sample = self.field.sample(x, y)
            with self.subTest(x=x, y=y):
                # The owner is still the nearest seed.
                self.assertEqual(sample.plate_id, own.plate_id)
                # The neighbour is the half-plane argmin, not candidates[1].
                self.assertEqual(sample.neighbor_id, edge.plate_id)
                self.assertAlmostEqual(
                    sample.boundary_distance, edge_distance, places=6
                )
                if edge.plate_id != second.plate_id:
                    differs_from_second += 1
                    self.assertNotEqual(sample.neighbor_id, second.plate_id)
                    self.assertGreaterEqual(
                        second_distance, sample.boundary_distance - 1e-9
                    )
        # The second-nearest seed is frequently not the edge-defining seed.
        self.assertGreater(differs_from_second, 0)

    def test_boundary_distance_is_the_distance_to_the_bisector(self) -> None:
        for sample in self.grid:
            with self.subTest(x=sample.x, y=sample.y):
                edge_x = sample.neighbor_seed_x - sample.seed_x
                edge_y = sample.neighbor_seed_y - sample.seed_y
                separation = math.hypot(edge_x, edge_y)
                normal_x = edge_x / separation
                normal_y = edge_y / separation
                mid_x = 0.5 * (sample.seed_x + sample.neighbor_seed_x)
                mid_y = 0.5 * (sample.seed_y + sample.neighbor_seed_y)
                expected = abs(
                    (sample.x - mid_x) * normal_x + (sample.y - mid_y) * normal_y
                )
                self.assertAlmostEqual(sample.boundary_distance, expected, places=6)
                self.assertAlmostEqual(
                    math.hypot(sample.boundary_normal_x, sample.boundary_normal_y),
                    1.0,
                    places=9,
                )
                self.assertAlmostEqual(
                    sample.boundary_normal_x * sample.boundary_tangent_x
                    + sample.boundary_normal_y * sample.boundary_tangent_y,
                    0.0,
                    places=9,
                )

    # ------------------------------------------------------------------
    # Causal boundary classification
    # ------------------------------------------------------------------
    def test_boundary_kind_matches_projected_relative_motion(self) -> None:
        seen = {COLLISION: 0, RIFT: 0, TRANSFORM: 0}
        for sample in self.grid:
            with self.subTest(x=sample.x, y=sample.y):
                self.assertIn(sample.boundary_kind, BOUNDARY_KINDS)
                seen[sample.boundary_kind] += 1
                relative_x = sample.neighbor_motion_x - sample.motion_x
                relative_y = sample.neighbor_motion_y - sample.motion_y
                self.assertAlmostEqual(sample.relative_motion_x, relative_x, places=12)
                self.assertAlmostEqual(sample.relative_motion_y, relative_y, places=12)
                normal = (
                    relative_x * sample.boundary_normal_x
                    + relative_y * sample.boundary_normal_y
                )
                self.assertAlmostEqual(sample.relative_normal_motion, normal, places=12)
                speed = math.hypot(relative_x, relative_y)
                self.assertGreater(speed, 0.0)
                if sample.boundary_kind == COLLISION:
                    self.assertLess(normal, -TRANSFORM_BAND * speed)
                elif sample.boundary_kind == RIFT:
                    self.assertGreater(normal, TRANSFORM_BAND * speed)
                else:
                    self.assertLessEqual(abs(normal), TRANSFORM_BAND * speed)
        # The field must produce all three causal boundary kinds.
        for kind in BOUNDARY_KINDS:
            self.assertGreater(seen[kind], 0, f"no {kind} boundary samples")

    # ------------------------------------------------------------------
    # Detail ownership / key locality
    # ------------------------------------------------------------------
    def test_interior_key_is_stable_within_one_plate(self) -> None:
        groups: dict[int, list[PlateSample]] = {}
        for sample in self.grid:
            groups.setdefault(sample.plate_id, []).append(sample)
        multi_point_plates = [group for group in groups.values() if len(group) > 1]
        self.assertGreater(len(multi_point_plates), 0)

        plate_keys: dict[int, int] = {}
        plates_with_multiple_neighbors = 0
        for plate_id, group in groups.items():
            with self.subTest(plate_id=plate_id):
                first = group[0]
                expected = first.plate_key("interior", 7)
                for sample in group:
                    self.assertEqual(sample.plate_key("interior", 7), expected)
                    self.assertEqual(
                        sample.plate_key("another-label", -3, 11),
                        first.plate_key("another-label", -3, 11),
                    )
                    # Plate-scoped attributes are constant inside the plate.
                    self.assertEqual(sample.lattice, first.lattice)
                    self.assertEqual(sample.seed, first.seed)
                    self.assertEqual(sample.continental, first.continental)
                    self.assertEqual(sample.age, first.age)
                    self.assertEqual(sample.thickness, first.thickness)
                    self.assertEqual(sample.motion, first.motion)
                plate_keys[plate_id] = expected
                if len({sample.neighbor_id for sample in group}) > 1:
                    plates_with_multiple_neighbors += 1
        # Interior keys are stable even when the boundary neighbour varies.
        self.assertGreater(plates_with_multiple_neighbors, 0)
        # Different plates get different interior keys for the same request.
        self.assertEqual(len(set(plate_keys.values())), len(plate_keys))

    def test_plate_key_is_a_child_of_the_plate_id(self) -> None:
        sample = self.field.sample(123, -456)
        for label, parts in (
            ("elevation", ()),
            ("elevation", (3, -4)),
            ("detail", (10**12,)),
        ):
            with self.subTest(label=label, parts=parts):
                self.assertEqual(
                    sample.plate_key(label, *parts),
                    derive_child(sample.plate_id, label, *parts),
                )
                key = sample.plate_key(label, *parts)
                self.assertGreaterEqual(key, 0)
                self.assertLess(key, 1 << 64)
        self.assertNotEqual(sample.plate_key("a"), sample.plate_key("b"))
        self.assertNotEqual(sample.plate_key("a", 1), sample.plate_key("a", 2))

    def test_boundary_key_is_stable_for_one_unordered_pair(self) -> None:
        groups: dict[tuple[int, int], list[PlateSample]] = {}
        for sample in self.grid:
            pair = (
                min(sample.plate_id, sample.neighbor_id),
                max(sample.plate_id, sample.neighbor_id),
            )
            groups.setdefault(pair, []).append(sample)
        self.assertGreater(len(groups), 0)

        pair_keys: dict[tuple[int, int], int] = {}
        swapped_pairs = 0
        for pair, group in groups.items():
            with self.subTest(pair=pair):
                first = group[0]
                expected = first.boundary_key("boundary", 5)
                for sample in group:
                    self.assertEqual(sample.boundary_key("boundary", 5), expected)
                    self.assertEqual(
                        sample.boundary_key("other", -1, 2),
                        first.boundary_key("other", -1, 2),
                    )
                pair_keys[pair] = expected
                orientations = {sample.plate_id for sample in group}
                if len(orientations) == 2:
                    swapped_pairs += 1
        # Some pair must be sampled from both sides, and both sides must share
        # the same boundary keys.
        self.assertGreater(swapped_pairs, 0)
        self.assertEqual(len(set(pair_keys.values())), len(pair_keys))

    def test_boundary_key_is_a_child_of_the_pair_id(self) -> None:
        sample = self.field.sample(123, -456)
        self.assertEqual(
            sample.boundary_key("boundary", 9),
            derive_child(sample.pair_id, "boundary", 9),
        )
        self.assertNotEqual(sample.boundary_key("a"), sample.boundary_key("b"))

    # ------------------------------------------------------------------
    # Roots stay private
    # ------------------------------------------------------------------
    def test_no_raw_root_exposure(self) -> None:
        sample = self.field.sample(123, -456)
        self.assertFalse(hasattr(sample, "root"))
        self.assertFalse(hasattr(sample, "seed_tree"))
        self.assertFalse(hasattr(self.field, "root"))
        self.assertFalse(hasattr(self.field, "seeds"))
        self.assertNotIn("root", PlateSample.__dataclass_fields__)

        for key in (
            sample.plate_key("elevation", 1),
            sample.boundary_key("elevation", 1),
        ):
            self.assertNotEqual(key, self.seeds.root)
            self.assertNotEqual(key, derive_child(self.seeds.root, "elevation", 1))
            self.assertNotEqual(key, self.seeds.derive("elevation", 1))

        # Keys must change when the root seed changes.
        other = PlateField(SeedTree(SEED + 1, GENERATOR)).sample(123, -456)
        self.assertNotEqual(
            sample.plate_key("elevation", 1), other.plate_key("elevation", 1)
        )
        self.assertNotEqual(
            sample.boundary_key("elevation", 1), other.boundary_key("elevation", 1)
        )

    # ------------------------------------------------------------------
    # Validation and immutability
    # ------------------------------------------------------------------
    def test_coordinate_validation_and_float_sampling(self) -> None:
        sample = self.field.sample(123, -456)
        self.assertEqual(self.field.sample(123.0, -456.0), sample)
        fractional = self.field.sample(123.5, -456.25)
        self.assertEqual(fractional, self.field.sample(123.5, -456.25))
        self.assertGreaterEqual(fractional.boundary_distance, 0.0)

        with self.assertRaises(TypeError):
            self.field.sample("123", -456)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            self.field.sample(True, -456)
        with self.assertRaises(ValueError):
            self.field.sample(float("nan"), 0)
        with self.assertRaises(ValueError):
            self.field.sample(0, float("inf"))
        with self.assertRaises(TypeError):
            PlateField(object())  # type: ignore[arg-type]

    def test_plate_sample_is_frozen(self) -> None:
        sample = self.field.sample(0, 0)
        with self.assertRaises(FrozenInstanceError):
            sample.age = 0.5  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            sample.plate_id = 1  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
