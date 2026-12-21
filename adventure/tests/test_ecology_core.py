import contextlib
import io
import math
import unittest
from dataclasses import FrozenInstanceError

from adventure.ecology import (
    BehaviorSpec,
    EcologyRegistry,
    EnergySpec,
    GeneSpec,
    HabitatRule,
    RegionKey,
    RegionRandom,
    ReproductionSpec,
    SpeciesSpec,
)
from adventure.ecology.benchmark import (
    DEFAULT_AGENT_COUNT,
    DEFAULT_REGION_COUNT,
    DEFAULT_TICK_COUNT,
    TICK_BUDGET_MS,
    BenchmarkAgent,
    BenchmarkResult,
    main,
    run_benchmark,
)
from adventure.ecology.core.region import (
    LOCAL_REGION_SIZE,
    MACRO_REGION_SIZE,
    SCALE_LOCAL,
    SCALE_MACRO,
    region_key_for_cell,
)
from adventure.ecology.core.spec import (
    GENE_INHERITANCE_BLEND,
    GENE_INHERITANCE_PICK,
    INHERITANCE_MODES,
    REPRESENTATION_AGENT,
    REPRESENTATION_ENTITY,
    REPRESENTATION_FIELD,
    REPRESENTATIONS,
    ROLES,
    ROLE_CONSUMER,
    ROLE_DECOMPOSER,
    ROLE_PRODUCER,
    ROLE_REPRESENTATIONS,
    ROLE_STRUCTURE,
)
from adventure.seeds import seed_value
from adventure.terrain.modules.spec import FieldBand
from adventure.terrain.root.derive import SeedTree


def _gene(**overrides):
    values = {
        "key": "size",
        "initial": 5.0,
        "minimum": 0.0,
        "maximum": 10.0,
        "mutation_rate": 0.1,
        "mutation_sigma": 0.5,
    }
    values.update(overrides)
    return GeneSpec(**values)


def _energy(**overrides):
    values = {"maintenance": 1.0, "activity": 0.5, "max_reserve": 10.0}
    values.update(overrides)
    return EnergySpec(**values)


def _reproduction(**overrides):
    values = {
        "min_age": 1.0,
        "energy_threshold": 5.0,
        "litter_size": 2,
        "interval": 3.0,
    }
    values.update(overrides)
    return ReproductionSpec(**values)


def _behavior(key="stationary", **overrides):
    values = {
        "name": key.replace("_", " ").title(),
        "roles": (ROLE_PRODUCER,),
        "representations": (REPRESENTATION_FIELD,),
    }
    values.update(overrides)
    return BehaviorSpec(key=key, **values)


def _species(**overrides):
    values = {
        "key": "test",
        "name": "Test",
        "role": ROLE_PRODUCER,
        "representation": REPRESENTATION_FIELD,
        "habitat": HabitatRule(),
        "mass": 1.0,
        "behavior": "stationary",
        "render_key": "test",
    }
    values.update(overrides)
    return SpeciesSpec(**values)


def _producer(key="grass", **overrides):
    values = {
        "food_tags": (key,),
    }
    values.update(overrides)
    return _species(key=key, name=key.replace("_", " ").title(), **values)


def _consumer(key="rabbit", **overrides):
    values = {
        "key": key,
        "name": key.replace("_", " ").title(),
        "role": ROLE_CONSUMER,
        "representation": REPRESENTATION_AGENT,
        "habitat": HabitatRule(),
        "mass": 2.0,
        "behavior": "forager",
        "render_key": f"render_{key}",
        "food_tags": (key,),
        "diet_tags": ("grass",),
        "energy": _energy(),
        "reproduction": _reproduction(),
    }
    values.update(overrides)
    return SpeciesSpec(**values)


def _decomposer(key="mushroom", **overrides):
    values = {
        "key": key,
        "name": key.replace("_", " ").title(),
        "role": ROLE_DECOMPOSER,
        "representation": REPRESENTATION_ENTITY,
        "habitat": HabitatRule(),
        "mass": 0.5,
        "behavior": "decompose",
        "render_key": f"render_{key}",
    }
    values.update(overrides)
    return SpeciesSpec(**values)


def _structure(key="rock", **overrides):
    values = {
        "key": key,
        "name": key.replace("_", " ").title(),
        "role": ROLE_STRUCTURE,
        "representation": REPRESENTATION_ENTITY,
        "habitat": HabitatRule(),
        "mass": 50.0,
        "behavior": "stationary",
        "render_key": f"render_{key}",
    }
    values.update(overrides)
    return SpeciesSpec(**values)


