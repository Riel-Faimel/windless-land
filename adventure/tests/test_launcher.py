import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Keep UI tests headless while still using the installed Windows fonts.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from adventure.launcher import NewWorldDialog, WorldListWindow
from adventure.processes import SessionState
from adventure.ui import apply_dark_theme
from adventure.world import WORLD_SAVE_FILENAME, World
from adventure.world_store import WorldCatalog, WorldSummary

WORLD_ITEM_ROLE = int(Qt.ItemDataRole.UserRole)


class FakeSession:
    def __init__(self, world_path, **_kwargs) -> None:
        self.world_path = Path(world_path)
        self.started = False
        self.stopped = False
        self.clients: list[str | None] = []

    def start(self) -> None:
        self.started = True
        self.clients = [None]

    def start_client(self, name: str | None = None):
        self.clients.append(name)
        return object()

    def poll(self) -> SessionState:
        running = self.started and not self.stopped
        count = len(self.clients) if running else 0
        return SessionState(
            server_running=running,
            client_running=count > 0,
            server_exit_code=None,
            client_exit_code=None,
            client_count=count,
            running_clients=count,
        )

    def stop(self) -> None:
        self.stopped = True
        self.clients = []

    def read_log(self, which: str = "server") -> str:
        return f"{which} log"


class LauncherUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.saves_dir = Path(self.temp.name) / "saves"
        self.catalog = WorldCatalog(self.saves_dir)
        self.first = self.catalog.create_world("第一世界", "seed-one")
        self.second = self.catalog.create_world("第二世界", "seed-two")
        self.session_file = Path(self.temp.name) / "session.json"
        self.window = WorldListWindow(
            self.catalog,
            session_file=self.session_file,
            root=Path.cwd(),
            log_dir=Path(self.temp.name) / "logs",
        )
        self.window.show()
        self.app.processEvents()
        self.window.world_list.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        if self.window._session is not None:
            self.window._session.stop()
            self.window._session = None
        self.window._tick_timer.stop()
        self.window.close()
        self.app.processEvents()

    def _item_for(self, world_id: str):
        for row in range(self.window.world_list.count()):
            item = self.window.world_list.item(row)
            summary = item.data(WORLD_ITEM_ROLE)
            if isinstance(summary, WorldSummary) and summary.id == world_id:
                return item
        self.fail(f"world {world_id} not in the list")

    def test_list_select_and_detail_controls(self) -> None:
        self.assertEqual(self.window.world_list.count(), 2)
        self.assertIn("2 个世界", self.window.count_label.text())
        self.assertFalse(self.window.world_list.isHidden())
        item = self._item_for(self.first.id)
        self.window.world_list.setCurrentItem(item)
        self.app.processEvents()
        self.assertEqual(self.window.detail_title.text(), "第一世界")
        self.assertIn("seed-one", self.window.detail_seed.text())
        self.assertTrue(self.window.start_button.isEnabled())
        self.assertTrue(self.window.start_button.isVisible())
        self.assertFalse(self.window.stop_button.isVisible())
        self.assertTrue(self.window.delete_button.isEnabled())

        self.catalog.delete_world(self.second)
        self.window.refresh_worlds(select_id=self.first.id)
        self.assertEqual(self.window.world_list.count(), 1)

    def test_empty_and_corrupt_worlds_disable_start(self) -> None:
        broken_dir = self.saves_dir / "worlds" / "broken"
        broken_dir.mkdir(parents=True)
        (broken_dir / WORLD_SAVE_FILENAME).write_bytes(b"broken")
        self.window.refresh_worlds(select_id="broken")
        self.app.processEvents()
        self.assertEqual(self.window.detail_title.text(), "broken（无法读取）")
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertTrue(self.window.delete_button.isEnabled())

        self.catalog.delete_world(self.first)
        self.catalog.delete_world(self.second)
        self.catalog.delete_world(
            next(entry for entry in self.window.catalog.list_worlds() if entry.id == "broken")
        )
        self.window.refresh_worlds()
        self.app.processEvents()
        self.assertEqual(self.window.world_list.count(), 0)
        self.assertTrue(self.window.empty_label.isVisible())
        self.assertFalse(self.window.start_button.isEnabled())

    def test_new_world_dialog_validates_and_returns_values(self) -> None:
        dialog = NewWorldDialog(self.window)
        dialog.name_edit.setText("   ")
        dialog.seed_edit.setText("my-seed")
        dialog._try_accept()
        self.assertEqual(dialog.result(), 0)
        self.assertFalse(dialog.error_label.isHidden())
        self.assertTrue(dialog.error_label.text())

        dialog.name_edit.setText("  北境营地  ")
        dialog._try_accept()
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        self.assertEqual(dialog.name_value, "北境营地")
        self.assertEqual(dialog.seed_value, "my-seed")
        self.assertTrue(dialog.error_label.isHidden())

        dialog2 = NewWorldDialog(self.window)
        dialog2.name_edit.setText("随机种子世界")
        dialog2.seed_edit.setText("   ")
        dialog2._try_accept()
        self.assertEqual(dialog2.result(), int(QDialog.DialogCode.Accepted))
        self.assertIsNone(dialog2.seed_value)

    def test_new_world_action_creates_and_selects_a_world(self) -> None:
        class FakeDialog:
            def __init__(self, parent=None) -> None:
                self.parent = parent

            def exec(self) -> int:
                return int(QDialog.DialogCode.Accepted)

            name_value = "第三个世界"
            seed_value = "third-seed"

        with mock.patch("adventure.launcher.NewWorldDialog", FakeDialog):
            self.window._new_world()
        self.app.processEvents()
        self.assertEqual(self.window.world_list.count(), 3)
        self.assertEqual(self.window.detail_title.text(), "第三个世界")
        self.assertIn("third-seed", self.window.detail_seed.text())
        created = World.load(
            self.catalog.worlds_dir
            / self.window.selected_summary().id
            / WORLD_SAVE_FILENAME
        )
        self.assertEqual(created.name, "第三个世界")

    def test_delete_action_removes_the_selected_world(self) -> None:
        item = self._item_for(self.first.id)
        self.window.world_list.setCurrentItem(item)
        with mock.patch(
            "adventure.launcher.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.window._delete_selected()
        self.app.processEvents()
        self.assertEqual(self.window.world_list.count(), 1)
        self.assertFalse((self.saves_dir / "worlds" / self.first.id).exists())

    def test_start_and_stop_wire_up_the_session_controls(self) -> None:
        with mock.patch("adventure.launcher.LocalGameSession", FakeSession):
            self.window._start_selected()
        self.app.processEvents()
        session = self.window._session
        self.assertIsInstance(session, FakeSession)
        self.assertTrue(session.started)
        self.assertFalse(self.window.start_button.isVisible())
        self.assertTrue(self.window.stop_button.isVisible())
        self.assertFalse(self.window.new_button.isEnabled())
        self.assertFalse(self.window.refresh_button.isEnabled())
        self.assertFalse(self.window.world_list.isEnabled())
        self.assertFalse(self.window.delete_button.isEnabled())
        self.assertIn("服务端", self.window.status_label.text())

        self.window._tick()
        self.assertIn("客户端 1/1 个运行中", self.window.status_label.text())
        self.assertTrue(self.window.add_player_button.isVisible())
        self.window._stop_session()
        self.app.processEvents()
        self.assertTrue(session.stopped)
        self.assertIsNone(self.window._session)
        self.assertTrue(self.window.new_button.isEnabled())
        self.assertTrue(self.window.world_list.isEnabled())
        self.assertTrue(self.window.start_button.isVisible())
        self.assertFalse(self.window.stop_button.isVisible())
        self.assertFalse(self.window.add_player_button.isVisible())

    def test_add_player_starts_another_local_client(self) -> None:
        with mock.patch("adventure.launcher.LocalGameSession", FakeSession):
            self.window._start_selected()
        self.app.processEvents()
        self.window._tick()
        session = self.window._session
        self.assertTrue(self.window.add_player_button.isVisible())
        self.assertTrue(self.window.add_player_button.isEnabled())
        with mock.patch(
            "adventure.launcher.QInputDialog.getText",
            return_value=("Alice", True),
        ):
            self.window._add_player()
        self.app.processEvents()
        self.assertEqual(session.clients, [None, "Alice"])
        self.window._tick()
        self.assertIn("客户端 2/2 个运行中", self.window.status_label.text())


if __name__ == "__main__":
    unittest.main()
