"""Focused tests for the independent post-terrain structure layer."""

from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from adventure.actors import Actor
from adventure.errors import SaveError
from adventure.inventory import FLOWER_ITEM_ID
from adventure.structures import (
    DEFAULT_STRUCTURE_BLOCKS,
    DEFAULT_STRUCTURE_REGISTRY,
    BlockPlacement,
    RuinedFoundationModule,
    StructureBlockSpec,
    StructureContext,
    StructureManager,
    StructureRegistry,
    StructureSpec,
    structure_chunk_roll,
)
from adventure.structures.modules.ruined_foundation import (
    RUINED_FOUNDATION_CHANCE,
    RUINED_FOUNDATION_SPEC,
    RUINED_FOUNDATION_TERRAINS,
)
from adventure.structures.palette import (
    FLOOR_KIND,
    PILLAR_KIND,
    RUBBLE_KIND,
    WALL_KIND,
)
from adventure.terrain import CHUNK_SIZE, Chunk, chunk_key
from adventure.terrain.fields.sample import FieldSample
from adventure.terrain.root.derive import SeedTree
from adventure.tests._save import read_save_payload, write_save_payload
from adventure.world import (
    FLOWER_PICKED_VARIANT,
    FLOWER_TERRAIN_ID,
    FLOWER_VARIANT,
    INTERACT_OFFSETS,
    SAVE_FORMAT,
    World,
)

STRUCTURE_TREE = SeedTree(20261223, "structures-tests")
OTHER_TREE = SeedTree(20261224, "structures-tests")
TERRAIN_KEYS = {0: "grass", 1: "wetland", 2: "ocean", 3: "river"}
BLOCK_KEYS = {"kind", "x", "y", "variant"}


def _resolver(code: int) -> str:
    return TERRAIN_KEYS[code]


def _chunk(cx: int = 0, cy: int = 0, grid: list[list[int]] | None = None) -> Chunk:
    if grid is None:
        return Chunk(cx, cy, tuple((0,) * CHUNK_SIZE for _ in range(CHUNK_SIZE)))
    return Chunk(cx, cy, tuple(tuple(row) for row in grid))


def _context(
    cx: int = 0,
    cy: int = 0,
    terrain: str | list[list[str]] = "grass",
    *,
    occupied: tuple[tuple[int, int], ...] = (),
    field_sampler=None,
    seed_tree: SeedTree = STRUCTURE_TREE,
) -> StructureContext:
    if isinstance(terrain, str):
        terrain_keys = tuple(
            tuple(terrain for _ in range(CHUNK_SIZE)) for _ in range(CHUNK_SIZE)
        )
    else:
        terrain_keys = tuple(tuple(row) for row in terrain)
    return StructureContext(
        chunk=_chunk(cx, cy),
        seed_tree=seed_tree,
        terrain_keys=terrain_keys,
        occupied=frozenset(occupied),
        field_sampler=field_sampler,
    )


def _spec(
    key: str = "test_structure",
    *,
    blocks: tuple[str, ...] = (WALL_KIND,),
    chance: float = 1.0,
    name: str | None = None,
) -> StructureSpec:
    return StructureSpec(
        key=key,
        name=f"Test {key}" if name is None else name,
        seed_label=f"structures/v1/test/{key}",
        chance=chance,
        block_kinds=blocks,
    )


class _CallbackModule:
    def __init__(self, spec: StructureSpec, callback) -> None:
        self.spec = spec
        self.callback = callback
        self.calls: list[tuple[int, int]] = []

    def generate(self, ctx: StructureContext):
        self.calls.append((ctx.chunk_x, ctx.chunk_y))
        return self.callback(ctx)


def _manager(modules=(), *, seed_tree=STRUCTURE_TREE, state=None, blocks=None):
    registry = StructureRegistry(
        modules=list(modules),
        blocks=DEFAULT_STRUCTURE_BLOCKS if blocks is None else list(blocks),
    )
    return StructureManager(
        seed_tree,
        registry,
        terrain_key_for_code=_resolver,
        state=state,
    )


