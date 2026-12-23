"""Regional species-pool sampling and v1 food-web construction (P4).

This module is deliberately pure: it takes an :class:`EcologyRegistry`, a
regional habitat sample and a :class:`RegionRandom`, and returns a sampled
regional species pool plus its acyclic food links.  It does not integrate with
the world, simulate populations or mutate existing region state.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TypeVar

from .core.region import RegionKey, RegionRandom
from .core.registry import EcologyRegistry
from .core.spec import (
    ROLE_CONSUMER,
    ROLE_PRODUCER,
    SpeciesSpec,
)

_T = TypeVar("_T")

FOOD_WEB_PAYLOAD_VERSION = 1
FOODWEB_SAMPLER_VERSION = 1

_PARTICIPATING_ROLES = (ROLE_PRODUCER, ROLE_CONSUMER)
_PREY_ROLES = (ROLE_PRODUCER, ROLE_CONSUMER)


def _validate_key(value: object, label: str) -> str:
    if not isinstance(value, str) or value == "":
        raise ValueError(f"{label} must be a non-empty string")
    if not value.isascii() or not value[0].islower():
        raise ValueError(f"{label} must start with a lowercase ASCII letter")
    if any(not (ch.islower() or ch.isdigit() or ch == "_") for ch in value):
        raise ValueError(f"{label} may contain only lowercase letters, digits and '_'")
    return value


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _nonnegative_number(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if number < 0.0:
        raise ValueError(f"{label} must be non-negative")
    return number


def _positive_number(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if number <= 0.0:
        raise ValueError(f"{label} must be positive")
    return number


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if value < 1:
        raise ValueError(f"{label} must be at least 1")
    return value


def _probability(value: object, label: str) -> float:
    number = _finite_number(value, label)
    if not 0.0 < number <= 1.0:
        raise ValueError(f"{label} must be between 0 (exclusive) and 1")
    return number


def _sequence(value: object, label: str) -> tuple[object, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"{label} must be a sequence")
    return tuple(value)


def _key_tuple(value: object, label: str) -> tuple[str, ...]:
    items = _sequence(value, label)
    result: list[str] = []
    for item in items:
        result.append(_validate_key(item, f"{label} entry"))
    if len(set(result)) != len(result):
        raise ValueError(f"{label} must not contain duplicates")
    return tuple(result)


def _materialize(items: Iterable[_T], label: str) -> tuple[_T, ...]:
    if isinstance(items, (str, bytes)):
        raise TypeError(f"{label} must be an iterable, not a string")
    try:
        return tuple(items)
    except TypeError as error:
        raise TypeError(f"{label} must be an iterable") from error


def _stream(name: str) -> str:
    return f"foodweb-v{FOODWEB_SAMPLER_VERSION}:{name}"


@dataclass(frozen=True, slots=True)
class GuildRule:
    """Data-driven foraging rules for one guild.

    Species are assigned to guilds by their behavior key.  A link from prey to
    consumer is allowed only when the prey's role/guild and mass ratio fit the
    consumer's guild rule, in addition to diet/habitat checks.  The producer
    guilds carry no prey roles; consumers need a guild with suitable prey
    roles to retain any links.
    """

    key: str
    name: str
    behaviors: tuple[str, ...]
    prey_roles: tuple[str, ...] = ()
    prey_guilds: tuple[str, ...] = ()
    min_prey_mass_ratio: float = 0.0
    max_prey_mass_ratio: float = 2.0
    sampling_weight: float = 1.0
    edge_weight: float = 1.0

    def __post_init__(self) -> None:
        key = _validate_key(self.key, "guild key")
        name = _validate_name(self.name, f"guild {key!r} name")
        behaviors = _key_tuple(self.behaviors, f"guild {key!r} behaviors")
        if not behaviors:
            raise ValueError(f"guild {key!r} must map at least one behavior")
        prey_roles = _key_tuple(self.prey_roles, f"guild {key!r} prey_roles")
        for role in prey_roles:
            if role not in _PREY_ROLES:
                raise ValueError(
                    f"guild {key!r} prey_roles may only contain {_PREY_ROLES}"
                )
        prey_guilds = _key_tuple(self.prey_guilds, f"guild {key!r} prey_guilds")
        min_ratio = _nonnegative_number(
            self.min_prey_mass_ratio, f"guild {key!r} min_prey_mass_ratio"
        )
        max_ratio = _positive_number(
            self.max_prey_mass_ratio, f"guild {key!r} max_prey_mass_ratio"
        )
        if min_ratio > max_ratio:
            raise ValueError(
                f"guild {key!r} min_prey_mass_ratio must not exceed max_prey_mass_ratio"
            )
        sampling_weight = _positive_number(
            self.sampling_weight, f"guild {key!r} sampling_weight"
        )
        edge_weight = _positive_number(self.edge_weight, f"guild {key!r} edge_weight")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "behaviors", behaviors)
        object.__setattr__(self, "prey_roles", prey_roles)
        object.__setattr__(self, "prey_guilds", prey_guilds)
        object.__setattr__(self, "min_prey_mass_ratio", min_ratio)
        object.__setattr__(self, "max_prey_mass_ratio", max_ratio)
        object.__setattr__(self, "sampling_weight", sampling_weight)
        object.__setattr__(self, "edge_weight", edge_weight)


DEFAULT_GUILD_RULES = (
    GuildRule(
        key="field_producer",
        name="Field producer",
        behaviors=("field_producer",),
    ),
    GuildRule(
        key="sessile_producer",
        name="Sessile producer",
        behaviors=("sessile_producer",),
    ),
    GuildRule(
        key="structure",
        name="Structure",
        behaviors=("structure",),
    ),
    GuildRule(
        key="grazer",
        name="Grazer",
        behaviors=("grazer",),
        prey_roles=(ROLE_PRODUCER,),
        max_prey_mass_ratio=1.0,
    ),
    GuildRule(
        key="predator",
        name="Predator",
        behaviors=("predator",),
        prey_roles=(ROLE_CONSUMER,),
        prey_guilds=("grazer",),
        max_prey_mass_ratio=2.0,
    ),
    GuildRule(
        key="flock",
        name="Flock",
        behaviors=("flock",),
        prey_roles=(ROLE_PRODUCER,),
        max_prey_mass_ratio=1.0,
    ),
)


class GuildTable:
    """Immutable behavior-to-guild rule table."""

    __slots__ = ("_guilds", "_by_key", "_by_behavior")

    def __init__(self, guilds: Iterable[GuildRule]) -> None:
        items = _materialize(guilds, "guilds")
        by_key: dict[str, GuildRule] = {}
        by_behavior: dict[str, GuildRule] = {}
        for guild in items:
            if not isinstance(guild, GuildRule):
                raise TypeError("guilds entries must be GuildRule")
            if guild.key in by_key:
                raise ValueError(f"duplicate guild key {guild.key!r}")
            by_key[guild.key] = guild
            for behavior in guild.behaviors:
                if behavior in by_behavior:
                    raise ValueError(
                        f"behavior {behavior!r} is mapped to multiple guilds"
                    )
                by_behavior[behavior] = guild
        for guild in items:
            for prey_guild in guild.prey_guilds:
                if prey_guild not in by_key:
                    raise ValueError(
                        f"guild {guild.key!r} references unknown prey guild "
                        f"{prey_guild!r}"
                    )
        self._guilds = items
        self._by_key = by_key
        self._by_behavior = by_behavior

    @property
    def guilds(self) -> tuple[GuildRule, ...]:
        return self._guilds

    def get(self, key: str) -> GuildRule:
        if not isinstance(key, str) or key not in self._by_key:
            raise ValueError(f"unknown guild key {key!r}")
        return self._by_key[key]

    def for_behavior(self, behavior: str) -> GuildRule | None:
        if not isinstance(behavior, str):
            raise TypeError("behavior key must be a string")
        return self._by_behavior.get(behavior)

    def resolve(self, behavior: str) -> GuildRule:
        guild = self.for_behavior(behavior)
        if guild is None:
            raise ValueError(f"behavior {behavior!r} has no guild rule")
        return guild


DEFAULT_GUILD_TABLE = GuildTable(DEFAULT_GUILD_RULES)


def default_guild_table() -> GuildTable:
    """Return the default, immutable guild rule table."""
    return DEFAULT_GUILD_TABLE


@dataclass(frozen=True, slots=True)
class RegionHabitat:
    """Regional habitat context used for candidate filtering.

    ``terrains`` lists the terrain keys present in the region.  ``fields``
    maps field names (for example ``humidity``) to regional sample values;
    species :class:`HabitatRule` bands are evaluated against these values.
    """

    terrains: tuple[str, ...] = ()
    fields: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        terrains = _key_tuple(self.terrains, "habitat terrains")
        if not isinstance(self.fields, Mapping):
            raise TypeError("habitat fields must be a mapping")
        fields: dict[str, float] = {}
        for name, value in self.fields.items():
            field_name = _validate_key(name, "habitat field name")
            fields[field_name] = _finite_number(value, f"habitat field {field_name!r}")
        object.__setattr__(self, "terrains", terrains)
        object.__setattr__(self, "fields", MappingProxyType(fields))


@dataclass(frozen=True, slots=True)
class FoodLink:
    """One directed trophic link; energy flows from ``prey`` to ``consumer``."""

    prey: str
    consumer: str

    def __post_init__(self) -> None:
        prey = _validate_key(self.prey, "food link prey")
        consumer = _validate_key(self.consumer, "food link consumer")
        if prey == consumer:
            raise ValueError("a species must not consume itself")
        object.__setattr__(self, "prey", prey)
        object.__setattr__(self, "consumer", consumer)


def _is_acyclic(species: Sequence[str], links: Sequence[FoodLink]) -> bool:
    adjacency: dict[str, list[str]] = {key: [] for key in species}
    for link in links:
        adjacency[link.prey].append(link.consumer)
    state = {key: 0 for key in species}

    def visit(node: str) -> bool:
        state[node] = 1
        for next_node in adjacency[node]:
            if state[next_node] == 1:
                return False
            if state[next_node] == 0 and not visit(next_node):
                return False
        state[node] = 2
        return True

    return all(state[key] != 0 or visit(key) for key in species)


@dataclass(frozen=True, slots=True)
class FoodWeb:
    """A sampled regional species pool and its acyclic food links."""

    species: tuple[str, ...]
    links: tuple[FoodLink, ...]
    guilds: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        species = tuple(sorted(_key_tuple(self.species, "food web species")))
        species_set = set(species)
        links_raw = _sequence(self.links, "food web links")
        links: list[FoodLink] = []
        seen: set[tuple[str, str]] = set()
        for link in links_raw:
            if not isinstance(link, FoodLink):
                raise TypeError("food web links entries must be FoodLink")
            if link.prey not in species_set:
                raise ValueError(
                    f"food link prey {link.prey!r} is not in the species pool"
                )
            if link.consumer not in species_set:
                raise ValueError(
                    f"food link consumer {link.consumer!r} is not in the species pool"
                )
            pair = (link.prey, link.consumer)
            if pair in seen:
                raise ValueError(f"duplicate food link {pair!r}")
            seen.add(pair)
            links.append(link)
        links.sort(key=lambda link: (link.prey, link.consumer))
        if not _is_acyclic(species, links):
            raise ValueError("food web must be acyclic (DAG)")
        if not isinstance(self.guilds, Mapping):
            raise TypeError("food web guilds must be a mapping")
        guilds: dict[str, str] = {}
        for species_key, guild_key in self.guilds.items():
            species_key = _validate_key(species_key, "guild mapping species key")
            if species_key not in species_set:
                raise ValueError(
                    f"guild mapping refers to unknown species {species_key!r}"
                )
            guilds[species_key] = _validate_key(
                guild_key, f"guild for species {species_key!r}"
            )
        object.__setattr__(self, "species", species)
        object.__setattr__(self, "links", tuple(links))
        object.__setattr__(self, "guilds", MappingProxyType(guilds))

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-friendly, versioned payload for region persistence."""
        return {
            "version": FOOD_WEB_PAYLOAD_VERSION,
            "species": list(self.species),
            "links": [
                {"prey": link.prey, "consumer": link.consumer} for link in self.links
            ],
            "guilds": {
                key: self.guilds[key] for key in self.species if key in self.guilds
            },
        }

    @classmethod
    def from_payload(cls, payload: object) -> "FoodWeb":
        """Load a previously sampled web without resampling it."""
        if not isinstance(payload, Mapping):
            raise TypeError("food web payload must be a mapping")
        version = payload.get("version")
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != FOOD_WEB_PAYLOAD_VERSION
        ):
            raise ValueError(f"unsupported food web payload version {version!r}")
        for key in ("species", "links", "guilds"):
            if key not in payload:
                raise ValueError(f"food web payload is missing {key}")
        species_raw = payload.get("species")
        if species_raw is None:
            raise ValueError("food web payload is missing species")
        species = _sequence(species_raw, "food web payload species")
        links_raw = payload.get("links")
        if links_raw is None:
            raise ValueError("food web payload is missing links")
        links_entries = _sequence(links_raw, "food web payload links")
        links: list[FoodLink] = []
        for entry in links_entries:
            if not isinstance(entry, Mapping):
                raise TypeError("food web payload links entries must be mappings")
            if "prey" not in entry or "consumer" not in entry:
                raise ValueError(
                    "food web payload links entries need prey and consumer"
                )
            links.append(FoodLink(entry["prey"], entry["consumer"]))
        guilds_raw = payload["guilds"]
        return cls(
            species=tuple(species),
            links=tuple(links),
            guilds=guilds_raw,
        )


