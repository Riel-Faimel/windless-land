import inspect
import math
import unittest

from adventure.seeds import seed_value
from adventure.terrain.core.context import GenerationContext
from adventure.terrain.fields.sample import FIELD_NAMES
from adventure.terrain.modules import (
    GrassTerrain,
    GreatRiverTerrain,
    OceanTerrain,
    RiverbankTerrain,
    RiverTerrain,
    SnowTerrain,
    StreamTerrain,
    TundraTerrain,
    WetlandTerrain,
)
from adventure.terrain.modules.spec import (
    COMPATIBILITY_HIGH,
    COMPATIBILITY_LOW,
    COMPATIBILITY_MEDIUM,
    FieldBand,
)
from adventure.terrain.modules.water import WaterSystemTerrain
from adventure.terrain.modules.water.base import WaterSystemTerrain as BaseTerrain

WATER_TERRAINS = (
    RiverTerrain,
    WetlandTerrain,
    StreamTerrain,
    GreatRiverTerrain,
)
ALL_TERRAINS = (
    GrassTerrain,
    OceanTerrain,
    RiverbankTerrain,
    SnowTerrain,
    TundraTerrain,
) + WATER_TERRAINS


class TerrainModuleContractTests(unittest.TestCase):
    def test_water_terrains_share_the_abstract_water_base(self) -> None:
        self.assertTrue(inspect.isabstract(WaterSystemTerrain))
        self.assertIs(WaterSystemTerrain, BaseTerrain)
        # The abstract base is not a registerable module: it has no spec.
        self.assertFalse(hasattr(WaterSystemTerrain, "spec"))
        with self.assertRaises(TypeError):
            WaterSystemTerrain()
        for terrain_class in WATER_TERRAINS:
            with self.subTest(terrain=terrain_class.__name__):
                self.assertTrue(issubclass(terrain_class, WaterSystemTerrain))
                self.assertFalse(inspect.isabstract(terrain_class))

    def test_base_builds_a_water_spec_from_subclass_declarations(self) -> None:
        class _TestWater(WaterSystemTerrain):
            terrain_id = 99
            key = "test_water"
            name = "测试水"
            walkable = True
            integrity = 0.40
            local_integrity = 0.50
            habitat = (FieldBand("elevation", 0.0, 1.0, softness=0.10),)
            compatibility = {"wetland": COMPATIBILITY_LOW}

            @classmethod
            def _variant_salt(cls) -> int:
                return 123

        spec = _TestWater.spec
        self.assertEqual(spec.id, 99)
        self.assertEqual(spec.variants, 4)
        self.assertEqual(spec.base_weight, 1.00)
        self.assertEqual(spec.integrity, 0.40)
        self.assertEqual(spec.local_integrity, 0.50)
        self.assertEqual(dict(spec.compatibility), {"wetland": COMPATIBILITY_LOW})

    def test_modules_only_expose_spec_and_generate(self) -> None:
        for terrain_class in ALL_TERRAINS:
            module = terrain_class()
            with self.subTest(terrain=terrain_class.__name__):
                self.assertTrue(hasattr(module, "spec"))
                self.assertTrue(callable(module.generate))
                self.assertFalse(hasattr(module, "chunk_weight"))
                self.assertFalse(hasattr(module, "cell_weight"))

    def test_specs_match_the_contract(self) -> None:
        expected = {
            GrassTerrain: (0, "grass", "草地", True, 0.20, 0.20, 0.60),
            RiverTerrain: (1, "river", "河流", False, 0.75, 0.75, 1.00),
            WetlandTerrain: (2, "wetland", "湿地", True, 0.20, 0.20, 1.00),
            StreamTerrain: (3, "stream", "小溪", True, 0.50, 0.75, 1.00),
            GreatRiverTerrain: (4, "great_river", "江", False, 0.75, 0.75, 1.00),
            OceanTerrain: (5, "ocean", "海洋", False, 0.75, 0.75, 1.00),
            TundraTerrain: (6, "tundra", "苔原", True, 0.20, 0.20, 1.00),
            SnowTerrain: (7, "snow", "雪地", True, 0.20, 0.20, 0.85),
            RiverbankTerrain: (8, "riverbank", "河滩", True, 0.20, 0.25, 0.68),
        }
        self.assertEqual(len({values[0] for values in expected.values()}), 9)
        self.assertEqual(len({values[1] for values in expected.values()}), 9)
        for terrain_class, values in expected.items():
            terrain_id, key, name, walkable, integrity, local, base = values
            spec = terrain_class().spec
            with self.subTest(terrain=terrain_class.__name__):
                self.assertEqual(spec.id, terrain_id)
                self.assertEqual(spec.key, key)
                self.assertEqual(spec.name, name)
                self.assertIs(spec.walkable, walkable)
                self.assertEqual(spec.variants, 4)
                self.assertEqual(spec.integrity, integrity)
                self.assertEqual(spec.local_integrity, local)
                self.assertEqual(spec.base_weight, base)

    def test_compatibility_matches_the_contract(self) -> None:
        expected = {
            GrassTerrain: {
                "wetland": COMPATIBILITY_HIGH,
                "stream": COMPATIBILITY_HIGH,
                "tundra": COMPATIBILITY_HIGH,
                "snow": COMPATIBILITY_HIGH,
            },
            OceanTerrain: {"riverbank": COMPATIBILITY_HIGH},
            RiverTerrain: {
                "wetland": COMPATIBILITY_MEDIUM,
                "stream": COMPATIBILITY_MEDIUM,
                "great_river": COMPATIBILITY_MEDIUM,
                "riverbank": COMPATIBILITY_HIGH,
            },
            WetlandTerrain: {
                "grass": COMPATIBILITY_HIGH,
                "stream": COMPATIBILITY_HIGH,
                "river": COMPATIBILITY_HIGH,
                "riverbank": COMPATIBILITY_HIGH,
            },
            StreamTerrain: {
                "grass": COMPATIBILITY_HIGH,
                "wetland": COMPATIBILITY_HIGH,
                "river": COMPATIBILITY_HIGH,
                "riverbank": COMPATIBILITY_HIGH,
            },
            GreatRiverTerrain: {
                "river": COMPATIBILITY_LOW,
                "riverbank": COMPATIBILITY_HIGH,
            },
            RiverbankTerrain: {
                "river": COMPATIBILITY_HIGH,
                "stream": COMPATIBILITY_HIGH,
                "great_river": COMPATIBILITY_HIGH,
                "ocean": COMPATIBILITY_HIGH,
                "wetland": COMPATIBILITY_HIGH,
            },
            TundraTerrain: {
                "grass": COMPATIBILITY_HIGH,
            },
            SnowTerrain: {
                "grass": COMPATIBILITY_HIGH,
            },
        }
        for terrain_class, compatibility in expected.items():
            spec = terrain_class().spec
            with self.subTest(terrain=terrain_class.__name__):
                self.assertEqual(dict(spec.compatibility), compatibility)
                self.assertNotIn(spec.key, spec.compatibility)

    def test_habitat_bands_use_known_fields_and_finite_softness(self) -> None:
        for terrain_class in ALL_TERRAINS:
            spec = terrain_class().spec
            with self.subTest(terrain=terrain_class.__name__):
                self.assertTrue(spec.habitat)
                for band in spec.habitat:
                    self.assertIn(band.field, FIELD_NAMES)
                    self.assertGreaterEqual(band.softness, 0.0)
                    self.assertTrue(math.isfinite(band.softness))
                elevation_bands = [
                    band for band in spec.habitat if band.field == "elevation"
                ]
                self.assertEqual(len(elevation_bands), 1)
                elevation = elevation_bands[0]
                if terrain_class is OceanTerrain:
                    self.assertLessEqual(elevation.maximum, 0.0)
                else:
                    self.assertGreaterEqual(elevation.minimum, 0.0)

    def test_variants_are_deterministic_and_cover_all_four(self) -> None:
        seed_int = seed_value("terrain-modules-variants")
        ctx = GenerationContext(seed_int, "test", 0, 0)
        other_ctx = GenerationContext(seed_int, "test", 0, 0)
        coords = [(x, y) for y in range(-16, 16) for x in range(-16, 16)]
        for terrain_class in ALL_TERRAINS:
            module = terrain_class()
            with self.subTest(terrain=terrain_class.__name__):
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
                self.assertEqual(
                    {variant for variant in first},
                    set(range(module.spec.variants)),
                )

    def test_package_exports(self) -> None:
        import adventure.terrain.modules as modules
        import adventure.terrain.modules.water as water

        concrete = {
            "GrassTerrain",
            "GreatRiverTerrain",
            "OceanTerrain",
            "RiverbankTerrain",
            "RiverTerrain",
            "SnowTerrain",
            "StreamTerrain",
            "TundraTerrain",
            "WetlandTerrain",
        }
        self.assertEqual(set(modules.__all__), concrete)
        for name in concrete:
            self.assertTrue(hasattr(modules, name))
        self.assertNotIn("WaterSystemTerrain", modules.__all__)
        water_concrete = {
            "GreatRiverTerrain",
            "RiverTerrain",
            "StreamTerrain",
            "WetlandTerrain",
        }
        self.assertEqual(
            set(water.__all__),
            water_concrete | {"WaterSystemTerrain"},
        )
        for name in water.__all__:
            self.assertTrue(hasattr(water, name))


if __name__ == "__main__":
    unittest.main()
