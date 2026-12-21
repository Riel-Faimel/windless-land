import os
import tempfile
import threading
import time
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Keep UI tests headless while still using the installed Windows fonts.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adventure.api import GameApiServer
from adventure.client import RemoteWorld
from adventure.client_session import ClientSession
from adventure.remote_worker import RemoteConnection, RemoteWorker
from adventure.terrain import VARIANTS_PER_TERRAIN, get_generator_appearance
from adventure.ui import (
    CELL_SIZE,
    GameCanvas,
    MainWindow,
    _ActorMotion,
    _path_cells,
    apply_dark_theme,
)
from adventure.world import World

# The terrain field model is being implemented separately; real World
# generation tests stay marked blocked until it exists, while canvas tests
# below use a minimal fake RemoteWorld and always run.
_WORLD_GENERATION_READY = find_spec("adventure.terrain.fields.model") is not None


@unittest.skipUnless(
    _WORLD_GENERATION_READY,
    "blocked: adventure.terrain.fields.model is still being implemented",
)
class WorldUiTests(unittest.TestCase):
    """Exercise the production path: UI -> RemoteWorld -> HTTP -> World."""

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
        # A seed with a wide walkable plain around the origin, so the UI
        # motion tests are about interpolation/input rather than pathfinding.
        self.world = World.create("performance", self.save_path, name="UI 测试世界")
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.window = MainWindow(self.remote)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.window.close()
        self.remote.release_controller()
        self.app.processEvents()

    def _actor(self):
        return self.world.require_actor(self.remote.actor_id)

    def test_arrow_keys_move_and_the_server_persists(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Up)
        self.app.processEvents()

        actor = self._actor()
        self.assertEqual((actor.x, actor.y), (2, -1))
        self.assertEqual(actor.steps, 3)
        self.assertIn("位置  (2, -1)", self.window.stats_label.text())
        self.assertIn("角色 1", self.window.stats_label.text())
        self.assertIn("performance", self.window.seed_label.text())
        self.assertIn("UI 测试世界", self.window.windowTitle())

        loaded = World.load(self.save_path)
        loaded_actor = loaded.require_actor(self.remote.actor_id)
        self.assertEqual((loaded_actor.x, loaded_actor.y, loaded_actor.steps), (2, -1, 3))

    def test_wasd_keys_move_and_the_server_persists(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_D)
        QTest.keyClick(self.canvas, Qt.Key.Key_A)
        QTest.keyClick(self.canvas, Qt.Key.Key_W)
        QTest.keyClick(self.canvas, Qt.Key.Key_S)
        self.app.processEvents()

        actor = self._actor()
        self.assertEqual((actor.x, actor.y, actor.steps), (0, 0, 4))
        loaded = World.load(self.save_path)
        loaded_actor = loaded.require_actor(self.remote.actor_id)
        self.assertEqual(
            (loaded_actor.x, loaded_actor.y, loaded_actor.steps),
            (0, 0, 4),
        )

    def test_holding_a_direction_key_repeats_at_walk_cadence(self) -> None:
        QTest.keyPress(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertEqual(self._actor().x, 1)
        self.assertGreaterEqual(self.canvas._move_repeat_timer.interval(), 100)
        QTest.qWait(240)
        moved_while_held = self._actor().x
        # The old OS key-repeat path produced dozens of moves in this window.
        self.assertGreaterEqual(moved_while_held, 2)
        self.assertLessEqual(moved_while_held, 5)
        QTest.keyRelease(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        released_x = self._actor().x
        QTest.qWait(280)
        self.assertEqual(self._actor().x, released_x)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())

    def test_walking_generates_new_chunks_and_persists_them(self) -> None:
        initial_chunks = self.world.chunk_count
        for _ in range(60):
            QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertEqual(self._actor().x, 60)
        self.assertGreater(self.world.chunk_count, initial_chunks)
        loaded = World.load(self.save_path)
        self.assertEqual((loaded.require_actor(self.remote.actor_id).x, loaded.require_actor(self.remote.actor_id).y), (60, 0))
        self.assertEqual(set(loaded.chunks), set(self.world.chunks))

    def test_all_terrain_v2_variants_are_rendered(self) -> None:
        self.assertEqual(self.remote.generator, "terrain-v2")
        appearances = get_generator_appearance("terrain-v2")
        expected_codes = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id, appearance in appearances.items()
            for variant in range(len(appearance.palette))
        }
        self.assertEqual(len(expected_codes), 6 * 4)
        self.assertEqual(set(self.canvas._tile_pixmaps), expected_codes)
        self.assertTrue(all(not pixmap.isNull() for pixmap in self.canvas._tile_pixmaps.values()))

    def test_chunk_boundary_button_and_c_key_toggle_overlay(self) -> None:
        self.assertFalse(self.canvas.show_chunk_borders)
        self.window.chunk_button.click()
        self.assertTrue(self.canvas.show_chunk_borders)
        self.assertTrue(self.window.chunk_button.isChecked())
        self.window.chunk_button.click()
        self.assertFalse(self.canvas.show_chunk_borders)
        self.assertFalse(self.window.chunk_button.isChecked())
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.assertTrue(self.canvas.show_chunk_borders)
        self.assertTrue(self.window.chunk_button.isChecked())
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.assertFalse(self.canvas.show_chunk_borders)

    def test_multiple_actors_and_speech_render(self) -> None:
        ai = self.world.add_actor("ai", "DeepSeek").actor
        human = self.world.add_actor("human", "Alice").actor
        self.world.apply_command(ai.actor_id, {"action": "say", "text": "我来了。", "duration": 5})
        self.window._poll_world()
        self.app.processEvents()
        self.assertEqual(self.window._known_revision, self.world.revision)
        self.assertEqual(self.window.world.actor_count, 3)
        self.assertFalse(self.canvas.grab().isNull())
        self.assertEqual(self.window.world.speech_for(ai.actor_id), "我来了。")
        self.assertIsNotNone(self.canvas._motions.get(human.actor_id))

    def test_other_actor_blocks_movement_and_shows_name(self) -> None:
        self.world.add_actor("ai", "DeepSeek")
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        actor = self._actor()
        self.assertEqual((actor.x, actor.y), (0, 0))
        self.assertIn("DeepSeek", self.window.hint_label.text())
        self.window._restore_hint()
        self.assertIn("方向键 / WASD 移动", self.window.hint_label.text())

    def test_actor_motion_interpolates_and_finishes(self) -> None:
        motion = _ActorMotion(0, 0, 100.0)
        motion.retarget(1, 0, 100.0)
        self.assertEqual(motion.position(100.0), (0.0, 0.0))
        mid_x = motion.position(100.05)[0]
        self.assertGreater(mid_x, 0.0)
        self.assertLess(mid_x, 1.0)
        self.assertGreater(motion.walk_amount(100.05), 0.0)
        self.assertTrue(motion.is_animating(100.05))
        self.assertEqual(motion.position(101.0), (1.0, 0.0))
        self.assertFalse(motion.is_animating(101.0))

    def test_walking_animation_renders_and_settles(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Left)
        self.app.processEvents()
        self.canvas.grab()
        self.assertEqual(self._actor().x, -1)
        motion = self.canvas._motions[self.remote.actor_id]
        self.assertGreater(motion.duration, 0.0)
        self.assertEqual(motion.target_x, -1.0)
        QTest.qWait(450)
        self.assertEqual(motion.position(time.monotonic()), (-1.0, 0.0))
        self.assertFalse(self.canvas._motion_timer.isActive())

    def test_ai_walk_animation_starts_when_it_moves(self) -> None:
        ai = self.world.add_actor("ai", "DeepSeek").actor
        self.window._poll_world()
        self.app.processEvents()
        self.canvas.grab()
        result = self.world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        self.assertEqual(result["result"]["moved"], 1)
        self.window._poll_world()
        self.canvas.grab()
        motion = self.canvas._motions.get(ai.actor_id)
        self.assertIsNotNone(motion)
        self.assertGreater(motion.duration, 0.0)
        self.assertEqual((motion.target_x, motion.target_y), (float(ai.x), float(ai.y + 1)))
        QTest.qWait(350)
        self.assertFalse(self.canvas._motion_timer.isActive())

    def test_server_side_actor_changes_arrive_through_polling(self) -> None:
        ai = self.world.add_actor("ai", "RemoteAI").actor
        self.world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        self.world.apply_command(ai.actor_id, {"action": "say", "text": "收到。", "duration": 5})
        QTest.qWait(320)
        remote_ai = next((actor for actor in self.remote.actors if actor.actor_id == ai.actor_id), None)
        self.assertIsNotNone(remote_ai)
        self.assertEqual(remote_ai.name, "RemoteAI")
        self.assertEqual((remote_ai.x, remote_ai.y), (1, 1))
        self.assertEqual(self.remote.speech_for(ai.actor_id), "收到。")
        self.assertEqual(self.remote.actor_count, 2)


