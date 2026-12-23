"""Hands, twig harvesting, fresh water, campfires and resting (survival v1)."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from adventure.actors import Actor
from adventure.body import GAME_DAY_SECONDS
from adventure.errors import SaveError, WorldError
from adventure.inventory import (
    BACKPACK_SIZE,
    FLOWER_ITEM_ID,
    HAND_SIZE,
    Inventory,
    InventoryStore,
    RASPBERRY_ITEM_ID,
    TWIG_ITEM_ID,
    empty_inventory,
)
from adventure.tests._save import read_save_payload, write_save_payload
from adventure.world import (
    CAMPFIRE_BURN_SECONDS,
    CAMPFIRE_TWIG_COST,
    FLOWER_MORALE,
    FRESH_WATER_HYDRATION,
    INTERACT_OFFSETS,
    RASPBERRY_HYDRATION,
    RASPBERRY_NUTRITION,
    TWIG_COOLDOWN_SECONDS,
    World,
)

HOUR = GAME_DAY_SECONDS / 24.0


class MutableClock:
    """Deterministic world epoch used by the ecology clock and interact timers."""

    def __init__(self, value: float = 10_000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def terrain_code(world: World, key: str, variant: int = 0) -> int:
    registry = world.generator.registry
    for terrain_id, module in enumerate(registry.modules):
        if module.spec.key == key:
            return registry.encode(terrain_id, variant)
    raise AssertionError(f"unknown terrain {key!r}")


def tree_entity(x: int = 1, y: int = 0) -> dict:
    return {"id": "tree:test", "kind": "tree", "x": x, "y": y, "variant": 0}


def rock_entity(entity_id: str, x: int, y: int) -> dict:
    return {"id": entity_id, "kind": "rock", "x": x, "y": y, "variant": 0}


def entities_state(*entities: dict) -> dict:
    return {"populatedChunks": ["0,0"], "list": list(entities)}


class SurvivalHandsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = MutableClock()
        self._world_count = 0

    def _world(
        self,
        *,
        actors: list[Actor] | None = None,
        entities: dict | None = None,
        inventories: InventoryStore | None = None,
    ) -> World:
        self._world_count += 1
        path = Path(self.temp.name) / f"world-{self._world_count}.msgpack"
        return World(
            seed="performance",
            save_path=path,
            actors=(
                actors
                if actors is not None
                else [Actor("a", "human", "A", 0, 0, 0)]
            ),
            entities=entities,
            inventories=inventories,
            ecology_clock=self.clock,
            flower_regrowth_seconds=5.0,
            raspberry_regrow_seconds=5.0,
        )

    def _plain_ground(self, world: World, actor_id: str = "a") -> None:
        """Make the actor's cell and all 8 neighbours plain grass (code 0)."""
        actor = world.require_actor(actor_id)
        for dx, dy in INTERACT_OFFSETS:
            world.set_tile_code(actor.x + dx, actor.y + dy, 0)

    def _build_campfire(
        self, world: World, actor_id: str = "a", *, hand: str = "right", slot: int = 0
    ) -> dict:
        world.add_inventory_item(
            actor_id, TWIG_ITEM_ID, CAMPFIRE_TWIG_COST
        )
        response = world.apply_command(
            actor_id, {"action": "use_item", "hand": hand, "slot": slot}
        )
        self.assertTrue(response["result"]["used"], response["result"])
        return response["result"]["campfire"]


class InventoryHandsModelTests(SurvivalHandsTestCase):
    def test_hand_shape_and_consume_order_is_active_hand_first(self) -> None:
        inventory = Inventory(
            right_hand=[{"item": TWIG_ITEM_ID, "count": 1}, None, None],
            left_hand=[{"item": TWIG_ITEM_ID, "count": 1}, None, None],
            backpack=[{"item": TWIG_ITEM_ID, "count": 2}] + [None] * 26,
        )
        self.assertEqual(inventory.total(TWIG_ITEM_ID), 4)
        # Atomic: asking for more than is carried changes nothing.
        self.assertFalse(
            inventory.consume(
                TWIG_ITEM_ID, 5, prefer_container="right_hand"
            )
        )
        self.assertEqual(inventory.total(TWIG_ITEM_ID), 4)
        self.assertTrue(
            inventory.consume(
                TWIG_ITEM_ID, 3, prefer_container="right_hand"
            )
        )
        # Active hand, then the other hand, then the backpack.
        self.assertIsNone(inventory.stack("right_hand", 0))
        self.assertIsNone(inventory.stack("left_hand", 0))
        self.assertEqual(
            inventory.stack("backpack", 0),
            {"item": TWIG_ITEM_ID, "count": 1},
        )
        self.assertEqual(inventory.to_dict()["right_hand"], [None] * HAND_SIZE)
        self.assertEqual(len(inventory.to_dict()["backpack"]), BACKPACK_SIZE)

    def test_remove_from_one_slot_and_empty_inventory_shape(self) -> None:
        self.assertEqual(
            empty_inventory(),
            {
                "right_hand": [None] * 3,
                "left_hand": [None] * 3,
                "backpack": [None] * 27,
            },
        )
        inventory = Inventory(
            right_hand=[{"item": RASPBERRY_ITEM_ID, "count": 2}, None, None]
        )
        self.assertFalse(inventory.remove("right_hand", 0, 3))
        self.assertEqual(inventory.stack("right_hand", 0)["count"], 2)
        self.assertTrue(inventory.remove("right_hand", 0, 2))
        self.assertIsNone(inventory.stack("right_hand", 0))
        with self.assertRaises(ValueError):
            inventory.remove("right_hand", 3, 1)
        with self.assertRaises(ValueError):
            inventory.remove("backpack", 27, 1)


