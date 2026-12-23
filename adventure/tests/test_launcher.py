import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

# Keep UI tests headless while still using the installed Windows fonts.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox

from adventure.client import ACCOUNT_ERROR_TEXT, RemoteWorldError
from adventure.launcher import JoinRemoteDialog, NewWorldDialog, WorldListWindow
from adventure.processes import SessionState
from adventure.tests._wire_http import write_session_file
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


class FakeAccountWorld:
    def __init__(self) -> None:
        self.account_name: str | None = "爱丽丝"
        self.resume_token: str | None = "resume-token"
        self.logged_out = False
        self.login_calls: list[tuple[str, str]] = []
        self.register_calls: list[tuple[str, str, str, str]] = []
        self.resume_calls: list[str] = []

    def login_account(self, name: str, password: str) -> dict:
        self.login_calls.append((name, password))
        return {}

    def register_account(
        self,
        join_code: str,
        name: str,
        password: str,
        kind: str = "human",
    ) -> dict:
        self.register_calls.append((join_code, name, password, kind))
        return {}

    def resume_account(self, token: str) -> dict:
        self.resume_calls.append(token)
        return {}


class JoinRemoteDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.dialog = JoinRemoteDialog()
        self.addCleanup(self.dialog.deleteLater)

    def _fill(
        self,
        dialog: JoinRemoteDialog,
        *,
        address: str = "192.168.1.20:8765",
        name: str = " 爱丽丝 ",
        password: str = "秘密pw",
        join_code: str = "",
    ) -> None:
        dialog.address_edit.setText(address)
        dialog.name_edit.setText(name)
        dialog.password_edit.setText(password)
        dialog.join_code_edit.setText(join_code)

    def test_password_is_masked_and_fields_validate_before_network(self) -> None:
        dialog = self.dialog
        self.assertEqual(
            dialog.password_edit.echoMode(), QLineEdit.EchoMode.Password
        )
        self.assertEqual(dialog.password_edit.text(), "")
        self.assertTrue(dialog.error_label.isHidden())

        dialog._attempt(False)
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Rejected))
        self.assertIn("服务器地址", dialog.error_label.text())

        dialog.address_edit.setText("192.168.1.20:8765")
        dialog._attempt(False)
        self.assertIn("昵称", dialog.error_label.text())

        dialog.name_edit.setText("   ")
        dialog._attempt(False)
        self.assertIn("昵称", dialog.error_label.text())

        dialog.name_edit.setText("  爱丽丝  ")
        dialog._attempt(False)
        self.assertIn("密码", dialog.error_label.text())

        dialog.password_edit.setText("秘密pw")
        self.assertEqual(dialog.password_edit.text(), "秘密pw")
        dialog._attempt(True)
        self.assertIn("加入码", dialog.error_label.text())
        self.assertFalse(dialog.error_label.isHidden())

    def test_login_needs_no_join_code_and_uses_the_controller_session(self) -> None:
        world = FakeAccountWorld()
        self._fill(self.dialog)
        with mock.patch(
            "adventure.launcher.RemoteWorld.for_address", return_value=world
        ) as factory:
            self.dialog._attempt(False)
        self.assertEqual(self.dialog.result(), int(QDialog.DialogCode.Accepted))
        factory.assert_called_once_with("192.168.1.20:8765")
        self.assertEqual(world.login_calls, [("爱丽丝", "秘密pw")])
        self.assertEqual(self.dialog.mode, "login")
        self.assertIs(self.dialog.world, world)
        self.assertTrue(self.dialog.error_label.isHidden())

    def test_register_sends_join_code_and_human_kind(self) -> None:
        world = FakeAccountWorld()
        self._fill(self.dialog, join_code="  JOIN-42  ")
        with mock.patch(
            "adventure.launcher.RemoteWorld.for_address", return_value=world
        ) as factory:
            self.dialog._attempt(True)
        self.assertEqual(self.dialog.result(), int(QDialog.DialogCode.Accepted))
        factory.assert_called_once_with("192.168.1.20:8765")
        self.assertEqual(
            world.register_calls,
            [("JOIN-42", "爱丽丝", "秘密pw", "human")],
        )
        self.assertEqual(self.dialog.mode, "register")
        self.assertIs(self.dialog.world, world)

    def test_error_is_human_readable_and_password_can_be_corrected(self) -> None:
        world = mock.Mock()
        world.login_account.side_effect = RemoteWorldError(
            "Invalid account name or password.",
            code="INVALID_CREDENTIALS",
            status=401,
        )
        self._fill(self.dialog)
        with mock.patch(
            "adventure.launcher.RemoteWorld.for_address", return_value=world
        ):
            self.dialog._attempt(False)
        self.assertEqual(self.dialog.result(), int(QDialog.DialogCode.Rejected))
        self.assertFalse(self.dialog.error_label.isHidden())
        self.assertEqual(
            self.dialog.error_label.text(),
            ACCOUNT_ERROR_TEXT["INVALID_CREDENTIALS"],
        )
        self.assertNotIn("Invalid account", self.dialog.error_label.text())
        self.assertEqual(self.dialog.password_edit.selectedText(), "秘密pw")

    def test_resume_button_uses_the_saved_token_and_cancel_closes(self) -> None:
        dialog = JoinRemoteDialog(
            saved_remote={
                "address": "192.168.1.20:8765",
                "name": "爱丽丝",
                "resumeToken": "resume-abc",
            }
        )
        self.addCleanup(dialog.deleteLater)
        self.assertIsNotNone(dialog.resume_button)
        world = FakeAccountWorld()
        with mock.patch(
            "adventure.launcher.RemoteWorld.for_address", return_value=world
        ):
            dialog.resume_button.click()
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        self.assertEqual(world.resume_calls, ["resume-abc"])
        self.assertEqual(dialog.mode, "resume")

        cancel = self.dialog
        self._fill(cancel)
        cancel.cancel_button.click()
        self.assertEqual(cancel.result(), int(QDialog.DialogCode.Rejected))
        self.assertIsNone(cancel.world)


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

    def test_remote_join_saves_resume_and_opens_an_account_window(self) -> None:
        world = FakeAccountWorld()

        class FakeDialog:
            def __init__(self, parent=None, *, saved_remote=None) -> None:
                self.saved_remote = saved_remote
                self.address_edit = SimpleNamespace(text=lambda: "192.168.1.20:8765")
                self.name_edit = SimpleNamespace(text=lambda: "爱丽丝")
                self.world = world

            def exec(self) -> int:
                return int(QDialog.DialogCode.Accepted)

        with mock.patch(
            "adventure.launcher.JoinRemoteDialog", FakeDialog
        ), mock.patch("adventure.launcher.run_account_client") as run:
            self.window._open_join_remote_dialog()
        run.assert_called_once_with(world)
        saved = json.loads(self.window.resume_file.read_text(encoding="utf-8"))
        self.assertEqual(
            saved,
            {
                "address": "192.168.1.20:8765",
                "name": "爱丽丝",
                "resumeToken": "resume-token",
            },
        )
        self.assertNotIn("password", saved)

    def test_explicit_remote_logout_clears_the_saved_token_and_reopens_login(self) -> None:
        world = FakeAccountWorld()
        dialogs = []

        class FakeDialog:
            def __init__(self, parent=None, *, saved_remote=None) -> None:
                self.saved_remote = dict(saved_remote or {})
                self.address_edit = SimpleNamespace(text=lambda: "192.168.1.20:8765")
                self.name_edit = SimpleNamespace(text=lambda: "爱丽丝")
                self.world = world
                dialogs.append(self)

            def exec(self) -> int:
                if len(dialogs) == 1:
                    return int(QDialog.DialogCode.Accepted)
                return int(QDialog.DialogCode.Rejected)

        def fake_run(_world):
            _world.logged_out = True

        with mock.patch(
            "adventure.launcher.JoinRemoteDialog", FakeDialog
        ), mock.patch(
            "adventure.launcher.run_account_client", side_effect=fake_run
        ) as run:
            self.window._open_join_remote_dialog()
        run.assert_called_once_with(world)
        self.assertEqual(len(dialogs), 2)
        self.assertNotIn("resumeToken", dialogs[1].saved_remote)
        saved = json.loads(self.window.resume_file.read_text(encoding="utf-8"))
        self.assertEqual(
            saved, {"address": "192.168.1.20:8765", "name": "爱丽丝"}
        )

    def test_running_world_shows_lan_addresses_and_join_code(self) -> None:
        with mock.patch("adventure.launcher.LocalGameSession", FakeSession):
            self.window._start_selected()
        write_session_file(
            self.session_file,
            host="0.0.0.0",
            port=43123,
            joinCode="JOIN-7788",
            presenceGraceSeconds=30.0,
        )
        with mock.patch(
            "adventure.launcher.local_ipv4_addresses",
            return_value=("192.168.1.50", "10.0.0.7", "127.0.0.1"),
        ):
            self.window._update_detail()
        text = self.window.network_label.text()
        self.assertIn("192.168.1.50:43123", text)
        self.assertIn("10.0.0.7:43123", text)
        self.assertIn("JOIN-7788", text)
        self.assertNotIn("127.0.0.1", text)
        self.assertFalse(self.window.network_label.isHidden())

        self.window._stop_session()
        self.assertFalse(self.window.network_label.isVisible())
        self.assertEqual(self.window.network_label.text(), "")


if __name__ == "__main__":
    unittest.main()
