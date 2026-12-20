import json
import tempfile
import unittest
from pathlib import Path

from adventure.world import (
    CHUNK_SIZE,
    EMPTY_VARIANTS,
    GENERATOR_ID,
    SAVE_FORMAT,
    Chunk,
    InvalidSeedError,
    SaveError,
    World,
    chunk_key,
    generate_chunk,
    is_walkable,
    normalize_seed,
    parse_chunk_key,
    seed_value,
    terrain_name,
    tile_terrain,
)


class WorldGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"

    def test_chunk_generation_is_deterministic_and_seed_dependent(self) -> None:
        first = generate_chunk("alpha", 2, -3)
        second = generate_chunk("alpha", 2, -3)
        other = generate_chunk("beta", 2, -3)

        self.assertEqual(first, second)
        self.assertNotEqual(first.tiles, other.tiles)
        self.assertEqual(len(first.tiles), CHUNK_SIZE)
        self.assertTrue(all(len(row) == CHUNK_SIZE for row in first.tiles))
        self.assertTrue(
            all(0 <= code < EMPTY_VARIANTS for row in first.tiles for code in row)
        )
        self.assertTrue(
            all(tile_terrain(code) == 0 and is_walkable(code) and terrain_name(code) == "empty"
                for row in first.tiles for code in row)
        )

    def test_seed_value_and_ground_variant_are_stable(self) -> None:
        self.assertEqual(seed_value("stable-seed"), seed_value("stable-seed"))
        self.assertEqual(
            generate_chunk("stable-seed", 0, 0),
            generate_chunk("stable-seed", 0, 0, seed_int=seed_value("stable-seed")),
        )

    def test_new_world_saves_no_chunks_and_generates_lazily(self) -> None:
        world = World.create("lazy-seed", self.save_path)
        self.assertEqual(world.chunk_count, 0)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["chunks"], {})
        self.assertEqual(payload["seed"], "lazy-seed")

        # A 31x17 viewport centered on (0,0) intersects four 16x16 chunks.
        created = world.ensure_view(31, 17)
        self.assertEqual(created, 4)
        self.assertEqual(world.chunk_count, 4)
        self.assertEqual(world.ensure_view(31, 17), 0)

        expected_chunks = {(cx, cy) for cx in (-1, 0) for cy in (-1, 0)}
        self.assertEqual(set(world.chunks), expected_chunks)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(set(payload["chunks"]), {chunk_key(cx, cy) for cx, cy in expected_chunks})

        # Touching an unseen chunk generates and saves only that chunk.
        world.tile_code(-17, 40)
        self.assertIn((-2, 2), world.chunks)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertIn(chunk_key(-2, 2), payload["chunks"])
        self.assertEqual(len(payload["chunks"]), world.chunk_count)

    def test_negative_coordinates_and_modulo_are_consistent(self) -> None:
        world = World.create("negative", self.save_path)
        code = world.tile_code(-1, -1)
        self.assertIn((-1, -1), world.chunks)
        direct = generate_chunk("negative", -1, -1)
        self.assertEqual(code, direct.tile(15, 15))
        self.assertEqual(world.tile_code(-16, -16), generate_chunk("negative", -1, -1).tile(0, 0))
        self.assertIn((-1, -1), world.chunks)

    def test_save_load_round_trip_preserves_player_and_generated_chunks(self) -> None:
        world = World.create("roundtrip", self.save_path)
        world.ensure_view(40, 20)
        world.tile_code(100, 100)
        world.move_player(1, 0, view=(40, 20))
        world.move_player(0, -1, view=(40, 20))

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.seed, world.seed)
        self.assertEqual((loaded.x, loaded.y, loaded.steps), (1, -1, 2))
        self.assertEqual(set(loaded.chunks), set(world.chunks))
        for key, chunk in world.chunks.items():
            self.assertEqual(loaded.chunks[key], chunk)
        self.assertEqual(loaded.tile_code(0, 0), world.tile_code(0, 0))

        # Movement keeps working after a reload and persists again.
        self.assertTrue(loaded.move_player(1, 0, view=(40, 20)))
        again = World.load(self.save_path)
        self.assertEqual((again.x, again.y, again.steps), (2, -1, 3))

    def test_loaded_chunks_are_authoritative_not_regenerated(self) -> None:
        world = World.create("authoritative", self.save_path)
        world.ensure_view(31, 17)
        key = (0, 0)
        original = world.chunks[key]
        rows = [list(row) for row in original.tiles]
        rows[0][0] = 1 if rows[0][0] != 1 else 2
        world.chunks[key] = Chunk(original.cx, original.cy, tuple(tuple(row) for row in rows))
        mutated_value = world.chunks[key].tile(0, 0)
        world.save()

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.chunks[key].tile(0, 0), mutated_value)
        self.assertEqual(loaded.chunks[key].tiles, world.chunks[key].tiles)

    def test_same_seed_generates_the_same_chunk_in_different_worlds(self) -> None:
        first = World.create("same-seed", Path(self.temp.name) / "first.json")
        second = World.create("same-seed", Path(self.temp.name) / "second.json")
        first.ensure_view(31, 17)
        second.ensure_view(31, 17)
        self.assertEqual(first.chunks, second.chunks)

        other = World.create("other-seed", Path(self.temp.name) / "other.json")
        other.ensure_view(31, 17)
        self.assertNotEqual(first.chunks[(0, 0)].tiles, other.chunks[(0, 0)].tiles)

    def test_invalid_seeds_are_rejected(self) -> None:
        for value in ("", "   ", None):
            with self.assertRaises(InvalidSeedError):
                normalize_seed(value)

    def test_corrupt_or_incompatible_save_is_rejected(self) -> None:
        self.save_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        world = World.create("version-seed", self.save_path)
        world.ensure_view(31, 17)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload["format"] = SAVE_FORMAT + 1
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        payload["format"] = SAVE_FORMAT
        payload["generator"] = GENERATOR_ID + "-future"
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        payload["generator"] = GENERATOR_ID
        payload["chunks"]["0,0"]["tiles"][0][0] = 99
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

    def test_parse_chunk_key_rejects_bad_keys(self) -> None:
        self.assertEqual(parse_chunk_key("-2,7"), (-2, 7))
        with self.assertRaises(ValueError):
            parse_chunk_key("1,2,3")
        with self.assertRaises(ValueError):
            parse_chunk_key("x,2")

    def test_move_validation(self) -> None:
        world = World.create("move-seed", self.save_path)
        with self.assertRaises(ValueError):
            world.move_player(0, 0)
        with self.assertRaises(ValueError):
            world.move_player(2, 0)
        self.assertTrue(world.move_player(1, 1, view=(31, 17)))
        self.assertEqual((world.x, world.y, world.steps), (1, 1, 1))

    def test_open_or_create_resumes_unless_forced_new(self) -> None:
        first = World.open_or_create(self.save_path, seed="first")
        first.ensure_view(31, 17)
        first.move_player(1, 0, view=(31, 17))

        resumed = World.open_or_create(self.save_path, seed="ignored")
        self.assertEqual(resumed.seed, "first")
        self.assertEqual((resumed.x, resumed.y), (1, 0))
        self.assertEqual(resumed.chunk_count, first.chunk_count)

        fresh = World.open_or_create(self.save_path, seed="second", force_new=True)
        self.assertEqual(fresh.seed, "second")
        self.assertEqual(fresh.chunk_count, 0)
        self.assertEqual((fresh.x, fresh.y, fresh.steps), (0, 0, 0))
        self.assertEqual(World.load(self.save_path).seed, "second")


if __name__ == "__main__":
    unittest.main()
