"""Focused tests for the tundra terrain module."""

from __future__ import annotations

import math
import unittest
from collections import Counter

from adventure.seeds import seed_value
from adventure.terrain import (
    COMPATIBILITY_HIGH,
    GenerationContext,
    TundraTerrain,
    get_generator,
    get_generator_appearance,
)
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.selection.generator import ChunkGenerator

GENERATOR_ID = "terrain-v2"
TUNDRA_ID = 6


def _sample(
    *,
    elevation: float = 0.30,
    slope: float = 0.20,
    temperature: float = 0.25,
    humidity: float = 0.60,
    flow: float = 0.10,
) -> FieldSample:
    return FieldSample(
        elevation=elevation,
        slope=slope,
        temperature=temperature,
        humidity=humidity,
        flow=flow,
        wind_x=0.25,
        wind_y=-0.25,
    )


class TundraSpecTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = TundraTerrain()
        self.spec = self.module.spec

    def test_spec_metadata(self) -> None:
        spec = self.spec
        self.assertEqual(spec.id, TUNDRA_ID)
        self.assertEqual(spec.key, "tundra")
        self.assertEqual(spec.name, "苔原")
        self.assertIs(spec.walkable, True)
        self.assertEqual(spec.variants, 4)
        self.assertEqual(spec.integrity, 0.20)
        self.assertEqual(spec.local_integrity, 0.20)
        self.assertEqual(spec.base_weight, 1.00)
        self.assertEqual(
            [band.field for band in spec.habitat],
            ["elevation", "temperature", "slope"],
        )
        for band in spec.habitat:
            self.assertTrue(math.isfinite(band.softness))
        temperature = spec.habitat[1]
        self.assertEqual((temperature.minimum, temperature.maximum), (0.15, 0.40))
        self.assertGreater(temperature.minimum, 0.0)

    def test_registered_in_terrain_v2_and_public_package(self) -> None:
        generator = get_generator(GENERATOR_ID)
        ids = [module.spec.id for module in generator.modules]
        self.assertEqual(len(ids), len(set(ids)))
        registered_modules = {
            module.spec.id: module for module in generator.modules
        }
        self.assertIsInstance(registered_modules[TUNDRA_ID], TundraTerrain)
        registered = generator.registry.get(TUNDRA_ID)
        self.assertIsInstance(registered, TundraTerrain)
        self.assertEqual(registered.spec.key, "tundra")
        self.assertEqual(generator.registry.get_by_key("tundra").spec.id, TUNDRA_ID)
        self.assertEqual(generator.registry.variant_count(TUNDRA_ID), 4)
        for variant in range(4):
            code = generator.registry.encode(TUNDRA_ID, variant)
            module, decoded_variant = generator.registry.decode(code)
            self.assertEqual(module.spec.id, TUNDRA_ID)
            self.assertEqual(decoded_variant, variant)

    def test_grass_shares_cells_with_tundra(self) -> None:
        spec = self.spec
        self.assertEqual(dict(spec.compatibility), {"grass": COMPATIBILITY_HIGH})
        generator = get_generator(GENERATOR_ID)
        self.assertEqual(generator.compatibility[(0, TUNDRA_ID)], COMPATIBILITY_HIGH)
        self.assertEqual(generator.compatibility[(TUNDRA_ID, 0)], COMPATIBILITY_HIGH)

    def test_appearance_uses_the_tundra_sprite_style(self) -> None:
        appearance = get_generator_appearance(GENERATOR_ID)[TUNDRA_ID]
        self.assertEqual(appearance.style, "tundra")
        self.assertEqual(len(appearance.palette), 4)
        self.assertEqual(len(set(appearance.palette)), 4)
        for pair in appearance.palette:
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(color.startswith("#") for color in pair))
        self.assertEqual(appearance.walk_animation_scale, 1.0)


class TundraHabitatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = TundraTerrain().spec

    def test_cold_open_land_is_fully_suitable(self) -> None:
        self.assertEqual(self.spec.membership(_sample()), 1.0)

    def test_represents_cold_tundra_but_not_warm_grass_or_frozen_snow(self) -> None:
        self.assertEqual(self.spec.membership(_sample(temperature=0.65)), 0.0)
        self.assertEqual(self.spec.membership(_sample(temperature=0.02)), 0.0)
        self.assertEqual(self.spec.membership(_sample(temperature=0.05)), 0.0)
        self.assertGreater(self.spec.membership(_sample(temperature=0.12)), 0.0)

    def test_temperature_band_has_soft_shoulders(self) -> None:
        inside = self.spec.membership(_sample(temperature=0.25))
        upper_shoulder = self.spec.membership(_sample(temperature=0.425))
        lower_shoulder = self.spec.membership(_sample(temperature=0.125))
        self.assertEqual(inside, 1.0)
        self.assertAlmostEqual(upper_shoulder, 0.5, places=6)
        self.assertAlmostEqual(lower_shoulder, 0.5, places=6)
        self.assertEqual(self.spec.membership(_sample(temperature=0.46)), 0.0)
        self.assertEqual(self.spec.membership(_sample(temperature=0.09)), 0.0)

    def test_ocean_is_excluded_and_steep_slopes_keep_a_long_shoulder(self) -> None:
        self.assertEqual(self.spec.membership(_sample(elevation=-0.20)), 0.0)
        self.assertEqual(self.spec.membership(_sample(elevation=0.0)), 1.0)
        self.assertEqual(self.spec.membership(_sample(slope=0.55)), 1.0)
        shoulder = self.spec.membership(_sample(slope=0.80))
        steepest = self.spec.membership(_sample(slope=1.0))
        self.assertAlmostEqual(shoulder, 0.5, places=6)
        self.assertGreater(steepest, 0.0)
        self.assertLess(steepest, shoulder)

    def test_wetness_and_flow_do_not_exclude_tundra(self) -> None:
        dry = self.spec.membership(_sample(humidity=0.05, flow=0.0))
        moist = self.spec.membership(_sample(humidity=0.98, flow=0.45))
        flowing = self.spec.membership(_sample(humidity=0.60, flow=0.90))
        self.assertEqual(dry, 1.0)
        self.assertEqual(moist, 1.0)
        self.assertEqual(flowing, 1.0)


class TundraVariantTests(unittest.TestCase):
    def test_variants_are_deterministic_and_cover_four(self) -> None:
        module = TundraTerrain()
        seed_int = seed_value("terrain-tundra-variants")
        ctx = GenerationContext(seed_int, GENERATOR_ID, 0, 0)
        other = GenerationContext(seed_int, GENERATOR_ID, 0, 0)
        coords = [(x, y) for y in range(-16, 16) for x in range(-16, 16)]
        first = [module.generate(ctx, x, y) for x, y in coords]
        second = [module.generate(ctx, x, y) for x, y in coords]
        third = [module.generate(other, x, y) for x, y in coords]
        self.assertEqual(first, second)
        self.assertEqual(first, third)
        self.assertTrue(
            all(isinstance(value, int) and not isinstance(value, bool) for value in first)
        )
        self.assertEqual(set(first), set(range(4)))


class TundraRealMapTests(unittest.TestCase):
    def test_tundra_appears_on_a_real_seed_map_without_replacing_other_land(self) -> None:
        generator = get_generator(GENERATOR_ID)
        chunk_generator = ChunkGenerator(
            generator, seed_value("terrain-v2-preview")
        )
        # A cold/mild transition chunk of the preview seed at about 53 degN:
        # the cooler elevation is tundra, while the milder lowland still has
        # grassland, wetland, stream and river.  The former (1, 2097) chunk is
        # now solidly polar under the insolation climate (about 59 degN and
        # below the grass temperature floor), so it can no longer show this
        # coexistence; the new window was selected for the current field.
        chunk = chunk_generator.generate_chunk(20, 2341)
        counts: Counter[str] = Counter()
        for row in chunk.tiles:
            for code in row:
                module, _variant = generator.registry.decode(code)
                counts[module.spec.key] += 1
        self.assertGreater(counts["tundra"], 0)
        self.assertGreater(counts["grass"], 0)
        self.assertGreater(counts["wetland"], 0)
        self.assertGreater(counts["grass"] + counts["wetland"], 0)
        self.assertLess(counts["tundra"], sum(counts.values()))
        self.assertEqual(sum(counts.values()), 256)


if __name__ == "__main__":
    unittest.main()
