"""Offscreen UI smoke tests for entity and creature rendering/parsing."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from adventure.actors import Actor
from adventure.api import GameApiServer
from adventure.client import RemoteWorld
from adventure.ui import GameCanvas, MainWindow, apply_dark_theme
from adventure.world import World


class _FakeWorld:
    """Minimal RemoteWorld stand-in for sprite and motion tests."""

    def __init__(self, *, actors=None, entities=(), creatures=()) -> None:
        self.generator = "terrain-v2"
        self.actor_id = "self"
        self.actors = tuple(
            actors
            or [
                SimpleNamespace(
                    actor_id="self",
                    kind="human",
                    name="Human",
                    x=0,
                    y=0,
                    steps=0,
                )
            ]
        )
        self.entities = tuple(entities)
        self.creatures = tuple(creatures)
        self.tile_code = lambda x, y: 0
        self.speech_for = lambda actor_id: None
        self.refresh_view = lambda cols, rows: 0

    @property
    def self_actor(self):
        return next(
            (actor for actor in self.actors if actor.actor_id == self.actor_id),
            None,
        )


def _creature(kind: str, variant: int = 0, x: int = 10, y: int = 10, facing: str = "east"):
    return SimpleNamespace(
        creature_id=f"{kind}:{variant}",
        kind=kind,
        x=x,
        y=y,
        variant=variant,
        facing=facing,
        next_move_at=0.0,
        sequence=0,
    )


class EntitySpriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.canvas = GameCanvas(_FakeWorld())

    def tearDown(self) -> None:
        self.canvas._motion_timer.stop()
        self.canvas._ambient_timer.stop()
        self.canvas.close()

    def _render(self, draw, now: float) -> bytes:
        image = QImage(120, 120, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            draw(painter, now)
        finally:
            painter.end()
        return bytes(image.constBits())

    def test_tree_and_bush_variants_render_and_animate(self) -> None:
        for variant in range(4):
            entity = SimpleNamespace(
                entity_id=f"tree:{variant}",
                kind="tree",
                x=3,
                y=4,
                variant=variant,
            )
            image = self._render(
                lambda painter, now, entity=entity: self.canvas._draw_tree(
                    painter, 60.0, 70.0, entity, now
                ),
                10.0,
            )
            self.assertTrue(any(image))
        tree = SimpleNamespace(
            entity_id="tree:animate",
            kind="tree",
            x=3,
            y=4,
            variant=0,
        )
        first = self._render(
            lambda painter, now: self.canvas._draw_tree(
                painter, 60.0, 70.0, tree, now
            ),
            10.0,
        )
        later = self._render(
            lambda painter, now: self.canvas._draw_tree(
                painter, 60.0, 70.0, tree, now
            ),
            10.6,
        )
        self.assertNotEqual(first, later)

        for variant in range(3):
            for mature in (True, False):
                bush = SimpleNamespace(
                    entity_id=f"bush:{variant}:{mature}",
                    kind="raspberry_bush",
                    x=3,
                    y=4,
                    variant=variant,
                    mature=mature,
                    regrow_at=None,
                )
                image = self._render(
                    lambda painter, now, bush=bush: self.canvas._draw_raspberry_bush(
                        painter, 60.0, 70.0, bush, now
                    ),
                    10.0,
                )
                self.assertTrue(any(image))
        mature_bush = SimpleNamespace(
            entity_id="bush:animate",
            kind="raspberry_bush",
            x=3,
            y=4,
            variant=0,
            mature=True,
            regrow_at=None,
        )
        first = self._render(
            lambda painter, now: self.canvas._draw_raspberry_bush(
                painter, 60.0, 70.0, mature_bush, now
            ),
            10.0,
        )
        later = self._render(
            lambda painter, now: self.canvas._draw_raspberry_bush(
                painter, 60.0, 70.0, mature_bush, now
            ),
            10.6,
        )
        self.assertNotEqual(first, later)

    def test_rock_and_stump_variants_render_distinctly(self) -> None:
        rock_images: list[bytes] = []
        for variant in range(4):
            rock = SimpleNamespace(
                entity_id=f"rock:{variant}",
                kind="rock",
                x=3,
                y=4,
                variant=variant,
            )
            image = self._render(
                lambda painter, now, rock=rock: self.canvas._draw_rock(
                    painter, 60.0, 70.0, rock, now
                ),
                10.0,
            )
            self.assertTrue(any(image))
            rock_images.append(image)
        self.assertEqual(len(set(rock_images)), 4)

        stump_images: list[bytes] = []
        for variant in range(3):
            stump = SimpleNamespace(
                entity_id=f"stump:{variant}",
                kind="stump",
                x=3,
                y=4,
                variant=variant,
            )
            image = self._render(
                lambda painter, now, stump=stump: self.canvas._draw_stump(
                    painter, 60.0, 70.0, stump, now
                ),
                10.0,
            )
            self.assertTrue(any(image))
            stump_images.append(image)
        self.assertEqual(len(set(stump_images)), 3)
        self.assertTrue(set(rock_images).isdisjoint(set(stump_images)))

    def test_scenery_draws_rocks_and_stumps_below_bushes_and_trees(self) -> None:
        entities = (
            SimpleNamespace(entity_id="tree:order", kind="tree", x=1, y=4, variant=0),
            SimpleNamespace(
                entity_id="bush:order",
                kind="raspberry_bush",
                x=2,
                y=4,
                variant=0,
                mature=True,
                regrow_at=None,
            ),
            SimpleNamespace(entity_id="rock:order", kind="rock", x=3, y=4, variant=2),
            SimpleNamespace(entity_id="stump:order", kind="stump", x=4, y=4, variant=1),
        )
        canvas = GameCanvas(_FakeWorld(entities=entities))
        calls: list[tuple[str, int]] = []
        canvas._draw_rock = lambda painter, cx, cy, entity, now: calls.append(
            ("rock", int(entity.variant))
        )
        canvas._draw_stump = lambda painter, cx, cy, entity, now: calls.append(
            ("stump", int(entity.variant))
        )
        canvas._draw_raspberry_bush = lambda painter, cx, cy, entity, now: calls.append(
            ("bush", int(entity.variant))
        )
        canvas._draw_tree = lambda painter, cx, cy, entity, now: calls.append(
            ("tree", int(entity.variant))
        )
        image = QImage(120, 120, QImage.Format.Format_ARGB32)
        image.fill(0)
        painter = QPainter(image)
        try:
            canvas._draw_scenery(painter, 10.0, -2.0, -1.0, 0, 0, 8, 6)
        finally:
            painter.end()
        self.assertEqual(
            calls,
            [("rock", 2), ("stump", 1), ("bush", 0), ("tree", 0)],
        )
        canvas._motion_timer.stop()
        canvas._ambient_timer.stop()
        canvas.close()

    def test_rabbit_bird_and_fox_sprites_render_and_animate(self) -> None:
        draw_functions = {
            "rabbit": self.canvas._draw_rabbit,
            "bird": self.canvas._draw_bird,
            "fox": self.canvas._draw_fox,
        }
        variant_counts = {"rabbit": 3, "bird": 3, "fox": 2}
        for kind, count in variant_counts.items():
            for variant in range(count):
                for facing in ("east", "west"):
                    creature = _creature(kind, variant, facing=facing)
                    image = self._render(
                        lambda painter, now, creature=creature, kind=kind: draw_functions[kind](
                            painter, 60.0, 70.0, creature, now, None
                        ),
                        10.0,
                    )
                    self.assertTrue(any(image))
            creature = _creature(kind, 0, facing="east")
            first = self._render(
                lambda painter, now, creature=creature, kind=kind: draw_functions[kind](
                    painter, 60.0, 70.0, creature, now, None
                ),
                10.0,
            )
            later = self._render(
                lambda painter, now, creature=creature, kind=kind: draw_functions[kind](
                    painter, 60.0, 70.0, creature, now, None
                ),
                10.5,
            )
            self.assertNotEqual(first, later, f"{kind} idle animation did not change")

    def test_creature_motion_sync_interpolates_and_removes(self) -> None:
        rabbit = _creature("rabbit", 0, x=2, y=3)
        fake_world = _FakeWorld(creatures=[rabbit])
        canvas = GameCanvas(fake_world)
        now = time.monotonic()
        canvas._sync_creature_motions(now)
        motion = canvas._creature_motions["rabbit:0"]
        self.assertEqual((motion.target_x, motion.target_y), (2.0, 3.0))
        self.assertEqual(motion.duration, 0.0)
        rabbit.x, rabbit.y = 4, 3
        canvas._sync_creature_motions(now + 0.5)
        self.assertEqual((motion.target_x, motion.target_y), (4.0, 3.0))
        self.assertGreater(motion.duration, 0.0)
        raster = self._render(
            lambda painter, _now: canvas._draw_rabbit(
                painter, 60.0, 70.0, rabbit, now + 0.5, motion
            ),
            now + 0.5,
        )
        self.assertTrue(any(raster))
        fake_world.creatures = ()
        canvas._sync_creature_motions(now + 1.0)
        self.assertNotIn("rabbit:0", canvas._creature_motions)
        canvas._motion_timer.stop()
        canvas._ambient_timer.stop()


class EntityCanvasIntegrationTests(unittest.TestCase):
    """UI -> RemoteWorld -> HTTP -> World with entities and creatures visible."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        entities = {
            "populatedChunks": ["0,0"],
            "list": [
                {"id": "tree:ui", "kind": "tree", "x": 9, "y": 8, "variant": 1},
                {
                    "id": "bush:ui",
                    "kind": "raspberry_bush",
                    "x": 8,
                    "y": 9,
                    "variant": 2,
                    "mature": True,
                    "regrowAt": None,
                },
                {"id": "rock:ui", "kind": "rock", "x": 10, "y": 8, "variant": 3},
                {"id": "stump:ui", "kind": "stump", "x": 11, "y": 9, "variant": 2},
            ],
        }
        ecology = {
            "version": 1,
            "local": [
                {
                    "x": 0,
                    "y": 0,
                    "updatedAt": 0.0,
                    "forage": {},
                    "populations": {"rabbit": 1},
                    "agents": [
                        {
                            "id": "rabbit:ui",
                            "kind": "rabbit",
                            "x": 9,
                            "y": 9,
                            "variant": 0,
                            "facing": "west",
                            "nextMoveAt": 40.0,
                            "sequence": 2,
                        },
                        {
                            "id": "bird:ui",
                            "kind": "bird",
                            "x": 9,
                            "y": 7,
                            "variant": 1,
                            "facing": "east",
                            "nextMoveAt": 40.0,
                            "sequence": 0,
                        },
                        {
                            "id": "fox:ui",
                            "kind": "fox",
                            "x": 7,
                            "y": 8,
                            "variant": 0,
                            "facing": "east",
                            "nextMoveAt": 40.0,
                            "sequence": 0,
                        },
                    ],
                }
            ],
            "macro": [],
        }
        self.world = World(
            seed="performance",
            save_path=self.save_path,
            actors=[Actor("actor-1", "human", "Human", 8, 8, 0)],
            entities=entities,
            ecology=ecology,
        )
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(11, 7)
        self.window = MainWindow(self.remote)
        if self.window._poll_timer is not None:
            self.window._poll_timer.stop()
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas

    def tearDown(self) -> None:
        self.window.close()
        self.app.processEvents()
        self.remote.release_controller()

    def test_real_world_entities_and_creatures_render_with_ambient_animation(self) -> None:
        self.assertGreaterEqual(self.remote.entity_count, 4)
        self.assertTrue({"rock", "stump"}.issubset({entity.kind for entity in self.remote.entities}))
        self.assertGreaterEqual(self.remote.creature_count, 3)
        self.assertIn("rabbit:ui", self.canvas._creature_motions)
        self.assertIn("bird:ui", self.canvas._creature_motions)
        self.assertIn("fox:ui", self.canvas._creature_motions)
        image = self.canvas.grab()
        self.assertFalse(image.isNull())
        self.assertTrue(self.canvas._ambient_timer.isActive())
        self.window.close()
        self.app.processEvents()
        self.assertFalse(self.canvas._ambient_timer.isActive())


if __name__ == "__main__":
    unittest.main()
