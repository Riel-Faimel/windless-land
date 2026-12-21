"""Desktop UI tests for the hotbar, backpack, harvesting and item clicks."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adventure.api import GameApiServer
from adventure.client import RemoteWorld
from adventure.client_session import ClientSession
from adventure.inventory import FLOWER_ITEM_ID, RASPBERRY_ITEM_ID, empty_inventory
from adventure.remote_worker import RemoteConnection, RemoteWorker
from adventure.ui import MainWindow, InventoryWidget, apply_dark_theme
from adventure.world import World

FLOWER_TILE = 2
PICKED_FLOWER_TILE = 1
INTERACT_OFFSETS = (
    (0, 0), (1, 0), (-1, 0), (0, 1), (0, -1),
    (1, 1), (-1, 1), (1, -1), (-1, -1),
)


def _slot_image(widget: InventoryWidget, index: int) -> bytes:
    image = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    slot = image.copy(widget.slot_rect(index))
    return bytes(slot.constBits())


class InventoryWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def test_slots_render_item_icons_counts_and_names(self) -> None:
        widget = InventoryWidget("hotbar")
        self.assertTrue(widget.slot_rect(0).right() < widget.slot_rect(1).left())
        self.assertTrue(widget.slot_rect(8).right() < widget.width())

        empty = widget.inventory
        self.assertEqual(empty, empty_inventory())
        self.assertEqual(widget.slot_tooltip(0), "物品栏第 1 格：空")

        widget.set_inventory({
            "hotbar": [
                {"item": FLOWER_ITEM_ID, "count": 3},
                {"item": RASPBERRY_ITEM_ID, "count": 12},
            ] + [None] * 7,
            "backpack": [None] * 27,
        })
        self.assertEqual(widget.slot_tooltip(0), "花簇 ×3（物品栏第 1 格）")
        self.assertEqual(widget.slot_tooltip(1), "树莓 ×12（物品栏第 2 格）")
        self.assertIsNotNone(widget.slot_at(widget.slot_rect(1).center()))
        self.assertIsNone(widget.slot_at(widget.rect().topLeft()))

        flower = _slot_image(widget, 0)
        berry = _slot_image(widget, 1)
        widget.set_inventory(empty_inventory())
        blank = _slot_image(widget, 0)
        self.assertNotEqual(flower, blank)
        self.assertNotEqual(berry, blank)
        self.assertNotEqual(flower, berry)

        # Slot selection and pending-source highlights are local state only.
        widget.set_selected_index(2)
        self.assertEqual(widget.selected_index, 2)
        widget.set_selected_index(99)
        self.assertIsNone(widget.selected_index)
        widget.set_source_index(1)
        self.assertEqual(widget.source_index, 1)

        backpack = InventoryWidget("backpack")
        self.assertEqual(backpack._slot_count, 27)
        self.assertEqual(backpack.slot_tooltip(26), "背包第 27 格：空")
        self.assertEqual(
            backpack.slot_tooltip(0),
            "背包第 1 格：空",
        )

    def test_clicks_emit_the_slot_without_taking_focus(self) -> None:
        widget = InventoryWidget("hotbar")
        clicked: list[tuple[str, int]] = []
        widget.slotClicked.connect(lambda container, index: clicked.append((container, index)))
        self.assertEqual(widget.focusPolicy(), Qt.FocusPolicy.NoFocus)
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget.slot_rect(4).center())
        self.assertEqual(clicked, [("hotbar", 4)])


class _ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def _start(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create("performance", self.save_path, name="物品栏 UI 世界")
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.actor_id = self.remote.actor_id


class SyncInventoryUiTests(_ServerCase):
    def setUp(self) -> None:
        self._start()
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

    def _server_actor(self):
        return self.world.require_actor(self.actor_id)

    def _click(self, container: str, index: int) -> None:
        widget = self.window.hotbar if container == "hotbar" else self.window.backpack
        QTest.mouseClick(
            widget,
            Qt.MouseButton.LeftButton,
            pos=widget.slot_rect(index).center(),
        )
        self.app.processEvents()

    def _sync_inventory(self, expected) -> None:
        self.window._poll_world()
        self.app.processEvents()
        self.assertEqual(self.window.world.inventory, expected)
        self.assertEqual(self.window.hotbar.inventory, expected)
        self.assertEqual(self.window.backpack.inventory, expected)

    def test_hotbar_is_always_visible_and_tab_or_i_toggles_the_backpack(self) -> None:
        self.assertTrue(self.window.hotbar.isVisible())
        self.assertTrue(self.window.hotbar.parentWidget().isVisible())
        self.assertFalse(self.window._backpack_open)
        self.assertFalse(self.window.backpack_panel.isVisible())
        revision_before = self.world.revision

        QTest.keyClick(self.canvas, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertTrue(self.window._backpack_open)
        self.assertTrue(self.window.backpack_panel.isVisible())
        self.assertTrue(self.window.backpack.isVisible())
        QTest.keyClick(self.canvas, Qt.Key.Key_I)
        self.app.processEvents()
        self.assertFalse(self.window._backpack_open)
        self.assertFalse(self.window.backpack_panel.isVisible())
        QTest.keyClick(self.canvas, Qt.Key.Key_I)
        self.app.processEvents()
        self.assertTrue(self.window._backpack_open)
        QTest.keyClick(self.canvas, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertFalse(self.window._backpack_open)
        # Toggling the panel is purely local: no server revision change.
        self.assertEqual(self.world.revision, revision_before)
        self.assertFalse(self.canvas._held_move_keys)

    def test_number_keys_select_a_hotbar_slot_locally(self) -> None:
        revision_before = self.world.revision
        for key, expected in (
            (Qt.Key.Key_3, 2),
            (Qt.Key.Key_9, 8),
            (Qt.Key.Key_1, 0),
        ):
            QTest.keyClick(self.canvas, key)
            self.app.processEvents()
            self.assertEqual(self.window.selected_hotbar_index, expected)
            self.assertEqual(self.window.hotbar.selected_index, expected)
            self.assertIn(f"第 {expected + 1} 格", self.window.hint_label.text())
        self.assertEqual(self.world.revision, revision_before)

    def test_e_harvests_a_flower_and_updates_tile_and_hotbar(self) -> None:
        actor = self._server_actor()
        x, y = actor.x, actor.y
        self.world.set_tile_code(x, y, FLOWER_TILE)

        QTest.keyClick(self.canvas, Qt.Key.Key_E)
        self.app.processEvents()

        expected = empty_inventory()
        expected["hotbar"][0] = {"item": FLOWER_ITEM_ID, "count": 1}
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), expected)
        self.assertEqual(self.world.tile_code(x, y), PICKED_FLOWER_TILE)
        self.assertEqual(self.remote.inventory, expected)
        self.assertEqual(self.window.hotbar.inventory, expected)
        self.assertEqual(self.window.hotbar.slot_tooltip(0), "花簇 ×1（物品栏第 1 格）")
        self.assertIn("花簇", self.window.hint_label.text())
        self.assertIn("采集", self.window.hint_label.text())
        self.assertEqual(self.remote.tile_code(x, y), PICKED_FLOWER_TILE)

    def test_e_with_no_target_shows_a_hint_and_collects_nothing(self) -> None:
        actor = self._server_actor()
        for dx, dy in INTERACT_OFFSETS:
            self.world.set_tile_code(actor.x + dx, actor.y + dy, PICKED_FLOWER_TILE)
        QTest.keyClick(self.canvas, Qt.Key.Key_E)
        self.app.processEvents()
        self.assertIn("附近没有可采集的目标", self.window.hint_label.text())
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), empty_inventory())

    def test_click_moves_merges_swaps_and_does_not_swallow_movement_keys(self) -> None:
        # 150 flowers -> hotbar 0 (99) + hotbar 1 (51); 5 raspberries -> hotbar 2.
        self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 150)
        self.world.add_inventory_item(self.actor_id, RASPBERRY_ITEM_ID, 5)
        inventory = self.world.inventory_snapshot(self.actor_id)
        self._sync_inventory(inventory)
        self.assertEqual(self.window.hotbar.slot_tooltip(0), "花簇 ×99（物品栏第 1 格）")

        # Clicking an empty slot first only shows a hint.
        self._click("hotbar", 8)
        self.assertIsNone(self.window._inventory_source)
        self.assertIn("空格子", self.window.hint_label.text())

        # Merge: a full source stack fills the partial target to 99 and keeps 51.
        self._click("hotbar", 0)
        self.assertEqual(self.window._inventory_source, ("hotbar", 0))
        self.assertEqual(self.window.hotbar.source_index, 0)
        self._click("hotbar", 1)
        self.assertIsNone(self.window._inventory_source)
        merged = self.world.inventory_snapshot(self.actor_id)
        self.assertEqual(merged["hotbar"][0], {"item": FLOWER_ITEM_ID, "count": 51})
        self.assertEqual(merged["hotbar"][1], {"item": FLOWER_ITEM_ID, "count": 99})
        self.assertIn("已移动物品", self.window.hint_label.text())
        self._sync_inventory(merged)

        # Swap two different items within the hotbar.
        self._click("hotbar", 2)
        self._click("hotbar", 0)
        swapped = self.world.inventory_snapshot(self.actor_id)
        self.assertEqual(swapped["hotbar"][0], {"item": RASPBERRY_ITEM_ID, "count": 5})
        self.assertEqual(swapped["hotbar"][2], {"item": FLOWER_ITEM_ID, "count": 51})
        self._sync_inventory(swapped)

        # Open the backpack; move a whole stack hotbar -> backpack.
        QTest.keyClick(self.canvas, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertTrue(self.window._backpack_open)
        self._click("hotbar", 1)
        self._click("backpack", 0)
        moved = self.world.inventory_snapshot(self.actor_id)
        self.assertIsNone(moved["hotbar"][1])
        self.assertEqual(moved["backpack"][0], {"item": FLOWER_ITEM_ID, "count": 99})
        self._sync_inventory(moved)

        # Same-container move inside the backpack.
        self._click("backpack", 0)
        self._click("backpack", 1)
        shifted = self.world.inventory_snapshot(self.actor_id)
        self.assertIsNone(shifted["backpack"][0])
        self.assertEqual(shifted["backpack"][1], {"item": FLOWER_ITEM_ID, "count": 99})
        self._sync_inventory(shifted)

        # Clicking the source slot twice cancels:
        self._click("backpack", 1)
        self.assertEqual(self.window._inventory_source, ("backpack", 1))
        self._click("backpack", 1)
        self.assertIsNone(self.window._inventory_source)
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), shifted)
        self.assertIn("已取消选择", self.window.hint_label.text())

        # Existing movement and chunk-overlay keys still work with the backpack open.
        actor = self._server_actor()
        start = (actor.x, actor.y, actor.steps)
        QTest.keyClick(self.canvas, Qt.Key.Key_D)
        QTest.keyClick(self.canvas, Qt.Key.Key_D)
        QTest.keyClick(self.canvas, Qt.Key.Key_Up)
        self.app.processEvents()
        actor = self._server_actor()
        self.assertEqual(
            (actor.x - start[0], actor.y - start[1], actor.steps - start[2]),
            (2, -1, 3),
        )
        self.assertTrue(self.window._backpack_open)
        self.assertFalse(self.canvas.show_chunk_borders)
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.app.processEvents()
        self.assertTrue(self.canvas.show_chunk_borders)
        self.assertTrue(self.window._backpack_open)

    def test_inventory_keys_do_not_interrupt_held_movement(self) -> None:
        actor = self._server_actor()
        start_x = actor.x
        QTest.keyPress(self.canvas, Qt.Key.Key_D)
        self.app.processEvents()
        self.assertEqual(self._server_actor().x, start_x + 1)
        first_x = self._server_actor().x
        # Inventory shortcuts pressed while moving must not cancel the hold.
        QTest.keyClick(self.canvas, Qt.Key.Key_3)
        QTest.keyClick(self.canvas, Qt.Key.Key_I)
        QTest.keyClick(self.canvas, Qt.Key.Key_E)
        self.app.processEvents()
        deadline = time.monotonic() + 3.0
        while (
            time.monotonic() < deadline
            and self._server_actor().x - first_x < 1
        ):
            QTest.qWait(20)
        moved_while_held = self._server_actor().x - first_x
        self.assertGreaterEqual(moved_while_held, 1)
        QTest.keyRelease(self.canvas, Qt.Key.Key_D)
        self.app.processEvents()
        released_x = self._server_actor().x
        QTest.qWait(300)
        self.assertEqual(self._server_actor().x, released_x)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())
        self.assertTrue(self.window._backpack_open)
        self.assertEqual(self.window.selected_hotbar_index, 2)


class _GatedInventoryConnection:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.gate_commands = False
        self.command_started = threading.Event()
        self.release_commands = threading.Event()
        self.command_calls = 0

    def view(self, cols: int, rows: int):
        return self.inner.view(cols, rows)

    def move(self, request_id: int, dx: int, dy: int, steps: int):
        return self.inner.move(request_id, dx, dy, steps)

    def command(self, command: dict):
        self.command_calls += 1
        self.command_started.set()
        if self.gate_commands and not self.release_commands.wait(10.0):
            raise TimeoutError("test command gate timed out")
        return self.inner.command(command)


class AsyncInventoryUiTests(_ServerCase):
    def setUp(self) -> None:
        self._start()
        self.connection = _GatedInventoryConnection(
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
        self.connection.release_commands.set()
        self.window.close()
        self.app.processEvents()
        self.remote.release_controller()

    def _server_actor(self):
        return self.world.require_actor(self.actor_id)

    def _wait_until(self, predicate, timeout: float = 6.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(20)
        return predicate()

    def test_async_interact_is_non_blocking_and_updates_inventory(self) -> None:
        actor = self._server_actor()
        self.world.set_tile_code(actor.x, actor.y, FLOWER_TILE)
        self.connection.gate_commands = True

        started = time.monotonic()
        QTest.keyClick(self.canvas, Qt.Key.Key_E)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0)
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the interact command",
        )
        # While the worker is blocked the UI keeps processing events and the
        # server has not received the command yet.
        QTest.qWait(150)
        self.assertIn("正在采集", self.window.hint_label.text())
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), empty_inventory())
        self.assertEqual(self.window.world.inventory, empty_inventory())
        self.assertEqual(self.world.tile_code(actor.x, actor.y), FLOWER_TILE)
        self.assertEqual(self.session.pending_commands, 1)

        self.connection.release_commands.set()
        expected = empty_inventory()
        expected["hotbar"][0] = {"item": FLOWER_ITEM_ID, "count": 1}
        self.assertTrue(
            self._wait_until(
                lambda: self.world.inventory_snapshot(self.actor_id) == expected
            ),
            "the interact command did not reach the server",
        )
        self.assertTrue(
            self._wait_until(lambda: self.window.world.inventory == expected),
            "the command response did not update the client inventory",
        )
        self.assertTrue(
            self._wait_until(lambda: self.window.hotbar.inventory == expected),
            "the hotbar widget was not refreshed",
        )
        self.assertTrue(
            self._wait_until(lambda: self.world.tile_code(actor.x, actor.y) == PICKED_FLOWER_TILE),
        )
        self.assertTrue(self._wait_until(lambda: "花簇" in self.window.hint_label.text()))
        self.assertEqual(self.session.pending_commands, 0)
        self.assertEqual(self.session.pending_count, 0)
        self.assertTrue(
            self._wait_until(
                lambda: self.world.revision == self.session.world.revision
            ),
            "the client revision did not catch up with the server",
        )

    def test_async_inventory_click_move_is_non_blocking(self) -> None:
        self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 150)
        self.world.add_inventory_item(self.actor_id, RASPBERRY_ITEM_ID, 5)
        self.assertTrue(
            self._wait_until(
                lambda: self.window.world.inventory["hotbar"][1]
                == {"item": FLOWER_ITEM_ID, "count": 51}
            ),
            "the periodic view did not deliver the seeded inventory",
        )
        QTest.keyClick(self.canvas, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertTrue(self.window._backpack_open)

        self.connection.gate_commands = True
        hotbar = self.window.hotbar
        QTest.mouseClick(hotbar, Qt.MouseButton.LeftButton, pos=hotbar.slot_rect(0).center())
        self.app.processEvents()
        self.assertEqual(self.window._inventory_source, ("hotbar", 0))
        QTest.mouseClick(hotbar, Qt.MouseButton.LeftButton, pos=hotbar.slot_rect(1).center())
        self.app.processEvents()
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the inventory_move command",
        )
        QTest.qWait(150)
        # UI remained responsive; the server state is still the pre-move state.
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["hotbar"][0],
            {"item": FLOWER_ITEM_ID, "count": 99},
        )
        self.assertEqual(self.session.pending_commands, 1)

        self.connection.release_commands.set()
        expected = self.world.inventory_snapshot(self.actor_id)
        self.assertTrue(
            self._wait_until(
                lambda: self.world.inventory_snapshot(self.actor_id)["hotbar"][1]
                == {"item": FLOWER_ITEM_ID, "count": 99}
            ),
            "the merge never reached the server",
        )
        expected = self.world.inventory_snapshot(self.actor_id)
        self.assertEqual(expected["hotbar"][0], {"item": FLOWER_ITEM_ID, "count": 51})
        self.assertTrue(
            self._wait_until(lambda: self.window.world.inventory == expected),
            "the inventory_move response did not update the client inventory",
        )
        self.assertTrue(
            self._wait_until(lambda: self.window.hotbar.inventory == expected),
            "the hotbar widget was not refreshed after the move",
        )
        self.assertTrue(self._wait_until(lambda: "已移动物品" in self.window.hint_label.text()))
        self.assertEqual(self.session.pending_commands, 0)


if __name__ == "__main__":
    unittest.main()
