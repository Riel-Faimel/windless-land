"""Focused tests for the snow terrain module (id 7)."""

from __future__ import annotations

import math
import unittest
from collections import Counter

from adventure.seeds import seed_value
from adventure.terrain.core.context import GenerationContext
from adventure.terrain.core.generators import TERRAIN_V2, get_generator
from adventure.terrain.display.appearance import get_generator_appearance
from adventure.terrain.fields.model import make_world_model
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.modules import GrassTerrain, SnowTerrain
from adventure.terrain.modules.spec import COMPATIBILITY_HIGH
from adventure.terrain.selection.compatibility import share_strength
from adventure.terrain.selection.generator import ChunkGenerator

SNOW_ID = 7


def _sample(
    *,
    elevation: float = 0.4,
    slope: float = 0.15,
    temperature: float = 0.05,
    humidity: float = 0.6,
    flow: float = 0.1,
    wind_x: float = 0.0,
    wind_y: float = 0.0,
) -> FieldSample:
    return FieldSample(
        elevation, slope, temperature, humidity, flow, wind_x, wind_y
    )


class SnowSpecTests(unittest.TestCase):
    def test_spec_declares_the_coldest_walkable_land_cover(self) -> None:
        spec = SnowTerrain().spec
        self.assertEqual(spec.id, SNOW_ID)
        self.assertEqual(spec.key, "snow")
        self.assertEqual(spec.name, "雪地")
        self.assertIs(spec.walkable, True)
        self.assertEqual(spec.variants, 4)
        self.assertEqual(spec.integrity, 0.20)
        self.assertEqual(spec.local_integrity, 0.20)
        self.assertEqual(spec.base_weight, 0.85)

    def test_habitat_bands_are_finite_cold_land_with_a_long_slope_shoulder(self) -> None:
        habitat = SnowTerrain().spec.habitat
        self.assertEqual(
            [band.field for band in habitat],
            ["elevation", "temperature", "slope"],
        )
        elevation, temperature, slope = habitat
        self.assertEqual(elevation.minimum, 0.0)
        self.assertTrue(math.isinf(elevation.maximum))
        self.assertEqual(elevation.softness, 0.06)
        self.assertEqual(
            (temperature.minimum, temperature.maximum, temperature.softness),
            (0.0, 0.12, 0.03),
        )
        self.assertEqual(
            (slope.minimum, slope.maximum, slope.softness),
            (0.0, 0.55, 0.50),
        )

    def test_registered_once_in_terrain_v2_by_id_and_key(self) -> None:
        modules = [module for module in TERRAIN_V2.modules if module.spec.key == "snow"]
        self.assertEqual(len(modules), 1)
        snow = modules[0]
        self.assertIsInstance(snow, SnowTerrain)
        registry = TERRAIN_V2.registry
        self.assertIs(registry, get_generator(TERRAIN_V2.id).registry)
        self.assertIs(registry.get(SNOW_ID), snow)
        self.assertIs(registry.get_by_key("snow"), snow)
        for variant in range(4):
            code = registry.encode(SNOW_ID, variant)
            self.assertEqual(registry.decode(code), (snow, variant))
            self.assertTrue(registry.is_walkable(code))

    def test_grass_compatibility_declaration_is_two_sided_but_no_longer_claims_cold_land(self) -> None:
        snow = SnowTerrain().spec
        grass = GrassTerrain().spec
        self.assertEqual(dict(snow.compatibility), {"grass": COMPATIBILITY_HIGH})
        self.assertEqual(grass.compatibility.get("snow"), COMPATIBILITY_HIGH)
        self.assertEqual(TERRAIN_V2.compatibility[(SNOW_ID, grass.id)], COMPATIBILITY_HIGH)
        self.assertEqual(TERRAIN_V2.compatibility[(grass.id, SNOW_ID)], COMPATIBILITY_HIGH)
        self.assertEqual(
            share_strength(TERRAIN_V2.compatibility, SNOW_ID, grass.id),
            COMPATIBILITY_HIGH,
        )
        # The declared pair is retained, but the grass climate gate now
        # hard-rejects the cold snow sample.
        self.assertEqual(grass.membership(_sample(temperature=0.05)), 0.0)

    def test_appearance_is_a_pale_blue_grey_four_variant_snow_style(self) -> None:
        appearance = get_generator_appearance(TERRAIN_V2.id)[SNOW_ID]
        self.assertEqual(appearance.style, "snow")
        self.assertEqual(appearance.walk_animation_scale, 1.0)
        self.assertEqual(len(appearance.palette), 4)
        self.assertEqual(len(set(appearance.palette)), 4)
        for top, bottom in appearance.palette:
            for color in (top, bottom):
                self.assertRegex(color, r"^#[0-9a-f]{6}$")
            self.assertGreaterEqual(int(top[1:3], 16), 0xC0)
            # Both tones are cool: blue is stronger than red.
            self.assertGreater(int(top[5:7], 16), int(top[1:3], 16))
            self.assertGreater(int(bottom[5:7], 16), int(bottom[1:3], 16))


