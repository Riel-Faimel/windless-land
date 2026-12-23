from __future__ import annotations

import unittest
from collections import Counter

from adventure.seeds import seed_value
from adventure.terrain import (
    ChunkGenerator,
    TERRAIN_V2,
    get_generator,
    get_generator_appearance,
)
from adventure.terrain.core.context import GenerationContext
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.modules import RiverbankTerrain
from adventure.terrain.modules.spec import (
    COMPATIBILITY_HIGH,
    FieldBand,
)
from adventure.terrain.selection.compatibility import share_strength

COMPATIBLE_TERRAINS = (
    "river",
    "stream",
    "great_river",
    "ocean",
    "wetland",
)


def _sample(**overrides: float) -> FieldSample:
    values = {
        "elevation": 0.20,
        "slope": 0.06,
        "temperature": 0.50,
        "humidity": 0.85,
        "flow": 0.20,
        "wind_x": 0.0,
        "wind_y": 0.0,
    }
    values.update(overrides)
    return FieldSample(**values)


class RiverbankSpecTests(unittest.TestCase):
    def setUp(self) -> None:
        self.generator = get_generator("terrain-v2")
        self.registry = self.generator.registry
        self.module = self.registry.get(8)
        self.spec = self.module.spec

    def test_spec_and_registry_registration(self) -> None:
        self.assertIsInstance(self.module, RiverbankTerrain)
        self.assertIs(self.generator.registry.get_by_key("riverbank"), self.module)
        self.assertIs(self.registry.get_by_key("riverbank"), self.module)
        self.assertEqual(self.spec.id, 8)
        self.assertEqual(self.spec.key, "riverbank")
        self.assertEqual(self.spec.name, "河滩")
        self.assertIs(self.spec.walkable, True)
        self.assertEqual(self.spec.variants, 4)
        self.assertEqual(self.spec.integrity, 0.20)
        self.assertEqual(self.spec.local_integrity, 0.25)
        self.assertEqual(self.spec.base_weight, 0.68)
        for variant in range(self.spec.variants):
            code = self.registry.encode(8, variant)
            self.assertEqual(code // 16, 8)
            decoded, decoded_variant = self.registry.decode(code)
            self.assertIs(decoded, self.module)
            self.assertEqual(decoded_variant, variant)
            self.assertTrue(self.registry.is_walkable(code))

    def test_appearance_is_registered_for_all_four_variants(self) -> None:
        appearance = get_generator_appearance("terrain-v2")[8]
        self.assertEqual(appearance.style, "riverbank")
        self.assertEqual(len(appearance.palette), 4)
        self.assertEqual(len(set(appearance.palette)), 4)
        self.assertEqual(appearance.walk_animation_scale, 1.0)

    def test_habitat_is_a_low_wet_flow_proxy(self) -> None:
        bands = {band.field: band for band in self.spec.habitat}
        self.assertEqual(
            set(bands), {"elevation", "slope", "flow", "humidity", "temperature"}
        )
        for band in bands.values():
            self.assertIsInstance(band, FieldBand)
        self.assertGreaterEqual(bands["elevation"].minimum, 0.0)
        self.assertLessEqual(bands["elevation"].maximum, 0.35)
        self.assertLessEqual(bands["slope"].maximum, 0.25)
        self.assertGreaterEqual(bands["humidity"].minimum, 0.55)
        self.assertLess(bands["flow"].maximum, 0.40)
        self.assertGreater(bands["flow"].minimum, 0.0)
        self.assertEqual(
            (bands["temperature"].minimum, bands["temperature"].maximum),
            (0.45, 1.0),
        )

        self.assertEqual(self.spec.membership(_sample()), 1.0)
        self.assertEqual(self.spec.membership(_sample(temperature=0.0)), 0.0)
        self.assertEqual(self.spec.membership(_sample(temperature=1.0)), 1.0)

        rejecting_cases = {
            "ocean": {"elevation": -0.05},
            "highland": {"elevation": 0.60},
            "cliff": {"slope": 0.40},
            "dry": {"humidity": 0.20},
            "no_flow": {"flow": 0.02},
            "river_core": {"flow": 0.45},
            "great_river_core": {"flow": 0.70},
            "frozen": {"temperature": 0.0},
            "polar": {"temperature": 0.10},
        }
        for label, overrides in rejecting_cases.items():
            with self.subTest(label=label):
                self.assertEqual(self.spec.membership(_sample(**overrides)), 0.0)

        soft_elevation = self.spec.membership(_sample(elevation=0.335))
        soft_humidity = self.spec.membership(_sample(humidity=0.58))
        soft_temperature = self.spec.membership(_sample(temperature=0.425))
        for membership in (soft_elevation, soft_humidity, soft_temperature):
            self.assertGreater(membership, 0.0)
            self.assertLess(membership, 1.0)
        self.assertAlmostEqual(soft_temperature, 0.5, places=6)

    def test_compatibility_with_wet_and_water_terrains_is_reciprocal(self) -> None:
        self.assertEqual(
            dict(self.spec.compatibility),
            {key: COMPATIBILITY_HIGH for key in COMPATIBLE_TERRAINS},
        )
        for key in COMPATIBLE_TERRAINS:
            with self.subTest(key=key):
                other = self.registry.get_by_key(key)
                self.assertEqual(other.spec.compatibility["riverbank"], COMPATIBILITY_HIGH)
                self.assertEqual(
                    share_strength(
                        self.generator.compatibility, 8, other.spec.id
                    ),
                    COMPATIBILITY_HIGH,
                )
        # The grassland boundary is exclusive, so field bands contain the bank.
        self.assertEqual(
            share_strength(self.generator.compatibility, 8, 0), 0.0
        )
        self.assertNotIn("grass", self.spec.compatibility)


class RiverbankVariationTests(unittest.TestCase):
    def test_variants_are_deterministic_and_cover_all_four(self) -> None:
        seed_int = seed_value("terrain-riverbank-variants")
        first_ctx = GenerationContext(seed_int, "terrain-v2", 0, 0)
        second_ctx = GenerationContext(seed_int, "terrain-v2", 0, 0)
        module = RiverbankTerrain()
        coords = [(x, y) for y in range(-16, 16) for x in range(-16, 16)]
        first = [module.generate(first_ctx, x, y) for x, y in coords]
        second = [module.generate(second_ctx, x, y) for x, y in coords]
        self.assertEqual(first, second)
        self.assertEqual(set(first), set(range(module.spec.variants)))
        self.assertTrue(
            all(
                isinstance(variant, int) and not isinstance(variant, bool)
                for variant in first
            )
        )


class RiverbankMapTests(unittest.TestCase):
    def test_real_seed_map_contains_riverbank_without_erasing_water_or_wetland(self) -> None:
        # A fixed 2x2-chunk cold/mild transition window of the preview seed
        # (about 53-55 degN).  The old origin window of "riverbank-merge-11"
        # is now polar under the insolation climate and its wet cells are
        # above the new riverbank temperature band, so that region no longer
        # contains a riverbank.  This window keeps the bank/flow/humidity
        # overlap while river and wetland remain present.
        chunk_generator = ChunkGenerator(TERRAIN_V2, seed_value("terrain-v2-preview"))
        counts: Counter[str] = Counter()
        for chunk_y in (2301, 2302):
            for chunk_x in (-31, -30):
                chunk = chunk_generator.generate_chunk(chunk_x, chunk_y)
                TERRAIN_V2.registry.validate_chunk(chunk)
                for row in chunk.tiles:
                    for code in row:
                        module, _variant = TERRAIN_V2.registry.decode(code)
                        counts[module.spec.key] += 1

        self.assertEqual(sum(counts.values()), 4 * 16 * 16)
        self.assertGreater(counts["riverbank"], 0)
        self.assertGreater(counts["river"], 0)
        self.assertGreater(counts["wetland"], 0)
        self.assertLess(counts["riverbank"], sum(counts.values()) // 2)
        self.assertGreater(counts["wetland"] + counts["river"], 0)


if __name__ == "__main__":
    unittest.main()
