"""P3 tests: modular static entities, registry and ecology registration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from adventure.tests._save import read_save_payload, write_save_payload
from adventure.actors import Actor
from adventure.ecology import (
    DEFAULT_BEHAVIOR_MODULES,
    DEFAULT_ECOLOGY_REGISTRY,
    EcologyRegistry,
    RegionKey,
)
from adventure.ecology.core.spec import ROLE_PRODUCER, ROLE_STRUCTURE
from adventure.entities import (
    DEFAULT_ENTITY_MODULES,
    DEFAULT_ENTITY_REGISTRY,
    DEFAULT_ENTITY_SPECS,
    ENTITY_KINDS,
    ENTITY_TERRAINS,
    ENTITY_VARIANTS,
    ROCK_DENSITY,
    ROCK_KIND,
    ROCK_LABEL,
    ROCK_VARIANTS,
    STUMP_DENSITY,
    STUMP_KIND,
    STUMP_LABEL,
    STUMP_VARIANTS,
    TREE_DENSITY,
    TREE_KIND,
    TREE_LABEL,
    TREE_TERRAINS,
    TREE_VARIANTS,
    RASPBERRY_BUSH_DENSITY,
    RASPBERRY_BUSH_KIND,
    RASPBERRY_BUSH_LABEL,
    RASPBERRY_BUSH_VARIANTS,
    Entity,
    EntityModuleData,
    EntityRegistry,
    EntitySpec,
    forest_cover,
    tree_is_conifer,
    tree_probability,
    tree_variant,
)
from adventure.errors import SaveError
from adventure.terrain import CHUNK_SIZE, DEFAULT_GENERATOR_ID, get_generator
from adventure.terrain.root.derive import SeedTree
from adventure.world import SAVE_FORMAT, World

#: A seed whose origin is mild/tropical grassland.  The original "performance"
#: seed has its origin in the snow/polar belt, where climate-aware trees are
#: deliberately absent; natural-placement tests that need trees use this seed.
WARM_SEED = "forest-warm-197"


def _spec(**overrides) -> EntitySpec:
    values = {
        "key": "test_entity",
        "name": "Test entity",
        "variants": 2,
        "terrains": ("grass",),
        "density": 0.5,
        "blocking": False,
        "ecology_role": ROLE_STRUCTURE,
        "ecology_behavior": "structure",
        "seed_label": "tests/entity/placement",
        "variant_label": "tests/entity/variant",
    }
    values.update(overrides)
    return EntitySpec(**values)


def _state(items: list[dict], chunks: tuple[str, ...] = ("0,0",)) -> dict:
    return {"populatedChunks": list(chunks), "list": list(items)}


def _tree(x: int, y: int, entity_id: str = "tree:test", variant: int = 0) -> dict:
    return {"id": entity_id, "kind": TREE_KIND, "x": x, "y": y, "variant": variant}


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
        "kind": RASPBERRY_BUSH_KIND,
        "x": x,
        "y": y,
        "variant": variant,
        "mature": mature,
        "regrowAt": regrow_at,
    }


def _rock(x: int, y: int, entity_id: str = "rock:test", variant: int = 0) -> dict:
    return {"id": entity_id, "kind": ROCK_KIND, "x": x, "y": y, "variant": variant}


def _stump(x: int, y: int, entity_id: str = "stump:test", variant: int = 0) -> dict:
    return {"id": entity_id, "kind": STUMP_KIND, "x": x, "y": y, "variant": variant}


class _EntityP3TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"

    def _world(
        self,
        *,
        path: Path | None = None,
        seed: str = "performance",
        actors: list[Actor] | None = None,
        entities: dict | None = None,
        entity_registry: EntityRegistry | None = None,
        regrow_seconds: float | None = None,
        **kwargs,
    ) -> World:
        return World(
            seed=seed,
            save_path=path or self.save_path,
            actors=actors
            if actors is not None
            else [Actor("actor-1", "human", "Human", 0, 0, 0)],
            entities=entities,
            entity_registry=entity_registry,
            raspberry_regrow_seconds=regrow_seconds,
            **kwargs,
        )


class EntityRegistryTests(_EntityP3TestCase):
    def test_default_registry_declares_four_modules(self) -> None:
        self.assertEqual(DEFAULT_ENTITY_REGISTRY.keys, ENTITY_KINDS)
        self.assertEqual(
            DEFAULT_ENTITY_REGISTRY.keys,
            ("tree", "raspberry_bush", "rock", "stump"),
        )
        self.assertEqual(
            DEFAULT_ENTITY_MODULES,
            tuple(EntityModuleData(spec) for spec in DEFAULT_ENTITY_SPECS),
        )
        tree = DEFAULT_ENTITY_REGISTRY.get_spec(TREE_KIND)
        self.assertEqual(
            (tree.variants, tree.terrains, tree.density, tree.blocking,
             tree.harvestable, tree.regrows, tree.ecology_role,
             tree.ecology_behavior, tree.seed_label),
            (
                TREE_VARIANTS,
                ("grass", "tundra"),
                TREE_DENSITY,
                True,
                False,
                False,
                ROLE_PRODUCER,
                "sessile_producer",
                TREE_LABEL,
            ),
        )
        bush = DEFAULT_ENTITY_REGISTRY.get_spec(RASPBERRY_BUSH_KIND)
        self.assertEqual(
            (bush.variants, bush.terrains, bush.density, bush.blocking,
             bush.harvestable, bush.harvest_item, bush.regrows,
             bush.regrowth_seconds, bush.ecology_role, bush.ecology_behavior,
             bush.seed_label),
            (
                RASPBERRY_BUSH_VARIANTS,
                ("grass", "wetland"),
                RASPBERRY_BUSH_DENSITY,
                False,
                True,
                "raspberry",
                True,
                60.0,
                ROLE_PRODUCER,
                "sessile_producer",
                RASPBERRY_BUSH_LABEL,
            ),
        )
        for key, density, variants, label in (
            (ROCK_KIND, ROCK_DENSITY, ROCK_VARIANTS, ROCK_LABEL),
            (STUMP_KIND, STUMP_DENSITY, STUMP_VARIANTS, STUMP_LABEL),
        ):
            spec = DEFAULT_ENTITY_REGISTRY.get_spec(key)
            self.assertEqual(spec.density, density)
            self.assertEqual(spec.variants, variants)
            self.assertEqual(spec.seed_label, label)
            self.assertEqual(spec.terrains, ("grass", "wetland"))
            self.assertTrue(spec.blocking)
            self.assertFalse(spec.harvestable)
            self.assertFalse(spec.regrows)
            self.assertEqual(spec.ecology_role, ROLE_STRUCTURE)
            self.assertEqual(spec.ecology_behavior, "structure")
        self.assertEqual(
            ENTITY_VARIANTS,
            {"tree": 4, "raspberry_bush": 3, "rock": 4, "stump": 3},
        )
        self.assertEqual(
            ENTITY_TERRAINS,
            {
                "tree": frozenset(TREE_TERRAINS),
                "raspberry_bush": frozenset({"grass", "wetland"}),
                "rock": frozenset({"grass", "wetland"}),
                "stump": frozenset({"grass", "wetland"}),
            },
        )
        self.assertEqual(
            DEFAULT_ENTITY_REGISTRY.get_spec("rock").variant_label,
            "entities/v1/variant/rock",
        )

    def test_spec_validation_rejects_inconsistent_modules(self) -> None:
        invalid_specs = {
            "empty terrain": {"terrains": ()},
            "duplicate terrain": {"terrains": ("grass", "grass")},
            "zero variants": {"variants": 0},
            "bool variants": {"variants": True},
            "zero density": {"density": 0.0},
            "density too high": {"density": 1.1},
            "invalid role": {"ecology_role": "consumer"},
            "invalid behavior": {"ecology_behavior": "Not A Key"},
            "harvestable without item": {"harvestable": True},
            "item without harvestable": {"harvest_item": "raspberry"},
            "regrows without harvestable": {"regrows": True},
            "regrows without seconds": {
                "harvestable": True,
                "harvest_item": "raspberry",
                "regrows": True,
            },
            "seconds without regrows": {"regrowth_seconds": 5.0},
            "zero regrowth": {
                "harvestable": True,
                "harvest_item": "raspberry",
                "regrows": True,
                "regrowth_seconds": 0,
            },
            "empty seed label": {"seed_label": ""},
            "empty variant label": {"variant_label": ""},
        }
        for label, overrides in invalid_specs.items():
            with self.subTest(label=label):
                with self.assertRaises((TypeError, ValueError)):
                    _spec(**overrides)

        module = EntityModuleData(_spec())
        with self.assertRaises(ValueError):
            EntityRegistry((module, module))
        with self.assertRaises(TypeError):
            EntityRegistry((SimpleNamespace(),))
        with self.assertRaises(TypeError):
            EntityRegistry((module,), ecology_registry="not-a-registry")
        with self.assertRaises(ValueError):
            EntityRegistry(
                (EntityModuleData(_spec(terrains=("mystery_terrain",))),),
                terrain_registry=get_generator(DEFAULT_GENERATOR_ID).registry,
            )

        # A harvestable non-regrowing module is supported by the same spec.
        once = _spec(
            harvestable=True,
            harvest_item="raspberry",
            regrows=False,
        )
        self.assertFalse(once.regrows)

    def test_registry_validates_linked_ecology_species(self) -> None:
        registry = EntityRegistry(
            DEFAULT_ENTITY_MODULES,
            ecology_registry=DEFAULT_ECOLOGY_REGISTRY,
        )
        self.assertEqual(registry.keys, ENTITY_KINDS)
        EntityRegistry(DEFAULT_ENTITY_MODULES)  # linkage is optional

        with self.assertRaises(ValueError):
            EntityRegistry(
                (EntityModuleData(_spec(key="ghost")),),
                ecology_registry=DEFAULT_ECOLOGY_REGISTRY,
            )
        with self.assertRaises(ValueError):
            EntityRegistry(
                (
                    EntityModuleData(
                        _spec(
                            key="tree",
                            ecology_role=ROLE_STRUCTURE,
                            ecology_behavior="sessile_producer",
                        )
                    ),
                ),
                ecology_registry=DEFAULT_ECOLOGY_REGISTRY,
            )
        with self.assertRaises(ValueError):
            EntityRegistry(
                (
                    EntityModuleData(
                        _spec(
                            key="tree",
                            ecology_role=ROLE_PRODUCER,
                            ecology_behavior="structure",
                        )
                    ),
                ),
                ecology_registry=DEFAULT_ECOLOGY_REGISTRY,
            )

        tree_module = DEFAULT_ECOLOGY_REGISTRY.get_species("tree")
        with_forage = SimpleNamespace(
            spec=tree_module.spec, forage=object()
        )
        bad_ecology = EcologyRegistry(
            (with_forage,), DEFAULT_BEHAVIOR_MODULES
        )
        with self.assertRaises(ValueError):
            EntityRegistry(
                (EntityModuleData(DEFAULT_ENTITY_REGISTRY.get_spec("tree")),),
                ecology_registry=bad_ecology,
            )


class EntityModuleBehaviorTests(_EntityP3TestCase):
    def test_custom_module_drives_blocking_harvest_and_regrowth(self) -> None:
        spec = _spec(
            key="marker",
            name="Marker",
            variants=2,
            blocking=True,
            harvestable=True,
            harvest_item="raspberry",
            regrows=True,
            regrowth_seconds=3.0,
            ecology_role=ROLE_PRODUCER,
            ecology_behavior="sessile_producer",
        )
        registry = EntityRegistry((EntityModuleData(spec),))
        world = self._world(
            entities=_state(
                [
                    {
                        "id": "marker:1",
                        "kind": "marker",
                        "x": 1,
                        "y": 0,
                        "variant": 1,
                        "mature": True,
                        "regrowAt": None,
                    }
                ]
            ),
            entity_registry=registry,
        )
        marker = world.entity("marker:1")
        self.assertIsNotNone(marker)
        self.assertEqual(marker.spec.blocking, True)
        self.assertEqual(marker.variant, 1)
        self.assertIs(world.blocking_entity_at(1, 0), marker)
        result = world.apply_command(
            "actor-1", {"action": "move", "dx": 1, "dy": 0}
        )
        self.assertEqual(result["result"]["moved"], 0)

        picked = world.harvest_entity_at("actor-1", 1, 0, now=100.0)
        self.assertEqual(picked["item"], "raspberry")
        self.assertFalse(picked["source"]["mature"])
        self.assertEqual(picked["source"]["regrowAt"], 103.0)
        self.assertEqual(world.tick(102.999)["bushesRegrown"], 0)
        self.assertEqual(world.tick(103.0)["bushesRegrown"], 1)
        self.assertTrue(world.entity("marker:1").mature)

        with self.assertRaises(ValueError):
            Entity.from_dict(
                {"id": "bad", "kind": "marker", "x": 1, "y": 0, "variant": 2},
                registry=registry,
            )

    def test_tree_placements_follow_climate_and_bushes_keep_legacy_algorithm(self) -> None:
        world = self._world(seed=WARM_SEED)
        world.ensure_rect(0, 0, 32, 32)
        seed_tree = SeedTree(world.seed_int, world.generator_id)
        field_model = world.chunk_manager.field_model
        occupied = {(actor.x, actor.y) for actor in world.actors}
        # The independent structure layer populates first and entity placement
        # skips every structure cell (tuning RUINED_FOUNDATION_CHANCE must not
        # invalidate this expected-placement calculation).
        occupied |= {(block.x, block.y) for block in world.structures}
        terrain_registry = world.chunk_manager.registry
        expected: dict[str, dict] = {}
        for chunk in world.chunk_manager.chunks.values():
            tree_index = 0
            bush_index = 0
            for local_y in range(CHUNK_SIZE):
                y = chunk.cy * CHUNK_SIZE + local_y
                for local_x in range(CHUNK_SIZE):
                    x = chunk.cx * CHUNK_SIZE + local_x
                    if (x, y) in occupied:
                        continue
                    module, _variant = terrain_registry.decode(
                        chunk.tile(local_x, local_y)
                    )
                    terrain_key = module.spec.key
                    if terrain_key in TREE_TERRAINS:
                        sample = field_model.sample(x, y)
                        cover = forest_cover(seed_tree, x, y)
                        chance = tree_probability(
                            sample,
                            cover,
                            density=TREE_DENSITY,
                            terrain_key=terrain_key,
                            terrains=TREE_TERRAINS,
                        )
                        if seed_tree.unit(TREE_LABEL, x, y) < chance:
                            variant = tree_variant(
                                seed_tree,
                                f"entities/v1/variant/{TREE_KIND}",
                                x,
                                y,
                                sample,
                            )
                            tree_id = f"{TREE_KIND}:{chunk.cx}:{chunk.cy}:{tree_index}"
                            tree_index += 1
                            expected[tree_id] = {
                                "id": tree_id,
                                "kind": TREE_KIND,
                                "x": x,
                                "y": y,
                                "variant": variant,
                            }
                            continue
                    if (
                        terrain_key in {"grass", "wetland"}
                        and seed_tree.unit(RASPBERRY_BUSH_LABEL, x, y)
                        < RASPBERRY_BUSH_DENSITY
                    ):
                        variant = int(
                            seed_tree.unit(
                                f"entities/v1/variant/{RASPBERRY_BUSH_KIND}",
                                x,
                                y,
                            )
                            * RASPBERRY_BUSH_VARIANTS
                        )
                        bush_id = (
                            f"{RASPBERRY_BUSH_KIND}:{chunk.cx}:{chunk.cy}:{bush_index}"
                        )
                        bush_index += 1
                        expected[bush_id] = {
                            "id": bush_id,
                            "kind": RASPBERRY_BUSH_KIND,
                            "x": x,
                            "y": y,
                            "variant": variant,
                            "mature": True,
                            "regrowAt": None,
                        }
        actual = {
            entity.entity_id: entity.to_dict()
            for entity in world.entities
            if entity.entity_kind in (TREE_KIND, RASPBERRY_BUSH_KIND)
        }
        self.assertEqual(actual, expected)
        self.assertTrue(
            any(entity.entity_kind == TREE_KIND for entity in world.entities)
        )
        self.assertTrue(
            all(
                entity.variant in (0, 2)
                for entity in world.entities
                if entity.entity_kind == TREE_KIND
            )
        )
        # The P3 registry also generated the new structure kinds in a fresh area.
        self.assertTrue(
            {ROCK_KIND, STUMP_KIND}
            <= {entity.entity_kind for entity in world.entities}
        )

    def test_four_kinds_are_deterministic_and_data_driven(self) -> None:
        first = self._world(seed=WARM_SEED, path=Path(self.temp.name) / "first.json")
        second = self._world(seed=WARM_SEED, path=Path(self.temp.name) / "second.json")
        first_view = first.view_snapshot("actor-1", 61, 41)
        second_view = second.view_snapshot("actor-1", 61, 41)
        self.assertEqual(first_view["entities"], second_view["entities"])
        kinds = {item["kind"] for item in first_view["entities"]}
        self.assertEqual(kinds, set(ENTITY_KINDS))
        self.assertEqual(
            first.entity_manager.registry, DEFAULT_ENTITY_REGISTRY
        )
        seed_tree = SeedTree(first.seed_int, first.generator_id)
        terrain_registry = first.chunk_manager.registry
        field_model = first.chunk_manager.field_model
        seen_variants: dict[str, set[int]] = {key: set() for key in ENTITY_KINDS}
        for item in first_view["entities"]:
            spec = first.entity_registry.get_spec(item["kind"])
            self.assertIn(item["variant"], range(spec.variants))
            seen_variants[item["kind"]].add(item["variant"])
            module, _variant = terrain_registry.decode(
                first.chunk_manager.tile_code(item["x"], item["y"])
            )
            self.assertIn(module.spec.key, spec.terrains)
            self.assertLess(
                seed_tree.unit(spec.seed_label, item["x"], item["y"]),
                spec.density,
            )
            if item["kind"] == TREE_KIND:
                sample = field_model.sample(item["x"], item["y"])
                self.assertEqual(
                    item["variant"],
                    tree_variant(
                        seed_tree,
                        spec.variant_label,
                        item["x"],
                        item["y"],
                        sample,
                    ),
                )
                self.assertEqual(
                    item["variant"] in (1, 3), tree_is_conifer(sample)
                )
            else:
                self.assertEqual(
                    item["variant"],
                    int(
                        seed_tree.unit(spec.variant_label, item["x"], item["y"])
                        * spec.variants
                    ),
                )
        # A reasonably sized view is expected to exercise multiple variants.
        self.assertTrue(all(seen_variants[key] for key in ENTITY_KINDS))

    def test_rock_and_stump_block_but_are_not_harvestable(self) -> None:
        world = self._world(
            entities=_state(
                [
                    _rock(1, 0, "rock:block", variant=3),
                    _stump(0, 1, "stump:block", variant=2),
                ]
            )
        )
        for cell, entity_id, kind in (
            ((1, 0), "rock:block", ROCK_KIND),
            ((0, 1), "stump:block", STUMP_KIND),
        ):
            entity = world.entity(entity_id)
            self.assertIsNotNone(entity)
            self.assertEqual(entity.entity_kind, kind)
            self.assertTrue(entity.blocking)
            self.assertEqual(world.blocking_entity_at(*cell), entity)
            self.assertEqual(
                set(entity.to_dict()), {"id", "kind", "x", "y", "variant"}
            )
            self.assertIsNone(
                world.harvest_entity_at("actor-1", *cell, now=100.0)
            )
        for dx, dy in ((1, 0), (0, 1)):
            result = world.apply_command(
                "actor-1", {"action": "move", "dx": dx, "dy": dy}
            )
            self.assertEqual(result["result"]["moved"], 0)
        self.assertIsNone(world.harvest_for_actor("actor-1", now=100.0))
        self.assertEqual(world.tick(100.0)["bushesRegrown"], 0)
        self.assertEqual(world.entities, tuple(world.entities))

    def test_view_and_observation_expose_rock_and_stump(self) -> None:
        world = self._world(
            actors=[Actor("actor-1", "human", "Human", 8, 8, 0)],
            entities=_state(
                [
                    _tree(9, 9, "tree:inside"),
                    _bush(7, 8, "bush:inside"),
                    _rock(8, 9, "rock:inside", variant=2),
                    _stump(9, 8, "stump:inside", variant=1),
                ]
            ),
        )
        view = world.view_snapshot("actor-1", 5, 5)
        by_id = {item["id"]: item for item in view["entities"]}
        self.assertEqual(
            set(by_id),
            {"tree:inside", "bush:inside", "rock:inside", "stump:inside"},
        )
        self.assertEqual(
            set(by_id["rock:inside"]), {"id", "kind", "x", "y", "variant"}
        )
        self.assertEqual(
            set(by_id["stump:inside"]), {"id", "kind", "x", "y", "variant"}
        )
        observation = world.observation_snapshot("actor-1", 1)
        self.assertEqual(
            {item["id"] for item in observation["entities"]},
            {"tree:inside", "bush:inside", "rock:inside", "stump:inside"},
        )


class EntityPersistenceTests(_EntityP3TestCase):
    def test_round_trip_preserves_rock_and_stump(self) -> None:
        world = self._world(
            actors=[Actor("actor-1", "human", "Human", 8, 8, 0)],
            entities=_state(
                [
                    _tree(9, 9, "tree:round"),
                    _bush(7, 8, "bush:round", mature=False, regrow_at=500.0),
                    _rock(8, 9, "rock:round", variant=2),
                    _stump(9, 8, "stump:round", variant=1),
                ]
            ),
        )
        world.save()
        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], SAVE_FORMAT)
        self.assertEqual(payload["ecology"]["version"], 5)
        self.assertNotIn("creatures", payload)
        saved_kinds = {item["kind"] for item in payload["entities"]["list"]}
        self.assertEqual(saved_kinds, set(ENTITY_KINDS))
        loaded = World.load(self.save_path)
        self.assertEqual(
            [entity.to_dict() for entity in loaded.entities],
            [entity.to_dict() for entity in world.entities],
        )
        self.assertEqual(
            loaded.entity_registry.keys, DEFAULT_ENTITY_REGISTRY.keys
        )
        self.assertEqual(
            loaded.blocking_entity_at(8, 9).entity_id, "rock:round"
        )
        self.assertEqual(
            loaded.blocking_entity_at(9, 8).entity_id, "stump:round"
        )
        self.assertIsNone(loaded.harvest_entity_at("actor-1", 8, 9, now=100.0))
        self.assertTrue(loaded.entity("bush:round") is not None)
        self.assertFalse(loaded.entity("bush:round").mature)

    def test_old_populated_chunk_keeps_its_entities_without_p3_backfill(self) -> None:
        world = self._world(
            entities=_state(
                [
                    _tree(1, 1, "tree:old"),
                    _bush(2, 2, "bush:old"),
                ]
            )
        )
        world.save()
        payload = read_save_payload(self.save_path)
        payload["entities"]["populatedChunks"] = ["0,0"]
        write_save_payload(self.save_path, payload)
        loaded = World.load(self.save_path)
        before = {
            entity.entity_id: entity.to_dict() for entity in loaded.entities
        }
        view = loaded.view_snapshot("actor-1", 61, 41)
        in_old_chunk = {
            item["id"]: item
            for item in view["entities"]
            if item["x"] // CHUNK_SIZE == 0 and item["y"] // CHUNK_SIZE == 0
        }
        self.assertEqual(in_old_chunk, before)
        self.assertNotIn(ROCK_KIND, {item["kind"] for item in in_old_chunk.values()})
        self.assertNotIn(STUMP_KIND, {item["kind"] for item in in_old_chunk.values()})
        # Newly populated chunks do get the P3 structure kinds.
        self.assertTrue(
            {ROCK_KIND, STUMP_KIND}
            <= {item["kind"] for item in view["entities"]}
        )

    def test_missing_entities_is_rejected(self) -> None:
        world = self._world()
        world.save()
        payload = read_save_payload(self.save_path)
        payload.pop("entities")
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)

    def test_invalid_new_entity_payload_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._world(
                entities=_state(
                    [_rock(1, 0, "rock:bad", variant=ROCK_VARIANTS)]
                )
            )
        world = self._world()
        world.save()
        payload = read_save_payload(self.save_path)
        payload["entities"]["list"].append(
            _rock(1, 0, "rock:bad", variant=ROCK_VARIANTS)
        )
        write_save_payload(self.save_path, payload)
        with self.assertRaises(SaveError):
            World.load(self.save_path)


class EntityEcologyRegistrationTests(_EntityP3TestCase):
    def test_default_ecology_has_entity_species_without_p2_traits(self) -> None:
        for key, role, behavior in (
            ("tree", ROLE_PRODUCER, "sessile_producer"),
            ("raspberry_bush", ROLE_PRODUCER, "sessile_producer"),
            ("rock", ROLE_STRUCTURE, "structure"),
            ("stump", ROLE_STRUCTURE, "structure"),
        ):
            module = DEFAULT_ECOLOGY_REGISTRY.get_species(key)
            spec = module.spec
            self.assertEqual(spec.role, role)
            self.assertEqual(spec.behavior, behavior)
            self.assertEqual(spec.representation, "entity")
            self.assertIsNone(getattr(module, "forage", None))
            self.assertIsNone(getattr(module, "population", None))
            self.assertIsNone(getattr(module, "movement", None))
            self.assertFalse(spec.food_tags)
        behavior_keys = {module.spec.key for module in DEFAULT_BEHAVIOR_MODULES}
        self.assertIn("sessile_producer", behavior_keys)
        self.assertIn("structure", behavior_keys)
        self.assertEqual(
            DEFAULT_ECOLOGY_REGISTRY.get_species(TREE_KIND).spec.habitat.terrains,
            DEFAULT_ENTITY_REGISTRY.get_spec(TREE_KIND).terrains,
        )

    def test_default_p4b_scale_pools_and_webs_are_unchanged(self) -> None:
        world = self._world()
        self.assertEqual(
            world.ecology.scale_species_keys("local"),
            ("bird", "grass", "rabbit", "seeds_insects"),
        )
        self.assertEqual(
            world.ecology.scale_species_keys("macro"),
            ("fox", "grass", "rabbit"),
        )
        local = world.ecology.region_state(RegionKey("local", 0, -1), now=1000.0)
        self.assertEqual(
            local.food_web.species,
            ("bird", "grass", "rabbit", "seeds_insects"),
        )
        self.assertEqual(
            {(link.prey, link.consumer) for link in local.food_web.links},
            {("grass", "rabbit"), ("seeds_insects", "bird")},
        )
        macro = world.ecology.region_state(RegionKey("macro", 0, 0), now=1000.0)
        self.assertEqual(macro.food_web.species, ("fox", "grass", "rabbit"))
        self.assertEqual(
            {(link.prey, link.consumer) for link in macro.food_web.links},
            {("grass", "rabbit"), ("rabbit", "fox")},
        )
        for state in (local, macro):
            self.assertFalse(
                set(state.food_web.species)
                & {"tree", "raspberry_bush", "rock", "stump"}
            )
            self.assertNotIn("tree", state.forage)
            self.assertNotIn("stump", state.populations)
        self.assertEqual(set(local.forage), {"grass", "seeds_insects"})
        self.assertEqual(set(macro.forage), {"grass"})


if __name__ == "__main__":
    unittest.main()