@dataclass(frozen=True, slots=True)
class FoodWebConfig:
    """Tunable sampling weights and target community size."""

    min_species: int = 4
    max_species: int = 8
    link_probability: float = 0.85
    species_weights: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        min_species = _positive_int(self.min_species, "min_species")
        max_species = _positive_int(self.max_species, "max_species")
        if min_species > max_species:
            raise ValueError("min_species must not exceed max_species")
        link_probability = _probability(self.link_probability, "link_probability")
        if not isinstance(self.species_weights, Mapping):
            raise TypeError("species_weights must be a mapping")
        weights: dict[str, float] = {}
        for key, value in self.species_weights.items():
            species_key = _validate_key(key, "species_weights key")
            weights[species_key] = _nonnegative_number(
                value, f"species weight for {species_key!r}"
            )
        object.__setattr__(self, "min_species", min_species)
        object.__setattr__(self, "max_species", max_species)
        object.__setattr__(self, "link_probability", link_probability)
        object.__setattr__(self, "species_weights", MappingProxyType(weights))


@dataclass(frozen=True, slots=True)
class _LocalSpecies:
    spec: SpeciesSpec
    guild: GuildRule
    suitability: float


@dataclass(frozen=True, slots=True)
class _LinkOption:
    link: FoodLink
    weight: float


