"""Pure P5 genetics helpers shared by individual animal life histories.

Genes are inherited only at birth.  Each locus combines the two parents using
the locus' ``GeneSpec.inheritance`` mode, may call an optional custom
combiner, and then may mutate with that locus' probability/step.  Values are
always clamped to the locus range.  No random draw happens during feeding,
movement or an ordinary tick.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from types import MappingProxyType

from ..seeds import seed_value
from .core.spec import (
    GENE_INHERITANCE_BLEND,
    GENE_INHERITANCE_PICK,
    GeneSpec,
    SpeciesSpec,
)
from ..terrain.root.derive import SeedTree, unit_from_seed


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def _unit(seed_tree: SeedTree, label: str, *parts: int) -> float:
    return unit_from_seed(seed_tree.derive(label, *parts))


def _normal_from_units(first: float, second: float) -> float:
    u1 = max(1.0e-12, min(1.0, float(first)))
    u2 = max(1.0e-12, min(1.0, float(second)))
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def initial_gene_values(
    seed_tree: SeedTree, species: SpeciesSpec, creature_id: str
) -> Mapping[str, float]:
    """Deterministic founder/save-migration gene values around each initial."""
    if not isinstance(seed_tree, SeedTree):
        raise TypeError("seed_tree must be a SeedTree")
    if not isinstance(species, SpeciesSpec):
        raise TypeError("species must be a SpeciesSpec")
    values: dict[str, float] = {}
    base = seed_value(creature_id)
    for index, gene in enumerate(species.genes):
        roll = _unit(seed_tree, "ecology-p5/initial-gene", base, index)
        span = gene.maximum - gene.minimum
        value = gene.initial + (roll - 0.5) * 0.2 * span
        values[gene.key] = _clamp(value, gene.minimum, gene.maximum)
    return MappingProxyType(values)


def default_gene_combination(
    gene: GeneSpec, parent_a: float, parent_b: float, roll: float
) -> float:
    """Default per-locus combination driven by ``GeneSpec.inheritance``."""
    if not isinstance(gene, GeneSpec):
        raise TypeError("gene must be a GeneSpec")
    a = _finite(parent_a, f"gene {gene.key!r} parent_a")
    b = _finite(parent_b, f"gene {gene.key!r} parent_b")
    unit = _finite(roll, f"gene {gene.key!r} combination roll")
    if not 0.0 <= unit <= 1.0:
        raise ValueError("gene combination roll must be in [0, 1]")
    if gene.inheritance == GENE_INHERITANCE_BLEND:
        return a + (b - a) * unit
    # GENE_INHERITANCE_PICK: equal-probability parental allele draw.
    if gene.inheritance == GENE_INHERITANCE_PICK:
        return a if unit < 0.5 else b
    raise ValueError(f"unsupported gene inheritance mode {gene.inheritance!r}")


def inherit_genes(
    seed_tree: SeedTree,
    species: SpeciesSpec,
    parent_a: Mapping[str, float],
    parent_b: Mapping[str, float],
    offspring_id: str,
    *,
    combine: Callable[[GeneSpec, float, float, float], float] | None = None,
) -> Mapping[str, float]:
    """Combine two parents' loci and apply birth-time mutation.

    ``combine`` is the optional extension point: it receives the GeneSpec,
    both parent values and a deterministic [0, 1] roll, and returns the
    pre-mutation value.  The result is clamped to the locus range both before
    and after mutation.
    """
    if not isinstance(seed_tree, SeedTree):
        raise TypeError("seed_tree must be a SeedTree")
    if not isinstance(species, SpeciesSpec):
        raise TypeError("species must be a SpeciesSpec")
    if not isinstance(parent_a, Mapping) or not isinstance(parent_b, Mapping):
        raise TypeError("parent gene values must be mappings")
    if combine is not None and not callable(combine):
        raise TypeError("combine must be callable or None")
    base = seed_value(offspring_id)
    values: dict[str, float] = {}
    for index, gene in enumerate(species.genes):
        a = _finite(
            parent_a.get(gene.key, gene.initial),
            f"gene {gene.key!r} parent_a",
        )
        b = _finite(
            parent_b.get(gene.key, gene.initial),
            f"gene {gene.key!r} parent_b",
        )
        combine_roll = _unit(seed_tree, "ecology-p5/inherit", base, index, 0)
        combiner = default_gene_combination if combine is None else combine
        combined = combiner(gene, a, b, combine_roll)
        combined_number = _finite(combined, f"gene {gene.key!r} combined value")
        value = _clamp(combined_number, gene.minimum, gene.maximum)
        mutation_roll = _unit(seed_tree, "ecology-p5/mutate", base, index, 0)
        if mutation_roll < gene.mutation_rate:
            first = _unit(seed_tree, "ecology-p5/mutate", base, index, 1)
            second = _unit(seed_tree, "ecology-p5/mutate", base, index, 2)
            delta = _normal_from_units(first, second) * gene.mutation_sigma
            value = _clamp(value + delta, gene.minimum, gene.maximum)
        values[gene.key] = value
    return MappingProxyType(values)


def validate_gene_values(
    species: SpeciesSpec, values: Mapping[str, float]
) -> Mapping[str, float]:
    """Validate a persisted gene mapping against the species' loci."""
    if not isinstance(species, SpeciesSpec):
        raise TypeError("species must be a SpeciesSpec")
    if not isinstance(values, Mapping):
        raise ValueError("creature genes must be an object")
    expected = {gene.key for gene in species.genes}
    if set(values) != expected:
        raise ValueError(
            f"creature genes for {species.key!r} must be exactly {sorted(expected)}"
        )
    result: dict[str, float] = {}
    for gene in species.genes:
        value = _finite(values[gene.key], f"gene {gene.key!r} value")
        if not gene.minimum <= value <= gene.maximum:
            raise ValueError(
                f"gene {gene.key!r} value {value!r} is outside "
                f"[{gene.minimum}, {gene.maximum}]"
            )
        result[gene.key] = value
    return MappingProxyType(result)


def gene_value(values: Mapping[str, float], key: str | None, default: float = 0.5) -> float:
    if key is None or key not in values:
        return default
    number = _finite(values[key], f"gene {key!r} value")
    return number


__all__ = [
    "default_gene_combination",
    "gene_value",
    "inherit_genes",
    "initial_gene_values",
    "validate_gene_values",
]