class InteractTwigWaterTests(SurvivalHandsTestCase):
    def test_twig_cooldown_is_per_tree_and_persisted(self) -> None:
        world = self._world(entities=entities_state(tree_entity()))
        self._plain_ground(world)
        tree_before = world.entity("tree:test")
        cooldown_until = self.clock.value + TWIG_COOLDOWN_SECONDS

        response = world.apply_command("a", {"action": "interact"})
        collected = response["result"]["collected"]
        self.assertEqual(collected["item"], TWIG_ITEM_ID)
        self.assertEqual(collected["count"], 1)
        self.assertEqual(collected["source"]["kind"], "tree")
        self.assertEqual(collected["source"]["entityId"], "tree:test")
        self.assertEqual(
            (collected["source"]["x"], collected["source"]["y"]), (1, 0)
        )
        self.assertEqual(collected["source"]["cooldownUntil"], cooldown_until)
        self.assertEqual(
            response["inventory"]["right_hand"][0],
            {"item": TWIG_ITEM_ID, "count": 1},
        )
        self.assertEqual(world.twig_cooldowns(), {"tree:test": cooldown_until})
        # The tree entity is untouched: same id, cell, variant and blocking.
        self.assertEqual(world.entity("tree:test"), tree_before)
        self.assertIsNotNone(world.blocking_entity_at(1, 0))

        # The same tree is unavailable until its cooldown has elapsed.
        revision = world.revision
        second = world.apply_command("a", {"action": "interact"})
        self.assertIsNone(second["result"]["collected"])
        self.assertNotIn("drink", second["result"])
        self.assertEqual(second["revision"], revision)
        self.assertEqual(world.twig_cooldowns(), {"tree:test": cooldown_until})

        payload = read_save_payload(world.save_path)
        self.assertEqual(payload["twig_cooldowns"], {"tree:test": cooldown_until})
        self.assertTrue(
            any(entity["id"] == "tree:test" for entity in payload["entities"]["list"])
        )

        loaded = World.load(world.save_path, ecology_clock=self.clock)
        self.assertEqual(loaded.twig_cooldowns(), {"tree:test": cooldown_until})
        self.clock.value = cooldown_until - 0.001
        blocked = loaded.apply_command("a", {"action": "interact"})
        self.assertIsNone(blocked["result"]["collected"])
        self.clock.value = cooldown_until
        again = loaded.apply_command("a", {"action": "interact"})
        self.assertEqual(again["result"]["collected"]["item"], TWIG_ITEM_ID)
        self.assertEqual(
            again["inventory"]["right_hand"][0],
            {"item": TWIG_ITEM_ID, "count": 2},
        )
        self.assertEqual(
            loaded.twig_cooldowns(),
            {"tree:test": cooldown_until + TWIG_COOLDOWN_SECONDS},
        )

    def test_interact_priority_flower_then_twig_then_fresh_water(self) -> None:
        world = self._world(entities=entities_state(tree_entity()))
        self._plain_ground(world)
        world.set_tile_code(0, 0, 2)  # flowering grass on the actor's cell
        world.set_tile_code(-1, 0, terrain_code(world, "river"))

        flower = world.apply_command("a", {"action": "interact"})
        self.assertEqual(flower["result"]["collected"]["item"], FLOWER_ITEM_ID)

        twig = world.apply_command("a", {"action": "interact"})
        self.assertEqual(twig["result"]["collected"]["item"], TWIG_ITEM_ID)
        self.assertNotIn("drink", twig["result"])

        water = world.apply_command("a", {"action": "interact"})
        self.assertIsNone(water["result"]["collected"])
        self.assertEqual(
            water["result"]["drink"]["source"],
            {"kind": "fresh_water", "terrain": "river", "x": -1, "y": 0},
        )
        self.assertEqual(
            water["result"]["drink"]["hydration"], FRESH_WATER_HYDRATION
        )

    def test_fresh_water_drinking_keys_ocean_and_no_flu(self) -> None:
        world = self._world()
        self._plain_ground(world)
        world.apply_body_effect("a", hydration=-50)
        self.assertAlmostEqual(
            world.body_snapshot("a")["needs"]["hydration"], 50.0
        )

        for terrain_key in ("river", "stream", "great_river"):
            with self.subTest(terrain=terrain_key):
                world.set_tile_code(-1, 0, terrain_code(world, terrain_key))
                before = world.body_snapshot("a")["needs"]["hydration"]
                response = world.apply_command("a", {"action": "interact"})
                result = response["result"]
                self.assertIsNone(result["collected"])
                self.assertEqual(
                    result["drink"]["source"]["terrain"], terrain_key
                )
                self.assertEqual(
                    result["drink"]["source"]["kind"], "fresh_water"
                )
                self.assertEqual(
                    result["drink"]["hydration"], FRESH_WATER_HYDRATION
                )
                after = world.body_snapshot("a")["needs"]["hydration"]
                self.assertAlmostEqual(
                    after, min(100.0, before + FRESH_WATER_HYDRATION)
                )
                self.assertEqual(world.body_snapshot("a")["conditions"], [])
                self.assertEqual(world.body_status("a")["fluChecks"], 0)
                self.assertNotIn("health", world.body_snapshot("a"))

        # Ocean and wetland are not fresh drinking water.
        world.set_tile_code(-1, 0, terrain_code(world, "ocean"))
        world.apply_body_effect("a", hydration=-10)
        before = world.body_snapshot("a")["needs"]["hydration"]
        ocean = world.apply_command("a", {"action": "interact"})
        self.assertIsNone(ocean["result"]["collected"])
        self.assertNotIn("drink", ocean["result"])
        self.assertEqual(
            world.body_snapshot("a")["needs"]["hydration"], before
        )
        world.set_tile_code(-1, 0, terrain_code(world, "wetland"))
        wetland = world.apply_command("a", {"action": "interact"})
        self.assertNotIn("drink", wetland["result"])

    def test_full_inventory_still_drinks_without_a_container_item(self) -> None:
        world = self._world()
        self._plain_ground(world)
        capacity = (HAND_SIZE * 2 + BACKPACK_SIZE) * 99
        filled = world.add_inventory_item("a", FLOWER_ITEM_ID, capacity)
        self.assertEqual(filled["leftover"], 0)
        world.set_tile_code(-1, 0, terrain_code(world, "stream"))
        world.apply_body_effect("a", hydration=-10)
        before = world.body_snapshot("a")["needs"]["hydration"]
        response = world.apply_command("a", {"action": "interact"})
        self.assertIsNone(response["result"]["collected"])
        self.assertEqual(
            response["result"]["drink"]["source"]["terrain"], "stream"
        )
        self.assertAlmostEqual(
            world.body_snapshot("a")["needs"]["hydration"],
            min(100.0, before + FRESH_WATER_HYDRATION),
        )
        self.assertEqual(response["inventory"], filled["inventory"])


