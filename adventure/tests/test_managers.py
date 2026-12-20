import tempfile
import time
import unittest
from pathlib import Path

from adventure.actors import (
    Actor,
    ActorManager,
    Companion,
    Human,
    JoinOutcome,
    MoveOutcome,
)
from adventure.errors import WorldError
from adventure.managed import ManagedObject
from adventure.terrain import (
    CHUNK_SIZE,
    Chunk,
    ChunkManager,
    is_walkable,
)
from adventure.world import World


class FakeTerrain:
    def __init__(self, blocked=(), generated=()):
        self.blocked = set(blocked)
        self.generated = set(generated)

    def probe_walkable(self, x, y):
        return (x, y) not in self.blocked, (x, y) in self.generated


class ManagedInterfaceTests(unittest.TestCase):
    def test_managed_object_interface_has_a_chunk_and_actor_branch(self):
        self.assertTrue(issubclass(Chunk, ManagedObject))
        self.assertTrue(issubclass(Actor, ManagedObject))
        self.assertTrue(issubclass(Human, Actor))
        self.assertTrue(issubclass(Companion, Actor))

        human = Human("Human", 2, 3, 4)
        companion = Companion("DeepSeek", 5, 6, 7)
        self.assertEqual(human.kind, "human")
        self.assertEqual(companion.kind, "companion")
        self.assertEqual(human.to_dict(), {"x": 2, "y": 3, "steps": 4})
        self.assertEqual(
            companion.to_dict(),
            {"name": "DeepSeek", "x": 5, "y": 6, "steps": 7},
        )

        tiles = tuple(tuple(0 for _ in range(CHUNK_SIZE)) for _ in range(CHUNK_SIZE))
        chunk = Chunk(0, 0, tiles)
        self.assertEqual(chunk.kind, "chunk")
        self.assertEqual(len(chunk.to_dict()["tiles"]), CHUNK_SIZE)

    def test_actor_validation_uses_the_same_base_rules(self):
        with self.assertRaises(ValueError):
            Human("Human", 0, 0, -1)
        with self.assertRaises(ValueError):
            Companion("", 0, 0)
        with self.assertRaises(ValueError):
            Companion("DeepSeek", 0, "not an int")


class ChunkManagerTests(unittest.TestCase):
    def test_chunk_manager_generates_lazily_and_reports_creation(self):
        manager = ChunkManager("manager-seed")
        self.assertEqual(manager.count, 0)
        walkable, generated = manager.probe_walkable(0, 0)
        self.assertTrue(walkable)
        self.assertTrue(generated)
        self.assertEqual(manager.count, 1)
        _, generated_again = manager.probe_walkable(0, 0)
        self.assertFalse(generated_again)
        self.assertEqual(manager.count, 1)

        created = manager.ensure_rect(0, 0, 31, 17)
        self.assertEqual(created, 3)
        self.assertEqual(manager.count, 4)
        payload = manager.save_payload()
        self.assertIn("0,0", payload)
        self.assertTrue(is_walkable(manager.tile_code(0, 0)))


class ActorManagerTests(unittest.TestCase):
    def test_actor_manager_moves_actors_and_reports_generation(self):
        terrain = FakeTerrain(blocked={(0, 1)}, generated={(0, -1)})
        manager = ActorManager(
            Human("Human", 0, 0),
            Companion("DeepSeek", 1, 0),
            terrain=terrain,
        )

        blocked_by_companion = manager.move_human(1, 0)
        self.assertEqual(blocked_by_companion, MoveOutcome(moved=0, blocked="companion"))
        blocked_by_terrain = manager.move_human(0, 1)
        self.assertEqual(
            blocked_by_terrain,
            MoveOutcome(moved=0, blocked="terrain", generated=0),
        )
        moved = manager.move_human(0, -1)
        self.assertEqual(moved, MoveOutcome(moved=1, generated=1))
        self.assertEqual((manager.human.x, manager.human.y, manager.human.steps), (0, -1, 1))

        manager.move_companion(0, 1, steps=2)
        self.assertEqual((manager.companion.x, manager.companion.y), (1, 2))
        self.assertEqual(manager.companion.steps, 2)

    def test_companion_join_rename_collision_and_speech(self):
        terrain = FakeTerrain(blocked={(1, 0)})
        manager = ActorManager(Human("Human", 0, 0), terrain=terrain)
        joined = manager.join_companion("DeepSeek")
        self.assertIsInstance(joined, JoinOutcome)
        self.assertTrue(joined.created)
        self.assertEqual((joined.companion.x, joined.companion.y), (-1, 0))

        same = manager.join_companion()
        self.assertFalse(same.created)
        self.assertFalse(same.renamed)
        self.assertEqual(same.companion.name, "DeepSeek")

        renamed = manager.join_companion("同伴")
        self.assertTrue(renamed.renamed)
        self.assertEqual(manager.companion.name, "同伴")

        blocked = manager.move_companion(1, 0)
        self.assertEqual(blocked, MoveOutcome(moved=0, blocked="human"))
        self.assertEqual(manager.move_human(-1, 0), MoveOutcome(moved=0, blocked="companion"))

        manager.set_companion_speech("你好", duration=0.02)
        self.assertEqual(manager.active_companion_speech(), "你好")
        time.sleep(0.04)
        self.assertIsNone(manager.active_companion_speech())

        with self.assertRaises(WorldError):
            ActorManager(Human("Human", 0, 0), terrain=terrain).set_companion_speech("hi")

    def test_actor_manager_requires_composed_terrain(self):
        with self.assertRaises(TypeError):
            ActorManager(Human("Human", 0, 0))
        with self.assertRaises(TypeError):
            ActorManager(Human("Human", 0, 0), Companion("DeepSeek", 1, 0), terrain=None)
        with self.assertRaises(TypeError):
            ActorManager(Companion("DeepSeek", 1, 0), terrain=FakeTerrain())


class WorldCompositionTests(unittest.TestCase):
    def test_world_composes_its_managers(self):
        with tempfile.TemporaryDirectory() as temp:
            world = World.create("composition", Path(temp) / "world.json")
            self.assertIsInstance(world.chunk_manager, ChunkManager)
            self.assertIsInstance(world.actor_manager, ActorManager)
            self.assertEqual(world.actor_manager.human.to_dict(), {"x": 0, "y": 0, "steps": 0})
            self.assertEqual(world.seed, world.chunk_manager.seed)
            self.assertTrue(world.move_player(1, 0))
            self.assertEqual(world.chunk_manager.count, 1)
            self.assertEqual(world.actor_manager.human.steps, 1)


if __name__ == "__main__":
    unittest.main()
