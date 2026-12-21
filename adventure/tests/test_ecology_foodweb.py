import json
import math
import unittest
from dataclasses import replace

from adventure.ecology.core.region import (
    SCALE_LOCAL,
    RegionKey,
    RegionRandom,
)
from adventure.ecology.core.registry import EcologyRegistry
from adventure.ecology.core.spec import (
    REPRESENTATION_AGENT,
    REPRESENTATION_ENTITY,
    REPRESENTATION_FIELD,
    ROLE_CONSUMER,
    ROLE_DECOMPOSER,
    ROLE_PRODUCER,
    ROLE_STRUCTURE,
    BehaviorSpec,
    EnergySpec,
    HabitatRule,
    ReproductionSpec,
    SpeciesSpec,
)
from adventure.ecology.foodweb import (
    DEFAULT_GUILD_RULES,
    FOOD_WEB_PAYLOAD_VERSION,
    FoodLink,
    FoodWeb,
    FoodWebConfig,
    GuildRule,
    GuildTable,
    RegionHabitat,
    default_guild_table,
    eligible_food_links,
    sample_food_web,
)
from adventure.seeds import seed_value
from adventure.terrain.modules.spec import FieldBand
from adventure.terrain.root.derive import SeedTree


class _SpecModule:
    __slots__ = ("spec",)

    def __init__(self, spec):
        self.spec = spec


def _modules(specs):
    return tuple(_SpecModule(spec) for spec in specs)


def _behavior(key, roles, representations):
    return BehaviorSpec(
        key=key,
        name=key.replace("_", " ").title(),
        roles=roles,
        representations=representations,
    )


_STANDARD_BEHAVIORS = (
    _behavior(
        "field_producer",
        (ROLE_PRODUCER,),
        (REPRESENTATION_FIELD, REPRESENTATION_ENTITY),
    ),
    _behavior(
        "sessile_producer",
        (ROLE_PRODUCER,),
        (REPRESENTATION_FIELD, REPRESENTATION_ENTITY),
    ),
    _behavior("grazer", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)),
    _behavior("predator", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)),
    _behavior("flock", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)),
    _behavior("structure", (ROLE_STRUCTURE,), (REPRESENTATION_ENTITY,)),
    _behavior(
        "decompose",
        (ROLE_DECOMPOSER,),
        (
            REPRESENTATION_FIELD,
            REPRESENTATION_ENTITY,
            REPRESENTATION_AGENT,
        ),
    ),
)


def _registry(species_specs, behavior_specs=None):
    behaviors = _STANDARD_BEHAVIORS if behavior_specs is None else tuple(behavior_specs)
    return EcologyRegistry(_modules(species_specs), _modules(behaviors))


def _habitat(terrains=(), bands=()):
    return HabitatRule(terrains=terrains, field_bands=bands)


def _producer(
    key="grass",
    *,
    behavior="field_producer",
    food_tags=None,
    habitat=None,
    mass=0.1,
    representation=REPRESENTATION_FIELD,
):
    return SpeciesSpec(
        key=key,
        name=key.replace("_", " ").title(),
        role=ROLE_PRODUCER,
        representation=representation,
        habitat=_habitat() if habitat is None else habitat,
        mass=mass,
        behavior=behavior,
        render_key=f"render_{key}",
        food_tags=(key,) if food_tags is None else tuple(food_tags),
    )


def _consumer(
    key="rabbit",
    *,
    behavior="grazer",
    diet_tags=(),
    diet_species=(),
    food_tags=None,
    habitat=None,
    mass=2.0,
    representation=REPRESENTATION_AGENT,
):
    return SpeciesSpec(
        key=key,
        name=key.replace("_", " ").title(),
        role=ROLE_CONSUMER,
        representation=representation,
        habitat=_habitat() if habitat is None else habitat,
        mass=mass,
        behavior=behavior,
        render_key=f"render_{key}",
        food_tags=(key,) if food_tags is None else tuple(food_tags),
        diet_tags=tuple(diet_tags),
        diet_species=tuple(diet_species),
        energy=EnergySpec(maintenance=1.0, activity=1.0, max_reserve=10.0),
        reproduction=ReproductionSpec(
            min_age=1.0,
            energy_threshold=5.0,
            litter_size=1,
            interval=2.0,
        ),
    )