class UseItemTests(SurvivalHandsTestCase):
    def test_use_item_raspberry_flower_and_empty_slot(self) -> None:
        world = self._world()
        world.apply_body_effect(
            "a", hydration=-20, nutrition=-20, morale=-10
        )
        world.add_inventory_item("a", RASPBERRY_ITEM_ID, 2)
        world.add_inventory_item("a", FLOWER_ITEM_ID, 1)
        before = world.body_snapshot("a")["needs"]
        self.assertEqual(before["hydration"], 80.0)
        self.assertEqual(before["nutrition"], 80.0)
        self.assertEqual(before["morale"], 90.0)

        used = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 0}
        )
        self.assertEqual(used["action"], "use_item")
        self.assertTrue(used["result"]["used"])
        self.assertEqual(used["result"]["item"], RASPBERRY_ITEM_ID)
        self.assertEqual(used["result"]["consumed"], 1)
        self.assertEqual(
            used["result"]["effects"],
            {"nutrition": RASPBERRY_NUTRITION, "hydration": RASPBERRY_HYDRATION},
        )
        self.assertEqual(
            used["inventory"]["right_hand"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 1},
        )
        needs = world.body_snapshot("a")["needs"]
        self.assertAlmostEqual(
            needs["nutrition"], before["nutrition"] + RASPBERRY_NUTRITION
        )
        self.assertAlmostEqual(
            needs["hydration"], before["hydration"] + RASPBERRY_HYDRATION
        )
        self.assertAlmostEqual(needs["morale"], before["morale"])

        moved = world.apply_command(
            "a",
            {
                "action": "inventory_move",
                "from": "right_hand",
                "fromIndex": 1,
                "to": "left_hand",
                "toIndex": 2,
            },
        )
        self.assertTrue(moved["result"]["moved"])
        morale_before = needs["morale"]
        flower = world.apply_command(
            "a", {"action": "use_item", "hand": "left", "slot": 2}
        )
        self.assertTrue(flower["result"]["used"])
        self.assertEqual(flower["result"]["item"], FLOWER_ITEM_ID)
        self.assertEqual(flower["result"]["effects"], {"morale": FLOWER_MORALE})
        self.assertIsNone(flower["inventory"]["left_hand"][2])
        self.assertAlmostEqual(
            world.body_snapshot("a")["needs"]["morale"],
            morale_before + FLOWER_MORALE,
        )
        self.assertEqual(
            flower["inventory"]["right_hand"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 1},
        )

        # An empty active slot is a normal non-crash result without effects.
        revision = world.revision
        body = world.body_snapshot("a")
        empty = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 2}
        )
        self.assertEqual(
            empty["result"], {"used": False, "reason": "empty_slot"}
        )
        self.assertEqual(empty["revision"], revision)
        self.assertEqual(world.revision, revision)
        self.assertEqual(world.body_snapshot("a"), body)

    def test_use_item_malformed_payloads_are_rejected(self) -> None:
        world = self._world()
        revision = world.revision
        inventory = world.inventory_snapshot("a")
        invalid = [
            {"action": "use_item"},
            {"action": "use_item", "hand": "right"},
            {"action": "use_item", "slot": 0},
            {"action": "use_item", "hand": "middle", "slot": 0},
            {"action": "use_item", "hand": "Right", "slot": 0},
            {"action": "use_item", "hand": None, "slot": 0},
            {"action": "use_item", "hand": "right", "slot": -1},
            {"action": "use_item", "hand": "right", "slot": 3},
            {"action": "use_item", "hand": "right", "slot": True},
            {"action": "use_item", "hand": "right", "slot": 1.0},
            {"action": "use_item", "hand": "right", "slot": "0"},
            {"action": "use_item", "hand": "right", "slot": 0, "x": 1},
        ]
        for command in invalid:
            with self.subTest(command=command), self.assertRaises(ValueError):
                world.apply_command("a", command)
        with self.assertRaises(WorldError):
            world.apply_command(
                "missing", {"action": "use_item", "hand": "right", "slot": 0}
            )
        self.assertEqual(world.revision, revision)
        self.assertEqual(world.inventory_snapshot("a"), inventory)
        self.assertEqual(world.body_snapshot("a")["needs"]["hydration"], 100.0)

    def test_use_twig_consumes_active_hand_then_other_hand_then_backpack(self) -> None:
        inventory = Inventory(
            right_hand=[{"item": TWIG_ITEM_ID, "count": 1}, None, None],
            left_hand=[{"item": TWIG_ITEM_ID, "count": 1}, None, None],
            backpack=[{"item": TWIG_ITEM_ID, "count": 2}] + [None] * 26,
        )
        world = self._world(inventories=InventoryStore({"a": inventory}))
        response = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 0}
        )
        result = response["result"]
        self.assertTrue(result["used"])
        self.assertEqual(result["item"], TWIG_ITEM_ID)
        self.assertEqual(result["consumed"], CAMPFIRE_TWIG_COST)
        inventory_after = response["inventory"]
        self.assertIsNone(inventory_after["right_hand"][0])
        self.assertIsNone(inventory_after["left_hand"][0])
        self.assertEqual(
            inventory_after["backpack"][0],
            {"item": TWIG_ITEM_ID, "count": 1},
        )
        self.assertEqual(world.inventory_snapshot("a"), inventory_after)

    def test_campfire_placement_snapshots_blocks_movement_and_expires(self) -> None:
        world = self._world()
        self._plain_ground(world)
        start = self.clock.value
        campfire = self._build_campfire(world)
        self.assertEqual(
            set(campfire), {"id", "x", "y", "expiresAt"}
        )
        # First valid adjacent cell in N, E, S, W, NE, NW, SE, SW order.
        self.assertEqual((campfire["x"], campfire["y"]), (0, -1))
        self.assertEqual(campfire["expiresAt"], start + CAMPFIRE_BURN_SECONDS)
        self.assertEqual(world.inventory_snapshot("a")["right_hand"], [None] * 3)
        self.assertEqual(
            [entry.to_payload() for entry in world.campfires], [campfire]
        )

        view = world.view_snapshot("a", 9, 7)
        self.assertEqual(view["campfires"], [campfire])
        observation = world.observation_snapshot("a", 2)
        self.assertEqual(observation["campfires"], [campfire])
        self.assertNotIn("health", view["body"])
        self.assertNotIn("health", observation["body"])

        # A lit campfire blocks movement; it is not an entity or terrain edit.
        blocked = world.apply_command("a", {"action": "move", "dx": 0, "dy": -1})
        self.assertEqual(blocked["result"]["moved"], 0)
        self.assertEqual(blocked["result"]["blockedBy"], {"kind": "terrain"})
        self.assertEqual((world.require_actor("a").x, world.require_actor("a").y), (0, 0))
        # The fire is represented only by campfire state, not by a new entity.
        self.assertIsNone(world.blocking_entity_at(0, -1))
        self.assertIsNone(world.entity("campfire"))

        world.save()
        payload = read_save_payload(world.save_path)
        self.assertEqual(payload["format"], 8)
        self.assertEqual(payload["campfires"], [campfire])

        loaded = World.load(world.save_path, ecology_clock=self.clock)
        self.assertEqual(
            [entry.to_payload() for entry in loaded.campfires], [campfire]
        )
        self.assertEqual(
            loaded.view_snapshot("a", 5, 5)["campfires"], [campfire]
        )

        world.tick(start + CAMPFIRE_BURN_SECONDS - 0.001)
        self.assertEqual(len(world.campfires), 1)
        expired = world.tick(start + CAMPFIRE_BURN_SECONDS)
        self.assertEqual(expired["campfiresExpired"], 1)
        self.assertEqual(world.campfires, ())
        self.assertEqual(world.view_snapshot("a", 5, 5)["campfires"], [])
        self.assertEqual(world.observation_snapshot("a", 2)["campfires"], [])
        world.save()
        self.assertEqual(read_save_payload(world.save_path)["campfires"], [])
        self.assertGreater(world.revision, 0)

    def test_placement_skips_entity_and_actor_and_fails_without_consuming(self) -> None:
        # N is a rock, E is occupied by actor b -> the campfire goes south.
        world = self._world(
            actors=[
                Actor("a", "human", "A", 0, 0, 0),
                Actor("b", "human", "B", 1, 0, 0),
            ],
            entities=entities_state(rock_entity("rock:n", 0, -1)),
        )
        self._plain_ground(world)
        campfire = self._build_campfire(world)
        self.assertEqual((campfire["x"], campfire["y"]), (0, 1))

        # Surround the actor with blocking entities: no site, no consumption.
        blocked_world = self._world(
            entities=entities_state(
                *[
                    rock_entity(f"rock:{index}", dx, dy)
                    for index, (dx, dy) in enumerate(
                        INTERACT_OFFSETS[1:]
                    )
                ]
            )
        )
        self._plain_ground(blocked_world)
        blocked_world.add_inventory_item(
            "a", TWIG_ITEM_ID, CAMPFIRE_TWIG_COST
        )
        before = blocked_world.inventory_snapshot("a")
        response = blocked_world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 0}
        )
        self.assertEqual(
            response["result"],
            {
                "used": False,
                "item": TWIG_ITEM_ID,
                "reason": "no_campfire_site",
            },
        )
        self.assertEqual(blocked_world.inventory_snapshot("a"), before)
        self.assertEqual(blocked_world.campfires, ())
        self.assertEqual(
            blocked_world.view_snapshot("a", 5, 5)["campfires"], []
        )

    def test_twig_campfire_fails_with_fewer_than_three_twigs(self) -> None:
        inventory = Inventory(
            right_hand=[{"item": TWIG_ITEM_ID, "count": 2}, None, None]
        )
        world = self._world(inventories=InventoryStore({"a": inventory}))
        revision = world.revision
        response = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 0}
        )
        self.assertEqual(
            response["result"],
            {
                "used": False,
                "item": TWIG_ITEM_ID,
                "reason": "not_enough_twigs",
            },
        )
        self.assertEqual(response["revision"], revision)
        self.assertEqual(world.inventory_snapshot("a"), inventory.to_dict())
        self.assertEqual(world.campfires, ())