@dataclass(frozen=True, slots=True)
class _LinkGroup:
    propensity: float
    options: tuple[_LinkOption, ...]


def _habitat_suitability(spec: SpeciesSpec, habitat: RegionHabitat) -> float:
    rule = spec.habitat
    if rule.terrains and not any(
        terrain in habitat.terrains for terrain in rule.terrains
    ):
        return 0.0
    value = 1.0
    for band in rule.field_bands:
        if band.field not in habitat.fields:
            raise ValueError(
                f"region habitat is missing field {band.field!r} required by "
                f"species {spec.key!r}"
            )
        value *= band.membership(habitat.fields[band.field])
        if value <= 0.0:
            return 0.0
    return value


def _field_support(rule_bands: tuple, field_name: str) -> tuple[float, float]:
    bands = [band for band in rule_bands if band.field == field_name]
    low = max(band.minimum - band.softness for band in bands)
    high = min(band.maximum + band.softness for band in bands)
    return low, high


def _habitats_overlap(consumer: SpeciesSpec, prey: SpeciesSpec) -> bool:
    consumer_rule = consumer.habitat
    prey_rule = prey.habitat
    if (
        consumer_rule.terrains
        and prey_rule.terrains
        and not set(consumer_rule.terrains) & set(prey_rule.terrains)
    ):
        return False
    consumer_fields = {band.field for band in consumer_rule.field_bands}
    prey_fields = {band.field for band in prey_rule.field_bands}
    for field_name in consumer_fields & prey_fields:
        low_a, high_a = _field_support(consumer_rule.field_bands, field_name)
        low_b, high_b = _field_support(prey_rule.field_bands, field_name)
        if high_a < low_b or high_b < low_a:
            return False
    return True


