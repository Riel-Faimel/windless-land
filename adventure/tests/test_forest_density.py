"""Climate-dependent tree density, canopy climate and forest-cover tests."""

from __future__ import annotations

import statistics
import tempfile
import unittest
from pathlib import Path

from adventure.actors import Actor
from adventure.entities import (
    FOREST_COVER_CELL_SIZE,
    TREE_CONIFER_BELOW_SOLAR_ENERGY,
    TREE_CONIFER_BELOW_TEMPERATURE,
    TREE_DENSITY,
    TREE_LABEL,
    TREE_SOLAR_ENERGY_MIN,
    TREE_TEMPERATURE_MIN,
    forest_cover,
    tree_is_conifer,
    tree_probability,
    tree_suitability,
    tree_variant,
)
from adventure.seeds import seed_value
from adventure.terrain import CHUNK_SIZE
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.root.derive import SeedTree
from adventure.world import World


def _sample(
    temperature: float = 0.70,
    humidity: float = 0.80,
    solar_energy: float = 8.0,
) -> FieldSample:
    return FieldSample(
        elevation=0.3,
        slope=0.1,
        temperature=temperature,
        humidity=humidity,
        flow=0.2,
        wind_x=0.0,
        wind_y=0.0,
        solar_energy=solar_energy,
    )


def _cover_tree() -> SeedTree:
    return SeedTree(seed_value("forest-cover-test"), "entities-test")