def _structure(key="rock", *, behavior="structure", food_tags=()):
    return SpeciesSpec(
        key=key,
        name=key.replace("_", " ").title(),
        role=ROLE_STRUCTURE,
        representation=REPRESENTATION_ENTITY,
        habitat=_habitat(),
        mass=10.0,
        behavior=behavior,
        render_key=f"render_{key}",
        food_tags=tuple(food_tags),
    )


def _decomposer(key="mushroom", *, behavior="decompose", food_tags=()):
    return SpeciesSpec(
        key=key,
        name=key.replace("_", " ").title(),
        role=ROLE_DECOMPOSER,
        representation=REPRESENTATION_ENTITY,
        habitat=_habitat(),
        mass=0.5,
        behavior=behavior,
        render_key=f"render_{key}",
        food_tags=tuple(food_tags),
    )


def _region(x=0, y=0):
    return RegionKey(SCALE_LOCAL, x, y)


def _rng(region, seed="foodweb-test"):
    return RegionRandom(SeedTree(seed_value(seed), "ecology-test"), region)


def _pairs(web):
    return {(link.prey, link.consumer) for link in web.links}


def _eligible_pairs(registry, habitat, guild_table=None):
    return {
        (link.prey, link.consumer)
        for link in eligible_food_links(registry, habitat, guild_table=guild_table)
    }


def _config(size=None, **overrides):
    if size is not None:
        overrides.setdefault("min_species", size)
        overrides.setdefault("max_species", size)
    return FoodWebConfig(**overrides)


