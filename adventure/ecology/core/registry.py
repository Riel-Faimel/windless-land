"""Validation and lookup for ecology species and behaviour modules."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar

from .spec import (
    ROLE_CONSUMER,
    BehaviorSpec,
    BehaviorSystem,
    SpeciesModule,
    SpeciesSpec,
)

_T = TypeVar("_T")


def _materialize(items: Iterable[_T], label: str) -> tuple[_T, ...]:
    if isinstance(items, (str, bytes)):
        raise TypeError(f"{label} must be an iterable of modules, not a string")
    try:
        return tuple(items)
    except TypeError as error:
        raise TypeError(f"{label} must be an iterable of modules") from error


class EcologyRegistry:
    """Owns validated, immutable species and behaviour module lists.

    The registry is deliberately data-driven: a new species or behaviour is
    added by constructing another registry with the new module, without
    changing the registry or any simulation engine.
    """

    __slots__ = (
        "_species",
        "_behaviors",
        "_species_specs",
        "_behavior_specs",
        "_species_by_key",
        "_behavior_by_key",
    )

    def __init__(
        self,
        species_modules: Iterable[SpeciesModule],
        behavior_systems: Iterable[BehaviorSystem],
    ) -> None:
        species = _materialize(species_modules, "species_modules")
        behaviors = _materialize(behavior_systems, "behavior_systems")

        species_by_key: dict[str, SpeciesModule] = {}
        for module in species:
            spec = getattr(module, "spec", None)
            if not isinstance(spec, SpeciesSpec):
                raise TypeError("species modules must expose a SpeciesSpec as .spec")
            if spec.key in species_by_key:
                raise ValueError(f"duplicate species key {spec.key!r}")
            species_by_key[spec.key] = module

        behavior_by_key: dict[str, BehaviorSystem] = {}
        for module in behaviors:
            spec = getattr(module, "spec", None)
            if not isinstance(spec, BehaviorSpec):
                raise TypeError("behavior systems must expose a BehaviorSpec as .spec")
            if spec.key in behavior_by_key:
                raise ValueError(f"duplicate behavior key {spec.key!r}")
            behavior_by_key[spec.key] = module

        species_specs = tuple(module.spec for module in species)
        for spec in species_specs:
            behavior = behavior_by_key.get(spec.behavior)
            if behavior is None:
                raise ValueError(
                    f"species {spec.key!r} references unknown behavior "
                    f"{spec.behavior!r}"
                )
            if spec.role not in behavior.spec.roles:
                raise ValueError(
                    f"behavior {spec.behavior!r} does not allow role "
                    f"{spec.role!r} used by species {spec.key!r}"
                )
            if spec.representation not in behavior.spec.representations:
                raise ValueError(
                    f"behavior {spec.behavior!r} does not allow representation "
                    f"{spec.representation!r} used by species {spec.key!r}"
                )

        for spec in species_specs:
            for tag in spec.diet_tags:
                matches = any(
                    other.key != spec.key and tag in other.food_tags
                    for other in species_specs
                )
                if not matches:
                    raise ValueError(
                        f"species {spec.key!r} diet tag {tag!r} matches no "
                        f"other species' food_tags"
                    )
            for target_key in spec.diet_species:
                if target_key == spec.key:
                    raise ValueError(
                        f"species {spec.key!r} must not list itself as diet"
                    )
                if target_key not in species_by_key:
                    raise ValueError(
                        f"species {spec.key!r} references unknown diet species "
                        f"{target_key!r}"
                    )
            if spec.role == ROLE_CONSUMER and not (spec.diet_tags or spec.diet_species):
                raise ValueError(f"consumer species {spec.key!r} must declare a diet")

        self._species = species
        self._behaviors = behaviors
        self._species_specs = species_specs
        self._behavior_specs = tuple(module.spec for module in behaviors)
        self._species_by_key = species_by_key
        self._behavior_by_key = behavior_by_key

    @property
    def species(self) -> tuple[SpeciesModule, ...]:
        return self._species

    @property
    def behaviors(self) -> tuple[BehaviorSystem, ...]:
        return self._behaviors

    @property
    def species_modules(self) -> tuple[SpeciesModule, ...]:
        return self.species

    @property
    def behavior_systems(self) -> tuple[BehaviorSystem, ...]:
        return self.behaviors

    @property
    def species_specs(self) -> tuple[SpeciesSpec, ...]:
        return self._species_specs

    @property
    def behavior_specs(self) -> tuple[BehaviorSpec, ...]:
        return self._behavior_specs

    def get_species(self, key: str) -> SpeciesModule:
        if not isinstance(key, str) or key not in self._species_by_key:
            raise ValueError(f"unknown species key {key!r}")
        return self._species_by_key[key]

    def get_behavior(self, key: str) -> BehaviorSystem:
        if not isinstance(key, str) or key not in self._behavior_by_key:
            raise ValueError(f"unknown behavior key {key!r}")
        return self._behavior_by_key[key]


__all__ = ["EcologyRegistry"]
