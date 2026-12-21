import math
import tempfile
import unittest
from pathlib import Path

from adventure.seeds import seed_value
from adventure.terrain import (
    DEFAULT_GENERATOR_ID,
    AppearanceError,
    Chunk,
    ChunkGenerator,
    ChunkManager,
    GenerationContext,
    GeneratorSpec,
    TerrainGenerationError,
    TerrainRegistry,
    TerrainSpec,
    apply_compatibility,
    apply_integrity,
    get_generator,
    get_generator_appearance,
    normalize_shares,
)
from adventure.world import World


class FactorMathTests(unittest.TestCase):
    def test_integrity_boosts_same_terrain_and_suppresses_absent_terrain(self) -> None:
        weights = apply_integrity(
            [0.6, 0.5],
            [1.0, 0.0],
            [0.2, 0.75],
        )
        self.assertAlmostEqual(weights[0], 0.72)
        self.assertAlmostEqual(weights[1], 0.125)

    def test_compatibility_increases_shared_weight_and_is_optional(self) -> None:
        spec = get_generator(DEFAULT_GENERATOR_ID)
        boosted = apply_compatibility(
            [0.6, 0.2],
            spec.compatibility,
            terrain_ids=[0, 1],
            k_compat=0.35,
        )
        self.assertAlmostEqual(boosted[0], 0.6 + 0.35 * 0.2 * 0.90)
        self.assertAlmostEqual(boosted[1], 0.2 + 0.35 * 0.6 * 0.90)

        unboosted = apply_compatibility(
            [0.6, 0.2],
            {(0, 0): 1.0, (0, 1): 0.0, (1, 0): 0.0, (1, 1): 1.0},
            terrain_ids=[0, 1],
            k_compat=0.35,
        )
        self.assertEqual(unboosted, [0.6, 0.2])

        boosted_shares = normalize_shares(boosted, 0.02)
        unboosted_shares = normalize_shares(unboosted, 0.02)
        self.assertGreater(boosted_shares[1], unboosted_shares[1])

    def test_share_normalization_drops_tiny_components_and_keeps_a_fallback(self) -> None:
        shares = normalize_shares([0.70, 0.29, 0.01], 0.02)
        self.assertEqual(shares[2], 0.0)
        self.assertAlmostEqual(sum(shares), 1.0)
        self.assertAlmostEqual(shares[0], 0.70 / 0.99)
        self.assertAlmostEqual(shares[1], 0.29 / 0.99)

        fallback = normalize_shares([0.5, 0.3], 0.6)
        self.assertEqual(fallback, [1.0, 0.0])
        with self.assertRaises(TerrainGenerationError):
            normalize_shares([0.0, 0.0], 0.02)


class _ZeroTerrain:
    spec = TerrainSpec(0, "zero", "Zero", True, 1, 0.0)

    def chunk_weight(self, ctx):
        return 0.0

    def cell_weight(self, ctx, x, y):
        return 1.0

    def generate(self, ctx, x, y):
        return 0


class _NegativeTerrain:
    spec = TerrainSpec(0, "negative", "Negative", True, 1, 0.0)

    def chunk_weight(self, ctx):
        return -0.1

    def cell_weight(self, ctx, x, y):
        return 1.0

    def generate(self, ctx, x, y):
        return 0


class _BadVariantTerrain:
    spec = TerrainSpec(0, "bad_variant", "Bad Variant", True, 1, 0.0)

    def chunk_weight(self, ctx):
        return 0.6

    def cell_weight(self, ctx, x, y):
        return 1.0

    def generate(self, ctx, x, y):
        return 4


