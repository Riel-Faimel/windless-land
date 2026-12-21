from __future__ import annotations

import math
import unittest

from adventure.terrain.core.registry import TerrainRegistry
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.modules.spec import (
    COMPATIBILITY_HIGH,
    COMPATIBILITY_LOW,
    COMPATIBILITY_MEDIUM,
    FieldBand,
    TerrainSpec,
)
from adventure.terrain.root.derive import SeedTree
from adventure.terrain.selection.arbitration import arbitrate
from adventure.terrain.selection.compatibility import build_compatibility, share_strength
from adventure.terrain.selection.integrity import (
    chunk_support,
    local_support,
    neighbor_chunk_support,
)


def _sample(elevation: float = 0.9) -> FieldSample:
    return FieldSample(
        elevation=elevation,
        slope=0.1,
        temperature=0.5,
        humidity=0.5,
        flow=0.5,
        wind_x=0.0,
        wind_y=0.0,
    )


class _FakeTerrain:
    def __init__(self, spec: TerrainSpec) -> None:
        self.spec = spec

    def generate(self, ctx, x: int, y: int) -> int:
        return 0


class _FakeModel:
    """An elevation step function; enough to test integrity sampling."""

    def sample(self, x: float, y: float) -> FieldSample:
        return _sample(0.9 if x >= 0 else 0.0)


def _terrain(
    terrain_id: int,
    key: str,
    *,
    compatibility: dict[str, float] | None = None,
    habitat: tuple[FieldBand, ...] | None = None,
) -> _FakeTerrain:
    return _FakeTerrain(
        TerrainSpec(
            id=terrain_id,
            key=key,
            name=key,
            walkable=True,
            variants=1,
            integrity=0.5,
            local_integrity=0.5,
            base_weight=1.0,
            habitat=habitat or (FieldBand("elevation", 0.0, 1.5),),
            compatibility=compatibility or {},
        )
    )


class FieldBandTests(unittest.TestCase):
    def test_membership_is_one_in_the_core_and_smooth_outside(self) -> None:
        band = FieldBand("elevation", 0.0, 1.0, softness=0.2)
        self.assertEqual(band.membership(0.0), 1.0)
        self.assertEqual(band.membership(0.5), 1.0)
        self.assertEqual(band.membership(1.0), 1.0)
        self.assertEqual(band.membership(-0.2), 0.0)
        self.assertEqual(band.membership(1.2), 0.0)
        self.assertGreater(band.membership(-0.1), 0.0)
        self.assertLess(band.membership(-0.1), 1.0)
        self.assertAlmostEqual(band.membership(-0.1), band.membership(1.1))
        self.assertEqual(band.membership(-0.1), band.membership(-0.1))
        hard = FieldBand("slope", 0.0, 0.2)
        self.assertEqual(hard.membership(-0.01), 0.0)
        self.assertEqual(hard.membership(0.21), 0.0)
        self.assertEqual(hard.membership(0.2), 1.0)

    def test_unbounded_bands_allow_the_whole_line(self) -> None:
        land = FieldBand("elevation", 0.0, math.inf, softness=0.1)
        sea = FieldBand("elevation", -math.inf, 0.0, softness=0.1)
        self.assertEqual(land.membership(1e6), 1.0)
        self.assertEqual(land.membership(-1.0), 0.0)
        self.assertEqual(sea.membership(-1e6), 1.0)
        self.assertEqual(sea.membership(1.0), 0.0)
        self.assertGreater(sea.membership(0.05), 0.0)
        self.assertGreater(land.membership(-0.05), 0.0)

    def test_unknown_field_and_bad_bounds_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            FieldBand("not_a_field", 0.0, 1.0)
        with self.assertRaises(ValueError):
            FieldBand("elevation", 1.0, 1.0)
        with self.assertRaises(ValueError):
            FieldBand("elevation", 0.0, 1.0, softness=-0.1)
        with self.assertRaises(ValueError):
            FieldBand("elevation", math.nan, 1.0)


class SpecTests(unittest.TestCase):
    def test_habitat_membership_multiplies_bands(self) -> None:
        spec = TerrainSpec(
            id=1,
            key="test",
            name="test",
            walkable=True,
            variants=1,
            habitat=(FieldBand("elevation", 0.5, 1.0), FieldBand("humidity", 0.4, 1.0)),
        )
        self.assertGreater(spec.membership(_sample(0.9)), 0.0)
        self.assertEqual(spec.membership(_sample(0.1)), 0.0)

    def test_compatibility_is_directed_and_self_reference_is_rejected(self) -> None:
        spec = TerrainSpec(
            id=1,
            key="test",
            name="test",
            walkable=True,
            variants=1,
            compatibility={"other": COMPATIBILITY_HIGH},
        )
        self.assertEqual(spec.compatibility["other"], COMPATIBILITY_HIGH)
        with self.assertRaises(ValueError):
            TerrainSpec(
                id=1,
                key="test",
                name="test",
                walkable=True,
                variants=1,
                compatibility={"test": COMPATIBILITY_LOW},
            )

    def test_unknown_compatibility_target_fails_when_generator_is_built(self) -> None:
        module = _terrain(1, "one", compatibility={"missing": COMPATIBILITY_MEDIUM})
        registry = TerrainRegistry((module,))
        with self.assertRaises(ValueError):
            build_compatibility(registry)