def _standard_behavior_specs():
    return (
        BehaviorSpec(
            "stationary",
            "Stationary",
            (ROLE_PRODUCER, ROLE_STRUCTURE),
            (REPRESENTATION_FIELD, REPRESENTATION_ENTITY),
        ),
        BehaviorSpec(
            "forager",
            "Forager",
            (ROLE_CONSUMER,),
            (REPRESENTATION_AGENT,),
        ),
        BehaviorSpec(
            "decompose",
            "Decompose",
            (ROLE_DECOMPOSER,),
            (
                REPRESENTATION_FIELD,
                REPRESENTATION_ENTITY,
                REPRESENTATION_AGENT,
            ),
        ),
    )


def _standard_species_specs():
    return (
        _producer("grass"),
        _producer(
            "bush",
            representation=REPRESENTATION_ENTITY,
            food_tags=("berries",),
        ),
        _consumer("rabbit"),
        _consumer("fox", diet_tags=(), diet_species=("rabbit",)),
        _structure("rock"),
        _decomposer("mushroom"),
    )


class _SpecModule:
    __slots__ = ("spec",)

    def __init__(self, spec):
        self.spec = spec


class _NoSpecModule:
    __slots__ = ()


def _modules(specs):
    return tuple(_SpecModule(spec) for spec in specs)


def _registry_of(species_specs, behavior_specs=None):
    behaviors = (
        _standard_behavior_specs() if behavior_specs is None else tuple(behavior_specs)
    )
    return EcologyRegistry(_modules(species_specs), _modules(behaviors))