def _local_species(
    registry: EcologyRegistry,
    habitat: RegionHabitat,
    guild_table: GuildTable,
) -> tuple[_LocalSpecies, ...]:
    if not isinstance(registry, EcologyRegistry):
        raise TypeError("registry must be an EcologyRegistry")
    if not isinstance(habitat, RegionHabitat):
        raise TypeError("habitat must be a RegionHabitat")
    if not isinstance(guild_table, GuildTable):
        raise TypeError("guild_table must be a GuildTable")
    result: list[_LocalSpecies] = []
    for spec in sorted(registry.species_specs, key=lambda item: item.key):
        if spec.role not in _PARTICIPATING_ROLES:
            continue
        guild = guild_table.for_behavior(spec.behavior)
        if guild is None:
            raise ValueError(
                f"species {spec.key!r} behavior {spec.behavior!r} has no guild rule"
            )
        suitability = _habitat_suitability(spec, habitat)
        if suitability > 0.0:
            result.append(_LocalSpecies(spec, guild, suitability))
    return tuple(result)


def _link_signals(consumer: _LocalSpecies, prey: _LocalSpecies) -> int:
    consumer_spec = consumer.spec
    prey_spec = prey.spec
    if consumer_spec.role != ROLE_CONSUMER:
        return 0
    if prey_spec.key == consumer_spec.key:
        return 0
    guild = consumer.guild
    if prey_spec.role not in guild.prey_roles:
        return 0
    if guild.prey_guilds and prey.guild.key not in guild.prey_guilds:
        return 0
    mass_ratio = prey_spec.mass / consumer_spec.mass
    if not (guild.min_prey_mass_ratio <= mass_ratio <= guild.max_prey_mass_ratio):
        return 0
    if not _habitats_overlap(consumer_spec, prey_spec):
        return 0
    explicit = 1 if prey_spec.key in consumer_spec.diet_species else 0
    tag_matches = len(set(consumer_spec.diet_tags) & set(prey_spec.food_tags))
    return explicit + tag_matches


