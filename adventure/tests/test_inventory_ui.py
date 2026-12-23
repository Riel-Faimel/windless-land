"""Desktop UI tests for the hand slots, backpack, harvesting and item clicks."""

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
from adventure.inventory import (
    FLOWER_ITEM_ID,
    RASPBERRY_ITEM_ID,
    TWIG_ITEM_ID,
    empty_inventory,
)
from adventure.remote_worker import RemoteConnection, RemoteWorker
from adventure.ui import InventoryWidget, MainWindow, apply_dark_theme
from adventure.world import (
    CAMPFIRE_TWIG_COST,
    FLOWER_MORALE,
    RASPBERRY_NUTRITION,
    World,
)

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


def _widget_image(widget: InventoryWidget) -> bytes:
    image = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    return bytes(image.constBits())


class InventoryWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def test_hand_widgets_have_three_slots_keys_and_distinct_colors(self) -> None:
        right = InventoryWidget("right_hand")
        left = InventoryWidget("left_hand")
        self.assertEqual((right._slot_count, left._slot_count), (3, 3))
        self.assertEqual((right.hand_side, left.hand_side), ("right", "left"))
        self.assertTrue(right.slot_rect(0).right() < right.slot_rect(1).left())
        self.assertTrue(left.slot_rect(1).right() < left.slot_rect(2).left())
        self.assertTrue(right.slot_rect(2).right() < right.width())
        self.assertEqual(right.slot_rect(0).top(), right.slot_rect(2).top())
        self.assertEqual(
            right.slot_tooltip(0), "右手第 1 格，按 1 选择：空"
        )
        self.assertEqual(
            left.slot_tooltip(0), "左手第 1 格，按 Ctrl+1 选择：空"
        )
        self.assertIn("数字键 1、2、3", right.accessibleName())
        self.assertIn("Ctrl+1", left.accessibleName())
        # The two hands are visually distinct even while empty.
        self.assertNotEqual(_widget_image(right), _widget_image(left))
        with self.assertRaises(ValueError):
            InventoryWidget("hotbar")

    def test_slots_render_item_icons_counts_and_names(self) -> None:
        widget = InventoryWidget("right_hand")
        empty = widget.inventory
        self.assertEqual(empty, empty_inventory())
        self.assertEqual(widget.slot_tooltip(0), "右手第 1 格，按 1 选择：空")

        inventory = empty_inventory()
        inventory["right_hand"] = [
            {"item": FLOWER_ITEM_ID, "count": 3},
            {"item": RASPBERRY_ITEM_ID, "count": 12},
            None,
        ]
        inventory["left_hand"][2] = {"item": TWIG_ITEM_ID, "count": 2}
        widget.set_inventory(inventory)
        self.assertEqual(
            widget.slot_tooltip(0), "花簇 ×3（右手第 1 格，按 1 选择）"
        )
        self.assertEqual(
            widget.slot_tooltip(1), "树莓 ×12（右手第 2 格，按 2 选择）"
        )
        self.assertIsNotNone(widget.slot_at(widget.slot_rect(1).center()))
        self.assertIsNone(widget.slot_at(widget.rect().topLeft()))

        left = InventoryWidget("left_hand")
        left.set_inventory(inventory)
        self.assertEqual(
            left.slot_tooltip(2), "枯枝 ×2（左手第 3 格，按 Ctrl+3 选择）"
        )
        self.assertIn("Ctrl+1", left.accessibleName())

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
        self.assertEqual(backpack.slot_tooltip(0), "背包第 1 格：空")

    def test_clicks_emit_the_slot_without_taking_focus(self) -> None:
        right = InventoryWidget("right_hand")
        left = InventoryWidget("left_hand")
        clicked: list[tuple[str, int]] = []
        right.slotClicked.connect(
            lambda container, index: clicked.append((container, index))
        )
        left.slotClicked.connect(
            lambda container, index: clicked.append((container, index))
        )
        self.assertEqual(right.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertEqual(left.focusPolicy(), Qt.FocusPolicy.NoFocus)
        QTest.mouseClick(
            right, Qt.MouseButton.LeftButton, pos=right.slot_rect(1).center()
        )
        QTest.mouseClick(
            left, Qt.MouseButton.LeftButton, pos=left.slot_rect(2).center()
        )
        self.assertEqual(clicked, [("right_hand", 1), ("left_hand", 2)])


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
        widget = {
            "right_hand": self.window.right_hand,
            "left_hand": self.window.left_hand,
            "backpack": self.window.backpack,
        }[container]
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
        self.assertEqual(self.window.right_hand.inventory, expected)
        self.assertEqual(self.window.left_hand.inventory, expected)
        self.assertEqual(self.window.backpack.inventory, expected)

    def test_hands_are_always_visible_and_tab_or_i_toggles_the_backpack(self) -> None:
        self.assertTrue(self.window.right_hand.isVisible())
        self.assertTrue(self.window.left_hand.isVisible())
        self.assertTrue(self.window.right_hand.parentWidget().isVisible())
        self.assertTrue(self.window.left_hand.parentWidget().isVisible())
        self.assertEqual(self.window.right_hand_label.text(), "右手 · 1–3")
        self.assertEqual(self.window.left_hand_label.text(), "左手 · Ctrl+1–3")
        self.assertFalse(hasattr(self.window, "hotbar"))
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

    def test_number_and_ctrl_number_keys_select_hand_slots_locally(self) -> None:
        revision_before = self.world.revision
        for key, modifiers, expected, hand, key_label in (
            (
                Qt.Key.Key_3,
                Qt.KeyboardModifier.NoModifier,
                {"right": 2, "left": 0},
                "right",
                "3",
            ),
            (
                Qt.Key.Key_2,
                Qt.KeyboardModifier.ControlModifier,
                {"right": 2, "left": 1},
                "left",
                "Ctrl+2",
            ),
            (
                Qt.Key.Key_1,
                Qt.KeyboardModifier.NoModifier,
                {"right": 0, "left": 1},
                "right",
                "1",
            ),
            (
                Qt.Key.Key_3,
                Qt.KeyboardModifier.ControlModifier,
                {"right": 0, "left": 2},
                "left",
                "Ctrl+3",
            ),
        ):
            QTest.keyClick(self.canvas, key, modifiers)
            self.app.processEvents()
            self.assertEqual(self.window.selected_hand_slots, expected)
            self.assertEqual(
                self.window.right_hand.selected_index, expected["right"]
            )
            self.assertEqual(
                self.window.left_hand.selected_index, expected["left"]
            )
            label = "右手" if hand == "right" else "左手"
            self.assertIn(
                f"{label}第 {expected[hand] + 1} 格", self.window.hint_label.text()
            )
            self.assertIn(key_label, self.window.hint_label.text())
        self.assertEqual(self.world.revision, revision_before)

    def test_clicking_a_hand_slot_selects_its_active_slot_before_moving(self) -> None:
        self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 2)
        self.remote.command(
            {
                "action": "inventory_move",
                "from": "right_hand",
                "fromIndex": 0,
                "to": "left_hand",
                "toIndex": 2,
            }
        )
        self.window._poll_world()
        self.app.processEvents()
        self.assertEqual(self.window.selected_hand_slots, {"right": 0, "left": 0})

        self._click("left_hand", 2)
        self.assertEqual(self.window.selected_hand_slots["left"], 2)
        self.assertEqual(self.window.left_hand.selected_index, 2)
        self.assertEqual(self.window._inventory_source, ("left_hand", 2))
        self.assertIn("左手第 3 格", self.window.hint_label.text())

        # The second click cancels the move source but keeps the active slot.
        self._click("left_hand", 2)
        self.assertIsNone(self.window._inventory_source)
        self.assertEqual(self.window.selected_hand_slots["left"], 2)
        self.assertIn("已取消选择", self.window.hint_label.text())

    def test_e_harvests_a_flower_into_the_right_hand(self) -> None:
        actor = self._server_actor()
        x, y = actor.x, actor.y
        self.world.set_tile_code(x, y, FLOWER_TILE)

        QTest.keyClick(self.canvas, Qt.Key.Key_E)
        self.app.processEvents()

        expected = empty_inventory()
        expected["right_hand"][0] = {"item": FLOWER_ITEM_ID, "count": 1}
        self.assertEqual(self.world.inventory_snapshot(self.actor_id), expected)
        self.assertEqual(self.world.tile_code(x, y), PICKED_FLOWER_TILE)
        self.assertEqual(self.remote.inventory, expected)
        self.assertEqual(self.window.right_hand.inventory, expected)
        self.assertEqual(
            self.window.right_hand.slot_tooltip(0),
            "花簇 ×1（右手第 1 格，按 1 选择）",
        )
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

    def test_click_moves_merges_swaps_between_hands_and_backpack(self) -> None:
        # 150 flowers -> right_hand 0 (99) + right_hand 1 (51); 5 raspberries
        # -> right_hand 2 (the first empty slot).
        self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 150)
        self.world.add_inventory_item(self.actor_id, RASPBERRY_ITEM_ID, 5)
        inventory = self.world.inventory_snapshot(self.actor_id)
        self._sync_inventory(inventory)
        self.assertEqual(
            self.window.right_hand.slot_tooltip(0),
            "花簇 ×99（右手第 1 格，按 1 选择）",
        )

        # Clicking an empty hand slot still selects it as the active hand slot.
        self._click("left_hand", 0)
        self.assertEqual(self.window.selected_hand_slots["left"], 0)
        self.assertIsNone(self.window._inventory_source)
        self.assertIn("空格子", self.window.hint_label.text())

        # Merge: a full source stack fills the partial target to 99 and keeps 51.
        self._click("right_hand", 0)
        self.assertEqual(self.window._inventory_source, ("right_hand", 0))
        self.assertEqual(self.window.right_hand.source_index, 0)
        self._click("right_hand", 1)
        self.assertIsNone(self.window._inventory_source)
        merged = self.world.inventory_snapshot(self.actor_id)
        self.assertEqual(merged["right_hand"][0], {"item": FLOWER_ITEM_ID, "count": 51})
        self.assertEqual(merged["right_hand"][1], {"item": FLOWER_ITEM_ID, "count": 99})
        self.assertIn("已移动物品", self.window.hint_label.text())
        self._sync_inventory(merged)

        # Swap two different items within the right hand.
        self._click("right_hand", 2)
        self._click("right_hand", 0)
        swapped = self.world.inventory_snapshot(self.actor_id)
        self.assertEqual(swapped["right_hand"][0], {"item": RASPBERRY_ITEM_ID, "count": 5})
        self.assertEqual(swapped["right_hand"][2], {"item": FLOWER_ITEM_ID, "count": 51})
        self._sync_inventory(swapped)

        # Open the backpack; move a whole stack right hand -> backpack.
        QTest.keyClick(self.canvas, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertTrue(self.window._backpack_open)
        self._click("right_hand", 1)
        self._click("backpack", 0)
        moved = self.world.inventory_snapshot(self.actor_id)
        self.assertIsNone(moved["right_hand"][1])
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

        # Move across hands: right_hand 0 (berries) -> left_hand 1.
        self._click("right_hand", 0)
        self._click("left_hand", 1)
        cross = self.world.inventory_snapshot(self.actor_id)
        self.assertIsNone(cross["right_hand"][0])
        self.assertEqual(cross["left_hand"][1], {"item": RASPBERRY_ITEM_ID, "count": 5})
        self.assertEqual(self.window.selected_hand_slots["left"], 1)
        self.assertIn("已移动物品", self.window.hint_label.text())
        self._sync_inventory(cross)

        # Move left hand -> backpack.
        self._click("left_hand", 1)
        self._click("backpack", 2)
        cross_back = self.world.inventory_snapshot(self.actor_id)
        self.assertIsNone(cross_back["left_hand"][1])
        self.assertEqual(cross_back["backpack"][2], {"item": RASPBERRY_ITEM_ID, "count": 5})
        self._sync_inventory(cross_back)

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
        QTest.keyClick(self.canvas, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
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
        self.assertEqual(self.window.selected_hand_slots, {"right": 2, "left": 1})

    def test_f_and_ctrl_f_use_the_selected_hand_slots_on_the_server(self) -> None:
        self.world.apply_body_effect(self.actor_id, nutrition=-30.0, morale=-20.0)
        self.world.add_inventory_item(self.actor_id, RASPBERRY_ITEM_ID, 1)
        self.window._poll_world()
        self.app.processEvents()
        before = self.world.body_snapshot(self.actor_id)["needs"]["nutrition"]

        QTest.keyClick(self.canvas, Qt.Key.Key_F)
        self.app.processEvents()
        after = self.world.body_snapshot(self.actor_id)["needs"]["nutrition"]
        self.assertAlmostEqual(
            after, min(100.0, before + RASPBERRY_NUTRITION), places=2
        )
        self.assertIsNone(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0]
        )
        self.assertEqual(self.remote.inventory, self.world.inventory_snapshot(self.actor_id))
        self.assertIn("使用了 树莓", self.window.hint_label.text())

        # Put one flower into left hand slot 2 (Ctrl+2 / Ctrl+F).
        self.world.add_inventory_item(self.actor_id, FLOWER_ITEM_ID, 1)
        self.remote.command(
            {
                "action": "inventory_move",
                "from": "right_hand",
                "fromIndex": 0,
                "to": "left_hand",
                "toIndex": 1,
            }
        )
        self.window._poll_world()
        self.app.processEvents()
        before_morale = self.world.body_snapshot(self.actor_id)["needs"]["morale"]
        QTest.keyClick(self.canvas, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(self.canvas, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        after_morale = self.world.body_snapshot(self.actor_id)["needs"]["morale"]
        self.assertAlmostEqual(
            after_morale, min(100.0, before_morale + FLOWER_MORALE), places=2
        )
        self.assertIsNone(
            self.world.inventory_snapshot(self.actor_id)["left_hand"][1]
        )
        self.assertEqual(self.window.selected_hand_slots["left"], 1)
        self.assertIn("使用了 花簇", self.window.hint_label.text())

        # Using an empty hand slot is a harmless server-side rejection.
        QTest.keyClick(self.canvas, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertIn("这个手槽是空的", self.window.hint_label.text())

    def test_r_rests_only_near_a_campfire_and_reports_the_rejection(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertIn("无法休息", self.window.hint_label.text())
        self.assertIn("篝火", self.window.hint_label.text())
        self.assertFalse(self.world.view_snapshot(self.actor_id, 5, 5)["resting"])
        self.assertFalse(self.remote.resting)

        # Plain ground around the actor, then build a campfire with F on 3 twigs.
        actor = self._server_actor()
        for dx, dy in INTERACT_OFFSETS:
            self.world.set_tile_code(actor.x + dx, actor.y + dy, 0)
        self.world.add_inventory_item(
            self.actor_id, TWIG_ITEM_ID, CAMPFIRE_TWIG_COST
        )
        self.window._poll_world()
        self.app.processEvents()
        QTest.keyClick(self.canvas, Qt.Key.Key_F)
        self.app.processEvents()
        self.assertIn("已点燃篝火", self.window.hint_label.text())
        self.assertGreaterEqual(len(self.world.campfires), 1)
        self.assertGreaterEqual(len(self.window.world.campfires), 1)
        self.assertIsNone(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0]
        )

        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertIn("开始", self.window.hint_label.text())
        self.assertTrue(self.world.view_snapshot(self.actor_id, 5, 5)["resting"])
        self.assertTrue(self.remote.resting)
        self.assertFalse(self.window.body_panel.rest_label.isHidden())
        self.assertEqual(self.window.body_panel.rest_label.text(), "休息中")

        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertIn("已停止休息", self.window.hint_label.text())
        self.assertFalse(self.world.view_snapshot(self.actor_id, 5, 5)["resting"])
        self.assertFalse(self.remote.resting)
        self.assertTrue(self.window.body_panel.rest_label.isHidden())

        # Ctrl+R sleeps anywhere without a campfire.  R next to the
        # campfire wakes the sleeper first, then starts resting, because the
        # two server states are mutually exclusive.
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        view = self.world.view_snapshot(self.actor_id, 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertFalse(view["resting"])
        self.assertTrue(self.remote.sleeping)
        self.assertIsInstance(self.remote.sleep_quality, float)
        self.assertEqual(self.remote.sleep_elapsed, 0.0)
        self.assertFalse(self.remote.sleep_can_wake)
        self.assertIn("开始睡眠", self.window.hint_label.text())
        self.assertIn("睡眠中 · 质量", self.window.body_panel.symptom_label.text())
        self.assertIn(
            "已睡 0.0/4.0 游戏小时",
            self.window.body_panel.symptom_label.text(),
        )
        self.assertTrue(self.window.body_panel.rest_label.isHidden())

        # R is a physical action: before 4 game hours the server refuses it
        # and the actor stays asleep (no auto-wake).
        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertIn("无法休息", self.window.hint_label.text())
        self.assertIn(
            "睡眠至少需要 4.0 游戏小时", self.window.hint_label.text()
        )
        view = self.world.view_snapshot(self.actor_id, 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertFalse(view["resting"])
        self.assertTrue(self.remote.sleeping)

        # After the minimum, R auto-wakes the sleeper first and then rests.
        self.world._bodies.require(self.actor_id).sleep_elapsed = 4.0
        with self.world._lock:
            self.world._bump_revision(1)
        self.window._poll_world()
        self.app.processEvents()
        self.assertTrue(self.remote.sleep_can_wake)
        self.assertEqual(self.remote.sleep_elapsed, 4.0)
        self.assertIn(
            "已睡满，可按 Ctrl+R 醒来",
            self.window.body_panel.symptom_label.text(),
        )
        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        view = self.world.view_snapshot(self.actor_id, 5, 5)
        self.assertTrue(view["resting"])
        self.assertFalse(view["sleeping"])
        self.assertIsNone(view["sleepQuality"])
        self.assertFalse(self.remote.sleeping)
        self.assertTrue(self.remote.resting)
        self.assertIn("开始", self.window.hint_label.text())
        self.assertFalse(self.window.body_panel.rest_label.isHidden())
        self.assertEqual(self.window.body_panel.rest_label.text(), "休息中")
        self.assertNotIn("睡眠中", self.window.body_panel.symptom_label.text())

    def test_ctrl_r_sleeps_wakes_and_shows_quality_feedback(self) -> None:
        self.assertFalse(self.remote.sleeping)
        self.assertIsNone(self.remote.sleep_quality)
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        view = self.world.view_snapshot(self.actor_id, 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertIsInstance(view["sleepQuality"], float)
        self.assertGreaterEqual(view["sleepQuality"], 0.0)
        self.assertLessEqual(view["sleepQuality"], 1.0)
        self.assertTrue(self.remote.sleeping)
        self.assertAlmostEqual(self.remote.sleep_quality, view["sleepQuality"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertEqual(self.remote.sleep_elapsed, 0.0)
        self.assertFalse(self.remote.sleep_can_wake)
        self.assertIn("开始睡眠", self.window.hint_label.text())
        self.assertIn("至少 4.0 游戏小时", self.window.hint_label.text())
        self.assertIn("质量 ", self.window.hint_label.text())
        self.assertIn("睡眠中 · 质量 ", self.window.body_panel.symptom_label.text())
        self.assertIn(
            "已睡 0.0/4.0 游戏小时",
            self.window.body_panel.symptom_label.text(),
        )

        # An early Ctrl+R sends sleep:false; the server refuses it and keeps
        # the sleeper asleep.  Show "还不能醒来", never an optimistic wake.
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertIn("还不能醒来：", self.window.hint_label.text())
        self.assertIn(
            "睡眠至少需要 4.0 游戏小时", self.window.hint_label.text()
        )
        self.assertNotIn("无法睡眠", self.window.hint_label.text())
        view = self.world.view_snapshot(self.actor_id, 5, 5)
        self.assertTrue(view["sleeping"])
        self.assertIs(view["sleepCanWake"], False)
        self.assertTrue(self.remote.sleeping)
        self.assertIsInstance(self.remote.sleep_quality, float)
        self.assertEqual(self.remote.sleep_elapsed, 0.0)
        self.assertFalse(self.remote.sleep_can_wake)
        self.assertIn(
            "睡眠中", self.window.body_panel.symptom_label.text()
        )

        # View refreshes carry progress and update the strip without another
        # sleep command.
        self.world._bodies.require(self.actor_id).sleep_elapsed = 1.2
        with self.world._lock:
            self.world._bump_revision(1)
        self.window._poll_world()
        self.app.processEvents()
        self.assertAlmostEqual(self.remote.sleep_elapsed, 1.2)
        self.assertFalse(self.remote.sleep_can_wake)
        self.assertIn(
            "已睡 1.2/4.0 游戏小时",
            self.window.body_panel.symptom_label.text(),
        )
        self.world._bodies.require(self.actor_id).sleep_elapsed = 4.0
        with self.world._lock:
            self.world._bump_revision(1)
        self.window._poll_world()
        self.app.processEvents()
        self.assertTrue(self.remote.sleep_can_wake)
        self.assertEqual(self.remote.sleep_elapsed, 4.0)
        self.assertIn(
            "已睡满，可按 Ctrl+R 醒来",
            self.window.body_panel.symptom_label.text(),
        )

        # After 4 game hours Ctrl+R wakes successfully and clears progress.
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        view = self.world.view_snapshot(self.actor_id, 5, 5)
        self.assertFalse(view["sleeping"])
        self.assertIsNone(view["sleepQuality"])
        self.assertEqual(view["sleepElapsed"], 0.0)
        self.assertIs(view["sleepCanWake"], False)
        self.assertFalse(self.remote.sleeping)
        self.assertIsNone(self.remote.sleep_quality)
        self.assertEqual(self.remote.sleep_elapsed, 0.0)
        self.assertFalse(self.remote.sleep_can_wake)
        self.assertIn("已醒来", self.window.hint_label.text())
        self.assertNotIn("睡眠中", self.window.body_panel.symptom_label.text())

    def test_ctrl_r_server_refusal_while_downed_is_graceful(self) -> None:
        self.world._bodies.require(self.actor_id).strain = 100.0
        self.assertTrue(self.world.body_status(self.actor_id)["downed"])
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertIn("无法睡眠", self.window.hint_label.text())
        self.assertFalse(self.remote.sleeping)
        self.assertFalse(
            self.world.view_snapshot(self.actor_id, 5, 5)["sleeping"]
        )
        self.assertNotIn("睡眠中", self.window.body_panel.symptom_label.text())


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
        expected["right_hand"][0] = {"item": FLOWER_ITEM_ID, "count": 1}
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
            self._wait_until(lambda: self.window.right_hand.inventory == expected),
            "the right hand widget was not refreshed",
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
                lambda: self.window.world.inventory["right_hand"][1]
                == {"item": FLOWER_ITEM_ID, "count": 51}
            ),
            "the periodic view did not deliver the seeded inventory",
        )
        QTest.keyClick(self.canvas, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertTrue(self.window._backpack_open)

        self.connection.gate_commands = True
        right_hand = self.window.right_hand
        QTest.mouseClick(right_hand, Qt.MouseButton.LeftButton, pos=right_hand.slot_rect(0).center())
        self.app.processEvents()
        self.assertEqual(self.window._inventory_source, ("right_hand", 0))
        QTest.mouseClick(right_hand, Qt.MouseButton.LeftButton, pos=right_hand.slot_rect(1).center())
        self.app.processEvents()
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the inventory_move command",
        )
        QTest.qWait(150)
        # UI remained responsive; the server state is still the pre-move state.
        self.assertEqual(
            self.world.inventory_snapshot(self.actor_id)["right_hand"][0],
            {"item": FLOWER_ITEM_ID, "count": 99},
        )
        self.assertEqual(self.session.pending_commands, 1)

        self.connection.release_commands.set()
        self.assertTrue(
            self._wait_until(
                lambda: self.world.inventory_snapshot(self.actor_id)["right_hand"][1]
                == {"item": FLOWER_ITEM_ID, "count": 99}
            ),
            "the merge never reached the server",
        )
        expected = self.world.inventory_snapshot(self.actor_id)
        self.assertEqual(expected["right_hand"][0], {"item": FLOWER_ITEM_ID, "count": 51})
        self.assertTrue(
            self._wait_until(lambda: self.window.world.inventory == expected),
            "the inventory_move response did not update the client inventory",
        )
        self.assertTrue(
            self._wait_until(lambda: self.window.right_hand.inventory == expected),
            "the right hand widget was not refreshed after the move",
        )
        self.assertTrue(self._wait_until(lambda: "已移动物品" in self.window.hint_label.text()))
        self.assertEqual(self.session.pending_commands, 0)

    def test_async_use_item_and_rest_are_non_blocking(self) -> None:
        self.world.apply_body_effect(self.actor_id, nutrition=-30.0)
        self.world.add_inventory_item(self.actor_id, RASPBERRY_ITEM_ID, 1)
        self.assertTrue(
            self._wait_until(
                lambda: self.window.world.inventory["right_hand"][0]
                == {"item": RASPBERRY_ITEM_ID, "count": 1}
            ),
            "the periodic view did not deliver the seeded berries",
        )
        self.connection.gate_commands = True
        started = time.monotonic()
        QTest.keyClick(self.canvas, Qt.Key.Key_F)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("正在使用", self.window.hint_label.text())
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the use_item command",
        )
        QTest.qWait(100)
        self.assertEqual(self.session.pending_commands, 1)
        self.connection.release_commands.set()
        self.assertTrue(
            self._wait_until(
                lambda: self.window.world.inventory["right_hand"][0] is None
            ),
            "the use_item response did not update the client inventory",
        )
        self.assertTrue(self._wait_until(lambda: "使用了" in self.window.hint_label.text()))
        self.assertEqual(self.session.pending_commands, 0)

        # R is rejected without a nearby campfire, and that feedback is visible.
        self.connection.gate_commands = True
        self.connection.command_started.clear()
        self.connection.release_commands.clear()
        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.assertIn("正在请求开始休息", self.window.hint_label.text())
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the rest command",
        )
        QTest.qWait(100)
        self.assertEqual(self.session.pending_commands, 1)
        self.connection.release_commands.set()
        self.assertTrue(
            self._wait_until(lambda: "无法休息" in self.window.hint_label.text()),
            "the rest rejection was not shown",
        )
        self.assertIn("篝火", self.window.hint_label.text())
        self.assertFalse(
            self.world.view_snapshot(self.actor_id, 5, 5)["resting"]
        )
        self.assertEqual(self.session.pending_commands, 0)

    def test_async_ctrl_r_sleep_and_wake_are_non_blocking(self) -> None:
        self.connection.gate_commands = True
        started = time.monotonic()
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("正在请求开始睡眠", self.window.hint_label.text())
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the sleep command",
        )
        QTest.qWait(100)
        self.assertEqual(self.session.pending_commands, 1)
        self.assertFalse(
            self.world.view_snapshot(self.actor_id, 5, 5)["sleeping"]
        )
        self.connection.release_commands.set()
        self.assertTrue(
            self._wait_until(
                lambda: self.world.view_snapshot(self.actor_id, 5, 5)[
                    "sleeping"
                ]
            ),
            "the sleep command never reached the server",
        )
        self.assertTrue(
            self._wait_until(lambda: self.window.world.sleeping)
        )
        self.assertTrue(
            self._wait_until(
                lambda: "开始睡眠" in self.window.hint_label.text()
            )
        )
        self.assertIn(
            "睡眠中 · 质量", self.window.body_panel.symptom_label.text()
        )
        self.assertIn(
            "已睡 0.0/4.0 游戏小时",
            self.window.body_panel.symptom_label.text(),
        )
        self.assertEqual(self.session.pending_commands, 0)

        # An early wake is refused asynchronously: show "还不能醒来" with the
        # server reason and keep the sleeping state (no optimistic wake).
        self.connection.command_started.clear()
        self.connection.release_commands.clear()
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.assertIn("正在请求醒来", self.window.hint_label.text())
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the wake command",
        )
        QTest.qWait(100)
        self.assertEqual(self.session.pending_commands, 1)
        self.connection.release_commands.set()
        self.assertTrue(
            self._wait_until(
                lambda: "还不能醒来：" in self.window.hint_label.text()
            ),
            "the early-wake refusal was not shown",
        )
        self.assertIn(
            "睡眠至少需要 4.0 游戏小时", self.window.hint_label.text()
        )
        self.assertNotIn("无法睡眠", self.window.hint_label.text())
        self.assertTrue(
            self._wait_until(lambda: self.session.pending_commands == 0)
        )
        self.assertTrue(self.window.world.sleeping)
        self.assertIsNotNone(self.window.world.sleep_quality)
        self.assertFalse(self.window.world.sleep_can_wake)
        self.assertTrue(
            self.world.view_snapshot(self.actor_id, 5, 5)["sleeping"]
        )
        self.assertIn(
            "睡眠中", self.window.body_panel.symptom_label.text()
        )

        # A later view delivers the 4h milestone and the strip updates without
        # another command.
        self.world._bodies.require(self.actor_id).sleep_elapsed = 4.0
        with self.world._lock:
            self.world._bump_revision(1)
        self.assertTrue(
            self._wait_until(lambda: self.window.world.sleep_can_wake),
            "the sleep progress view never reached the client",
        )
        self.assertEqual(self.window.world.sleep_elapsed, 4.0)
        self.assertTrue(
            self._wait_until(
                lambda: "已睡满，可按 Ctrl+R 醒来"
                in self.window.body_panel.symptom_label.text()
            ),
            "the can-wake progress text was not refreshed",
        )

        # After the minimum the same Ctrl+R wakes successfully.
        self.connection.command_started.clear()
        self.connection.release_commands.clear()
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.assertIn("正在请求醒来", self.window.hint_label.text())
        self.assertTrue(
            self._wait_until(self.connection.command_started.is_set),
            "the worker never started the second wake command",
        )
        QTest.qWait(100)
        self.assertEqual(self.session.pending_commands, 1)
        self.connection.release_commands.set()
        self.assertTrue(
            self._wait_until(
                lambda: "已醒来" in self.window.hint_label.text()
            ),
            "the wake feedback was not shown",
        )
        self.assertTrue(
            self._wait_until(lambda: not self.window.world.sleeping)
        )
        self.assertNotIn(
            "睡眠中", self.window.body_panel.symptom_label.text()
        )
        self.assertEqual(self.window.world.sleep_elapsed, 0.0)
        self.assertFalse(self.window.world.sleep_can_wake)
        self.assertEqual(self.session.pending_commands, 0)


if __name__ == "__main__":
    unittest.main()