class StructureDeclarationTests(unittest.TestCase):
    def test_block_and_structure_specs_validate_data(self) -> None:
        block = StructureBlockSpec("wall", "残墙", 3, True)
        self.assertEqual((block.key, block.name, block.variants, block.blocking), ("wall", "残墙", 3, True))
        for kwargs in (
            {"key": "Wall"},
            {"key": ""},
            {"name": " "},
            {"variants": 0},
            {"variants": True},
            {"blocking": "yes"},
        ):
            arguments = {"key": "wall", "name": "Wall", "variants": 3, "blocking": True}
            arguments.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                StructureBlockSpec(**arguments)

        spec = _spec("valid", blocks=("wall", "floor"), chance=0.5)
        self.assertEqual(spec.block_kinds, ("wall", "floor"))
        self.assertEqual(spec.chance, 0.5)
        for chance in (-0.01, 1.01, float("nan"), float("inf"), True):
            with self.subTest(chance=chance), self.assertRaises(ValueError):
                _spec(chance=chance)
        for kwargs in (
            {"key": "Bad"},
            {"key": "bad-key"},
            {"name": ""},
            {"blocks": ()},
            {"blocks": ("wall", "wall")},
            {"blocks": ("Wall",)},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                _spec(**kwargs)
        with self.assertRaises(TypeError):
            _spec(blocks="wall")

        placement = BlockPlacement("wall", -3, 7, 2)
        self.assertEqual((placement.kind, placement.x, placement.y, placement.variant), ("wall", -3, 7, 2))
        for arguments in (
            ("Wall", 0, 0, 0),
            ("wall", True, 0, 0),
            ("wall", 0, 1.5, 0),
            ("wall", 0, 0, -1),
            ("wall", 0, 0, True),
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                BlockPlacement(*arguments)

    def test_registry_validates_unique_keys_contract_and_referenced_blocks(self) -> None:
        default = DEFAULT_STRUCTURE_REGISTRY
        self.assertEqual(default.keys, ("ruined_foundation",))
        self.assertEqual(default.block_keys, ("wall", "pillar", "floor", "rubble"))
        self.assertTrue(default.is_blocking("wall"))
        self.assertTrue(default.is_blocking("pillar"))
        self.assertFalse(default.is_blocking("floor"))
        self.assertFalse(default.is_blocking("rubble"))
        self.assertEqual(default.variant_count("floor"), 4)
        self.assertTrue(default.get_spec("ruined_foundation") is RUINED_FOUNDATION_SPEC)
        self.assertIn("ruined_foundation", default)
        for lookup in (default.get, default.get_spec, default.get_block_spec, default.validate_block_kind):
            with self.subTest(lookup=lookup.__name__), self.assertRaises(ValueError):
                lookup("missing")
        self.assertEqual(StructureRegistry(modules=[], blocks=[]).keys, ())

        block = StructureBlockSpec("wall", "残墙", 3, True)
        spec = _spec("first")
        module = _CallbackModule(spec, lambda ctx: ())
        with self.assertRaises(ValueError):
            StructureRegistry(modules=[], blocks=[block, block])
        with self.assertRaises(ValueError):
            StructureRegistry(modules=[module, _CallbackModule(spec, lambda ctx: ())])
        with self.assertRaises(TypeError):
            StructureRegistry(modules=[SimpleNamespace(spec=object(), generate=lambda ctx: ())])
        with self.assertRaises(TypeError):
            StructureRegistry(modules=[SimpleNamespace(spec=spec)])
        with self.assertRaises(TypeError):
            StructureRegistry(modules=[SimpleNamespace(spec=spec, generate=1)])
        with self.assertRaises(ValueError):
            StructureRegistry(modules=[_CallbackModule(_spec("missing_kind", blocks=("missing",)), lambda ctx: ())])


class StructureContextTests(unittest.TestCase):
    def test_context_is_chunk_local_and_converts_world_coordinates(self) -> None:
        terrain = [
            ["grass" if (x + y) % 2 == 0 else "wetland" for x in range(CHUNK_SIZE)]
            for y in range(CHUNK_SIZE)
        ]
        ctx = _context(cx=-2, cy=3, terrain=terrain)
        self.assertEqual((ctx.chunk_x, ctx.chunk_y), (-2, 3))
        self.assertEqual((ctx.origin_x, ctx.origin_y), (-32, 48))
        self.assertEqual(ctx.size, CHUNK_SIZE)
        self.assertEqual(ctx.world_x(0), -32)
        self.assertEqual(ctx.world_x(15), -17)
        self.assertEqual(ctx.world_y(15), 63)
        self.assertEqual(ctx.world_cell(2, 1), (-30, 49))
        self.assertEqual(ctx.terrain_key(0, 0), "grass")
        self.assertEqual(ctx.terrain_key(1, 1), "grass")
        self.assertEqual(ctx.terrain_key(1, 0), "wetland")
        self.assertTrue(ctx.in_bounds(0, 15))
        self.assertTrue(ctx.in_bounds(15, 0))
        self.assertFalse(ctx.in_bounds(16, 0))
        self.assertFalse(ctx.in_bounds(-1, 0))
        self.assertFalse(ctx.in_bounds(True, 0))
        for call in (
            lambda: ctx.world_x(16),
            lambda: ctx.world_y(-1),
            lambda: ctx.terrain_key(16, 0),
            lambda: ctx.place("wall", 0, 16),
        ):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(ctx.unit("test/unit", 4, -9), STRUCTURE_TREE.unit("test/unit", 4, -9))
        self.assertEqual(sum(1 for _ in ctx.cells()), CHUNK_SIZE * CHUNK_SIZE)
        self.assertEqual(list(ctx.cells())[0], (0, 0))
        self.assertEqual(list(ctx.cells())[-1], (15, 15))
        self.assertEqual(ctx.place("wall", 2, 1, 2), BlockPlacement("wall", -30, 49, 2))

        occupied = _context(cx=-2, cy=3, occupied=((1, 2),))
        self.assertTrue(occupied.is_occupied(1, 2))
        self.assertFalse(occupied.is_occupied(2, 2))

    def test_context_field_sampler_receives_world_coordinates(self) -> None:
        sample = FieldSample(0.4, 0.2, 0.6, 0.7, 0.1, 0.0, 0.0)
        calls: list[tuple[int, int]] = []

        def sampler(x: int, y: int) -> FieldSample:
            calls.append((x, y))
            return sample

        ctx = _context(cx=-2, cy=3, field_sampler=sampler)
        self.assertIs(ctx.field_sample(2, 1), sample)
        self.assertEqual(calls, [(-30, 49)])
        with self.assertRaises(ValueError):
            _context().field_sample(0, 0)


class RuinedFoundationModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = DEFAULT_STRUCTURE_REGISTRY
        self.module = RuinedFoundationModule()

    def test_all_land_layout_is_a_deterministic_broken_enclosure(self) -> None:
        ctx = _context(cx=1, cy=-2)
        first = self.module.generate(ctx)
        second = self.module.generate(ctx)
        self.assertEqual(first, second)
        self.assertIsInstance(first, tuple)
        self.assertTrue(all(isinstance(placement, BlockPlacement) for placement in first))
        local_cells = [
            (placement.x - ctx.origin_x, placement.y - ctx.origin_y)
            for placement in first
        ]
        self.assertEqual(len(local_cells), len(set(local_cells)))
        self.assertTrue(all(ctx.in_bounds(x, y) for x, y in local_cells))
        counts = Counter(placement.kind for placement in first)
        self.assertGreaterEqual(counts[WALL_KIND], 4)
        self.assertGreaterEqual(counts[PILLAR_KIND], 5)
        self.assertGreaterEqual(counts[FLOOR_KIND], 12)
        for placement in first:
            self.assertIn(placement.kind, self.registry.block_keys)
            self.assertLess(placement.variant, self.registry.variant_count(placement.kind))
        blocking = [p for p in first if self.registry.is_blocking(p.kind)]
        walkable = [p for p in first if not self.registry.is_blocking(p.kind)]
        self.assertGreaterEqual(len(blocking), 9)
        self.assertGreaterEqual(len(walkable), 12)
        xs = {p.x for p in blocking}
        ys = {p.y for p in blocking}
        # The intact colonnaded back wall spans one full side (9 cells).
        self.assertTrue(max(max(xs) - min(xs), max(ys) - min(ys)) >= 8)

        layouts = [self.module.generate(_context(cx=cx, cy=3)) for cx in range(8)]
        kinds = set().union(*(Counter(p.kind for p in layout).keys() for layout in layouts))
        self.assertEqual(kinds, {WALL_KIND, PILLAR_KIND, FLOOR_KIND, RUBBLE_KIND})
        self.assertTrue(all(len(layout) >= 21 for layout in layouts))
        self.assertGreater(len(set(layouts)), 1)

        other = self.module.generate(_context(cx=1, cy=-2, seed_tree=OTHER_TREE))
        self.assertNotEqual(first, other)

    def test_ruin_only_places_on_dry_land_and_skips_occupied_cells(self) -> None:
        self.assertEqual(RUINED_FOUNDATION_TERRAINS, ("grass", "wetland"))
        self.assertEqual(self.module.generate(_context(terrain="ocean")), ())
        self.assertEqual(self.module.generate(_context(terrain="river")), ())
        wetland = self.module.generate(_context(terrain="wetland"))
        self.assertTrue(wetland)
        self.assertTrue(all(p.kind in self.registry.block_keys for p in wetland))

        # Some water inside the footprint: usable cells are still built, but
        # no block ever lands on the water cells.
        mixed = [
            ["grass" if (x * 3 + y * 5) % 7 else "ocean" for x in range(CHUNK_SIZE)]
            for y in range(CHUNK_SIZE)
        ]
        ctx = _context(cx=4, cy=5, terrain=mixed)
        placements = self.module.generate(ctx)
        self.assertTrue(placements)
        for placement in placements:
            lx, ly = placement.x % CHUNK_SIZE, placement.y % CHUNK_SIZE
            self.assertIn(mixed[ly][lx], RUINED_FOUNDATION_TERRAINS)

        baseline = self.module.generate(_context(cx=2, cy=2))
        baseline_cells = {(p.x, p.y) for p in baseline}
        occupied_cells = {(p.x, p.y) for p in baseline[:4]}
        occupied_local = frozenset(
            (x % CHUNK_SIZE, y % CHUNK_SIZE) for x, y in occupied_cells
        )
        filtered = self.module.generate(_context(cx=2, cy=2, occupied=occupied_local))
        filtered_cells = {(p.x, p.y) for p in filtered}
        self.assertFalse(filtered_cells & occupied_cells)
        self.assertEqual(filtered_cells, baseline_cells - occupied_cells)

    def test_default_frequency_is_scattered_and_deterministic(self) -> None:
        self.assertEqual(RUINED_FOUNDATION_SPEC.chance, RUINED_FOUNDATION_CHANCE)
        self.assertGreater(RUINED_FOUNDATION_CHANCE, 0.0)
        self.assertLess(RUINED_FOUNDATION_CHANCE, 1.0)
        self.assertEqual(RUINED_FOUNDATION_SPEC.name, "荒原残垣")
        manager = StructureManager(
            STRUCTURE_TREE,
            self.registry,
            terrain_key_for_code=lambda code: "grass",
        )
        ruined_chunks = 0
        for cy in range(16):
            for cx in range(16):
                manager.populate_chunk(_chunk(cx, cy))
                if manager.blocks_in_rect(
                    cx * CHUNK_SIZE, cy * CHUNK_SIZE,
                    cx * CHUNK_SIZE + 15, cy * CHUNK_SIZE + 15,
                ):
                    ruined_chunks += 1
        expected = sum(
            1
            for cy in range(16)
            for cx in range(16)
            if structure_chunk_roll(
                STRUCTURE_TREE, RUINED_FOUNDATION_SPEC, cx, cy
            ) < RUINED_FOUNDATION_CHANCE
        )
        self.assertEqual(ruined_chunks, expected)
        self.assertGreater(ruined_chunks, 0)
        self.assertLess(ruined_chunks, 64)


class StructureManagerTests(unittest.TestCase):
    def test_population_is_once_only_and_chance_gates_generation(self) -> None:
        calls = []

        def callback(ctx: StructureContext):
            calls.append((ctx.chunk_x, ctx.chunk_y, ctx.is_occupied(5, 5)))
            return (ctx.place(WALL_KIND, 0, 0),)

        module = _CallbackModule(_spec("test_once", chance=1.0), callback)
        manager = _manager([module])
        chunk = _chunk(0, 0)
        self.assertTrue(manager.populate_chunk(chunk, occupied={(5, 5)}))
        self.assertFalse(manager.populate_chunk(chunk, occupied=()))
        self.assertEqual(calls, [(0, 0, True)])
        self.assertEqual(manager.populated_chunks, ((0, 0),))
        self.assertEqual(structured := [b.to_dict() for b in manager.blocks], [{"kind": "wall", "x": 0, "y": 0, "variant": 0}])
        self.assertEqual(manager.blocking_cells(), ((0, 0),))
        self.assertTrue(manager.blocking_at(0, 0) is manager.at(0, 0))
        self.assertIsNone(manager.blocking_at(1, 0))
        self.assertEqual(manager.structures_at(0, 0), manager.blocks)
        self.assertEqual(manager.structures_at(1, 0), ())
        self.assertEqual(manager.cells_in_chunk(0, 0), frozenset({(0, 0)}))
        self.assertEqual(manager.blocks_in_rect(-100, -100, 100, 100), list(manager.blocks))
        self.assertEqual(manager.blocks_in_rect(1, 0, 2, 2), [])
        self.assertIsNone(manager.at(1, 0))
        self.assertTrue(manager.registry.get_block_spec("wall").blocking)

    def test_zero_chance_marks_populated_without_calling_module(self) -> None:
        module = _CallbackModule(
            _spec("test_never", chance=0.0),
            lambda ctx: (_ for _ in ()).throw(AssertionError("chance 0 was called")),
        )
        manager = _manager([module])
        self.assertTrue(manager.populate_chunk(_chunk(0, 0)))
        self.assertFalse(manager.populate_chunk(_chunk(0, 0)))
        self.assertEqual(module.calls, [])
        self.assertTrue(manager.is_populated(0, 0))
        self.assertEqual(manager.blocks, ())
        payload = manager.to_payload()
        self.assertEqual(payload, {"version": 1, "populatedChunks": ["0,0"], "blocks": []})

    def test_chunk_roll_is_deterministic_and_matches_seed_tree(self) -> None:
        spec = _spec("test_roll", chance=0.3)
        module = _CallbackModule(spec, lambda ctx: ())
        manager = _manager([module])
        expected = set()
        for cy in range(-3, 4):
            for cx in range(-3, 4):
                roll = structure_chunk_roll(STRUCTURE_TREE, spec, cx, cy)
                self.assertEqual(
                    roll,
                    STRUCTURE_TREE.unit(spec.seed_label + "/chunk", cx, cy),
                )
                if roll < spec.chance:
                    expected.add((cx, cy))
                manager.populate_chunk(_chunk(cx, cy))
        self.assertEqual(set(module.calls), expected)
        self.assertGreater(len(expected), 0)
        self.assertLess(len(expected), 49)
        fresh = _manager([_CallbackModule(spec, lambda ctx: ())])
        self.assertEqual(
            structure_chunk_roll(STRUCTURE_TREE, spec, 2, -1),
            structure_chunk_roll(fresh._seed_tree, spec, 2, -1),
        )

    def test_manager_passes_field_sampler_into_context(self) -> None:
        sample = FieldSample(0.3, 0.1, 0.5, 0.6, 0.2, 0.1, -0.1)
        calls: list[tuple[int, int]] = []
        observed = {}

        def sampler(x: int, y: int) -> FieldSample:
            calls.append((x, y))
            return sample

        def callback(ctx: StructureContext):
            observed["sample"] = ctx.field_sample(3, 4)
            observed["chunk"] = (ctx.chunk_x, ctx.chunk_y)
            return ()

        module = _CallbackModule(_spec("test_field"), callback)
        registry = StructureRegistry(modules=[module])
        manager = StructureManager(
            STRUCTURE_TREE,
            registry,
            terrain_key_for_code=_resolver,
            field_sampler=sampler,
        )
        self.assertTrue(manager.populate_chunk(_chunk(2, 3)))
        self.assertIs(observed["sample"], sample)
        self.assertEqual(observed["chunk"], (2, 3))
        self.assertEqual(calls, [(2 * CHUNK_SIZE + 3, 3 * CHUNK_SIZE + 4)])

    def test_validation_rejects_bad_output_atomically(self) -> None:
        generated = []

        def rejected(spec, placements, occupied=(), modules=None):
            generated.append(
                _CallbackModule(spec, lambda ctx: placements)
            )
            all_modules = list(modules or [generated[-1]])
            manager = _manager(all_modules)
            with self.assertRaises((ValueError, TypeError)):
                manager.populate_chunk(_chunk(), occupied=occupied)
            self.assertEqual(manager.blocks, ())
            self.assertEqual(manager.blocking_cells(), ())
            self.assertEqual(manager.populated_chunks, ())

        bad = BlockPlacement("wall", 0, 0)
        for placement in (
            BlockPlacement("wall", -1, 0),
            BlockPlacement("wall", CHUNK_SIZE, 0),
            BlockPlacement("statue", 0, 0),
            BlockPlacement("wall", 0, 0, 3),
        ):
            with self.subTest(placement=placement):
                rejected(_spec("test_bad"), (placement,))
        rejected(_spec("test_bad"), (bad, bad))
        rejected(_spec("test_bad"), (("wall", 0, 0),))
        rejected(_spec("test_bad"), None)
        undeclared = _spec("test_undeclared", blocks=(WALL_KIND,))
        rejected(undeclared, (BlockPlacement("floor", 0, 0),))
        rejected(_spec("test_bad"), (bad,), occupied={(0, 0)})

        first = _CallbackModule(_spec("test_first", blocks=(WALL_KIND,)), lambda ctx: (ctx.place("wall", 0, 0),))
        second = _CallbackModule(_spec("test_second", blocks=(FLOOR_KIND,)), lambda ctx: (ctx.place("floor", 0, 0),))
        manager = _manager([first, second])
        with self.assertRaises(ValueError):
            manager.populate_chunk(_chunk())
        self.assertEqual(manager.blocks, ())
        self.assertEqual(manager.populated_chunks, ())

        # Occupied cells outside the chunk do not block it.
        module = _CallbackModule(_spec("test_outside"), lambda ctx: (ctx.place("wall", 0, 0),))
        manager = _manager([module])
        self.assertTrue(manager.populate_chunk(_chunk(), occupied={(999, 999)}))

    def test_registration_order_custom_palette_and_occupied_visibility(self) -> None:
        observed = {}
        blocks = (
            StructureBlockSpec("obelisk", "方尖碑", 2, True),
            StructureBlockSpec("flagstone", "石板", 1, False),
        )

        def first_generate(ctx):
            return (ctx.place("obelisk", 2, 2, 1), ctx.place("obelisk", 4, 2, 0))

        def second_generate(ctx):
            observed["first_cell_occupied"] = ctx.is_occupied(2, 2)
            observed["empty_cell_occupied"] = ctx.is_occupied(3, 2)
            return (ctx.place("flagstone", 3, 2),)

        first = _CallbackModule(_spec("test_first", blocks=("obelisk",)), first_generate)
        second = _CallbackModule(_spec("test_second", blocks=("flagstone",)), second_generate)
        registry = StructureRegistry(modules=[first, second], blocks=blocks)
        manager = StructureManager(
            STRUCTURE_TREE, registry, terrain_key_for_code=_resolver
        )
        self.assertTrue(manager.populate_chunk(_chunk()))
        self.assertEqual(
            observed, {"first_cell_occupied": True, "empty_cell_occupied": False}
        )
        self.assertEqual(
            [block.to_dict() for block in manager.blocks],
            [
                {"kind": "obelisk", "x": 2, "y": 2, "variant": 1},
                {"kind": "flagstone", "x": 3, "y": 2, "variant": 0},
                {"kind": "obelisk", "x": 4, "y": 2, "variant": 0},
            ],
        )
        self.assertEqual(manager.blocking_cells(), ((2, 2), (4, 2)))
        self.assertTrue(manager.blocking_at(2, 2).blocking)
        self.assertIsNone(manager.blocking_at(3, 2))
        self.assertTrue(registry.is_blocking("obelisk"))
        self.assertFalse(registry.is_blocking("flagstone"))
        self.assertEqual(registry.variant_count("obelisk"), 2)

    def test_payload_round_trip_and_loaded_chunks_do_not_regenerate(self) -> None:
        spec = _spec("test_payload", blocks=(WALL_KIND, FLOOR_KIND))
        module = _CallbackModule(
            spec,
            lambda ctx: (
                ctx.place(WALL_KIND, 0, 0, 2),
                ctx.place(FLOOR_KIND, 1, 0, 3),
            ),
        )
        manager = _manager([module])
        manager.populate_chunk(_chunk(0, 0))
        manager.populate_chunk(_chunk(1, 0))
        payload = manager.to_payload()
        self.assertEqual(set(payload), {"version", "populatedChunks", "blocks"})
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["populatedChunks"], ["0,0", "1,0"])
        self.assertEqual(len(payload["blocks"]), 4)
        for entry in payload["blocks"]:
            self.assertEqual(set(entry), BLOCK_KEYS)
        json.dumps(payload)

        def must_not_generate(ctx):
            raise AssertionError("a saved populated chunk was regenerated")

        loaded_module = _CallbackModule(spec, must_not_generate)
        loaded = _manager([loaded_module], state=payload)
        self.assertEqual(loaded_module.calls, [])
        self.assertEqual([b.to_dict() for b in loaded.blocks], payload["blocks"])
        self.assertEqual(loaded.populated_chunks, manager.populated_chunks)
        self.assertFalse(loaded.populate_chunk(_chunk(0, 0)))
        self.assertFalse(loaded.populate_chunk(_chunk(1, 0)))
        self.assertEqual(loaded_module.calls, [])
        self.assertEqual(loaded.to_payload(), payload)
        self.assertEqual(
            loaded.to_payload(),
            {
                "version": 1,
                "populatedChunks": ["0,0", "1,0"],
                "blocks": payload["blocks"],
            },
        )
        self.assertTrue(loaded.blocks[0].blocking)
        self.assertTrue(loaded.blocking_at(0, 0) is not None)
        self.assertTrue(loaded.at(1, 0).spec is not None)

    def test_load_rejects_malformed_state(self) -> None:
        module = _CallbackModule(
            _spec("test_load"),
            lambda ctx: (
                ctx.place(WALL_KIND, 0, 0),
                ctx.place(WALL_KIND, 1, 0, 1),
            ),
        )
        manager = _manager([module])
        manager.populate_chunk(_chunk())
        good = manager.to_payload()

        def mutated(mutator):
            payload = copy.deepcopy(good)
            mutator(payload)
            return payload

        cases = {
            "missing version": mutated(lambda p: p.pop("version")),
            "missing populatedChunks": mutated(lambda p: p.pop("populatedChunks")),
            "missing blocks": mutated(lambda p: p.pop("blocks")),
            "wrong version": mutated(lambda p: p.__setitem__("version", 2)),
            "bool version": mutated(lambda p: p.__setitem__("version", True)),
            "chunks not list": mutated(lambda p: p.__setitem__("populatedChunks", "0,0")),
            "bad chunk key": mutated(lambda p: p.__setitem__("populatedChunks", ["bad"])),
            "duplicate chunk": mutated(lambda p: p.__setitem__("populatedChunks", ["0,0", "0,0"])),
            "blocks not list": mutated(lambda p: p.__setitem__("blocks", {})),
            "unknown kind": mutated(lambda p: p["blocks"][0].__setitem__("kind", "statue")),
            "variant unknown kind": mutated(lambda p: p["blocks"][0].__setitem__("variant", 99)),
            "missing field": mutated(lambda p: p["blocks"][0].pop("variant")),
            "extra field": mutated(lambda p: p["blocks"][0].__setitem__("blocking", True)),
            "bool coordinate": mutated(lambda p: p["blocks"][0].__setitem__("x", True)),
            "string coordinate": mutated(lambda p: p["blocks"][0].__setitem__("x", "0")),
            "duplicate block cell": mutated(
                lambda p: p["blocks"].__setitem__(1, dict(p["blocks"][0]))
            ),
        }
        for label, payload in cases.items():
            with self.subTest(case=label), self.assertRaises((ValueError, TypeError)):
                _manager([], state=payload)
        with self.assertRaises(ValueError):
            _manager([], state=[])


class WorldStructureIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"

    @staticmethod
    def _ruin_registry(chance: float = 1.0) -> StructureRegistry:
        module = RuinedFoundationModule(
            replace(RUINED_FOUNDATION_SPEC, chance=chance)
        )
        return StructureRegistry(modules=[module])

    def test_world_populates_after_terrain_and_views_expose_exact_payload(self) -> None:
        registry = self._ruin_registry()
        world = World.create(
            "performance", self.save_path, structure_registry=registry
        )
        self.assertIs(world.structure_registry, registry)
        self.assertIs(world.structure_manager.registry, registry)
        self.assertIsInstance(world.structures, tuple)
        self.assertGreater(len(world.structures), 0)
        structure_cells = {(block.x, block.y) for block in world.structures}
        actor = world.actors[0]
        self.assertNotIn((actor.x, actor.y), structure_cells)
        self.assertFalse(
            structure_cells & {(entity.x, entity.y) for entity in world.entities}
        )

        terrain_registry = world.generator.registry
        for block in world.structures:
            chunk = world.chunks[(block.x // CHUNK_SIZE, block.y // CHUNK_SIZE)]
            code = chunk.tile(block.x % CHUNK_SIZE, block.y % CHUNK_SIZE)
            terrain_key = terrain_registry.decode(code)[0].spec.key
            self.assertIn(terrain_key, RUINED_FOUNDATION_TERRAINS)
            self.assertEqual(set(block.to_dict()), BLOCK_KEYS)

        blocking = [block for block in world.structures if block.blocking]
        self.assertTrue(blocking)
        self.assertTrue(
            any(block.kind in (WALL_KIND, PILLAR_KIND) for block in blocking)
        )
        self.assertTrue(
            any(block.kind in (FLOOR_KIND, RUBBLE_KIND) for block in world.structures)
        )

        view = world.view_snapshot(actor.actor_id, 21, 11)
        x0, y0 = view["view"]["x0"], view["view"]["y0"]
        x1, y1 = x0 + 21 - 1, y0 + 11 - 1
        expected = [
            block.to_dict()
            for block in world.structures
            if x0 <= block.x <= x1 and y0 <= block.y <= y1
        ]
        self.assertEqual(view["structures"], expected)
        self.assertTrue(view["structures"])
        self.assertTrue(all(set(entry) == BLOCK_KEYS for entry in view["structures"]))
        self.assertTrue(all(x0 <= entry["x"] <= x1 and y0 <= entry["y"] <= y1 for entry in view["structures"]))

        observation = world.observation_snapshot(actor.actor_id, 2)
        area = observation["area"]
        ax1 = area["x0"] + area["width"] - 1
        ay1 = area["y0"] + area["height"] - 1
        expected_observation = [
            block.to_dict()
            for block in world.structures
            if area["x0"] <= block.x <= ax1 and area["y0"] <= block.y <= ay1
        ]
        self.assertEqual(observation["structures"], expected_observation)
        self.assertTrue(all(set(entry) == BLOCK_KEYS for entry in observation["structures"]))
        self.assertEqual(world.observation_snapshot("missing", 2)["structures"], [])
        self.assertNotIn("structures", world.world_snapshot())

    def test_actor_movement_and_both_probes_respect_blocking_structures(self) -> None:
        registry = self._ruin_registry()
        base = World.create("performance", self.save_path, structure_registry=registry)
        base.view_snapshot(base.actors[0].actor_id, 41, 25)
        structure_cells = {(block.x, block.y) for block in base.structures}
        blocking_cells = {cell for cell in structure_cells if base.structure_manager.blocking_at(*cell)}
        actor_cells = {(actor.x, actor.y) for actor in base.actors}
        start = block = None
        for candidate in base.structures:
            if not candidate.blocking:
                continue
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                sx, sy = candidate.x + dx, candidate.y + dy
                if (sx, sy) in structure_cells or (sx, sy) in actor_cells:
                    continue
                chunk = base.chunks[(sx // CHUNK_SIZE, sy // CHUNK_SIZE)]
                code = chunk.tile(sx % CHUNK_SIZE, sy % CHUNK_SIZE)
                if base.chunk_manager.is_walkable(code):
                    start, block = (sx, sy), candidate
                    break
            if block is not None:
                break
        self.assertIsNotNone(block)
        self.assertIsNotNone(start)

        probe_path = Path(self.temp.name) / "probe.msgpack"
        probe = World(
            seed="performance",
            save_path=probe_path,
            actors=[Actor("probe", "human", "Probe", start[0], start[1], 0)],
            structure_registry=self._ruin_registry(),
        )
        resolved = probe.blocking_structure_at(block.x, block.y)
        self.assertIsNotNone(resolved)
        self.assertTrue(resolved.blocking)
        self.assertEqual(probe.structures_at(block.x, block.y), (resolved,))
        self.assertFalse(probe._probe_surface(block.x, block.y)[0])
        self.assertEqual(probe._probe_creature_surface(block.x, block.y), (False, False))

        moved = probe.apply_command(
            "probe",
            {
                "action": "move",
                "dx": block.x - start[0],
                "dy": block.y - start[1],
                "steps": 1,
            },
        )
        self.assertEqual(moved["result"]["moved"], 0)
        self.assertEqual(moved["result"]["blockedBy"]["kind"], "terrain")
        self.assertEqual((probe.require_actor("probe").x, probe.require_actor("probe").y), start)

        walkable_block = next((b for b in probe.structures if not b.blocking), None)
        if walkable_block is None:
            probe._populate_chunk(block.x // CHUNK_SIZE, block.y // CHUNK_SIZE)
            walkable_block = next((b for b in probe.structures if not b.blocking), None)
        self.assertIsNotNone(walkable_block)
        self.assertEqual(
            probe.structures_at(walkable_block.x, walkable_block.y), (walkable_block,)
        )
        self.assertIsNone(probe.blocking_structure_at(walkable_block.x, walkable_block.y))
        self.assertTrue(probe._probe_surface(walkable_block.x, walkable_block.y)[0])
        self.assertEqual(
            probe._probe_creature_surface(walkable_block.x, walkable_block.y),
            (True, False),
        )

    def test_entity_population_skips_structure_cells(self) -> None:
        empty_registry = StructureRegistry(modules=[])
        baseline_path = Path(self.temp.name) / "baseline.msgpack"
        # A mild-grassland seed so climate-aware trees exist at the origin.
        baseline = World.create(
            "forest-warm-197", baseline_path, structure_registry=empty_registry
        )
        self.assertEqual(baseline.structures, ())
        entity = next(
            entity
            for entity in baseline.entities
            if entity.x // CHUNK_SIZE == 0 and entity.y // CHUNK_SIZE == 0
        )
        entity_cell = (entity.x, entity.y)

        def place_on_entity(ctx: StructureContext):
            if (ctx.chunk_x, ctx.chunk_y) != (0, 0):
                return ()
            lx, ly = entity_cell[0] % CHUNK_SIZE, entity_cell[1] % CHUNK_SIZE
            if ctx.is_occupied(lx, ly):
                return ()
            return (ctx.place(WALL_KIND, lx, ly),)

        fixed = _CallbackModule(_spec("test_entity_skip"), place_on_entity)
        world = World.create(
            "forest-warm-197",
            self.save_path,
            structure_registry=StructureRegistry(modules=[fixed]),
        )
        placed = world.structure_manager.at(*entity_cell)
        self.assertIsNotNone(placed)
        self.assertEqual(placed.kind, WALL_KIND)
        world_entity_cells = {(item.x, item.y) for item in world.entities}
        world_structure_cells = {(block.x, block.y) for block in world.structures}
        self.assertNotIn(entity_cell, world_entity_cells)
        self.assertFalse(world_entity_cells & world_structure_cells)

    def test_save_format_7_requires_structures_and_load_reuses_saved_blocks(self) -> None:
        registry = self._ruin_registry()
        world = World.create("performance", self.save_path, structure_registry=registry)
        saved_blocks = [block.to_dict() for block in world.structures]
        self.assertTrue(saved_blocks)
        payload = read_save_payload(self.save_path)
        self.assertEqual(payload["format"], 8)
        self.assertEqual(SAVE_FORMAT, 8)
        self.assertEqual(set(payload["structures"]), {"version", "populatedChunks", "blocks"})
        self.assertEqual(payload["structures"]["version"], 1)
        self.assertEqual(payload["structures"]["populatedChunks"], ["0,0"])
        self.assertEqual(payload["structures"]["blocks"], saved_blocks)
        for entry in payload["structures"]["blocks"]:
            self.assertEqual(set(entry), BLOCK_KEYS)

        legacy = copy.deepcopy(payload)
        legacy["format"] = 6
        write_save_payload(self.save_path, legacy)
        with self.assertRaises(SaveError):
            World.load(self.save_path)
        missing = copy.deepcopy(payload)
        missing.pop("structures")
        write_save_payload(self.save_path, missing)
        with self.assertRaises(SaveError):
            World.load(self.save_path)
        bad_version = copy.deepcopy(payload)
        bad_version["structures"]["version"] = 2
        write_save_payload(self.save_path, bad_version)
        with self.assertRaises(SaveError):
            World.load(self.save_path)
        null_structures = copy.deepcopy(payload)
        null_structures["structures"] = None
        write_save_payload(self.save_path, null_structures)
        with self.assertRaises(SaveError):
            World.load(self.save_path)
        write_save_payload(self.save_path, payload)

        def must_not_generate(ctx):
            raise AssertionError("saved populated chunk was regenerated on load")

        bomb = _CallbackModule(_spec("test_bomb", chance=1.0), must_not_generate)
        bomb_registry = StructureRegistry(modules=[bomb])
        loaded = World.load(self.save_path, structure_registry=bomb_registry)
        self.assertIs(loaded.structure_registry, bomb_registry)
        self.assertEqual([block.to_dict() for block in loaded.structures], saved_blocks)
        self.assertEqual(loaded.structure_manager.populated_chunks, ((0, 0),))
        loaded.ensure_rect(0, 0, CHUNK_SIZE, CHUNK_SIZE, save=False)
        self.assertEqual(bomb.calls, [])
        self.assertEqual([block.to_dict() for block in loaded.structures], saved_blocks)
        self.assertFalse(loaded.structure_manager.populate_chunk(loaded.chunks[(0, 0)]))

    def test_lazy_generation_persists_revision_and_is_idempotent_under_threads(self) -> None:
        registry = self._ruin_registry()
        world = World.create("performance", self.save_path, structure_registry=registry)
        x0, y0, width, height = 160, 160, 20, 20
        before_revision = world.revision
        created = world.ensure_rect(x0, y0, width, height)
        self.assertEqual(created, 4)
        self.assertGreater(world.revision, before_revision)
        payload = read_save_payload(self.save_path)
        populated = set(payload["structures"]["populatedChunks"])
        for cy in (10, 11):
            for cx in (10, 11):
                self.assertIn(chunk_key(cx, cy), populated)
        self.assertEqual(
            payload["structures"]["blocks"],
            [block.to_dict() for block in world.structures],
        )
        self.assertEqual(
            [block.to_dict() for block in world.structure_manager.blocks_in_rect(x0, y0, x0 + width - 1, y0 + height - 1)],
            [
                entry
                for entry in payload["structures"]["blocks"]
                if x0 <= entry["x"] < x0 + width and y0 <= entry["y"] < y0 + height
            ],
        )

        revision = world.revision
        snapshot = self.save_path.read_bytes()
        self.assertEqual(world.ensure_rect(x0, y0, width, height), 0)
        self.assertEqual(world.revision, revision)
        self.assertEqual(self.save_path.read_bytes(), snapshot)

        loaded = World.load(self.save_path, structure_registry=registry)
        self.assertEqual(
            [block.to_dict() for block in loaded.structures],
            payload["structures"]["blocks"],
        )
        loaded_revision = loaded.revision
        self.assertEqual(loaded.ensure_rect(x0, y0, width, height), 0)
        self.assertEqual(loaded.revision, loaded_revision)
        self.assertEqual(
            [block.to_dict() for block in loaded.structures],
            payload["structures"]["blocks"],
        )

        concurrent_path = Path(self.temp.name) / "concurrent.msgpack"
        concurrent = World.create(
            "performance", concurrent_path, structure_registry=registry
        )
        errors: list[BaseException] = []
        barrier = threading.Barrier(4)

        def worker() -> None:
            try:
                barrier.wait(timeout=15)
                concurrent.ensure_rect(320, 320, CHUNK_SIZE, CHUNK_SIZE)
            except BaseException as error:  # noqa: BLE001 - collected for assertion
                errors.append(error)

        threads = [
            threading.Thread(target=worker, name=f"structure-populate-{index}", daemon=True)
            for index in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        self.assertEqual(errors, [])
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        concurrent_payload = read_save_payload(concurrent_path)
        block_cells = [
            (entry["x"], entry["y"])
            for entry in concurrent_payload["structures"]["blocks"]
        ]
        self.assertEqual(len(block_cells), len(set(block_cells)))
        self.assertIn(chunk_key(20, 20), concurrent_payload["structures"]["populatedChunks"])
        self.assertTrue(
            concurrent.structure_manager.is_populated(20, 20)
        )
        self.assertEqual(
            [block.to_dict() for block in concurrent.structures],
            concurrent_payload["structures"]["blocks"],
        )


class WorldStructureFlowerTests(unittest.TestCase):
    """Flowers never hide under structure blocks or regrow through them."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"
        self.empty_registry = StructureRegistry(modules=[])
        self.baseline = World.create(
            "performance",
            Path(self.temp.name) / "baseline.msgpack",
            structure_registry=self.empty_registry,
        )
        registry = self.baseline.generator.registry
        self.flower_code = registry.encode(FLOWER_TERRAIN_ID, FLOWER_VARIANT)
        self.plain_code = registry.encode(
            FLOWER_TERRAIN_ID, FLOWER_PICKED_VARIANT
        )

    def _flower_cells(self) -> list[tuple[int, int]]:
        chunk = self.baseline.chunks[(0, 0)]
        return [
            (x, y)
            for y in range(CHUNK_SIZE)
            for x in range(CHUNK_SIZE)
            if chunk.tile(x, y) == self.flower_code
        ]

    def test_wall_and_floor_on_flower_grass_clears_only_structure_cells(self) -> None:
        actor = self.baseline.actors[0]
        flowers = [cell for cell in self._flower_cells() if cell != (actor.x, actor.y)]
        self.assertGreaterEqual(len(flowers), 5)
        kinds = (WALL_KIND, PILLAR_KIND, FLOOR_KIND, RUBBLE_KIND)
        occupied = flowers[: len(kinds)]
        untouched = flowers[len(kinds)]
        placements = dict(zip(kinds, occupied))

        def place_on_flowers(ctx: StructureContext):
            if (ctx.chunk_x, ctx.chunk_y) != (0, 0):
                return ()
            return tuple(
                ctx.place(kind, x, y, 0)
                for kind, (x, y) in placements.items()
            )

        module = _CallbackModule(
            _spec("test_flower_clear", blocks=kinds), place_on_flowers
        )
        registry = StructureRegistry(modules=[module])
        world = World.create(
            "performance", self.save_path, structure_registry=registry
        )
        self.assertEqual({block.kind for block in world.structures}, set(kinds))
        for kind, cell in placements.items():
            block = world.structure_manager.at(*cell)
            self.assertIsNotNone(block)
            self.assertEqual(block.kind, kind)
            self.assertEqual(world.tile_code(*cell), self.plain_code)
        self.assertEqual(world.tile_code(*untouched), self.flower_code)

        payload = read_save_payload(self.save_path)
        tiles = payload["chunks"]["0,0"]["tiles"]
        for x, y in occupied:
            self.assertEqual(tiles[y][x], self.plain_code)
        self.assertEqual(tiles[untouched[1]][untouched[0]], self.flower_code)
        self.assertEqual(
            payload["structures"]["blocks"],
            [block.to_dict() for block in world.structures],
        )

        loaded = World.load(self.save_path, structure_registry=registry)
        for x, y in occupied:
            self.assertEqual(loaded.tile_code(x, y), self.plain_code)
        self.assertEqual(loaded.tile_code(*untouched), self.flower_code)
        self.assertEqual(
            [block.to_dict() for block in loaded.structures],
            payload["structures"]["blocks"],
        )

    def test_interact_skips_flower_under_structure_and_harvests_other_flowers(self) -> None:
        chunk = self.baseline.chunks[(0, 0)]
        choice = None
        for target in sorted(self._flower_cells()):
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                actor_cell = (target[0] - dx, target[1] - dy)
                other = (target[0] - 2 * dx, target[1] - 2 * dy)
                if not all(
                    0 <= x < CHUNK_SIZE and 0 <= y < CHUNK_SIZE
                    for x, y in (actor_cell, other)
                ):
                    continue
                if (
                    self.baseline.chunk_manager.is_walkable(chunk.tile(*actor_cell))
                    and self.baseline.chunk_manager.is_walkable(chunk.tile(*other))
                ):
                    choice = target, actor_cell, other
                    break
            if choice is not None:
                break
        self.assertIsNotNone(choice, "seed performance needs an adjacent walkable flower site")
        target, actor_cell, other = choice

        def place_floor(ctx: StructureContext):
            if (ctx.chunk_x, ctx.chunk_y) != (0, 0):
                return ()
            return (ctx.place(FLOOR_KIND, *target),)

        module = _CallbackModule(
            _spec("test_flower_interact", blocks=(FLOOR_KIND,)), place_floor
        )
        world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[Actor("flower-test", "human", "Flower Test", *actor_cell, 0)],
            structure_registry=StructureRegistry(modules=[module]),
        )
        world.ensure_rect(actor_cell[0], actor_cell[1], 1, 1)
        self.assertEqual(world.structure_manager.at(*target).kind, FLOOR_KIND)
        self.assertEqual(world.tile_code(*target), self.plain_code)

        for dx, dy in INTERACT_OFFSETS:
            world.set_tile_code(
                actor_cell[0] + dx, actor_cell[1] + dy, self.plain_code
            )
        world.set_tile_code(*other, self.flower_code)

        response = world.apply_command("flower-test", {"action": "interact"})
        collected = response["result"]["collected"]
        self.assertIsNotNone(collected)
        self.assertEqual(collected["item"], FLOWER_ITEM_ID)
        self.assertEqual(collected["source"]["kind"], "flower")
        self.assertEqual(
            (collected["source"]["x"], collected["source"]["y"]), other
        )
        self.assertEqual(world.tile_code(*target), self.plain_code)
        self.assertEqual(world.tile_code(*other), self.plain_code)
        self.assertEqual(set(world.flower_regrowth_pending()), {other})

        response = world.apply_command("flower-test", {"action": "interact"})
        self.assertIsNone(response["result"]["collected"])
        self.assertEqual(
            [stack for stack in world.inventory_snapshot("flower-test")["right_hand"] if stack],
            [{"item": FLOWER_ITEM_ID, "count": 1}],
        )

    def test_saved_existing_structures_clear_regrowth_and_survive_reload(self) -> None:
        world = World.create(
            "performance", self.save_path, structure_registry=self.empty_registry
        )
        actor = world.actors[0]
        actor_id = actor.actor_id
        structure_cell = (actor.x, actor.y)
        other_cell = (actor.x + 1, actor.y)
        world.set_tile_code(*structure_cell, self.flower_code)
        world.set_tile_code(*other_cell, self.flower_code)
        for expected_cell in (structure_cell, other_cell):
            harvested = world.apply_command(actor_id, {"action": "interact"})
            self.assertEqual(
                harvested["result"]["collected"]["item"], FLOWER_ITEM_ID
            )
            source = harvested["result"]["collected"]["source"]
            self.assertEqual((source["x"], source["y"]), expected_cell)
        pending = world.flower_regrowth_pending()
        self.assertEqual(set(pending), {structure_cell, other_cell})
        due = pending[other_cell]

        # Simulate an older save: the chunk was already populated and still
        # carries a flower timer under a saved structure block.
        payload = read_save_payload(self.save_path)
        payload["structures"] = {
            "version": 1,
            "populatedChunks": ["0,0"],
            "blocks": [
                {
                    "kind": FLOOR_KIND,
                    "x": structure_cell[0],
                    "y": structure_cell[1],
                    "variant": 0,
                }
            ],
        }
        write_save_payload(self.save_path, payload)

        loaded = World.load(
            self.save_path, structure_registry=self.empty_registry
        )
        self.assertEqual(loaded.tile_code(*structure_cell), self.plain_code)
        self.assertEqual(
            loaded.flower_regrowth_pending(), {structure_cell: pending[structure_cell], other_cell: due}
        )
        revision_before = loaded.revision
        self.assertEqual(loaded.ensure_rect(0, 0, CHUNK_SIZE, CHUNK_SIZE), 0)
        self.assertGreater(loaded.revision, revision_before)
        self.assertEqual(loaded.flower_regrowth_pending(), {other_cell: due})
        self.assertEqual(loaded.tile_code(*structure_cell), self.plain_code)
        self.assertEqual(loaded.tile_code(*other_cell), self.plain_code)
        self.assertEqual(
            loaded.structure_manager.at(*structure_cell).kind, FLOOR_KIND
        )

        saved = read_save_payload(self.save_path)
        self.assertEqual(set(saved["flower_regrowth"]), {f"{other_cell[0]},{other_cell[1]}"})
        self.assertEqual(
            saved["chunks"]["0,0"]["tiles"][structure_cell[1] % CHUNK_SIZE][
                structure_cell[0] % CHUNK_SIZE
            ],
            self.plain_code,
        )
        self.assertEqual(
            saved["structures"]["blocks"], payload["structures"]["blocks"]
        )

        revision_after = loaded.revision
        snapshot = self.save_path.read_bytes()
        self.assertEqual(loaded.ensure_rect(0, 0, CHUNK_SIZE, CHUNK_SIZE), 0)
        self.assertEqual(loaded.revision, revision_after)
        self.assertEqual(self.save_path.read_bytes(), snapshot)

        reloaded = World.load(
            self.save_path, structure_registry=self.empty_registry
        )
        self.assertEqual(reloaded.flower_regrowth_pending(), {other_cell: due})
        self.assertEqual(reloaded.tile_code(*structure_cell), self.plain_code)
        self.assertEqual(reloaded.tick_flower_regrowth(due - 0.01), [])
        self.assertEqual(reloaded.tile_code(*structure_cell), self.plain_code)
        self.assertEqual(reloaded.tick_flower_regrowth(due), [other_cell])
        self.assertEqual(reloaded.tile_code(*other_cell), self.flower_code)
        self.assertEqual(reloaded.tile_code(*structure_cell), self.plain_code)
        self.assertEqual(reloaded.flower_regrowth_pending(), {})
        self.assertEqual(
            reloaded.structure_manager.at(*structure_cell).kind, FLOOR_KIND
        )

        final = World.load(
            self.save_path, structure_registry=self.empty_registry
        )
        self.assertEqual(final.flower_regrowth_pending(), {})
        self.assertEqual(final.tile_code(*structure_cell), self.plain_code)
        self.assertEqual(final.tile_code(*other_cell), self.flower_code)


if __name__ == "__main__":
    unittest.main()