class SpecValidationTests(unittest.TestCase):
    def test_role_and_representation_constants(self) -> None:
        self.assertEqual(ROLE_PRODUCER, "producer")
        self.assertEqual(ROLE_CONSUMER, "consumer")
        self.assertEqual(ROLE_DECOMPOSER, "decomposer")
        self.assertEqual(ROLE_STRUCTURE, "structure")
        self.assertEqual(
            REPRESENTATIONS,
            (REPRESENTATION_FIELD, REPRESENTATION_ENTITY, REPRESENTATION_AGENT),
        )
        self.assertEqual(
            ROLES,
            (ROLE_PRODUCER, ROLE_CONSUMER, ROLE_DECOMPOSER, ROLE_STRUCTURE),
        )
        self.assertEqual(
            ROLE_REPRESENTATIONS[ROLE_PRODUCER],
            (REPRESENTATION_FIELD, REPRESENTATION_ENTITY),
        )
        self.assertEqual(ROLE_REPRESENTATIONS[ROLE_CONSUMER], (REPRESENTATION_AGENT,))
        self.assertEqual(ROLE_REPRESENTATIONS[ROLE_STRUCTURE], (REPRESENTATION_ENTITY,))
        self.assertEqual(
            set(ROLE_REPRESENTATIONS[ROLE_DECOMPOSER]),
            set(REPRESENTATIONS),
        )
        self.assertEqual(GENE_INHERITANCE_PICK, "pick")
        self.assertEqual(GENE_INHERITANCE_BLEND, "blend")
        self.assertEqual(INHERITANCE_MODES, ("pick", "blend"))

    def test_habitat_rule(self) -> None:
        self.assertEqual(HabitatRule(), HabitatRule((), ()))
        band = FieldBand("elevation", 0.0, 1.0, softness=0.1)
        rule = HabitatRule(
            terrains=["grass", "wetland"],
            field_bands=[band],
        )
        self.assertEqual(rule.terrains, ("grass", "wetland"))
        self.assertEqual(rule.field_bands, (band,))
        for label, kwargs in (
            ("duplicate terrain", {"terrains": ("grass", "grass")}),
            ("invalid terrain key", {"terrains": ("Grass",)}),
            ("empty terrain key", {"terrains": ("",)}),
        ):
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    HabitatRule(**kwargs)
        with self.assertRaises(TypeError):
            HabitatRule(terrains="grass")
        with self.assertRaises(TypeError):
            HabitatRule(field_bands="elevation")
        with self.assertRaises(TypeError):
            HabitatRule(field_bands=(object(),))
        with self.assertRaises(ValueError):
            HabitatRule(field_bands=(FieldBand("elevation", 1.0, 0.0),))
        with self.assertRaises(FrozenInstanceError):
            rule.terrains = ()

    def test_gene_validation(self) -> None:
        gene = _gene()
        self.assertEqual(gene.inheritance, GENE_INHERITANCE_PICK)
        self.assertEqual(_gene(inheritance=GENE_INHERITANCE_BLEND).inheritance, "blend")
        self.assertEqual(_gene(initial=0.0).initial, 0.0)
        self.assertEqual(_gene(initial=10.0).initial, 10.0)
        self.assertEqual(_gene(mutation_rate=0.0).mutation_rate, 0.0)
        self.assertEqual(_gene(mutation_rate=1.0).mutation_rate, 1.0)
        self.assertEqual(_gene(mutation_sigma=0.0).mutation_sigma, 0.0)

        invalid = (
            ("bad key", {"key": "Size"}),
            ("empty key", {"key": ""}),
            ("initial below minimum", {"initial": -0.1}),
            ("initial above maximum", {"initial": 10.1}),
            ("empty range", {"minimum": 2.0, "maximum": 2.0}),
            ("inverted range", {"minimum": 2.0, "maximum": 1.0}),
            ("negative mutation rate", {"mutation_rate": -0.1}),
            ("mutation rate over one", {"mutation_rate": 1.1}),
            ("negative mutation sigma", {"mutation_sigma": -0.1}),
            ("nonfinite initial", {"initial": math.inf}),
            ("nan mutation rate", {"mutation_rate": math.nan}),
            ("bool initial", {"initial": True}),
            ("unknown inheritance", {"inheritance": "average"}),
        )
        for label, overrides in invalid:
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    _gene(**overrides)

    def test_energy_validation(self) -> None:
        energy = _energy()
        self.assertEqual(
            (energy.maintenance, energy.activity, energy.max_reserve),
            (1.0, 0.5, 10.0),
        )
        self.assertEqual(_energy(maintenance=0.0).maintenance, 0.0)
        self.assertEqual(_energy(activity=0.0).activity, 0.0)
        invalid = (
            ("negative maintenance", {"maintenance": -1.0}),
            ("negative activity", {"activity": -1.0}),
            ("zero reserve", {"max_reserve": 0.0}),
            ("negative reserve", {"max_reserve": -1.0}),
            ("nan maintenance", {"maintenance": math.nan}),
            ("infinite reserve", {"max_reserve": math.inf}),
            ("bool activity", {"activity": True}),
        )
        for label, overrides in invalid:
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    _energy(**overrides)

    def test_reproduction_validation(self) -> None:
        reproduction = _reproduction()
        self.assertEqual(reproduction.litter_size, 2)
        self.assertEqual(_reproduction(min_age=0.0).min_age, 0.0)
        self.assertEqual(_reproduction(energy_threshold=0.0).energy_threshold, 0.0)
        invalid = (
            ("negative min age", {"min_age": -1.0}),
            ("negative threshold", {"energy_threshold": -1.0}),
            ("zero litter", {"litter_size": 0}),
            ("negative litter", {"litter_size": -1}),
            ("fractional litter", {"litter_size": 1.5}),
            ("bool litter", {"litter_size": True}),
            ("zero interval", {"interval": 0.0}),
            ("negative interval", {"interval": -1.0}),
            ("infinite interval", {"interval": math.inf}),
            ("bool threshold", {"energy_threshold": False}),
        )
        for label, overrides in invalid:
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    _reproduction(**overrides)

    def test_behavior_validation(self) -> None:
        behavior = _behavior()
        self.assertEqual(behavior.key, "stationary")
        self.assertEqual(behavior.roles, (ROLE_PRODUCER,))
        self.assertTrue(behavior.allows(ROLE_PRODUCER, REPRESENTATION_FIELD))
        self.assertFalse(behavior.allows(ROLE_CONSUMER, REPRESENTATION_AGENT))
        invalid = (
            ("bad key", {"key": "Stationary"}),
            ("blank name", {"name": "   "}),
            ("empty roles", {"roles": ()}),
            ("empty representations", {"representations": ()}),
            ("unknown role", {"roles": ("predator",)}),
            (
                "unknown representation",
                {"representations": ("vector",)},
            ),
            ("duplicate role", {"roles": (ROLE_PRODUCER, ROLE_PRODUCER)}),
            (
                "duplicate representation",
                {
                    "representations": (
                        REPRESENTATION_FIELD,
                        REPRESENTATION_FIELD,
                    )
                },
            ),
        )
        for label, overrides in invalid:
            with self.subTest(label=label), self.assertRaises(ValueError):
                _behavior(**overrides)
        with self.assertRaises(TypeError):
            _behavior(roles=ROLE_PRODUCER)
        with self.assertRaises(TypeError):
            _behavior(representations=REPRESENTATION_FIELD)

    def test_species_role_and_representation_combinations(self) -> None:
        valid = (
            (ROLE_PRODUCER, REPRESENTATION_FIELD),
            (ROLE_PRODUCER, REPRESENTATION_ENTITY),
            (ROLE_STRUCTURE, REPRESENTATION_ENTITY),
            (ROLE_DECOMPOSER, REPRESENTATION_FIELD),
            (ROLE_DECOMPOSER, REPRESENTATION_ENTITY),
            (ROLE_DECOMPOSER, REPRESENTATION_AGENT),
            (ROLE_CONSUMER, REPRESENTATION_AGENT),
        )
        for role, representation in valid:
            with self.subTest(role=role, representation=representation):
                overrides = {"role": role, "representation": representation}
                if role == ROLE_CONSUMER:
                    overrides.update(
                        energy=_energy(),
                        reproduction=_reproduction(),
                        diet_tags=("grass",),
                    )
                spec = _species(**overrides)
                self.assertEqual(spec.role, role)
                self.assertEqual(spec.representation, representation)

        invalid = (
            (ROLE_PRODUCER, REPRESENTATION_AGENT),
            (ROLE_STRUCTURE, REPRESENTATION_FIELD),
            (ROLE_STRUCTURE, REPRESENTATION_AGENT),
            (ROLE_CONSUMER, REPRESENTATION_FIELD),
            (ROLE_CONSUMER, REPRESENTATION_ENTITY),
        )
        for role, representation in invalid:
            with self.subTest(role=role, representation=representation):
                overrides = {"role": role, "representation": representation}
                if role == ROLE_CONSUMER:
                    overrides.update(
                        energy=_energy(),
                        reproduction=_reproduction(),
                        diet_tags=("grass",),
                    )
                with self.assertRaises(ValueError):
                    _species(**overrides)
        with self.assertRaises(ValueError):
            _species(role="predator")
        with self.assertRaises(ValueError):
            _species(representation="vector")

    def test_consumer_requirements(self) -> None:
        consumer = _consumer()
        self.assertEqual(consumer.role, ROLE_CONSUMER)
        self.assertEqual(consumer.representation, REPRESENTATION_AGENT)
        self.assertIsNotNone(consumer.energy)
        self.assertIsNotNone(consumer.reproduction)

        with self.assertRaises(ValueError):
            _consumer(energy=None)
        with self.assertRaises(ValueError):
            _consumer(reproduction=None)
        with self.assertRaises(ValueError):
            _consumer(diet_tags=(), diet_species=())
        with self.assertRaises(ValueError):
            _consumer(
                energy=_energy(max_reserve=5.0),
                reproduction=_reproduction(energy_threshold=6.0),
            )
        # A consumer may rely on an explicit species key instead of tags.
        explicit = _consumer(diet_tags=(), diet_species=("grass",))
        self.assertEqual(explicit.diet_species, ("grass",))

    def test_species_field_validation(self) -> None:
        producer = _producer("grass", genes=[_gene()])
        self.assertEqual(producer.key, "grass")
        self.assertEqual(producer.genes, (_gene(),))
        self.assertEqual(producer.food_tags, ("grass",))
        self.assertEqual(producer.diet_tags, ())
        self.assertEqual(producer.diet_species, ())

        invalid_value = (
            ("bad key", {"key": "Grass"}),
            ("empty key", {"key": ""}),
            ("blank name", {"name": "   "}),
            ("empty mass", {"mass": 0.0}),
            ("negative mass", {"mass": -1.0}),
            ("infinite mass", {"mass": math.inf}),
            ("bool mass", {"mass": True}),
            ("bad behavior key", {"behavior": "Forage"}),
            ("empty render key", {"render_key": ""}),
            ("blank render key", {"render_key": "   "}),
            (
                "self diet species",
                {"key": "grass", "diet_species": ("grass",)},
            ),
            (
                "duplicate genes",
                {"genes": (_gene(), _gene())},
            ),
            ("duplicate food tags", {"food_tags": ("grass", "grass")}),
            ("bad food tag", {"food_tags": ("Grass",)}),
            ("bad diet tag", {"diet_tags": ("Grass",)}),
            ("bad diet species key", {"diet_species": ("Grass",)}),
            ("duplicate diet species", {"diet_species": ("bush", "bush")}),
        )
        for label, overrides in invalid_value:
            with self.subTest(label=label), self.assertRaises(ValueError):
                _species(**overrides)

        invalid_type = (
            ("habitat not rule", {"habitat": "grass"}),
            ("food tags string", {"food_tags": "grass"}),
            ("diet tags string", {"diet_tags": "grass"}),
            ("diet species string", {"diet_species": "grass"}),
            ("genes string", {"genes": "speed"}),
            ("gene not spec", {"genes": (object(),)}),
            ("energy not spec", {"energy": "energy"}),
            ("reproduction not spec", {"reproduction": "reproduction"}),
        )
        for label, overrides in invalid_type:
            with self.subTest(label=label), self.assertRaises(TypeError):
                _species(**overrides)

        with self.assertRaises(FrozenInstanceError):
            producer.mass = 2.0