class RestAndBodyIntegrationTests(SurvivalHandsTestCase):
    def test_sleep_needs_no_campfire_and_is_exclusive_with_rest(self) -> None:
        world = self._world()
        self._plain_ground(world)
        view = world.view_snapshot("a", 5, 5)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsNone(view["sleepQuality"])

        # Anywhere: sleeping does not require a campfire.
        slept = world.apply_command("a", {"action": "sleep", "sleeping": True})
        self.assertEqual(slept["result"]["sleeping"], True)
        self.assertEqual(slept["result"]["sleepElapsed"], 0.0)
        self.assertIs(slept["result"]["sleepCanWake"], False)
        view = world.view_snapshot("a", 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertGreaterEqual(view["sleepQuality"], 0.0)
        self.assertLessEqual(view["sleepQuality"], 1.0)
        self.assertFalse(view["resting"])
        self.assertTrue(world.observation_snapshot("a", 2)["sleeping"])
        self.assertEqual(world.observation_snapshot("a", 2)["sleepElapsed"], 0.0)
        self.assertIs(
            world.observation_snapshot("a", 2)["sleepCanWake"], False
        )
        self.assertEqual(
            world.observation_snapshot("a", 2)["sleepQuality"], view["sleepQuality"]
        )

        # Before the minimum, ``rest`` is refused without waking the actor.
        with self.assertRaises(WorldError) as error:
            world.apply_command("a", {"action": "rest", "resting": True})
        self.assertIn("睡眠至少需要 4.0 游戏小时", str(error.exception))
        self.assertTrue(world.view_snapshot("a", 5, 5)["sleeping"])

        # After 4 game hours ``rest`` wakes first and then runs normally:
        # without a fire it is denied, but the actor is awake.
        start = self.clock.value
        world.tick(start)
        world.tick(start + 4.0 * HOUR)
        self.assertIs(
            world.view_snapshot("a", 5, 5)["sleepCanWake"], True
        )
        denied = world.apply_command("a", {"action": "rest", "resting": True})
        self.assertEqual(
            denied["result"], {"resting": False, "reason": "campfire_required"}
        )
        view = world.view_snapshot("a", 5, 5)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertIsNone(view["sleepQuality"])

        # With a fire: rest then sleep switches cleanly (mutually exclusive).
        self._build_campfire(world)
        rested = world.apply_command("a", {"action": "rest", "resting": True})
        self.assertTrue(rested["result"]["resting"])
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])
        self.assertFalse(world.view_snapshot("a", 5, 5)["sleeping"])
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        view = world.view_snapshot("a", 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertFalse(view["resting"])
        # An early manual wake fails cleanly and leaves the actor asleep.
        with self.assertRaises(WorldError):
            world.apply_command("a", {"action": "sleep", "sleeping": False})
        self.assertTrue(world.view_snapshot("a", 5, 5)["sleeping"])
        # Waking after another 4 game hours does not resume resting.
        world.tick(start + 4.0 * HOUR + 4.0 * HOUR)
        world.apply_command("a", {"action": "sleep", "sleeping": False})
        view = world.view_snapshot("a", 5, 5)
        self.assertFalse(view["sleeping"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertFalse(view["resting"])
        self.assertIsNone(view["sleepQuality"])

        invalid = [
            {"action": "sleep"},
            {"action": "sleep", "sleeping": 1},
            {"action": "sleep", "sleeping": "true"},
            {"action": "sleep", "sleeping": True, "x": 1},
        ]
        for command in invalid:
            with self.subTest(command=command), self.assertRaises(ValueError):
                world.apply_command("a", command)

    def test_sleeping_in_cold_without_fire_cools_and_campfire_warmth_holds(self) -> None:
        world = self._world(
            actors=[
                Actor("a", "human", "A", 0, 0, 0),
                Actor("b", "human", "B", 3, 0, 0),
            ]
        )
        self._plain_ground(world)
        for dx in (-1, 0, 1):
            world.set_tile_code(3 + dx, 0, 0)
        self._build_campfire(world)  # a's fire at (0, -1); b is out of warm range
        world.set_tile_code(0, 0, terrain_code(world, "snow"))
        world.set_tile_code(3, 0, terrain_code(world, "snow"))
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        world.apply_command("b", {"action": "sleep", "sleeping": True})
        world.save()
        start = self.clock.value
        world.tick(start)  # anchor
        world.tick(start + 6.0 * HOUR)  # 360 s = 6 game hours

        view_a = world.view_snapshot("a", 7, 7)
        view_b = world.view_snapshot("b", 7, 7)
        self.assertTrue(view_a["sleeping"])
        self.assertTrue(view_b["sleeping"])
        self.assertAlmostEqual(
            view_a["body"]["needs"]["bodyTemperatureC"], 36.5
        )
        self.assertLess(view_b["body"]["needs"]["bodyTemperatureC"], 35.0)
        self.assertAlmostEqual(
            view_b["body"]["needs"]["bodyTemperatureC"],
            36.5 - 0.30 * 6.0,
            places=1,
        )
        self.assertGreater(view_a["sleepQuality"], view_b["sleepQuality"])
        self.assertLess(view_b["sleepQuality"], 0.5)
        self.assertGreater(view_a["body"]["needs"]["bodyTemperatureC"],
                           view_b["body"]["needs"]["bodyTemperatureC"])

        # Sleeping under snow without fire keeps cooling and hurts health;
        # the campfire keeps a warm and healthy.
        world.tick(start + 7.0 * HOUR)
        view_a = world.view_snapshot("a", 7, 7)
        view_b = world.view_snapshot("b", 7, 7)
        self.assertAlmostEqual(
            view_a["body"]["needs"]["bodyTemperatureC"], 36.5
        )
        self.assertLess(view_b["body"]["needs"]["bodyTemperatureC"], 35.0)
        self.assertLess(
            world.body_status("b")["health"], world.body_status("a")["health"]
        )

        # Campfire expiry clears resting but never sleeping; the sleeper in
        # snow now has the cold quality as well.
        world.apply_command("a", {"action": "sleep", "sleeping": True})
        outcome = world.tick(start + CAMPFIRE_BURN_SECONDS)
        self.assertGreaterEqual(outcome["campfiresExpired"], 1)
        view_a = world.view_snapshot("a", 7, 7)
        self.assertTrue(view_a["sleeping"])
        self.assertLess(view_a["sleepQuality"], 1.0)

    def test_rest_requires_a_lit_campfire_within_chebyshev_two(self) -> None:
        world = self._world(
            actors=[
                Actor("a", "human", "A", 0, 0, 0),
                Actor("b", "human", "B", 2, -1, 0),
                Actor("c", "human", "C", 3, -1, 0),
            ]
        )
        self._plain_ground(world)
        revision = world.revision
        denied = world.apply_command("a", {"action": "rest", "resting": True})
        self.assertEqual(
            denied["result"],
            {"resting": False, "reason": "campfire_required"},
        )
        self.assertEqual(denied["revision"], revision)
        self.assertFalse(world.view_snapshot("a", 5, 5)["resting"])

        campfire = self._build_campfire(world)
        self.assertEqual((campfire["x"], campfire["y"]), (0, -1))

        near = world.apply_command("a", {"action": "rest", "resting": True})
        self.assertEqual(
            near["result"],
            {"resting": True, "campfireId": campfire["id"]},
        )
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])
        self.assertTrue(world.observation_snapshot("a", 2)["resting"])

        # b is at Chebyshev distance 2 (allowed), c at distance 3 (denied).
        distance_two = world.apply_command(
            "b", {"action": "rest", "resting": True}
        )
        self.assertTrue(distance_two["result"]["resting"])
        distance_three = world.apply_command(
            "c", {"action": "rest", "resting": True}
        )
        self.assertEqual(
            distance_three["result"],
            {"resting": False, "reason": "campfire_required"},
        )
        self.assertFalse(world.view_snapshot("c", 5, 5)["resting"])

        # Stopping rest is always accepted, even without a campfire.
        stopped = world.apply_command("c", {"action": "rest", "resting": False})
        self.assertEqual(stopped["result"], {"resting": False})
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])

        invalid = [
            {"action": "rest"},
            {"action": "rest", "resting": 1},
            {"action": "rest", "resting": "true"},
            {"action": "rest", "resting": True, "x": 1},
        ]
        for command in invalid:
            with self.subTest(command=command), self.assertRaises(ValueError):
                world.apply_command("a", command)

    def test_blocked_move_keeps_rest_and_successful_move_use_cancels_it(self) -> None:
        world = self._world()
        self._plain_ground(world)
        campfire = self._build_campfire(world)
        self.assertEqual((campfire["x"], campfire["y"]), (0, -1))
        world.apply_command("a", {"action": "rest", "resting": True})

        blocked = world.apply_command("a", {"action": "move", "dx": 0, "dy": -1})
        self.assertEqual(blocked["result"]["moved"], 0)
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])

        moved = world.apply_command("a", {"action": "move", "dx": 0, "dy": 1})
        self.assertEqual(moved["result"]["moved"], 1)
        self.assertFalse(world.view_snapshot("a", 5, 5)["resting"])

        # The new cell is still within Chebyshev distance 2 of the fire.
        world.apply_command("a", {"action": "rest", "resting": True})
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])
        # Merely receiving an item is not use_item and must not cancel rest.
        world.add_inventory_item("a", FLOWER_ITEM_ID, 1)
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])
        # A failed use_item also leaves rest active.
        failed = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 1}
        )
        self.assertFalse(failed["result"]["used"])
        self.assertTrue(world.view_snapshot("a", 5, 5)["resting"])
        used = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 0}
        )
        self.assertTrue(used["result"]["used"])
        self.assertFalse(world.view_snapshot("a", 5, 5)["resting"])

    def test_tick_rest_improves_energy_and_strain_recovery_and_expiry_clears_it(self) -> None:
        world = self._world(
            actors=[
                Actor("a", "human", "A", 0, 0, 0),
                Actor("b", "human", "B", 0, 1, 0),
            ]
        )
        self._plain_ground(world)
        start = self.clock.value
        campfire = self._build_campfire(world)
        self.assertEqual((campfire["x"], campfire["y"]), (0, -1))
        world.apply_body_effect("a", energy=-60)
        world.apply_body_effect("b", energy=-60)
        # Give both the same hidden damage so strain recovery is comparable.
        world._bodies.require("a").strain = 50.0
        world._bodies.require("b").strain = 50.0
        world.apply_command("a", {"action": "rest", "resting": True})

        world.tick(start)  # anchor only
        energy_a = world._bodies.require("a").energy
        energy_b = world._bodies.require("b").energy
        self.assertEqual(energy_a, energy_b)
        world.tick(start + 120.0)
        resting_body = world._bodies.require("a")
        moving_body = world._bodies.require("b")
        self.assertGreater(resting_body.energy, moving_body.energy)
        self.assertLess(resting_body.strain, moving_body.strain)
        self.assertGreater(energy_a, 0.0)

        # Campfire expiry removes the fire and clears resting state.
        outcome = world.tick(start + CAMPFIRE_BURN_SECONDS)
        self.assertEqual(outcome["campfiresExpired"], 1)
        self.assertEqual(outcome["restingCleared"], 1)
        self.assertEqual(world.campfires, ())
        self.assertFalse(world.view_snapshot("a", 5, 5)["resting"])
        world.save()
        payload = read_save_payload(world.save_path)
        self.assertEqual(payload["campfires"], [])
        self.assertEqual(payload["resting"], [])
        denied = world.apply_command("a", {"action": "rest", "resting": True})
        self.assertEqual(denied["result"]["reason"], "campfire_required")

    def test_campfire_warmth_changes_body_tick_but_no_hidden_health_is_public(self) -> None:
        world = self._world(
            actors=[
                Actor("a", "human", "A", 0, 0, 0),
                Actor("b", "human", "B", 2, -1, 0),
                Actor("c", "human", "C", 3, -1, 0),
            ]
        )
        self._plain_ground(world)
        start = self.clock.value
        self._build_campfire(world)
        # All three stand on snow: a (distance 1) and b (distance 2) are warm,
        # c (distance 3) is not.
        world.set_tile_code(0, 0, terrain_code(world, "snow"))
        world.tick(start)
        world.tick(start + 300.0)
        warm_a = world.body_snapshot("a")["needs"]["bodyTemperatureC"]
        warm_b = world.body_snapshot("b")["needs"]["bodyTemperatureC"]
        cold_c = world.body_snapshot("c")["needs"]["bodyTemperatureC"]
        self.assertAlmostEqual(warm_a, 36.5)
        self.assertAlmostEqual(warm_b, 36.5)
        self.assertLess(cold_c, warm_a)
        view = world.view_snapshot("a", 5, 5)
        self.assertFalse(self._contains_key(view, "health"))
        self.assertFalse(self._contains_key(view["body"], "strain"))
        self.assertEqual(
            set(view["body"]), {"needs", "conditions", "symptoms"}
        )
        self.assertIn("campfires", view)
        self.assertIn("campfires", world.observation_snapshot("a", 2))
        self.assertNotIn("health", world.world_snapshot())

    @staticmethod
    def _contains_key(value: object, key: str) -> bool:
        if isinstance(value, dict):
            return key in value or any(
                RestAndBodyIntegrationTests._contains_key(item, key)
                for item in value.values()
            )
        if isinstance(value, (list, tuple)):
            return any(
                RestAndBodyIntegrationTests._contains_key(item, key)
                for item in value
            )
        return False


