"""Cross-feature tests for entities, inventory collection and regrowth."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from adventure.actors import Actor
from adventure.inventory import FLOWER_ITEM_ID, HOTBAR_SIZE, BACKPACK_SIZE, MAX_STACK_SIZE, RASPBERRY_ITEM_ID
from adventure.world import (
    FLOWER_PICKED_VARIANT,
    FLOWER_TERRAIN_ID,
    FLOWER_VARIANT,
    World,
)


class EntityInventoryIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.actor_id = "actor-1"

    def _bush(self) -> dict:
        return {
            "id": "bush:integration",
            "kind": "raspberry_bush",
            "x": 1,
            "y": 0,
            "variant": 0,
            "mature": True,
            "regrowAt": None,
        }

    def _make_world(self, *, entities: list[dict] | None = None) -> World:
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[Actor(self.actor_id, "human", "Human", 0, 0, 0)],
            entities={
                "populatedChunks": ["0,0"],
                "list": list(entities or []),
            },
            creatures={"populatedChunks": ["0,0"], "list": []},
            raspberry_regrow_seconds=5.0,
            flower_regrowth_seconds=5.0,
        )
        registry = world.generator.registry
        world.set_tile_code(
            0, 0, registry.encode(FLOWER_TERRAIN_ID, FLOWER_PICKED_VARIANT)
        )
        return world

    def test_interact_collects_real_raspberry_and_world_tick_regrows(self) -> None:
        world = self._make_world(entities=[self._bush()])
        response = world.apply_command(self.actor_id, {"action": "interact"})
        collected = response["result"]["collected"]
        self.assertIsNotNone(collected)
        self.assertEqual(collected["item"], RASPBERRY_ITEM_ID)
        self.assertEqual(collected["count"], 1)
        self.assertEqual(collected["source"]["kind"], "entity")
        self.assertEqual(collected["source"]["type"], "raspberry_bush")
        self.assertFalse(collected["source"]["mature"])
        regrows_at = collected["source"]["regrowAt"]
        self.assertEqual(
            response["inventory"]["hotbar"][0],
            {"item": RASPBERRY_ITEM_ID, "count": 1},
        )
        self.assertFalse(world.entity("bush:integration").mature)

        world.tick(regrows_at - 0.001)
        self.assertFalse(world.entity("bush:integration").mature)
        world.tick(regrows_at)
        self.assertTrue(world.entity("bush:integration").mature)

    def test_world_tick_drives_registered_flower_regrowth(self) -> None:
        world = self._make_world()
        registry = world.generator.registry
        world.set_tile_code(
            0, 0, registry.encode(FLOWER_TERRAIN_ID, FLOWER_VARIANT)
        )
        response = world.apply_command(self.actor_id, {"action": "interact"})
        collected = response["result"]["collected"]
        self.assertEqual(collected["item"], FLOWER_ITEM_ID)
        regrows_at = collected["source"]["regrowsAt"]

        world.tick(regrows_at - 0.001)
        self.assertEqual(
            world.tile_code(0, 0),
            registry.encode(FLOWER_TERRAIN_ID, FLOWER_PICKED_VARIANT),
        )
        world.tick(regrows_at)
        self.assertEqual(
            world.tile_code(0, 0),
            registry.encode(FLOWER_TERRAIN_ID, FLOWER_VARIANT),
        )

    def test_full_inventory_does_not_consume_raspberry_bush(self) -> None:
        world = self._make_world(entities=[self._bush()])
        capacity = (HOTBAR_SIZE + BACKPACK_SIZE) * MAX_STACK_SIZE
        added = world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, capacity)
        self.assertEqual(added["leftover"], 0)
        self.assertFalse(world.inventory_can_accept(self.actor_id, RASPBERRY_ITEM_ID))

        # The public hook must guard the bush itself, not only the outer
        # interact command, so direct callers cannot destroy a source for an
        # item that cannot be stored.
        self.assertIsNone(world.harvest_entity_at(self.actor_id, 1, 0))
        self.assertTrue(world.entity("bush:integration").mature)

        blocked = world.apply_command(self.actor_id, {"action": "interact"})
        self.assertIsNone(blocked["result"]["collected"])
        self.assertTrue(world.entity("bush:integration").mature)
        self.assertEqual(
            world.inventory_snapshot(self.actor_id),
            added["inventory"],
        )


if __name__ == "__main__":
    unittest.main()
