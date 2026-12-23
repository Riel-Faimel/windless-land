"""Inventory, stacking, harvesting, flower regrowth and save-compatibility tests."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from adventure.tests._save import read_save_payload, write_save_payload
from adventure.api import GameApiServer
from adventure.errors import SaveError, WorldError
from adventure.inventory import (
    BACKPACK_SIZE,
    DEFAULT_MAX_STACK_SIZE,
    FLOWER_ITEM_ID,
    FLOWER_REGROWTH_SECONDS,
    HAND_SIZE,
    ITEM_DEFINITIONS,
    MAX_STACK_SIZE,
    RASPBERRY_ITEM_ID,
    TWIG_ITEM_ID,
    Inventory,
    InventoryStore,
    empty_inventory,
    item_name,
    normalize_inventory,
)
from adventure.tests._wire_http import WireHttpClient
from adventure.terrain import VARIANTS_PER_TERRAIN
from adventure.world import (
    FLOWER_PICKED_VARIANT,
    FLOWER_TERRAIN_ID,
    FLOWER_VARIANT,
    INTERACT_OFFSETS,
    SAVE_FORMAT,
    World,
)


def flower_code():
    return FLOWER_TERRAIN_ID * VARIANTS_PER_TERRAIN + FLOWER_VARIANT


def picked_code():
    return FLOWER_TERRAIN_ID * VARIANTS_PER_TERRAIN + FLOWER_PICKED_VARIANT


def plain_grass_code():
    return FLOWER_TERRAIN_ID * VARIANTS_PER_TERRAIN


class InventoryModelTests(unittest.TestCase):
    def test_item_definitions_and_stack_limits(self) -> None:
        self.assertEqual(
            set(ITEM_DEFINITIONS),
            {FLOWER_ITEM_ID, RASPBERRY_ITEM_ID, TWIG_ITEM_ID},
        )
        self.assertEqual(item_name(FLOWER_ITEM_ID), "花簇")
        self.assertEqual(item_name(RASPBERRY_ITEM_ID), "树莓")
        self.assertEqual(item_name(TWIG_ITEM_ID), "枯枝")
        self.assertEqual(MAX_STACK_SIZE, 99)
        self.assertEqual(DEFAULT_MAX_STACK_SIZE, 99)
        self.assertEqual((HAND_SIZE, BACKPACK_SIZE), (3, 27))
        self.assertEqual(
            set(empty_inventory()), {"right_hand", "left_hand", "backpack"}
        )
        self.assertEqual(len(empty_inventory()["right_hand"]), HAND_SIZE)
        self.assertEqual(len(empty_inventory()["left_hand"]), HAND_SIZE)
        for definition in ITEM_DEFINITIONS.values():
            self.assertEqual(definition.max_stack, 99)

        inventory = Inventory()
        self.assertEqual(inventory.add(FLOWER_ITEM_ID, 150), 0)
        right_hand = inventory.to_dict()["right_hand"]
        self.assertEqual(right_hand[0], {"item": FLOWER_ITEM_ID, "count": 99})
        self.assertEqual(right_hand[1], {"item": FLOWER_ITEM_ID, "count": 51})
        self.assertIsNone(right_hand[2])
        self.assertEqual(inventory.total(FLOWER_ITEM_ID), 150)

        # Adding tops up existing partial stacks before opening a new slot.
        self.assertEqual(inventory.add(FLOWER_ITEM_ID, 15), 0)
        right_hand = inventory.to_dict()["right_hand"]
        self.assertEqual(right_hand[0], {"item": FLOWER_ITEM_ID, "count": 99})
        self.assertEqual(right_hand[1], {"item": FLOWER_ITEM_ID, "count": 66})
        self.assertIsNone(right_hand[2])
        # New stacks fill the right hand, then the left hand, then backpack.
        self.assertEqual(inventory.add(TWIG_ITEM_ID, 7), 0)
        self.assertEqual(
            inventory.to_dict()["right_hand"][2],
            {"item": TWIG_ITEM_ID, "count": 7},
        )
        self.assertEqual(inventory.add(RASPBERRY_ITEM_ID, 4), 0)
        self.assertEqual(
            inventory.to_dict()["left_hand"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 4},
        )

        # 33 slots * 99: everything beyond capacity stays as leftover.
        full = Inventory()
        capacity = (HAND_SIZE * 2 + BACKPACK_SIZE) * 99
        self.assertEqual(full.add(FLOWER_ITEM_ID, capacity + 7), 7)
        self.assertFalse(full.has_space())
        self.assertFalse(full.can_accept(RASPBERRY_ITEM_ID, 1))
        self.assertFalse(full.can_accept(FLOWER_ITEM_ID, 1))
        self.assertTrue(all(
            stack == {"item": FLOWER_ITEM_ID, "count": 99}
            for container in ("right_hand", "left_hand", "backpack")
            for stack in full.to_dict()[container]
        ))
        self.assertEqual(full.add(RASPBERRY_ITEM_ID, 3), 3)

        # RASPBERRY stacks to the same limit.
        berries = Inventory()
        self.assertEqual(berries.add(RASPBERRY_ITEM_ID, 99 * 2 + 1), 0)
        self.assertEqual(berries.total(RASPBERRY_ITEM_ID), 199)
        self.assertEqual(berries.to_dict()["right_hand"][1], {"item": RASPBERRY_ITEM_ID, "count": 99})

    def test_move_merge_swap_and_same_container(self) -> None:
        inventory = Inventory(
            right_hand=[
                {"item": FLOWER_ITEM_ID, "count": 60},
                {"item": FLOWER_ITEM_ID, "count": 70},
                {"item": RASPBERRY_ITEM_ID, "count": 5},
            ],
            left_hand=[None, None, None],
            backpack=[
                {"item": FLOWER_ITEM_ID, "count": 50},
                {"item": RASPBERRY_ITEM_ID, "count": 1},
            ]
            + [None] * 25,
        )

        # Same container merge: fills the target to 99 and keeps the remainder.
        self.assertTrue(inventory.move("right_hand", 0, "right_hand", 1))
        slots = inventory.to_dict()["right_hand"]
        self.assertEqual(slots[0], {"item": FLOWER_ITEM_ID, "count": 31})
        self.assertEqual(slots[1], {"item": FLOWER_ITEM_ID, "count": 99})

        # A full same-item target is a successful no-op.
        self.assertFalse(inventory.move("right_hand", 0, "right_hand", 1))
        self.assertEqual(inventory.stack("right_hand", 0), {"item": FLOWER_ITEM_ID, "count": 31})

        # Moving onto an empty slot transfers the whole stack.
        self.assertTrue(inventory.move("right_hand", 0, "backpack", 2))
        self.assertIsNone(inventory.stack("right_hand", 0))
        self.assertEqual(
            inventory.stack("backpack", 2),
            {"item": FLOWER_ITEM_ID, "count": 31},
        )

        # A different item in the target swaps the stacks (cross-container).
        self.assertTrue(inventory.move("right_hand", 2, "backpack", 0))
        self.assertEqual(
            inventory.stack("right_hand", 2),
            {"item": FLOWER_ITEM_ID, "count": 50},
        )
        self.assertEqual(
            inventory.stack("backpack", 0),
            {"item": RASPBERRY_ITEM_ID, "count": 5},
        )

        # Same slot and empty source behavior.
        self.assertFalse(inventory.move("right_hand", 1, "right_hand", 1))
        with self.assertRaises(ValueError):
            inventory.move("right_hand", 3, "backpack", 3)

        # Partial merge within the backpack inside the same container.
        inventory2 = Inventory(
            backpack=[
                {"item": FLOWER_ITEM_ID, "count": 90},
                {"item": FLOWER_ITEM_ID, "count": 20},
                None,
            ]
            + [None] * 24,
        )
        self.assertTrue(inventory2.move("backpack", 1, "backpack", 0))
        self.assertEqual(
            inventory2.stack("backpack", 0),
            {"item": FLOWER_ITEM_ID, "count": 99},
        )
        self.assertEqual(
            inventory2.stack("backpack", 1),
            {"item": FLOWER_ITEM_ID, "count": 11},
        )

        for bad in (True, 3, 9, -1, 1.0, "1"):
            with self.subTest(index=bad), self.assertRaises(ValueError):
                inventory.move("right_hand", bad, "right_hand", 0)
        for bad in (27, -1, True):
            with self.subTest(index=bad), self.assertRaises(ValueError):
                inventory.move("right_hand", 0, "backpack", bad)
        with self.assertRaises(ValueError):
            inventory.move("pocket", 0, "right_hand", 0)
        with self.assertRaises(ValueError):
            inventory.move("right_hand", 0, "pocket", 0)

    def test_inventory_validation_and_store_payloads(self) -> None:
        self.assertEqual(normalize_inventory(empty_inventory()), empty_inventory())
        self.assertIsNone(normalize_inventory("not-an-inventory"))
        self.assertIsNone(normalize_inventory({
            "right_hand": [], "left_hand": [], "backpack": [],
        }))
        # The old 9-slot hotbar shape is no longer accepted.
        self.assertIsNone(normalize_inventory({
            "hotbar": [None] * 9, "backpack": [None] * 27,
        }))
        self.assertIsNone(normalize_inventory({
            "right_hand": [{"item": "unknown_item", "count": 1}] + [None] * 2,
            "left_hand": [None] * 3,
            "backpack": [None] * 27,
        }))
        self.assertIsNone(normalize_inventory({
            "right_hand": [{"item": FLOWER_ITEM_ID, "count": 100}] + [None] * 2,
            "left_hand": [None] * 3,
            "backpack": [None] * 27,
        }))
        self.assertIsNone(normalize_inventory({
            "right_hand": [{"item": FLOWER_ITEM_ID, "count": 0}] + [None] * 2,
            "left_hand": [None] * 3,
            "backpack": [None] * 27,
        }))

        store = InventoryStore()
        actor_id = "actor-1"
        self.assertEqual(store.snapshot(actor_id), empty_inventory())
        self.assertEqual(store.add_item(actor_id, FLOWER_ITEM_ID, 3), 0)
        self.assertEqual(store.add_item(actor_id, RASPBERRY_ITEM_ID, 2), 0)
        payload = store.to_payload(["actor-1", "actor-2"])
        self.assertEqual(set(payload), {"actor-1", "actor-2"})
        self.assertEqual(payload["actor-1"]["right_hand"][0], {"item": FLOWER_ITEM_ID, "count": 3})
        self.assertEqual(payload["actor-1"]["right_hand"][1], {"item": RASPBERRY_ITEM_ID, "count": 2})
        self.assertEqual(payload["actor-2"], empty_inventory())

        with self.assertRaises(ValueError):
            InventoryStore.from_payload(payload, ["actor-1", "actor-2", "actor-3"])
        with self.assertRaises(ValueError):
            InventoryStore.from_payload(None, ["actor-1"])
        with self.assertRaises(ValueError):
            InventoryStore.from_payload([], ["actor-1"])
        with self.assertRaises(ValueError):
            InventoryStore.from_payload({"actor-1": {"right_hand": []}}, ["actor-1"])
        with self.assertRaises(ValueError):
            InventoryStore.from_payload({"ghost": "bad"}, ["actor-1"])


class InventoryWorldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"
        self.world = World.create("performance", self.save_path)
        self.actor = self.world.actors[0]
        self.actor_id = self.actor.actor_id

    def _place_flower(self, x: int, y: int) -> None:
        self.world.set_tile_code(x, y, flower_code())

    def _place_plain(self, x: int, y: int) -> None:
        self.world.set_tile_code(x, y, picked_code())

    def _clear_neighbourhood(self) -> None:
        for dx, dy in INTERACT_OFFSETS:
            self._place_plain(self.actor.x + dx, self.actor.y + dy)

    def test_harvest_flower_changes_tile_inventory_revision_and_persists(self) -> None:
        x, y = self.actor.x, self.actor.y
        self._place_flower(x, y)
        revision_before = self.world.revision

        response = self.world.apply_command(self.actor_id, {"action": "interact"})
        collected = response["result"]["collected"]
        self.assertEqual(collected["item"], FLOWER_ITEM_ID)
        self.assertEqual(collected["count"], 1)
        self.assertEqual(collected["source"]["kind"], "flower")
        self.assertEqual((collected["source"]["x"], collected["source"]["y"]), (x, y))
        self.assertIn("regrowsAt", collected["source"])
        self.assertGreater(response["revision"], revision_before)
        self.assertEqual(response["inventory"]["right_hand"][0], {"item": FLOWER_ITEM_ID, "count": 1})

        # The tile itself became plain grass, not just the snapshot.
        self.assertEqual(self.world.tile_code(x, y), picked_code())
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), response["inventory"])

        # View and observation both expose the acting actor's inventory and the new tile.
        view = self.world.view_snapshot(self.actor_id, 9, 5)
        self.assertEqual(view["inventory"], response["inventory"])
        view_row = y - view["view"]["y0"]
        view_col = x - view["view"]["x0"]
        self.assertEqual(view["view"]["tiles"][view_row][view_col], picked_code())
        observation = self.world.observation_snapshot(self.actor_id, 2)
        self.assertEqual(observation["inventory"], response["inventory"])
        area_row = y - observation["area"]["y0"]
        area_col = x - observation["area"]["x0"]
        self.assertEqual(observation["area"]["tiles"][area_row][area_col], picked_code())

        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertEqual(
            payload["inventories"][self.actor_id]["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 1},
        )
        self.assertEqual(
            payload["chunks"]["0,0"]["tiles"][y % 16][x % 16],
            picked_code(),
        )
        self.assertIn(f"{x},{y}", payload["flower_regrowth"])

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.tile_code(x, y), picked_code())
        self.assertEqual(loaded.inventory_snapshot(self.actor_id), response["inventory"])
        self.assertEqual(loaded.flower_regrowth_pending(), self.world.flower_regrowth_pending())

    def test_interact_scans_current_cell_then_neighbours_in_fixed_order(self) -> None:
        x, y = self.actor.x, self.actor.y
        self._place_flower(x, y)
        self._place_flower(x + 1, y)
        self._place_flower(x - 1, y)
        self._place_flower(x, y + 1)

        sources = []
        for _ in range(4):
            response = self.world.apply_command(self.actor_id, {"action": "interact"})
            collected = response["result"]["collected"]
            self.assertIsNotNone(collected)
            sources.append((collected["source"]["x"], collected["source"]["y"]))
        self.assertEqual(sources, [(x, y), (x + 1, y), (x - 1, y), (x, y + 1)])
        self.assertEqual(self.world.tile_code(x, y), picked_code())
        self.assertEqual(self.world.tile_code(x + 1, y), picked_code())
        # Four flowers stack into one hotbar stack.
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 4},
        )

        # No target at all: no item, no revision bump, no pending regrowth.
        # Materialize the area first; with the entity layer present, a lazy
        # first scan of unpopulated chunks legitimately adds entities.
        self._clear_neighbourhood()
        self.world.view_snapshot(self.actor_id, 5, 5)
        revision_before = self.world.revision
        empty = self.world.apply_command(self.actor_id, {"action": "interact"})
        self.assertIsNone(empty["result"]["collected"])
        self.assertNotIn("reason", empty["result"])
        self.assertEqual(empty["revision"], revision_before)
        self.assertEqual(self.world.revision, revision_before)
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 4},
        )

        # Reading the inventory is a read-only action.
        read = self.world.apply_command(self.actor_id, {"action": "inventory"})
        self.assertEqual(read["action"], "inventory")
        self.assertEqual(read["inventory"], self.world.inventory_snapshot(self.actor_id))
        self.assertEqual(read["revision"], revision_before)

    def test_inventory_move_command_variants_and_validation(self) -> None:
        # 150 flowers -> hotbar 0 (99) + hotbar 1 (51); 5 raspberries -> hotbar 2.
        self.assertEqual(
            self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 150)["added"],
            150,
        )
        self.world.add_inventory_item(self.actor_id, RASPBERRY_ITEM_ID, 5)

        # Merge into a full same-item stack is a no-op.
        revision_before = self.world.revision
        noop = self.world.apply_command(self.actor_id, {
            "action": "inventory_move",
            "from": "right_hand", "fromIndex": 1,
            "to": "right_hand", "toIndex": 0,
        })
        self.assertFalse(noop["result"]["moved"])
        self.assertEqual(noop["revision"], revision_before)
        self.assertEqual(self.world.revision, revision_before)

        # Swap two different items.
        swapped = self.world.apply_command(self.actor_id, {
            "action": "inventory_move",
            "from": "right_hand", "fromIndex": 2,
            "to": "right_hand", "toIndex": 1,
        })
        self.assertTrue(swapped["result"]["moved"])
        self.assertEqual(swapped["inventory"]["right_hand"][1], {"item": RASPBERRY_ITEM_ID, "count": 5})
        self.assertEqual(swapped["inventory"]["right_hand"][2], {"item": FLOWER_ITEM_ID, "count": 51})
        self.assertGreater(swapped["revision"], revision_before)

        # Move a stack into the empty backpack.
        moved = self.world.apply_command(self.actor_id, {
            "action": "inventory_move",
            "from": "right_hand", "fromIndex": 0,
            "to": "backpack", "toIndex": 0,
        })
        self.assertTrue(moved["result"]["moved"])
        self.assertIsNone(moved["inventory"]["right_hand"][0])
        self.assertEqual(moved["inventory"]["backpack"][0], {"item": FLOWER_ITEM_ID, "count": 99})

        # Adding more flowers tops up the partial hotbar stack (51 -> 81);
        # moving it transfers the whole stack into the empty backpack slot 2.
        added = self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 30)
        self.assertEqual(added["inventory"]["right_hand"][2], {"item": FLOWER_ITEM_ID, "count": 81})
        merged = self.world.apply_command(self.actor_id, {
            "action": "inventory_move",
            "from": "right_hand", "fromIndex": 2,
            "to": "backpack", "toIndex": 1,
        })
        self.assertTrue(merged["result"]["moved"])
        self.assertEqual(merged["inventory"]["backpack"][1], {"item": FLOWER_ITEM_ID, "count": 81})
        self.assertIsNone(merged["inventory"]["right_hand"][2])

        loaded = World.load(self.save_path)
        self.assertEqual(loaded.inventory_snapshot(self.actor_id), merged["inventory"])

        invalid_commands = [
            {"action": "interact", "extra": 1},
            {"action": "inventory", "extra": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 0, "to": "right_hand"},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 0, "to": "right_hand", "toIndex": 1, "x": 1},
            {"action": "inventory_move", "from": "pocket", "fromIndex": 0, "to": "right_hand", "toIndex": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": -1, "to": "right_hand", "toIndex": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 3, "to": "right_hand", "toIndex": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 9, "to": "right_hand", "toIndex": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": True, "to": "right_hand", "toIndex": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 1.0, "to": "right_hand", "toIndex": 1},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 0, "to": "backpack", "toIndex": 27},
            # Valid target, but the source slot is empty.
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 0, "to": "right_hand", "toIndex": 2},
        ]
        for command in invalid_commands:
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.world.apply_command(self.actor_id, command)
        before = self.world.inventory_snapshot(self.actor_id)
        unknown_actor_commands = [
            {"action": "interact"},
            {"action": "inventory"},
            {
                "action": "inventory_move",
                "from": "right_hand", "fromIndex": 0,
                "to": "right_hand", "toIndex": 1,
            },
        ]
        for command in unknown_actor_commands:
            with self.subTest(command=command), self.assertRaises(WorldError):
                self.world.apply_command("missing-actor", command)
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), before)

    def test_flower_regrowth_boundary_and_persistence(self) -> None:
        x, y = self.actor.x, self.actor.y
        self._place_flower(x, y)
        before = time.time()
        harvested = self.world.apply_command(self.actor_id, {"action": "interact"})
        after = time.time()
        self.assertIsNotNone(harvested["result"]["collected"])
        self.assertEqual(self.world.flower_regrowth_seconds, FLOWER_REGROWTH_SECONDS)
        self.assertEqual(FLOWER_REGROWTH_SECONDS, 60.0)
        pending = self.world.flower_regrowth_pending()
        self.assertEqual(set(pending), {(x, y)})
        regrows_at = pending[(x, y)]
        self.assertEqual(
            harvested["result"]["collected"]["source"]["regrowsAt"],
            regrows_at,
        )
        self.assertGreaterEqual(regrows_at, before + FLOWER_REGROWTH_SECONDS)
        self.assertLessEqual(regrows_at, after + FLOWER_REGROWTH_SECONDS + 1e-6)

        # One millisecond before the timer: no regrowth. Exactly at it: regrow.
        revision_before = self.world.revision
        self.assertEqual(self.world.tick_flower_regrowth(regrows_at - 0.001), [])
        self.assertEqual(self.world.tile_code(x, y), picked_code())
        self.assertEqual(self.world.flower_regrowth_pending(), {(x, y): regrows_at})
        self.assertEqual(self.world.revision, revision_before)

        regrown = self.world.tick_flower_regrowth(regrows_at)
        self.assertEqual(regrown, [(x, y)])
        self.assertEqual(self.world.tile_code(x, y), flower_code())
        self.assertEqual(self.world.flower_regrowth_pending(), {})
        self.assertGreater(self.world.revision, revision_before)
        # Ticking again is a no-op and does not bump revision or rewrite the save.
        revision_after = self.world.revision
        self.assertEqual(self.world.tick_flower_regrowth(regrows_at + 1000), [])
        self.assertEqual(self.world.revision, revision_after)

        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["flower_regrowth"], {})
        self.assertEqual(payload["chunks"]["0,0"]["tiles"][y % 16][x % 16], flower_code())
        # The harvested item stays in the inventory after regrowth.
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 1},
        )

        # Picking again schedules a fresh wall-clock timestamp.
        again = self.world.apply_command(self.actor_id, {"action": "interact"})
        self.assertIsNotNone(again["result"]["collected"])
        self.assertGreater(self.world.flower_regrowth_pending()[(x, y)], regrows_at)

        # Persistence: the pending timer and inventory survive a save/load cycle.
        saved_pending = self.world.flower_regrowth_pending()
        saved_inventory = self.world.inventory_snapshot(self.actor_id)
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.tile_code(x, y), picked_code())
        self.assertEqual(loaded.flower_regrowth_pending(), saved_pending)
        self.assertEqual(loaded.inventory_snapshot(self.actor_id), saved_inventory)
        due = saved_pending[(x, y)]
        self.assertEqual(loaded.tick_flower_regrowth(due - 0.01), [])
        self.assertEqual(loaded.tile_code(x, y), picked_code())
        self.assertEqual(loaded.tick_flower_regrowth(due), [(x, y)])
        self.assertEqual(loaded.tile_code(x, y), flower_code())
        self.assertEqual(loaded.flower_regrowth_pending(), {})
        reloaded = World.load(self.save_path)
        self.assertEqual(reloaded.tile_code(x, y), flower_code())
        self.assertEqual(reloaded.flower_regrowth_pending(), {})
        self.assertEqual(reloaded.inventory_snapshot(self.actor_id), saved_inventory)

        # A stale timer for a tile that is no longer picked grass is dropped
        # without rewriting the tile.
        plain_grass = plain_grass_code()
        loaded.set_tile_code(x, y, plain_grass)
        loaded._flower_regrowth[(x, y)] = 1.0  # simulated stale timer
        self.assertEqual(loaded.tick_flower_regrowth(2.0), [])
        self.assertEqual(loaded.flower_regrowth_pending(), {})
        self.assertEqual(loaded.tile_code(x, y), plain_grass)

    def test_inventory_full_skips_harvest_but_keeps_stacks(self) -> None:
        x, y = self.actor.x, self.actor.y
        # Two flowers at the same cell picked over time would need regrowth, so
        # use the own cell and the first neighbour for stacking.
        self._place_flower(x, y)
        self._place_flower(x + 1, y)
        first = self.world.apply_command(self.actor_id, {"action": "interact"})
        second = self.world.apply_command(self.actor_id, {"action": "interact"})
        self.assertEqual(first["result"]["collected"]["source"]["x"], x)
        self.assertEqual(second["result"]["collected"]["source"]["x"], x + 1)
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 2},
        )

        # Fill every remaining stack; only 2 flowers are already stored.
        capacity = (HAND_SIZE * 2 + BACKPACK_SIZE) * 99 - 2
        filled = self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, capacity)
        self.assertEqual(filled["added"], capacity)
        self.assertTrue(all(
            stack is not None and stack["count"] == 99
            for container in ("right_hand", "left_hand", "backpack")
            for stack in filled["inventory"][container]
        ))
        self._place_flower(x, y)
        # Materialize every neighbour chunk first so this check measures only
        # what the blocked interact itself changes.
        self.world.view_snapshot(self.actor_id, 5, 5)
        pending_before = self.world.flower_regrowth_pending()
        revision_before = self.world.revision
        blocked = self.world.apply_command(self.actor_id, {"action": "interact"})
        self.assertIsNone(blocked["result"]["collected"])
        self.assertEqual(blocked["result"]["reason"], "inventory_full")
        self.assertEqual(self.world.tile_code(x, y), flower_code())
        self.assertEqual(self.world.flower_regrowth_pending(), pending_before)
        self.assertEqual(self.world.revision, revision_before)

    def test_entity_hook_collects_raspberry_and_is_cell_scoped(self) -> None:
        x, y = self.actor.x, self.actor.y
        self._place_plain(x, y)
        bushes = {(x, y): 1, (x + 1, y): 1}
        calls: list[tuple[str, int, int]] = []

        def fake_harvest(actor_id: str, cell_x: int, cell_y: int):
            calls.append((actor_id, cell_x, cell_y))
            if bushes.get((cell_x, cell_y), 0) <= 0:
                return None
            if not self.world.inventory_can_accept(actor_id, RASPBERRY_ITEM_ID):
                return None
            bushes[(cell_x, cell_y)] -= 1
            return {
                "item": RASPBERRY_ITEM_ID,
                "count": 1,
                "source": {"kind": "entity", "type": "raspberry_bush"},
            }

        self.world.harvest_entity_at = fake_harvest
        result = self.world.apply_command(self.actor_id, {"action": "interact"})
        collected = result["result"]["collected"]
        self.assertEqual(collected["item"], RASPBERRY_ITEM_ID)
        self.assertEqual(collected["count"], 1)
        self.assertEqual(collected["source"]["kind"], "entity")
        self.assertEqual(collected["source"]["type"], "raspberry_bush")
        self.assertEqual((collected["source"]["x"], collected["source"]["y"]), (x, y))
        self.assertEqual(calls, [(self.actor_id, x, y)])
        self.assertEqual(
            result["inventory"]["right_hand"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 1},
        )
        self.assertEqual(bushes[(x, y)], 0)
        self.assertEqual(self.world.flower_regrowth_pending(), {})

        # Own-cell flower wins over a bush in the next cell (cell order first).
        self._place_flower(x, y)
        calls.clear()
        flower_first = self.world.apply_command(self.actor_id, {"action": "interact"})
        self.assertEqual(flower_first["result"]["collected"]["source"]["kind"], "flower")
        self.assertEqual(calls, [(self.actor_id, x, y)])

        # Next interact reaches the neighbouring bush; the hook is tried before
        # the (plain) terrain of that cell.
        calls.clear()
        berry = self.world.apply_command(self.actor_id, {"action": "interact"})
        self.assertEqual(berry["result"]["collected"]["source"]["kind"], "entity")
        self.assertEqual((berry["result"]["collected"]["source"]["x"], berry["result"]["collected"]["source"]["y"]), (x + 1, y))
        self.assertEqual(calls, [(self.actor_id, x, y), (self.actor_id, x + 1, y)])
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 2},
        )

        # The default branch hook has no entities, so berries are not invented.
        del self.world.harvest_entity_at
        self.assertIsNone(self.world.harvest_entity_at(self.actor_id, x, y))

    def test_save_compatibility_multiple_actors_and_malformed_keys(self) -> None:
        ai = self.world.add_actor("ai", "DeepSeek").actor
        self.assertEqual(self.world.inventory_snapshot(ai.actor_id), empty_inventory())
        self.assertEqual(
            self.world.view_snapshot(ai.actor_id, 9, 5)["inventory"],
            empty_inventory(),
        )
        self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 3)
        self.world.add_inventory_item(ai.actor_id, RASPBERRY_ITEM_ID, 2)
        self.world.save()

        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        for field in (
            "worldId", "worldName", "generator", "seed", "chunkSize",
            "actors", "chunks", "createdAt", "updatedAt",
        ):
            self.assertIn(field, payload)
        self.assertEqual(set(payload["inventories"]), {self.actor_id, ai.actor_id})
        self.assertEqual(len(payload["inventories"][self.actor_id]["right_hand"]), HAND_SIZE)
        self.assertEqual(len(payload["inventories"][ai.actor_id]["backpack"]), BACKPACK_SIZE)
        self.assertEqual(payload["flower_regrowth"], {})

        # Every actor's inventory round-trips independently.
        loaded = World.load(self.save_path)
        self.assertEqual(
            loaded.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 3},
        )
        self.assertEqual(
            loaded.inventory_snapshot(ai.actor_id)["right_hand"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 2},
        )
        self.assertEqual(loaded.view_snapshot(self.actor_id, 9, 5)["inventory"],
                         loaded.inventory_snapshot(self.actor_id))
        self.assertEqual(loaded.view_snapshot(ai.actor_id, 9, 5)["inventory"],
                         loaded.inventory_snapshot(ai.actor_id))
        missing = loaded.observation_snapshot("missing-actor", 2)
        self.assertIsNone(missing["self"])
        self.assertIsNone(missing["inventory"])

        # Required keys are no longer optional.
        legacy = json.loads(json.dumps(payload))
        legacy.pop("inventories")
        legacy.pop("flower_regrowth")
        write_save_payload(self.save_path, legacy)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        # Malformed optional keys are rejected instead of silently dropping data.
        bad_cases = []
        bad_inventory = json.loads(json.dumps(payload))
        bad_inventory["inventories"][self.actor_id]["right_hand"] = []
        bad_cases.append(bad_inventory)
        bad_item = json.loads(json.dumps(payload))
        bad_item["inventories"][self.actor_id]["right_hand"][0] = {"item": "mystery", "count": 1}
        bad_cases.append(bad_item)
        bad_overfull = json.loads(json.dumps(payload))
        bad_overfull["inventories"][self.actor_id]["right_hand"][0] = {"item": FLOWER_ITEM_ID, "count": 100}
        bad_cases.append(bad_overfull)
        bad_regrowth_type = json.loads(json.dumps(payload))
        bad_regrowth_type["flower_regrowth"] = []
        bad_cases.append(bad_regrowth_type)
        bad_regrowth_key = json.loads(json.dumps(payload))
        bad_regrowth_key["flower_regrowth"] = {"not-a-cell": 1.0}
        bad_cases.append(bad_regrowth_key)
        bad_regrowth_time = json.loads(json.dumps(payload))
        bad_regrowth_time["flower_regrowth"] = {"0,0": "soon"}
        bad_cases.append(bad_regrowth_time)
        for bad in bad_cases:
            with self.subTest(bad=bad.get("flower_regrowth", "inventories")):
                write_save_payload(self.save_path, bad)
                with self.assertRaises(SaveError):
                    World.load(self.save_path)


class InventoryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create("performance", self.save_path)
        self.actor = self.world.actors[0]
        self.actor_id = self.actor.actor_id
        self.world.set_tile_code(self.actor.x, self.actor.y, flower_code())
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"
        self.http = WireHttpClient(self.base)
        status, claim = self.request("POST", "/api/controllers", {"kind": "human", "reuse": True})
        self.assertEqual(status, 200)
        self.controller_token = claim["token"]
        self.other = self.world.add_actor("ai", "Other").actor
        # Clear the new actor's neighbourhood of natural flowers only if needed
        # for the forbidden-command check; no interaction from that actor is sent.

    def request(self, method: str, path: str, body=None, token=None):
        request_token = self.server.token if token is None else token
        return self.http.request(method, path, body, token=request_token)

    def _command(self, action_body, token, actor_id=None):
        actor_id = actor_id or self.actor_id
        return self.request(
            "POST",
            f"/api/actors/{actor_id}/commands",
            action_body,
            token=token,
        )

    def test_api_inventory_commands_and_permissions(self) -> None:
        token = self.controller_token

        status, read = self._command({"action": "inventory"}, token)
        self.assertEqual(status, 200)
        self.assertEqual(read["inventory"], empty_inventory())
        self.assertEqual(read["action"], "inventory")

        status, harvested = self._command({"action": "interact"}, token)
        self.assertEqual(status, 200)
        self.assertEqual(harvested["result"]["collected"]["item"], FLOWER_ITEM_ID)
        self.assertEqual(
            harvested["inventory"]["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 1},
        )

        status, view = self.request(
            "GET",
            f"/api/world/view?center={self.actor_id}&width=9&height=5",
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(view["state"]["inventory"], harvested["inventory"])

        status, observation = self.request(
            "GET",
            f"/api/world/observe?center={self.actor_id}&radius=2",
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(observation["observation"]["inventory"], harvested["inventory"])

        status, moved = self._command({
            "action": "inventory_move",
            "from": "right_hand", "fromIndex": 0,
            "to": "backpack", "toIndex": 0,
        }, token)
        self.assertEqual(status, 200)
        self.assertTrue(moved["result"]["moved"])
        self.assertIsNone(moved["inventory"]["right_hand"][0])
        self.assertEqual(
            moved["inventory"]["backpack"][0],
            {"item": FLOWER_ITEM_ID, "count": 1},
        )

        # A controller may not command another actor, including inventory actions.
        for command in (
            {"action": "interact"},
            {"action": "inventory"},
            {"action": "inventory_move", "from": "right_hand", "fromIndex": 0, "to": "backpack", "toIndex": 0},
        ):
            with self.subTest(command=command):
                status, error = self._command(command, token, actor_id=self.other.actor_id)
                self.assertEqual(status, 403)
                self.assertEqual(error["error"]["code"], "FORBIDDEN")

        # Unknown actions and malformed inventory commands are client errors.
        status, error = self._command({"action": "inventory_move", "from": "right_hand", "fromIndex": 0, "to": "backpack"}, token)
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "INVALID_REQUEST")
        status, error = self._command({"action": "interact", "extra": True}, token)
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "INVALID_REQUEST")

        # Host token still cannot command actors.
        status, error = self._command({"action": "inventory"}, self.server.token)
        self.assertEqual(status, 403)
        self.assertEqual(error["error"]["code"], "FORBIDDEN")
        # Missing token is unauthorized.
        status, error = self.request(
            "POST",
            f"/api/actors/{self.actor_id}/commands",
            {"action": "inventory"},
            token="",
        )
        self.assertEqual(status, 401)
        self.assertEqual(error["error"]["code"], "UNAUTHORIZED")


if __name__ == "__main__":
    unittest.main()
