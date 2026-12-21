import tempfile
import time
import unittest
from pathlib import Path

from adventure.actors import (
    Actor,
    ActorManager,
    BlockedBy,
    MoveOutcome,
    SpawnOutcome,
)
from adventure.controllers import ControllerError, ControllerManager
from adventure.errors import WorldError
from adventure.managed import ManagedObject
from adventure.terrain import CHUNK_SIZE, Chunk, ChunkManager, is_walkable
from adventure.world import World


class FakeTerrain:
    def __init__(self, blocked=(), generated=()):
        self.blocked = set(blocked)
        self.generated = set(generated)

    def probe_walkable(self, x, y):
        return (x, y) not in self.blocked, (x, y) in self.generated


def make_actor(actor_id, kind="human", name="Actor", x=0, y=0, steps=0):
    return Actor(actor_id, kind, name, x, y, steps)


class ManagedInterfaceTests(unittest.TestCase):
    def test_managed_object_interface_has_a_chunk_and_actor_branch(self):
        self.assertTrue(issubclass(Chunk, ManagedObject))
        self.assertTrue(issubclass(Actor, ManagedObject))

        actor = Actor("actor-1", "human", "Human", 2, 3, 4)
        self.assertEqual(actor.kind, "human")
        self.assertEqual(
            actor.to_dict(),
            {
                "actorId": "actor-1",
                "kind": "human",
                "name": "Human",
                "x": 2,
                "y": 3,
                "steps": 4,
            },
        )
        tiles = tuple(tuple(0 for _ in range(CHUNK_SIZE)) for _ in range(CHUNK_SIZE))
        chunk = Chunk(0, 0, tiles)
        self.assertEqual(chunk.kind, "chunk")
        self.assertEqual(len(chunk.to_dict()["tiles"]), CHUNK_SIZE)

    def test_actor_validation_uses_the_same_rules_for_all_kinds(self):
        with self.assertRaises(ValueError):
            Actor("", "human", "Human", 0, 0)
        with self.assertRaises(ValueError):
            Actor("actor-1", "robot", "Robot", 0, 0)
        with self.assertRaises(ValueError):
            Actor("actor-1", "ai", "", 0, 0)
        with self.assertRaises(ValueError):
            Actor("actor-1", "ai", "DeepSeek", 0, "not an int")
        with self.assertRaises(ValueError):
            Actor("actor-1", "ai", "DeepSeek", 0, 0, -1)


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
        self.assertIn("0,0", manager.save_payload())
        self.assertTrue(is_walkable(manager.tile_code(0, 0)))


class ActorManagerTests(unittest.TestCase):
    def test_actor_manager_moves_any_actor_and_reports_generation(self):
        terrain = FakeTerrain(blocked={(0, 1)}, generated={(0, -1)})
        human = make_actor("human-1", "human", "Human", 0, 0)
        ai = make_actor("ai-1", "ai", "DeepSeek", 1, 0)
        manager = ActorManager([human, ai], terrain=terrain)

        blocked_by_ai = manager.move("human-1", 1, 0)
        self.assertEqual(blocked_by_ai.moved, 0)
        self.assertEqual(blocked_by_ai.blocked, BlockedBy("actor", "ai-1", "DeepSeek"))
        blocked_by_terrain = manager.move("human-1", 0, 1)
        self.assertEqual(blocked_by_terrain.moved, 0)
        self.assertEqual(blocked_by_terrain.blocked, BlockedBy("terrain"))
        moved = manager.move("human-1", 0, -1)
        self.assertEqual(moved, MoveOutcome(actor=moved.actor, moved=1, generated=1))
        self.assertEqual((moved.actor.x, moved.actor.y, moved.actor.steps), (0, -1, 1))

        ai_moved = manager.move("ai-1", 0, 1, steps=2)
        self.assertEqual((ai_moved.actor.x, ai_moved.actor.y), (1, 2))
        self.assertEqual(ai_moved.actor.steps, 2)
        self.assertEqual(manager.require("ai-1").x, 1)

    def test_generic_spawn_collision_and_speech(self):
        terrain = FakeTerrain(blocked={(1, 0)})
        manager = ActorManager([make_actor("human-1")], terrain=terrain)
        outcome = manager.spawn("ai", "DeepSeek")
        self.assertIsInstance(outcome, SpawnOutcome)
        self.assertEqual((outcome.actor.x, outcome.actor.y), (-1, 0))
        self.assertEqual(manager.actor_count, 2)

        blocked = manager.move(outcome.actor.actor_id, 1, 0)
        self.assertEqual(blocked.blocked, BlockedBy("actor", "human-1", "Actor"))
        self.assertEqual(manager.move("human-1", -1, 0).blocked.actor_id, outcome.actor.actor_id)

        manager.set_speech(outcome.actor.actor_id, "hi", duration=0.02)
        self.assertEqual(manager.active_speech(outcome.actor.actor_id), "hi")
        time.sleep(0.03)
        self.assertIsNone(manager.active_speech(outcome.actor.actor_id))
        with self.assertRaises(WorldError):
            manager.set_speech("missing", "hi")
        with self.assertRaises(ValueError):
            manager.spawn("ai", "x", actor_id=outcome.actor.actor_id)

    def test_actor_manager_requires_composed_terrain_and_unique_actors(self):
        with self.assertRaises(TypeError):
            ActorManager([make_actor("human-1")])
        with self.assertRaises(ValueError):
            ActorManager([], terrain=FakeTerrain())
        with self.assertRaises(ValueError):
            ActorManager(
                [make_actor("a"), make_actor("a")],
                terrain=FakeTerrain(),
            )