class SurvivalSaveSchemaTests(SurvivalHandsTestCase):
    def _full_state_world(self) -> World:
        world = self._world(entities=entities_state(tree_entity()))
        self._plain_ground(world)
        world.apply_command("a", {"action": "interact"})  # twig + cooldown
        world.add_inventory_item("a", TWIG_ITEM_ID, CAMPFIRE_TWIG_COST - 1)
        used = world.apply_command(
            "a", {"action": "use_item", "hand": "right", "slot": 0}
        )
        self.assertTrue(used["result"]["used"], used["result"])
        rested = world.apply_command("a", {"action": "rest", "resting": True})
        self.assertTrue(rested["result"]["resting"], rested["result"])
        return world

    def test_format_8_round_trips_campfires_twig_cooldowns_and_resting(self) -> None:
        world = self._full_state_world()
        payload = read_save_payload(world.save_path)
        self.assertEqual(payload["format"], 8)
        self.assertEqual(len(payload["campfires"]), 1)
        self.assertEqual(payload["resting"], ["a"])
        self.assertEqual(
            payload["twig_cooldowns"],
            {"tree:test": self.clock.value + TWIG_COOLDOWN_SECONDS},
        )
        self.assertEqual(
            set(payload["inventories"]["a"]),
            {"right_hand", "left_hand", "backpack"},
        )

        loaded = World.load(world.save_path, ecology_clock=self.clock)
        self.assertEqual(loaded.twig_cooldowns(), world.twig_cooldowns())
        self.assertEqual(
            [entry.to_payload() for entry in loaded.campfires],
            [entry.to_payload() for entry in world.campfires],
        )
        view = loaded.view_snapshot("a", 5, 5)
        self.assertTrue(view["resting"])
        self.assertEqual(len(view["campfires"]), 1)
        self.assertEqual(loaded.inventory_snapshot("a"), world.inventory_snapshot("a"))
        self.assertEqual(loaded.body_snapshot("a"), world.body_snapshot("a"))

    def test_new_save_keys_are_required_and_strictly_validated(self) -> None:
        world = self._full_state_world()
        original = read_save_payload(world.save_path)

        def rejected(mutate) -> None:
            broken = copy.deepcopy(original)
            mutate(broken)
            write_save_payload(world.save_path, broken)
            with self.assertRaises(SaveError):
                World.load(world.save_path)

        for key in ("campfires", "twig_cooldowns", "resting"):
            rejected(lambda item, key=key: item.pop(key))
        rejected(lambda item: item.update({"campfires": {}}))
        rejected(lambda item: item["campfires"][0].pop("expiresAt"))
        rejected(lambda item: item["campfires"][0].update({"x": True}))
        rejected(lambda item: item["campfires"][0].update({"x": "0"}))
        rejected(lambda item: item["campfires"][0].update({"expiresAt": "soon"}))
        rejected(lambda item: item["campfires"][0].update({"id": ""}))
        rejected(
            lambda item: item["campfires"].append(
                copy.deepcopy(item["campfires"][0])
            )
        )
        twin = copy.deepcopy(original["campfires"][0])
        twin["id"] = "campfire:twin"
        rejected(lambda item: item["campfires"].append(twin))
        rejected(lambda item: item.update({"twig_cooldowns": []}))
        rejected(
            lambda item: item["twig_cooldowns"].update({"tree:test": "soon"})
        )
        rejected(lambda item: item["twig_cooldowns"].update({"": 1.0}))
        rejected(lambda item: item.update({"resting": "a"}))
        rejected(lambda item: item.update({"resting": ["ghost"]}))
        rejected(lambda item: item.update({"resting": ["a", "a"]}))
        rejected(lambda item: item["inventories"]["a"].update({"hotbar": []}))

        # The untouched payload still loads after all of the rejected variants.
        write_save_payload(world.save_path, original)
        loaded = World.load(world.save_path, ecology_clock=self.clock)
        self.assertTrue(loaded.view_snapshot("a", 5, 5)["resting"])


if __name__ == "__main__":
    unittest.main()
