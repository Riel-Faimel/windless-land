import os
import tempfile
import time
import unittest
from pathlib import Path

# Keep UI tests headless while still using the installed Windows fonts.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adventure.api import GameApiServer
from adventure.client import RemoteWorld
from adventure.ui import MainWindow, _ActorMotion, apply_dark_theme
from adventure.world import World


class WorldUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.world = World.create("ui-test-seed", self.save_path)
        self.window = MainWindow(self.world)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.window.close()
        self.app.processEvents()

    def test_arrow_keys_move_and_autosave(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Up)
        self.app.processEvents()

        self.assertEqual((self.world.x, self.world.y), (2, -1))
        self.assertEqual(self.world.steps, 3)
        self.assertIn("位置  (2, -1)", self.window.stats_label.text())
        self.assertIn("ui-test-seed", self.window.seed_label.text())

        loaded = World.load(self.save_path)
        self.assertEqual((loaded.x, loaded.y, loaded.steps), (2, -1, 3))

    def test_walking_generates_new_chunks_and_persists_them(self) -> None:
        initial_chunks = self.world.chunk_count
        for _ in range(60):
            QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()

        self.assertEqual(self.world.x, 60)
        self.assertGreater(self.world.chunk_count, initial_chunks)
        loaded = World.load(self.save_path)
        self.assertEqual((loaded.x, loaded.y), (60, 0))
        self.assertEqual(set(loaded.chunks), set(self.world.chunks))

    def test_chunk_boundary_button_toggles_overlay(self) -> None:
        self.assertFalse(self.canvas.show_chunk_borders)
        self.window.chunk_button.click()
        self.assertTrue(self.canvas.show_chunk_borders)
        self.assertTrue(self.window.chunk_button.isChecked())
        self.window.chunk_button.click()
        self.assertFalse(self.canvas.show_chunk_borders)
        self.assertFalse(self.window.chunk_button.isChecked())

    def test_c_key_toggles_chunk_overlay_and_syncs_button(self) -> None:
        self.assertFalse(self.canvas.show_chunk_borders)
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.assertTrue(self.canvas.show_chunk_borders)
        self.assertTrue(self.window.chunk_button.isChecked())
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.assertFalse(self.canvas.show_chunk_borders)
        self.assertFalse(self.window.chunk_button.isChecked())

    def test_companion_and_speech_render_with_timer_updates(self) -> None:
        self.world.join_companion("DeepSeek")
        self.world.set_companion_speech("我来了。", duration=5)
        QTest.qWait(220)
        self.assertEqual(self.window._known_revision, self.world.revision)
        pixmap = self.canvas.grab()
        self.assertFalse(pixmap.isNull())
        self.assertIsNotNone(self.world.active_companion_speech())

    def test_human_is_blocked_by_companion_and_sees_hint(self) -> None:
        self.world.join_companion("DeepSeek")
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertEqual((self.world.x, self.world.y), (0, 0))
        self.assertEqual(self.window.hint_label.text(), "同伴挡住了去路")
        self.window._restore_hint()
        self.assertIn("方向键 移动", self.window.hint_label.text())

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
        self.assertEqual(self.world.x, -1)
        self.assertGreater(self.canvas._human_motion.duration, 0.0)
        self.assertEqual(self.canvas._human_motion.target_x, -1.0)
        QTest.qWait(400)
        self.assertEqual(
            self.canvas._human_motion.position(time.monotonic()),
            (-1.0, 0.0),
        )
        self.assertFalse(self.canvas._motion_timer.isActive())

    def test_companion_walk_animation_starts_when_it_moves(self) -> None:
        self.world.join_companion("DeepSeek")
        self.app.processEvents()
        self.canvas.grab()
        companion = self.world.companion
        self.assertIsNotNone(companion)
        direction = next(
            (dx, dy)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
            if (companion.x + dx, companion.y + dy) != (self.world.x, self.world.y)
        )
        result = self.world.move_companion(*direction)
        self.assertTrue(result["moved"])
        self.canvas.grab()
        motion = self.canvas._companion_motion
        self.assertIsNotNone(motion)
        self.assertGreater(motion.duration, 0.0)
        self.assertEqual(
            (motion.target_x, motion.target_y),
            (float(self.world.companion.x), float(self.world.companion.y)),
        )
        QTest.qWait(350)
        self.assertFalse(self.canvas._motion_timer.isActive())


class RemoteClientUiTests(unittest.TestCase):
    """Exercise the real split path: UI -> RemoteWorld -> HTTP -> World."""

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
        self.world = World.create("remote-ui-seed", self.save_path, name="远端世界")
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.window = MainWindow(self.remote, persist_on_close=False)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.window.close()
        self.app.processEvents()

    def test_arrow_key_moves_the_server_owned_human(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Down)
        self.app.processEvents()

        self.assertEqual((self.world.x, self.world.y, self.world.steps), (1, 1, 2))
        self.assertEqual((self.remote.x, self.remote.y), (1, 1))
        self.assertIn("位置  (1, 1)", self.window.stats_label.text())
        self.assertIn("远端世界", self.window.windowTitle())
        self.assertIn("服务端存档", self.window.path_label.text())

    def test_server_side_ai_changes_arrive_through_polling(self) -> None:
        self.world.join_companion("RemoteAI")
        self.world.move_companion(0, 1)
        self.world.set_companion_speech("收到。", duration=5)
        QTest.qWait(320)

        companion = self.remote.companion
        self.assertIsNotNone(companion)
        self.assertEqual(companion.name, "RemoteAI")
        self.assertEqual((companion.x, companion.y), (1, 1))
        self.assertEqual(self.remote.active_companion_speech(), "收到。")
        self.assertEqual(self.window._known_revision, self.world.revision)


if __name__ == "__main__":
    unittest.main()