class FoodWebRuleTests(unittest.TestCase):
    def test_default_guild_table_covers_readme_behavior_system(self) -> None:
        table = default_guild_table()
        self.assertEqual(table.for_behavior("field_producer").key, "field_producer")
        self.assertEqual(table.for_behavior("grazer").prey_roles, (ROLE_PRODUCER,))
        self.assertEqual(table.for_behavior("predator").prey_guilds, ("grazer",))
        self.assertEqual(table.for_behavior("flock").prey_roles, (ROLE_PRODUCER,))
        self.assertIsNone(table.for_behavior("unknown_behavior"))

    def test_habitat_filters_terrain_and_field_bands(self) -> None:
        region = _region(1, 2)
        habitat = RegionHabitat(terrains=("grass",), fields={"humidity": 0.8})
        good = _producer(
            "good_grass",
            habitat=_habitat(
                terrains=("grass",),
                bands=(FieldBand("humidity", 0.6, 1.0, softness=0.05),),
            ),
        )
        dry = _producer(
            "dry_grass",
            habitat=_habitat(bands=(FieldBand("humidity", 0.0, 0.3, softness=0.05),)),
        )
        ocean = _producer("ocean_algae", habitat=_habitat(terrains=("ocean",)))
        registry = _registry((good, dry, ocean))
        web = sample_food_web(
            registry,
            region,
            habitat,
            _rng(region),
            config=_config(3),
        )
        self.assertEqual(web.species, ("good_grass",))

        missing_field = _producer(
            "thirsty_grass",
            habitat=_habitat(bands=(FieldBand("temperature", 0.0, 1.0, softness=0.1),)),
        )
        with self.assertRaises(ValueError):
            sample_food_web(
                _registry((missing_field,)),
                region,
                RegionHabitat(terrains=("grass",)),
                _rng(region),
            )

    def test_diet_tags_and_explicit_species_make_links(self) -> None:
        grass = _producer("grass", food_tags=("grass",))
        berries = _producer("berries", food_tags=("berries",))
        rabbit = _consumer("rabbit", diet_tags=("grass",), food_tags=("rabbit",))
        fox = _consumer(
            "fox",
            behavior="predator",
            diet_tags=("berries",),
            diet_species=("rabbit",),
            food_tags=("fox",),
            mass=5.0,
        )
        registry = _registry((grass, berries, rabbit, fox))
        habitat = RegionHabitat()
        self.assertEqual(
            _eligible_pairs(registry, habitat),
            {("grass", "rabbit"), ("rabbit", "fox")},
        )
        web = sample_food_web(
            registry,
            _region(),
            habitat,
            _rng(_region()),
            config=_config(4, link_probability=1.0),
        )
        self.assertEqual(set(web.species), {"grass", "berries", "rabbit", "fox"})
        self.assertEqual(_pairs(web), {("grass", "rabbit"), ("rabbit", "fox")})

    def test_self_links_are_forbidden(self) -> None:
        omnivore = _behavior("omnivore", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,))
        table = GuildTable(
            (
                GuildRule(
                    "omnivore",
                    "Omnivore",
                    ("omnivore",),
                    prey_roles=(ROLE_CONSUMER,),
                ),
            )
        )
        a = _consumer(
            "a", behavior="omnivore", diet_tags=("prey",), food_tags=("prey",)
        )
        b = _consumer(
            "b", behavior="omnivore", diet_tags=("prey",), food_tags=("prey",)
        )
        registry = _registry((a, b), behavior_specs=(omnivore,))
        self.assertEqual(
            _eligible_pairs(registry, RegionHabitat(), table),
            {("a", "b"), ("b", "a")},
        )
        with self.assertRaises(ValueError):
            FoodLink("a", "a")

    def test_mass_ratio_forbids_oversized_prey(self) -> None:
        grass = _producer("grass", food_tags=("grass",), mass=0.1)
        small = _consumer(
            "small_rabbit",
            diet_tags=("grass",),
            food_tags=("rabbit",),
            mass=2.0,
        )
        big = _consumer(
            "big_rabbit",
            diet_tags=("grass",),
            food_tags=("rabbit",),
            mass=20.0,
        )
        fox = _consumer(
            "fox",
            behavior="predator",
            diet_tags=("rabbit",),
            food_tags=("fox",),
            mass=5.0,
        )
        registry = _registry((grass, small, big, fox))
        pairs = _eligible_pairs(registry, RegionHabitat())
        self.assertEqual(
            pairs,
            {
                ("grass", "small_rabbit"),
                ("grass", "big_rabbit"),
                ("small_rabbit", "fox"),
            },
        )
        self.assertNotIn(("big_rabbit", "fox"), pairs)

    def test_habitat_overlap_forbids_links(self) -> None:
        wet_grass = _producer(
            "wet_grass",
            food_tags=("grass",),
            habitat=_habitat(terrains=("wetland",)),
        )
        dry_grass = _producer(
            "dry_grass",
            food_tags=("grass",),
            habitat=_habitat(terrains=("grass",)),
        )
        rabbit = _consumer(
            "rabbit",
            diet_tags=("grass",),
            habitat=_habitat(terrains=("grass",)),
        )
        registry = _registry((wet_grass, dry_grass, rabbit))
        habitat = RegionHabitat(terrains=("grass", "wetland"))
        self.assertEqual(
            _eligible_pairs(registry, habitat),
            {("dry_grass", "rabbit")},
        )

    def test_guild_foraging_mode_forbids_wrong_role_links(self) -> None:
        grass = _producer("grass", food_tags=("grass",))
        rabbit = _consumer(
            "rabbit",
            diet_tags=("grass", "meat"),
            food_tags=("meat",),
        )
        mouse = _consumer(
            "mouse",
            diet_tags=("grass",),
            food_tags=("meat",),
        )
        registry = _registry((grass, rabbit, mouse))
        pairs = _eligible_pairs(registry, RegionHabitat())
        self.assertEqual(pairs, {("grass", "rabbit"), ("grass", "mouse")})
        self.assertNotIn(("mouse", "rabbit"), pairs)
        self.assertNotIn(("rabbit", "mouse"), pairs)

    def test_bird_guild_is_independent_of_rabbit_fox_chain(self) -> None:
        grass = _producer("grass", food_tags=("grass",))
        seeds = _producer("seeds", food_tags=("seeds",), mass=0.01)
        rabbit = _consumer("rabbit", diet_tags=("grass",), food_tags=("rabbit",))
        fox = _consumer(
            "fox",
            behavior="predator",
            diet_tags=("rabbit", "bird", "seeds"),
            food_tags=("fox",),
            mass=5.0,
        )
        bird = _consumer(
            "bird",
            behavior="flock",
            diet_tags=("seeds", "rabbit"),
            food_tags=("bird",),
            mass=0.05,
        )
        registry = _registry((grass, seeds, rabbit, fox, bird))
        habitat = RegionHabitat()
        self.assertEqual(
            _eligible_pairs(registry, habitat),
            {
                ("grass", "rabbit"),
                ("seeds", "bird"),
                ("rabbit", "fox"),
            },
        )
        web = sample_food_web(
            registry,
            _region(),
            habitat,
            _rng(_region()),
            config=_config(5, link_probability=1.0),
        )
        self.assertEqual(
            _pairs(web),
            {
                ("grass", "rabbit"),
                ("seeds", "bird"),
                ("rabbit", "fox"),
            },
        )