class EcologyRegistryTests(unittest.TestCase):
    def test_valid_registry_queries_and_immutable_lists(self) -> None:
        species_modules = _modules(_standard_species_specs())
        behavior_modules = _modules(_standard_behavior_specs())
        registry = EcologyRegistry(species_modules, behavior_modules)

        self.assertIsInstance(registry.species, tuple)
        self.assertIsInstance(registry.behaviors, tuple)
        self.assertEqual(registry.species, species_modules)
        self.assertEqual(registry.behaviors, behavior_modules)
        self.assertEqual(registry.species_modules, species_modules)
        self.assertEqual(registry.behavior_systems, behavior_modules)
        self.assertEqual(
            tuple(spec.key for spec in registry.species_specs),
            ("grass", "bush", "rabbit", "fox", "rock", "mushroom"),
        )
        self.assertEqual(
            tuple(spec.key for spec in registry.behavior_specs),
            ("stationary", "forager", "decompose"),
        )
        self.assertIs(registry.get_species("grass"), species_modules[0])
        self.assertIs(registry.get_species("rabbit"), species_modules[2])
        self.assertIs(registry.get_behavior("forager"), behavior_modules[1])
        with self.assertRaises(ValueError):
            registry.get_species("missing")
        with self.assertRaises(ValueError):
            registry.get_species(None)
        with self.assertRaises(ValueError):
            registry.get_behavior("missing")
        with self.assertRaises(ValueError):
            registry.get_behavior(1)
        with self.assertRaises(AttributeError):
            registry.species = ()
        with self.assertRaises(AttributeError):
            registry.behaviors = ()

    def test_duplicate_keys_are_rejected(self) -> None:
        grass = _producer("grass")
        with self.assertRaises(ValueError):
            _registry_of((grass, grass))
        behavior = _behavior()
        with self.assertRaises(ValueError):
            _registry_of(
                (_producer("grass", behavior="stationary"), _producer("bush")),
                (behavior, behavior),
            )

    def test_module_spec_type_is_validated(self) -> None:
        with self.assertRaises(TypeError):
            EcologyRegistry([_NoSpecModule()], _modules(_standard_behavior_specs()))
        with self.assertRaises(TypeError):
            EcologyRegistry(
                [_SpecModule(_behavior())],
                _modules(_standard_behavior_specs()),
            )
        with self.assertRaises(TypeError):
            EcologyRegistry(
                _modules((_producer("grass"),)),
                [_NoSpecModule()],
            )
        with self.assertRaises(TypeError):
            EcologyRegistry(
                _modules((_producer("grass"),)),
                [_SpecModule(_producer("grass"))],
            )
        with self.assertRaises(TypeError):
            EcologyRegistry(_producer("grass"), _modules(_standard_behavior_specs()))

    def test_missing_behavior_and_behavior_restrictions(self) -> None:
        with self.assertRaises(ValueError):
            _registry_of((_producer("grass"),), ())
        with self.assertRaises(ValueError):
            _registry_of((_producer("grass"),), (_behavior("other"),))

        only_field = _behavior(
            "only_field",
            roles=(ROLE_PRODUCER,),
            representations=(REPRESENTATION_FIELD,),
        )
        registry = _registry_of(
            (_producer("grass", behavior="only_field"),), (only_field,)
        )
        self.assertIsNotNone(registry.get_species("grass"))
        with self.assertRaises(ValueError):
            _registry_of(
                (
                    _producer(
                        "bush",
                        behavior="only_field",
                        representation=REPRESENTATION_ENTITY,
                    ),
                ),
                (only_field,),
            )
        consumer_only = _behavior(
            "consumer_only",
            roles=(ROLE_CONSUMER,),
            representations=(REPRESENTATION_AGENT,),
        )
        with self.assertRaises(ValueError):
            _registry_of(
                (_producer("grass", behavior="consumer_only"),),
                (consumer_only,),
            )

    def test_diet_resolution(self) -> None:
        # The standard fixture resolves one tag-based and one species-based diet.
        registry = _registry_of(_standard_species_specs())
        self.assertEqual(registry.get_species("rabbit").spec.diet_tags, ("grass",))
        self.assertEqual(registry.get_species("fox").spec.diet_species, ("rabbit",))

        with self.assertRaises(ValueError):
            _registry_of(
                (
                    _producer("grass"),
                    _consumer("rabbit", diet_tags=("missing",)),
                )
            )
        with self.assertRaises(ValueError):
            _registry_of(
                (
                    _consumer(
                        "rabbit",
                        food_tags=("self_food",),
                        diet_tags=("self_food",),
                    ),
                )
            )
        with self.assertRaises(ValueError):
            _registry_of(
                (
                    _consumer(
                        "rabbit",
                        diet_tags=(),
                        diet_species=("missing",),
                    ),
                )
            )
        with self.assertRaises(ValueError):
            _registry_of((_producer("grass", diet_tags=("missing",)),))
        with self.assertRaises(ValueError):
            _consumer(
                "rabbit",
                diet_tags=(),
                diet_species=("rabbit",),
            )

    def test_new_species_and_behavior_need_no_registry_changes(self) -> None:
        swim = _behavior(
            "swim",
            roles=(ROLE_CONSUMER,),
            representations=(REPRESENTATION_AGENT,),
        )
        fish = _consumer(
            "fish",
            behavior="swim",
            food_tags=("fish",),
            diet_tags=("grass",),
        )
        registry = _registry_of(
            _standard_species_specs() + (fish,),
            _standard_behavior_specs() + (swim,),
        )
        self.assertIs(registry.get_species("fish").spec, fish)
        self.assertIs(registry.get_behavior("swim").spec, swim)
        self.assertEqual(len(registry.species), 7)
        self.assertEqual(len(registry.behaviors), 4)