class CompatibilityTests(unittest.TestCase):
    def test_matrix_preserves_direction_and_uses_min_for_sharing(self) -> None:
        first = _terrain(1, "first", compatibility={"second": COMPATIBILITY_HIGH})
        second = _terrain(2, "second", compatibility={"first": COMPATIBILITY_LOW})
        matrix = build_compatibility(TerrainRegistry((first, second)))
        self.assertEqual(matrix[(1, 2)], COMPATIBILITY_HIGH)
        self.assertEqual(matrix[(2, 1)], COMPATIBILITY_LOW)
        self.assertEqual(matrix[(1, 1)], 1.0)
        self.assertEqual(share_strength(matrix, 1, 2), COMPATIBILITY_LOW)

    def test_unlisted_pair_is_zero(self) -> None:
        first = _terrain(1, "first")
        second = _terrain(2, "second")
        matrix = build_compatibility(TerrainRegistry((first, second)))
        self.assertEqual(matrix[(1, 2)], 0.0)
        self.assertEqual(share_strength(matrix, 1, 2), 0.0)


class IntegrityTests(unittest.TestCase):
    def test_local_support_samples_the_field_function(self) -> None:
        model = _FakeModel()
        module = _terrain(1, "one", habitat=(FieldBand("elevation", 0.5, 1.0),))
        self.assertEqual(local_support(module, model, -2, 0), 0.0)
        self.assertEqual(local_support(module, model, 2, 0), 1.0)
        self.assertAlmostEqual(local_support(module, model, 0, 0), 5.0 / 8.0)

    def test_chunk_and_neighbor_support_use_field_samples(self) -> None:
        model = _FakeModel()
        module = _terrain(1, "one", habitat=(FieldBand("elevation", 0.5, 1.0),))
        self.assertEqual(chunk_support(module, model, 0, 0), 1.0)
        self.assertEqual(chunk_support(module, model, -2, 0), 0.0)
        mixed = neighbor_chunk_support(module, model, 0, 0)
        self.assertGreater(mixed, 0.0)
        self.assertLess(mixed, 1.0)


class ArbitrationTests(unittest.TestCase):
    def _modules(self, compatibility: dict[tuple[int, int], float], claims):
        first = _terrain(1, "first")
        second = _terrain(2, "second")
        third = _terrain(3, "third")
        matrix = {
            (1, 1): 1.0,
            (1, 2): compatibility.get((1, 2), 0.0),
            (1, 3): 0.0,
            (2, 1): compatibility.get((2, 1), 0.0),
            (2, 2): 1.0,
            (2, 3): 0.0,
            (3, 1): 0.0,
            (3, 2): 0.0,
            (3, 3): 1.0,
        }
        modules = (first, second, third)
        return modules[: len(claims)], list(claims), matrix

    def test_exclusive_pair_always_picks_the_higher_claim(self) -> None:
        modules, claims, matrix = self._modules({}, [2.0, 1.0])
        seeds = SeedTree(7, "test")
        for x in range(20):
            winner = arbitrate(modules, claims, matrix, seeds, x, 0)
            self.assertIs(winner, modules[0])
        self.assertEqual(arbitrate(modules, claims, matrix, seeds, 0, 0).spec.id, 1)
        self.assertEqual(arbitrate(modules, claims, matrix, seeds, 1, 0).spec.id, 1)

    def test_one_sided_compatibility_is_exclusive(self) -> None:
        modules, claims, matrix = self._modules({(1, 2): COMPATIBILITY_HIGH}, [1.0, 2.0])
        seeds = SeedTree(7, "test")
        for x in range(20):
            self.assertIs(arbitrate(modules, claims, matrix, seeds, x, 0), modules[1])

    def test_shared_pair_can_choose_both_sides_deterministically(self) -> None:
        modules, claims, matrix = self._modules(
            {(1, 2): COMPATIBILITY_HIGH, (2, 1): COMPATIBILITY_HIGH}, [1.0, 1.0]
        )
        seeds = SeedTree(7, "test")
        winners = {
            arbitrate(modules, claims, matrix, seeds, x, 0).spec.id
            for x in range(80)
        }
        self.assertEqual(winners, {1, 2})

    def test_arbitration_is_order_independent(self) -> None:
        modules, claims, matrix = self._modules(
            {
                (1, 2): COMPATIBILITY_HIGH,
                (2, 1): COMPATIBILITY_MEDIUM,
                (2, 3): COMPATIBILITY_LOW,
                (3, 2): COMPATIBILITY_LOW,
            },
            [1.0, 0.8, 0.6],
        )
        seeds = SeedTree(9, "test")
        forward = arbitrate(modules, claims, matrix, seeds, 4, 7)
        reverse_modules = tuple(reversed(modules))
        reverse_claims = list(reversed(claims))
        backward = arbitrate(
            reverse_modules, reverse_claims, matrix, seeds, 4, 7
        )
        self.assertIs(forward, backward)


if __name__ == "__main__":
    unittest.main()