class FoodWebSamplingTests(unittest.TestCase):
    def test_consumers_without_food_are_removed_to_a_fixed_point(self) -> None:
        grass = _producer(
            "grass",
            food_tags=("grass",),
            habitat=_habitat(terrains=("wetland",)),
        )
        bunny = _consumer("bunny", diet_tags=("grass",), food_tags=("bunny",))
        fox = _consumer(
            "fox",
            behavior="predator",
            diet_species=("bunny",),
            food_tags=("fox",),
            mass=5.0,
        )
        registry = _registry((grass, bunny, fox))
        region = _region()

        # Grass is filtered out by the region habitat: bunny loses its food,
        # then fox loses bunny, so the fixed point is empty.
        web = sample_food_web(
            registry,
            region,
            RegionHabitat(terrains=("grass",)),
            _rng(region),
            config=_config(2),
        )
        self.assertEqual(web.species, ())
        self.assertEqual(web.links, ())

        # With wetland present the whole chain survives.
        habitat = RegionHabitat(terrains=("grass", "wetland"))
        web = sample_food_web(
            registry,
            region,
            habitat,
            _rng(region),
            config=_config(3, link_probability=1.0),
        )
        self.assertEqual(set(web.species), {"grass", "bunny", "fox"})
        self.assertEqual(_pairs(web), {("grass", "bunny"), ("bunny", "fox")})

    def test_sampler_links_are_always_acyclic(self) -> None:
        with self.assertRaises(ValueError):
            FoodWeb(
                species=("a", "b"),
                links=(FoodLink("a", "b"), FoodLink("b", "a")),
            )
        with self.assertRaises(ValueError):
            FoodWeb(
                species=("a", "b"),
                links=(FoodLink("a", "b"), FoodLink("a", "b")),
            )

        omnivore = _behavior("omnivore", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,))
        table = GuildTable(
            (
                GuildRule(
                    "omnivore",
                    "Omnivore",
                    ("omnivore",),
                    prey_roles=(ROLE_CONSUMER,),
                ),
            )
        )
        a = _consumer(
            "a", behavior="omnivore", diet_tags=("prey",), food_tags=("prey",)
        )
        b = _consumer(
            "b", behavior="omnivore", diet_tags=("prey",), food_tags=("prey",)
        )
        registry = _registry((a, b), behavior_specs=(omnivore,))
        web = sample_food_web(
            registry,
            _region(),
            RegionHabitat(),
            _rng(_region()),
            guild_table=table,
            config=_config(2, link_probability=1.0),
        )
        # Mutual predation cannot keep both consumers once a cycle edge is
        # rejected, so the fixed point removes both.
        self.assertEqual(web.species, ())
        self.assertEqual(web.links, ())

    def test_sampling_is_deterministic_weighted_and_target_sized(self) -> None:
        specs = tuple(
            _producer(f"p{index:02d}", food_tags=(f"p{index:02d}",))
            for index in range(12)
        )
        registry = _registry(specs)
        empty = RegionHabitat()
        region = _region()

        first = sample_food_web(registry, region, empty, _rng(region))
        second = sample_food_web(registry, region, empty, _rng(region))
        self.assertEqual(first, second)
        self.assertTrue(4 <= len(first.species) <= 8)
        self.assertEqual(first.links, ())
        self.assertEqual(set(first.guilds.values()), {"field_producer"})

        # Registry module order must not change the sampled region.
        reordered = _registry(tuple(reversed(specs)))
        third = sample_food_web(reordered, region, empty, _rng(region))
        self.assertEqual(first, third)

        config_small = FoodWebConfig(min_species=2, max_species=3)
        small = sample_food_web(
            registry, region, empty, _rng(region), config=config_small
        )
        self.assertTrue(2 <= len(small.species) <= 3)
        exact = sample_food_web(
            registry,
            region,
            empty,
            _rng(region),
            config=_config(2),
        )
        self.assertEqual(len(exact.species), 2)

        # Different regions can produce different pools.
        payloads = set()
        for index in range(6):
            other = _region(index, 0)
            web = sample_food_web(registry, other, empty, _rng(other))
            payloads.add(json.dumps(web.to_payload(), sort_keys=True))
        self.assertGreater(len(payloads), 1)

        # Weight overrides steer sampling; zero-weight species are excluded.
        weights = {spec.key: (1.0 if spec.key == "p07" else 0.0) for spec in specs}
        weighted = sample_food_web(
            registry,
            region,
            empty,
            _rng(region),
            config=_config(1, species_weights=weights),
        )
        self.assertEqual(weighted.species, ("p07",))

    def test_edge_probability_and_guild_edge_weight(self) -> None:
        producers = tuple(
            _producer(f"p{index}", food_tags=(f"p{index}",)) for index in range(8)
        )
        rabbit = _consumer("rabbit", diet_tags=tuple(f"p{index}" for index in range(8)))
        registry = _registry(producers + (rabbit,))
        habitat = RegionHabitat()
        region = _region()
        allowed = sample_food_web(
            registry,
            region,
            habitat,
            _rng(region),
            config=_config(9, link_probability=1.0),
        )
        self.assertEqual(len(allowed.links), 8)

        low_table = GuildTable(
            tuple(
                replace(rule, edge_weight=0.1) if rule.key == "grazer" else rule
                for rule in DEFAULT_GUILD_RULES
            )
        )
        sparse = sample_food_web(
            registry,
            region,
            habitat,
            _rng(region),
            guild_table=low_table,
            config=_config(9, link_probability=1.0),
        )
        sparse_again = sample_food_web(
            registry,
            region,
            habitat,
            _rng(region),
            guild_table=low_table,
            config=_config(9, link_probability=1.0),
        )
        self.assertEqual(sparse, sparse_again)
        self.assertTrue(1 <= len(sparse.links) < len(allowed.links))

    def test_structure_and_decomposer_are_excluded(self) -> None:
        grass = _producer("grass", food_tags=("grass",))
        rabbit = _consumer("rabbit", diet_tags=("grass",), food_tags=("rabbit",))
        rock = _structure("rock", food_tags=("grass",))
        mushroom = _decomposer("mushroom", food_tags=("grass",))
        registry = _registry((grass, rabbit, rock, mushroom))
        habitat = RegionHabitat()
        self.assertEqual(
            _eligible_pairs(registry, habitat),
            {("grass", "rabbit")},
        )
        web = sample_food_web(
            registry,
            _region(),
            habitat,
            _rng(_region()),
            config=_config(2, link_probability=1.0),
        )
        self.assertEqual(set(web.species), {"grass", "rabbit"})
        self.assertEqual(_pairs(web), {("grass", "rabbit")})

    def test_new_species_and_custom_guild_need_no_engine_changes(self) -> None:
        grass = _producer("grass", food_tags=("grass",))
        rabbit = _consumer("rabbit", diet_tags=("grass",), food_tags=("rabbit",))
        clover = _producer("clover", food_tags=("clover",), mass=0.01)
        mouse = _consumer(
            "field_mouse",
            diet_tags=("clover",),
            food_tags=("mouse",),
            mass=0.5,
        )
        nectar_behavior = _behavior(
            "nectar_feeder", (ROLE_CONSUMER,), (REPRESENTATION_AGENT,)
        )
        butterfly = _consumer(
            "butterfly",
            behavior="nectar_feeder",
            diet_tags=("clover",),
            food_tags=("butterfly",),
            mass=0.05,
        )
        nectar_rule = GuildRule(
            "nectar_feeder",
            "Nectar feeder",
            ("nectar_feeder",),
            prey_roles=(ROLE_PRODUCER,),
            max_prey_mass_ratio=2.0,
        )
        table = GuildTable(DEFAULT_GUILD_RULES + (nectar_rule,))
        registry = _registry(
            (grass, rabbit, clover, mouse, butterfly),
            behavior_specs=_STANDARD_BEHAVIORS + (nectar_behavior,),
        )
        web = sample_food_web(
            registry,
            _region(),
            RegionHabitat(),
            _rng(_region()),
            guild_table=table,
            config=_config(5, link_probability=1.0),
        )
        self.assertEqual(
            set(web.species),
            {"grass", "rabbit", "clover", "field_mouse", "butterfly"},
        )
        self.assertEqual(
            _pairs(web),
            {
                ("grass", "rabbit"),
                ("clover", "field_mouse"),
                ("clover", "butterfly"),
            },
        )
        self.assertEqual(web.guilds["butterfly"], "nectar_feeder")