class _FakeWorld:
    """Minimal RemoteWorld stand-in for canvas tests that need no server."""

    def __init__(self, actors, *, tiles=None) -> None:
        self.generator = "terrain-v2"
        self.actor_id = actors[0].actor_id
        self.actors = tuple(actors)
        self._tiles = dict(tiles or {})
        self.tile_reads: list[tuple[int, int]] = []
        self.commands: list[dict] = []

    @property
    def self_actor(self):
        return next(
            (actor for actor in self.actors if actor.actor_id == self.actor_id),
            None,
        )

    def tile_code(self, x: int, y: int) -> int:
        self.tile_reads.append((int(x), int(y)))
        return self._tiles.get((int(x), int(y)), 0)

    def speech_for(self, actor_id: str) -> str | None:
        return None

    def refresh_view(self, cols: int, rows: int) -> int:
        return 0

    def command(self, command: dict) -> dict:
        self.commands.append(dict(command))
        actor = self.self_actor
        if actor is None or command.get("action") != "move":
            return {
                "actorId": self.actor_id,
                "result": {"moved": 0, "blockedBy": None, "generated": 0},
            }
        dx = int(command.get("dx", 0))
        dy = int(command.get("dy", 0))
        steps = int(command.get("steps", 1))
        moved = 0
        for _ in range(steps):
            actor.x += dx
            actor.y += dy
            actor.steps += 1
            moved += 1
        return {
            "actorId": actor.actor_id,
            "result": {"moved": moved, "blockedBy": None, "generated": 0},
        }