class TreeSuitabilityTests(unittest.TestCase):
    def test_optimal_climate_reaches_density_and_cover_scales_it(self) -> None:
        optimal = _sample()
        self.assertEqual(tree_suitability(optimal, "grass"), 1.0)
        self.assertEqual(
            tree_probability(optimal, 1.0, terrain_key="grass"), TREE_DENSITY
        )
        self.assertEqual(
            tree_probability(optimal, 0.5, terrain_key="grass"),
            TREE_DENSITY * 0.5,
        )
        # Density is the optimal-condition upper bound for every cover value.
        for cover in (0.0, 0.2, 0.75, 1.0, 1.5, -1.0):
            probability = tree_probability(
                optimal, cover, terrain_key="grass"
            )
            self.assertGreaterEqual(probability, 0.0)
            self.assertLessEqual(probability, TREE_DENSITY)
        self.assertEqual(tree_probability(optimal, 0.0), 0.0)
        # Pure/deterministic: repeated calls and equal samples agree.
        self.assertEqual(
            tree_suitability(_sample(), "grass"), tree_suitability(_sample(), "grass")
        )
        self.assertEqual(
            tree_probability(_sample(), 0.37, terrain_key="grass"),
            tree_probability(_sample(), 0.37, terrain_key="grass"),
        )

    def test_probability_increases_with_each_environment_field(self) -> None:
        temperature_values = (0.25, 0.32, 0.40, 0.46, 0.50)
        humidity_values = (0.18, 0.24, 0.32, 0.42, 0.55)
        solar_values = (4.75, 4.95, 5.40, 6.00, 6.30)
        for name, values, field in (
            ("temperature", temperature_values, "temperature"),
            ("humidity", humidity_values, "humidity"),
            ("solar_energy", solar_values, "solar_energy"),
        ):
            with self.subTest(field=name):
                probabilities = [
                    tree_probability(
                        _sample(**{field: value}), 0.8, terrain_key="grass"
                    )
                    for value in values
                ]
                for earlier, later in zip(probabilities, probabilities[1:]):
                    self.assertLess(earlier, later)
                self.assertLessEqual(probabilities[-1], TREE_DENSITY * 0.8)

        # Holding the other fields fixed, a dry warm site is below a wet one.
        dry = _sample(temperature=0.7, humidity=0.18, solar_energy=8.0)
        wet = _sample(temperature=0.7, humidity=0.8, solar_energy=8.0)
        self.assertLess(
            tree_probability(dry, 0.6, terrain_key="grass"),
            tree_probability(wet, 0.6, terrain_key="grass"),
        )

    def test_rainy_warm_sites_are_denser_than_cold_and_polar(self) -> None:
        warm_wet = _sample(temperature=0.7, humidity=0.8, solar_energy=8.0)
        cold = _sample(temperature=0.32, humidity=1.0, solar_energy=5.22)
        polar = _sample(temperature=0.0, humidity=0.8, solar_energy=4.14)
        warm_p = tree_probability(warm_wet, 0.7, terrain_key="grass")
        cold_p = tree_probability(cold, 0.7, terrain_key="grass")
        self.assertEqual(warm_p, TREE_DENSITY * 0.7)
        self.assertGreater(cold_p, 0.0)
        self.assertLess(cold_p, warm_p * 0.2)  # sparse cold-belt conifers only
        self.assertEqual(tree_suitability(polar, "grass"), 0.0)
        self.assertEqual(tree_probability(polar, 1.0, terrain_key="grass"), 0.0)

    def test_snow_is_never_tree_habitat_and_tundra_is_sparse(self) -> None:
        optimal = _sample()
        self.assertEqual(tree_suitability(optimal, "snow"), 0.0)
        self.assertEqual(tree_suitability(optimal, "ocean"), 0.0)
        self.assertEqual(tree_suitability(optimal, "wetland"), 0.0)
        self.assertEqual(tree_probability(optimal, 1.0, terrain_key="snow"), 0.0)
        tundra = _sample(temperature=0.30, humidity=0.9, solar_energy=5.2)
        self.assertGreater(tree_suitability(tundra, "tundra"), 0.0)
        self.assertLess(tree_suitability(tundra, "tundra"), 0.1)
        self.assertEqual(
            tree_suitability(tundra, "tundra"), tree_suitability(tundra, "grass")
        )

    def test_conifer_and_broadleaf_variants_follow_climate_deterministically(self) -> None:
        seed_tree = SeedTree(seed_value("forest-variant-test"), "entities-test")
        label = "entities/v1/variant/tree"
        warm = _sample(temperature=0.7, humidity=0.8, solar_energy=8.0)
        cold = _sample(temperature=0.30, humidity=0.9, solar_energy=5.2)
        self.assertFalse(tree_is_conifer(warm))
        self.assertTrue(tree_is_conifer(cold))
        self.assertFalse(
            tree_is_conifer(
                _sample(
                    temperature=TREE_CONIFER_BELOW_TEMPERATURE + 0.01,
                    solar_energy=TREE_CONIFER_BELOW_SOLAR_ENERGY + 0.5,
                )
            )
        )
        self.assertTrue(
            tree_is_conifer(
                _sample(
                    temperature=TREE_CONIFER_BELOW_TEMPERATURE - 0.01,
                    solar_energy=9.0,
                )
            )
        )
        warm_variants = {
            tree_variant(seed_tree, label, x, y, warm)
            for x in range(16)
            for y in range(16)
        }
        cold_variants = {
            tree_variant(seed_tree, label, x, y, cold)
            for x in range(16)
            for y in range(16)
        }
        self.assertEqual(warm_variants, {0, 2})
        self.assertEqual(cold_variants, {1, 3})
        # Same tree/seed coordinate always yields the same visual variant.
        for x, y in ((0, 0), (3, 7), (-4, 11), (15, 2)):
            self.assertEqual(
                tree_variant(seed_tree, label, x, y, warm),
                tree_variant(seed_tree, label, x, y, warm),
            )
            self.assertEqual(
                tree_variant(seed_tree, label, x, y, cold),
                tree_variant(seed_tree, label, x, y, cold),
            )