def eligible_food_links(
    registry: EcologyRegistry,
    habitat: RegionHabitat,
    *,
    guild_table: GuildTable | None = None,
) -> tuple[FoodLink, ...]:
    """Return every rule-eligible link before probabilistic sampling.

    This is the inspectable result of habitat filtering, diet declarations,
    mass limits, habitat overlap and guild/foraging rules.
    """
    table = default_guild_table() if guild_table is None else guild_table
    if not isinstance(table, GuildTable):
        raise TypeError("guild_table must be a GuildTable")
    local = _local_species(registry, habitat, table)
    links: list[FoodLink] = []
    for consumer in local:
        if consumer.spec.role != ROLE_CONSUMER:
            continue
        for prey in local:
            if _link_signals(consumer, prey) > 0:
                links.append(FoodLink(prey.spec.key, consumer.spec.key))
    links.sort(key=lambda link: (link.prey, link.consumer))
    return tuple(links)


def _target_size(
    candidate_count: int,
    config: FoodWebConfig,
    random: RegionRandom,
) -> int:
    upper = min(config.max_species, candidate_count)
    lower = min(config.min_species, upper)
    if upper <= lower:
        return lower
    span = upper - lower + 1
    return lower + int(random.unit(_stream("target"), 0) * span)


def _weighted_species(
    candidates: tuple[tuple[_LocalSpecies, float], ...],
    target: int,
    random: RegionRandom,
) -> tuple[str, ...]:
    remaining = {item.spec.key: (item, weight) for item, weight in candidates}
    order = sorted(remaining)
    chosen: list[str] = []
    for step in range(target):
        total = sum(remaining[key][1] for key in order if key in remaining)
        if total <= 0.0:
            break
        pick = random.unit(_stream("species"), step) * total
        cumulative = 0.0
        selected: str | None = None
        for key in order:
            if key not in remaining:
                continue
            cumulative += remaining[key][1]
            if pick < cumulative:
                selected = key
                break
        if selected is None:
            selected = next(key for key in reversed(order) if key in remaining)
        chosen.append(selected)
        del remaining[selected]
    return tuple(chosen)


