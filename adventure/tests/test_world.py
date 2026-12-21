import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adventure.world import (
    CHUNK_SIZE,
    EMPTY_VARIANTS,
    GENERATOR_ID,
    SAVE_FORMAT,
    Chunk,
    Companion,
    InvalidSeedError,
    SaveError,
    World,
    WorldError,
    chunk_key,
    generate_chunk,
    is_walkable,
    normalize_companion_name,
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
        world = World.create("lazy-seed", self.save_path, name="慵懒世界")
        self.assertEqual(world.chunk_count, 0)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["chunks"], {})
        self.assertEqual(payload["seed"], "lazy-seed")
        self.assertEqual(payload["name"], "慵懒世界")
        self.assertEqual(payload["worldId"], world.world_id)
        self.assertEqual(payload["format"], SAVE_FORMAT)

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

    def test_save_retries_a_transient_replace_permission_error(self) -> None:
        world = World.create("retry-seed", self.save_path)
        real_replace = os.replace
        attempts = []

        def flaky_replace(source: str, destination: str) -> None:
            attempts.append((source, destination))
            if len(attempts) == 1:
                raise PermissionError(13, "sharing violation")
            real_replace(source, destination)

        with mock.patch("adventure.world.os.replace", side_effect=flaky_replace), mock.patch(
            "adventure.world.time.sleep"
        ) as sleep:
            world.save()

        self.assertEqual(len(attempts), 2)
        sleep.assert_called_once()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["seed"], world.seed)
        self.assertFalse(self.save_path.with_name(self.save_path.name + ".tmp").exists())

    def test_save_keeps_new_payload_when_replace_keeps_failing(self) -> None:
        world = World.create("locked-save", self.save_path)
        with mock.patch(
            "adventure.world.os.replace",
            side_effect=PermissionError(13, "sharing violation"),
        ) as replace, mock.patch("adventure.world.time.sleep") as sleep:
            with self.assertRaises(SaveError) as caught:
                world.save()

        self.assertGreaterEqual(replace.call_count, 2)
        self.assertEqual(sleep.call_count, replace.call_count - 1)
        temp_path = self.save_path.with_name(self.save_path.name + ".tmp")
        self.assertTrue(temp_path.exists())
        self.assertIn(str(temp_path), str(caught.exception))
        payload = json.loads(temp_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["seed"], world.seed)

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
        world.chunk_manager.put_chunk(Chunk(original.cx, original.cy, tuple(tuple(row) for row in rows)))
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

    def test_ai_companion_join_move_collision_and_persistence(self) -> None:
        world = World.create("companion", self.save_path)
        companion, created = world.join_companion("DeepSeek")
        self.assertTrue(created)
        self.assertEqual(companion.name, "DeepSeek")
        self.assertEqual((companion.x, companion.y), (1, 0))

        again, created_again = world.join_companion("DeepSeek")
        self.assertFalse(created_again)
        self.assertEqual(again, companion)

        # The human cannot walk onto the companion, and vice versa.
        self.assertFalse(world.move_player(1, 0))
        self.assertEqual((world.x, world.y), (0, 0))
        blocked = world.move_companion(-1, 0)
        self.assertEqual(blocked, {"moved": 0, "blocked": "human"})

        moved = world.move_companion(0, 1, steps=2)
        self.assertEqual(moved, {"moved": 2, "blocked": None})
        self.assertEqual((world.companion.x, world.companion.y), (1, 2))
        self.assertEqual(world.companion.steps, 2)

        loaded = World.load(self.save_path)
        self.assertIsNotNone(loaded.companion)
        self.assertEqual(loaded.companion.name, "DeepSeek")
        self.assertEqual((loaded.companion.x, loaded.companion.y), (1, 2))
        self.assertEqual(loaded.companion.steps, 2)

        # Renaming an existing companion keeps its position.
        renamed, created_again = loaded.join_companion("同伴")
        self.assertFalse(created_again)
        self.assertEqual(renamed.name, "同伴")
        self.assertEqual((renamed.x, renamed.y), (1, 2))

        # Rejoining without a name preserves the chosen name.
        preserved, created_again = loaded.join_companion()
        self.assertFalse(created_again)
        self.assertEqual(preserved.name, "同伴")
        self.assertEqual((preserved.x, preserved.y), (1, 2))

    def test_legacy_format_one_save_loads_without_a_companion(self) -> None:
        world = World.create("legacy", self.save_path)
        world.ensure_view(31, 17)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload["format"] = 1
        payload.pop("companion", None)
        payload.pop("name", None)
        payload.pop("worldId", None)
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")

        loaded = World.load(self.save_path)
        self.assertIsNone(loaded.companion)
        self.assertEqual(loaded.seed, "legacy")
        self.assertEqual(loaded.name, "legacy")
        self.assertTrue(loaded.world_id)
        self.assertEqual(loaded.chunk_count, 4)

        joined, created = loaded.join_companion()
        self.assertTrue(created)
        data = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(data["format"], SAVE_FORMAT)
        self.assertEqual(data["worldId"], loaded.world_id)
        self.assertEqual(data["companion"]["name"], "DeepSeek")
        self.assertEqual((joined.x, joined.y), (1, 0))

    def test_older_save_without_a_name_uses_the_seed_as_name(self) -> None:
        world = World.create("old-name-seed", self.save_path)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload["format"] = 2
        payload.pop("name", None)
        payload.pop("worldId", None)
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.name, "old-name-seed")
        self.assertTrue(loaded.world_id)
        loaded.save()
        saved = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["name"], "old-name-seed")
        self.assertEqual(saved["worldId"], loaded.world_id)

    def test_world_id_is_stable_and_legacy_ids_are_deterministic(self) -> None:
        first_path = self.save_path
        second_path = Path(self.temp.name) / "second.json"
        first = World.create("same-seed", first_path)
        second = World.create("same-seed", second_path)
        self.assertNotEqual(first.world_id, second.world_id)
        self.assertEqual(World.load(first_path).world_id, first.world_id)

        payload = json.loads(first_path.read_text(encoding="utf-8"))
        payload["format"] = 3
        payload.pop("worldId", None)
        first_path.write_text(json.dumps(payload), encoding="utf-8")
        derived_one = World.load(first_path).world_id
        derived_two = World.load(first_path).world_id
        self.assertTrue(derived_one)
        self.assertEqual(derived_one, derived_two)
        self.assertEqual(World.load(second_path).world_id, second.world_id)
        self.assertNotEqual(derived_one, first.world_id)

    def test_format_four_requires_world_id(self) -> None:
        World.create("missing-id", self.save_path)
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], SAVE_FORMAT)
        payload.pop("worldId")
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        payload["worldId"] = "   "
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

    def test_very_long_seed_gets_a_bounded_default_world_name(self) -> None:
        seed = "seed-" + "x" * 80
        world = World.create(seed, self.save_path)
        self.assertEqual(world.name, "seed-" + "x" * 42 + "…")
        self.assertEqual(len(world.name), 48)

        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload["format"] = 2
        payload.pop("name", None)
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(World.load(self.save_path).name, world.name)

    def test_world_name_validation_and_round_trip(self) -> None:
        world = World.create("named-seed", self.save_path, name="  北境营地  ")
        self.assertEqual(world.name, "北境营地")
        self.assertEqual(World.load(self.save_path).name, "北境营地")
        for invalid in ("", "   ", "x" * 49, "bad\nname", 42):
            with self.subTest(name=invalid):
                with self.assertRaises(ValueError):
                    World.create("named-seed", self.save_path, name=invalid)

    def test_companion_speech_is_ephemeral(self) -> None:
        world = World.create("speech", self.save_path)
        with self.assertRaises(WorldError):
            world.set_companion_speech("hello")
        world.join_companion("DeepSeek")
        world.set_companion_speech("你好", duration=0.02)
        self.assertEqual(world.active_companion_speech(), "你好")
        time.sleep(0.04)
        self.assertIsNone(world.active_companion_speech())
        with self.assertRaises(ValueError):
            world.set_companion_speech("   ", duration=1)
        with self.assertRaises(ValueError):
            world.set_companion_speech("x" * 161, duration=1)

    def test_api_snapshot_contains_actors_and_local_view(self) -> None:
        world = World.create("snapshot", self.save_path)
        world.ensure_view(31, 17)
        world.join_companion("DeepSeek")
        world.move_companion(0, 1)
        snapshot = world.api_snapshot()
        self.assertEqual(snapshot["seed"], "snapshot")
        self.assertEqual(snapshot["worldId"], world.world_id)
        self.assertEqual(snapshot["worldName"], "snapshot")
        self.assertEqual(snapshot["human"]["x"], 0)
        self.assertEqual(snapshot["humanOffset"], {"dx": -1, "dy": -1})
        self.assertEqual(snapshot["companion"]["name"], "DeepSeek")
        self.assertEqual((snapshot["view"]["width"], snapshot["view"]["height"]), (21, 11))
        self.assertEqual(len(snapshot["view"]["tiles"]), 11)
        self.assertEqual(len(snapshot["view"]["tiles"][0]), 21)
        self.assertEqual(len(snapshot["view"]["walkable"]), 11)
        self.assertTrue(all(cell for row in snapshot["view"]["walkable"] for cell in row))
        # The view is centered on the companion when one exists.
        self.assertEqual(snapshot["view"]["x0"], 1 - 10)
        self.assertEqual(snapshot["view"]["y0"], 1 - 5)
        with self.assertRaises(ValueError):
            world.api_snapshot(0, 11)
        with self.assertRaises(ValueError):
            world.api_snapshot(21, 11.5)

    def test_client_snapshot_is_human_centered_and_includes_speech(self) -> None:
        world = World.create("client-seed", self.save_path, name="客户端世界")
        snapshot = world.client_snapshot(15, 9)
        self.assertEqual(snapshot["name"], "客户端世界")
        self.assertEqual(snapshot["worldName"], "客户端世界")
        self.assertEqual(snapshot["worldId"], world.world_id)
        self.assertEqual((snapshot["view"]["width"], snapshot["view"]["height"]), (15, 9))
        self.assertEqual((snapshot["view"]["x0"], snapshot["view"]["y0"]), (-7, -4))
        self.assertEqual((snapshot["human"]["x"], snapshot["human"]["y"]), (0, 0))
        self.assertEqual(snapshot["human"]["chunkX"], 0)
        self.assertIsNone(snapshot["speech"])
        self.assertGreater(snapshot["lastViewGenerated"], 0)
        self.assertEqual(snapshot["savePath"], str(self.save_path))

        world.join_companion("ClientAI")
        world.set_companion_speech("你好", duration=5)
        world.move_player(0, 1, view=(15, 9))
        snapshot = world.client_snapshot(15, 9)
        self.assertEqual(snapshot["companion"]["name"], "ClientAI")
        self.assertEqual(snapshot["speech"], "你好")
        self.assertEqual(snapshot["humanOffset"], {"dx": -1, "dy": 1})
        # The view follows the human rather than the companion.
        self.assertEqual(snapshot["view"]["x0"], world.x - 7)
        self.assertEqual(snapshot["view"]["y0"], world.y - 4)
        for width, height in ((0, 9), (15, 0), (162, 9), (15, 102), (True, 9)):
            with self.subTest(width=width, height=height):
                with self.assertRaises(ValueError):
                    world.client_snapshot(width, height)

    def test_move_player_result_reports_why_the_human_is_blocked(self) -> None:
        world = World.create("move-result", self.save_path)
        world.join_companion("BlockingAI")
        blocked = world.move_player_result(1, 0)
        self.assertEqual(blocked.moved, 0)
        self.assertEqual(blocked.blocked, "companion")
        self.assertTrue(world.move_player_result(0, 1).moved == 1)
        self.assertEqual((world.x, world.y), (0, 1))

    def test_companion_name_validation(self) -> None:
        self.assertEqual(normalize_companion_name("  DeepSeek  "), "DeepSeek")
        with self.assertRaises(ValueError):
            normalize_companion_name("")
        with self.assertRaises(ValueError):
            normalize_companion_name("x" * 25)
        with self.assertRaises(ValueError):
            normalize_companion_name("bad\nname")
        with self.assertRaises(ValueError):
            Companion("", 0, 0)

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