class ForestCoverTests(unittest.TestCase):
    def test_cover_field_is_low_frequency_and_patchy(self) -> None:
        seed_tree = _cover_tree()
        grid = [
            (x, y)
            for x in range(0, 480, 8)
            for y in range(0, 480, 8)
        ]
        values = [forest_cover(seed_tree, x, y) for x, y in grid]
        self.assertTrue(all(0.0 <= value <= 1.0 for value in values))
        self.assertGreater(max(values) - min(values), 0.8)
        self.assertGreater(len({round(value, 3) for value in values}), 20)
        self.assertEqual(
            forest_cover(seed_tree, 17, 23), forest_cover(seed_tree, 17, 23)
        )
        # Adjacent cells are much more alike than distant cells: the cover
        # label is a smooth patch scale, not independent per-cell noise.
        adjacent = statistics.mean(
            abs(forest_cover(seed_tree, x, y) - forest_cover(seed_tree, x + 1, y))
            for x in range(0, 480, 24)
            for y in range(0, 480, 12)
        )
        distant = statistics.mean(
            abs(
                forest_cover(seed_tree, x, y)
                - forest_cover(seed_tree, x + 239, y + 167)
            )
            for x in range(0, 480, 24)
            for y in range(0, 480, 12)
        )
        self.assertLess(adjacent, 0.02)
        self.assertGreater(distant, adjacent * 5.0)
        # The lattice scale is world-aligned, so cover does not jump at chunk
        # boundaries.
        boundary = forest_cover(seed_tree, CHUNK_SIZE, 0) - forest_cover(
            seed_tree, CHUNK_SIZE - 1, 0
        )
        self.assertLess(abs(boundary), 0.05)
        self.assertEqual(FOREST_COVER_CELL_SIZE % CHUNK_SIZE, 0)

    def test_cover_field_creates_spatial_tree_clusters(self) -> None:
        seed_tree = _cover_tree()
        optimal = _sample()
        density = 0.25  # scaled up for a fast, high-signal clustering check
        size, window = 192, 24
        cells = {
            (x, y)
            for x in range(size)
            for y in range(size)
            if seed_tree.unit(TREE_LABEL, x, y)
            < tree_probability(
                optimal,
                forest_cover(seed_tree, x, y),
                density=density,
                terrain_key="grass",
            )
        }
        self.assertTrue(cells)
        mean_rate = len(cells) / (size * size)
        counts = [
            sum(
                1
                for x in range(wx, wx + window)
                for y in range(wy, wy + window)
                if (x, y) in cells
            )
            for wx in range(0, size, window)
            for wy in range(0, size, window)
        ]
        mean_count = statistics.mean(counts)
        variance = statistics.mean((count - mean_count) ** 2 for count in counts)
        independent_variance = window * window * mean_rate * (1.0 - mean_rate)
        # Windows in closed cover carry far more trees than open windows; an
        # independent per-cell probability would have binomial variance.
        self.assertGreater(variance, independent_variance * 5.0)
        self.assertEqual(
            cells,
            {
                (x, y)
                for x in range(size)
                for y in range(size)
                if seed_tree.unit(TREE_LABEL, x, y)
                < tree_probability(
                    optimal,
                    forest_cover(seed_tree, x, y),
                    density=density,
                    terrain_key="grass",
                )
            },
        )


class ForestDensityWorldTests(unittest.TestCase):
    def test_real_polar_seed_has_no_trees_on_grass_or_snow(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            world = World(
                seed="performance",
                save_path=Path(temp) / "world.msgpack",
                actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            )
            world.ensure_rect(0, 0, CHUNK_SIZE, CHUNK_SIZE)
            field_model = world.chunk_manager.field_model
            sample = field_model.sample(0, 0)
            self.assertLess(sample.temperature, TREE_TEMPERATURE_MIN)
            self.assertLess(sample.solar_energy, TREE_SOLAR_ENERGY_MIN)
            self.assertEqual(tree_suitability(sample, "grass"), 0.0)
            allowed = 0
            for x in range(CHUNK_SIZE):
                for y in range(CHUNK_SIZE):
                    module, _variant = world.chunk_manager.registry.decode(
                        world.chunk_manager.tile_code(x, y)
                    )
                    if module.spec.key in ("grass", "tundra", "snow"):
                        allowed += 1
                        self.assertEqual(
                            tree_probability(
                                field_model.sample(x, y),
                                1.0,
                                terrain_key=module.spec.key,
                            ),
                            0.0,
                        )
            # After the terrain habitat gates, the polar origin is snow rather
            # than grass. Snow never hosts trees and its climate suitability is
            # zero.
            self.assertGreater(allowed, 0)
            self.assertEqual(
                [entity for entity in world.entities if entity.entity_kind == "tree"],
                [],
            )

    def test_real_warm_seed_only_uses_broadleaf_tree_variants(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            world = World(
                seed="forest-warm-197",
                save_path=Path(temp) / "world.msgpack",
                actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            )
            world.ensure_rect(0, 0, 2 * CHUNK_SIZE, 2 * CHUNK_SIZE)
            trees = [
                entity
                for entity in world.entities
                if entity.entity_kind == "tree"
            ]
            self.assertTrue(trees)
            for tree in trees:
                sample = world.chunk_manager.field_model.sample(tree.x, tree.y)
                self.assertFalse(tree_is_conifer(sample))
                self.assertIn(tree.variant, (0, 2))


if __name__ == "__main__":
    unittest.main()
