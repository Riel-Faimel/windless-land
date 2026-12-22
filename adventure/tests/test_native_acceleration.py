"""Tests for the optional C++ ecology/terrain kernels and Python fallback."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest import mock

import adventure.creatures as creatures_module
import adventure.native.life as native_life
import adventure.native.movement as native_movement
import adventure.native.terrain as native_terrain
from adventure.actors import Actor
from adventure.creatures import Creature
from adventure.ecology import EcologyConfig, RegionKey
from adventure.ecology.core.region import LOCAL_REGION_SIZE
from adventure.native import get_backend, is_available, status
from adventure.seeds import seed_value
from adventure.terrain.fields.elevation import ElevationField
from adventure.terrain.root.derive import SeedTree
from adventure.terrain.root.plate_field import PlateField
from adventure.world import World

BASE = 1000.0
DT = 0.25
TICKS = 60


@contextmanager
def _python_tick_path(*, terrain: bool = False):
    """Route selected kernels through their reference Python implementations."""
    previous = creatures_module._NATIVE_BACKEND
    creatures_module._NATIVE_BACKEND = None
    try:
        with mock.patch.object(
            native_life, "get_backend", return_value=None
        ), mock.patch.object(
            native_movement, "get_backend", return_value=None
        ):
            if terrain:
                with mock.patch.object(
                    native_terrain, "get_backend", return_value=None
                ):
                    yield
            else:
                yield
    finally:
        creatures_module._NATIVE_BACKEND = previous


def _build_initial_world(
    path: Path,
    *,
    grid: int,
    active_side: int,
    inactive_count: int,
    stress_active_agents: int = 0,
) -> World:
    active_count = active_side * active_side
    if grid * grid < active_count + inactive_count:
        raise ValueError("grid too small for the native parity scenario")
    world = World(
        seed="performance",
        save_path=path,
        actors=[Actor("benchmark-actor", "human", "Benchmark", 0, 0, 0)],
        ecology_config=EcologyConfig(
            interest_ttl_seconds=600.0,
            max_active_local_regions=active_count,
        ),
        ecology_clock=lambda: BASE,
    )
    cells = []
    for gy in range(grid):
        for gx in range(grid):
            region = RegionKey.local(
                gx * LOCAL_REGION_SIZE, gy * LOCAL_REGION_SIZE
            )
            state = world.ecology.region_state(region, now=BASE)
            count = len(state.agents.creatures) if state.agents is not None else 0
            cells.append((gx, gy, count, region))
    active_cells = [
        item for item in cells if item[0] < active_side and item[1] < active_side
    ]
    active_regions = {item[3] for item in active_cells}
    remaining = sorted(
        (item for item in cells if item[3] not in active_regions),
        key=lambda item: (item[2], item[1], item[0]),
    )
    active_sum = sum(item[2] for item in active_cells)
    best_start = 0
    best_delta: int | None = None
    for start in range(len(remaining) - inactive_count + 1):
        total = active_sum + sum(
            item[2] for item in remaining[start : start + inactive_count]
        )
        delta = abs(total - 360)
        if best_delta is None or delta < best_delta:
            best_start = start
            best_delta = delta
    inactive_cells = remaining[best_start : best_start + inactive_count]
    if len(inactive_cells) != inactive_count:
        raise ValueError("not enough inactive regions for the native parity scenario")

    if stress_active_agents > 0:
        active_states = [
            (item[3], world.ecology.region_state(item[3], now=BASE))
            for item in active_cells
        ]
        current = sum(
            len(state.agents.creatures)
            for _key, state in active_states
            if state.agents is not None
        )
        needed = max(0, stress_active_agents - current)
        cursor = 0
        while needed > 0 and active_states:
            region, state = active_states[cursor % len(active_states)]
            cursor += 1
            if cursor > len(active_states) * 2 and cursor % len(active_states) == 0:
                break
            if state.agents is None:
                continue
            template = next(
                (
                    creature
                    for creature in state.agents.creatures
                    if creature.kind == "rabbit" and creature.energy is not None
                ),
                None,
            )
            if template is None:
                continue
            new_id = f"rabbit:stress:{region.x}:{region.y}:{needed}"
            state.agents.add(
                replace(
                    template,
                    creature_id=new_id,
                    x=template.x,
                    y=template.y,
                    age=0.0,
                    next_move_at=BASE,
                    next_reproduce_at=BASE + 10**9,
                    sequence=0,
                )
            )
            world.ecology._sync_life_populations(state, region)
            needed -= 1

    for _gx, _gy, _count, region in active_cells:
        origin_x, origin_y = region.origin
        world.register_interest_rect(
            origin_x,
            origin_y,
            origin_x + region.size - 1,
            origin_y + region.size - 1,
            now=BASE,
        )
    world.save()
    return world


def _run_ticks(world: World, ticks: int):
    outcomes = []
    payloads = []
    for index in range(ticks):
        now = BASE + DT * (index + 1)
        outcomes.append(world.tick(now))
        payloads.append(world.ecology.to_payload())
    return outcomes, payloads


@unittest.skipUnless(is_available(), "native extension is not built")
class NativeInterfaceTests(unittest.TestCase):
    def test_seed_hash_matches_python_reference(self) -> None:
        backend = get_backend()
        self.assertIsNotNone(backend)
        for text in ("", "abc", "terrain-label:plate:id", "x" * 129, "种子"):
            self.assertEqual(
                backend.seed_value64(text.encode("utf-8")), seed_value(text)
            )

    def test_terrain_native_matches_python_reference(self) -> None:
        seeds = SeedTree(123456, "terrain-v2")
        plates = PlateField(seeds)
        reference = ElevationField(plates)
        reference._native = False
        native_field = ElevationField(PlateField(seeds))
        points = [
            (0, 0),
            (123, -456),
            (-70_000, 90_000),
            (10**12 + 7, -(10**12) - 9),
            (123.5, -456.25),
            (0.25, 1900.75),
        ]
        for x, y in points:
            with self.subTest(x=x, y=y):
                expected = reference.sample(x, y)
                actual = native_field.sample(x, y)
                self.assertLessEqual(
                    abs(expected.elevation - actual.elevation), 1e-12
                )
                self.assertLessEqual(abs(expected.slope - actual.slope), 1e-12)
                self.assertLessEqual(
                    abs(
                        reference.elevation(x, y)
                        - native_field.elevation(x, y)
                    ),
                    1e-12,
                )
        self.assertEqual(
            native_field.sample(10**12 + 7, -(10**12) - 9).elevation,
            native_field.sample(float(10**12 + 7), float(-(10**12) - 9)).elevation,
        )

    def test_native_terrain_rejects_bad_coordinates_without_crashing(self) -> None:
        field = native_terrain.field_for_root(SeedTree(7, "terrain-v2").root)
        self.assertIsNotNone(field)
        for bad in ("123", True):
            with self.assertRaises(TypeError):
                field.elevation(bad, 0)  # type: ignore[arg-type]
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                field.sample(0, bad)
        with self.assertRaises(ValueError):
            field.elevation(1 << 80, 0)

    def test_native_kernel_row_validation_raises_instead_of_crashing(self) -> None:
        backend = get_backend()
        with self.assertRaises((TypeError, ValueError)):
            backend.life_pass(["not-a-row"], [], {}, 0.0, 1.0, 1.0)
        with self.assertRaises((TypeError, ValueError)):
            backend.life_pass([], ["not-a-row"], {}, 0.0, 1.0, 1.0)
        with self.assertRaises((TypeError, ValueError)):
            backend.life_pass([], [], {"grass": ("bad",)}, 0.0, 1.0, 1.0)
        with self.assertRaises((TypeError, ValueError)):
            backend.advance_pool(0, {"rabbit": "bad"}, [], 0.0, lambda x, y: (True, False))
        with self.assertRaises(TypeError):
            backend.fast_replace(object(), {})
        with self.assertRaises(AttributeError):
            backend.fast_replace(Creature("r1", "rabbit", 0, 0), {"missing": 1})
        with self.assertRaises(ValueError):
            backend.advance_pool(
                0,
                {"rabbit": (False, 1.0, 0.5, 0.4, (1,), (1.0,))},
                [("r1", "rabbit", 0, 0, "south", 0.0, 0)],
                0.0,
                lambda x, y: (True,),
            )

    def test_native_fast_replace_preserves_frozen_slots(self) -> None:
        original = Creature("r1", "rabbit", 1, 2)
        updated = original._fast_replace(energy=12.5, age=3.0)
        self.assertIs(type(updated), Creature)
        self.assertEqual((updated.x, updated.y), (1, 2))
        self.assertEqual((updated.energy, updated.age), (12.5, 3.0))
        self.assertIsNone(original.energy)
        with self.assertRaises(FrozenInstanceError):
            updated.energy = 1.0  # frozen dataclass remains frozen

    def test_python_fallback_via_environment_status(self) -> None:
        env = dict(os.environ)
        env["YAM_NATIVE"] = "0"
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import json; from adventure.native import status; "
                "print(json.dumps(status(), sort_keys=True))",
            ],
            cwd=str(Path(__file__).resolve().parents[2]),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        import json

        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertFalse(payload["available"])
        self.assertEqual(payload["mode"], "python-fallback")
        self.assertIn("YAM_NATIVE", payload["importError"])

    def test_small_medium_large_tick_parity_and_fallback(self) -> None:
        scenarios = [
            ("small", 4, 1, 3, 8, 0, True),
            ("medium", 5, 2, 8, 12, 0, False),
            ("large", 10, 4, 48, 16, 360, False),
        ]
        for label, grid, side, inactive, ticks, stress, full_fallback in scenarios:
            with self.subTest(scenario=label):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    initial_path = root / "initial.json"
                    _build_initial_world(
                        initial_path,
                        grid=grid,
                        active_side=side,
                        inactive_count=inactive,
                        stress_active_agents=stress,
                    )
                    native_path = root / "native.json"
                    python_path = root / "python.json"
                    shutil.copyfile(initial_path, native_path)
                    shutil.copyfile(initial_path, python_path)
                    native_world = World.load(
                        native_path, ecology_clock=lambda: BASE
                    )
                    python_world = World.load(
                        python_path, ecology_clock=lambda: BASE
                    )
                    native_outcomes, native_payloads = _run_ticks(
                        native_world, ticks
                    )
                    with _python_tick_path(terrain=full_fallback):
                        python_outcomes, python_payloads = _run_ticks(
                            python_world, ticks
                        )
                    self.assertEqual(native_outcomes, python_outcomes)
                    self.assertEqual(native_payloads, python_payloads)

                    native_world.save()
                    loaded = World.load(
                        native_path, ecology_clock=lambda: BASE
                    )
                    self.assertEqual(
                        loaded.ecology.to_payload(),
                        native_world.ecology.to_payload(),
                    )

    def test_native_ticks_are_deterministic_across_loads(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            initial_path = root / "initial.json"
            _build_initial_world(
                initial_path,
                grid=5,
                active_side=2,
                inactive_count=8,
            )
            first_path = root / "first.json"
            second_path = root / "second.json"
            shutil.copyfile(initial_path, first_path)
            shutil.copyfile(initial_path, second_path)
            first = World.load(first_path, ecology_clock=lambda: BASE)
            second = World.load(second_path, ecology_clock=lambda: BASE)
            first_outcomes, first_payloads = _run_ticks(first, 12)
            second_outcomes, second_payloads = _run_ticks(second, 12)
            self.assertEqual(first_outcomes, second_outcomes)
            self.assertEqual(first_payloads, second_payloads)


class NativeStatusTests(unittest.TestCase):
    def test_status_shape(self) -> None:
        info = status()
        self.assertIn("available", info)
        self.assertIn(info["mode"], ("native", "python-fallback"))
        self.assertIn("importError", info)
        if info["available"]:
            self.assertIsNotNone(info["version"])
            self.assertEqual(info["cppStandard"], 202002)


if __name__ == "__main__":
    unittest.main()
