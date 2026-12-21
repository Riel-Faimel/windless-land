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
        self.world = World.create("ui-test-seed", self.save_path, name="UI 测试世界")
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
        self.assertIn("ui-test-seed", self.window.seed_label.text())
        self.assertIn("UI 测试世界", self.window.windowTitle())

        loaded = World.load(self.save_path)
        loaded_actor = loaded.require_actor(self.remote.actor_id)
        self.assertEqual((loaded_actor.x, loaded_actor.y, loaded_actor.steps), (2, -1, 3))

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

    def test_all_grass_and_river_variants_are_rendered(self) -> None:
        self.assertEqual(self.remote.generator, "terrain-v1")
        self.assertTrue({0, 1, 2, 3, 16, 17, 18, 19}.issubset(self.canvas._tile_pixmaps))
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


if __name__ == "__main__":
    unittest.main()
