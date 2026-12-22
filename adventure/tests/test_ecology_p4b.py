"""P4b integration tests: sampled food webs in P2 regional ecology state."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from adventure.actors import Actor
from adventure.ecology import (
    DEFAULT_BEHAVIOR_MODULES,
    DEFAULT_SPECIES_MODULES,
    EcologyConfig,
    EcologyRegistry,
    FoodWebConfig,
    ForageTraits,
    PopulationTraits,
    RegionKey,
    SCALE_LOCAL,
    SCALE_MACRO,
)
from adventure.ecology.core.spec import (
    REPRESENTATION_AGENT,
    REPRESENTATION_FIELD,
    ROLE_CONSUMER,
    ROLE_PRODUCER,
    EnergySpec,
    HabitatRule,
    ReproductionSpec,
    SpeciesSpec,
)
from adventure.ecology.defaults import GRASS_SPECIES
from adventure.errors import SaveError
from adventure.terrain.fields.sample import FIELD_NAMES
from adventure.world import World


def _module(spec: SpeciesSpec, *, forage=None, population=None, movement=None):
    return SimpleNamespace(
        spec=spec,
        forage=forage,
        population=population,
        movement=movement,
    )


def _berries_module():
    return _module(
        SpeciesSpec(
            key="berries",
            name="Berries",
            role=ROLE_PRODUCER,
            representation=REPRESENTATION_FIELD,
            habitat=HabitatRule(terrains=("grass", "wetland")),
            mass=0.005,
            behavior="field_producer",
            render_key="berries",
            food_tags=("berries",),
        ),
        forage=ForageTraits(
            terrain_keys=("grass", "wetland"),
            land_cover=0.2,
            max_biomass_per_cell=1.0,
            regeneration_rate=0.05,
            initial_fraction=0.5,
        ),
    )


def _deer_module():
    return _module(
        SpeciesSpec(
            key="deer",
            name="Deer",
            role=ROLE_CONSUMER,
            representation=REPRESENTATION_AGENT,
            habitat=HabitatRule(terrains=("grass", "wetland")),
            mass=20.0,
            behavior="grazer",
            render_key="rabbit",
            food_tags=("deer",),
            diet_tags=("berries",),
            energy=EnergySpec(maintenance=50.0, activity=5.0, max_reserve=200.0),
            reproduction=ReproductionSpec(
                min_age=30.0, energy_threshold=100.0, litter_size=1, interval=60.0
            ),
        ),
        population=PopulationTraits(
            region_scale=SCALE_LOCAL,
            forage_species="berries",
            efficiency=0.05,
            daily_demand=50.0,
            occupancy_min=0.5,
            occupancy_max=1.0,
            units_per_individual=1,
        ),
    )


def _kelp_module():
    return _module(
        SpeciesSpec(
            key="kelp",
            name="Kelp",
            role=ROLE_PRODUCER,
            representation=REPRESENTATION_FIELD,
            habitat=HabitatRule(terrains=("ocean",)),
            mass=0.005,
            behavior="field_producer",
            render_key="kelp",
            food_tags=("kelp",),
        ),
        forage=ForageTraits(
            terrain_keys=("ocean",),
            land_cover=0.5,
            max_biomass_per_cell=1.0,
            regeneration_rate=0.05,
            initial_fraction=0.5,
        ),
    )


def _seal_module():
    return _module(
        SpeciesSpec(
            key="seal",
            name="Seal",
            role=ROLE_CONSUMER,
            representation=REPRESENTATION_AGENT,
            habitat=HabitatRule(terrains=("ocean",)),
            mass=50.0,
            behavior="grazer",
            render_key="rabbit",
            food_tags=("seal",),
            diet_tags=("kelp",),
            energy=EnergySpec(maintenance=100.0, activity=10.0, max_reserve=300.0),
            reproduction=ReproductionSpec(
                min_age=60.0, energy_threshold=150.0, litter_size=1, interval=120.0
            ),
        ),
        population=PopulationTraits(
            region_scale=SCALE_LOCAL,
            forage_species="kelp",
            efficiency=0.05,
            daily_demand=100.0,
            occupancy_min=0.5,
            occupancy_max=1.0,
            units_per_individual=1,
        ),
    )


def _custom_registry(*extra_modules):
    return EcologyRegistry(
        tuple(DEFAULT_SPECIES_MODULES) + tuple(extra_modules),
        DEFAULT_BEHAVIOR_MODULES,
    )


def _local_entries(payload: dict) -> list[dict]:
    return copy.deepcopy(payload["ecology"]["local"])


def _macro_entries(payload: dict) -> list[dict]:
    return copy.deepcopy(payload["ecology"]["macro"])


def _strip_web(entry: dict) -> dict:
    result = dict(entry)
    result.pop("foodWeb", None)
    return result


class _P4bTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"

    def _world(
        self,
        *,
        seed: str = "performance",
        path: Path | None = None,
        registry: EcologyRegistry | None = None,
        config: EcologyConfig | None = None,
        clock: list[float] | None = None,
        **kwargs,
    ) -> World:
        return World(
            seed=seed,
            save_path=path or self.save_path,
            actors=[Actor("actor-1", "human", "Human", 0, 0, 0)],
            ecology_registry=registry,
            ecology_config=config,
            ecology_clock=(lambda: clock[0]) if clock is not None else None,
            **kwargs,
        )


class P4bScaleAndWebTests(_P4bTestCase):
    def test_default_scale_pools_and_webs(self) -> None:
        world = self._world()
        eco = world.ecology
        self.assertEqual(
            eco.scale_species_keys(SCALE_LOCAL),
            ("bird", "grass", "rabbit", "seeds_insects"),
        )
        self.assertEqual(
            eco.scale_species_keys(SCALE_MACRO),
            ("fox", "grass", "rabbit"),
        )
        local_key = RegionKey.local(0, -1)
        local = eco.region_state(local_key, now=1000.0)
        self.assertIsNotNone(local.food_web)
        self.assertEqual(
            local.food_web.species,
            ("bird", "grass", "rabbit", "seeds_insects"),
        )
        self.assertEqual(
            {(link.prey, link.consumer) for link in local.food_web.links},
            {("grass", "rabbit"), ("seeds_insects", "bird")},
        )
        self.assertEqual(set(local.forage), {"grass", "seeds_insects"})
        self.assertEqual(set(local.populations), {"bird", "rabbit"})
        self.assertNotIn("fox", local.food_web.species)

        macro = eco.region_state(RegionKey.macro(0, 0), now=1000.0)
        self.assertEqual(macro.food_web.species, ("fox", "grass", "rabbit"))
        self.assertEqual(
            {(link.prey, link.consumer) for link in macro.food_web.links},
            {("grass", "rabbit"), ("rabbit", "fox")},
        )
        self.assertEqual(set(macro.forage), {"grass"})
        self.assertEqual(set(macro.populations), {"fox"})
        self.assertNotIn("bird", macro.food_web.species)
        self.assertNotIn("seeds_insects", macro.food_web.species)
        self.assertEqual(world.chunk_count, 0)

    def test_web_is_deterministic_and_not_resampled_after_load_or_tick(self) -> None:
        first_path = Path(self.temp.name) / "first.json"
        first = self._world(path=first_path)
        second = self._world(path=Path(self.temp.name) / "second.json")
        local_key = RegionKey.local(0, 0)
        macro_key = RegionKey.macro(0, 0)
        first_state = first.ecology.region_state(local_key, now=1000.0)
        second_state = second.ecology.region_state(local_key, now=1000.0)
        self.assertEqual(
            first_state.food_web.to_payload(), second_state.food_web.to_payload()
        )
        first_macro = first.ecology.region_state(macro_key, now=1000.0)
        second_macro = second.ecology.region_state(macro_key, now=1000.0)
        self.assertEqual(
            first_macro.food_web.to_payload(), second_macro.food_web.to_payload()
        )

        first.save()
        payload = json.loads(first_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["ecology"]["version"], 3)
        self.assertNotIn("creatures", payload)
        self.assertIn("foodWeb", payload["ecology"]["local"][0])
        self.assertIn("foodWeb", payload["ecology"]["macro"][0])

        loaded = World.load(first_path)
        self.assertEqual(loaded.ecology.to_payload(), first.ecology.to_payload())
        web_payload = loaded.ecology.region_state(local_key).food_web.to_payload()
        self.assertEqual(web_payload, first_state.food_web.to_payload())

        with mock.patch(
            "adventure.ecology.manager.sample_food_web",
            side_effect=AssertionError("existing regions must not resample their web"),
        ):
            loaded.ecology.region_state(local_key)
            loaded.ecology.carrying_capacity(local_key, "rabbit")
            loaded.register_interest_rect(0, 0, 0, 0, now=1000.0)
            loaded.tick(1000.5)
            loaded.ecology.region_state(macro_key)
        self.assertEqual(
            loaded.ecology.region_state(local_key).food_web.to_payload(),
            first_state.food_web.to_payload(),
        )

    def test_new_species_only_affect_new_regions(self) -> None:
        base = self._world()
        base_key = RegionKey.local(0, 0)
        base.ecology.region_state(base_key, now=1000.0)
        base.save()
        original_payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        original_local = {
            (entry["x"], entry["y"]): entry
            for entry in _local_entries(original_payload)
        }
        # Use the existing region as the stable comparison point.
        original_entry = original_local[(base_key.x, base_key.y)]

        registry = _custom_registry(_berries_module(), _deer_module())
        config = EcologyConfig(
            food_web_config=FoodWebConfig(min_species=6, max_species=6)
        )
        loaded = World.load(
            self.save_path, ecology_registry=registry, ecology_config=config
        )
        existing = loaded.ecology.region_state(base_key)
        self.assertEqual(existing.to_payload(), original_entry)
        self.assertEqual(
            existing.food_web.species,
            ("bird", "grass", "rabbit", "seeds_insects"),
        )

        new_key = None
        for rx in range(-3, 4):
            for ry in range(-3, 4):
                candidate = RegionKey("local", rx, ry)
                if candidate == base_key:
                    continue
                if loaded.ecology.land_fraction(candidate) >= 0.5:
                    new_key = candidate
                    break
            if new_key is not None:
                break
        self.assertIsNotNone(new_key)
        new_state = loaded.ecology.region_state(new_key, now=1000.0)
        self.assertIn("berries", new_state.food_web.species)
        self.assertIn("deer", new_state.food_web.species)
        self.assertIn("berries", new_state.forage)
        self.assertIn("deer", new_state.populations)

    def test_web_filters_forage_and_consumers(self) -> None:
        no_bird_registry = EcologyRegistry(
            tuple(
                module
                for module in DEFAULT_SPECIES_MODULES
                if module.spec.key not in ("bird", "seeds_insects")
            ),
            DEFAULT_BEHAVIOR_MODULES,
        )
        world = self._world(registry=no_bird_registry)
        local = world.ecology.region_state(RegionKey.local(0, 0), now=1000.0)
        self.assertEqual(local.food_web.species, ("grass", "rabbit"))
        self.assertEqual(set(local.forage), {"grass"})
        self.assertEqual(set(local.populations), {"rabbit"})
        self.assertNotIn("seeds_insects", local.forage)
        self.assertNotIn("bird", local.populations)
        self.assertNotIn("bird", {c.kind for c in local.agents.creatures})
        self.assertEqual(
            world.ecology.carrying_capacity(RegionKey.local(0, 0), "bird"), 0.0
        )
        self.assertEqual(
            world.ecology.population_target(RegionKey.local(0, 0), "bird"), 0
        )
        macro = world.ecology.region_state(RegionKey.macro(0, 0), now=1000.0)
        self.assertEqual(macro.food_web.species, ("fox", "grass", "rabbit"))
        self.assertNotIn("bird", macro.food_web.species)

        grass_without_traits = SimpleNamespace(spec=GRASS_SPECIES.spec)
        registry = EcologyRegistry(
            tuple(
                grass_without_traits if module.spec.key == "grass" else module
                for module in DEFAULT_SPECIES_MODULES
            ),
            DEFAULT_BEHAVIOR_MODULES,
        )
        world = self._world(
            path=Path(self.temp.name) / "no-traits.json", registry=registry
        )
        local = world.ecology.region_state(RegionKey.local(0, 0), now=1000.0)
        self.assertIn("grass", local.food_web.species)
        self.assertNotIn("grass", local.forage)
        self.assertEqual(local.populations.get("rabbit", 0), 0)
        self.assertEqual(
            world.ecology.carrying_capacity(RegionKey.local(0, 0), "rabbit"), 0.0
        )
        self.assertNotIn("rabbit", {c.kind for c in local.agents.creatures})

        macro = world.ecology.region_state(RegionKey.macro(0, 0), now=1000.0)
        self.assertIn("fox", macro.food_web.species)
        self.assertEqual(macro.forage, {})
        self.assertEqual(macro.populations.get("fox", 0), 0)
        self.assertEqual(
            world.ecology.carrying_capacity(RegionKey.macro(0, 0), "rabbit"), 0.0
        )
        self.assertEqual(
            world.ecology.carrying_capacity(RegionKey.macro(0, 0), "fox"), 0.0
        )
        self.assertFalse(
            any(c.kind == "fox" for c in world.creatures)
        )

    def test_habitat_supplies_fields_and_filters_terrain_specialists(self) -> None:
        world = self._world()
        local = world.ecology.region_state(RegionKey.local(0, 0), now=1000.0)
        self.assertEqual(set(local.habitat.fields), set(FIELD_NAMES))
        self.assertIn("grass", local.habitat.terrains)
        self.assertIn("wetland", local.habitat.terrains)

        registry = _custom_registry(_kelp_module(), _seal_module())
        world = self._world(
            path=Path(self.temp.name) / "habitat.json", registry=registry
        )
        ocean_key = None
        land_key = None
        for rx in range(-5, 6):
            for ry in range(-5, 6):
                candidate = RegionKey("local", rx, ry)
                fraction = world.ecology.land_fraction(candidate)
                if fraction == 0.0 and ocean_key is None:
                    ocean_key = candidate
                if fraction == 1.0 and land_key is None:
                    land_key = candidate
        self.assertIsNotNone(ocean_key)
        self.assertIsNotNone(land_key)
        ocean_state = world.ecology.region_state(ocean_key, now=1000.0)
        self.assertEqual(ocean_state.habitat.terrains, ("ocean",))
        self.assertIn("kelp", ocean_state.food_web.species)
        self.assertIn("seal", ocean_state.food_web.species)
        self.assertEqual({"kelp"}, set(ocean_state.forage))
        self.assertIn("seal", ocean_state.populations)
        self.assertNotIn("grass", ocean_state.food_web.species)

        land_state = world.ecology.region_state(land_key, now=1000.0)
        self.assertEqual(land_state.habitat.terrains, ("grass", "wetland"))
        self.assertNotIn("kelp", land_state.food_web.species)
        self.assertNotIn("seal", land_state.food_web.species)
        self.assertIn("grass", land_state.food_web.species)
        self.assertIn("rabbit", land_state.food_web.species)


class P4bPersistenceTests(_P4bTestCase):
    def test_old_p2_v1_regions_load_without_resampling_or_losing_state(self) -> None:
        world = self._world()
        local_key = RegionKey.local(0, 0)
        macro_key = RegionKey.macro(0, 0)
        world.ecology.region_state(local_key, now=1000.0)
        world.ecology.region_state(macro_key, now=1000.0)
        world.save()
        original = json.loads(self.save_path.read_text(encoding="utf-8"))
        legacy = copy.deepcopy(original)
        legacy["ecology"]["version"] = 1
        for entry in legacy["ecology"]["local"] + legacy["ecology"]["macro"]:
            entry.pop("foodWeb", None)
        self.save_path.write_text(json.dumps(legacy), encoding="utf-8")

        loaded = World.load(self.save_path)
        loaded_payload = loaded.ecology.to_payload()
        self.assertEqual(loaded_payload["version"], 3)
        self.assertEqual(
            _strip_web(loaded_payload["local"][0]),
            _strip_web(_local_entries(original)[0]),
        )
        self.assertEqual(
            _strip_web(loaded_payload["macro"][0]),
            _strip_web(_macro_entries(original)[0]),
        )
        self.assertIsNone(loaded.ecology.region_state(local_key).food_web)
        with mock.patch(
            "adventure.ecology.manager.sample_food_web",
            side_effect=AssertionError("legacy v1 region must not resample"),
        ):
            loaded.ecology.region_state(local_key)
            loaded.ecology.region_state(macro_key)
            loaded.ecology.carrying_capacity(local_key, "rabbit")
            loaded.register_interest_rect(0, 0, 0, 0, now=1000.0)
            loaded.tick(1000.5)

        # A legacy region keeps its state and is saved missing the web field.
        loaded.save()
        saved = json.loads(self.save_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["ecology"]["version"], 3)
        self.assertNotIn("creatures", saved)
        self.assertNotIn("foodWeb", saved["ecology"]["local"][0])

    def test_old_save_without_ecology_generates_new_web_on_demand(self) -> None:
        world = self._world()
        world.save()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload.pop("ecology")
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = World.load(self.save_path)
        self.assertEqual(loaded.ecology.to_payload()["local"], [])
        state = loaded.ecology.region_state(RegionKey.local(0, 0), now=1000.0)
        self.assertIsNotNone(state.food_web)
        self.assertIn("rabbit", state.food_web.species)

    def test_malformed_food_web_payload_is_rejected(self) -> None:
        world = self._world()
        world.ecology.region_state(RegionKey.local(0, 0), now=1000.0)
        world.save()
        payload = json.loads(self.save_path.read_text(encoding="utf-8"))
        payload["ecology"]["local"][0]["foodWeb"]["version"] = 999
        self.save_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(SaveError):
            World.load(self.save_path)


class P4bExportTests(unittest.TestCase):
    def test_foodweb_public_api_is_exported_from_ecology(self) -> None:
        import adventure.ecology as ecology

        for name in (
            "FoodLink",
            "FoodWeb",
            "FoodWebConfig",
            "GuildRule",
            "GuildTable",
            "RegionHabitat",
            "default_guild_table",
            "eligible_food_links",
            "sample_food_web",
            "DEFAULT_GUILD_RULES",
            "DEFAULT_GUILD_TABLE",
            "FOOD_WEB_PAYLOAD_VERSION",
            "FOODWEB_SAMPLER_VERSION",
        ):
            self.assertTrue(hasattr(ecology, name), name)
            self.assertIn(name, ecology.__all__)


if __name__ == "__main__":
    unittest.main()