def _link_options(
    selected: Mapping[str, _LocalSpecies],
) -> dict[str, _LinkGroup]:
    ordered = sorted(selected.values(), key=lambda item: item.spec.key)
    options_by_consumer: dict[str, _LinkGroup] = {}
    for consumer in ordered:
        if consumer.spec.role != ROLE_CONSUMER:
            continue
        options: list[_LinkOption] = []
        for prey in ordered:
            signals = _link_signals(consumer, prey)
            if signals <= 0:
                continue
            options.append(
                _LinkOption(
                    FoodLink(prey.spec.key, consumer.spec.key),
                    float(signals),
                )
            )
        if options:
            options_by_consumer[consumer.spec.key] = _LinkGroup(
                consumer.guild.edge_weight, tuple(options)
            )
    return options_by_consumer


def _weighted_link(options: tuple[_LinkOption, ...], roll: float) -> _LinkOption:
    total = sum(option.weight for option in options)
    pick = roll * total
    cumulative = 0.0
    for option in options:
        cumulative += option.weight
        if pick < cumulative:
            return option
    return options[-1]


def _sample_edges(
    options_by_consumer: Mapping[str, _LinkGroup],
    random: RegionRandom,
    config: FoodWebConfig,
) -> list[FoodLink]:
    sampled: list[FoodLink] = []
    for consumer_index, consumer_key in enumerate(sorted(options_by_consumer)):
        group = options_by_consumer[consumer_key]
        options = group.options
        max_weight = max(option.weight for option in options)
        base_probability = config.link_probability * group.propensity
        chosen: list[FoodLink] = []
        for option_index, option in enumerate(options):
            probability = min(
                1.0,
                base_probability * (option.weight / max_weight),
            )
            roll = random.unit(_stream("link"), consumer_index, option_index)
            if roll < probability:
                chosen.append(option.link)
        if not chosen:
            picked = _weighted_link(
                options,
                random.unit(_stream("link_fallback"), consumer_index),
            )
            chosen.append(picked.link)
        sampled.extend(chosen)
    return sampled


def _reachable(start: str, target: str, adjacency: Mapping[str, set[str]]) -> bool:
    if start == target:
        return True
    stack = [start]
    seen = {start}
    while stack:
        node = stack.pop()
        for next_node in adjacency[node]:
            if next_node == target:
                return True
            if next_node not in seen:
                seen.add(next_node)
                stack.append(next_node)
    return False