class FoodWebSerializationTests(unittest.TestCase):
    def _chain_web(self):
        grass = _producer("grass", food_tags=("grass",))
        rabbit = _consumer("rabbit", diet_tags=("grass",), food_tags=("rabbit",))
        fox = _consumer(
            "fox",
            behavior="predator",
            diet_tags=("rabbit",),
            food_tags=("fox",),
            mass=5.0,
        )
        registry = _registry((grass, rabbit, fox))
        return sample_food_web(
            registry,
            _region(),
            RegionHabitat(),
            _rng(_region()),
            config=_config(3, link_probability=1.0),
        )

    def test_payload_round_trip_and_json_compatibility(self) -> None:
        web = self._chain_web()
        payload = web.to_payload()
        self.assertEqual(payload["version"], FOOD_WEB_PAYLOAD_VERSION)
        self.assertEqual(payload["species"], list(web.species))
        self.assertEqual(
            payload["links"],
            [{"prey": link.prey, "consumer": link.consumer} for link in web.links],
        )
        self.assertEqual(payload["guilds"], dict(web.guilds))
        self.assertEqual(json.loads(json.dumps(payload)), payload)
        self.assertEqual(FoodWeb.from_payload(payload), web)
        self.assertEqual(FoodWeb.from_payload(json.loads(json.dumps(payload))), web)

    def test_loading_a_stored_web_does_not_resample(self) -> None:
        web = self._chain_web()
        payload = web.to_payload()
        # A later registry can contain many more modules; the stored payload
        # still loads unchanged because loading is self-contained.
        extra = _producer("later_species", food_tags=("later",))
        registry = _registry(
            (
                _producer("grass", food_tags=("grass",)),
                _consumer(
                    "rabbit",
                    diet_tags=("grass",),
                    food_tags=("rabbit",),
                ),
                _consumer(
                    "fox",
                    behavior="predator",
                    diet_tags=("rabbit",),
                    food_tags=("fox",),
                    mass=5.0,
                ),
                extra,
            )
        )
        self.assertEqual(len(registry.species), 4)
        self.assertEqual(FoodWeb.from_payload(payload), web)

    def test_invalid_payloads_are_rejected(self) -> None:
        web = self._chain_web()
        payload = web.to_payload()
        with self.assertRaises(TypeError):
            FoodWeb.from_payload([])
        bad_version = dict(payload, version=FOOD_WEB_PAYLOAD_VERSION + 1)
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(bad_version)
        missing_species = dict(payload)
        del missing_species["species"]
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(missing_species)
        missing_links = dict(payload)
        del missing_links["links"]
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(missing_links)
        dangling = dict(
            payload,
            links=[{"prey": "missing", "consumer": "rabbit"}],
        )
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(dangling)
        cyclic = dict(
            payload,
            species=["a", "b"],
            links=[
                {"prey": "a", "consumer": "b"},
                {"prey": "b", "consumer": "a"},
            ],
            guilds={},
        )
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(cyclic)
        self_link = dict(
            payload,
            species=["a"],
            links=[{"prey": "a", "consumer": "a"}],
            guilds={},
        )
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(self_link)
        bad_guild = dict(payload, guilds={"missing": "grazer"})
        with self.assertRaises(ValueError):
            FoodWeb.from_payload(bad_guild)
        malformed_link = dict(payload, links=["not a mapping"])
        with self.assertRaises(TypeError):
            FoodWeb.from_payload(malformed_link)