class ControllerManagerTests(unittest.TestCase):
    def test_claim_reuses_or_creates_actors_and_expires_under_ttl(self):
        with tempfile.TemporaryDirectory() as temp:
            world = World.create("controllers", Path(temp) / "world.json")
            initial = world.actors[0].actor_id
            now = [0.0]
            manager = ControllerManager(
                lambda: world,
                ttl_seconds=10,
                clock=lambda: now[0],
            )

            first = manager.claim("human", reuse=True)
            self.assertFalse(first.created)
            self.assertEqual(first.actor.actor_id, initial)

            second = manager.claim("human", reuse=True, name="Alice")
            self.assertTrue(second.created)
            self.assertEqual(second.actor.name, "Alice")
            self.assertNotEqual(second.actor.actor_id, initial)

            with self.assertRaises(ControllerError) as caught:
                manager.claim("human", actor_id=initial, reuse=False)
            self.assertEqual(caught.exception.code, "ACTOR_CLAIMED")

            ai = manager.claim("ai", name="TestAI")
            self.assertTrue(ai.created)
            self.assertEqual(ai.actor.actor_kind, "ai")

            now[0] = 11.0
            reclaimed = manager.claim("human", reuse=True)
            self.assertFalse(reclaimed.created)
            self.assertTrue(reclaimed.reclaimed)
            self.assertEqual(reclaimed.actor.actor_id, initial)
            self.assertIsNone(manager.resolve(first.controller.token))

            second_controller = reclaimed.controller
            self.assertTrue(manager.release(second_controller.token))
            self.assertIsNone(manager.resolve(second_controller.token))


class WorldCompositionTests(unittest.TestCase):
    def test_world_composes_its_managers_and_commands_any_actor(self):
        with tempfile.TemporaryDirectory() as temp:
            world = World.create("composition", Path(temp) / "world.json")
            self.assertIsInstance(world.chunk_manager, ChunkManager)
            self.assertIsInstance(world.actor_manager, ActorManager)
            self.assertEqual(world.actor_count, 1)
            actor_id = world.actors[0].actor_id
            self.assertEqual(world.require_actor(actor_id).actor_kind, "human")

            world.add_actor("ai", "DeepSeek")
            self.assertEqual(world.actor_count, 2)
            self.assertEqual((world.require_actor(actor_id).x, world.require_actor(actor_id).y), (0, 0))
            blocked = world.apply_command(actor_id, {"action": "move", "dx": 1, "dy": 0})
            self.assertEqual(blocked["result"]["moved"], 0)
            self.assertEqual(blocked["result"]["blockedBy"]["kind"], "actor")
            self.assertEqual(world.require_actor(actor_id).steps, 0)
            moved = world.apply_command(actor_id, {"action": "move", "dx": 0, "dy": 1})
            self.assertEqual(moved["result"]["moved"], 1)
            self.assertEqual(world.require_actor(actor_id).steps, 1)


if __name__ == "__main__":
    unittest.main()