class RegionKeyTests(unittest.TestCase):
    def test_region_sizes(self) -> None:
        self.assertEqual(LOCAL_REGION_SIZE, 256)
        self.assertEqual(MACRO_REGION_SIZE, 1024)

    def test_local_and_macro_floor_division(self) -> None:
        cases = (
            (0, 0),
            (255, 255),
            (256, 255),
            (-1, -1),
            (-256, -256),
            (-257, -1),
            (-1, 255),
            (1023, 1024),
            (-1025, -1024),
        )
        for cell_x, cell_y in cases:
            with self.subTest(cell_x=cell_x, cell_y=cell_y):
                local = RegionKey.local(cell_x, cell_y)
                self.assertEqual(
                    (local.scale, local.x, local.y),
                    (SCALE_LOCAL, cell_x // 256, cell_y // 256),
                )
                self.assertEqual(local, region_key_for_cell(cell_x, cell_y))
                macro = RegionKey.macro(cell_x, cell_y)
                self.assertEqual(
                    (macro.scale, macro.x, macro.y),
                    (SCALE_MACRO, cell_x // 1024, cell_y // 1024),
                )
                self.assertEqual(
                    macro,
                    region_key_for_cell(cell_x, cell_y, SCALE_MACRO),
                )

    def test_geometry_helpers(self) -> None:
        local = RegionKey.local(-1, -1)
        self.assertEqual(local.origin, (-256, -256))
        self.assertEqual(local.bounds, (-256, -256, 0, 0))
        self.assertEqual(local.size, 256)
        self.assertTrue(local.contains(-1, -1))
        self.assertTrue(local.contains(-256, -256))
        self.assertFalse(local.contains(0, 0))
        macro = RegionKey(SCALE_MACRO, 1, -1)
        self.assertEqual(macro.origin, (1024, -1024))
        self.assertEqual(macro.bounds, (1024, -1024, 2048, 0))
        self.assertEqual(macro.size, 1024)
        self.assertEqual(RegionKey.local(0, 0), RegionKey.local(255, 255))
        self.assertEqual(len({RegionKey.local(0, 0), RegionKey.local(255, 255)}), 1)

    def test_validation(self) -> None:
        with self.assertRaises(ValueError):
            RegionKey("planet", 0, 0)
        with self.assertRaises(TypeError):
            RegionKey(123, 0, 0)
        with self.assertRaises(TypeError):
            RegionKey(SCALE_LOCAL, True, 0)
        with self.assertRaises(TypeError):
            RegionKey(SCALE_LOCAL, 0, 1.5)
        with self.assertRaises(TypeError):
            RegionKey.local(True, 0)
        with self.assertRaises(TypeError):
            RegionKey.macro(0, None)
        with self.assertRaises(ValueError):
            region_key_for_cell(0, 0, "planet")
        with self.assertRaises(TypeError):
            region_key_for_cell(0, 0, 1)


class RegionRandomTests(unittest.TestCase):
    @staticmethod
    def _tree():
        return SeedTree(seed_value("ecology-region-test"), "ecology-test")

    def test_unit_is_deterministic_and_domain_separated(self) -> None:
        tree = self._tree()
        region = RegionKey.local(256, -4)
        rng = RegionRandom(tree, region)
        self.assertEqual(rng.region, region)

        base = tuple(rng.unit("forage", index, 7) for index in range(16))
        self.assertEqual(
            base, tuple(rng.unit("forage", index, 7) for index in range(16))
        )
        self.assertEqual(
            base,
            tuple(
                RegionRandom(self._tree(), region).unit("forage", index, 7)
                for index in range(16)
            ),
        )
        self.assertTrue(all(0.0 <= value < 1.0 for value in base))

        other_region = RegionRandom(
            self._tree(), RegionKey(SCALE_LOCAL, region.x + 1, region.y)
        )
        self.assertNotEqual(
            base,
            tuple(other_region.unit("forage", index, 7) for index in range(16)),
        )
        other_stream = RegionRandom(self._tree(), region)
        self.assertNotEqual(
            base,
            tuple(other_stream.unit("rest", index, 7) for index in range(16)),
        )
        other_parts = RegionRandom(self._tree(), region)
        self.assertNotEqual(
            base,
            tuple(other_parts.unit("forage", index, 8) for index in range(16)),
        )
        other_scale = RegionRandom(
            self._tree(), RegionKey(SCALE_MACRO, region.x, region.y)
        )
        self.assertNotEqual(
            base,
            tuple(other_scale.unit("forage", index, 7) for index in range(16)),
        )

    def test_draws_are_order_independent(self) -> None:
        region = RegionKey.local(-300, 500)
        streams = ("forage", "wander", "shelter")
        expected = {
            (stream, part): RegionRandom(self._tree(), region).unit(stream, part)
            for stream in streams
            for part in range(8)
        }
        first = RegionRandom(self._tree(), region)
        second = RegionRandom(self._tree(), region)
        forward = {
            (stream, part): first.unit(stream, part)
            for stream in streams
            for part in range(8)
        }
        reverse = {}
        for stream in reversed(streams):
            for part in reversed(range(8)):
                reverse[(stream, part)] = second.unit(stream, part)
        self.assertEqual(forward, expected)
        self.assertEqual(reverse, expected)

        # Interleaving other streams must not perturb any earlier result.
        interleaved = RegionRandom(self._tree(), region)
        interleaved.unit("unrelated", 999)
        interleaved_values = {
            (stream, part): interleaved.unit(stream, part)
            for stream in streams
            for part in range(8)
        }
        self.assertEqual(interleaved_values, expected)

    def test_derive_key_is_stable_64_bit(self) -> None:
        rng = RegionRandom(self._tree(), RegionKey.local(0, 0))
        key = rng.derive_key("forage", 1)
        self.assertIsInstance(key, int)
        self.assertGreaterEqual(key, 0)
        self.assertLess(key, 1 << 64)
        self.assertEqual(key, rng.derive_key("forage", 1))
        self.assertNotEqual(key, rng.derive_key("forage", 2))
        self.assertNotEqual(key, rng.derive_key("rest", 1))

    def test_validation(self) -> None:
        tree = self._tree()
        region = RegionKey.local(0, 0)
        with self.assertRaises(TypeError):
            RegionRandom("tree", region)
        with self.assertRaises(TypeError):
            RegionRandom(tree, "region")
        rng = RegionRandom(tree, region)
        with self.assertRaises(ValueError):
            rng.unit("")
        with self.assertRaises(ValueError):
            rng.unit("   ")
        with self.assertRaises(TypeError):
            rng.unit(123)
        with self.assertRaises(TypeError):
            rng.unit("forage", True)
        with self.assertRaises(TypeError):
            rng.unit("forage", "part")


class BenchmarkTests(unittest.TestCase):
    def test_default_shape_constants(self) -> None:
        self.assertEqual(DEFAULT_AGENT_COUNT, 360)
        self.assertEqual(DEFAULT_REGION_COUNT, 16)
        self.assertEqual(DEFAULT_TICK_COUNT, 60)
        self.assertEqual(TICK_BUDGET_MS, 50.0)

    def test_default_run_shape_and_timing_consistency(self) -> None:
        result = run_benchmark()
        self.assertIsInstance(result, BenchmarkResult)
        self.assertEqual(result.agents, 360)
        self.assertEqual(result.regions, 16)
        self.assertEqual(result.ticks, 60)
        self.assertEqual(len(result.tick_times_ms), 60)
        self.assertEqual(result.tick_budget_ms, TICK_BUDGET_MS)
        self.assertGreater(result.events_processed, 0)
        self.assertGreater(result.total_seconds, 0.0)
        self.assertTrue(
            all(math.isfinite(value) and value >= 0.0 for value in result.tick_times_ms)
        )
        self.assertAlmostEqual(
            result.average_tick_ms,
            sum(result.tick_times_ms) / len(result.tick_times_ms),
            places=9,
        )
        self.assertAlmostEqual(result.max_tick_ms, max(result.tick_times_ms), places=9)
        self.assertIsInstance(result.within_budget, bool)

    def test_custom_shape_is_deterministic(self) -> None:
        first = run_benchmark(agents=24, regions=4, ticks=5)
        second = run_benchmark(agents=24, regions=4, ticks=5)
        self.assertEqual(first.agents, 24)
        self.assertEqual(first.regions, 4)
        self.assertEqual(first.ticks, 5)
        self.assertEqual(len(first.tick_times_ms), 5)
        self.assertEqual(first.events_processed, second.events_processed)

    def test_agent_is_slotted(self) -> None:
        agent = BenchmarkAgent(0, 0, 50.0, 100.0, 0.2, 0.1, 4)
        self.assertIn("energy", BenchmarkAgent.__slots__)
        self.assertFalse(hasattr(agent, "__dict__"))
        agent.energy -= 0.3
        self.assertLess(agent.energy, 50.0)

    def test_validation(self) -> None:
        invalid = (
            ("zero agents", {"agents": 0}),
            ("negative agents", {"agents": -1}),
            ("bool agents", {"agents": True}),
            ("fractional agents", {"agents": 1.5}),
            ("zero regions", {"regions": 0}),
            ("negative regions", {"regions": -1}),
            ("zero ticks", {"ticks": 0}),
            ("negative ticks", {"ticks": -1}),
            ("zero budget", {"tick_budget_ms": 0.0}),
            ("negative budget", {"tick_budget_ms": -1.0}),
            ("infinite budget", {"tick_budget_ms": math.inf}),
            ("nan budget", {"tick_budget_ms": math.nan}),
            ("bool budget", {"tick_budget_ms": True}),
            ("empty seed", {"seed": "   "}),
            ("bad seed", {"seed": 123}),
        )
        for label, kwargs in invalid:
            with self.subTest(label=label), self.assertRaises(ValueError):
                run_benchmark(**kwargs)

    def test_cli_smoke(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(
                [
                    "--agents",
                    "12",
                    "--regions",
                    "2",
                    "--ticks",
                    "3",
                ]
            )
        self.assertEqual(code, 0)
        output = buffer.getvalue()
        self.assertIn("12 agents", output)
        self.assertIn("2 regions", output)
        self.assertIn("3 ticks", output)


if __name__ == "__main__":
    unittest.main()
