"""Tests for world entities, wandering creatures and the shared tick loop."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adventure.tests._save import read_save_payload, write_save_payload
from adventure.actors import Actor
from adventure.api import GameApiServer
from adventure.client import RemoteWorld, RemoteWorldError
from adventure.errors import SaveError, WorldError
from adventure.simulation import WorldSimulation
from adventure.terrain import CHUNK_SIZE
from adventure.tests._wire_http import WireHttpClient
from adventure.world import SAVE_FORMAT, World

REPO_ROOT = Path(__file__).resolve().parents[2]


def _custom_world(
    path: Path,
    *,
    seed: str = "performance",
    actors: list[Actor] | None = None,
    entities: dict | None = None,
    ecology: dict | None = None,
    regrow_seconds: float | None = None,
    **kwargs,
) -> World:
    return World(
        seed=seed,
        save_path=path,
        actors=actors if actors is not None else [Actor("actor-1", "human", "Human", 0, 0, 0)],
        entities=entities,
        ecology=ecology,
        raspberry_regrow_seconds=regrow_seconds,
        **kwargs,
    )


def _natural_world(seed: str, path: Path, **kwargs) -> World:
    """A world with a fixed actor cell, avoiding an expensive spawn search."""
    return World(
        seed=seed,
        save_path=path,
        actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
        **kwargs,
    )

#: Mild grassland seed (origin is not in the snow/polar belt) so natural
#: climate-aware trees are present near the test actor.
WARM_SEED = "forest-warm-197"


def _local_state(
    x: int = 0,
    y: int = 0,
    *,
    agents: tuple[dict, ...] = (),
    populations: dict | None = None,
    forage: dict | None = None,
    updated_at: float = 0.0,
) -> dict:
    payload = {
        "x": x,
        "y": y,
        "updatedAt": updated_at,
        "forage": dict(forage or {}),
        "populations": dict(populations or {}),
        "agents": [dict(agent) for agent in agents],
        "migrationCooldown": {},
        "homeLocal": {},
        "foodWeb": {"version": 1, "species": [], "links": [], "guilds": {}},
    }
    return payload


def _macro_state(
    x: int = 0,
    y: int = 0,
    *,
    populations: dict | None = None,
    forage: dict | None = None,
    home_local: dict | None = None,
    updated_at: float = 0.0,
) -> dict:
    payload = {
        "x": x,
        "y": y,
        "updatedAt": updated_at,
        "forage": dict(forage or {}),
        "populations": dict(populations or {}),
        "migrationCooldown": {},
        "homeLocal": dict(home_local or {}),
        "foodWeb": {"version": 1, "species": [], "links": [], "guilds": {}},
    }
    return payload


def _ecology_state(
    *,
    local: tuple[dict, ...] = (),
    macro: tuple[dict, ...] = (),
    active: bool = True,
) -> dict:
    local_entries = list(local)
    records = [
        {"x": entry["x"], "y": entry["y"], "lastAt": 1000.0, "sequence": index + 1}
        for index, entry in enumerate(local_entries if active else ())
    ]
    return {
        "version": 5,
        "local": local_entries,
        "macro": list(macro),
        "interest": {
            "ttlSeconds": 1e12,
            "maxActiveLocalRegions": 16,
            "sequence": len(records),
            "evictions": 0,
            "records": records,
        },
    }


def _state(items: list[dict], chunks: tuple[str, ...] = ("0,0",)) -> dict:
    return {"populatedChunks": list(chunks), "list": list(items)}


def _tree(x: int, y: int, entity_id: str = "tree:test", variant: int = 0) -> dict:
    return {"id": entity_id, "kind": "tree", "x": x, "y": y, "variant": variant}


def _bush(
    x: int,
    y: int,
    entity_id: str = "bush:test",
    *,
    mature: bool = True,
    regrow_at: float | None = None,
    variant: int = 0,
) -> dict:
    return {
        "id": entity_id,
        "kind": "raspberry_bush",
        "x": x,
        "y": y,
        "variant": variant,
        "mature": mature,
        "regrowAt": regrow_at,
    }


def _creature(
    kind: str,
    x: int,
    y: int,
    creature_id: str | None = None,
    *,
    facing: str = "east",
    next_move_at: float = 0.0,
    sequence: int = 0,
    variant: int = 0,
) -> dict:
    payload = {
        "id": creature_id or f"{kind}:test",
        "kind": kind,
        "x": x,
        "y": y,
        "variant": variant,
        "facing": facing,
        "nextMoveAt": next_move_at,
        "sequence": sequence,
        "species": kind,
        "energy": 20.0 if kind == "fox" else 10.0,
        "age": 2.0,
        "genes": (
            {"activity": 0.5, "hunting": 0.5}
            if kind == "fox"
            else {"activity": 0.5, "foraging": 0.5}
        ),
        "nextReproduceAt": 0.0,
        "nextFeedAt": 0.0,
        "lastUpdateAt": 0.0,
    }
    if kind == "bird":
        payload.update(
            {
                "flockId": "bird:test",
                "homeX": x,
                "homeY": y,
                "perchX": x,
                "perchY": y,
                "state": "perched",
                "stateUntil": 0.0,
            }
        )
    return payload


def _entity_payloads(world: World) -> list[dict]:
    return [entity.to_dict() for entity in world.entities]


def _creature_payloads(world: World) -> list[dict]:
    return [creature.to_dict() for creature in world.creatures]


class _TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"


class EntityGenerationTests(_TempDirTestCase):
    def test_same_seed_generates_the_same_entities_and_creatures(self) -> None:
        # P8 persists interest lastAt; use one fixed clock on both worlds.
        first = _natural_world(
            WARM_SEED, Path(self.temp.name) / "first.json",
            ecology_clock=lambda: 1000.0,
        )
        second = _natural_world(
            WARM_SEED, Path(self.temp.name) / "second.json",
            ecology_clock=lambda: 1000.0,
        )
        first_view = first.view_snapshot(first.actors[0].actor_id, 31, 17)
        second_view = second.view_snapshot(second.actors[0].actor_id, 31, 17)
        self.assertEqual(first_view["entities"], second_view["entities"])
        self.assertEqual(
            _creature_payloads(first), _creature_payloads(second)
        )
        self.assertEqual(
            first.ecology.to_payload(), second.ecology.to_payload()
        )

        entity_kinds = {entity["kind"] for entity in first_view["entities"]}
        self.assertEqual(
            entity_kinds, {"tree", "raspberry_bush", "rock", "stump"}
        )
        creatures = _creature_payloads(first)
        self.assertTrue(creatures)
        creature_kinds = {creature["kind"] for creature in creatures}
        self.assertIn("rabbit", creature_kinds)
        self.assertIn("bird", creature_kinds)
        entity_ids = [entity["id"] for entity in first_view["entities"]]
        creature_ids = [creature["id"] for creature in creatures]
        self.assertEqual(len(entity_ids), len(set(entity_ids)))
        self.assertEqual(len(creature_ids), len(set(creature_ids)))

        other = _natural_world(
            "other-warm-entities", Path(self.temp.name) / "other.json"
        )
        other_view = other.view_snapshot(other.actors[0].actor_id, 31, 17)
        self.assertNotEqual(first_view["entities"], other_view["entities"])
        self.assertNotEqual(
            first.ecology.to_payload(), other.ecology.to_payload()
        )

    def test_new_world_populates_spawn_entities_but_not_per_chunk_creatures(self) -> None:
        world = World.create(WARM_SEED, self.save_path)
        actor = world.actors[0]
        self.assertTrue(world.entities)
        self.assertEqual(world.creatures, ())
        spawn_chunk = (actor.x // CHUNK_SIZE, actor.y // CHUNK_SIZE)
        self.assertEqual(world.entity_manager.populated_chunks, (spawn_chunk,))
        for entity in world.entities:
            self.assertNotEqual((entity.x, entity.y), (actor.x, actor.y))
            self.assertEqual(
                (entity.x // CHUNK_SIZE, entity.y // CHUNK_SIZE),
                spawn_chunk,
            )

    def test_entities_avoid_actors_and_sit_on_matching_terrain(self) -> None:
        world = _natural_world(WARM_SEED, self.save_path)
        state = world.view_snapshot(world.actors[0].actor_id, 31, 17)
        occupied = {(actor.x, actor.y) for actor in world.actors}
        registry = world.chunk_manager.registry
        for entity in state["entities"]:
            cell = (entity["x"], entity["y"])
            self.assertNotIn(cell, occupied)
            module, _variant = registry.decode(world.chunk_manager.tile_code(*cell))
            spec = world.entity_registry.get_spec(entity["kind"])
            self.assertIn(module.spec.key, spec.terrains)
        for creature in world.creatures:
            self.assertNotIn((creature.x, creature.y), occupied)


class EntityBlockingTests(_TempDirTestCase):
    def test_tree_blocks_actor_movement(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_tree(1, 0, "tree:block")]),
        )
        result = world.apply_command(
            "actor-1", {"action": "move", "dx": 1, "dy": 0}
        )
        self.assertEqual(result["result"]["moved"], 0)
        self.assertEqual(result["result"]["blockedBy"]["kind"], "terrain")
        self.assertEqual((world.require_actor("actor-1").x, world.require_actor("actor-1").y), (0, 0))
        self.assertEqual(world.blocking_entity_at(1, 0).entity_id, "tree:block")
        self.assertIsNone(world.blocking_entity_at(0, 0))
        self.assertEqual(
            [entity.entity_id for entity in world.entities_at(1, 0)],
            ["tree:block"],
        )

    def test_raspberry_bush_is_walkable(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_bush(1, 0, "bush:walkable")]),
        )
        result = world.apply_command(
            "actor-1", {"action": "move", "dx": 1, "dy": 0}
        )
        self.assertEqual(result["result"]["moved"], 1)
        self.assertIsNone(result["result"]["blockedBy"])
        actor = world.require_actor("actor-1")
        self.assertEqual((actor.x, actor.y), (1, 0))
        self.assertIsNone(world.blocking_entity_at(1, 0))
        self.assertEqual(world.entities_at(1, 0)[0].entity_id, "bush:walkable")

    def test_creature_does_not_block_actor(self) -> None:
        world = _custom_world(
            self.save_path,
            ecology=_ecology_state(
                local=(
                    _local_state(
                        agents=(_creature("rabbit", 1, 0, "rabbit:underfoot"),)
                    ),
                )
            ),
        )
        result = world.apply_command(
            "actor-1", {"action": "move", "dx": 1, "dy": 0}
        )
        self.assertEqual(result["result"]["moved"], 1)
        self.assertIsNone(result["result"]["blockedBy"])
        actor = world.require_actor("actor-1")
        self.assertEqual((actor.x, actor.y), (1, 0))
        self.assertEqual(
            world.creatures_at(1, 0)[0].creature_id, "rabbit:underfoot"
        )

    def test_new_actor_spawn_skips_tree_cells(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_tree(1, 0, "tree:spawn")]),
        )
        spawned = world.add_actor("ai", "AI").actor
        tree = world.entity("tree:spawn")
        self.assertNotEqual((spawned.x, spawned.y), (tree.x, tree.y))
        self.assertNotEqual((spawned.x, spawned.y), (0, 0))

    def test_tree_is_not_harvestable(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_tree(1, 0, "tree:not-food")]),
        )
        self.assertIsNone(world.harvest_for_actor("actor-1", now=100.0))
        self.assertIsNotNone(world.entity("tree:not-food"))


class HarvestTests(_TempDirTestCase):
    def test_harvest_and_regrow_boundary(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state(
                [
                    _bush(0, 1, "bush:south"),
                    _bush(1, 0, "bush:east", mature=False, regrow_at=1000.0),
                ]
            ),
        )
        revision = world.revision
        result = world.harvest_for_actor("actor-1", now=100.0)
        self.assertIsNotNone(result)
        self.assertEqual(result["item"], "raspberry")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["source"]["id"], "bush:south")
        self.assertEqual(result["source"]["kind"], "raspberry_bush")
        self.assertFalse(result["source"]["mature"])
        self.assertEqual(result["source"]["regrowAt"], 160.0)
        self.assertGreater(world.revision, revision)
        self.assertFalse(world.entity("bush:south").mature)
        self.assertEqual(world.entity("bush:south").regrow_at, 160.0)

        self.assertIsNone(world.harvest_for_actor("actor-1", now=100.5))

        before = world.tick(159.999)
        self.assertEqual(before["bushesRegrown"], 0)
        self.assertFalse(world.entity("bush:south").mature)
        self.assertIsNone(world.harvest_for_actor("actor-1", now=159.999))

        boundary = world.tick(160.0)
        self.assertEqual(boundary["bushesRegrown"], 1)
        regrown = world.entity("bush:south")
        self.assertTrue(regrown.mature)
        self.assertIsNone(regrown.regrow_at)
        self.assertTrue(world.harvest_for_actor("actor-1", now=160.0) is not None)
        self.assertEqual(world.entity("bush:south").regrow_at, 220.0)

    def test_harvest_prefers_current_cell_then_neighbors(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state(
                [
                    _bush(0, 0, "bush:current"),
                    _bush(0, 1, "bush:south"),
                    _bush(1, 1, "bush:diagonal"),
                ]
            ),
        )
        first = world.harvest_for_actor("actor-1", now=100.0)
        second = world.harvest_for_actor("actor-1", now=101.0)
        third = world.harvest_for_actor("actor-1", now=102.0)
        fourth = world.harvest_for_actor("actor-1", now=103.0)
        self.assertEqual(first["source"]["id"], "bush:current")
        self.assertEqual(second["source"]["id"], "bush:south")
        self.assertEqual(third["source"]["id"], "bush:diagonal")
        self.assertIsNone(fourth)

    def test_harvest_entity_at_targets_one_cell(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state(
                [
                    _tree(1, 0, "tree:target"),
                    _bush(0, 1, "bush:target"),
                ]
            ),
        )
        self.assertIsNone(
            world.harvest_entity_at("actor-1", 1, 0, now=100.0)
        )
        result = world.harvest_entity_at("actor-1", 0, 1, now=100.0)
        self.assertIsNotNone(result)
        self.assertEqual(result["item"], "raspberry")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["source"]["id"], "bush:target")
        self.assertFalse(result["source"]["mature"])
        self.assertEqual(result["source"]["regrowAt"], 160.0)
        self.assertIsNone(
            world.harvest_entity_at("actor-1", 0, 1, now=100.5)
        )
        with self.assertRaises(WorldError):
            world.harvest_entity_at("missing", 0, 1, now=100.5)

    def test_regrow_seconds_are_configurable(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_bush(0, 1, "bush:config")]),
            regrow_seconds=5.0,
        )
        result = world.harvest_for_actor("actor-1", now=10.0)
        self.assertEqual(result["source"]["regrowAt"], 15.0)
        self.assertEqual(world.tick(14.999)["bushesRegrown"], 0)
        self.assertEqual(world.tick(15.0)["bushesRegrown"], 1)

        world.raspberry_regrow_seconds = 2.5
        result = world.harvest_for_actor("actor-1", now=20.0)
        self.assertEqual(result["source"]["regrowAt"], 22.5)
        with self.assertRaises(ValueError):
            world.raspberry_regrow_seconds = 0

    def test_harvest_unknown_actor_is_rejected(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_bush(0, 1, "bush:unused")]),
        )
        with self.assertRaises(WorldError):
            world.harvest_for_actor("missing", now=100.0)

    def test_harvest_and_regrowth_survive_save_load(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_bush(0, 1, "bush:persisted")]),
        )
        world.save()
        world.harvest_for_actor("actor-1", now=100.0)
        payload = read_save_payload(self.save_path)
        saved_bush = next(
            item for item in payload["entities"]["list"]
            if item["id"] == "bush:persisted"
        )
        self.assertFalse(saved_bush["mature"])
        self.assertEqual(saved_bush["regrowAt"], 160.0)

        loaded = World.load(self.save_path)
        bush = loaded.entity("bush:persisted")
        self.assertFalse(bush.mature)
        self.assertEqual(bush.regrow_at, 160.0)
        self.assertIsNone(loaded.harvest_for_actor("actor-1", now=159.0))
        loaded.tick(160.0)
        self.assertTrue(loaded.entity("bush:persisted").mature)


class SnapshotTests(_TempDirTestCase):
    def _world(self) -> World:
        return _custom_world(
            self.save_path,
            actors=[Actor("actor-1", "human", "Human", 8, 8, 0)],
            entities=_state(
                [
                    _tree(9, 9, "tree:inside"),
                    _tree(1, 1, "tree:outside-same-chunk"),
                    _bush(7, 8, "bush:inside", mature=False, regrow_at=500.0),
                    _tree(10, 9, "tree:inside-2"),
                ]
            ),
            ecology=_ecology_state(
                local=(
                    _local_state(
                        agents=(
                            _creature("rabbit", 8, 9, "rabbit:inside"),
                            _creature("fox", 14, 2, "fox:outside"),
                        )
                    ),
                )
            ),
        )

    def test_view_snapshot_contains_only_visible_entities_and_creatures(self) -> None:
        world = self._world()
        state = world.view_snapshot("actor-1", 5, 5)
        entity_ids = {entity["id"] for entity in state["entities"]}
        creature_ids = {creature["id"] for creature in state["creatures"]}
        self.assertEqual(entity_ids, {"tree:inside", "bush:inside", "tree:inside-2"})
        self.assertEqual(creature_ids, {"rabbit:inside"})
        self.assertNotIn("tree:outside-same-chunk", entity_ids)
        self.assertNotIn("fox:outside", creature_ids)

        tree = next(e for e in state["entities"] if e["id"] == "tree:inside")
        self.assertEqual(set(tree), {"id", "kind", "x", "y", "variant"})
        bush = next(e for e in state["entities"] if e["id"] == "bush:inside")
        self.assertEqual(
            set(bush),
            {"id", "kind", "x", "y", "variant", "mature", "regrowAt"},
        )
        self.assertFalse(bush["mature"])
        self.assertEqual(bush["regrowAt"], 500.0)
        rabbit = state["creatures"][0]
        self.assertEqual(
            set(rabbit),
            {
                "id",
                "kind",
                "x",
                "y",
                "variant",
                "facing",
                "nextMoveAt",
                "sequence",
                "species",
                "energy",
                "age",
                "genes",
                "nextReproduceAt",
                "nextFeedAt",
                "lastUpdateAt",
            },
        )

    def test_observation_snapshot_contains_visible_entities_and_creatures(self) -> None:
        world = self._world()
        observation = world.observation_snapshot("actor-1", 1)
        self.assertEqual(
            {entity["id"] for entity in observation["entities"]},
            {"bush:inside", "tree:inside"},
        )
        self.assertEqual(
            {creature["id"] for creature in observation["creatures"]},
            {"rabbit:inside"},
        )

        missing = world.observation_snapshot("missing", 2)
        self.assertIsNone(missing["self"])
        self.assertIsNone(missing["area"])
        self.assertEqual(missing["entities"], [])
        self.assertEqual(missing["creatures"], [])


class PersistenceTests(_TempDirTestCase):
    def test_save_load_round_trip_preserves_entities_creatures_and_ticks(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state(
                [
                    _tree(1, 0, "tree:round-trip", variant=2),
                    _bush(0, 1, "bush:mature", variant=1),
                    _bush(3, 4, "bush:picked", mature=False, regrow_at=500.0, variant=2),
                ]
            ),
            ecology=_ecology_state(
                local=(
                    _local_state(
                        populations={"rabbit": 1, "bird": 1},
                        agents=(
                            _creature("rabbit", 5, 5, "rabbit:round-trip", facing="north", sequence=3, next_move_at=1000.0),
                            _creature("bird", 6, 5, "bird:round-trip", facing="west", sequence=1, next_move_at=1000.0),
                            _creature("fox", 7, 5, "fox:round-trip", facing="south", sequence=7, next_move_at=1000.0),
                        ),
                    ),
                )
            ),
        )
        world.save()
        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertIn("entities", payload)
        self.assertIn("ecology", payload)
        self.assertNotIn("creatures", payload)
        self.assertIn("actors", payload)
        self.assertIn("chunks", payload)
        self.assertEqual(payload["ecology"]["version"], 5)
        self.assertEqual(payload["entities"]["populatedChunks"], ["0,0"])

        loaded = World.load(self.save_path)
        self.assertEqual(_entity_payloads(loaded), _entity_payloads(world))
        self.assertEqual(_creature_payloads(loaded), _creature_payloads(world))
        self.assertEqual(
            loaded.ecology.to_payload(), world.ecology.to_payload()
        )
        self.assertEqual(
            loaded.entity_manager.populated_chunks,
            world.entity_manager.populated_chunks,
        )
        world.register_interest_rect(0, 0, 255, 255, now=1000.0)
        loaded.register_interest_rect(0, 0, 255, 255, now=1000.0)
        for now in (1000.0, 1000.9, 1002.0, 1005.0):
            world.tick(now)
            loaded.tick(now)
            self.assertEqual(_entity_payloads(loaded), _entity_payloads(world))
            self.assertEqual(_creature_payloads(loaded), _creature_payloads(world))
            self.assertEqual(
                loaded.ecology.to_payload(), world.ecology.to_payload()
            )

    def test_missing_entities_or_ecology_is_rejected(self) -> None:
        for removed in ("entities", "ecology"):
            with self.subTest(removed=removed):
                path = Path(self.temp.name) / f"missing-{removed}.msgpack"
                _natural_world("performance", path).save()
                payload = read_save_payload(path)
                payload.pop(removed)
                write_save_payload(path, payload)
                with self.assertRaises(SaveError):
                    World.load(path)

    def test_malformed_entity_or_ecology_state_is_rejected(self) -> None:
        world = _custom_world(
            self.save_path,
            entities=_state([_tree(1, 0, "tree:bad-shape")]),
            ecology=_ecology_state(
                local=(
                    _local_state(
                        agents=(_creature("rabbit", 5, 5, "rabbit:bad-shape"),)
                    ),
                )
            ),
        )
        world.save()
        original = read_save_payload(self.save_path)

        payload = json.loads(json.dumps(original))
        payload["entities"] = "not-an-object"
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        payload = json.loads(json.dumps(original))
        payload["ecology"]["local"][0]["agents"][0]["facing"] = "sideways"
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        payload = json.loads(json.dumps(original))
        payload["ecology"]["version"] = 999
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

        payload = json.loads(json.dumps(original))
        payload["entities"]["list"].append(dict(payload["entities"]["list"][0]))
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)


class CreatureTickTests(_TempDirTestCase):
    def _creature_world(self, path: Path, seed: str = "performance") -> World:
        world = _custom_world(
            path,
            seed=seed,
            ecology=_ecology_state(
                local=(
                    _local_state(
                        populations={"rabbit": 3},
                        agents=(
                            _creature("rabbit", 5, 5, "rabbit:tick", facing="east"),
                            _creature("fox", 6, 5, "fox:tick", facing="east"),
                            _creature("bird", 7, 5, "bird:tick", facing="east"),
                        ),
                    ),
                )
            ),
        )
        world.register_interest_rect(0, 0, 255, 255, now=1000.0)
        return world

    def test_tick_is_deterministic_for_same_seed_and_timestamps(self) -> None:
        first = self._creature_world(Path(self.temp.name) / "first.json")
        second = self._creature_world(Path(self.temp.name) / "second.json")
        initial = _creature_payloads(first)
        moved = False
        bird_moved = False
        for now in (1000.0, 1000.7, 1001.5, 1003.2, 1007.0):
            first_result = first.tick(now)
            second_result = second.tick(now)
            self.assertEqual(_creature_payloads(first), _creature_payloads(second))
            self.assertEqual(
                first_result["creaturesChanged"],
                second_result["creaturesChanged"],
            )
            self.assertEqual(
                first_result["creaturesMoved"], second_result["creaturesMoved"]
            )
            if _creature_payloads(first) != initial:
                moved = True
            bird = next(
                creature for creature in first.creatures
                if creature.creature_id == "bird:tick"
            )
            if (bird.x, bird.y) != (7, 5):
                bird_moved = True
        self.assertTrue(moved)
        self.assertTrue(bird_moved)

    def test_tick_without_due_work_does_not_bump_revision_or_dirty(self) -> None:
        world = _custom_world(
            self.save_path,
            ecology=_ecology_state(
                active=False,
                local=(
                    _local_state(
                        agents=(
                            _creature(
                                "rabbit", 5, 5, "rabbit:idle", next_move_at=1000.0
                            ),
                        )
                    ),
                )
            ),
        )
        result = world.tick(999.0)
        self.assertFalse(result["changed"])
        self.assertEqual(result["creaturesChanged"], 0)
        self.assertEqual(result["activeRegions"], 0)
        self.assertEqual(world.revision, 0)
        self.assertFalse(world.has_unsaved_changes)

    def test_tick_does_not_save_and_has_no_background_thread(self) -> None:
        world = _natural_world("performance", self.save_path)
        world.view_snapshot(world.actors[0].actor_id, 31, 17)
        with mock.patch.object(world, "save", wraps=world.save) as save_spy:
            world.tick(1000.0)
            world.tick(1001.0)
            world.tick(1002.0)
            self.assertEqual(save_spy.call_count, 0)
        self.assertTrue(world.has_unsaved_changes)
        after_ticks = _creature_payloads(world)
        revision = world.revision
        time.sleep(0.15)
        # No background simulation touched the world between the explicit ticks.
        self.assertEqual(_creature_payloads(world), after_ticks)
        self.assertEqual(world.revision, revision)

    def test_ground_creatures_stay_on_walkable_tree_free_cells(self) -> None:
        world = _natural_world("performance", self.save_path)
        world.view_snapshot(world.actors[0].actor_id, 31, 17)
        before = {
            creature.creature_id: (creature.x, creature.y)
            for creature in world.creatures
        }
        for step in range(10):
            world.tick(1000.0 + step * 0.5)
        elevation = world.chunk_manager.field_model.elevation
        for creature in world.creatures:
            if creature.kind == "bird":
                continue
            self.assertGreater(elevation.elevation(creature.x, creature.y), 0.0)
        after = {
            creature.creature_id: (creature.x, creature.y)
            for creature in world.creatures
        }
        self.assertTrue(
            any(
                after[key] != position
                for key, position in before.items()
                if key in after
            )
        )

    def test_tick_listener_is_shared_extension_point(self) -> None:
        world = _custom_world(self.save_path)
        calls: list[tuple[World, float]] = []

        def flower_tick(world_arg: World, now: float) -> int:
            calls.append((world_arg, now))
            return 2

        self.assertIs(world.add_tick_listener(flower_tick), flower_tick)
        with self.assertRaises(TypeError):
            world.add_tick_listener("not callable")
        revision = world.revision
        result = world.tick(321.0)
        self.assertEqual(calls, [(world, 321.0)])
        self.assertEqual(result["listenerChanges"], 2)
        self.assertEqual(world.revision, revision + 2)
        world.remove_tick_listener(flower_tick)
        world.tick(322.0)
        self.assertEqual(len(calls), 1)
        with self.assertRaises(ValueError):
            world.remove_tick_listener(flower_tick)

    def test_tick_rejects_invalid_timestamps(self) -> None:
        world = _custom_world(self.save_path)
        for value in ("now", True, float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    world.tick(value)


class SimulationTests(_TempDirTestCase):
    def test_step_saves_on_cadence_not_every_tick(self) -> None:
        world = _custom_world(self.save_path)
        world.add_tick_listener(lambda _world, _now: 1)
        clock = [100.0]
        simulation = WorldSimulation(
            world,
            interval=0.01,
            save_interval=5.0,
            clock=lambda: clock[0],
        )
        with mock.patch.object(world, "save", wraps=world.save) as save_spy:
            for value in (100.0, 102.0, 104.9):
                clock[0] = value
                simulation.step()
                self.assertEqual(save_spy.call_count, 0)
            clock[0] = 105.0
            simulation.step()
            self.assertEqual(save_spy.call_count, 1)
            self.assertFalse(world.has_unsaved_changes)
            clock[0] = 105.5
            simulation.step()
            self.assertEqual(save_spy.call_count, 1)
            self.assertTrue(world.has_unsaved_changes)
            clock[0] = 110.0
            simulation.step()
            self.assertEqual(save_spy.call_count, 2)

    def test_background_loop_runs_and_stops_explicitly(self) -> None:
        world = _custom_world(self.save_path)
        calls: list[float] = []
        world.add_tick_listener(lambda _world, now: calls.append(now) or 1)
        simulation = WorldSimulation(
            world,
            interval=0.02,
            save_interval=3600.0,
        )
        self.addCleanup(simulation.stop)
        simulation.start()
        deadline = time.monotonic() + 3.0
        while not calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(calls)
        self.assertTrue(simulation.running)
        simulation.stop()
        self.assertFalse(simulation.running)
        count = len(calls)
        time.sleep(0.1)
        self.assertEqual(len(calls), count)

    def test_real_server_process_enables_simulation(self) -> None:
        save_path = Path(self.temp.name) / "server-world.msgpack"
        session_file = Path(self.temp.name) / "server-session.json"
        world = _custom_world(
            save_path,
            seed="server-simulation",
            ecology=_ecology_state(
                local=(
                    _local_state(
                        updated_at=time.time(),
                        agents=(
                            _creature(
                                "bird",
                                3,
                                3,
                                "bird:server",
                                facing="east",
                                next_move_at=0.0,
                            ),
                        )
                    ),
                )
            ),
        )
        world.save()
        environment = dict(os.environ)
        environment["PYTHONIOENCODING"] = "utf-8"
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "adventure.server",
                "--save",
                str(save_path),
                "--session-file",
                str(session_file),
                "--port",
                "0",
            ],
            cwd=str(REPO_ROOT),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        def stop_process() -> None:
            if process.poll() is None:
                process.kill()
            try:
                process.communicate(timeout=10)
            except Exception:
                pass

        self.addCleanup(stop_process)
        deadline = time.monotonic() + 20.0
        session_payload = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f"server exited early: {process.communicate()[1]}")
            try:
                session_payload = json.loads(
                    session_file.read_text(encoding="utf-8")
                )
                break
            except (OSError, json.JSONDecodeError):
                time.sleep(0.05)
        self.assertIsNotNone(session_payload)
        base = f"http://127.0.0.1:{session_payload['port']}"
        client = WireHttpClient(base, timeout=60.0)
        host_token = session_payload["token"]

        def request_wire(path: str) -> dict:
            status, payload = client.request("GET", path, token=host_token)
            self.assertEqual(status, 200)
            return payload

        # A view registers local-region interest; without interest the ecology
        # tick intentionally advances nothing.
        view = request_wire(
            "/api/world/view?center=actor-1&width=1&height=1"
        )
        self.assertTrue(view["ok"])
        revision_after_view = int(view["state"]["revision"])

        deadline = time.monotonic() + 15.0
        revision = revision_after_view
        while time.monotonic() < deadline:
            revision = int(request_wire("/api/world")["world"]["revision"])
            if revision > revision_after_view:
                break
            time.sleep(0.05)
        self.assertGreater(revision, revision_after_view)

        status, _shutdown = client.request(
            "POST", "/api/shutdown", {}, token=host_token
        )
        self.assertEqual(status, 200)
        _stdout, _stderr = process.communicate(timeout=15)
        self.assertEqual(process.returncode, 0)
        loaded = World.load(save_path)
        bird = loaded.creature("bird:server")
        self.assertIsNotNone(bird)
        self.assertGreaterEqual(bird.sequence, 1)
        self.assertNotEqual((bird.x, bird.y), (3, 3))


class ClientParsingTests(_TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = _custom_world(
            self.save_path,
            actors=[Actor("actor-1", "human", "Human", 8, 8, 0)],
            entities=_state(
                [
                    _tree(9, 8, "tree:client"),
                    _bush(8, 9, "bush:client", mature=False, regrow_at=500.0),
                ]
            ),
            ecology=_ecology_state(
                local=(
                    _local_state(
                        agents=(
                            _creature(
                                "rabbit",
                                9,
                                9,
                                "rabbit:client",
                                facing="west",
                                sequence=4,
                                next_move_at=50.0,
                            ),
                        )
                    ),
                )
            ),
        )
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)

    def test_client_parses_entities_and_creatures_from_a_view(self) -> None:
        remote = RemoteWorld(self.session_file)
        remote.join_as_human()
        remote.refresh_view(11, 7)
        tree = next(entity for entity in remote.entities if entity.entity_id == "tree:client")
        self.assertEqual((tree.kind, tree.x, tree.y, tree.variant), ("tree", 9, 8, 0))
        self.assertTrue(tree.mature)
        bush = next(entity for entity in remote.entities if entity.entity_id == "bush:client")
        self.assertFalse(bush.mature)
        self.assertEqual(bush.regrow_at, 500.0)
        rabbit = next(creature for creature in remote.creatures if creature.creature_id == "rabbit:client")
        self.assertEqual((rabbit.kind, rabbit.x, rabbit.y), ("rabbit", 9, 9))
        self.assertEqual(rabbit.facing, "west")
        self.assertEqual(rabbit.sequence, 4)
        self.assertEqual(rabbit.next_move_at, 50.0)
        self.assertGreaterEqual(remote.entity_count, 2)
        self.assertGreaterEqual(remote.creature_count, 1)
        remote.release_controller()

    def test_client_accepts_a_state_without_the_optional_keys(self) -> None:
        remote = RemoteWorld(self.session_file)
        actor = {
            "actorId": "actor-1",
            "kind": "human",
            "name": "Human",
            "x": 0,
            "y": 0,
            "steps": 0,
        }
        state = {
            "worldId": "world-1",
            "worldName": "旧服务端",
            "generator": "terrain-v2",
            "seed": "legacy",
            "revision": 1,
            "generatedChunks": 1,
            "lastViewGenerated": 0,
            "selfActorId": "actor-1",
            "self": actor,
            "actors": [actor],
            "view": {
                "x0": 0,
                "y0": 0,
                "width": 1,
                "height": 1,
                "tiles": [[0]],
            },
        }
        remote._apply_state(state)
        self.assertEqual(remote.entities, ())
        self.assertEqual(remote.creatures, ())
        self.assertEqual(remote.entity_count, 0)
        self.assertEqual(remote.creature_count, 0)

    def test_client_rejects_malformed_environment_payloads(self) -> None:
        remote = RemoteWorld(self.session_file)
        actor = {
            "actorId": "actor-1",
            "kind": "human",
            "name": "Human",
            "x": 0,
            "y": 0,
            "steps": 0,
        }
        state = {
            "worldId": "world-1",
            "worldName": "坏服务端",
            "generator": "terrain-v2",
            "seed": "bad",
            "revision": 1,
            "generatedChunks": 1,
            "lastViewGenerated": 0,
            "selfActorId": "actor-1",
            "self": actor,
            "actors": [actor],
            "view": {
                "x0": 0,
                "y0": 0,
                "width": 1,
                "height": 1,
                "tiles": [[0]],
            },
            "entities": "not-a-list",
        }
        with self.assertRaises(RemoteWorldError):
            remote._apply_state(state)


if __name__ == "__main__":
    unittest.main()