class SnowVariantTests(unittest.TestCase):
    def test_variants_are_deterministic_and_cover_all_four(self) -> None:
        seed_int = seed_value("terrain-snow-variants")
        ctx = GenerationContext(seed_int, "test", 0, 0)
        other_ctx = GenerationContext(seed_int, "test", 0, 0)
        module = SnowTerrain()
        coords = [(x, y) for y in range(-16, 16) for x in range(-16, 16)]
        first = [module.generate(ctx, x, y) for x, y in coords]
        second = [module.generate(ctx, x, y) for x, y in coords]
        third = [module.generate(other_ctx, x, y) for x, y in coords]
        self.assertEqual(first, second)
        self.assertEqual(first, third)
        self.assertTrue(
            all(
                isinstance(variant, int) and not isinstance(variant, bool)
                for variant in first
            )
        )
        self.assertEqual(set(first), {0, 1, 2, 3})


class SnowHabitatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = SnowTerrain().spec

    def test_cold_high_elevation_land_is_full_snow(self) -> None:
        sample = _sample(elevation=0.6, slope=0.15, temperature=0.05)
        self.assertEqual(self.spec.membership(sample), 1.0)

    def test_warm_lowland_and_water_are_rejected(self) -> None:
        self.assertEqual(
            self.spec.membership(_sample(temperature=0.6, elevation=0.2)),
            0.0,
        )
        self.assertEqual(self.spec.membership(_sample(temperature=0.25)), 0.0)
        self.assertEqual(
            self.spec.membership(
                _sample(elevation=-0.2, temperature=0.02, slope=0.05)
            ),
            0.0,
        )

    def test_temperature_has_a_smooth_shoulder_to_zero_at_015(self) -> None:
        self.assertEqual(self.spec.membership(_sample(temperature=0.12)), 1.0)
        self.assertEqual(self.spec.membership(_sample(temperature=0.10)), 1.0)
        self.assertAlmostEqual(
            self.spec.membership(_sample(temperature=0.135)), 0.5, places=6
        )
        self.assertEqual(self.spec.membership(_sample(temperature=0.15)), 0.0)
        self.assertEqual(self.spec.membership(_sample(temperature=0.20)), 0.0)

    def test_elevation_and_slope_shoulders_and_multiplicative_habitat(self) -> None:
        self.assertAlmostEqual(
            self.spec.membership(_sample(elevation=-0.03)), 0.5, places=6
        )
        self.assertAlmostEqual(
            self.spec.membership(_sample(slope=0.60)), 0.972, places=6
        )
        self.assertAlmostEqual(
            self.spec.membership(_sample(slope=0.80)), 0.5, places=6
        )
        self.assertGreater(self.spec.membership(_sample(slope=1.0)), 0.0)
        self.assertAlmostEqual(
            self.spec.membership(
                _sample(elevation=-0.03, temperature=0.135, slope=0.60)
            ),
            0.243,
            places=6,
        )

    def test_high_elevation_snowline_on_a_real_field_transect(self) -> None:
        model = make_world_model(seed_value("ui-test-seed"), "terrain-v2")
        layout = model.latitude
        y = int(layout.center - layout.boundary_distances[2])
        rows: list[tuple[float, float, float]] = []
        for x in range(-400, 401, 8):
            local = model.elevation.sample(x, y)
            if local.elevation <= 0.0:
                continue
            temperature = float(model.climate.temperature(x, y))
            sample = FieldSample(
                float(local.elevation),
                float(local.slope),
                temperature,
                0.6,
                0.1,
                0.0,
                0.0,
            )
            rows.append(
                (float(local.elevation), temperature, self.spec.membership(sample))
            )
        self.assertGreater(len(rows), 20)
        low = min(rows, key=lambda row: row[0])
        high = max(rows, key=lambda row: row[0])
        # Same latitude row: only elevation lapse separates the two temperatures.
        self.assertLess(high[1], low[1])
        self.assertLess(high[1], 0.12)
        self.assertGreater(low[1], 0.15)
        self.assertEqual(high[2], 1.0)
        self.assertEqual(low[2], 0.0)
        self.assertTrue(any(0.0 < row[2] < 1.0 for row in rows))


class SnowRealSeedTests(unittest.TestCase):
    def test_snow_appears_on_a_real_seed_chunk_without_covering_it(self) -> None:
        chunk_generator = ChunkGenerator(TERRAIN_V2, seed_value("ui-test-seed"))
        # A cold/warm transition chunk around 56 degN of the real seed.  The
        # old (2, -753) window is now polar (about 64 degN under the
        # insolation climate) and is legitimately almost all snow/tundra; it
        # no longer contains grass.  This window instead keeps snow on the
        # cold high ground while tundra, ocean and a riverbank margin remain.
        chunk = chunk_generator.generate_chunk(-22, -415)
        TERRAIN_V2.registry.validate_chunk(chunk)
        counts = Counter(
            TERRAIN_V2.registry.decode(code)[0].spec.key
            for row in chunk.tiles
            for code in row
        )
        snow = counts.get("snow", 0)
        self.assertGreater(snow, 0)
        self.assertLess(snow, 128)
        self.assertGreater(counts.get("tundra", 0), 0)
        # Grass is climate-gated to mild land and must not be claimed here.
        self.assertEqual(counts.get("grass", 0), 0)


if __name__ == "__main__":
    unittest.main()
