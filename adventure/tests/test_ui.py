import os
import tempfile
import unittest
from pathlib import Path

# Keep UI tests headless while still using the installed Windows fonts.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adventure.ui import MainWindow, apply_dark_theme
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

    def test_replacing_the_world_updates_the_window(self) -> None:
        new_world = World.create("replacement", self.save_path)
        self.window._set_world(new_world)
        self.app.processEvents()
        self.assertIs(self.window.world, new_world)
        self.assertIn("replacement", self.window.windowTitle())
        self.assertIn("replacement", self.window.seed_label.text())
        self.assertIn("位置  (0, 0)", self.window.stats_label.text())


if __name__ == "__main__":
    unittest.main()