def _actor(
    actor_id: str,
    *,
    kind: str = "human",
    name: str | None = None,
    x: int = 0,
    y: int = 0,
):
    return SimpleNamespace(
        actor_id=actor_id,
        kind=kind,
        name=name or actor_id,
        x=x,
        y=y,
        steps=0,
    )


def _tile(terrain_id: int, variant: int = 0) -> int:
    return terrain_id * VARIANTS_PER_TERRAIN + variant


class _QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)


class TilePaintingTests(_QtTestCase):
    def setUp(self) -> None:
        self.appearances = get_generator_appearance("terrain-v2")
        self.canvas = GameCanvas(_FakeWorld([_actor("self")]))

    def test_all_variants_render_for_every_style(self) -> None:
        expected = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id, appearance in self.appearances.items()
            for variant in range(len(appearance.palette))
        }
        self.assertEqual(len(expected), 24)
        self.assertEqual(set(self.canvas._tile_pixmaps), expected)
        self.assertTrue(
            all(not pixmap.isNull() for pixmap in self.canvas._tile_pixmaps.values())
        )

    def test_styles_and_variants_are_visually_distinct(self) -> None:
        images_by_style: dict[str, tuple[bytes, ...]] = {}
        for terrain_id, appearance in self.appearances.items():
            images = []
            for variant in range(len(appearance.palette)):
                code = terrain_id * VARIANTS_PER_TERRAIN + variant
                image = self.canvas._tile_pixmaps[code].toImage().convertToFormat(
                    QImage.Format.Format_RGBA8888
                )
                images.append(bytes(image.constBits()))
            with self.subTest(style=appearance.style):
                self.assertEqual(len(images), 4)
                self.assertEqual(
                    len(set(images)),
                    4,
                    f"{appearance.style} variants are not distinct",
                )
            images_by_style[appearance.style] = tuple(images)
        self.assertEqual(
            set(images_by_style),
            {"grass", "river", "wetland", "stream", "great_river", "ocean"},
        )
        self.assertEqual(
            len(set(images_by_style.values())),
            6,
            "terrain styles are not visually distinct",
        )

    def test_unknown_style_still_raises(self) -> None:
        image = QImage(CELL_SIZE, CELL_SIZE, QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        try:
            with self.assertRaises(ValueError):
                self.canvas._paint_tile(
                    painter,
                    "lava",
                    0,
                    "#000000",
                    "#111111",
                )
        finally:
            painter.end()

    def test_canvas_paints_with_new_styles(self) -> None:
        self.assertFalse(self.canvas.grab().isNull())


class WadingMotionTests(_QtTestCase):
    def test_path_cells_include_start_traversed_and_end(self) -> None:
        self.assertEqual(_path_cells((2, 3), (2, 3)), ((2, 3),))
        self.assertEqual(
            _path_cells((0, 0), (3, 0)),
            ((0, 0), (1, 0), (2, 0), (3, 0)),
        )
        self.assertEqual(
            _path_cells((0, 0), (0, -2)),
            ((0, 0), (0, -1), (0, -2)),
        )
        self.assertEqual(
            _path_cells((2, 2), (0, 0)),
            ((2, 2), (1, 1), (0, 0)),
        )
        path = _path_cells((0, 0), (2, 1))
        self.assertEqual(path[0], (0, 0))
        self.assertEqual(path[-1], (2, 1))
        self.assertEqual(len(path), 3)
        self.assertTrue(
            all(
                max(abs(a[0] - b[0]), abs(a[1] - b[1])) == 1
                for a, b in zip(path, path[1:])
            )
        )

    def test_wading_scale_slows_duration_and_phase(self) -> None:
        normal = _ActorMotion(0, 0, 100.0)
        waded = _ActorMotion(0, 0, 100.0)
        normal.retarget(1, 0, 100.0)
        waded.retarget(1, 0, 100.0, walk_scale=1.8)
        self.assertEqual(normal.walk_scale, 1.0)
        self.assertEqual(waded.walk_scale, 1.8)
        self.assertGreater(waded.duration, normal.duration)
        self.assertAlmostEqual(waded.duration, normal.duration * 1.8)
        self.assertGreater(
            normal.walk_phase(100.01),
            waded.walk_phase(100.01),
        )
        self.assertEqual(
            waded.position(100.0 + waded.duration + 0.001),
            (1.0, 0.0),
        )

    def test_retarget_defaults_and_invalid_scales_fall_back_to_normal(self) -> None:
        motion = _ActorMotion(0, 0, 100.0)
        motion.retarget(1, 0, 100.0)
        self.assertEqual(motion.walk_scale, 1.0)
        for bad_scale in (float("nan"), 0.25, "wade", True):
            with self.subTest(scale=bad_scale):
                other = _ActorMotion(0, 0, 100.0)
                other.retarget(1, 0, 100.0, walk_scale=bad_scale)
                self.assertEqual(other.walk_scale, 1.0)


class WadingCanvasTests(_QtTestCase):
    def test_walk_scale_uses_max_of_start_traversed_and_end(self) -> None:
        tiles = {
            (5, 5): _tile(2),  # wetland at the start cell
            (6, 5): _tile(0),
            (1, 0): _tile(3),  # stream traversed en route
            (0, 0): _tile(0),
            (4, 0): _tile(2),  # wetland at the destination
        }
        world = _FakeWorld([_actor("self")], tiles=tiles)
        canvas = GameCanvas(world)
        self.assertEqual(canvas._walk_scale_for_path((5, 5), (6, 5)), 1.8)
        self.assertEqual(canvas._walk_scale_for_path((0, 0), (2, 0)), 1.8)
        self.assertEqual(canvas._walk_scale_for_path((3, 0), (4, 0)), 1.8)
        self.assertEqual(canvas._walk_scale_for_path((6, 5), (6, 5)), 1.0)

    def test_sync_targets_uses_max_scale_for_unseen_multi_cell_move(self) -> None:
        tiles = {
            (0, 0): _tile(0),
            (1, 0): _tile(3),
            (2, 0): _tile(0),
            (3, 0): _tile(2),
        }
        human = _actor("self", x=0, y=0)
        world = _FakeWorld([human], tiles=tiles)
        canvas = GameCanvas(world)
        now = time.monotonic() + 1.0
        human.x, human.y = 3, 0
        canvas._sync_motion_targets(now)
        motion = canvas._motions["self"]
        self.assertEqual((motion.target_x, motion.target_y), (3.0, 0.0))
        self.assertEqual(motion.walk_scale, 1.8)
        normal = _ActorMotion(0, 0, now)
        normal.retarget(3, 0, now)
        self.assertGreater(motion.duration, normal.duration)
        self.assertAlmostEqual(motion.duration, normal.duration * 1.8)
        self.assertEqual(world.tile_reads, [(0, 0), (1, 0), (2, 0), (3, 0)])

    def test_sync_handles_idle_new_and_removed_actors(self) -> None:
        self_actor = _actor("self", x=0, y=0)
        world = _FakeWorld([self_actor])
        canvas = GameCanvas(world)
        now = time.monotonic()
        canvas._sync_motion_targets(now)
        self.assertEqual(canvas._motions["self"].duration, 0.0)
        self.assertEqual(canvas._motions["self"].walk_scale, 1.0)
        newcomer = _actor("new-ai", kind="ai", name="新角色", x=2, y=0)
        world.actors = (self_actor, newcomer)
        canvas._sync_motion_targets(now)
        new_motion = canvas._motions["new-ai"]
        self.assertEqual((new_motion.target_x, new_motion.target_y), (2.0, 0.0))
        self.assertEqual(new_motion.duration, 0.0)
        world.actors = (self_actor,)
        canvas._sync_motion_targets(now)
        self.assertNotIn("new-ai", canvas._motions)

    def test_human_and_ai_paths_use_their_own_motion_phases(self) -> None:
        self_actor = _actor("self", kind="human", x=0, y=0)
        other_human = _actor("human-2", kind="human", name="Alice", x=2, y=3)
        ai_actor = _actor("ai-1", kind="ai", name="DeepSeek", x=-2, y=3)
        world = _FakeWorld([self_actor, other_human, ai_actor])
        canvas = GameCanvas(world)
        canvas.resize(330, 210)
        fixed_now = 1000.0
        canvas._motions["self"].retarget(1, 0, fixed_now, walk_scale=1.8)
        canvas._motions["human-2"].retarget(2, 2, fixed_now - 0.2)
        canvas._motions["ai-1"].retarget(-2, 2, fixed_now - 0.1)
        self_actor.x, self_actor.y = 1, 0
        other_human.x, other_human.y = 2, 2
        ai_actor.x, ai_actor.y = -2, 2
        player_phases: list[float] = []
        ai_phases: list[float] = []

        def record_player(
            painter,
            cx,
            cy,
            *,
            walk_phase=0.0,
            walk_amount=0.0,
            walk_direction=(0.0, 0.0),
        ) -> None:
            player_phases.append(walk_phase)

        def record_ai(
            painter,
            cx,
            cy,
            *,
            walk_phase=0.0,
            walk_amount=0.0,
        ) -> None:
            ai_phases.append(walk_phase)

        canvas._draw_player = record_player
        canvas._draw_ai_token = record_ai
        with patch("adventure.ui.time.monotonic", return_value=fixed_now):
            snapshot = canvas.grab()
        canvas._motion_timer.stop()
        self.assertFalse(snapshot.isNull())
        expected = {
            actor_id: canvas._motions[actor_id].walk_phase(fixed_now)
            for actor_id in ("self", "human-2", "ai-1")
        }
        self.assertEqual(len(player_phases), 2)
        self.assertEqual(len(ai_phases), 1)
        self.assertAlmostEqual(player_phases[0], expected["human-2"])
        self.assertAlmostEqual(ai_phases[0], expected["ai-1"])
        self.assertAlmostEqual(player_phases[-1], expected["self"])
        self.assertNotAlmostEqual(expected["self"], expected["human-2"])
        self.assertNotAlmostEqual(expected["self"], expected["ai-1"])
        self.assertNotAlmostEqual(expected["human-2"], expected["ai-1"])


class _GatedConnection:
    """Wrap a real connection and hold move responses until the test releases them."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.move_started = threading.Event()
        self.release_moves = threading.Event()
        self.move_calls = 0
        self.view_calls = 0

    def view(self, cols: int, rows: int):
        self.view_calls += 1
        return self.inner.view(cols, rows)

    def move(self, request_id: int, dx: int, dy: int, steps: int):
        self.move_calls += 1
        self.move_started.set()
        if not self.release_moves.wait(10.0):
            raise TimeoutError("test connection gate timed out")
        return self.inner.move(request_id, dx, dy, steps)


class AsyncSessionUiTests(unittest.TestCase):
    """Exercise the production background-worker/prediction path."""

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
        self.world = World.create("performance", self.save_path, name="异步 UI 测试世界")
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.connection = _GatedConnection(
            RemoteConnection(self.remote.connection_info())
        )
        self.worker = RemoteWorker(self.connection)
        self.session = ClientSession(
            self.remote,
            self.worker,
            max_predicted_steps=3,
        )
        self.window = MainWindow(self.remote, session=self.session)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.connection.release_moves.set()
        self.window.close()
        self.app.processEvents()
        self.remote.release_controller()

    def _server_actor(self):
        return self.world.require_actor(self.remote.actor_id)

    def _wait_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(20)
        return predicate()

    def test_prediction_is_nonblocking_bounded_and_corrected(self) -> None:
        QTest.keyPress(self.canvas, Qt.Key.Key_Right)
        self.assertTrue(
            self._wait_until(self.connection.move_started.is_set),
            "the worker never started the first move",
        )
        self.assertTrue(
            self._wait_until(lambda: self.session.pending_count == 3),
            "the client did not reach its prediction window",
        )
        # The server response is still gated, but the UI already walked three
        # predicted cells and kept processing timers/paint events.
        self.assertEqual(self._server_actor().x, 0)
        self.assertEqual((self.remote.self_actor.x, self.session.pending_count), (3, 3))
        self.assertEqual(self.connection.move_calls, 1)
        QTest.qWait(300)
        self.assertEqual((self.remote.self_actor.x, self.session.pending_count), (3, 3))
        self.assertEqual(self._server_actor().x, 0)
        self.assertEqual(self.connection.move_calls, 1)

        # Release the key first; the three queued steps must still reach the
        # server, and no extra commands may be created by the hold timer.
        QTest.keyRelease(self.canvas, Qt.Key.Key_Right)
        self.connection.release_moves.set()
        self.assertTrue(
            self._wait_until(lambda: self._server_actor().x == 3),
            "queued predicted moves did not reach the server",
        )
        self.assertTrue(
            self._wait_until(lambda: self.session.pending_count == 0),
            "server acknowledgements did not reconcile the prediction queue",
        )
        QTest.qWait(100)
        self.assertEqual(self.connection.move_calls, 3)
        self.assertEqual(self.remote.self_actor.x, 3)
        self.assertEqual(self.session.status, None)
        self.assertIsNone(self.window._last_session_status)


class InputHandlingTests(_QtTestCase):
    """Keyboard control behavior for arrow keys and WASD."""

    def setUp(self) -> None:
        self.actor = _actor("self", x=0, y=0)
        self.world = _FakeWorld([self.actor])
        self.canvas = GameCanvas(self.world)
        self.canvas.resize(330, 210)

    def tearDown(self) -> None:
        self.canvas._move_repeat_timer.stop()
        self.canvas._motion_timer.stop()
        self.canvas.close()

    def _send(
        self,
        event_type: QEvent.Type,
        key: Qt.Key,
        *,
        autorepeat: bool = False,
    ) -> None:
        QApplication.sendEvent(
            self.canvas,
            QKeyEvent(
                event_type,
                key,
                Qt.KeyboardModifier.NoModifier,
                "",
                autorepeat,
                1,
            ),
        )

    def test_autorepeat_does_not_flood_commands(self) -> None:
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_Right)
        self.assertEqual(len(self.world.commands), 1)
        self.assertEqual(self.actor.x, 1)
        for _ in range(10):
            self._send(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Right,
                autorepeat=True,
            )
        self.assertEqual(len(self.world.commands), 1)
        self.assertEqual(self.actor.x, 1)
        self.assertTrue(self.canvas._move_repeat_timer.isActive())

        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_Right)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())
        self.assertFalse(self.canvas._held_move_keys)

    def test_arrow_and_wasd_keys_combine_into_diagonal(self) -> None:
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_Left)
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_W)
        self.assertEqual(self.canvas._held_direction(), (-1, -1))
        directions = [
            (command.get("dx"), command.get("dy"))
            for command in self.world.commands
        ]
        self.assertIn((-1, -1), directions)
        self.assertEqual((self.actor.x, self.actor.y), (-2, -1))
        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_Left)
        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_W)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())

    def test_held_key_repeats_after_the_visual_step(self) -> None:
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_Right)
        motion = self.canvas._motions["self"]
        self.assertGreater(motion.duration, 0.0)
        self.assertTrue(self.canvas._move_repeat_timer.isActive())
        interval = self.canvas._move_repeat_timer.interval()
        self.assertGreaterEqual(interval, int(motion.duration * 500))
        self.assertLessEqual(interval, int(motion.duration * 1000) + 1)

        QTest.qWait(240)
        self.assertGreaterEqual(len(self.world.commands), 2)
        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_Right)
        count = len(self.world.commands)
        QTest.qWait(280)
        self.assertEqual(len(self.world.commands), count)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())


if __name__ == "__main__":
    unittest.main()