def _accept_acyclic(
    sampled: Iterable[FoodLink], species: Iterable[str]
) -> tuple[FoodLink, ...]:
    adjacency: dict[str, set[str]] = {key: set() for key in species}
    accepted: list[FoodLink] = []
    for link in sorted(set(sampled), key=lambda item: (item.consumer, item.prey)):
        if link.prey not in adjacency or link.consumer not in adjacency:
            continue
        if _reachable(link.consumer, link.prey, adjacency):
            continue
        adjacency[link.prey].add(link.consumer)
        accepted.append(link)
    accepted.sort(key=lambda link: (link.prey, link.consumer))
    return tuple(accepted)


def sample_food_web(
    registry: EcologyRegistry,
    region: RegionKey,
    habitat: RegionHabitat,
    random: RegionRandom,
    *,
    guild_table: GuildTable | None = None,
    config: FoodWebConfig | None = None,
) -> FoodWeb:
    """Sample a deterministic regional species pool and food web.

    Species are habitat-filtered, weighted-sampled to a small target community
    and linked from declared diets and guild rules.  Consumers without a valid
    incoming food link are removed, repeatedly, until the pool reaches a fixed
    point.  The selected links are greedily cycle-checked and therefore always
    form a DAG.
    """
    if not isinstance(registry, EcologyRegistry):
        raise TypeError("registry must be an EcologyRegistry")
    if not isinstance(region, RegionKey):
        raise TypeError("region must be a RegionKey")
    if not isinstance(habitat, RegionHabitat):
        raise TypeError("habitat must be a RegionHabitat")
    if not isinstance(random, RegionRandom):
        raise TypeError("random must be a RegionRandom")
    if random.region != region:
        raise ValueError("random must be scoped to the requested region")
    table = default_guild_table() if guild_table is None else guild_table
    if not isinstance(table, GuildTable):
        raise TypeError("guild_table must be a GuildTable")
    settings = FoodWebConfig() if config is None else config
    if not isinstance(settings, FoodWebConfig):
        raise TypeError("config must be a FoodWebConfig")

    local = _local_species(registry, habitat, table)
    candidates: list[tuple[_LocalSpecies, float]] = []
    for item in local:
        multiplier = settings.species_weights.get(item.spec.key, 1.0)
        weight = item.suitability * item.guild.sampling_weight * multiplier
        if weight > 0.0:
            candidates.append((item, weight))
    if not candidates:
        return FoodWeb((), ())

    candidate_tuple = tuple(candidates)
    by_key = {item.spec.key: item for item, _weight in candidate_tuple}
    target = _target_size(len(candidate_tuple), settings, random)
    selected_keys = _weighted_species(candidate_tuple, target, random)
    selected = {key: by_key[key] for key in selected_keys}

    accepted: tuple[FoodLink, ...] = ()
    while True:
        options = _link_options(selected)
        sampled = _sample_edges(options, random, settings)
        accepted = _accept_acyclic(sampled, selected)
        incoming = {link.consumer for link in accepted}
        removed = [
            key
            for key, item in selected.items()
            if item.spec.role == ROLE_CONSUMER and key not in incoming
        ]
        if not removed:
            break
        for key in removed:
            del selected[key]

    guilds = {key: selected[key].guild.key for key in sorted(selected)}
    return FoodWeb(
        species=tuple(selected),
        links=accepted,
        guilds=guilds,
    )


__all__ = [
    "DEFAULT_GUILD_RULES",
    "DEFAULT_GUILD_TABLE",
    "FOOD_WEB_PAYLOAD_VERSION",
    "FOODWEB_SAMPLER_VERSION",
    "FoodLink",
    "FoodWeb",
    "FoodWebConfig",
    "GuildRule",
    "GuildTable",
    "RegionHabitat",
    "default_guild_table",
    "eligible_food_links",
    "sample_food_web",
]