class RegistryAndGeneratorTests(unittest.TestCase):
    def test_registry_encodes_decodes_and_checks_walkability(self) -> None:
        registry = get_generator(DEFAULT_GENERATOR_ID).registry
        self.assertEqual(registry.encode(0, 3), 3)
        self.assertEqual(registry.encode(1, 0), 16)
        self.assertTrue(registry.is_walkable(0))
        self.assertFalse(registry.is_walkable(16))
        self.assertEqual(registry.terrain_name(16), "河流")
        self.assertEqual(registry.decode(19)[1], 3)
        for code in (20, 32, 99):
            with self.subTest(code=code):
                with self.assertRaises(ValueError):
                    registry.validate_code(code)

    def test_chunk_and_chunk_manager_reject_unknown_terrain_or_variant(self) -> None:
        rows = [[0 for _ in range(16)] for _ in range(16)]
        rows[0][0] = 20  # river id 1 only has variants 0..3
        invalid_variant = Chunk(0, 0, tuple(tuple(row) for row in rows))
        with self.assertRaises(ValueError):
            ChunkManager("test", chunks={(0, 0): invalid_variant})

        rows[0][0] = 32  # terrain id 2 is not registered
        unknown_terrain = Chunk(0, 0, tuple(tuple(row) for row in rows))
        with self.assertRaises(ValueError):
            ChunkManager("test", chunks={(0, 0): unknown_terrain})

    def test_generator_requires_all_terrain_pairs_and_valid_modules(self) -> None:
        generator = get_generator(DEFAULT_GENERATOR_ID)
        with self.assertRaises(ValueError):
            GeneratorSpec("missing-pair", generator.modules, {})
        with self.assertRaises(ValueError):
            GeneratorSpec(
                "unknown-terrain",
                generator.modules,
                {(0, 1): 0.5, (0, 2): 0.5},
            )
        duplicate = [generator.modules[0], generator.modules[0]]
        with self.assertRaises(ValueError):
            TerrainRegistry(duplicate)
        with self.assertRaises(ValueError):
            get_generator("empty-v1")

    def test_generator_rejects_bad_weights_and_variants(self) -> None:
        ctx = GenerationContext(seed_value("weights"), "test", 0, 0)
        with self.assertRaises(ValueError):
            ChunkGenerator(GeneratorSpec("negative", (_NegativeTerrain(),), {}), ctx.seed_int).generate_chunk(0, 0)
        with self.assertRaises(TerrainGenerationError):
            ChunkGenerator(GeneratorSpec("zero", (_ZeroTerrain(),), {}), ctx.seed_int).generate_chunk(0, 0)
        with self.assertRaises(ValueError):
            ChunkGenerator(
                GeneratorSpec("bad_variant", (_BadVariantTerrain(),), {}),
                ctx.seed_int,
            ).generate_chunk(0, 0)

    def test_registered_terrain_integrity_and_compatibility(self) -> None:
        generator = get_generator(DEFAULT_GENERATOR_ID)
        modules = {module.spec.key: module for module in generator.modules}
        self.assertEqual(modules["grass"].spec.integrity, 0.20)
        self.assertEqual(modules["river"].spec.integrity, 0.75)
        self.assertEqual(generator.compatibility[(0, 1)], 0.90)
        self.assertEqual(generator.compatibility[(1, 0)], 0.90)

    def test_appearance_covers_every_terrain_variant(self) -> None:
        generator = get_generator(DEFAULT_GENERATOR_ID)
        appearances = get_generator_appearance(DEFAULT_GENERATOR_ID)
        expected = {module.spec.id: module.spec.variants for module in generator.modules}
        self.assertEqual(
            {terrain_id: len(appearance.palette) for terrain_id, appearance in appearances.items()},
            expected,
        )
        with self.assertRaises(AppearanceError):
            get_generator_appearance("unknown-generator")


class GenerationIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.generator = get_generator(DEFAULT_GENERATOR_ID)

    def test_generation_is_deterministic_and_order_independent(self) -> None:
        coords = [(-1, -1), (0, 0), (1, 0), (0, 1), (1, 1)]
        seed_int = seed_value("river-20")
        forward = ChunkGenerator(self.generator, seed_int)
        reverse = ChunkGenerator(self.generator, seed_int)
        first = {coord: forward.generate_chunk(*coord) for coord in coords}
        second = {coord: reverse.generate_chunk(*coord) for coord in reversed(coords)}
        self.assertEqual(first, second)

    def test_rivers_form_a_mixed_chain_and_variants_are_module_owned(self) -> None:
        seed = "river-20"
        seed_int = seed_value(seed)
        chunk_generator = ChunkGenerator(self.generator, seed_int)
        registry = self.generator.registry
        river_chunks = []
        mixed = 0
        terrain_counts = {0: 0, 1: 0}
        variants = {0: set(), 1: set()}
        for cy in range(-2, 3):
            for cx in range(-2, 3):
                shares = chunk_generator.composition(chunk_generator.context(cx, cy))
                if shares[1] > 0.0:
                    river_chunks.append((cx, cy))
                if shares[0] > 0.0 and shares[1] > 0.0:
                    mixed += 1
                chunk = chunk_generator.generate_chunk(cx, cy)
                for row in chunk.tiles:
                    for code in row:
                        module, variant = registry.decode(code)
                        terrain_counts[module.spec.id] += 1
                        variants[module.spec.id].add(variant)
                        self.assertEqual(registry.is_walkable(code), module.spec.walkable)

        self.assertGreaterEqual(len(river_chunks), 2)
        self.assertGreaterEqual(mixed, 1)
        self.assertGreater(terrain_counts[0], 0)
        self.assertGreater(terrain_counts[1], 0)
        self.assertGreater(len(variants[0]), 1)
        self.assertGreater(len(variants[1]), 1)
        river_set = set(river_chunks)
        self.assertTrue(any(
            (cx + dx, cy + dy) in river_set
            for cx, cy in river_chunks
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
        ))

        ctx = GenerationContext(seed_int, self.generator.id, 0, 0)
        self.assertEqual(ctx.fbm(3, 4, scale=60, octaves=2, linear=True),
                         ctx.fbm(3, 4, scale=60, octaves=2, linear=True))
        self.assertTrue(0.0 <= ctx.fbm(3, 4, scale=60, octaves=2) <= 1.0)
        self.assertTrue(math.isfinite(ctx.fbm(-7, 9, scale=60, octaves=2)))

    def test_initial_spawn_avoids_a_river_at_the_origin(self) -> None:
        rows = [[0 for _ in range(16)] for _ in range(16)]
        rows[0][0] = 16  # river variant 0 at world (0, 0)
        chunk = Chunk(0, 0, tuple(tuple(row) for row in rows))
        with tempfile.TemporaryDirectory() as temp:
            world = World(
                seed="spawn-test",
                save_path=Path(temp) / "world.json",
                chunks={(0, 0): chunk},
                generator_id=DEFAULT_GENERATOR_ID,
            )
            actor = world.actors[0]
            self.assertEqual((actor.x, actor.y), (1, 0))
            self.assertTrue(world.chunk_manager.is_walkable(world.tile_code(actor.x, actor.y)))

    def test_new_world_actor_is_on_walkable_terrain(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            world = World.create("river-origin-126", Path(temp) / "world.json")
            actor = world.actors[0]
            self.assertTrue(world.chunk_manager.is_walkable(world.tile_code(actor.x, actor.y)))

    def test_river_blocks_actor_movement(self) -> None:
        rows = [[0 for _ in range(16)] for _ in range(16)]
        rows[0][0] = 16
        rows[0][2] = 16
        chunk = Chunk(0, 0, tuple(tuple(row) for row in rows))
        with tempfile.TemporaryDirectory() as temp:
            world = World(
                seed="river-move-test",
                save_path=Path(temp) / "world.json",
                chunks={(0, 0): chunk},
                generator_id=DEFAULT_GENERATOR_ID,
            )
            actor = world.actors[0]
            self.assertEqual((actor.x, actor.y), (1, 0))
            result = world.apply_command(actor.actor_id, {
                "action": "move",
                "dx": 1,
                "dy": 0,
            })
            self.assertEqual(result["result"]["moved"], 0)
            self.assertEqual(result["result"]["blockedBy"], {"kind": "terrain"})

    def test_river_chunks_round_trip_through_save(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            save_path = Path(temp) / "world.json"
            world = World.create("river-20", save_path)
            actor = world.actors[0]
            world.view_snapshot(actor.actor_id, 33, 20)
            loaded = World.load(save_path)
            self.assertEqual(loaded.generator_id, DEFAULT_GENERATOR_ID)
            self.assertEqual(loaded.chunks, world.chunks)
            self.assertEqual(loaded.actors, world.actors)
            registry = loaded.generator.registry
            terrain_ids = {
                registry.decode(code)[0].spec.id
                for chunk in loaded.chunks.values()
                for row in chunk.tiles
                for code in row
            }
            self.assertEqual(terrain_ids, {0, 1})


if __name__ == "__main__":
    unittest.main()
