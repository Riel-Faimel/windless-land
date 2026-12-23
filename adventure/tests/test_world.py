import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adventure.tests._save import read_save_payload, write_save_payload
from adventure.actors import Actor
from adventure.errors import InvalidSeedError, SaveError, WorldError
from adventure.seeds import normalize_seed, seed_value
from adventure.solar import (
    CELLS_PER_SOLAR_HOUR,
    LONGITUDE_PERIOD_CELLS,
    SOLAR_DAY_SECONDS,
    SolarSnapshot,
)
from adventure.terrain import (
    CHUNK_SIZE,
    DEFAULT_GENERATOR_ID,
    Chunk,
    ChunkGenerator,
    chunk_key,
    get_generator,
    parse_chunk_key,
)
from adventure.terrain.fields.latitude import LatitudeLayout
from adventure.terrain.root.derive import SeedTree
from adventure.world import SAVE_FORMAT, World


def make_generator(seed: str) -> ChunkGenerator:
    return ChunkGenerator(get_generator(DEFAULT_GENERATOR_ID), seed_value(seed))


class WorldGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"

    def test_chunk_generation_is_deterministic_and_seed_dependent(self) -> None:
        generator = get_generator(DEFAULT_GENERATOR_ID)
        # A seeded-equator chunk of "alpha": warm enough for grass after the
        # climate habitat gate (the old (2, -3) window is now polar snow/ocean
        # and honestly contains no grass).
        first = make_generator("alpha").generate_chunk(2, 4588)
        second = make_generator("alpha").generate_chunk(2, 4588)
        other = make_generator("beta").generate_chunk(2, 4588)
        self.assertEqual(first, second)
        self.assertNotEqual(first.tiles, other.tiles)
        self.assertEqual(len(first.tiles), CHUNK_SIZE)
        self.assertTrue(all(len(row) == CHUNK_SIZE for row in first.tiles))
        generator.registry.validate_chunk(first)
        terrain_ids = {
            generator.registry.decode(code)[0].spec.id
            for row in first.tiles
            for code in row
        }
        grass_variants = {
            generator.registry.decode(code)[1]
            for row in first.tiles
            for code in row
            if generator.registry.decode(code)[0].spec.id == 0
        }
        self.assertIn(0, terrain_ids)
        self.assertGreater(len(grass_variants), 1)

    def test_seed_value_is_stable_and_generation_uses_the_same_seed(self) -> None:
        self.assertEqual(seed_value("stable-seed"), seed_value("stable-seed"))
        self.assertEqual(
            make_generator("stable-seed").generate_chunk(0, 0),
            make_generator("stable-seed").generate_chunk(0, 0),
        )

    def test_new_world_saves_actor_list_and_generates_chunks_lazily(self) -> None:
        world = World.create("performance", self.save_path, name="慵懒世界")
        self.assertEqual(world.generator_id, DEFAULT_GENERATOR_ID)
        self.assertEqual(world.chunk_count, 1)
        self.assertEqual((world.actors[0].x, world.actors[0].y), (0, 0))
        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertEqual(payload["generator"], DEFAULT_GENERATOR_ID)
        self.assertEqual(set(payload["chunks"]), {"0,0"})
        self.assertEqual(payload["seed"], "performance")
        self.assertEqual(payload["worldName"], "慵懒世界")
        self.assertEqual(payload["worldId"], world.world_id)
        self.assertEqual(len(payload["actors"]), 1)
        self.assertEqual(payload["actors"][0]["kind"], "human")
        self.assertNotIn("primaryActorId", payload)

        # A 31x17 viewport centered on (0,0) intersects four chunks; (0,0) already exists.
        center = world.actors[0].actor_id
        created = world.view_snapshot(center, 31, 17)["lastViewGenerated"]
        self.assertEqual(created, 3)
        self.assertEqual(world.chunk_count, 4)
        self.assertEqual(world.view_snapshot(center, 31, 17)["lastViewGenerated"], 0)
        expected_chunks = {(cx, cy) for cx in (-1, 0) for cy in (-1, 0)}
        self.assertEqual(set(world.chunks), expected_chunks)
        payload = read_save_payload(self.save_path)
        self.assertEqual(set(payload["chunks"]), {chunk_key(cx, cy) for cx, cy in expected_chunks})

        world.tile_code(-17, 40)
        self.assertIn((-2, 2), world.chunks)
        payload = read_save_payload(self.save_path)
        self.assertIn(chunk_key(-2, 2), payload["chunks"])

    def test_initial_spawn_falls_back_to_land_when_the_origin_is_ocean(self) -> None:
        world = World.create("ui-test-seed", self.save_path)
        actor = world.actors[0]
        self.assertNotEqual((actor.x, actor.y), (0, 0))
        self.assertTrue(world.chunk_manager.is_walkable(world.tile_code(actor.x, actor.y)))
        # The fallback searches nearby continental plate centres rather than
        # leaving the actor stranded or materializing the whole map.
        self.assertLessEqual(world.chunk_count, 4)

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

    def test_negative_coordinates_and_modulo_are_consistent(self) -> None:
        world = World.create("negative", self.save_path)
        code = world.tile_code(-1, -1)
        self.assertIn((-1, -1), world.chunks)
        direct = make_generator("negative").generate_chunk(-1, -1)
        self.assertEqual(code, direct.tile(15, 15))
        self.assertEqual(world.tile_code(-16, -16), direct.tile(0, 0))

    def test_round_trip_preserves_all_actors_and_chunks(self) -> None:
        world = World.create("performance", self.save_path)
        initial = world.actors[0].actor_id
        ai = world.add_actor("ai", "DeepSeek").actor
        world.view_snapshot(initial, 40, 20)
        world.apply_command(initial, {"action": "move", "dx": 0, "dy": 1})
        world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        world.apply_command(ai.actor_id, {"action": "say", "text": "hi"})

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.actor_count, 2)
        self.assertEqual(set(loaded.chunks), set(world.chunks))
        initial_loaded = loaded.require_actor(initial)
        self.assertEqual((initial_loaded.x, initial_loaded.y), (0, 1))
        ai_loaded = loaded.actor(ai.actor_id)
        self.assertIsNotNone(ai_loaded)
        self.assertEqual((ai_loaded.name, ai_loaded.actor_kind), ("DeepSeek", "ai"))
        self.assertEqual((ai_loaded.x, ai_loaded.y, ai_loaded.steps), (1, 1, 1))
        self.assertEqual(
            loaded.apply_command(ai.actor_id, {"action": "move", "dx": 1, "dy": 0})["result"]["moved"],
            1,
        )
        again = World.load(self.save_path)
        self.assertEqual(again.actor(ai.actor_id).x, 2)

    def test_loaded_chunks_are_authoritative_not_regenerated(self) -> None:
        world = World.create("authoritative", self.save_path)
        world.view_snapshot(world.actors[0].actor_id, 31, 17)
        key = (0, 0)
        original = world.chunks[key]
        rows = [list(row) for row in original.tiles]
        rows[0][0] = 1 if rows[0][0] != 1 else 2
        world.chunk_manager.put_chunk(Chunk(original.cx, original.cy, tuple(tuple(row) for row in rows)))
        mutated_value = world.chunks[key].tile(0, 0)
        world.save()
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.chunks[key].tile(0, 0), mutated_value)

    def test_same_seed_generates_the_same_chunk_in_different_worlds(self) -> None:
        first = World.create("same-seed", Path(self.temp.name) / "first.json")
        second = World.create("same-seed", Path(self.temp.name) / "second.json")
        first.view_snapshot(first.actors[0].actor_id, 31, 17)
        second.view_snapshot(second.actors[0].actor_id, 31, 17)
        self.assertEqual(first.chunks, second.chunks)

    def test_invalid_seeds_are_rejected(self) -> None:
        for value in ("", "   ", None):
            with self.subTest(value=value):
                with self.assertRaises(InvalidSeedError):
                    normalize_seed(value)

    def test_corrupt_or_incompatible_save_is_rejected(self) -> None:
        self.save_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        world = World.create("performance", self.save_path)
        world.view_snapshot(world.actors[0].actor_id, 31, 17)
        payload = read_save_payload(self.save_path)
        payload["format"] = SAVE_FORMAT + 1
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)
        payload["format"] = SAVE_FORMAT
        for unsupported in (DEFAULT_GENERATOR_ID + "-future", "empty-v1"):
            payload["generator"] = unsupported
            write_save_payload(self.save_path, payload)
            with self.assertRaises(SaveError):
                World.load(self.save_path)
        payload["generator"] = DEFAULT_GENERATOR_ID
        # With 16 variants per terrain, 99 is a valid tundra code; use a value
        # outside the entire terrain encoding range to test rejection.
        payload["chunks"]["0,0"]["tiles"][0][0] = 9999
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

    def test_parse_chunk_key_rejects_bad_keys(self) -> None:
        self.assertEqual(parse_chunk_key("-2,7"), (-2, 7))
        with self.assertRaises(ValueError):
            parse_chunk_key("1,2,3")
        with self.assertRaises(ValueError):
            parse_chunk_key("x,2")

    def test_generic_move_validation_collision_and_multi_actor_results(self) -> None:
        world = World.create("move-seed", self.save_path)
        actor_id = world.actors[0].actor_id
        with self.assertRaises(ValueError):
            world.apply_command(actor_id, {"action": "move", "dx": 0, "dy": 0})
        with self.assertRaises(ValueError):
            world.apply_command(actor_id, {"action": "move", "dx": 2, "dy": 0})
        ai = world.add_actor("ai", "DeepSeek").actor
        other_human = world.add_actor("human", "Alice").actor

        blocked_by_ai = world.apply_command(actor_id, {"action": "move", "dx": 1, "dy": 0})
        self.assertEqual(blocked_by_ai["result"]["moved"], 0)
        self.assertEqual(blocked_by_ai["result"]["blockedBy"]["kind"], "actor")
        self.assertEqual(blocked_by_ai["result"]["blockedBy"]["actorId"], ai.actor_id)
        self.assertEqual(blocked_by_ai["result"]["blockedBy"]["name"], "DeepSeek")

        blocked_by_actor = world.apply_command(ai.actor_id, {"action": "move", "dx": -1, "dy": 0})
        self.assertEqual(blocked_by_actor["result"]["blockedBy"]["actorId"], actor_id)

        moved = world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1, "steps": 2})
        self.assertEqual(moved["result"], {"moved": 2, "blockedBy": None, "generated": 0})
        self.assertEqual(world.require_actor(ai.actor_id).steps, 2)
        self.assertEqual(world.actor_count, 3)
        self.assertEqual(world.require_actor(other_human.actor_id).actor_kind, "human")

    def test_spawn_avoids_occupied_cells(self) -> None:
        world = World.create("performance", self.save_path)
        initial = world.actors[0].actor_id
        ai = world.add_actor("ai", "A").actor
        others = {ai.actor_id, initial}
        new = world.add_actor("ai", "B").actor
        occupied = {(a.x, a.y) for a in world.actors}
        self.assertEqual(len(occupied), 3)
        self.assertNotEqual((new.x, new.y), (0, 0))
        self.assertNotIn((new.x, new.y), {(world.actor(i).x, world.actor(i).y) for i in others if world.actor(i)})

    def test_say_command_and_invalid_command_envelopes(self) -> None:
        world = World.create("speech", self.save_path)
        ai = world.add_actor("ai", "DeepSeek").actor
        result = world.apply_command(ai.actor_id, {"action": "say", "text": "你好", "duration": 0.02})
        self.assertEqual(result["text"], "你好")
        speech = {actor["actorId"]: actor["speech"] for actor in world.world_snapshot()["actors"]}
        self.assertEqual(speech[ai.actor_id], "你好")
        with self.assertRaises(WorldError):
            world.apply_command("missing", {"action": "move", "dx": 1, "dy": 0})
        with self.assertRaises(ValueError):
            world.apply_command(ai.actor_id, {"action": "say", "text": "   "})
        with self.assertRaises(ValueError):
            world.apply_command(ai.actor_id, {"action": "say", "text": "x" * 161})
        with self.assertRaises(ValueError):
            world.apply_command(ai.actor_id, {"action": "move", "dx": 1, "dy": 0, "wrong": 1})
        time.sleep(0.03)
        speech = {actor["actorId"]: actor["speech"] for actor in world.world_snapshot()["actors"]}
        self.assertIsNone(speech[ai.actor_id])

    def test_view_and_observation_snapshots_are_actor_centered(self) -> None:
        world = World.create("performance", self.save_path, name="快照世界")
        ai = world.add_actor("ai", "DeepSeek").actor
        world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        state = world.view_snapshot(ai.actor_id, 21, 11)
        self.assertEqual(state["worldId"], world.world_id)
        self.assertEqual(state["worldName"], "快照世界")
        self.assertEqual(state["generator"], world.generator_id)
        self.assertEqual(state["selfActorId"], ai.actor_id)
        self.assertEqual(state["self"]["kind"], "ai")
        self.assertEqual(len(state["actors"]), 2)
        self.assertEqual((state["view"]["width"], state["view"]["height"]), (21, 11))
        self.assertEqual(state["view"]["x0"], 1 - 10)
        self.assertEqual(state["view"]["y0"], 1 - 5)
        self.assertTrue(all(cell for row in state["view"]["walkable"] for cell in row))

        observation = world.observation_snapshot(ai.actor_id, 2)
        self.assertEqual(observation["self"]["name"], "DeepSeek")
        self.assertEqual(observation["selfActorId"], ai.actor_id)
        self.assertEqual(observation["generator"], world.generator_id)
        self.assertEqual(observation["area"]["width"], 5)
        self.assertEqual(len(observation["area"]["tiles"]), 5)
        self.assertEqual(observation["area"]["x0"], ai.x - 2)
        self.assertEqual(len(observation["actors"]), 2)

        missing = world.observation_snapshot("missing", 2)
        self.assertIsNone(missing["self"])
        self.assertIsNone(missing["area"])
        self.assertEqual(len(missing["actors"]), 2)
        with self.assertRaises(WorldError):
            world.view_snapshot("missing")
        for width, height in ((0, 11), (21, 11.5), (162, 11)):
            with self.subTest(width=width, height=height):
                with self.assertRaises(ValueError):
                    world.view_snapshot(ai.actor_id, width, height)

    def test_view_and_observation_include_local_solar_for_center_column(self) -> None:
        clock = [1_700_000_000.0]
        world = World(
            seed="performance",
            save_path=self.save_path,
            ecology_clock=lambda: clock[0],
        )
        center = world.actors[0].actor_id
        latitude = world.latitude_degrees_at(world.actors[0].y)
        view = world.view_snapshot(center, 3, 3)
        observation = world.observation_snapshot(center, 1)
        expected = SolarSnapshot.sample(
            clock[0], world.actors[0].x, latitude
        ).to_payload()
        self.assertEqual(view["solar"], expected)
        self.assertEqual(observation["solar"], expected)
        self.assertEqual(
            set(view["solar"]),
            {
                "epoch",
                "x",
                "latitudeDegrees",
                "longitudeDegrees",
                "longitudePeriodCells",
                "dayLengthSeconds",
                "phase",
                "localHour",
                "localClock",
                "sunElevation",
                "daylight",
                "period",
                "seasonAngleDegrees",
                "declinationDegrees",
                "dayLengthHours",
                "sunriseLocalHour",
                "sunsetLocalHour",
            },
        )
        self.assertEqual(view["solar"]["epoch"], clock[0])
        self.assertEqual(view["solar"]["x"], world.actors[0].x)
        self.assertEqual(view["solar"]["latitudeDegrees"], latitude)
        self.assertEqual(observation["solar"], view["solar"])

        # Explicit ``now`` is the same clock used for interest; the next
        # request derives fresh local values without persisting any state.
        clock[0] += 60.0
        later = world.view_snapshot(center, 3, 3)
        self.assertEqual(later["solar"]["epoch"], clock[0])
        self.assertEqual(later["solar"]["x"], world.actors[0].x)
        self.assertEqual(
            later["solar"]["localClock"],
            SolarSnapshot.sample(clock[0], world.actors[0].x, latitude).local_clock,
        )
        self.assertNotEqual(view["solar"]["localClock"], later["solar"]["localClock"])
        explicit = world.view_snapshot(center, 3, 3, now=clock[0] + 17.0)
        self.assertEqual(explicit["solar"]["epoch"], clock[0] + 17.0)
        self.assertEqual(
            explicit["solar"],
            SolarSnapshot.sample(
                clock[0] + 17.0, world.actors[0].x, latitude
            ).to_payload(),
        )

        self.assertNotIn("solar", world.world_snapshot())
        missing = world.observation_snapshot("missing", 1)
        self.assertIsNone(missing["solar"])
        self.assertIsNone(missing["self"])

    def test_solar_differs_by_longitude_repeats_and_is_not_saved(self) -> None:
        noon_epoch = SOLAR_DAY_SECONDS * 1_180_000.5
        layout = LatitudeLayout.from_seed_tree(
            SeedTree(seed_value("performance"), DEFAULT_GENERATOR_ID)
        )
        # Keep these actors on the seeded equator row so the longitude-only
        # expectations (noon day, 18:00 twilight) hold in every season.
        latitude_y = int(round(layout.center))
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[
                Actor("west", "human", "West", 0, latitude_y),
                Actor(
                    "east", "ai", "East", int(6 * CELLS_PER_SOLAR_HOUR), latitude_y
                ),
                Actor(
                    "wrapped",
                    "ai",
                    "Wrapped",
                    int(LONGITUDE_PERIOD_CELLS),
                    latitude_y,
                ),
            ],
            ecology_clock=lambda: noon_epoch,
        )
        west = world.view_snapshot("west", 1, 1)
        east = world.view_snapshot("east", 1, 1)
        wrapped = world.view_snapshot("wrapped", 1, 1)
        self.assertEqual(west["solar"]["localClock"], "12:00")
        self.assertEqual(east["solar"]["localClock"], "18:00")
        self.assertEqual(wrapped["solar"]["localClock"], "12:00")
        self.assertEqual(west["solar"]["period"], "day")
        self.assertEqual(east["solar"]["period"], "twilight")
        self.assertGreater(east["solar"]["localHour"], west["solar"]["localHour"])
        self.assertLess(east["solar"]["daylight"], west["solar"]["daylight"])
        self.assertEqual(west["solar"]["x"], 0)
        self.assertEqual(east["solar"]["x"], 6 * CELLS_PER_SOLAR_HOUR)
        self.assertEqual(wrapped["solar"]["x"], LONGITUDE_PERIOD_CELLS)
        self.assertAlmostEqual(west["solar"]["latitudeDegrees"], 0.0, places=2)
        self.assertAlmostEqual(east["solar"]["latitudeDegrees"], 0.0, places=2)
        self.assertAlmostEqual(
            east["solar"]["latitudeDegrees"], west["solar"]["latitudeDegrees"]
        )
        self.assertEqual(
            east["solar"]["declinationDegrees"],
            west["solar"]["declinationDegrees"],
        )
        self.assertEqual(
            east["solar"]["dayLengthHours"], west["solar"]["dayLengthHours"]
        )
        # One full longitude wrap repeats every derived value except its x.
        wrapped_fields = {
            key: value for key, value in wrapped["solar"].items() if key != "x"
        }
        west_fields = {
            key: value for key, value in west["solar"].items() if key != "x"
        }
        self.assertEqual(wrapped_fields, west_fields)
        self.assertEqual(
            world.view_snapshot("west", 1, 1)["solar"], west["solar"]
        )
        self.assertNotIn("solar", world.world_snapshot())

        world.save()
        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], 8)
        self.assertEqual(SAVE_FORMAT, 8)

        def has_solar_key(value: object) -> bool:
            if isinstance(value, dict):
                return "solar" in value or any(
                    has_solar_key(item) for item in value.values()
                )
            if isinstance(value, (list, tuple)):
                return any(has_solar_key(item) for item in value)
            return False

        self.assertFalse(has_solar_key(payload))
        before = self.save_path.read_bytes()
        again = world.view_snapshot("west", 1, 1)
        self.assertEqual(again["solar"], west["solar"])
        self.assertEqual(self.save_path.read_bytes(), before)

    def test_solar_latitude_follows_seeded_layout_at_actor_y(self) -> None:
        epoch = SOLAR_DAY_SECONDS * 0.5
        layout = LatitudeLayout.from_seed_tree(
            SeedTree(seed_value("performance"), DEFAULT_GENERATOR_ID)
        )
        polar = layout.boundary_distances[3]
        equator_y = int(round(layout.center))
        north_y = int(round(layout.center - polar / 2.0))
        south_y = int(round(layout.center + polar / 2.0))
        far_north_y = int(round(layout.center - 2.0 * polar))
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[
                Actor("equator", "human", "Equator", 0, equator_y),
                Actor("north", "human", "North", 0, north_y),
                Actor("south", "human", "South", 0, south_y),
                Actor("far-north", "human", "Far North", 0, far_north_y),
            ],
            ecology_clock=lambda: epoch,
        )
        self.assertEqual(world.latitude_layout, layout)
        self.assertIs(
            world.latitude_layout, world._chunk_manager.field_model.latitude_layout
        )
        equator = world.view_snapshot("equator", 1, 1)["solar"]
        north = world.view_snapshot("north", 1, 1)["solar"]
        south = world.view_snapshot("south", 1, 1)["solar"]
        far_north = world.view_snapshot("far-north", 1, 1)["solar"]
        self.assertAlmostEqual(equator["latitudeDegrees"], 0.0, places=2)
        self.assertAlmostEqual(north["latitudeDegrees"], 45.0, places=2)
        self.assertAlmostEqual(south["latitudeDegrees"], -45.0, places=2)
        self.assertEqual(far_north["latitudeDegrees"], 90.0)
        self.assertAlmostEqual(
            north["latitudeDegrees"], layout.latitude_degrees_at(north_y)
        )
        self.assertAlmostEqual(
            south["latitudeDegrees"], layout.latitude_degrees_at(south_y)
        )
        self.assertNotEqual(north["latitudeDegrees"], south["latitudeDegrees"])
        self.assertNotEqual(north["dayLengthHours"], south["dayLengthHours"])
        # Just after the northern spring equinox: days lengthen in the north
        # and shorten in the south, while longitude/time/declination agree.
        self.assertEqual(north["epoch"], south["epoch"])
        self.assertEqual(north["x"], south["x"])
        self.assertEqual(north["localClock"], south["localClock"])
        self.assertEqual(north["declinationDegrees"], south["declinationDegrees"])
        self.assertGreater(north["dayLengthHours"], 12.0)
        self.assertLess(south["dayLengthHours"], 12.0)
        self.assertEqual(
            world.observation_snapshot("north", 1)["solar"], north
        )
        self.assertEqual(
            world.observation_snapshot("south", 1)["solar"], south
        )

    def test_format_seven_requires_world_identity_name_and_unique_actors(self) -> None:
        World.create("missing-id", self.save_path)
        original = read_save_payload(self.save_path)
        for field in ("worldId", "worldName"):
            payload = dict(original)
            payload.pop(field)
            write_save_payload(self.save_path, payload)
            with self.assertRaises(SaveError):
                World.load(self.save_path)
        payload = json.loads(json.dumps(original))
        payload["actors"].append(dict(payload["actors"][0]))
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)
        payload = json.loads(json.dumps(original))
        payload["format"] = SAVE_FORMAT - 1
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

    def test_world_id_is_stable_across_round_trips(self) -> None:
        first_path = self.save_path
        second_path = Path(self.temp.name) / "second.json"
        first = World.create("same-seed", first_path)
        second = World.create("same-seed", second_path)
        self.assertNotEqual(first.world_id, second.world_id)
        self.assertEqual(World.load(first_path).world_id, first.world_id)

    def test_very_long_seed_gets_a_bounded_default_world_name(self) -> None:
        seed = "seed-" + "x" * 80
        world = World.create(seed, self.save_path)
        self.assertEqual(world.name, "seed-" + "x" * 42 + "…")
        self.assertEqual(len(world.name), 48)

    def test_world_name_validation_and_round_trip(self) -> None:
        world = World.create("named-seed", self.save_path, name="  北境营地  ")
        self.assertEqual(world.name, "北境营地")
        self.assertEqual(World.load(self.save_path).name, "北境营地")
        for invalid in ("", "   ", "x" * 49, "bad\nname", 42):
            with self.subTest(name=invalid):
                with self.assertRaises(ValueError):
                    World.create("named-seed", self.save_path, name=invalid)

    def test_open_or_create_resumes_unless_forced_new(self) -> None:
        first = World.open_or_create(self.save_path, seed="first")
        first_actor = first.actors[0].actor_id
        first.view_snapshot(first_actor, 31, 17)
        first.apply_command(first_actor, {"action": "move", "dx": 1, "dy": 0})
        resumed = World.open_or_create(self.save_path, seed="ignored")
        self.assertEqual(resumed.seed, "first")
        resumed_actor = resumed.require_actor(first_actor)
        self.assertEqual((resumed_actor.x, resumed_actor.y), (1, 0))
        self.assertEqual(resumed.chunk_count, first.chunk_count)
        fresh = World.open_or_create(self.save_path, seed="flatland", force_new=True)
        self.assertEqual(fresh.seed, "flatland")
        self.assertEqual(fresh.chunk_count, 1)
        fresh_actor = fresh.require_actor(fresh.actors[0].actor_id)
        self.assertEqual((fresh_actor.x, fresh_actor.y, fresh_actor.steps), (0, 0, 0))
        self.assertEqual(World.load(self.save_path).seed, "flatland")


if __name__ == "__main__":
    unittest.main()