class FoodWebValidationTests(unittest.TestCase):
    def test_guild_rule_and_table_validation(self) -> None:
        with self.assertRaises(ValueError):
            GuildRule(
                "bad_guild",
                "Bad Guild",
                ("bad",),
                prey_roles=(ROLE_STRUCTURE,),
            )
        with self.assertRaises(ValueError):
            GuildRule(
                "bad_mass",
                "Bad Mass",
                ("bad",),
                min_prey_mass_ratio=2.0,
                max_prey_mass_ratio=1.0,
            )
        with self.assertRaises(ValueError):
            GuildRule("bad_weight", "Bad Weight", ("bad",), sampling_weight=0.0)
        first = GuildRule("one", "One", ("shared",))
        second = GuildRule("two", "Two", ("shared",))
        with self.assertRaises(ValueError):
            GuildTable((first, second))
        with self.assertRaises(ValueError):
            GuildTable(
                (
                    GuildRule(
                        "needs_missing",
                        "Needs Missing",
                        ("x",),
                        prey_guilds=("missing",),
                    ),
                )
            )
        with self.assertRaises(ValueError):
            default_guild_table().get("missing")
        with self.assertRaises(ValueError):
            default_guild_table().resolve("missing")

    def test_region_habitat_and_config_validation(self) -> None:
        with self.assertRaises(ValueError):
            RegionHabitat(terrains=("Grass",))
        with self.assertRaises(TypeError):
            RegionHabitat(fields=[])
        with self.assertRaises(ValueError):
            RegionHabitat(fields={"humidity": math.nan})
        with self.assertRaises(ValueError):
            FoodWebConfig(min_species=0)
        with self.assertRaises(ValueError):
            FoodWebConfig(min_species=3, max_species=2)
        with self.assertRaises(ValueError):
            FoodWebConfig(link_probability=0.0)
        with self.assertRaises(ValueError):
            FoodWebConfig(link_probability=1.1)
        with self.assertRaises(ValueError):
            FoodWebConfig(species_weights={"grass": -1.0})

    def test_sampler_requires_matching_region_and_types(self) -> None:
        grass = _producer("grass", food_tags=("grass",))
        registry = _registry((grass,))
        habitat = RegionHabitat()
        region = _region()
        other_region = _region(1, 0)
        with self.assertRaises(ValueError):
            sample_food_web(registry, region, habitat, _rng(other_region))
        with self.assertRaises(TypeError):
            sample_food_web("registry", region, habitat, _rng(region))
        with self.assertRaises(TypeError):
            sample_food_web(registry, region, habitat, "random")


if __name__ == "__main__":
    unittest.main()
